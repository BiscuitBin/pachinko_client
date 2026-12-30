# 09: Live leases and `hold()`

**What to build:** `Batch` and `Lease` become live objects bound to the client that returned them, and `hold()` on either keeps the lease renewed while the caller's code runs. This replaces `PachinkoClient.hold_lease`, which the maintainer rejected on pull request 25 as overcomplicated: it asked the caller for a task group, a policy, ids, and keys.

```python
batch = await client.acquire_lease("consumer-1", limit=10)  # was client.pull
if isinstance(batch, Batch):
    async with batch.hold():                # no task group, no policy
        for record in batch.records:
            await batch.ack(record)         # no ids or keys to pass
        more = await batch.pull(10)         # more records, same lease
    print(batch.release_result.pocket)

lease = await client.get_lease("consumer-1")  # recovery: same shape, no renew first
if lease is not None:
    async with lease.hold(): ...
```

**Starting point:** the tree of `main` at `ec7b05c`, merged into this branch, and then `7423a1a` (PR 29, which removed the tests of tooling), merged after the specifications were written. The earlier version of this interface, built on the client that `main` has since deleted, is at `a4fff5b` (`git show a4fff5b:docs/decisions/0021-live-leases-and-hold.md`). Read it for intent only. Copy no code from it: its helper was 900 lines, and this one should be 200 to 300.

**Blocked by:** nothing.

**Status:** ready for the maintainer to review and merge (PR 25)

## Interface

- **Added:** `PachinkoClient.acquire_lease(consumer_id, limit)`, and on `Batch` and `Lease`: `consumer_id`, `release_result`, `ack(record)`, `nack(record)`, `pull(limit)`, `renew()`, `release()`, `hold()`.
- **Removed:** `PachinkoClient.pull`, `PachinkoClient.hold_lease`, `HeldLease`, `LeaseHoldPolicy`, `DEFAULT_LEASE_HOLD_POLICY`.
- **Unchanged:** every other route method, `PullResult`, `PullTimeoutError`, `LeaseLostError` and `LeaseReleaseError` (apart from their message text), and the CLI, including its `pull` command and every byte of its JSON.
- **The wire does not change.** `pacts/pachinko-client-pachinko.json` stays byte for byte as it is, and `tests/contract.py` gains no interaction.

## Design notes

Settled. A gap or a conflict is a question for the maintainer, not a choice for the builder.

### Modules

- `_hold.py` becomes `_lease.py`. It holds `Batch`, `Lease`, `PullResult`, their one private base, and `hold()`. Start from `LeaseHold` in `_hold.py`: its release, its notes, and its error precedence already fit.
- `_wire.py` does not import `_lease.py`. Its `decode_pull` and `decode_lease` return the checked fields as one small private value (`NoPocket` and `NothingClaimed` stay as they are), and `_client.py` makes the live objects from it, with the client and the `consumer_id`.
- `_lease.py` imports `_client.py` for type checking only, as `_hold.py` does.

### The live objects

- **Public fields, in constructor order:** `lease_id`, `consumer_id`, `pocket_key`, `expires_at`, `records`, `release_result=None`. They are read-only to callers. Equality is by exact type and these six fields; `repr` shows only them; the objects are not hashable.
- **Not bound to a client:** the constructor works without one, so that tests can state an expected value. Calling any method on such an object raises `InvalidArgumentError`.
- **Order of checks:** bound, then client open (`ClientClosedError`), then arguments and the lease's state. Nothing is sent if one fails.
- **`expires_at` only ever rises**, from the reply to any ack, nack, pull, or renewal.
- **A lease is over** once it is released, or once any reply shows that it has ended: `lease_not_active` or `lease_not_yours` to any request on it, or a pull that proves it (below). On a lease known to be over, `hold()`, `pull()`, and `release()` raise `InvalidArgumentError`; `ack`, `nack`, and `renew` still ask the service.
- **`ack` and `nack`** take a record of this lease's `records`; any other value raises `InvalidArgumentError`. The mark on a `HeldRecord` is as it was read and does not change.
- **One lock for each object** is held around renew, release, and pull, and not around ack or nack. A call that waited for it checks again whether the lease is over.

### `pull` on a live lease

The service does not tie a pull to a lease ([BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115)), so a pull after a lapse can claim a new one.

| Reply | What happens |
| --- | --- |
| Same lease, same pocket | The records are added to `records` and returned; a `Lease` gets them as `HeldRecord` with `Mark.UNSETTLED`. |
| Same lease, another pocket | `ProtocolError` |
| `NoPocket` or `NothingClaimed` | The lease is over: `LeaseLostError`. Nothing to release. |
| Another lease, at any limit, `0` included | The lease is over: `LeaseLostError`. The other lease is released first, shielded and within 5 s, unless this client is holding it. A failed release, or one left out, is a note on the error. |
| A failure | As from `acquire_lease`, `PullTimeoutError` included. |

The cause of these `LeaseLostError`s is a `LeaseNotActiveError` whose message says what the pull showed.

### `hold()`

- **It owns its task group**, the only one in `src/`. What leaves the block is never a group that `hold()` made: `LeaseLostError`, `LeaseReleaseError`, or the caller's own exception, unchanged. That includes a `SystemExit` or a `KeyboardInterrupt`. To do so, catch the body's exception inside the task group and raise it after the group has closed. No code takes groups apart.
- **Entry:** the checks above, then holding the same lease twice on one client (through either object) raises `InvalidArgumentError`, then `checkpoint_if_cancelled()`. Calling `hold()` raises nothing by itself. Entering sends nothing and does not wait for a renewal.
- **Startup is as in [decision 0021](../../../docs/decisions/0021-rebuild-server-wire-and-end-to-end-tests.md) section 3:** `start_soon`, with a scope that is shielded from the beginning.
- **When to renew:** at half the time left until `expires_at` by the local wall clock, and at once if a second or less is left. After an attempt, wait at least 1 s before the next cycle. When a wait ends, look at `expires_at` again: if it has moved, wait again from the new value; if not, renew. Nothing has to wake the wait early.
- **Retries:** only `TransportError` (timeouts included) and `RequestTimeoutError`, after 1, 2, 4, 8, and then every 16 s, for as long as the next attempt would start before `expires_at` by the local clock. The first attempt is always made and may take 10 s; a retry may take 10 s or the time left, whichever is shorter. Waiting for the lock does not count. Any other exception is final.
- **A lost lease:** the body is cancelled and `LeaseLostError` is raised.
- **The body sees the end first:** if one of the body's own calls shows that the lease is over, renewing stops quietly. That call's error reaches the body, and `hold()` adds no `LeaseLostError` of its own.
- **Exit:** stop the renewals, then release, shielded, within 5 s including any wait for the lock. No release is sent for a lease that is over. No task outlives the block.
- **Which error wins:** the order `LeaseHold.renewed_in` states today, with the notes it adds.
- **One private object** holds the clock, the sleep, and the limits, so that tests can replace them. It is not public.
- **Very large `expires_at`:** any integer the decoder accepts must not make the arithmetic overflow.

### Errors

The messages name the cause by `type(cause).__name__` instead of its `repr`. The cause itself stays on `.cause` and `__cause__`. Nothing more elaborate.

### Known limits, to be stated in the docs

- `expires_at` comes from the service's clock. A service clock more than one lease lifetime ahead of the client's loses the lease; one that far behind renews every second, without retries.
- `pull` knows only the leases that this client is holding. One held by another client or process, or one that is not inside `hold()`, can be released by mistake after a lapse.

## Steps

1. **Specifications and decision.**
   - `docs/decisions/0024-live-leases-and-hold.md`, short, with its index row. It amends 0012 (one task group owned by the library), 0018, and 0021, whose text stays as it is.
   - `helper`, `lease`, `client`, `wire`, and `renew_release` in `docs/specs/`, and the clock note in `settle`. `expires_at` is no longer called incomparable with the local clock: `hold()` compares them, within the limits above.
2. **Code, test-first.** `cli.py` calls `acquire_lease` and prints named fields instead of `asdict(...)`.
3. **Tests, on the harness that is there.**
   - Rewrite `tests/test_hold_lease.py`. Keep its cases for error precedence, cancellation, and startup, moved onto `hold()`. Add renewal timing, the live methods, double holds, and every row of the `pull` table.
   - Update `tests/routes.py`, `contract.py`, `test_client.py`, `test_routes.py`, `test_contract.py`, `test_wire.py`, `test_api.py`, and `test_readme.py`, and `scripts/wheel_smoke.py`.
   - No tests of tooling, and the whole suite under a minute ([decision 0023](../../../docs/decisions/0023-test-the-package-not-the-tooling.md)). `create_task_group` has one call site in `src/`, in `_lease.py`; review checks that. Nothing tests the file lists in `scripts/wheel_smoke.py` any more, so check by hand that they name `_lease.py`.
   - `tests/test_readme.py`: the contract's rows answer `expires_at: 9`, which makes `hold()` renew at once. Serve copies of the pull and lease rows with an expiry far in the future; leave the table itself alone.
4. **Docs:** the consume and recovery examples in `README.md`, `AGENTS.md`, `docs/terminology.md`, and the clock note in `_wire.py`. The recovery example acks what it prints, because the contract has a release row for that (`release ends a lease as idle when its only record is acked`) and none for a release straight after a lease read.

## Acceptance criteria

Each behaviour has a test on both backends.

- [x] The interface and every design note above hold.
- [x] A test fails, on both backends, for each of these deliberate breaks:
  - the exit release is not shielded;
  - a failed renewal is swallowed;
  - the renewals are not shielded from the start;
  - an `expires_at` that has moved is ignored when a wait ends;
  - a lease that another task holds on this client is released by `pull`.
- [x] The stubbed replies to renew and release pass through a real checkpoint, so that an unshielded request cannot finish by luck.
- [x] No test waits on the real clock for more than a small bound.
- [x] The CLI's output is the same as `main`'s for every contract row, and `git diff origin/main -- pacts/` is empty.
- [x] `git grep -nE 'hold_lease\(|LeaseHoldPolicy|HeldLease|LEASE_HOLD_POLICY' -- src tests scripts README.md AGENTS.md docs/specs` finds nothing.
- [x] `just check` passes and leaves the worktree unchanged.
- [x] Against the real service at `896f335` with a 3 s lease: `hold()` outlives the lease time, a lapse raises `LeaseLostError`, and both README lease examples work.

## Not included

Tracking consumers and the leases they have outstanding. That is a proposed follow-up, not a ticket.

## Hand-back

Checked at `4750aab`; the commit after it changes only documents.

- **`just check`:** passes with 1581 tests and 100% coverage, and leaves the worktree unchanged. `_lease.py` is 311 lines (the last review round's fixes took it past 300), with the only `create_task_group` call in `src/`.
- **The wire and the CLI:** `git diff origin/main -- pacts/` is empty, and the CLI's expected output for every contract row is the same as on `main`.
- **Deliberate breaks:** each of the five above fails a test on both backends. So do fifteen more, among them an unshielded release in `pull()`, a held mark that is never cleared, and an interrupt in the renewal task or the exit release that leaves inside a group.
- **Real service at `896f335`, 3 s lease, both backends:** `hold()` outlives the lease time, a lapse raises `LeaseLostError` from `hold()` and from `pull()`, a lease held by another task survives, and both README lease examples work.

For the maintainer:

- **An assumption:** `lease.pull(0)` answered with a different lease follows the same rule as any other limit: that lease is released unless this client holds it.
- **Two changes to the design notes above, made in review:** a `KeyboardInterrupt` or `SystemExit` in the renewal task or the exit release comes out bare, ahead of the body's error, which is then lost. And renewing stops quietly for a call from any task that shows the lease is over, not only the body's own.
- **Four limits, documented and left as designed:** a Ctrl-C that lands inside a task group of the HTTP library's own still leaves `hold()` in a group; a stalled `pull()` delays renewals; the first renewal attempt may take 10 s; and once a live call has shown that the lease is over, `hold()` ends quietly if that error is caught. Decision 0024 has the numbers.
- **A wrong commit message:** `e5bc597` rewrote this ticket but carries the message of the merge before it. Correcting it would need a force-push.
