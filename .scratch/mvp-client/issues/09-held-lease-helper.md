# 09: Held-lease helper

**What to build:** The library gets an `async with` helper that holds a consumer's lease while the caller's code runs.

- **While it is held:** the helper renews the lease in the background, at the cadence decision 0018 chose.
- **On exit:** it releases the lease, whether the body returns, raises or is cancelled.
- **If a renew fails:** the helper does what 0018 decided for that failure, such as cancelling the body with a typed error.

The CLI gets no new command, because it stays one command per route.

The wire facts this relies on (`http-api.md`, "Routes" and the paragraphs on a lease's end and on a lost batch):

- The client sees only `expires_at`, in milliseconds on the server's clock. It knows neither the lease TTL nor the clock offset.
- A pull, ack, nack or renew under the lease extends it. A refused action extends nothing.
- A lease that is not extended lapses some time after `expires_at`. The delay is up to one sweep, plus the sweep in progress and the command being applied, and a sweep reads the clock once. There is no upper bound the client can rely on. After the lapse, every lease route answers `lease_not_active`.
- Release ends the lease and reconciles the held set. A release applied before the lapse succeeds even when it is late.
- A batch lost to a 408 or a disconnect is recovered through the lease read, `GET /consumers/{consumer_id}/lease`, which returns `lease_id` and the held set and does not extend the lease. A pull with `{"limit": 0}` also returns the lease id, and extends the lease.

One fact about the server's clock comes from upstream decision 0026 ("Open point 7: the source"), not `http-api.md`: its clock is anchored monotonic (T55), so after a host suspend that the monotonic clock does not count, its `expires_at` stamps fall behind true time. The hand-back cites it from 0026.

**Constraints:**

- Structured concurrency only (decision 0012, and 0018's ruling on whose task group the helper uses):
  - no detached tasks;
  - the renew loop lives in the task group 0018 chose;
  - every task the helper starts has finished when the `async with` exits, and the helper never cancels a task it did not start, other than the body it wraps, through a cancel scope around that body;
  - cancellation and timeouts use anyio cancel scopes.
- The release on exit runs in a shielded cancel scope, bounded by `anyio.move_on_after` with the bound 0018 chose.
- No mocks (decision 0011). Timing is driven through the injectable interval or clock that 0018 chose, against respx2 only. The renew and release wire contracts are ticket 07's Pact interactions (decisions 0008 and 0009). There are no real sleeps beyond a small bound, and every test runs on asyncio and trio.
- Follow decision 0018 and the spec. Confirm or amend the helper part of `docs/specs/` first on this branch, and say so in the hand-back if it changed.
- Do not weaken `tests/test_structured_concurrency.py`. Today its AST check covers only `anyio.run`, and nothing checks task groups statically. If the helper needs a static rule, such as "no task group outside an `async with`", add it there with a positive control.
- Do not depend on or copy from biscuit-games-tooling. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 07 (Renew and release). If decision 0018 has the helper offer ack or nack on what it yields, ticket 06 blocks this ticket too. Ticket 01's hand-back flags that, and the maintainer adds the edge here and in the README.

**Status:** done (rework). It was implemented test-first, design-reviewed three times and hand-back-reviewed five times. At `b1e34f0`, the manager's gates pass and all eight fail-then-pass mutations are killed. PR #25 waits for the maintainer's merge, which is the sign-off. The sections after "Rework" record the first design, which PR #25 first implemented and which the rework replaces. Keep them as history; the rework criteria below are what count now.

## Rework (maintainer ruling 2026-12-17)

The maintainer reviewed PR #25 before merging it and found the `hold_lease` interface too complicated. The caller has to pass a task group, a `LeaseHoldPolicy` and `initial_expires_at`, call `renew` before holding a recovered lease, and handle `ExceptionGroup` outside the task group. They still have to call `client.ack(lease_id, consumer_id, pocket_key, record_key)` by hand. The helper is a convenience: it should hide incidental complexity, and callers who want full control already have the route methods. The maintainer chose to rework this PR rather than merge it and follow up, and to make leases live objects.

### Target API

```python
result = await client.acquire_lease("c1", limit=10) # Batch | NoPocket (was client.pull)
if isinstance(result, Batch):
    try:
        async with result.hold():                   # no task group, no policy
            for record in result.records:
                await result.ack(record)
            more = await result.pull(10)            # more records under the same lease
    except LeaseLostError: ...                      # renewal failed; the body was cancelled
    except LeaseReleaseError: ...                   # exit release failed or timed out
    else:
        fate = result.release_result

lease = await client.get_lease("c1")                # recovery: the same shape, no renew first
if lease is not None:
    async with lease.hold(): ...
```

### Rework behaviour

- **`client.pull` becomes `client.acquire_lease`** (maintainer, 2026-12-17). The route and its CLI command stay `pull`, because the CLI keeps one command per route. Rename the library method, its tests, and every place docs, specs and `cli.py` call it.
- **Live `Batch` and `Lease`.**
  - `acquire_lease` returns a live `Batch` and `get_lease` a live `Lease`, each bound to the client that made it. They share one private base. That base reaches the client through a `Protocol` of lease operations, so `_types.py` never imports `_client.py`.
  - The manager's sketch passes mypy: a frozen slots dataclass with `repr=False, compare=False` fields for the operations and a small mutable live state.
  - Read-only public attributes:
    - `lease_id`, `consumer_id` (new), `pocket_key`, `records`;
    - `expires_at`, updated from every ack, nack and renew reply;
    - `release_result`, `None` until a release succeeds.
  - Equality and `repr` cover the data fields, `expires_at` included, and never the client or the live state.
  - Methods, each delegating to the existing route method and updating `expires_at` from the reply:
    - `ack(record)` and `nack(record)` take a record from this lease's `records` and use its `record_key` and the lease's `pocket_key`;
    - `pull(limit)`, which pulls more under the same lease, appends the new records to `records`, refreshes `expires_at` and returns the new records. A reply with a different `lease_id`, or `no_pocket`, means the held lease has ended. Define that outcome in the spec, flag it for the design review, and never drop the newly claimed lease silently. It is a live `Batch` the caller must get;
    - `renew()`;
    - `release()`, which stores `release_result`;
    - `hold()`.
  - `NoPocket` is unchanged, and so are the other route methods on `PachinkoClient`, as the low-level API. The CLI still renders the same output.
- **`hold()`.** An async context manager.
  - **Task group:** it owns an anyio task group scoped to the `async with`, and the renew task runs in it. No task outlives the block, and the caller passes no task group.
  - **Renewal:** it renews in the background and cancels the body when renewal fails fatally. Keep 0018 §8's structure: start with `renew_scope` unshielded, then shield it at once, with no checkpoint. The body runs in its own `body_scope`. Cleanup has two shielded blocks: stop the renew task, then run a bounded release.
  - **Exit release:** it releases on exit under a shield with a bound. It skips the release when the lease was already released, including by the body calling `lease.release()`, which is now allowed, or when renewal proved the lease ended (`LeaseNotActiveError` or `LeaseNotYoursError`).
  - **Errors:** the caller never sees an `ExceptionGroup` the helper's task group made. They see the body's own exception object, including a group the body raised itself; or a plain `LeaseLostError` or `LeaseReleaseError`; or their own cancellation or `fail_after` timeout. 0018 §8's precedence table and notes still decide which error wins.
  - **Re-entry:** `hold()` cannot be re-entered while held. It raises `InvalidArgumentError` on a lease that is already released, and on a second object for a lease id the same client already holds. The client keeps the set of lease ids it holds.
  - **Closed client:** on a closed client, entering `hold()` raises `ClientClosedError`, as 0018's lifecycle has it for `hold_lease`.
- **Renew timing comes from the lease, with no request on entry.**
  - On each `expires_at` received (the object's own, then every reply), estimate the remaining time as `expires_at` minus the local wall clock, and count it down on the monotonic clock.
  - Renew when half of it has passed (at once when it has already passed). Keep `expires_at` rising only: a stale reply that arrives after a newer one never moves it back.
  - A reply from an ack, nack, pull or renew restarts the countdown.
  - Keep a 1 s minimum gap between renews.
  - The manager simulated this with a 300 s TTL over 30 minutes:
    - no skew: a renew every 150 s;
    - an ack every 20 s: no renews at all;
    - service clock 200 s ahead: every 250 s, still safe;
    - 299 s ahead: every 299.5 s, a 0.5 s margin;
    - 301 s ahead: the lease is lost;
    - 200 s behind: every 50 s;
    - 400 s behind: every 1 s, held to the minimum gap;
    - a 10 s TTL renews every 5 s, and a 3 s TTL every 1.5 s.

    Record two known limits: a service clock more than a TTL ahead of the client loses the lease, and one more than a TTL behind renews once a second.
  - The service sends no TTL and no current time (`http-api.md` at `2df967e` and on `quint-spec`). The default `--lease-ttl-ms` is 300000.
- **Retries:**
  - Retry `TransportError`, `TransportTimeoutError` and `RequestTimeoutError` with backoff until the estimated expiry. Each attempt is bounded.
  - The fatal set (including `ClientClosedError`, ruling 2026-12-12) and the release-skip rule are as 0018 §8 has them.
  - The timing constants are private.
- **Removed from the public API:** `PachinkoClient.hold_lease`, `HeldLease`, `LeaseHoldPolicy` and `DEFAULT_LEASE_HOLD_POLICY`.
- **Kept:** `LeaseLostError` and `LeaseReleaseError`.
- **Cause class name (round 5, also ruled 2026-12-17).** `LeaseLostError` reads `Lease {id} for consumer {consumer!r} was lost ({name}); see the cause attribute.` `LeaseReleaseError` reads `Exit release for lease {id} (consumer {consumer!r}) failed ({name}); see the cause attribute.` The timed-out message is unchanged. `{name}` comes from this helper, exactly as written:

  ```python
  _TYPE_NAME_DESCRIPTOR = type.__dict__["__name__"]
  _MAX_CAUSE_NAME_LENGTH = 128
  _UNNAMED_CAUSE = "<unnamed exception class>"

  def _safe_cause_class_name(cause: BaseException) -> str:
      """Return the cause's real class name as an exact, printable `str`, never raising."""
      name = str.__str__(_TYPE_NAME_DESCRIPTOR.__get__(type(cause)))
      if len(name) > _MAX_CAUSE_NAME_LENGTH or not str.isidentifier(name):
          return _UNNAMED_CAUSE
      return name
  ```

  Do not simplify it. Each simpler form brings HB3-A1 or HB3-A2 back:
  - `type(cause).__name__` runs a metaclass property;
  - `str(name)`, an f-string or `name.isidentifier()` runs a `str` subclass's overrides.

  The manager probed it on Python 3.11–3.15 against a raising metaclass `__name__`, a `str`-subclass `__name__` that raises in `__str__`, `__format__`, `__repr__`, `__len__` and `isidentifier`, a newline, an ANSI escape and a 10,000,000-character name.
- **Test seam:** tests drive the wall clock, the monotonic clock and sleep through a private seam, never through a public signature. `respx2` is the only HTTP double, and there are no mocks.

### How the manager's probe unwrapped the task group's errors

The manager ran this design on Python 3.11–3.15, on asyncio and trio, with anyio 4.16.0 and trio 0.35.0. All of these gave the same result in all ten runs:

- the body returns;
- the body raises `ValueError`, and the caller gets the same object with `__context__` `None`;
- an outer `move_on_after` fires, and the outer scope catches it;
- `fail_after` fires outside the helper or inside it, and the caller gets `TimeoutError`;
- the lease is lost, and the caller gets `LeaseLostError`;
- the lease is lost and the body raises during cancellation, and the caller gets `ValueError` with a note;
- the body raises its own `ExceptionGroup`, and the caller gets the same object;
- the scope is cancelled on entry, the body never runs, and the scope catches it;
- an outer cancel and a loss arrive together.

The shape:

- **`__aenter__`:**
  1. `tg = anyio.create_task_group()`; `await tg.__aenter__()`.
  2. `await tg.start(renew)`. If that raises, pass the exception to `tg.__aexit__` and re-raise the original.
  3. `renew_scope.shield = True`.
  4. `body_scope.__enter__()`.
- **`__aexit__`:**
  1. If `body_scope.__exit__(...)` swallows, the body exception becomes `None`.
  2. In a shielded block, cancel `renew_scope` and wait for `renew_done`.
  3. `await tg.__aexit__(...)`, passing the body exception or `None`. Catch `BaseExceptionGroup` and accept it only when its single top-level child is the body exception itself, or, on trio, a group rebuilt from the body's own group with the same leaves by identity. Otherwise re-raise it. Comparing flattened leaves wraps a caller's group twice, and following the children further down misses trio's rebuilt group.
  4. Run the bounded release, shielded, outside the task group.
  5. Resolve per 0018 §8, then `checkpoint_if_cancelled()` when the body returned normally.

Keep the current `try`/`finally` with `sys.exception()` around `body_scope.__exit__`, and run the task-group exit and the release in that `finally`. The manager probed the mixed `Cancelled` + `ValueError` case: a body whose inner task group child raises during a lease-loss cancellation.

- **Trio:** `body_scope.__exit__` raises the stripped `ExceptionGroup([ValueError])`.
- **Asyncio:** the inner group has already dropped the `Cancelled`.
- **On both:** the caller gets that same `ExceptionGroup([ValueError])` with the lease-lost note, and the release ran.

With an outer cancel instead, the body's own mixed group passes through unchanged, as it would without `hold()`. Test both.

### Rework criteria

Each criterion is a test on both backends.

- [x] Entering `hold()` with an `expires_at` far off sends no request. With one near or past, it renews at once.
- [x] Every renew is sent at half the measured remaining time. An ack or nack reply pushes the next renew out. Renews never come closer together than the minimum gap.
- [x] A body that returns normally is released exactly once. A body that called `lease.release()` gets no second release.
- [x] A body that raises gives the caller the same exception object, never an `ExceptionGroup` the helper made. A group the body raised comes back as the same object.
- [x] Outer cancellation and `fail_after`, outside and inside the block, still deliver. The release still runs, shielded and bounded.
- [x] A fatal renew error and retry exhaustion each cancel the body and give the caller a plain `LeaseLostError`, and the release is skipped or sent per 0018 §8. Retries stop at the estimated expiry.
- [x] An exit release that fails or times out gives a plain `LeaseReleaseError` within its bound. Each of the eight 0018 §8 precedence rows is still covered.
- [x] No task outlives the `async with` on any path, and a scope cancelled on entry leaks nothing.
- [x] `lease.pull` appends the new records and refreshes `expires_at`. A reply with a different `lease_id` or `no_pocket` gives the outcome the spec defines, and the new lease is never dropped. `hold()` on a second object for a lease already held raises `InvalidArgumentError`.
- [x] `lease.ack`, `nack`, `renew` and `release` delegate to the route methods and update `expires_at`. `consumer_id` is set by `acquire_lease` and `get_lease`.
- [x] The guarded cause class name holds against every hostile cause above, for both error types. A test fails if the helper becomes `str(name)`. The body exception's note names the renew cause class when the body raises and renewal is lost.
- [x] The README example above runs as a test against `respx2`.

### Rework surface and decisions

- [x] New decision `docs/decisions/0021-live-leases-and-hold.md` (Accepted, 2026-12-17). It amends 0012 to allow a library-owned task group scoped to one `async with`. It supersedes these parts of 0018:
  - §8 on `hold_lease`, the yielded handle and the policy rows;
  - the `hold_lease` validation rows;
  - the `hold_lease` lines in the client lifecycle;
  - the renew-first recovery rule;
  - the frozen-dataclass rows for `Batch` and `Lease`;
  - the `pull` method name;
  - the statement that `expires_at` is not comparable with the local wall clock. 0021 keeps the 0026 caveats about wall-clock error at start and suspends, and adds the skew limits above. Do not edit 0018 or 0019. Update the decisions index, the `AGENTS.md` concurrency rule and implemented list, and `README.md`.
- [x] Spec first: rewrite `docs/specs/helper.allium` for `hold()`, and add `consumer_id` and the lease methods to the client spec. `just spec-gate` stays green (inside `just check` at `b1e34f0`: `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`).
- [x] `__all__`, `tests/test_api.py`, `scripts/wheel_smoke.py`, the `tests/test_refusals.py` allow-list and `tach.toml` all match the new surface, and ticket 08's names stay.
- [x] `tests/test_structured_concurrency.py`: narrow the `create_task_group` rule to allow exactly the `hold()` site, with positive and negative controls. Leave `tests/conftest.py`'s both-backends audit alone.
- [x] Update snapshots only with `just snapshots`. `just check` passes. At `b1e34f0`, the manager's `just snapshots` left no diff, and `just check` passed with all steps green, 2950 tests and 98.05% coverage.
- [x] In the hand-back, propose a follow-up ticket: client-side tracking of consumers and outstanding leases. It would warn about or refuse a second `acquire_lease` for a consumer that already holds a live lease in this process, because another task pulling for the same consumer can lose or delay work. The maintainer asked for this, as a follow-up.
- [x] Commit the spec, the decision and a rework test plan (`### Rework test plan` below this section) first, then stop for the manager's `design` review.

### Rework test plan

#### Spec and decision changes (Phase 1, updated through all three design reviews: `0f883dd4ba44b8c80a26ee7fef1cb26918deaf8f`, `c3b4f28e84fdf4dd3559305b65692fedb38451e7`, `ae426be18941ac58b873701d596387e52f603f7b`)

- **New decision record:** [`docs/decisions/0021-live-leases-and-hold.md`](../../../docs/decisions/0021-live-leases-and-hold.md) (Accepted, 2026-12-17; updated 2026-12-18 with all three design-review rounds and the `lease.pull()` ruling), registered in [`docs/decisions/README.md`](../../../docs/decisions/README.md). Amends [decision 0012](../../../docs/decisions/0012-structured-concurrency.md) (allowing one library-owned task group scoped strictly to `Batch.hold()` / `Lease.hold()` in `src/pachinko_client/_hold_lease.py`) and explicitly supersedes the seven items of [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) listed above without editing `0012`, `0018`, or `0019`. Cites [BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115) for the unfenced-pull workaround.
- **Specifications updated spec-first:**
  - [`docs/specs/wire.allium`](../../../docs/specs/wire.allium): declares shared `LeaseLostError` and `LeaseReleaseError` (keeping the spec import DAG strictly acyclic across `lease.allium` and `helper.allium`), drops `LeaseEndedError`, adds `mismatched_pull_pocket_key` to `ProtocolError.reason`, and aligns comments with decision 0021.
  - [`docs/specs/helper.allium`](../../../docs/specs/helper.allium): rewritten for `Batch.hold()` / `Lease.hold()`, removing `PachinkoClient.hold_lease`, `HeldLease`, `LeaseHoldPolicy`, `DEFAULT_LEASE_HOLD_POLICY`, and `SleepCallable`; modelling one tracking-rollback `finally` wrapping Shielded block 1 (`renew_scope.cancel()` + `renew_done.wait()` only), unshielded `tg.__aexit__` (`(None, None, None)` when `body_exc is None`, top-level `[c for c in tg_exc.exceptions if not isinstance(c, cancelled_cls)]` filter — never `split` — when `body_exc is not None`), and Shielded block 2 bounded release outside `tg` + notes, with Step 4 precedence resolution AFTER the outer `try`/`finally` (M1, M2, M3=A1=N1, N2, N3, N4, N6); `__aenter__` rollback in `try`/`except`/`finally`; per-object `anyio.Lock` acquired outside `move_on_after`, never rescheduling a due renew while `expires_at` is unchanged (N2), post-attempt `ended_on_service`/`release_result` re-check before recording loss (N3), explicit `renew()` locked and `release()` rejected pre-wire on released/ended objects (N6), persisting `ended_on_service` on `409`/`403` across background renew (body & shutdown windows) and all five explicit actions, equal-`expires_at` recomputation after successful background renew, Round 5 guarded cause class name, client `held_lease_ids` tracking, and all eight 0018 §8 precedence rows.
  - [`docs/specs/lease.allium`](../../../docs/specs/lease.allium): renamed `PachinkoClient.pull` -> `PachinkoClient.acquire_lease` (CLI command stays `pull`); added `consumer_id` and `release_result` to live `Batch` and `Lease`; added `LiveBatchSurface` and `LiveLeaseSurface` with guarded check-order rules (`RejectUnbound*Action` when `session = null`, `RejectInvalid*Action` only when bound to an open client), N8 `isinstance`-before-membership and unmutated `HeldRecord` snapshots, per-object lock on `renew()`/`release()`/`pull()`, `Release*` and `Observe*ActionConfirmedEnded` guarded on `release_result = null and not ended_on_service` for `pull` and `release` (N5, N6), pre-wire guard on released/ended `pull()` and `release()`, and the 2026-12-18 `lease.pull()` workaround (`LeaseLostError` + best-effort shielded bounded unwanted-lease release).
  - [`docs/specs/client.allium`](../../../docs/specs/client.allium): added `PachinkoClient.held_lease_ids` and `@guarantee ClientHeldLeaseTracking`, updated `ExactPublicLibrarySurface` (45 exports, no new error classes), `StructuredConcurrencyOnAnyio`, `SuppliedHttpClientRules`, `NoAutomaticRouteRetries`, `UniformRefusalDecoder`, and `FailClosedProtocolAndTransportMapping`.
  - [`docs/specs/settle.allium`](../../../docs/specs/settle.allium) and [`docs/specs/renew_release.allium`](../../../docs/specs/renew_release.allium): aligned clock semantics and `hold()` comments with decision 0021.
  - Local `uv run --frozen python scripts/spec_gate.py`: `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`. `just spec-gate`: passed inside the manager's `just check` at `b1e34f0` (see the rework hand-back).

#### Design review resolutions (`0f883dd4ba44b8c80a26ee7fef1cb26918deaf8f`, `c3b4f28e84fdf4dd3559305b65692fedb38451e7`, `ae426be18941ac58b873701d596387e52f603f7b` -> `196f751ae0d27e7d75f449aad2555d1391eca1f9`)

- **Flagged point 1 (2026-12-18 maintainer ruling — `LeaseEndedError` dropped):** No new exported error type. On `lease.pull(limit)`:
  - Different `lease_id`: marks `ended_on_service = True` under the per-object lock (stopping active `hold()` renewal cleanly and skipping exit release for the original lease), releases the lock, releases the unwanted new lease immediately best effort inside a shielded cancel scope bounded by `_RELEASE_TIMEOUT_SECONDS` (`5.0` s), and raises `LeaseLostError(self.lease_id, self.consumer_id, cause)` chained `from cause`, where `cause = LeaseNotActiveError(status_code=409, code="lease_not_active", message=...)` matches the refusal decoder's `409 lease_not_active` shape (verified constructible faithfully in `src/pachinko_client/_errors.py`). If releasing the unwanted lease fails or times out, its `LeaseReleaseError` text is attached to `LeaseLostError` via `add_note(...)`.
  - `no_pocket`: marks `ended_on_service = True`, sends no release, and raises the same `LeaseLostError` chained `from cause`.
  - Workaround cites upstream [BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115).
- **Flagged points 2, 3, 4, 5 accepted:** `Lease.pull(limit)` wraps new records as `HeldRecord(..., mark=Mark.UNSETTLED)` (never mutating existing `HeldRecord` snapshots); `ack`/`nack` check `isinstance` before `record in self.records` and send `{"consumer_id", "record_key"}` with no `pocket_key`; `hold()` yields `self` with the per-object `anyio.Lock`; entry immediate-renew threshold is `remaining_s <= 1.0` s and retry cutoff is `expiry_mono`.
- **All three design-review rounds** (Round 1 `M1=A1=N1`, `A2=N2`, `A3=N5`, `N3`, `N4`, `N6`, `N7`, `N8`, `N9`; Round 2 `M2=N1`, `N2`, `N3`, `A1=N4`, `A2=N5`, `N6`, `N7`; Round 3 `M3=A1=N1`, `N4`, `N2`, `N3`, `N5`, `N6`, `N7`): all incorporated into Decision 0021, the specs, and the test plan below.

#### Module layout, public surface, and Phase 2 file inventory

Internal DAG stays strictly acyclic (zero circular imports under `tach`):

`_errors` <- `_codecs` <- `_types` (shared private `_LiveLeaseBase`, `_LeaseOperations` Protocol, `_LeaseLiveState` with per-object `anyio.Lock`, live `Batch`, live `Lease`), `_refusals` <- `_hold_lease` (`LeaseLostError`, `LeaseReleaseError`, `_safe_cause_class_name`, `_HoldTiming`, `_LeaseHoldContextManager`) <- `_client` (`acquire_lease`, `get_lease`, `_held_lease_ids`, `_hold_timing`, live-op delegation) <- `__init__` <- `cli` (`client.acquire_lease`, CLI `pull` command and JSON output unchanged) <- `__main__`

- **`__all__` (48 -> 45 names; zero new error classes):** removes `DEFAULT_LEASE_HOLD_POLICY`, `HeldLease`, `LeaseHoldPolicy`; keeps `LeaseLostError`, `LeaseReleaseError`, and all ticket 08 names (`PublishRecord`, `BatchPublishOutcome`, `BatchPublishResult`, `decode_payload`). Updated in `src/pachinko_client/__init__.py`, `tests/test_api.py`, and `scripts/wheel_smoke.py` (`REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` already include `_hold_lease.py`).
- **`tach.toml` `expose`:** unchanged (exact 25 names; `cli.py` imports no new symbol and calls `client.acquire_lease`).
- **`tests/test_refusals.py`:** `_sample_exported_errors` and `_ALLOWED_PICKLE_MODULES` (`_codecs`, `_errors`, `_hold_lease`) keep `LeaseLostError` and `LeaseReleaseError` (still matching every exported `PachinkoError` subclass).
- **`tests/test_structured_concurrency.py`:** narrow `find_disallowed_create_task_group_calls` to permit `anyio.create_task_group()` **only** at the single `hold()` call site in `src/pachinko_client/_hold_lease.py` (asserting exact call count `== 1` in `_hold_lease.py`, `0` in every other `src/` file, and only inside `async with` in `tests/` and `scripts/`), with positive and negative controls including **N9(4)** (a second direct or aliased `create_task_group` call inside `_hold_lease.py` fails). `tests/conftest.py` stays untouched.
- **Docs updated in Phase 2 alongside code:** `AGENTS.md` (amended structured-concurrency rule and updated implemented surface), `README.md` (updated status and runnable target-API snippet), and docstrings on `PachinkoClient.acquire_lease`, `PachinkoClient.get_lease`, `Batch`, `Lease`, `MarkResult`, and `RenewResult` (keeping decision 0026's startup-error and host-suspend caveats plus decision 0021's two clock-skew limits including zero retries when >1 TTL behind).
- **Existing tests updated in Phase 2 for rename and `consumer_id`:** `tests/test_pull.py`, `tests/test_lease.py`, `tests/test_pact_lease.py`, `tests/test_renew_release.py`, `tests/test_api.py`; `tests/test_cli.py` and `tests/test_cli_pull.py` verify the CLI `pull` command and root `--help` snapshot stay unchanged.

#### Private test seam and watchdog design

- Tests inject a hand-written `_FakeHoldClock` into `client`'s private `_hold_timing` seam (never via any public parameter): controls `wall_time()`, `monotonic()`, and gate-controlled `sleep(delay)` (recording delays, advancing virtual wall/monotonic clocks deterministically, never spinning in a tight loop, identical renew counts on `asyncio` and `trio`, supporting arbitrary wall-clock skew and host-suspend jumps).
- Real wall-clock sleeps are used **only** where `anyio.move_on_after` must fire (`attempt_timeout = 0.03` s, `release_timeout = 0.03` s via private `_hold_timing`, explained in comments).
- Every stalled-operation, cancellation, body-wait, delayed-shield, mixed-group, race, and shutdown-window test uses an in-test `2.0` s `_watchdog` that unblocks every event/gate and puts `_FakeHoldClock` into pass-through (unblocking all `wait_started` waiters too) before setting `watchdog.fired = True`, so no mutation or failure can hang.

#### Rework criteria mapped to named tests

Every async test runs on both `asyncio` and `trio` through the shared `anyio_backend` fixture against `respx2` only (no mocks).

| Rework criterion | Named tests (file) | What each test proves |
| --- | --- | --- |
| 1. Entering `hold()` with `expires_at` far off sends no request; near or past renews at once | `test_hold_entry_far_expiry_sends_no_immediate_renew` (`tests/test_hold_lease.py`), `test_hold_entry_near_or_past_expiry_renews_at_once` (`tests/test_hold_lease.py`), `test_recovered_lease_from_get_lease_holds_directly_without_renew_first` (`tests/test_hold_lease.py`) | Far `expires_at` (+300 s) enters and returns with 0 renews and 1 exit release; near (+0.5 s, +1.0 s) and past (-5.0 s) renew immediately with zero initial sleep on both `Batch` and recovered `Lease` (superseding 0018's renew-first rule) |
| 2. Renew at half remaining; `ack`/`nack` pushes next renew out; minimum 1 s gap; rising-only `expires_at`; skew simulation including 301 s ahead; equal `expires_at` reply; uncontended half-remaining renew | `test_hold_renews_at_half_remaining_across_ttls_and_clock_skew` (`tests/test_hold_lease.py`), `test_hold_clock_301s_ahead_loses_lease_on_late_renew` (`tests/test_hold_lease.py`), `test_equal_expires_at_reply_recomputes_schedule_without_hammering` (`tests/test_hold_lease.py`), `test_ack_nack_pull_and_renew_push_out_next_background_renew` (`tests/test_hold_lease.py`), `test_hold_enforces_one_second_minimum_renew_gap` (`tests/test_hold_lease.py`), `test_stale_expires_at_reply_never_moves_expiry_backward_or_shortens_wait` (`tests/test_hold_lease.py`) | Verifies exact uncontended half-remaining renew schedule across 300 s, 10 s, and 3 s TTLs plus manager-simulated skews (200 s ahead -> 250 s, 299 s ahead -> 299.5 s, **301 s ahead** -> waits 300.5 s and loses lease with `409` -> `LeaseLostError`, 200 s behind -> 50 s, 400 s behind -> 1 s min gap with 0 retries); verifies equal `expires_at` reply from background renew recomputes half-remaining wait instead of hammering at 1 s; verifies periodic `ack` (every 20 s on 300 s TTL), `nack`, `pull`, and `renew` push out the countdown; verifies 1 s min gap and rising-only `expires_at` |
| 3. Normal return released once; body calling `lease.release()` gets no second release; failed/duplicate `release()`; renew/release/pull lock races (both lock-acquisition orders), lock outside `move_on_after`, no rescheduling of a due renew when `expires_at` unchanged, post-attempt ended re-check | `test_normal_return_renews_and_releases_exactly_once_for_batch_and_lease` (`tests/test_hold_lease.py`), `test_body_calling_lease_release_skips_exit_release_and_stops_renewal` (`tests/test_hold_lease.py`), `test_failed_in_body_release_leaves_release_result_none_and_keeps_renewing` (`tests/test_hold_lease.py`), `test_second_release_or_release_on_ended_raises_invalid_argument_before_wire` (`tests/test_hold_lease.py`), `test_in_body_release_and_background_renew_serialised_both_lock_acquisition_orders` (`tests/test_hold_lease.py`), `test_in_body_pull_and_background_renew_serialised_both_lock_acquisition_orders` (`tests/test_hold_lease.py`), `test_explicit_renew_takes_per_object_lock_against_background_renew` (`tests/test_hold_lease.py`), `test_lock_held_longer_than_attempt_bound_never_causes_spurious_timeout` (`tests/test_hold_lease.py`), `test_pull_extending_expiry_while_renew_waits_for_lock_skips_immediate_renew` (`tests/test_hold_lease.py`), `test_lock_held_across_due_time_without_expiry_advance_sends_renew_immediately` (`tests/test_hold_lease.py`), `test_retry_waiting_for_lock_past_expiry_stops_after_lock_without_sending` (`tests/test_hold_lease.py`), `test_unlocked_ack_409_and_inflight_renew_409_exits_normally_when_body_catches_ack` (`tests/test_hold_lease.py`) | Normal exit sends exact 1 release populating `lease.release_result` (`PocketFate.QUEUED`/`IDLE`, owned/supplied client, path prefix); in-body `lease.release()` stops renewal and skips exit release; second `release()` or `release()` on ended object raises `InvalidArgumentError` before wire and never alters existing `release_result`; transient in-body `release()` failure leaves `release_result is None`, renewal continues, exit release runs; gated `respx2` race tests verify both lock-acquisition orders for `release`/`pull`/`renew` vs background `renew`; lock wait longer than `attempt_timeout` (`0.03` s) never triggers `TransportTimeoutError`; `pull()` extending `expires_at` while `_renew_loop` waits skips immediate renew; transiently failing `release()`/`pull()` or same-`expires_at` `pull()` holding lock across due time sends renew immediately once lock is free; retry waiting on lock past `expiry_mono` stops post-lock without sending; unlocked `ack()` + in-flight renew both getting `409` lets a body catching `ack()`'s refusal exit normally with `release_result = None` and no `LeaseLostError` |
| 4. Body exception returns same object (never helper `ExceptionGroup`, `__context__ is None`); body's own `ExceptionGroup` returns same object; step 4 outside `finally` preserves stripped remainder; body's own mixed group under outer cancel unchanged (M3=A1=N1) | `test_body_exception_returns_exact_object_with_no_context_and_runs_release` (`tests/test_hold_lease.py`), `test_body_exception_group_returns_exact_same_object` (`tests/test_hold_lease.py`), `test_mixed_cancelled_and_value_error_on_lease_loss_and_outer_cancel` (`tests/test_hold_lease.py`), `test_body_own_mixed_group_under_outer_cancellation_returns_unchanged` (`tests/test_hold_lease.py`) | Proves `caught is original` and `caught.__context__ is None` for `ValueError`; proves `caught is body_group` (exact identity, never wrapped twice on asyncio or trio); proves inner-task-group `ValueError` during lease loss returns stripped `ExceptionGroup([ValueError])` (not discarded by a `return` in `finally`) with lease-lost note (naming cause class) and ran release on both backends; proves body raising its own mixed `[Cancelled, ValueError]` group under outer cancel returns the body's group unchanged (never helper's task-group wrapper, M3 top-level filter) |
| 5. Outer cancellation and `fail_after` (outside and inside) deliver; pending outer cancellation during exit with body exception vs normal return (M2=N1); `tg.__aexit__(None, None, None)` when `body_exc is None` (N4); shielded bounded release runs (M1, N3, N6) | `test_outer_cancellation_runs_shielded_release_and_propagates` (`tests/test_hold_lease.py`), `test_outer_cancel_at_tg_exit_still_runs_bounded_release_and_clears_tracking` (`tests/test_hold_lease.py`), `test_outer_cancel_pending_when_body_raises_delivers_body_exc_then_outer_cancel` (`tests/test_hold_lease.py`), `test_outer_cancel_pending_when_body_returns_delivers_outer_cancel_after_release` (`tests/test_hold_lease.py`), `test_outer_move_on_after_cancels_cleanly_and_runs_release` (`tests/test_hold_lease.py`), `test_fail_after_outside_and_inside_hold_delivers_timeout_error_and_releases` (`tests/test_hold_lease.py`), `test_delayed_shield_keeps_renewing_while_body_drains_under_outer_cancellation` (`tests/test_hold_lease.py`), `test_outer_cancel_and_lease_loss_arriving_together` (`tests/test_hold_lease.py`) | Covers direct outer cancel (**Mutation 1**, release stub awaits `checkpoint()`), outer cancel arriving right at unshielded `tg.__aexit__` (proving `finally` runs Shielded block 2 release and clears `_held_lease_ids`/`is_held`), **M2(a)** body cancels outer scope then raises `ValueError` (caller gets exact `ValueError`, release ran, outer scope delivers at next checkpoint afterwards), **M2(b)** body cancels outer scope then returns normally (release ran, outer scope catches cancellation, nothing after block runs), outer `move_on_after`, `fail_after` outside and inside `hold()` delivering `TimeoutError` after shielded release, delayed shielding (**Mutation 3**), and simultaneous outer cancel + lease loss |
| 6. Fatal renew & retry exhaustion cancel body -> plain `LeaseLostError`; release skip per 0018 §8; confirmed end persisted in both windows; retries stop at estimated expiry with edge cases | `test_renew_fatal_lease_not_active_cancels_body_skips_release_and_raises_lease_lost` (`tests/test_hold_lease.py`), `test_renew_fatal_lease_not_yours_cancels_body_skips_release_and_raises_lease_lost` (`tests/test_hold_lease.py`), `test_confirmed_lease_end_persists_across_body_and_shutdown_windows_blocking_second_hold` (`tests/test_hold_lease.py`), `test_renew_other_fatal_errors_and_client_closed_are_fatal_and_run_release` (`tests/test_hold_lease.py`), `test_renew_retries_transport_and_408_with_backoff_and_recovers` (`tests/test_hold_lease.py`), `test_renew_retries_stop_at_estimated_expiry_and_run_release` (`tests/test_hold_lease.py`), `test_renew_attempt_timeout_produces_retryable_transport_timeout` (`tests/test_hold_lease.py`), `test_renew_past_expiry_and_clock_behind_drops_retries_to_none` (`tests/test_hold_lease.py`), `test_renew_retry_uses_current_expiry_rechecks_after_backoff_and_never_passes_non_positive_bound` (`tests/test_hold_lease.py`), `test_inflight_renew_failing_during_exit_shutdown_still_raises_lease_lost` (`tests/test_hold_lease.py`) | Covers `409 lease_not_active` (**Mutation 2**), `403 lease_not_yours`, confirmed `ended_on_service` persisted in BOTH body window and shutdown window (blocking a second `hold()`, `pull()`, and `release()` with `InvalidArgumentError`, 0 tasks, 0 requests), other fatal refusals/`ProtocolError`/`ClientClosedError` (pre-attempt & in-flight R1)/foreign `Exception`, exponential backoff stopping before `expiry_mono`, >1-TTL-behind zero-retry regime, retry edge cases (extension during in-flight attempt, backoff, or lock wait counts immediately; post-backoff and post-lock expiry re-checks stop cleanly; `move_on_after` never given `<= 0`; `cause` is always last real attempt exception), per-attempt timeout (`0.03` s) vs `renew_scope` cancel, and shutdown-window fatal renew |
| 7. Exit release failure/timeout -> plain `LeaseReleaseError` within bound; all 8 precedence rows covered (including skipped-release normal exit after any observed end) | `test_exit_release_failure_raises_plain_lease_release_error` (`tests/test_hold_lease.py`), `test_exit_release_timeout_exits_within_bound_and_raises_lease_release_error` (`tests/test_hold_lease.py`), `test_precedence_all_eight_rows_and_checkpoint_if_cancelled` (`tests/test_hold_lease.py`), `test_cancellation_only_base_exception_group_treated_as_outer_cancellation` (`tests/test_hold_lease.py`) | Covers every release failure class (`409`, `403`, `408`, `503`, transport, `ProtocolError`, `ClientClosedError`, foreign `Exception`), `release_timeout` (`0.03` s + watchdog), and all 8 rows of decision 0018 §8's precedence table (including row 1 with `release_result = None` after `lease.pull()` ending or explicit `ack`/`nack`/`renew`/`release` `409`/`403` caught by the body, `add_note` on rows 4, 6, 7, and `checkpoint_if_cancelled()` on rows 1–4 / skipped on rows 5–7) |
| 8. No task outlives `async with` on any path; scope cancelled on entry or during `tg.start` leaks nothing; single tracking-rollback `finally` covers Shielded block 1 + `tg.__aexit__` + Shielded block 2 (N3, N6) | `test_startup_cancellation_leaks_nothing_and_sends_no_release` (`tests/test_hold_lease.py`), `test_startup_abort_during_tg_start_rolls_back_tracking_and_tg` (`tests/test_hold_lease.py`), `test_tracking_rollback_runs_in_finally_even_on_base_exception_in_release` (`tests/test_hold_lease.py`), `test_no_helper_task_outlives_hold_across_all_paths` (`tests/test_hold_lease.py`) | Covers pre-entry cancelled scope AND abort during `tg.start` / `tg.__aenter__` (proving `tg.__aexit__` rollback, `is_held=False`, `lease_id` discarded from `_held_lease_ids` in `finally`, 0 releases, subsequent `hold()` succeeds); proves exit tracking rollback clears `is_held` and `_held_lease_ids` in `finally` even when exit release raises a `BaseException`; asserts `anyio.get_running_tasks()` restored and `client._held_lease_ids` empty across every exit path |
| 9. `lease.pull` appends records & refreshes `expires_at`; different `lease_id` releases unwanted lease & raises `LeaseLostError` (2026-12-18 ruling); `no_pocket` raises `LeaseLostError`; pull guarded on released/ended; duplicate held `lease_id` raises `InvalidArgumentError` | `test_live_batch_and_lease_pull_appends_records_and_refreshes_expiry` (`tests/test_hold_lease.py`), `test_live_pull_different_lease_id_releases_unwanted_lease_and_raises_lease_lost` (`tests/test_hold_lease.py`), `test_live_pull_no_pocket_marks_ended_and_raises_lease_lost_with_no_release` (`tests/test_hold_lease.py`), `test_live_pull_on_released_or_ended_lease_raises_invalid_argument_before_wire` (`tests/test_hold_lease.py`), `test_live_pull_same_lease_mismatched_pocket_key_raises_protocol_error` (`tests/test_hold_lease.py`), `test_hold_rejects_reentry_duplicate_lease_id_already_released_ended_unbound_and_closed` (`tests/test_hold_lease.py`) | Verifies same-lease append (including `Lease` mapping to `HeldRecord(..., mark=Mark.UNSETTLED)` and `limit=0`); different `lease_id` releasing unwanted lease (shielded, bounded, both succeeding and failing/timing out with `LeaseReleaseError` note attached) and raising `LeaseLostError(cause=LeaseNotActiveError(409, "lease_not_active", ...))` with original exit release skipped; `no_pocket` raising same `LeaseLostError` with 0 releases; pre-wire guard rejecting released/ended `pull()`; `ProtocolError` on mismatched `pocket_key`; and `hold()` entry rejections |
| 10. `lease.ack`, `nack`, `renew`, `release` delegate and update `expires_at`; explicit `409`/`403` inside `hold()` marks ended & skips exit release with no `LeaseLostError`; `consumer_id` set by `acquire_lease` and `get_lease`; uniform check order; equality/`repr` before & after live updates | `test_live_batch_and_lease_delegated_methods_and_expiry_updates` (`tests/test_hold_lease.py`), `test_explicit_live_actions_409_403_inside_hold_mark_ended_skip_exit_release_and_raise_refusal` (`tests/test_hold_lease.py`), `test_live_methods_check_order_unbound_then_closed_then_args_and_state` (`tests/test_hold_lease.py`), `test_live_batch_and_lease_equality_repr_before_and_after_live_updates` (`tests/test_hold_lease.py`), `test_acquire_lease_sets_consumer_id_and_preserves_wire_contract` (`tests/test_pull.py`), `test_get_lease_sets_consumer_id_and_preserves_wire_contract` (`tests/test_lease.py`) | Verifies `ack`/`nack` `isinstance`-before-membership check + wire delegation (exact `{"consumer_id", "record_key"}` body, no `pocket_key`) + rising-only `expires_at` + unmutated `HeldRecord` snapshots; verifies explicit `ack()`, `nack()`, `renew()`, `release()`, and `pull()` answered `409 lease_not_active` or `403 lease_not_yours` inside `hold()` mark `ended_on_service = True`, stop background renewal cleanly, skip exit release, propagate the refusal with NO `LeaseLostError` (and leave `release_result = None` when caught and body returns normally, blocking subsequent `hold()`/`pull()`/`release()` before wire); uniform check order on every live method; equality & `repr` before AND after live updates; unhashable; `FrozenInstanceError` on mutation |
| 11. Guarded cause class name holds against every hostile cause; fails if simplified to `str(name)`; body note names renew cause class | `test_safe_cause_class_name_rejects_hostile_causes_for_both_error_types` (`tests/test_hold_lease.py`), `test_safe_cause_class_name_rejects_hostile_str_subclass_and_fails_if_simplified_to_str` (`tests/test_hold_lease.py`), `test_hostile_cause_in_renew_and_exit_release_never_escapes_or_replaces_body_exc` (`tests/test_hold_lease.py`), `test_body_exception_note_names_renew_cause_class_when_renewal_lost` (`tests/test_hold_lease.py`) | Tests every probed hostile cause (`ValueError(10**5000)`, raising metaclass `__name__`, `str`-subclass `__name__` raising in `__str__`/`__format__`/`__repr__`/`__len__`/`isidentifier`, newline, ANSI escape, 10,000,000-char name, `BaseException`-raising `__format__`) across constructors, background renew, and exit release; verifies `str(name)` mutation fails; verifies row-7 `body_exc.__notes__` names the renew cause class (e.g. `(LeaseNotActiveError)`, `(TransportTimeoutError)`) |
| 12. README example runs as a test against `respx2` | `test_readme_target_api_example_runs_against_respx2` (`tests/test_hold_lease.py`) | Runs the exact `acquire_lease` -> `async with result.hold():` -> `ack` -> `result.pull(10)` -> `result.release_result` and `get_lease` -> `async with lease.hold():` flows from the README / Target API verbatim against `respx2` on both backends |
| Surface, narrowed AST gate, pickle, CLI unchanged | `test_public_all_and_removed_hold_lease_symbols` (`tests/test_api.py`), `test_create_task_group_allowed_only_in_hold_lease_site` (`tests/test_structured_concurrency.py`), `test_all_exported_errors_round_trip_copy_deepcopy_and_pickle` (`tests/test_refusals.py`), `test_cli_pull_unchanged_and_no_hold_command` (`tests/test_cli_pull.py` / `tests/test_hold_lease.py`), `scripts/wheel_smoke.py` | Verifies exact `__all__` (45 names: removed 3 old symbols, kept `LeaseLostError`/`LeaseReleaseError`, zero new error classes, ticket 08 names intact), narrowed AST rule with positive/negative controls (`_hold_lease.py` count == 1; negative control catching a second direct OR aliased `create_task_group` call inside `_hold_lease.py`; other `src/` == 0; non-`async with` in `tests/` caught), copy/deepcopy/pickle round-trip across every exported error, and CLI `pull` / `--help` unchanged |

#### Inline snapshots (decision 0020) and fail-then-pass plan (Phase 2)

- Representative error tests (`LeaseLostError`, `LeaseReleaseError`, `InvalidArgumentError`, `ClientClosedError`) include `snapshot(error_view(err))` beside assertions, populated only via `just snapshots` (or its exact two commands when `just` is unavailable, then verified by manager's `just snapshots`). Root `--help` snapshots in `tests/test_cli.py` stay untouched.
- **Fail-then-pass mutations (run by the manager; results in the rework hand-back under "Rework fail-then-pass mutations"):**
  1. Unshield only Shielded block 2 (`with anyio.CancelScope(shield=False):` around exit release outside `tg`) -> fails `test_outer_cancellation_runs_shielded_release_and_propagates` on both backends.
  2. Swallow fatal renew error in `_record_renew_loss` -> fails `test_renew_fatal_lease_not_active_cancels_body_skips_release_and_raises_lease_lost` on both backends (bounded by 2 s watchdog, no hang).
  3. Remove delayed shield (`self._renew_scope.shield = True` -> `pass`) -> fails `test_delayed_shield_keeps_renewing_while_body_drains_under_outer_cancellation` on both backends (bounded by 2 s watchdog, no hang).
  4. Simplify `_safe_cause_class_name` from `str.__str__(...)` to `str(name)` -> fails `test_safe_cause_class_name_rejects_hostile_str_subclass_and_fails_if_simplified_to_str`.

#### Planned follow-up ticket proposal (Phase 2 hand-back)

Per the maintainer's request, the rework hand-back will propose a follow-up ticket for **client-side tracking of consumers and outstanding live leases**: warning about or refusing a second `acquire_lease(consumer_id, ...)` on a client when that consumer already holds a live lease in the same process, preventing a second task pulling for the same consumer from delaying or losing work.

#### Order of Phase 2 red-green steps

1. **Rename `pull` -> `acquire_lease`, add `consumer_id` & live `Batch`/`Lease` base + methods (`_types.py`, `_client.py`, `cli.py`):** write red tests for live `Batch`/`Lease` attributes, equality/`repr` before and after updates, uniform check order, delegated `ack`/`nack`/`renew`/`release`/`pull` (including per-object lock on `renew()`/`release()`/`pull()`, pre-wire guard on released/ended `pull()` and `release()`, explicit `409`/`403` marking ended, and 2026-12-18 unwanted-lease release + `LeaseLostError`), and `acquire_lease` rename; implement and get `test_pull.py`, `test_lease.py`, `test_pact_lease.py`, `test_cli_pull.py`, and `test_api.py` green.
2. **Rewrite `_hold_lease.py` for `Batch.hold()` / `Lease.hold()` + Round 5 `_safe_cause_class_name`:** write red tests for all 12 Rework criteria, all 8 precedence rows, M1/M2/M3 unshielded `tg.__aexit__` (`(None, None, None)` when `body_exc is None`, top-level cancellation filter when `body_exc is not None`) + Step 4 outside `finally` + single tracking-rollback `finally` covering all three cleanup stages + startup rollback, lock outside `move_on_after` + never rescheduling due renew while `expires_at` unchanged + post-attempt ended/released re-check + lock races (both lock-acquisition orders), confirmed end persisted across body/shutdown/explicit actions, equal-`expires_at` recomputation, clock-skew simulations including 301 s ahead and >1-TTL-behind zero retries, Round 5 hostile causes + `str(name)` kill test, README example, and narrowed `test_structured_concurrency.py` AST controls; implement `_hold_lease.py` and `__init__.py` cleanup to green.
3. **Update docs, `scripts/wheel_smoke.py`, `tests/test_refusals.py`, and snapshots:** update `AGENTS.md`, `README.md`, docstrings, `wheel_smoke.py`, `test_refusals.py`, regenerate inline snapshots via the snapshot commands, run every available offline check, draft the rework hand-back (including the follow-up ticket proposal and `MANAGER TO RUN` markers), commit, push, and hand back.

### Rework design review triage (Astra and Neon at `0f883dd`)

The reviews ran on 2026-12-17 and 2026-12-18. Both reviewers exited 0 and wrote a review, and the worktree was unchanged; Neon used the no-shell form. Below, A is Astra's finding number, N is Neon's, and M is the manager's. Every finding is accepted unless it says otherwise. Fix the decision, the specs and the rework test plan, then stop for a second design review.

- **M1 = A1 = N1 (blocker): the task group is exited inside a shield.** The manager ran 0021 §3 step 2 as written. Exiting `tg` inside shielded block 1 raises `RuntimeError` on asyncio ("Attempted to exit a cancel scope that isn't the current tasks's current cancel scope") and on trio ("Cancel scope stack corrupted"). Use the probed order:
  1. Shielded block 1 cancels `renew_scope` and awaits `renew_done`, and nothing more.
  2. `await tg.__aexit__(...)` runs unshielded.
  3. Shielded block 2 runs the release, outside the task group.

  Put the release, the `_held_lease_ids` and `is_held` cleanup, and the notes in a `finally`, so they still run when `tg.__aexit__` raises a bare `Cancelled` (the outer cancellation that arrives there) or an unexpected group. In `__aenter__`, roll back the tracking and `tg` in a `try` that also covers `tg.__aenter__()` raising, and a startup exception that `tg.__aexit__` wraps.
- **A2 = N2 (major): in-body `release()` or `pull()` races with a background renew.** Serialise them with one `anyio.Lock` per live object.
  - The background renew loop holds the lock for each attempt, not across a backoff sleep. `lease.release()` and `lease.pull()` hold it for their request. `ack` and `nack` do not take it.
  - After the renew loop acquires the lock, it stops cleanly if the lease is released or proven ended.
  - An in-body `release()` that fails transiently leaves `release_result` as `None`. Renewal goes on, and the exit release still runs.
  - Add gated `respx2` tests for both reply orders: release vs renew, and pull vs renew.
- **A3 = N5 (major): a confirmed loss is not persisted.** A renew answered `409 lease_not_active` or `403 lease_not_yours`, in the body window or the shutdown window, sets `ended_on_service` on the object. A second `hold()` on it raises `InvalidArgumentError` with no task and no request. Test both windows.
- **N3 (major): `pull` on a released or ended object goes to the wire.** `lease.pull()` on an object that is released or ended raises `InvalidArgumentError` before sending. Unlike the other lease actions, pull is not fenced by the service.
- **Flagged point 1 (`LeaseEndedError`): rejected by the maintainer on 2026-12-18.** Add no new exported error.
  - When `lease.pull()` is answered with a different `lease_id`, it is a lease the caller never meant to claim. Release it at once, best effort, shielded and bounded by the exit-release timeout. Then mark the object ended and raise `LeaseLostError`. Its `cause` is the same `LeaseNotActiveError` the refusal decoder builds for `409 lease_not_active`; if that cannot be built faithfully, say so in the spec and pick the closest existing error.
  - If releasing the unwanted lease fails, attach its `LeaseReleaseError` text to the `LeaseLostError` as a note.
  - A `no_pocket` answer marks the object ended and raises the same `LeaseLostError` with nothing to release.
  - Drop `LeaseEndedError` from 0021, the specs, `__all__` and the test plan.
  - The pull route carries no lease id. The maintainer asked upstream for a fenced pull in [BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115). Cite it in 0021 as the reason for this workaround.
- **N4 (major): an equal `expires_at` hammers the service.** After every successful background renew, recompute the schedule from the current `expires_at`, even when the reply equals it. Keep the stored `expires_at` rising-only.
- **N6 (major): check order on live methods.** For every live method: an unbound object raises `InvalidArgumentError` first, a closed client raises `ClientClosedError` next, and only then do argument or state checks raise `InvalidArgumentError`. This matches the route methods. The `LeaseEndedError` contract part is moot.
- **N7 (major): retry edge cases.**
  - Take the expiry from the current `expires_at` at every decision, so an extension that arrives while an attempt is in flight counts.
  - Re-check it after waking from a backoff, and stop if it has passed.
  - Never pass a bound of zero or less to `move_on_after`.
  - The cause is the last real exception.
- **N8 (minor): spec drift.** Fix all three:
  - `PrecedenceNormalBodyExit` must allow `release_result = null` when the exit release was skipped;
  - `lease.allium` must state that `HeldRecord` snapshots are not mutated, and that `ack` and `nack` check `isinstance` before membership;
  - known limit 2 must say that retries drop to none in that regime.
- **N9 (minor): test-plan gaps.** Fill all four:
  - a startup abort during `tg.start` that checks the rollback;
  - an in-body release that fails, and the race tests above;
  - the 301 s-ahead skew case and an equal `expires_at` reply, plus equality before and after a live update;
  - a second `create_task_group` call, including an aliased one, inside `_hold_lease.py` as a negative control.
- **Flagged points 2, 3 and 5:** accepted. **Flagged point 4** (yielding `self`) is accepted with the A2 lock fix.

### Rework design review triage, fix round (Astra and Neon at `c3b4f28`)

Both reviewers exited 0 and wrote a review, and the worktree was unchanged; Neon used the no-shell form. M is the manager's finding, A is Astra's and N is Neon's. Every finding is accepted. Fix the decision, the specs and the rework test plan, then stop for a third design review.

- **M2 = N1 (blocker): a pending outer cancellation leaks a group or replaces the body's error.** The manager probed it on Python 3.11 and 3.15: when the body raises while an outer cancellation is pending, `tg.__aexit__(ValueError)` raises `group[ValueError]` on asyncio but `group[ValueError, Cancelled]` on trio.
  - Before the unwrap check, drop the cancellation-class children.
  - Accept the group when exactly one child remains and it is the body exception, or trio's rebuilt group of it (same leaves by identity). Keep the body exception.
  - If `tg.__aexit__` raises a bare cancellation while there is a body exception, keep the body exception too.
  - Dropping the cancellation is safe. The outer scope is still cancelled and delivers again at its next checkpoint; if none comes, the body exception wins, as 0018 §8 rows 5–7 say.
  - The manager ran this rule in all 14 scenarios on Python 3.11–3.15, on both backends, and every one gave the expected result.
  - Add two tests:
    - The body cancels an outer scope and then raises `ValueError`. The caller gets that same `ValueError`, the release ran, and the outer scope delivers afterwards.
    - The same, but the body returns. The outer scope catches the cancellation, and nothing after the block runs.
- **N2 (blocker): step 4 runs inside the `finally`.** A `return` inside `finally` discards the exception in flight, so the stripped remainder from `body_scope.__exit__` would be lost. Run step 4, the precedence resolution, after the outer `try`/`finally` completes, as the current `_hold_lease.py` does.
- **N3 (major): tracking rollback is not in a `finally`.** In `__aenter__` and in `__aexit__`, clear `is_held` and `_held_lease_ids` in a `finally` that runs whatever `tg.__aexit__` or the release raises, including a bare cancellation or a `BaseException`.
- **A1 = N4 (major): the lock protocol.**
  - The renew loop takes the lock outside `move_on_after(attempt_bound)`, so waiting for the lock is never counted as an attempt timeout.
  - After acquiring the lock, it recomputes from the current `expires_at`. If the attempt is no longer due (a `pull`, `ack` or `nack` extended the lease while it waited), it releases the lock and goes back to waiting without sending.
  - On a retry, it recomputes the time left to expiry after acquiring the lock, and stops if the expiry has passed.
  - Add tests for a `release()` or `pull()` that holds the lock longer than the attempt bound, and for a `pull()` that extends `expires_at` while the renew loop waits for the lock (no renew is sent at once).
- **A2 = N5 (major): the formal check order.** Guard `RejectInvalidBatchAction` and `RejectInvalidLeaseAction` in `lease.allium` the same way `helper.allium` now does. Split the unbound rejection from the argument and state rejection, and fire the latter only on a bound object with an open client. They must not overlap `UseUnenteredOrClosedClient` or `UseClientWithClosedSuppliedTransport`.
- **N6 (major): explicit lease actions.**
  - Explicit `lease.renew()` takes the lock, as `release()` and `pull()` do.
  - Any explicit lease action (`ack`, `nack`, `renew`, `release`, `pull`) answered `409 lease_not_active` or `403 lease_not_yours` marks the object ended, stops background renewal cleanly and skips the exit release, then raises the refusal to the body. The body observed the end itself, so this alone causes no `LeaseLostError`.
  - `PrecedenceNormalBodyExit` and `ExitHoldNormalSuccess` cover a normal exit with `release_result = None` after any such observed end.
- **N7 (minor): test-plan gaps.** Fill all three: outer cancellation during the exit after a body exception (M2 above), the lock tests above, and explicit `renew()`/`release()` answered 409 or 403 inside `hold()`.

### Rework design review triage, second fix round (Astra and Neon at `ae426be`)

Both reviewers exited 0 and wrote a review, and the worktree was unchanged; Neon used the no-shell form. M is the manager's finding, A is Astra's and N is Neon's. Every finding is accepted.

Each design round has found narrower faults, and they can now be pinned by tests. So once these fixes are in the decision, the specs and the rework test plan, go straight on to Phase 2, implementing test-first. There is no fourth design review. The next review is the hand-back review of the code, and it covers these fixes too.

- **M3 = A1 = N1 (blocker): do not use `split` to drop cancellations.** `split` also works inside the body's own group. The manager probed it on Python 3.11, 3.13 and 3.15:
  - on trio, a body's own mixed group `[Cancelled, ValueError]` under an outer cancellation comes back as the helper's wrapper;
  - on asyncio, Astra found that splitting a wrapper rebuilds even a body group that holds no cancellation.

  Drop only top-level children that are instances of the cancellation class (`[c for c in tg_exc.exceptions if not isinstance(c, cancelled_cls)]`). Then accept when exactly one child remains and it is the body exception, by identity, or trio's rebuilt group of it with the same leaves by identity. The manager's top-level filter passes all 14 probe scenarios on Python 3.11–3.15, on both backends. Add a test: the body raises its own mixed group under an outer cancellation, and the caller sees the body's group unchanged.
- **N4 (major): no exception to pass.** When there is no body exception, including the outer cancellation case and a cancellation-only group, call `tg.__aexit__(None, None, None)`, as the manager's probe does. Let the original exception or the live outer cancellation propagate unchanged.
- **N2 (blocker): do not reschedule a renew that is due.** After acquiring the lock, never recompute the schedule from the current clocks while `expires_at` is unchanged. Go back to waiting only if `expires_at` advanced since the wait began. Otherwise send at once. Re-anchor only when `expires_at` advances or after a successful background renew. Add tests:
  - a transiently failing `release()` or `pull()`, or a `pull()` that returns the same `expires_at`, holds the lock across the due time, and the renew is sent as soon as the lock is free;
  - an uncontended renew is sent at the half-remaining time.
- **N3 (major): a renew already in flight.** After every background attempt, check `ended_on_service` and `release_result` again before recording a loss. If either is set, stop cleanly with no `LeaseLostError` and do not cancel the body. Add a test: an unlocked `ack()` and an in-flight renew both get `409`, and the body that caught the ack's refusal exits normally.
- **N5 (minor): pull on a released or ended object.** In `lease.allium`, `ObserveBatchActionConfirmedEnded` and `ObserveLeaseActionConfirmedEnded` require `action = pull implies (release_result = null and not ended_on_service)`.
- **N6 (minor): cleanup coverage and a second release.**
  - Use one tracking-rollback `finally` that covers shielded block 1, `tg.__aexit__` and shielded block 2.
  - `lease.release()` on an object that is already released or proven ended raises `InvalidArgumentError` before sending.
  - A failed `release()` never changes an existing `release_result`.
- **N7 (minor): test-plan gaps.** Add the tests named above. Rename "both reply orders" to "both lock-acquisition orders".

### Rework hand-back

#### Rework summary and commits

Rework of PR #25 per the 2026-12-17 and 2026-12-18 maintainer rulings, [decision 0021](../../../docs/decisions/0021-live-leases-and-hold.md), and the updated Allium specs:

- **Phase 1 (Decision 0021, live-lease specs, rework test plan, and three design-review rounds):**
  - `0f883dd4ba44b8c80a26ee7fef1cb26918deaf8f`: added `docs/decisions/0021-live-leases-and-hold.md`, registered it in `docs/decisions/README.md`, rewrote `docs/specs/helper.allium`, updated `docs/specs/{wire,lease,client,settle,renew_release}.allium`, and added `### Rework test plan`.
  - `c3b4f28e84fdf4dd3559305b65692fedb38451e7`: applied Round 1 design-review fixes (`M1=A1=N1`, `A2=N2`, `A3=N5`, `N3`, `N4`, `N6`, `N7`, `N8`, `N9`) and the 2026-12-18 maintainer ruling dropping `LeaseEndedError` in favour of immediate shielded bounded unwanted-lease release + `LeaseLostError` citing [BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115).
  - `ae426be18941ac58b873701d596387e52f603f7b`: applied Round 2 design-review fixes (`M2=N1`, `N2`, `N3`, `A1=N4`, `A2=N5`, `N6`, `N7`).
  - `2a60ca7484ffc1cf1499e6a2b4163b6aada40f1d`: applied Round 3 design-review fixes (`M3=A1=N1`, `N4`, `N2`, `N3`, `N5`, `N6`, `N7`).
- **Phase 2 (Test-first implementation, narrowed AST gate, docs, and hand-back):**
  - `5490cf1b1bce70d43257f656efb97af6546dc8cc` (Milestone 1): renamed `PachinkoClient.pull` -> `PachinkoClient.acquire_lease` (CLI command stays `pull` with unchanged JSON output and `--help` snapshot), added shared `validate_pull_limit` in `src/pachinko_client/_codecs.py`, built live `Batch`/`Lease` base (`_LiveLeaseBase`, `LeaseLiveState`, `LeaseOperations`, `RawPullReply`) in `src/pachinko_client/_types.py` with `consumer_id`, rising-only `expires_at`, `release_result`, unhashable (`__hash__ = None`), 6-field equality/`repr`, and `ack`/`nack`/`pull`/`renew`/`release`, and updated `src/pachinko_client/cli.py` and route/Pact tests (`tests/test_pull.py`, `tests/test_lease.py`, `tests/test_pact_lease.py`, `tests/test_ack_nack.py`, `tests/test_renew_release.py`).
  - `52ede797d596704efd1ed3540d0352370c51fb40` (Milestone 2): rewrote `src/pachinko_client/_hold_lease.py` for `Batch.hold()` / `Lease.hold()` (single `anyio.create_task_group()` site, M1/M2/M3/N2/N3/N4/N6 exit and lock protocol, Round 5 verbatim `_safe_cause_class_name`), removed `PachinkoClient.hold_lease`, `HeldLease`, `LeaseHoldPolicy`, and `DEFAULT_LEASE_HOLD_POLICY` (`__all__` = 45 exports; zero new error classes; `tach.toml` `expose` unchanged at 25), updated `tests/test_api.py` and `scripts/wheel_smoke.py`, narrowed `tests/test_structured_concurrency.py`'s `create_task_group` AST rule strictly to the single site in `_hold_lease.py` with N9(4) positive/negative controls, and implemented all 72 named rework tests in `tests/test_hold_lease.py` (328 collected cases across `asyncio` and `trio`) with inline snapshots generated via the snapshot recipe's commands.
  - Milestone 3 (this commit): updated `AGENTS.md` (implemented list, decision 0021 concurrency amendment, and Codex review focus), `README.md` (status and runnable Target API snippet), and this rework hand-back.

#### Rework review table

| Round | ID | Reviewer / Source | Severity | Summary | Disposition & commit |
| --- | --- | --- | --- | --- | --- |
| Rework design 1 (`0f883dd4ba44b8c80a26ee7fef1cb26918deaf8f`) | `M1=A1=N1` | Manager, Astra, Neon | Blocker | Exit `tg` unshielded between Shielded block 1 and Shielded block 2; wrap Shielded block 2 + tracking rollback in `finally`; cover `__aenter__` failures | Fixed in `c3b4f28e84fdf4dd3559305b65692fedb38451e7` and implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 1 | `A2=N2` | Astra, Neon | Major | One per-object `anyio.Lock` serialising `release()`, `pull()`, and background renew attempts (not `ack`/`nack`, not across backoff) | Fixed in `c3b4f28e84fdf4dd3559305b65692fedb38451e7`; implemented in `5490cf1b1bce70d43257f656efb97af6546dc8cc` & `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 1 | `A3=N5` | Astra, Neon | Major | Persist confirmed `409`/`403` `ended_on_service` in both body and shutdown windows so second `hold()`/`pull()`/`release()` fail before wire | Fixed in `c3b4f28e84fdf4dd3559305b65692fedb38451e7`; implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 1 | `N3` | Neon | Major | Pre-wire `InvalidArgumentError` for `pull()` on released or ended object | Fixed in `c3b4f28e84fdf4dd3559305b65692fedb38451e7`; implemented in `5490cf1b1bce70d43257f656efb97af6546dc8cc` |
| Rework design 1 | Flagged 1 | Maintainer ruling (2026-12-18) | Product | Drop `LeaseEndedError`; on different `lease_id` release unwanted lease (shielded, bounded) and raise `LeaseLostError(cause=LeaseNotActiveError(409, "lease_not_active", ...))`; cite `BiscuitBin/pachinko#115` | Fixed in `c3b4f28e84fdf4dd3559305b65692fedb38451e7`; implemented in `5490cf1b1bce70d43257f656efb97af6546dc8cc` & `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 1 | `N4` | Neon | Major | Recompute schedule after every successful background renew even when `expires_at` equals stored value | Fixed in `c3b4f28e84fdf4dd3559305b65692fedb38451e7`; implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 1 | `N6` | Neon | Major | Uniform check order on every live method: (1) unbound -> `InvalidArgumentError`, (2) closed -> `ClientClosedError`, (3) args/state -> `InvalidArgumentError` | Fixed in `c3b4f28e84fdf4dd3559305b65692fedb38451e7`; implemented in `5490cf1b1bce70d43257f656efb97af6546dc8cc` & `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 1 | `N7` | Neon | Major | Retry edge cases: use current `expires_at`, re-check post-backoff, never pass `<= 0` to `move_on_after`, keep last real exception as cause | Fixed in `c3b4f28e84fdf4dd3559305b65692fedb38451e7`; implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 1 | `N8`, `N9` | Neon | Minor | Spec drift (`release_result = null`, unmutated `HeldRecord`, `isinstance` before membership, zero-retry limit) and test-plan gaps (including N9(4) negative AST control) | Fixed in `c3b4f28e84fdf4dd3559305b65692fedb38451e7`; implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 2 (`c3b4f28e84fdf4dd3559305b65692fedb38451e7`) | `M2=N1` | Manager, Neon | Blocker | Drop cancellation-class children before task-group unwrap check; preserve `body_exc` on pending outer cancellation; add M2(a) and M2(b) tests | Fixed in `ae426be18941ac58b873701d596387e52f603f7b`; refined by `M3` in `2a60ca7484ffc1cf1499e6a2b4163b6aada40f1d`; implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 2 | `N2` | Neon | Blocker | Run Step 4 precedence resolution AFTER the outer `try`/`finally` so stripped `body_scope` remainders are never discarded | Fixed in `ae426be18941ac58b873701d596387e52f603f7b`; implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 2 | `N3` | Neon | Major | Roll back `is_held` and `_held_lease_ids` in `finally` in both `__aenter__` and `__aexit__` even on `BaseException` | Fixed in `ae426be18941ac58b873701d596387e52f603f7b`; implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 2 | `A1=N4` | Astra, Neon | Major | Acquire per-object lock outside `move_on_after(attempt_bound)`; re-check after lock on both initial due attempt and retries | Fixed in `ae426be18941ac58b873701d596387e52f603f7b`; refined by `N2` in `2a60ca7484ffc1cf1499e6a2b4163b6aada40f1d`; implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 2 | `A2=N5` | Astra, Neon | Major | Guard `RejectInvalidBatchAction` / `RejectInvalidLeaseAction` in `lease.allium` on bound + open client | Fixed in `ae426be18941ac58b873701d596387e52f603f7b`; implemented in `5490cf1b1bce70d43257f656efb97af6546dc8cc` |
| Rework design 2 | `N6`, `N7` | Neon | Major / Minor | Explicit `renew()` takes per-object lock; explicit `409`/`403` on any of the 5 live actions marks ended, skips exit release, and raises refusal with no `LeaseLostError`; fill test-plan gaps | Fixed in `ae426be18941ac58b873701d596387e52f603f7b`; implemented in `5490cf1b1bce70d43257f656efb97af6546dc8cc` & `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 3 (`ae426be18941ac58b873701d596387e52f603f7b`) | `M3=A1=N1` | Manager, Astra, Neon | Blocker | Drop only top-level cancellation children (`[c for c in tg_exc.exceptions if not isinstance(c, cancelled_cls)]`), never `split`; add body-own-mixed-group under outer cancel test | Fixed in `2a60ca7484ffc1cf1499e6a2b4163b6aada40f1d`; implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 3 | `N4` | Neon | Major | Call `tg.__aexit__(None, None, None)` whenever `body_exc is None` (including outer cancel and cancellation-only groups) | Fixed in `2a60ca7484ffc1cf1499e6a2b4163b6aada40f1d`; implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 3 | `N2` | Neon | Blocker | Never reschedule a due renew while `expires_at` is unchanged; only return to waiting if `expires_at > anchor.expires_at` | Fixed in `2a60ca7484ffc1cf1499e6a2b4163b6aada40f1d`; implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 3 | `N3` | Neon | Major | Re-check `ended_on_service` and `release_result` after every background attempt before recording a loss (handles unlocked `ack()` + in-flight renew `409` race) | Fixed in `2a60ca7484ffc1cf1499e6a2b4163b6aada40f1d`; implemented in `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework design 3 | `N5`, `N6`, `N7` | Neon | Minor | Guard `Observe*ActionConfirmedEnded` for `pull` on active/unreleased objects; single tracking-rollback `finally` across all 3 stages; pre-wire guard on second/ended `release()`; fill test-plan gaps | Fixed in `2a60ca7484ffc1cf1499e6a2b4163b6aada40f1d`; implemented in `5490cf1b1bce70d43257f656efb97af6546dc8cc` & `52ede797d596704efd1ed3540d0352370c51fb40` |
| Rework hand-back (`a46d488eccef084fa23b6fe31b9b06d1e7162496`) | `A1` | Astra | Major | Failed renew followed by expiry extension could skip the 1 s minimum renew gap | Fixed in this hand-back fix commit (test-first): `_run_renew_cycle` records `last_attempt_mono` after every completed attempt (success or failure) and preserves it on retry resets; added `test_failed_renew_then_short_ack_extension_still_enforces_one_second_minimum_gap` (red before fix, green after on both backends) |
| Rework hand-back | `A2=N4` | Astra, Neon | Major | Shutdown dropped a retryable renew failure instead of delivering `DeliverShutdownRenewExhausted` | Fixed in this hand-back fix commit (test-first): `_run_renew_cycle` and `_wait_retry_backoff` evaluate exhaustion in the shutdown window (`now_mono >= expiry_mono` or `now_mono + delay >= expiry_mono`), recording `LeaseLostError` with `skip_exit_release = False` while still exiting cleanly when retries remain; added `test_inflight_retryable_renew_during_exit_shutdown_follows_exhaustion_spec` across `TransportError`, `TransportTimeoutError`, `RequestTimeoutError`, and non-exhausted shutdown (red before fix, green after on both backends) |
| Rework hand-back | `A3=N2` | Astra, Neon | Major | Unwanted-lease release in `build_pull_lease_lost` was untested under outer cancellation | Fixed in this hand-back fix commit: added `test_live_pull_different_lease_id_unwanted_release_runs_shielded_under_outer_cancel` (`batch`/`lease` x `completes`/`times-out`); verified removing `shield=True` at `_hold_lease.py:386` fails all 8 cases across both backends |
| Rework hand-back | `A4=N1` | Astra, Neon | Major | Startup-abort test raced an unsynchronised cancel and accepted `body_ran = True` | Fixed in this hand-back fix commit: `_renew_loop` anchors and runs `checkpoint_if_cancelled()` before `task_status.started()`; rewrote `test_startup_abort_during_tg_start_rolls_back_tracking_and_tg` to cancel deterministically on the first `wall_time()` call inside `_renew_loop` and unconditionally assert `not body_ran`, `outer_scope.cancelled_caught`, zero releases, empty `_held_lease_ids`, rolled-back `is_held`, and zero leaked tasks |
| Rework hand-back | `N3` | Neon | Major | Late outer cancellation during Shielded block 2 (`checkpoint_if_cancelled()`) was untested | Fixed in this hand-back fix commit: added `test_late_outer_cancel_during_shielded_release_delivers_cancel_across_rows_1_to_4` across precedence rows 1–4; verified removing `checkpoint_if_cancelled()` at `_hold_lease.py:694` fails all 8 cases across both backends |
| Rework hand-back | `N5` | Neon | Major | README test flow 2 did not wait for `LEASE_V7_ALT`'s immediate renew | Fixed in this hand-back fix commit: `test_readme_target_api_example_runs_against_respx2` now configures a fresh `flow2_clock` with watchdog, waits on `flow2_clock.wait_started(1)`, and asserts `alt_renew_route.call_count == 1` and `recovered_lease.expires_at == exp3` |
| Rework hand-back | `N6` | Neon | Minor | `ClientClosedError` before an attempt (closing client while renew sleeps) was untested | Fixed in this hand-back fix commit: added `test_renew_client_closed_before_attempt_is_fatal_with_no_request_or_retry` (`supplied-http-client` and `pachinko-client`), asserting `0` renew requests, `0` retries, `LeaseLostError(cause=ClientClosedError)`, `0` release wire calls, and the `LeaseReleaseError` note naming `(ClientClosedError)` |
| Rework hand-back | `N7` | Neon | Minor | Six needless `# type: ignore` comments in `tests/test_hold_lease.py` | Fixed in this hand-back fix commit: removed all six (`1018`, `3704`, `3960`, `4195`, `4197`, `4205`) using `isinstance` narrowing and `_ack_record`/`_nack_record` helpers |
| Rework hand-back | `N8` | Neon | Minor | Stale `expires_at` wording on `PachinkoClient.ack`, `nack`, and `renew` docstrings | Fixed in this hand-back fix commit: updated `src/pachinko_client/_client.py` `ack`, `nack`, and `renew` docstrings to Decision 0021 wording matching `MarkResult`/`RenewResult`, and extended `test_hold_and_acquire_lease_docstrings_document_clock_skew_and_recovery` |
| Rework hand-back 2 (`0f6b1b4cd7243db7d36f3a93d58be6a58d54892c`) | `A1` | Astra (Neon clean on re-run) | Minor | `_anchor_now()` ran before `task_status.started()` and float division overflowed on `expires_at = 10**400`, losing the error as a `tg.start()` `RuntimeError` with no release | Fixed in `aba7e656ee5dd25e006ebb55da40abb4a0d4172b` (refined by Rework hand-back 3 `A1`/`N1`/`N2`) |
| Rework hand-back 3 (`aba7e656ee5dd25e006ebb55da40abb4a0d4172b`) | `A1` | Astra | Major | One-day clamp also cut `expiry_mono` retry deadline on >24h leases (e.g. 48h lease failing with `408` at hour 25 lost the lease with 23h left) | Fixed in this fix commit (test-first): split `_MAX_ESTIMATED_REMAINING_MS` (100 years, `3_153_600_000_000` ms absurd-value overflow guard for `expiry_mono`/`desired_mono`) from `_MAX_SLEEP_SECONDS` (1 day, `86_400.0` s bound on every individual sleep and `move_on_after`), chunking >1-day waits in `_renew_loop` against the unchanged anchored target; added `test_long_lease_preserves_full_retry_deadline_and_chunks_sleeps_to_one_day` (`48h` at hour 24, `48h` at hour 25, `72h` chunked at hour 36) and updated enormous-expiry tests (all red before fix, green after on both backends) |
| Rework hand-back 3 | `N1` | Neon | Minor | Startup-abort test injected cancel before `is_held`/`tg.__aenter__()` and did not assert `_renew_loop` never anchored | Fixed in this fix commit: moved `get_timing()` in `__aenter__` strictly after `is_held = True`, `held_lease_ids.add(...)`, and `tg.__aenter__()` (before `tg.start`); strengthened `test_startup_abort_during_tg_start_rolls_back_tracking_and_tg` to verify pre-cancelled entry skips `get_timing()`, record `observed_held_ids == frozenset({LeaseId(LEASE_V7)})` at the injection point, assert `wall_time_calls == 0` and `clock.delays == []`, and verify rollback; empirically confirmed both Neon mutations (deleting `_renew_loop` `checkpoint_if_cancelled()` and moving entry `checkpoint_if_cancelled()` below `get_timing()`) fail on both `asyncio` and `trio` |
| Rework hand-back 3 | `N2` | Neon | Minor | Spec and Decision 0021 drift on integer-ms arithmetic, 100-year expiry cap, and 1-day per-sleep bound | Fixed in this fix commit: recorded `max_sleep_seconds` (`86400.0`) and `max_estimated_remaining_ms` (`3153600000000`) in `docs/specs/helper.allium` `config` and updated `ExpiresAtDrivenCadenceAndClockSkewLimits` plus `docs/decisions/0021-live-leases-and-hold.md` Section 4 |
| Rework hand-back 4 (`12c5fe6c73246b2e87166236c5310825dd8ef0be`) | — | Astra, Neon | — | Scoped re-review of A1/N1/N2 fix commit | Clean (no findings) |
| Rework mutation run (`12c5fe6c73246b2e87166236c5310825dd8ef0be`) | `M-wait` | Manager | Minor (test) | With `_update_expires_at` no longer calling `self._cancel_active_wait()`, `test_ack_nack_pull_and_renew_push_out_next_background_renew` hung on `clock.wait_started(2)` instead of failing | Fixed in this test-only commit (no `src/` change): wrapped `test_ack_nack_pull_and_renew_push_out_next_background_renew` and all 11 other previously unbounded `clock.wait_started`/`clock.step`/event-wait tests in `tests/test_hold_lease.py` with `anyio.fail_after(WATCHDOG_BOUND_S)` (`2.0` s); verified the `_cancel_active_wait()` mutation fails cleanly on both `asyncio` and `trio` within seconds without hanging (`359 passed` on `tests/test_hold_lease.py`) |
| Rework hand-back 5 (`c69773257347b678cf48aa3ac6eac8ddd0c5b5a3`) | `A1` | Astra | Minor | The manager's prompt said nothing outside tests changed, but the commit also edits this ticket | Rebutted: the ticket edit is the hand-back row and evidence the triage asked for; no `src/`, spec or decision file changed |
| Rework hand-back 5 | — | Neon | — | Scoped review of the test-only watchdog commit | Clean (no findings) |
| Rework code review (`/code-review high main...HEAD` at `5000659`) | `CR1` | Manager's `/implement` code review | Important | `lease.pull()` answered with a different `lease_id` could release a lease another live object on the same client holds, because the pull route is unfenced | Fixed in `b1e34f04d4a66b9b5b68a52c54b38b97189f925b` (test-first): a lease id this client holds through `hold()` is never released, and `LeaseLostError` gets a note naming it; added `test_live_pull_different_lease_id_skips_release_when_held_by_same_client`; `lease.allium`, 0021 §2 and the Known limits updated |
| Rework hand-back 6 (`b1e34f04d4a66b9b5b68a52c54b38b97189f925b`) | — | Astra, Neon | — | Scoped review of the CR1 fix | Clean (no findings) |
| Rework code-review (`500065955d8f0466026aea98c1447f005b204578`) | `CR1` | `/code-review high` | Important (code) | `lease.pull()` answered with a different `lease_id` released a lease that another live object on the same client already holds | Fixed in this fix commit (test-first): `build_pull_lease_lost` accepts `LiveHoldBindings` (from `_ClientLeaseOperations._hold_bindings()`) and checks `unwanted_lease_id in bindings.held_lease_ids`; when held on this client, skips the release and attaches `"Lease <id> was not released because this client holds it."` to `LeaseLostError` via `add_note(...)` (only unheld unwanted leases are released best effort); updated `docs/specs/lease.allium` (`PullMoreOnBatchDifferentHeldLease` / `PullMoreOnLeaseDifferentHeldLease` and `LiveLeasePullContinuationAndUnfencedWorkaround`), `docs/decisions/0021-live-leases-and-hold.md` Section 2 & Consequences, `_LiveLeaseBase.pull()` docstring, and Known limits below; added `test_live_pull_different_lease_id_skips_release_when_held_by_same_client` (`batch`/`lease` x `first_held=False/True`, 8 cases across `asyncio`/`trio`: failed red on all 8 with `assert 1 == 0` before fix, passed green on all 8 after fix with inline `error_view` snapshot) |

#### Rework hand-back review triage (Astra and Neon at `a46d488`)

The review read `git diff main...HEAD`. Both reviewers exited 0 and wrote a review, and the worktree was unchanged; Neon used the no-shell form. At `a46d488`, `just snapshots` made no change and `just check` passed with 2898 tests and 97.92% coverage. A is Astra's finding number and N is Neon's. Every finding is accepted. Fix them, commit and push. The manager then re-runs the gates, has Astra and Neon review this fix round, and runs every mutation at the final head.

- **A1 (major, code), `_hold_lease.py:611`: a failed renew can skip the minimum gap.** When an expiry extension resets the retries, the cycle returns no completion time. `last_renew_mono` moves on only after a successful renew. Astra's probe saw two renews sent at the same monotonic time on both backends: an immediate renew is in flight, an ack extends the expiry slightly, the renew fails, and the next renew goes out at once. Set the last-attempt time after every attempt, whether it succeeds or fails, and keep it when the retries reset. Add a test for that sequence asserting the 1 s gap.
- **A2 = N4 (major, code against spec), `_hold_lease.py:597`: shutdown drops a retryable failure.** When `renew_scope` is cancelled, `_run_renew_cycle` returns before handling the attempt that just finished, so `DeliverShutdownRenewExhausted` in `helper.allium` can never happen. A retryable failure (`TransportError`, `TransportTimeoutError` or `RequestTimeoutError`) that finishes in the shutdown window with no retries left must record `LeaseLostError` and still send the release (`skip_exit_release = false`). Add a test: enter with the expiry already past, the body returns while the immediate renew is in flight, the renew fails with a transport error, and `hold()` raises `LeaseLostError` after the release.
- **A3 = N2 (major, test), `test_hold_lease.py:3776-3862`: the unwanted-lease release is never tested under cancellation.** Removing its shield leaves every test passing. Cancel the caller's outer scope while that release is in flight (gate the release route), and assert the release still completes, or reaches its bound, before the cancellation is delivered.
- **A4 = N1 (major, test), `test_hold_lease.py:3434-3480`: the startup-abort test accepts either path.** The test races an unsynchronised cancel, and its `body_ran` branch also passes. Make it deterministic: cancel while `tg.start` is waiting for the renew task's `started()`, for example by gating the first fake sleep or the task start. Require that the body never ran, that `_held_lease_ids` and `is_held` were rolled back, and that no release was sent.
- **N3 (major, test): the late-cancellation checkpoint after the exit release is never exercised.** No test cancels the outer scope during shielded block 2. Add one per precedence row 1–4: hold the release route open, cancel the outer scope, then let the release finish. The cancellation must be delivered at exit; the block must not return normally or raise `LeaseReleaseError` or `LeaseLostError`. Removing `checkpoint_if_cancelled()` must make these tests fail.
- **N5 (major, test), `test_hold_lease.py:4827-4914`: the README test does not wait for flow 2's renew.** Use a fresh clock, or wait for an absolute count after flow 1, so flow 2 really waits for the immediate renew. Keep the `LEASE_V7_ALT` renew route and assert it was called once.
- **N6 (minor, test): `ClientClosedError` before an attempt is untested.** Close the client while the renew loop is sleeping. Assert no renew request is sent, there is no retry, and the caller gets `LeaseLostError(cause=ClientClosedError)` with the release behaviour 0018 §8 gives.
- **N7 (minor, test): needless `# type: ignore` comments.** At `test_hold_lease.py:1018`, `3704`, `3960`, `4195`, `4197` and `4205`, narrow with `isinstance` instead, as the file already does elsewhere.
- **N8 (minor, docs): stale wording in `_client.py:895-930`.** The `ack`, `nack` and `renew` docstrings still say `expires_at` is "not comparable with the local wall clock". Replace that with the 0021 wording, as `MarkResult` and `RenewResult` now have.

#### Rework hand-back fix-round triage (Astra and Neon at `0f6b1b4`)

At `0f6b1b4`, `just snapshots` made no change and `just check` passed with 2928 tests and 98.03% coverage. Astra exited 0 with one finding. Neon's first run exited 3 with an empty review, caused by a service-side `NOT_FOUND (code 404)` and not by a denied command. The manager moved its log aside and re-ran it once, as the README says; the re-run exited 0 with no findings. The worktree was unchanged after both runs.

- **A1 (minor, code), `_hold_lease.py:631`: a startup calculation failure is lost.** Accepted. `_anchor_now()` runs before `task_status.started()`, and a decoded `expires_at` such as `10**400` passes the non-negative-integer check but overflows the float arithmetic. `tg.start()` then raises an unrelated "child exited without calling `task_status.started()`" `RuntimeError`, the error is lost, and no release is sent. Astra reproduced this on both backends. Fix it twice over:
  1. Do the schedule arithmetic in integer milliseconds: `remaining_ms = expires_at - wall_ms`. Clamp the wait to a private maximum, such as one day, before converting to float seconds, so no `expires_at` can overflow `_anchor_now()`, `anyio.sleep` or `move_on_after`. Apply the same clamp to every later re-anchor.
  2. Keep `checkpoint_if_cancelled()` before `task_status.started()`, so startup cancellation still aborts cleanly. Compute the first anchor only after `started()`, so any later failure in the loop becomes an ordinary recorded loss: the body is cancelled, the caller gets `LeaseLostError` and the release runs per 0018 §8.

  Add tests on both backends:
  - `hold()` on a lease whose `expires_at` is `10**400` enters, sends no immediate renew, and exits normally with one release;
  - a renew reply with an enormous `expires_at` does not break the loop.

#### Rework hand-back second fix-round triage (Astra and Neon at `aba7e65`)

At `aba7e65`, `just snapshots` made no change and `just check` passed with 2936 tests and 98.03% coverage. Both reviewers exited 0 and wrote a review, and the worktree was unchanged; Neon used the no-shell form. Every finding is accepted.

- **A1 (major, code), `_hold_lease.py:232`: the one-day clamp also cuts the retry deadline.** The clamped value feeds `expiry_mono`, so any expiry beyond a day gets a 24-hour retry deadline. Astra reproduced this on both backends: on a 48-hour lease, a single `408` at hour 25 raises `LeaseLostError` with 23 hours left. 0021 §4 and `RetryUntilEstimatedExpiryAndFatalRule` require retries until the estimated expiry. Keep the two concerns apart:
  - Track the real estimated expiry for every retry and stop decision. Compute it in integer milliseconds, and cap it only as a guard against absurd values: a private maximum of 100 years, so a value like `10**400` cannot overflow.
  - Renew at half the tracked remaining time, as the spec says.
  - Bound each individual sleep or `move_on_after` duration to at most one day. The loop wakes, re-checks against the anchored target and sleeps again, so a long wait is several bounded sleeps and never a changed schedule.
  - Add a test: a 48-hour lease whose first renew, at half the remaining time, fails once with `408` keeps retrying and succeeds. Keep the enormous-expiry tests.
- **N1 (minor, test), `test_hold_lease.py:3941-3990`: the startup-abort test cannot prove the rollback ran.** Make the test show that the cancellation arrived after `is_held` was set and `tg.__aenter__()` ran, for example by recording `get_held_lease_ids(client)` at the injection point. Assert that `_renew_loop` never reached its first anchor (`clock.delays == []`). Both of Neon's mutations must fail the test: deleting `checkpoint_if_cancelled()` in `_renew_loop`, and moving the entry checkpoint below `get_timing()`.
- **N2 (minor, spec drift).** Record the integer-millisecond arithmetic, the expiry guard cap and the one-day bound per sleep in `helper.allium` (its private `config` and `ExpiresAtDrivenCadenceAndClockSkewLimits`) and in 0021 §4, so the formula there matches the code.

#### Rework code-review triage (`/code-review high main...HEAD` at `5000659`)

The `/implement` code review found one important issue. It is accepted.

- **CR1 (important, code), `_types.py:509`: `lease.pull()` can release a lease that another live object on the same client holds.** When the pull reply carries a different `lease_id`, `build_pull_lease_lost` assumes this pull claimed it and releases it. The pull route is unfenced, so the reply can be the consumer's current lease that another task on this client already acquired and holds. Example:
  1. Lease L1 lapses.
  2. Another task calls `acquire_lease("c1")`, gets L2 and enters `L2.hold()`.
  3. The first task's `L1.pull(10)` gets L2 back and releases it under the other worker. That worker's next action gets 409, its body is cancelled, and its records are requeued.

  The 2026-12-18 ruling assumed the pull itself claimed the new lease. When this client already holds that lease id, the premise fails. Fix:
  - If `reply.lease_id` is in this client's held-lease ids, do not release it. Raise the same `LeaseLostError`, with a note saying lease `<id>` was not released because this client holds it.
  - Only a lease this client does not hold is released as the ruling says.
  - A lease shared across clients or processes cannot be detected here. That belongs to the proposed consumer-tracking follow-up ticket; record it in the Known limits.

  Add a test on both backends: two live objects on one client, the first's `pull()` answered with the second's held `lease_id`. No release is sent, the first gets `LeaseLostError` with the note, and the second's `hold()` keeps renewing and exits normally. Update `lease.allium` and 0021 §2 to match.

#### Rework gate and fail-then-pass evidence

- **Builder offline checks (sandbox lacks `just` and `lychee`):**
  - `uv run --frozen ruff format --check src/ tests/ scripts/`: `63 files already formatted`
  - `uv run --frozen ruff check src/ tests/ scripts/`: `All checks passed!`
  - `uv run --frozen mypy src/ tests/ scripts/`: `Success: no issues found in 63 source files`
  - `uv run --frozen tach check && uv run --frozen tach check-external`: `All modules validated!` and `All external dependencies validated!`
  - `uv run --frozen python scripts/check_py_lint.py && uv run --frozen python scripts/check_py_typecheck.py && uv run --frozen python scripts/check_boundaries.py && uv run --frozen python scripts/check_toml.py && uv run --frozen python scripts/secret_scan.py && uv run --frozen python scripts/check_lockfile.py && uv lock --check --offline`: all passed (`0` violations)
  - `uv run --frozen python scripts/spec_gate.py`: `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`
  - `uv run --frozen python scripts/wheel_smoke.py`: sdist, clean API import (without `typer`/`click`/`rich`), and CLI console script + `python -m` all passed
  - `uv run --frozen prek run typos --all-files && uv run --frozen prek run markdownlint-cli2 --all-files && uv run --frozen prek run editorconfig-checker --all-files`: all passed
  - `uv run --frozen pytest tests/test_hold_lease.py` (with `inline-snapshot` enabled): `367 passed` (0 snapshot diffs)
  - `uv run --frozen pytest --inline-snapshot=disable` across the 33 non-`just`-only test files (`test_check_runner`, `test_coverage`, `test_hooks`, `test_policy_checks`, `test_specs`, `test_wheel_smoke` ignored): `2799 passed, 4 skipped` (only the 4 `_just_bin()` tests in `test_audit_workflow.py` and `test_boundaries.py` failed because the sandbox lacks `just`; plus `10 passed` non-`just` cases in `tests/test_specs.py`; `git diff origin/main -- tests/test_cli.py` empty)
  - Offline combined line + branch coverage over `src/pachinko_client` (`coverage run` + `coverage report --rcfile=.coveragerc`, 95% floor): `TOTAL 1637 stmts, 21 miss, 416 branches, 17 brpart -> 98.05%` (`_types.py` 98.98%, `_client.py` 98.28%, `_hold_lease.py` 95.32%, `_codecs.py`/`_errors.py`/`_refusals.py`/`__init__.py` 100.00%, `cli.py` 99.70%)
- **Manager gates at `b1e34f04d4a66b9b5b68a52c54b38b97189f925b`** (`main` at `27a3ee3` is already merged in, so no further merge was needed):
  - `just snapshots`: exit 0, and `git status --short` was empty afterwards (no snapshot diff).
  - `just spec-gate` (a step of `just check`): `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`.
  - `just check`: exit 0, every step passed (secret-scan, lock-check, py-lint, py-typecheck, boundaries, lint, spec-gate, coverage, wheel-smoke); `2950 passed`; coverage `TOTAL 1637 21 416 17 98.05%`; worktree unchanged.
  - Earlier rework heads, each with `just snapshots` leaving no diff:
    - `0f883dd`, `c3b4f28`, `ae426be` and `2a60ca7`: `just check` passed.
    - `5490cf1` (milestone 1): `just check` failed only on the 95% coverage floor (90.50%), as expected before `hold()` and its tests landed.
    - `52ede797d596704efd1ed3540d0352370c51fb40` and `a46d488`: 2898 passed, 97.92%.
    - `0f6b1b4`: 2928 passed, 98.03%.
    - `aba7e65`: 2936 passed, 98.03%.
    - `12c5fe6`: 2942 passed, 98.04%.
    - `c697732`: 2942 passed, 98.04%.

##### Rework fail-then-pass mutations (manager, at `b1e34f04d4a66b9b5b68a52c54b38b97189f925b`)

Each mutation was applied by a script to the exact line given, its target tests were run, the file was restored, and the tests were run again. Every focused `-k` run exits 1, the passing ones included, because the both-backends audit in `tests/conftest.py` reports each deselected test as "did not execute". So the outcome lines are the evidence, not the exit codes. Two-test runs are one test on each backend, and eight-test runs are parametrised cases on each backend. At `12c5fe6`, the mutation now listed as 8 hung on an unbounded wait instead of failing. `c697732` bounded the waits, and every mutation was killed there. The run below, at `b1e34f0`, kills all eight again.

1. **Rework Mutation 1 — unshield only Shielded block 2 (`src/pachinko_client/_hold_lease.py:863`):**
   - Change `with anyio.CancelScope(shield=True):` on line 863 to `with anyio.CancelScope(shield=False):` (leaving Shielded block 1 on line 836 shielded).
   - Target test: `uv run --frozen pytest --inline-snapshot=disable tests/test_hold_lease.py -k test_outer_cancellation_runs_shielded_release_and_propagates` (fails on both `asyncio` and `trio` because `_checkpointing_release` awaits `anyio.lowlevel.checkpoint()`; passes on revert).
   - Output: `2 failed, 365 deselected in 0.79s` mutated; `2 passed, 365 deselected in 0.68s` reverted (KILLED on asyncio and trio).
2. **Rework Mutation 2 — swallow fatal renew error (`src/pachinko_client/_hold_lease.py:480`):**
   - Make `_LeaseHoldContextManager._record_renew_loss` (line 480) return at once (`del cause` / `return` after its docstring).
   - Target test: `uv run --frozen pytest --inline-snapshot=disable tests/test_hold_lease.py -k test_renew_fatal_lease_not_active_cancels_body_skips_release_and_raises_lease_lost` (fails on both `asyncio` and `trio` via the 2 s watchdog without hanging; passes on revert).
   - Output: `2 failed, 365 deselected in 4.74s` mutated (the 2 s watchdog ends each run); `2 passed, 365 deselected in 0.72s` reverted (KILLED on asyncio and trio).
3. **Rework Mutation 3 — remove delayed shield (`src/pachinko_client/_hold_lease.py:790`):**
   - Replace `self._renew_scope.shield = True` on line 790 with `pass`.
   - Target test: `uv run --frozen pytest --inline-snapshot=disable tests/test_hold_lease.py -k test_delayed_shield_keeps_renewing_while_body_drains_under_outer_cancellation` (fails on both `asyncio` and `trio` via the 2 s watchdog without hanging; passes on revert).
   - Output: `2 failed, 365 deselected in 4.80s` mutated (watchdog); `2 passed, 365 deselected in 0.74s` reverted (KILLED on asyncio and trio).
4. **Rework Mutation 4 — simplify `_safe_cause_class_name` to `str(...)` (`src/pachinko_client/_hold_lease.py:46`):**
   - Replace `name = str.__str__(_TYPE_NAME_DESCRIPTOR.__get__(type(cause)))` on line 46 with `name = str(_TYPE_NAME_DESCRIPTOR.__get__(type(cause)))`.
   - Target test: `uv run --frozen pytest --inline-snapshot=disable tests/test_hold_lease.py -k test_safe_cause_class_name_rejects_hostile_str_subclass_and_fails_if_simplified_to_str` (fails with `RuntimeError: simplified str(name) must fail here`; passes on revert).
   - Output: `1 failed, 366 deselected in 0.72s` mutated; `1 passed, 366 deselected in 0.72s` reverted (KILLED; a synchronous test, so it runs once).
5. **Rework Mutation 5 (A3=N2) — unshield unwanted-lease release (`src/pachinko_client/_hold_lease.py:398`):**
   - Change `with anyio.CancelScope(shield=True):` on line 398 to `with anyio.CancelScope(shield=False):`.
   - Target test: `uv run --frozen pytest --inline-snapshot=disable tests/test_hold_lease.py -k test_live_pull_different_lease_id_unwanted_release_runs_shielded_under_outer_cancel` (fails all 8 cases across `asyncio`/`trio` x `batch`/`lease` x `completes`/`times-out`; passes on revert).
   - Output: `8 failed, 359 deselected in 0.95s` mutated; `8 passed, 359 deselected in 0.85s` reverted (KILLED on asyncio and trio).
6. **Rework Mutation 6 (N3) — remove late-cancellation `checkpoint_if_cancelled()` (`src/pachinko_client/_hold_lease.py:714`):**
   - Remove `await anyio.lowlevel.checkpoint_if_cancelled()` on line 714.
   - Target test: `uv run --frozen pytest --inline-snapshot=disable tests/test_hold_lease.py -k test_late_outer_cancel_during_shielded_release_delivers_cancel_across_rows_1_to_4` (fails all 8 cases across `asyncio`/`trio` x rows 1–4; passes on revert).
   - Output: `8 failed, 359 deselected in 0.94s` mutated; `8 passed, 359 deselected in 0.69s` reverted (KILLED on asyncio and trio).

7. **Rework Mutation 7 (manager) — disable the task-group unwrap (`src/pachinko_client/_hold_lease.py:331`):**
   - Replace `return len(remaining) == 1 and _is_rebuilt_body_group(remaining[0], body_exc)` with `return False`, so the helper's task-group group would reach the caller.
   - Target tests: `-k "test_body_exception_returns_exact_object_with_no_context_and_runs_release or test_body_exception_group_returns_exact_same_object or test_body_own_mixed_group_under_outer_cancellation_returns_unchanged or test_outer_cancel_pending_when_body_raises_delivers_body_exc_then_outer_cancel"`.
   - Output: `8 failed, 359 deselected in 0.87s` mutated; `8 passed, 359 deselected in 0.69s` reverted (KILLED on asyncio and trio).
8. **Rework Mutation 8 (manager) — a fresher `expires_at` no longer restarts the countdown (`src/pachinko_client/_types.py:406`):**
   - Remove `self._cancel_active_wait()` from `_update_expires_at`.
   - Target test: `-k test_ack_nack_pull_and_renew_push_out_next_background_renew`.
   - Output at `12c5fe6`: the test hung, killed at 180 s; fixed by `c697732`. At `b1e34f04d4a66b9b5b68a52c54b38b97189f925b`: `2 failed, 365 deselected in 4.88s` mutated; `2 passed, 365 deselected in 0.69s` reverted (KILLED on asyncio and trio).

#### Rework wire facts, spec amendments, and known limits

- **Authoritative upstream references:** `BiscuitBin/pachinko`, branch `quint-spec`, commit `2df967e4149c31a71b515d55093835d84905494e` (`docs/reference/http-api.md`, "Routes", "Errors", "Request timeout", "Shutdown"), `docs/decisions/0026-clock-model.md` ("Open point 7: the source"), and [BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115) (unfenced `POST /consumers/{consumer_id}/pull` workaround).
- **Decisions and specs:** New [decision 0021](../../../docs/decisions/0021-live-leases-and-hold.md) amends [decision 0012](../../../docs/decisions/0012-structured-concurrency.md) and supersedes the seven parts of [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) listed in `### Rework surface and decisions`; decisions `0012`, `0018`, `0019`, and `0020` remain untouched. Specs updated spec-first in `docs/specs/{wire,helper,lease,client,settle,renew_release}.allium`.
- **Known limits documented on public docstrings (`acquire_lease`, `get_lease`, `ack`, `nack`, `renew`, `Batch`, `Lease`, `Batch.hold`, `Batch.pull`, `Lease.pull`, `MarkResult`, `RenewResult`):**
  - `expires_at` comes from the service's anchored monotonic clock (startup wall-clock error and lag behind wall time across host suspends per upstream decision 0026).
  - If the service clock is more than one TTL ahead of the client's local wall clock, `hold()` waits past the true lapse time and loses the lease (`LeaseLostError`).
  - If the service clock is more than one TTL behind the client's local wall clock, `hold()` renews at the 1 s minimum gap and transient renew failures drop to zero retries because `now_mono >= expiry_mono`.
  - Caller-supplied `consumer_id` passed as a hostile `str` subclass remains caller misuse, consistent with the 2026-12-12 maintainer ruling for self-shielding transports/sleeps.
  - When `Batch.pull()` or `Lease.pull()` receives a different `lease_id` (unfenced pull workaround, [BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115)), the client skips releasing it only when that `lease_id` is currently held via `hold()` on the same `PachinkoClient` (`_held_lease_ids`). A lease shared across separate clients or processes (or an unheld live object on the same client) cannot be detected here and belongs to the proposed consumer-tracking follow-up ticket below.

#### Proposed follow-up ticket: client-side consumer and outstanding-lease tracking

As requested by the maintainer on 2026-12-17, follow up with a dedicated ticket (suggested `.scratch/mvp-client/issues/10-client-consumer-lease-tracking.md`) for **client-side tracking of consumers and outstanding live leases** on `PachinkoClient`:

- **Problem:** Today `PachinkoClient` tracks only `held_lease_ids` (preventing two concurrent `hold()` blocks on the same `lease_id`). Because `POST /consumers/{consumer_id}/pull` is not fenced by `lease_id` ([BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115)), two caller tasks calling `client.acquire_lease(consumer_id, ...)` concurrently for the same `consumer_id` on one client can split records from the same lease, race over release, or lose/delay work.
- **Proposed scope:** Track active live `Batch`/`Lease` instances per `consumer_id` inside `PachinkoClient` (clearing entries on successful `release()`, confirmed `409 lease_not_active` / `403 lease_not_yours`, or `LeaseLostError` from continuation `pull()`). Decide in the follow-up ticket's design review whether a second `acquire_lease(consumer_id, ...)` while that consumer already has an active live lease on the same client should raise a typed refusal/argument error or emit a warning (and whether an opt-out is needed for recovery paths such as `get_lease()` or `limit=0`).

## Behaviour

Each criterion is a test on both backends.

- [x] A body that returns normally: the lease was renewed at least once when the body outlasts one interval, and it is released exactly once on exit.
- [x] A body that raises: the release still runs, and the body's exception reaches the caller unchanged. It is not wrapped in an `ExceptionGroup`, unless 0018 decided otherwise.
- [x] The caller cancels the scope around the helper: the release still runs, shielded and within its bound, and the cancellation still propagates.
- [x] A renew answers `lease_not_active` or `lease_not_yours`: the body is cancelled or not, a release is sent or not, and the caller sees the error, each as 0018 decided.
- [x] A renew fails with a transport error or a 408: the helper behaves as 0018 decided, with a test for each path. If 0018 allows retries, a test shows they stop at 0018's bound.
- [x] The release fails or exceeds its bound: the helper exits within the bound, and the caller sees what 0018 says. It never hangs.
- [x] Lost-batch recovery behaves as 0018 decided: done by the helper through the lease read or `limit: 0`, or documented as the caller's job, with an example.
- [x] No task the helper started outlives the `async with`. A test checks this in every path above. If the helper borrows the caller's task group, the test also shows that the caller's other tasks keep running.

## Library surface

- [x] The helper and its error types are public under the names 0018 gives. The CLI does not import them, so they go in `__all__` and not in `tach.toml` `expose`. The exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`, and `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` for any new module, are updated in the same change.

## Done

- [x] `just check` passes
- [x] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [x] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Re-run `just check`, then run the `handback` review, and fix or rebut each finding.
- [x] Fail-then-pass evidence in the hand-back:
  - the cancellation test failing when the release is not shielded, then passing;
  - the failed-renew test failing when the renew error is swallowed, then passing.
- [x] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections.

## Test plan

### Spec confirmation and amendments

Checked [`docs/specs/helper.allium`](../../../docs/specs/helper.allium) by eye against [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) (sections 1, 3, 4, 5, 6, 7, 8, and Consequences), [decision 0019](../../../docs/decisions/0019-client-spec-layout-and-wire-imports.md), [decision 0020](../../../docs/decisions/0020-inline-snapshots.md), [docs/terminology.md](../../../docs/terminology.md), [`docs/specs/wire.allium`](../../../docs/specs/wire.allium), [`docs/specs/client.allium`](../../../docs/specs/client.allium), [`docs/specs/lease.allium`](../../../docs/specs/lease.allium), [`docs/specs/renew_release.allium`](../../../docs/specs/renew_release.allium), this ticket, and the maintainer rulings of 2026-12-12:

- **Spec-first amendments landed in [`docs/specs/helper.allium`](../../../docs/specs/helper.allium) on this branch (design review findings A1 and N3):**
  - **A1 (shutdown-window renewal failure):** Decision 0018 Section 8 guarantee 7 reads `renew_error` only after `renew_scope.cancel()` and `renew_done.wait()` finish, so an in-flight renew that answers `409` or raises a foreign `Exception` (such as a hook raising in `finally:` on cancel) after the body exits but before `_renew_loop` finishes still becomes `renew_error -> LeaseLostError` (and still skips exit release when its cause is `LeaseNotActiveError` or `LeaseNotYoursError`). Added `stopping_renewal` to `HeldLease.hold_state` (`active -> stopping_renewal`, `renew_failed -> stopping_renewal`, `stopping_renewal -> releasing`), added `ConfirmRenewLoopStopped`, `DeliverShutdownRenewExhausted`, `DeliverShutdownRenewLeaseEnded`, and `DeliverShutdownRenewOtherFatalFailure`, allowed `DeliverBackgroundRenewSuccess` and the fatal `DeliverBackgroundRenew*` triggers on `HeldLeaseServiceSurface` while `hold_state = stopping_renewal` and `renew_error = null`, and updated `@guarantee DelayedShieldingAndNoTaskOutlivesBlock`.
  - **N3 (R1 alignment on `CallerOwnedLostBatchRecovery`):** Updated `@guarantee CallerOwnedLostBatchRecovery` to include in-flight `ClientClosedError` on `pull` (per maintainer ruling R1 of 2026-12-12: recover with `get_lease(consumer_id)` on a working client before pulling again), matching `docs/specs/lease.allium` (`@guarantee PullRecoverFirstRule`) and `docs/specs/client.allium`.
  - Accepted decision records `0018` and `0019` are not edited; both spec amendments will be recorded under `Spec divergence` in `## Hand-back`.
- **Authoritative pin (`2df967e4149c31a71b515d55093835d84905494e`, T51 landed):** Per decision 0018 Section 1 line 52, no checkbox text in this ticket is overridden, and all `respx2` stubs for `POST /leases/{lease_id}/release` return post-T51 `{"pocket": "queued" | "idle", "lease_id": "<uuid>"}` to match `ReleaseResult(pocket, lease_id)`. Per `http-api.md` ("Routes", check order), every `200` stub uses a UUIDv7 `lease_id`; well-formed non-v7 UUIDs (such as UUIDv4) always receive `409 lease_not_active` (N5).
- **Maintainer rulings (2026-12-12) confirmed in `helper.allium`:**
  - `ClientClosedError` is fatal immediately in the renew loop, never retried (`@guarantee RetryableVersusFatalRenewAndAttemptBound` and `DeliverBackgroundRenewOtherFatalFailure` / `DeliverShutdownRenewOtherFatalFailure`).
  - The exit bound (`policy.release_timeout`) stays unconditional as decision 0018 Section 8 states (`@guarantee ShieldedBoundedReleaseOnExit`); a caller `sleep` or transport that shields itself from cancellation is caller misuse, not something to defend against.
- **By-eye check of every identifier, field, enum literal, invariant, surface, guarantee, and rule (`alliumpy 3.6.1.post1` does not validate field names in `exposes`/`.created(...)` or enum literals):**
  - Imports `wire`, `client`, and `renew_release` are acyclic and match decision 0019 Section 3.
  - Value types `SleepCallable` (`is_default_anyio_sleep`) and `LeaseHoldPolicy` (`renew_interval`, `renew_attempt_timeout`, `renew_retry_delays`, `release_timeout`, `sleep`) and defaults `default_sleep` and `default_lease_hold_policy` (`30.0`, `10.0`, `[1.0, 2.0, 4.0, 8.0, 16.0]`, `5.0`) match decision 0018 Section 8 exactly.
  - Entities `LeaseLostError` (`lease_id: wire/LeaseId`, `consumer_id: String`, `cause: wire/ExceptionCause`) and `LeaseReleaseError` (`lease_id: wire/LeaseId`, `consumer_id: String`, `cause: wire/ExceptionCause?`, `timed_out: Boolean`, invariants `TimedOutHasNoCause` and `NonTimeoutHasCause`) match decision 0018 sections 3 and 8.
  - Entity `HeldLease` exposes strictly the four public read-only properties (`lease_id`, `consumer_id`, `expires_at`, `release_result`) on `HeldLeaseLibrarySurface`, carries all 12 modelling fields consistently across `.created(...)` in `EnterHoldLeaseWithDefaults` and `EnterHoldLease`, exercises every state and transition in `transitions hold_state` (including `stopping_renewal`), and satisfies invariants `NonEmptyHeldConsumerId`, `NonNegativeHeldExpiry`, `ValidHoldPolicy`, and `ReleaseResultOnlyWhenNotSkipped`.
  - All 17 `@guarantee` blocks on `HeldLeaseLibrarySurface` (`HoldLeaseInputAndPolicyValidation` through `NoCliHelperCommand`) match decision 0018 Section 8, Section 7, and the 2026-12-12 maintainer rulings.
  - Cross-file references (`client/LibraryCaller`, `client/PachinkoClient` fields `state`, `owns_http_client`, `supplied_client_closed`, `wire/LeaseId`, `wire/ExceptionCause`, `wire/PachinkoError`, `wire/RefusalError`, `wire/InvalidArgumentError`, `wire/Service`, `renew_release/ReleaseResult`) match their owning modules; no free-standing black-box functions appear in `helper.allium`.
  - Background-renew failure rules (both active and `stopping_renewal` shutdown-window variants) cleanly cover every `wire/ExceptionCause` variant (`PachinkoError`, `RefusalError`, and `ForeignException`) with zero overlap and zero gaps (`PullTimeoutError` is listed alongside `RequestTimeoutError` in Allium because both share `code = request_timeout`, matching Python `isinstance(exc, RequestTimeoutError)` even though `renew` never raises `PullTimeoutError`).
  - Exit precedence rules (`ExitHoldLeaseNormalSuccess`, `ExitHoldLeaseReleaseError`, `ExitHoldLeaseLost`, `ExitHoldLeaseBodyException`, `ExitHoldLeaseOuterCancellation`) cover all 8 rows of decision 0018's precedence table cleanly with zero overlap and zero gaps.
- **`just spec-gate`:** passed (manager, run with no path because the spec files import each other): `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`, after the amendment in `91277fd` and at every later gate.

### Design review updates (A1, A2, N1–N9)

Reviewed at `6f9a797` (after merging `origin/main` / ticket 08) by Astra and Neon; findings A1, A2, N1–N7, and N9 are applied to `docs/specs/helper.allium` and this `## Test plan` before implementation (N8 was rebutted by the manager):

- **A1 (major, spec & tests):** Amended `docs/specs/helper.allium` with `stopping_renewal` (`DeliverShutdownRenew*`, `ConfirmRenewLoopStopped`, updated `DelayedShieldingAndNoTaskOutlivesBlock`); `__aexit__` reads `renew_error` strictly after `renew_done.wait()`; added `test_inflight_renew_failing_during_exit_shutdown_still_raises_lease_lost` (both `409 lease_not_active` skipping release and foreign `Exception` running release).
- **A2 (major, tests):** Added an in-test sibling `_watchdog` helper (zero new dependencies; opens the gate and sets `watchdog_fired = True` after a real `2.0` s bound so the test terminates and fails on `not watchdog_fired` rather than hanging) to every stalled-operation test and body-cancellation test (including Mutation 2's test).
- **N1 (blocker, design & tests):** Structured `__aexit__` to wrap `body_scope.__exit__(exc_type, exc_val, exc_tb)` in `try / except BaseException as remaining:` so shielded cleanup ALWAYS runs even when `body_scope.__exit__` strips its `Cancelled` from a mixed `BaseExceptionGroup` and re-raises the surviving remainder (treating non-`Cancelled` remainder as `body_exc` under rows 5–7 with notes added and `checkpoint_if_cancelled()` skipped); added `test_mixed_base_exception_group_from_inner_task_group_runs_cleanup_and_propagates_remainder` on both backends including the no-task-outlives check.
- **N2 (major, evidence):** Structured `__aexit__` with two adjacent `with anyio.CancelScope(shield=True):` blocks (zero intervening checkpoint): one for renew-loop shutdown (`renew_scope.cancel()` + `await renew_done.wait()`) and a separate one for bounded exit release, so Mutation 1 unshields ONLY exit release while keeping renew shutdown shielded.
- **N3 (major, spec):** Amended `CallerOwnedLostBatchRecovery` in `docs/specs/helper.allium` to include in-flight `ClientClosedError` on `pull` per ruling R1, matching `lease.allium` and `client.allium`.
- **N4 (major, tests):** Redesigned the row-3 release-skipped late-outer-cancel subcase (since `renew_done` is already set before `__aexit__` on `lease_not_active`): after `lease_not_active` sets `renew_error`, the body — inside its own shielded scope — cancels the outer scope and returns normally without a checkpoint, proving `checkpoint_if_cancelled()` delivers outer `Cancelled`.
- **N5 (major, wire):** Removed UUIDv4 from `200` happy-path stubs (all `200` stubs use UUIDv7); added dedicated `test_uuidv4_lease_id_reaches_service_and_maps_409_lease_not_active` covering `409 lease_not_active` on both renew (`LeaseLostError`, release skipped) and exit release (`LeaseReleaseError`).
- **N6 (major, tests):** Added four tests: (a) retry exhaustion at `DEFAULT_LEASE_HOLD_POLICY` delays with only `sleep` swapped (`6` attempts, exact sleeps `[30.0, 1.0, 2.0, 4.0, 8.0, 16.0]`); (b) a `0` entry in `renew_retry_delays` still invokes `policy.sleep(0)`; (c) retryable failure (`408` or `ConnectError`) followed by `409 lease_not_active` on retry sets `cause=LeaseNotActiveError` and skips release; (d) in-flight `ClientClosedError` (supplied `http_client` closed while a renew is in flight) is immediately fatal with zero retry sleeps.
- **N7 (major, layout):** Moved `LeaseLostError` and `LeaseReleaseError` out of `_errors.py` and into `src/pachinko_client/_hold_lease.py` as direct `PachinkoError` subclasses (eliminating any `_errors <-> _codecs` cycle even under `TYPE_CHECKING`), with constructor invariant checks raising `InvalidArgumentError` and unit tests covering every invalid constructor input.
- **N8 (rebutted by manager):** Recorded for the hand-back review table.
- **N9 (minor, gate):** Extended static `create_task_group` AST controls in `tests/test_structured_concurrency.py` to test `async with anyio.create_task_group()` caught in `src/`, aliased call (`make_tg()`), sync `with`, and `enter_async_context(anyio.create_task_group())` caught in `tests/`, and a negative control proving plain `async with anyio.create_task_group() as tg:` passes in `tests/` (verified zero existing files in `tests/` or `scripts/` trip the rule at `6f9a797`).
- **Scoped design re-review (`0b4f047`) updates folded into Phase 2:**
  - **A2-1 + N2-1.1/1.2 (major, N1 test):** Use the explicit `BaseExceptionGroup("mixed", [cancelled, ValueError(...)])` form (catching `body_scope`'s cancellation and raising the mixed group) so `body_scope.__exit__` strips `body_scope`'s `Cancelled` and raises a new `ExceptionGroup("mixed", [ValueError(...)])` on **both** `asyncio` and `trio` (keeping the inner-task-group form as an extra case); `__aexit__` re-raises the stripped remainder (with notes), never returning `False`; assert `exc.subgroup(cancelled_cls) is None` so removing the guard fails on both backends.
  - **N2-1.3 (major, remainder classification):** Classify any surviving/uncaught exception with `split(cancelled_cls)` so a `BaseExceptionGroup` containing ONLY cancellations is treated as row 8 outer cancellation (no notes), not `body_exc`; test on both backends (or document why not in hand-back if unconstructible).
  - **N2-2 (major, A1 test):** Drop subcase (a) (`409` after `renew_scope.cancel()` would require a self-shielding transport — caller misuse per the 2026-12-12 ruling; `DeliverShutdownRenewLeaseEnded` stays in `helper.allium` as modelling); keep subcase (b) where a `respx2` `side_effect` awaits a gate and raises a foreign `RuntimeError` from `except`/`finally` on cancellation, so the error appears only during `renew_done.wait()` (failing if `__aexit__` reads `renew_error` before `renew_done.wait()`), with watchdog.
  - **N2-3 (major, A2 watchdogs):** Every watchdog unblocks ALL gates the test can block on — stub gates, body gate, AND `_FakeSleep.open_pass_through()` (switching `_FakeSleep` to pass-through so waiting and later sleeps return after a checkpoint) — before setting `watchdog.fired = True`; add watchdogs to the delayed-shield, UUIDv4, N1, A1, and release-stub cancellation tests too.
  - **N2-4 (minor, N2 cancellation test):** State explicitly that the release stub in `test_outer_cancellation_runs_shielded_release_and_propagates` awaits `anyio.lowlevel.checkpoint()`, so the shielded pass is instant and the unshielded release mutation fails deterministically on both backends.

### Module layout, import-cycle safety, and shared files

#### Modules added or edited in Phase 2

Internal module DAG stays strictly acyclic at both runtime and `TYPE_CHECKING` (zero cycle anywhere in `src/pachinko_client/`):

`_errors` <- `_codecs` <- `_types`, `_refusals` <- `_hold_lease` <- `_client` <- `__init__` <- `cli` <- `__main__`

1. **`src/pachinko_client/_hold_lease.py`** *(new private module; `_errors.py` stays untouched per N7)*:
   - Defines direct `PachinkoError` subclasses `LeaseLostError(lease_id: LeaseId, consumer_id: str, cause: Exception)` and `LeaseReleaseError(lease_id: LeaseId, consumer_id: str, cause: Exception | None, *, timed_out: bool)` (importing `PachinkoError`, `InvalidArgumentError`, `LeaseNotActiveError`, `LeaseNotYoursError`, `RequestTimeoutError`, `TransportError`, `TransportTimeoutError` from `_errors`, `LeaseId`, `coerce_lease_id`, `validate_identifier` from `_codecs`, and `ReleaseResult`, `RenewResult` from `_types`). Both classes carry `__reduce__` helpers so `copy`/`pickle` preserve fields and `__notes__`, and both enforce constructor invariants raising `InvalidArgumentError`:
     - `LeaseLostError`: `isinstance(lease_id, LeaseId)`, non-empty strict-UTF-8 `consumer_id`, and `isinstance(cause, Exception)` (rejecting `None`, strings, and non-`Exception` `BaseException`).
     - `LeaseReleaseError`: `isinstance(lease_id, LeaseId)`, non-empty strict-UTF-8 `consumer_id`, `isinstance(timed_out, bool)` (rejecting `1`/`0`/`None`), `timed_out=True` implies `cause is None` (`TimedOutHasNoCause`), `timed_out=False` implies `isinstance(cause, Exception)` (`NonTimeoutHasCause`).
   - Defines `LeaseHoldPolicy` (`@dataclass(frozen=True, slots=True)` with `__post_init__` validation of all 5 fields, handling `OverflowError` on huge integers just like `_types._validate_timeout_phase`), `DEFAULT_LEASE_HOLD_POLICY = LeaseHoldPolicy()`, `HeldLease` (`__slots__`, strictly four read-only properties `lease_id`, `consumer_id`, `expires_at`, `release_result`, zero public methods), a local `_LeaseHoldClient(Protocol)` (`_active_http_client`, `renew`, `release`) so `_hold_lease.py` never imports `_client.py` (at runtime or under `TYPE_CHECKING`), `_HoldLeaseContextManager(AbstractAsyncContextManager[HeldLease])`, and `hold_lease(...)` factory.
   - Delegates HTTP calls exclusively to `client.renew(...)` and `client.release(...)` (reusing `parse_json_object`/`JsonObjectReader` and `decode_refusal` without forking anything).
   - Follows decision 0018 Section 8 verbatim plus fixes A1, N1, N2, and N2-1.3:
     - plain `def hold_lease(...)` returning `_HoldLeaseContextManager`; calling it raises nothing;
     - `__aenter__` checks `client._active_http_client()` (`ClientClosedError`) before validating `lease_id`, `consumer_id`, `initial_expires_at`, and `policy` (`InvalidArgumentError`), before starting any task;
     - creates `renew_scope = anyio.CancelScope()` (`shield=False`), `renew_done = anyio.Event()`, `body_scope = anyio.CancelScope()`, and runs `await task_group.start(_renew_loop)` (if `start` raises, cancels `renew_scope` synchronously without awaiting `renew_done` or sending `release`, and propagates directly);
     - immediately after `task_group.start` returns — synchronously, with zero `await` and zero checkpoints — sets `renew_scope.shield = True` and enters `body_scope`;
     - `_renew_loop` runs `try: with renew_scope: task_status.started(); ... finally: renew_done.set()`, sleeps `policy.renew_interval` via `policy.sleep` before the first `renew` (never derived from `expires_at`), wraps each attempt in `with anyio.move_on_after(policy.renew_attempt_timeout) as attempt_scope:`, distinguishes `attempt_scope.cancelled_caught` (when `not renew_scope.cancel_called`) as retryable `TransportTimeoutError(f"Lease renew attempt exceeded {policy.renew_attempt_timeout}s deadline")` (`__cause__ = None`) from `renew_scope` cancellation (clean exit, no retry, no error), retries only `TransportError` (including `TransportTimeoutError`) and `RequestTimeoutError` up to `len(policy.renew_retry_delays)` times using `policy.sleep` (invoking `policy.sleep(d)` even when `d == 0`), resets retries and updates `held.expires_at` on success, treats every other `Exception` (including `ClientClosedError`, non-retryable refusals, `ProtocolError`, foreign transport/hook exceptions, and raising custom `policy.sleep`) as immediately fatal, records `LeaseLostError(lease_id, consumer_id, cause=last_exc)`, cancels `body_scope`, and returns cleanly without raising into `task_group` or cancelling `task_group.cancel_scope`;
     - `__aexit__` calls `self._body_scope.__exit__(exc_type, exc_val, exc_tb)` inside `try: ... except BaseException as remaining:` (N1) so cleanup ALWAYS runs even if `body_scope.__exit__` strips its `Cancelled` from a mixed `BaseExceptionGroup` and re-raises the surviving remainder; classifies both `exc_val` (when not suppressed) and `remaining` with `split(cancelled_cls)` (N2-1.3) so a single `Cancelled` OR a `BaseExceptionGroup` containing ONLY cancellations is `outer_cancelled` (row 8, no notes) while anything with non-cancellation leaves is `body_exc` (rows 5–7), and re-raises `remaining` directly (never returning `False`, which would leak the unstripped group);
     - shielded renew-loop shutdown runs first (`with anyio.CancelScope(shield=True): self._renew_scope.cancel(); await self._renew_done.wait()`), then reads `self._renew_error` strictly AFTER `renew_done.wait()` completes (A1), skips exit release only if `isinstance(renew_error.cause, (LeaseNotActiveError, LeaseNotYoursError))`, and otherwise — with zero intervening checkpoint — runs bounded exit release inside its own `with anyio.CancelScope(shield=True):` block (N2: `with anyio.move_on_after(policy.release_timeout): await client.release(...)`);
     - applies the 8-row precedence table (`outer_cancelled` -> propagate unchanged without notes; `body_exc` -> attach `renew_error` and/or `release_error` via `add_note(...)`, skip `checkpoint_if_cancelled()`, re-raise `body_exc` unchanged; normal return or `body_scope` cancellation -> `await anyio.lowlevel.checkpoint_if_cancelled()`, then raise `renew_error` [with `release_error` note if any] `from renew_error.cause`, or raise `release_error` [`from release_error.cause` when set], or return `suppressed`).
2. **`src/pachinko_client/_client.py`** *(minimal diff)*:
   - Import `DEFAULT_LEASE_HOLD_POLICY`, `HeldLease`, `LeaseHoldPolicy`, and `hold_lease` from `pachinko_client._hold_lease`.
   - Add thin `def hold_lease(self, lease_id: LeaseId | str, consumer_id: str, *, task_group: TaskGroup, initial_expires_at: int | None = None, policy: LeaseHoldPolicy = DEFAULT_LEASE_HOLD_POLICY) -> AbstractAsyncContextManager[HeldLease]:` delegating to `_hold_lease.hold_lease(...)`, with docstring carrying decision 0018 Section 8's lost-batch recovery guidance and `get_lease -> renew -> hold_lease` example, R1's in-flight `ClientClosedError` note, `expires_at` clock semantics, and the do-not-call-`release`-in-body warning.
   - Extend `PachinkoClient.pull`'s docstring with decision 0018 Section 8's `get_lease -> renew -> hold_lease` recovery example while keeping ticket 05's R1 `ClientClosedError` note and `limit=0` warning intact.
3. **`src/pachinko_client/__init__.py`**:
   - Import and re-export `DEFAULT_LEASE_HOLD_POLICY`, `HeldLease`, `LeaseHoldPolicy`, `LeaseLostError`, and `LeaseReleaseError` from `pachinko_client._hold_lease` in `RUF022` sort order (43 -> 48 names at `6f9a797`).

#### Inventory of shared exact-surface assertions and files (at `6f9a797`)

| File and exact lines (at `6f9a797`) | Existing assertion or control | Phase 2 change | Failure condition preserved |
| --- | --- | --- | --- |
| `src/pachinko_client/__init__.py:54-98`, `tests/test_api.py:64-108`, `scripts/wheel_smoke.py:28-72` | Exact `EXPECTED_PUBLIC_ALL` `list[str]` (43 names at `6f9a797`) | Add the 5 public names (`DEFAULT_LEASE_HOLD_POLICY`, `HeldLease`, `LeaseHoldPolicy`, `LeaseLostError`, `LeaseReleaseError`) in `RUF022` sort order (43 -> 48 names) | Fails on any extra, missing, or reordered export or non-`list` `__all__` |
| `scripts/wheel_smoke.py:73-89, 115-127` (`REQUIRED_SDIST_FILES`, `REQUIRED_PACKAGE_FILES`) | Exact frozensets matching `src/pachinko_client/` (verified by `tests/test_wheel_smoke.py`) | Add `"src/pachinko_client/_hold_lease.py"` to `REQUIRED_SDIST_FILES` and `"pachinko_client/_hold_lease.py"` to `REQUIRED_PACKAGE_FILES` | Fails if `_hold_lease.py` is omitted from sdist/wheel or drifts from `src/pachinko_client/` |
| `tests/test_structured_concurrency.py` | AST scan for `anyio.run` outside `cli.py`, both-backends enforcement, un-awaited coroutine checks | Add AST rule forbidding `anyio.create_task_group` in `src/pachinko_client/` and forbidding `anyio.create_task_group` outside `async with` in `tests/` and `scripts/`, with full positive and negative controls (N9); weaken nothing | Fails if library opens a hidden task group or any test/script creates a task group outside `async with` |
| `tests/test_refusals.py` | Exhaustive copy/deepcopy/pickle round-trip check across every exported `PachinkoError` subclass in `__all__` | Add `LeaseLostError` and `LeaseReleaseError` (`timed_out=False` and `timed_out=True`) to `_sample_exported_errors`, assert their fields in `_assert_same_error`, and allow `pachinko_client._codecs` and `pachinko_client._hold_lease` in `_ErrorUnpickler` | Fails if any exported `PachinkoError` subclass is missing from round-trip coverage or pickles unexpected globals |
| `README.md:7`, `AGENTS.md:3` | Status sentences noting `hold_lease` is not yet implemented | Update status sentence to note `hold_lease` is implemented alongside all ten routes | Keeps user and agent instructions accurate |

**Shared files explicitly left untouched:** `src/pachinko_client/_errors.py` (N7), `tach.toml` (all 5 new names stay out of `expose`), `docs/boundaries.md`, `tests/test_boundaries.py`, `src/pachinko_client/cli.py`, `tests/test_cli.py` (root `--help` snapshot must not change), `tests/test_wheel_smoke.py` (no CLI help change), `tests/conftest.py` (both-backends audit untouched), `tests/test_pact*.py` (no Pact interactions added; renew/release wire contracts remain ticket 07's Pact suite), `docs/decisions/0018-mvp-client-scope.md`, `docs/decisions/0019-client-spec-layout-and-wire-imports.md`, `docs/decisions/0020-inline-snapshots.md`, `pyproject.toml`, and `uv.lock`.

### Timing, fake sleep gate, and watchdog design (`tests/test_hold_lease.py`)

- Every test uses `respx2` only (no mocks, no `unittest`, no `asyncio`/`trio` imports, no `anyio.run`, no local `anyio_backend` override or empty-argname parametrization; every async test runs on both `asyncio` and `trio`).
- All timing-driven tests inject a small hand-written `_FakeSleep` async gate into `policy.sleep`:
  - Records every `delay: float` in `delays: list[float]`.
  - Tracks `active: int` (incremented on entry, decremented in `finally:`) so exit checks prove `active == 0`.
  - Signals a per-call `started` `anyio.Event` and awaits a test-controlled `release` `anyio.Event` gate (never returning instantly in a tight loop), making renewal counts 100% deterministic and identical on both `asyncio` and `trio`.
  - Supports injecting an `Exception` at a chosen call index (both synchronously before awaiting and after awaiting) to test raising custom `policy.sleep`.
- Real wall-clock bounds are used **only** where `anyio.move_on_after(...)` must fire (`renew_attempt_timeout` expiry and `release_timeout` expiry), with a tiny bound (`0.03` s, explained in an inline comment).
- **In-test watchdog (A2, N2-3, zero new dependencies):** Every stalled-operation test, every test whose body waits for helper cancellation, plus the delayed-shield, UUIDv4, N1, A1, and release-stub cancellation tests spawn an in-test sibling watchdog task in an outer `task_group` (cancelled cleanly when the subject finishes). If the subject does not finish within `2.0` s (for example under a mutation that removes `move_on_after` or swallows a fatal renew error), the watchdog unblocks EVERY gate the test can block on — stub gates, body gates, AND `_FakeSleep.open_pass_through()` (switching `_FakeSleep` to pass-through so waiting and later sleeps return after a checkpoint) — and sets `watchdog.fired = True`, guaranteeing the test always terminates promptly and fails on `assert not watchdog.fired` instead of hanging!

### Named tests in `tests/test_hold_lease.py` mapped to criteria, precedence rows, and paths

#### 1. Library surface, types, validation, and call-vs-`__aenter__` contract

| Named test in `tests/test_hold_lease.py` | Criteria / decision 0018 clauses covered |
| --- | --- |
| `test_lease_hold_policy_defaults_immutability_and_validation` | Library surface; 0018 Section 8 `LeaseHoldPolicy` frozen/slotted, `DEFAULT_LEASE_HOLD_POLICY` exact defaults `(30.0, 10.0, (1.0, 2.0, 4.0, 8.0, 16.0), 5.0, anyio.sleep)`, accepts `int`/`float`/`0` in delays/`()`, rejects `bool`, `<= 0` for positive fields, `< 0` in delays, `NaN`/`inf`/`-inf`, huge-int overflow (`10**400`, `10**5000`), non-`tuple` `renew_retry_delays` (`list`, `str`, `None`), non-callable `sleep`; `snapshot(error_view(err))` |
| `test_held_lease_has_strictly_four_readonly_properties_and_no_methods` | Library surface; 0018 Section 8 `HeldLease` public `dir()` is exact `["consumer_id", "expires_at", "lease_id", "release_result"]`, no `ack`/`nack`/`release` or any public callable, attribute set/delete/new-attr raises `AttributeError` |
| `test_lease_lost_and_release_error_hierarchy_invariants_and_pickle` | Library surface & N7; 0018 Section 3 & `helper.allium` direct `PachinkoError` subclasses (not `RefusalError`/`TransportError`), attributes, constructor invariant checks raising `InvalidArgumentError` (`LeaseLostError`: bad `lease_id`, empty/non-UTF-8 `consumer_id`, non-`Exception` `cause` such as `None`, `"msg"`, `KeyboardInterrupt()`; `LeaseReleaseError`: bad `lease_id`, empty/non-UTF-8 `consumer_id`, non-`bool` `timed_out` such as `1`/`0`/`None`, `timed_out=True` with non-`None` `cause`, `timed_out=False` with `cause=None`/`"msg"`/`KeyboardInterrupt()`), `copy`/`pickle` round-trip preserving fields and `__notes__`; `snapshot(error_view(err))` |
| `test_hold_lease_call_is_plain_def_and_raises_nothing_until_aenter` | Library surface; pins `inspect.iscoroutinefunction(PachinkoClient.hold_lease) is False`, exact `inspect.signature` (`["self", "lease_id", "consumer_id", "task_group", "initial_expires_at", "policy"]`, 2 positional / 3 keyword-only), calling `client.hold_lease(...)` on closed/unentered client or with invalid arguments raises nothing until `await cm.__aenter__()` |
| `test_aenter_validation_order_and_invalid_arguments` | Library surface; `NEW`, `CLOSED`, and closed supplied client raise `ClientClosedError` ahead of argument validation (even with bad args, 0 tasks, 0 HTTP calls); open client rejects malformed `lease_id` matrix (empty, uppercase, mixed-case, unhyphenated, non-hex, trailing newline, non-`str`), invalid `consumer_id` (`""`, `"\ud800"`, non-`str`), invalid `initial_expires_at` (`-1`, `True`, `False`, `1.5`, `"1"`), and non-`LeaseHoldPolicy` `policy` (`None`, `{}`) with `InvalidArgumentError` before starting any task (0 calls); `snapshot(error_view(err))` |
| `test_cli_has_no_hold_lease_command` | Library surface & `helper.allium` `@guarantee NoCliHelperCommand`; CLI registers no `hold-lease`/`hold_lease` command and `tach.toml` `expose` excludes all 5 new public names |

#### 2. Startup abort and delayed shielding

| Named test in `tests/test_hold_lease.py` | Criteria / decision 0018 clauses covered |
| --- | --- |
| `test_startup_abort_already_cancelled_caller_runs_no_body_and_sends_no_release` | 0018 Section 8 guarantee 3 (`StartupCancellationSendsNoRelease`); caller scope already cancelled on entry -> `__aenter__` propagates `Cancelled`, body never runs, 0 renew/release requests sent, no helper task left running in `tg` |
| `test_startup_abort_closed_task_group_propagates_runtime_error_and_sends_no_release` | 0018 Section 8 guarantee 3; closed `task_group` -> `__aenter__` propagates `RuntimeError` directly, body never runs, 0 requests sent |
| `test_delayed_shield_keeps_renewing_while_body_drains_under_cancelled_task_group` | 0018 Section 8 guarantee 4 (`DelayedShieldingAndNoTaskOutlivesBlock`); N2-3 watchdog; `tg.cancel_scope.cancel()` fires while body drains inside its own `with anyio.CancelScope(shield=True):` -> proves `renew_scope.shield = True` lets a background `renew` fire and update `held.expires_at` while `tg` is cancelled, then `__aexit__` cancels `renew_scope`, finishes shielded exit `release`, and outer cancellation propagates cleanly |

#### 3. Normal return, body exceptions, mixed `BaseExceptionGroup`, and `ExceptionGroup` boundaries

| Named test in `tests/test_hold_lease.py` | Criteria / precedence rows / paths covered |
| --- | --- |
| `test_normal_return_renews_multiple_times_and_releases_once_on_exit` | Behaviour #1; Precedence row 1; N5 (UUIDv7 ids only for all `200` stubs); parametrized over `LeaseId`/`str`, owned/supplied client, base URL with/without path prefix, `PocketFate.QUEUED`/`IDLE`, `initial_expires_at` `None`/`0`/positive `int`; verifies sleep `renew_interval` before first renew (never derived from `expires_at`), multiple consecutive renews updating `held.expires_at`, exact `POST /leases/{lease_id}/renew` and `POST /leases/{lease_id}/release` with exact `{"consumer_id": ...}` body (including special/non-ASCII chars), `held.release_result is None` inside body and `ReleaseResult(pocket, lease_id)` after exit |
| `test_normal_return_before_first_interval_skips_renew_and_releases_once` | Behaviour #1; Precedence row 1; body returns before first sleep gate opens -> 0 renews, exact 1 release, `held.release_result` populated |
| `test_uuidv4_lease_id_reaches_service_and_maps_409_lease_not_active` | Wire fidelity (N5); N2-3 watchdog; well-formed non-v7 UUIDv4 passes client shape check and hits the wire: (a) background renew answering `409 lease_not_active` -> `LeaseLostError(cause=LeaseNotActiveError)`, exit release skipped; (b) normal exit release answering `409 lease_not_active` -> `LeaseReleaseError(cause=LeaseNotActiveError, timed_out=False)` |
| `test_body_exception_runs_release_and_propagates_unchanged` | Behaviour #2; Precedence row 5; body raises `ValueError` -> exit release runs, `held.release_result` populated, exact exception identity propagates unwrapped (no `ExceptionGroup`, no added notes) |
| `test_caller_raised_exception_group_propagates_unchanged` | Behaviour #2; 0018 `NoExceptionGroupAtHoldLeaseBoundary`; body raises `ExceptionGroup` -> exit release runs, exact `ExceptionGroup` propagates unchanged without extra wrapping |
| `test_mixed_base_exception_group_runs_cleanup_and_propagates_stripped_remainder` | N1, A2-1, N2-1.1/1.2, N2-3 watchdog; body catches its own `body_scope` cancellation and raises explicit `BaseExceptionGroup("mixed", [cancelled, ValueError("body boom")])` (forcing `body_scope.__exit__` to strip `body_scope`'s `Cancelled` and raise a new `ExceptionGroup("mixed", [ValueError("body boom")])` on **both** `asyncio` and `trio`, tested across `409 lease_not_active` [release skipped], `503 not_ready` + release ok, and `503 not_ready` + release fails, plus the inner-`task_group` variant as an extra case); verifies `__aexit__` STILL runs shielded cleanup, re-raises the stripped remainder (with notes attached, `exc.subgroup(cancelled_cls) is None`, skipping `checkpoint_if_cancelled()`), and proves no helper task outlives the block (`anyio.get_running_tasks()` restored and outer sibling task keeps running) |
| `test_cancellation_only_base_exception_group_treated_as_outer_cancellation` | N2-1.3; verifies a `BaseExceptionGroup` containing ONLY cancellations (classified via `split(cancelled_cls)`) propagates as row 8 outer cancellation with NO notes attached (tested on both backends if constructible; otherwise documented in hand-back) |
| `test_exceptions_escaping_task_group_wrap_in_exception_group` | Behaviour #2; 0018 Section 8 "At the caller's enclosing `task_group` boundary"; `LeaseLostError`, `LeaseReleaseError`, and `body_exc` are unwrapped inside `tg` and wrapped in `ExceptionGroup` catchable with `except*` outside `tg` on both backends |

#### 4. Renew paths (retryable, attempt timeout vs `renew_scope` cancel, shutdown window, fatal, body-calls-release)

| Named test in `tests/test_hold_lease.py` | Criteria / precedence rows / paths covered |
| --- | --- |
| `test_renew_lease_not_active_cancels_body_skips_release_and_raises_lease_lost` | Behaviour #4; Precedence row 3 (release skipped); **Fail-then-pass mutation #2** + A2/N2-3 watchdog (unblocks all gates and `_FakeSleep` after `2.0` s so swallowing the renew error fails promptly instead of hanging); `409 lease_not_active` -> exact 1 renew, 0 retries, 0 release calls, body cancelled, raises `LeaseLostError(lease_id, consumer_id, cause=LeaseNotActiveError)` chained `from cause`, `held.release_result is None`; `snapshot(error_view(err))` |
| `test_renew_lease_not_yours_cancels_body_skips_release_and_raises_lease_lost` | Behaviour #4; Precedence row 3 (release skipped); A2/N2-3 watchdog; `403 lease_not_yours` -> exact 1 renew, 0 retries, 0 release calls, body cancelled, raises `LeaseLostError(cause=LeaseNotYoursError)` chained `from cause`, `held.release_result is None`; `snapshot(error_view(err))` |
| `test_renew_lease_not_active_body_returns_normally_without_checkpoint_raises_lease_lost` | Behaviour #4; Precedence row 3 (normal body return after fatal renew); body returns without hitting a checkpoint after `body_scope.cancel()` -> exit release still skipped, raises `LeaseLostError` chained `from cause` |
| `test_inflight_renew_failing_during_exit_shutdown_still_raises_lease_lost` | A1 & N2-2 (shutdown window, `stopping_renewal`), N2-3 watchdog; body returns normally while a renew `respx2` `side_effect` awaits a gate and, when cancelled during `renew_scope.cancel()`, raises a foreign `RuntimeError` from its `except`/`finally` so `renew_error` appears ONLY during `renew_done.wait()` -> `__aexit__` reads `renew_error` after `renew_done.wait()`, still runs exit release, and raises `LeaseLostError(cause=RuntimeError)` (fails if `renew_error` is read before `renew_done.wait()`). Subcase (a) (`409` after `renew_scope.cancel()`) is omitted because delivering an HTTP reply after cancellation requires a self-shielding transport (caller misuse per the 2026-12-12 ruling); `DeliverShutdownRenewLeaseEnded` remains in `helper.allium` as modelling |
| `test_body_calling_client_release_then_renew_raises_lease_lost_skips_exit` | 0018 Section 8 "Do not call `client.release(...)`" outcome 1; A2/N2-3 watchdog; body calls `client.release`, subsequent renew gets `409 lease_not_active` -> cancels body, skips exit release, raises `LeaseLostError(cause=LeaseNotActiveError)`, `held.release_result is None` |
| `test_body_calling_client_release_then_exiting_raises_lease_release_error` | 0018 Section 8 "Do not call `client.release(...)`" outcome 2; body calls `client.release` and exits before next renew -> `__aexit__` release gets `409 lease_not_active` -> raises `LeaseReleaseError(cause=LeaseNotActiveError, timed_out=False)`, `held.release_result is None` |
| `test_renew_retries_transport_and_408_and_recovers` | Behaviour #5; parametrized over `httpx2.ConnectError`, `httpx2.ReadError`, `httpx2.ReadTimeout`, and `408 request_timeout`; verifies retry sleeps match `policy.renew_retry_delays`, recovers on retry updating `held.expires_at`, resets retry counter so next cycle sleeps `renew_interval` and starts fresh |
| `test_renew_retries_exhausted_at_default_policy_delays` | Behaviour #5 & N6a; A2/N2-3 watchdog; `dataclasses.replace(DEFAULT_LEASE_HOLD_POLICY, sleep=fake_sleep)` -> exact 6 renew attempts, exact recorded delays `[30.0, 1.0, 2.0, 4.0, 8.0, 16.0]` (no extra sleep after attempt 6), cancels body, still sends exit release, raises `LeaseLostError` |
| `test_renew_zero_delay_entry_still_invokes_policy_sleep` | Behaviour #5 & N6b; `renew_retry_delays=(0.0, 1.0)` -> verifies `policy.sleep(0.0)` is invoked and recorded in `fake_sleep.delays` before attempt 2 |
| `test_renew_retryable_failure_then_lease_not_active_on_retry_skips_release` | Behaviour #4, #5 & N6c; A2/N2-3 watchdog; attempt 1 fails with `408 request_timeout` (and separately `httpx2.ConnectError`), retry attempt 2 answers `409 lease_not_active` -> stops immediately with zero further retries, `LeaseLostError.cause` is `LeaseNotActiveError`, exit release is skipped, `held.release_result is None` |
| `test_renew_retries_exhausted_uses_last_cause_matches_delays_and_still_runs_release` | Behaviour #5; Precedence rows 3 & 4; A2/N2-3 watchdog; mixed sequence `ConnectError` -> `408 request_timeout` -> `ReadTimeout` with `renew_retry_delays=(0.5, 1.5)` -> exact 3 attempts, exact recorded delays `[renew_interval, 0.5, 1.5]` (no sleep after final attempt), cancels body, STILL sends exit release (verified for both release-succeeds Row 3 with `held.release_result` populated AND release-fails Row 4 with `add_note`), raises `LeaseLostError` whose `cause` and `__cause__` are the final `TransportTimeoutError`; `snapshot(error_view(err))` |
| `test_renew_zero_retry_delays_fails_after_single_attempt_without_retry_sleep` | Behaviour #5; A2/N2-3 watchdog; `renew_retry_delays=()` -> 1 attempt, recorded sleeps `[renew_interval]` only, cancels body, still sends exit release, raises `LeaseLostError` |
| `test_renew_attempt_timeout_produces_retryable_transport_timeout_and_recovers` | Behaviour #5; A2/N2-3 watchdog + tiny real `renew_attempt_timeout` (`0.03` s, with inline comment): stalled attempt exceeds deadline -> converted to retryable `TransportTimeoutError` (`__cause__ is None`), retries after backoff, recovers on attempt 2 updating `held.expires_at` (`not watchdog.fired`) |
| `test_renew_attempt_timeout_exhausted_raises_lease_lost_with_no_inner_cause` | Behaviour #5; A2/N2-3 watchdog + tiny real `renew_attempt_timeout` (`0.03` s, with inline comment) and `renew_retry_delays=()`: raises `LeaseLostError` with `isinstance(err.cause, TransportTimeoutError)`, `err.cause.__cause__ is None`, `err.__cause__ is err.cause`, still runs exit release (`not watchdog.fired`); `snapshot(error_view(err))` |
| `test_renew_scope_cancel_during_inflight_renew_not_treated_as_attempt_timeout` | 0018 Section 8 attempt timeout vs `renew_scope` cancellation; A2/N2-3 watchdog + generous `renew_attempt_timeout=5.0`, renew blocked on an `anyio.Event`, body returns normally -> `__aexit__` cancels `renew_scope`, renew aborted promptly well under `1.0` s (`not watchdog.fired`), 0 retries, no `LeaseLostError`, exit release runs and returns normally with `held.release_result` populated |
| `test_renew_other_fatal_errors_do_not_retry_and_still_run_release` | Behaviour #5; Precedence row 3; A2/N2-3 watchdog; parametrized over `BadRequestError` (`400`), `BodyTooLargeError` (`413`), `NotReadyError` (`503`), `ProtocolError` (malformed `200` / `500`), and foreign transport/hook `ValueError` -> exact 1 renew, 0 retries, no retry sleep, cancels body, STILL runs exit release, raises `LeaseLostError` chained `from cause`; `snapshot(error_view(err))` |
| `test_renew_client_closed_error_is_fatal_not_retryable` | Maintainer ruling (2026-12-12) & N6d; Precedence row 4; A2/N2-3 watchdog; tests BOTH (a) caller-supplied `httpx2.AsyncClient` closed before the renew attempt AND (b) caller-supplied `httpx2.AsyncClient` closed WHILE a renew is in flight (R1, via async `respx2` `side_effect` closing client before raising `httpx2.ReadError` / `RuntimeError`) -> exact 1 renew attempt raises `ClientClosedError` (never retried; `fake_sleep.delays == [policy.renew_interval]`), cancels body, exit release attempted and fails with `LeaseReleaseError(cause=ClientClosedError, timed_out=False)` attached via `add_note(...)`, raises `LeaseLostError(cause=ClientClosedError)` chained `from cause`; `snapshot(error_view(err))` |
| `test_renew_raising_custom_sleep_is_fatal_and_still_runs_release` | 0018 Section 8 fatal rule; A2/N2-3 watchdog; custom `policy.sleep` raising `RuntimeError` on initial interval sleep (both synchronous-before-await and after-await) and on retry-backoff sleep after a `408` -> fatal immediately, cancels body, still runs exit release, raises `LeaseLostError(cause=sleep_exc)` chained `from cause`; `snapshot(error_view(err))` |

#### 5. Exit release paths and complete 8-row exception-precedence matrix

| Named test in `tests/test_hold_lease.py` | Criteria / precedence rows / paths covered |
| --- | --- |
| `test_exit_release_failure_raises_lease_release_error` | Behaviour #6; Precedence row 2 (non-timeout); parametrized over `LeaseNotActiveError` (silent lapse), `LeaseNotYoursError`, `RequestTimeoutError` (`408`), `NotReadyError` (`503`), `TransportError`, `TransportTimeoutError`, `ProtocolError`, `ClientClosedError`, and foreign hook `Exception` -> raises `LeaseReleaseError(lease_id, consumer_id, cause=exc, timed_out=False)` chained `from exc`, `held.release_result is None`; `snapshot(error_view(err))` |
| `test_exit_release_timeout_exits_within_bound_and_raises_lease_release_error` | Behaviour #6; Precedence row 2 (timeout); A2/N2-3 watchdog + tiny real `release_timeout` (`0.03` s, with inline comment): stalled release cancelled at bound, exits well under `1.0` s (`not watchdog.fired`), raises `LeaseReleaseError(lease_id, consumer_id, cause=None, timed_out=True)` with `__cause__ is None`, `held.release_result is None`; `snapshot(error_view(err))` |
| `test_outer_cancellation_runs_shielded_release_and_propagates` | Behaviour #3; Precedence row 8 (during body, release ok); **Fail-then-pass mutation #1** (N2, N2-3 watchdog, N2-4: release `respx2` `side_effect` awaits `anyio.lowlevel.checkpoint()` so the shielded pass is instant and unshielding ONLY the exit release block deterministically cancels `release` before completing while renew shutdown stays shielded) -> verifies shielded release completes and populates `held.release_result`, and outer `Cancelled` propagates unchanged |
| `test_outer_cancellation_bounded_when_release_stalls` | Behaviour #3 & #6; Precedence row 8 (during body, release timeout); A2/N2-3 watchdog + tiny real `release_timeout` (`0.03` s, with inline comment): outer cancel during body + stalled release exits within bound (`not watchdog.fired`), `held.release_result is None`, outer `Cancelled` propagates (not `LeaseReleaseError`) |
| `test_outer_cancellation_propagates_when_release_fails` | Behaviour #3 & #6; Precedence row 8 (during body, release error); outer cancel during body + release fails (`TransportError`, `LeaseNotActiveError`) -> outer `Cancelled` propagates (not `LeaseReleaseError`) |
| `test_outer_cancellation_propagates_when_renew_also_failed` | Behaviour #3; Precedence row 8 (during body with `renew_error`); outer cancel during body alongside `renew_error` (both release-skipped and release-failed) -> outer `Cancelled` propagates (not `LeaseLostError`) |
| `test_precedence_row_3_and_4_normal_and_helper_cancel_with_release_outcomes` | Precedence rows 3 & 4 (`add_note` row 4); A2/N2-3 watchdog; covers (3c) helper-cancelled + non-lease-ended renew + release ok (`held.release_result` populated, no notes), (3d) normal-return-after-fatal-renew + release ok, (4a) helper-cancelled + renew failed + release failed (`LeaseLostError` with `LeaseReleaseError` note), (4b) helper-cancelled + renew failed + release timed out (`LeaseLostError` with timeout `LeaseReleaseError` note), and (4c) normal-return-after-fatal-renew + release failed (`LeaseLostError` with note) |
| `test_precedence_row_6_body_exception_attaches_release_error_note` | Precedence row 6 (`add_note` row 6); A2/N2-3 watchdog on timeout case; body raises `body_exc` + exit release fails (both exception and timeout) -> re-raises exact `body_exc` unchanged with `release_error` in `body_exc.__notes__`, `held.release_result is None` |
| `test_precedence_row_7_body_exception_attaches_renew_and_release_notes` | Precedence row 7 (`add_note` row 7); A2/N2-3 watchdog on timeout case; body raises `body_exc` + `renew_error` across (7a) release skipped (`LeaseNotActiveError`, 1 note), (7b) release succeeded (1 note, `held.release_result` populated), and (7c) release failed or timed out (2 notes: `renew_error` and `release_error`, `held.release_result is None`) |
| `test_precedence_checkpoint_if_cancelled_delivers_late_outer_cancel_on_rows_1_to_4` | Precedence row 8 via `checkpoint_if_cancelled()` on rows 1–4 (and N4); outer scope is cancelled before `checkpoint_if_cancelled()` across: Row 1 (normal + cancel during release ok), Row 2 (normal + cancel during release fail), Row 3a (fatal non-lease-ended renew + cancel during release ok), Row 3b (N4 redesigned release-skipped case: after `409 lease_not_active` sets `renew_error`, body inside its own `CancelScope(shield=True)` cancels outer scope and returns normally without a checkpoint), and Row 4 (fatal renew + cancel during release fail) -> `checkpoint_if_cancelled()` delivers pending outer `Cancelled` in every case |
| `test_precedence_body_exception_skips_checkpoint_if_cancelled_on_rows_5_to_7` | Precedence rows 5–7 (`checkpoint_if_cancelled()` skipped); outer scope is cancelled DURING shielded cleanup after body raised `body_exc` across Row 5 (release ok), Row 6 (release failed), and Row 7 (renew + release failed) -> `checkpoint_if_cancelled()` is skipped, exact `body_exc` (with notes on rows 6–7) propagates unchanged while `outer.cancel_called is True` and `outer.cancelled_caught is False` |

#### 6. Lost-batch recovery, task cleanup on every path, and sibling isolation

| Named test in `tests/test_hold_lease.py` | Criteria / decision 0018 clauses covered |
| --- | --- |
| `test_hold_lease_and_pull_docstrings_carry_lost_batch_recovery_and_clock_guidance` | Behaviour #7; asserts `PachinkoClient.hold_lease`, `PachinkoClient.pull`, and `HeldLease` docstrings document `get_lease` -> `renew` -> `hold_lease` recovery guidance and example from decision 0018 Section 8, R1's in-flight `ClientClosedError` note, `expires_at` anchored monotonic clock semantics (upstream decision 0026), and `pull(limit=0)` pre-T46 pocket-claiming warning |
| `test_lost_batch_recovery_workflow_get_lease_renew_hold_lease` | Behaviour #7; runnable test on both backends executing decision 0018 Section 8's `get_lease -> renew -> hold_lease` workflow against `respx2`: (a) active lease recovered, renewed, held with `initial_expires_at=renewed.expires_at`, renewed in background, and released returning `PocketFate`; (b) lease lapses between `get_lease` and `renew` -> `LeaseNotActiveError` caught inside `tg` without disturbing sibling task; (c) `get_lease` returns `None` (`204`) so `hold_lease` is not entered |
| `test_no_helper_task_outlives_hold_lease_and_siblings_keep_running_across_all_paths` | Behaviour #8; A2/N2-3 watchdog; parametrized across EVERY path (`normal_return`, `body_raises`, `mixed_base_exception_group`, `outer_cancelled`, `renew_lease_not_active`, `renew_lease_not_yours`, `renew_retries_exhausted`, `renew_not_ready_fatal`, `renew_client_closed_fatal`, `renew_sleep_raises_fatal`, `release_fails`, `release_timeout`, `startup_aborted`); keeps a live sibling task ticking in the same `task_group`, snapshots `anyio.get_running_tasks()` task IDs before/during/after `hold_lease`, asserts exact task set restored immediately after `async with` exits (while `tg` stays open), `fake_sleep.active == 0`, zero further renew calls, and the sibling task continues ticking and finishes cleanly |

#### 7. Static structured-concurrency rule (`tests/test_structured_concurrency.py`, N9)

- Add `find_disallowed_create_task_group_calls(...)` plus tests:
  - `test_no_create_task_group_in_library_and_only_in_async_with_elsewhere`: verifies `src/pachinko_client/` never calls `anyio.create_task_group` (no hidden task groups) and every `create_task_group()` call in `tests/` and `scripts/` appears directly as an `ast.AsyncWith` `withitem`'s `context_expr` (verified zero existing files in `tests/` or `scripts/` trip the rule at `6f9a797`).
  - `test_create_task_group_ast_scan_positive_and_negative_controls`:
    - Positive controls in `src/`: bare `anyio.create_task_group()`, `async with anyio.create_task_group():`, dotted (`import anyio.abc; anyio.create_task_group()`), aliased (`import anyio as aio; aio.create_task_group()`, `from anyio import create_task_group as make_tg; make_tg()`, `from anyio._core._tasks import create_task_group`) are all caught.
    - Positive controls in `tests/` / `scripts/`: bare `tg = anyio.create_task_group()`, aliased (`from anyio import create_task_group as make_tg; tg = make_tg()`), sync `with anyio.create_task_group():`, and `stack.enter_async_context(anyio.create_task_group())` are all caught.
    - Negative controls in `tests/`: plain `async with anyio.create_task_group() as tg:` and multi-context `async with client, anyio.create_task_group() as tg:` pass.

### Inline snapshots (decision 0020)

- Representative error tests in `tests/test_hold_lease.py` place `snapshot(error_view(err))` from [`tests/snapshot_views.py`](../../../tests/snapshot_views.py) beside ordinary assertions (never in place of them): `LeaseLostError` (`LeaseNotActiveError`, `LeaseNotYoursError`, exhausted `TransportTimeoutError` including attempt timeout, `NotReadyError`, `ClientClosedError`, foreign `Exception`), `LeaseReleaseError` (`LeaseNotActiveError`, `TransportError`, `timed_out=True`), `InvalidArgumentError` (`LeaseHoldPolicy`, `LeaseLostError`/`LeaseReleaseError` constructor invariants, and `hold_lease.__aenter__`), and `ClientClosedError` (unentered/closed entry).
- Snapshot contents are never hand-written. In Phase 2, populate via `uv run --frozen pytest --inline-snapshot=create,fix tests/test_hold_lease.py` then verify via `uv run --frozen pytest --inline-snapshot=disable tests/test_hold_lease.py` (or `MANAGER TO RUN` `just snapshots` if offline `uv` cannot run).
- Left out of snapshots: normal happy-path multi-renew tests, timing/cancellation/sibling-task tests, `add_note` tests (asserted directly on `exc.__notes__`, which `error_view` does not render), and any OS- or Python-version-varying text. The root `--help` snapshots in `tests/test_cli.py` stay untouched.

### Fail-then-pass evidence plan (`MANAGER TO RUN` in Phase 2)

Both mutations are guaranteed killable and terminate promptly (never hang, A2/N2-3) against `tests/test_hold_lease.py`:

1. **Unshielded exit release mutation (N2, N2-4):** in `src/pachinko_client/_hold_lease.py` (`_HoldLeaseContextManager.__aexit__`), keep the first `with anyio.CancelScope(shield=True):` (renew-loop shutdown) shielded and change ONLY the second `with anyio.CancelScope(shield=True):` (around `await self._run_bounded_release()`) to `with anyio.CancelScope(shield=False):`. This causes `test_outer_cancellation_runs_shielded_release_and_propagates` to fail deterministically on both backends because renew shutdown finishes normally, `self._run_bounded_release()` enters the `respx2` release `side_effect`, and the stub's `await anyio.lowlevel.checkpoint()` cancels the release before it can complete or populate `held.release_result` (while the shielded pass is instant).
2. **Swallowed renew error mutation (A2, N2-3):** in `src/pachinko_client/_hold_lease.py`, swallowing the renew failure in `_renew_loop` (or skipping `raise renew_error from renew_error.cause` in `__aexit__`) causes `test_renew_lease_not_active_cancels_body_skips_release_and_raises_lease_lost` (and all other fatal-renew tests) to fail promptly on both backends — guarded by its in-test `2.0` s watchdog (unblocking stub gates, body gates, and `_FakeSleep`) so swallowing `body_scope.cancel()` fails on `assert not watchdog.fired` rather than hanging.

### Order of red-green steps (Phase 2, after `design` review clears)

1. **Surface, types, errors, and core helper (red -> green):**
   - Update `tests/test_api.py` (`EXPECTED_PUBLIC_ALL`, 43 -> 48 names) and write surface/type/invariant/validation/call-vs-`__aenter__` tests plus the two fail-then-pass tests (`test_outer_cancellation_runs_shielded_release_and_propagates` and `test_renew_lease_not_active_cancels_body_skips_release_and_raises_lease_lost`, with watchdogs and `checkpoint()` release stub) in `tests/test_hold_lease.py` (red).
   - Implement `LeaseLostError`, `LeaseReleaseError`, `LeaseHoldPolicy`, `DEFAULT_LEASE_HOLD_POLICY`, `HeldLease`, and `_HoldLeaseContextManager`/`hold_lease` in `src/pachinko_client/_hold_lease.py`, thin `PachinkoClient.hold_lease` + updated `pull` docstring in `src/pachinko_client/_client.py`, and re-exports in `src/pachinko_client/__init__.py` (green).
   - Commit and push as soon as the two fail-then-pass tests are green (`PUSHED <sha>`) so the manager can run the mutations early.
2. **Full behavioural, precedence, recovery, and concurrency suite (red -> green -> refactor):**
   - Add all remaining tests in `tests/test_hold_lease.py` (startup abort, delayed shield, explicit mixed `BaseExceptionGroup` + inner `task_group`, cancellation-only `BaseExceptionGroup`, shutdown-window foreign-exception renew failure, attempt timeout vs `renew_scope` cancel, default-delays exhaustion, `0` delay sleep, retryable-then-`409` skip release, in-flight `ClientClosedError`, raising sleep, UUIDv4 `409` wire fidelity, body-calls-release both outcomes, all 8 precedence rows including every `add_note` and `checkpoint_if_cancelled` row and redesigned N4 row-3 skip case, lost-batch recovery runnable test, task-cleanup & sibling-isolation across all paths) and the static `create_task_group` rule + positive/negative controls (N9) in `tests/test_structured_concurrency.py`.
   - Update `scripts/wheel_smoke.py` (`EXPECTED_PUBLIC_ALL`, `REQUIRED_PACKAGE_FILES`, `REQUIRED_SDIST_FILES`), `README.md`, and `AGENTS.md`.
   - Populate/verify inline snapshots, run all available checks (`pytest`, `mypy`, `ruff`, `tach`, `spec_gate`, `coverage`, `wheel_smoke`), draft `## Hand-back` (with `MANAGER TO RUN` for `just check`, fail-then-pass quotes, and `handback` reviews; review table recording A1, A2, N1–N9, A2-1, N2-1.1–N2-4; `Spec divergence` recording A1 and N3), commit, push, and report `READY FOR REVIEW <sha>`.

## Hand-back

### Review table

| ID | Reviewer | Moment | Finding | Disposition |
| --- | --- | --- | --- | --- |
| A1 | Astra | design (`6f9a797`) | `helper.allium` could not record a fatal renew failure once `hold_state = releasing`, yet decision 0018 step 7 reads `renew_error` strictly after `renew_scope.cancel()` and `renew_done.wait()`. Amend `helper.allium` spec-first for the shutdown window, read `renew_error` only after `renew_done.wait()`, and test an in-flight renew failing during shutdown. | fixed in `91277fd` (`stopping_renewal` state, `ConfirmRenewLoopStopped`, `DeliverShutdownRenew*`, updated `DelayedShieldingAndNoTaskOutlivesBlock` in `docs/specs/helper.allium`), `0b4f047` (test plan), `5c52a15` (`_HoldLeaseContextManager.__aexit__` reads `self._renew_error` after `renew_done.wait()`), and `628681d` (`test_inflight_renew_failing_during_exit_shutdown_still_raises_lease_lost`; refined per N2-2 below) |
| A2 | Astra | design (`6f9a797`) | Stalled-operation and body-cancellation tests had no independent hang rescue (no `pytest-timeout`); add an in-test sibling watchdog that opens gates after a real bound and fails on `watchdog_fired` so mutations never hang. | fixed in `0b4f047` (test plan), `c8e59f5` (`_Watchdog` / `_watchdog` helper), and `628681d` (applied across every stalled-operation, body-cancellation, delayed-shield, UUIDv4, N1, A1, and cancellation test; refined per N2-3 below) |
| N1 | Neon | design (`6f9a797`) | `body_scope.__exit__` re-raises a stripped remainder when exiting with a mixed `BaseExceptionGroup`; calling it outside cleanup skips renew shutdown, release, and notes, leaking the renew task. Guard `body_scope.__exit__` so cleanup always runs, classify the surviving remainder, and test on both backends including no-task-outlives. | fixed in `0b4f047` (test plan), `5c52a15` (`_exit_body_scope` / `_classify_body_exit` in `src/pachinko_client/_hold_lease.py`), and `628681d` (`test_mixed_base_exception_group_runs_cleanup_and_propagates_stripped_remainder`; refined per A2-1 / N2-1.1–N2-1.3 below) |
| N2 | Neon | design (`6f9a797`) | Mutation 1 as originally planned unshielded the entire cleanup block, cancelling `renew_done.wait()` before `release` ran. Keep renew shutdown shielded and leave only exit release unshielded so the test proves the release shield. | fixed in `0b4f047` (test plan), `5c52a15` (two adjacent `CancelScope(shield=True)` blocks in `_HoldLeaseContextManager.__aexit__` with zero intervening checkpoint), and `c8e59f5` / `628681d` (`test_outer_cancellation_runs_shielded_release_and_propagates`; refined per N2-4 below) |
| N3 | Neon | design (`6f9a797`) | `helper.allium` `CallerOwnedLostBatchRecovery` omitted in-flight `ClientClosedError` on `pull` (maintainer ruling R1 of 2026-12-12), diverging from `lease.allium` and `client.allium`. | fixed in `91277fd` (`docs/specs/helper.allium` updated `CallerOwnedLostBatchRecovery` to include in-flight `ClientClosedError`), `0b4f047` (test plan wording), and `5c52a15` / `628681d` (`PachinkoClient.hold_lease` / `pull` docstrings and `test_hold_lease_and_pull_docstrings_carry_lost_batch_recovery_and_clock_guidance`) |
| N4 | Neon | design (`6f9a797`) | Row-3 "late outer cancel during `renew_done.wait()` with release skipped" is unreachable because `renew_done` is already set before `__aexit__` on `lease_not_active`; redesign so the body cancels the outer scope inside its own shielded scope and returns without a checkpoint. | fixed in `0b4f047` (test plan) and `628681d` (`row-3b-renew-lost-release-skipped` case in `test_precedence_checkpoint_if_cancelled_delivers_late_outer_cancel_on_rows_1_to_4`) |
| N5 | Neon | design (`6f9a797`) | Do not stub `200` renew/release for a UUIDv4 `lease_id`: at the pin, well-formed non-v7 UUIDs answer `409 lease_not_active` (`http-api.md`, "Routes"). Use UUIDv7 for every `200` stub and test UUIDv4 returning `409 lease_not_active`. | fixed in `0b4f047` (test plan) and `628681d` (all `200` stubs use UUIDv7; added `test_uuidv4_lease_id_reaches_service_and_maps_409_lease_not_active`) |
| N6 | Neon | design (`6f9a797`) | Add tests for: (a) exhaustion at `DEFAULT_LEASE_HOLD_POLICY` delays with only `sleep` swapped (`[30.0, 1.0, 2.0, 4.0, 8.0, 16.0]`); (b) a `0` entry in `renew_retry_delays` still calls `policy.sleep(0)`; (c) retryable failure then `409 lease_not_active` on retry skips release; (d) in-flight `ClientClosedError` (supplied client closed mid-renew) is fatal with zero retries. | fixed in `0b4f047` (test plan) and `628681d` (`test_renew_retries_exhausted_at_default_policy_delays`, `test_renew_zero_delay_entry_still_invokes_policy_sleep`, `test_renew_retryable_failure_then_lease_not_active_on_retry_skips_release`, `test_renew_client_closed_error_is_fatal_not_retryable`) |
| N7 | Neon | design (`6f9a797`) | Placing `LeaseLostError`/`LeaseReleaseError` in `_errors.py` creates an `_errors <-> _codecs` cycle (`LeaseId`). Define both in `_hold_lease.py` as direct `PachinkoError` subclasses and enforce constructor invariants raising `InvalidArgumentError`. | fixed in `0b4f047` (test plan), `5c52a15` (`LeaseLostError` and `LeaseReleaseError` defined in `src/pachinko_client/_hold_lease.py` with invariant checks; `_errors.py` untouched), and `c8e59f5` / `628681d` (`test_lease_lost_and_release_error_hierarchy_invariants_and_pickle` and `tests/test_refusals.py`) |
| N8 | Neon | design (`6f9a797`) | Snapshot commands in the test plan bypass `just snapshots`. | rebutted (manager): the builder sandbox lacks `just` and runs the recipe's two commands directly, and the manager re-runs `just snapshots` after every pull |
| N9 | Neon | design (`6f9a797`) | Extend `create_task_group` AST positive/negative controls (`async with` caught in `src/`; aliased call, sync `with`, and `enter_async_context(...)` caught in `tests/`; plain `async with anyio.create_task_group() as tg:` passes in `tests/`). | fixed in `0b4f047` (test plan) and `628681d` (`find_disallowed_create_task_group_calls`, `test_no_create_task_group_in_library_and_only_in_async_with_elsewhere`, `test_create_task_group_ast_scan_positive_and_negative_controls` in `tests/test_structured_concurrency.py`) |
| A2-1 / N2-1.1 / N2-1.2 | Astra, Neon | design re-review (`0b4f047`) | Inner-task-group mixed cancellation reaches `body_scope.__exit__` differently across backends; test the explicit `BaseExceptionGroup("mixed", [cancelled, ValueError(...)])` form so `body_scope.__exit__` raises a stripped remainder on BOTH backends, re-raise that remainder (never returning `False`), and assert `exc.subgroup(cancelled_cls) is None`. | fixed in `c8e59f5` (test plan), `5c52a15` / `628681d` / `540ba41c5538d502337ba322323e9e528b1457c4` (`__aexit__` runs shielded cleanup inside `finally:` and lets the stripped remainder re-raise directly with notes attached), and `628681d` (`test_mixed_base_exception_group_runs_cleanup_and_propagates_stripped_remainder` covering both the explicit form and the inner-task-group form on both backends) |
| N2-1.3 | Neon | design re-review (`0b4f047`) | Classify a surviving/raised remainder with `split(cancelled_cls)`: a `BaseExceptionGroup` containing only cancellations is row 8 outer cancellation (no notes), not `body_exc`. | fixed in `c8e59f5` (test plan), `5c52a15` / `628681d` / `540ba41c5538d502337ba322323e9e528b1457c4` (`_is_pure_cancellation` and unified `_classify_body_exit` in `src/pachinko_client/_hold_lease.py`), and `628681d` (`test_cancellation_only_base_exception_group_treated_as_outer_cancellation` on both backends) |
| N2-2 | Neon | design re-review (`0b4f047`) | Drop subcase (a) (`409` after `renew_scope.cancel()` requires a self-shielding transport — caller misuse per 2026-12-12 ruling); keep subcase (b) raising foreign `RuntimeError` from `except`/`finally` on cancel during `renew_done.wait()`, with watchdog. | fixed in `c8e59f5` (test plan) and `628681d` (`test_inflight_renew_failing_during_exit_shutdown_still_raises_lease_lost`; `DeliverShutdownRenewLeaseEnded` kept in `docs/specs/helper.allium` as modelling) |
| N2-3 | Neon | design re-review (`0b4f047`) | Every watchdog must unblock ALL gates the test can block on (stub gates, body gate, and `_FakeSleep` switched to pass-through) before setting `watchdog_fired`; add watchdogs to delayed-shield, UUIDv4, N1, A1, and release-stub cancellation tests. | fixed in `c8e59f5` (`_FakeSleep.open_pass_through()` and `_watchdog`), `628681d` (applied to all named tests), and `540ba41c5538d502337ba322323e9e528b1457c4` (`HA2 / HN1` pass-through for `wait_started` and `child_ready`) |
| N2-4 | Neon | design re-review (`0b4f047`) | State explicitly that the release stub in the cancellation test awaits `anyio.lowlevel.checkpoint()`, so the shielded pass is instant and the unshielded release mutation fails deterministically. | fixed in `c8e59f5` (test plan and `test_outer_cancellation_runs_shielded_release_and_propagates`) |
| HA1 | Astra | handback (`7f73a13`) | `LeaseLostError` and `LeaseReleaseError` formatted `str(cause)` without guarding against unprintable causes (`ValueError(10**5000)` raises a new `ValueError`), letting a custom `policy.sleep` error escape `_renew_loop` into `task_group` and a release hook error replace `body_exc`. | fixed in `540ba41c5538d502337ba322323e9e528b1457c4` (`_format_exception_cause` in `src/pachinko_client/_hold_lease.py` fell back to `<type>: <unprintable>` while keeping the original `cause`; tested `ValueError(10**5000)` and `_BrokenStrError` in sync `test_lease_lost_and_release_error_format_unprintable_causes_defensively`, and `ValueError(10**5000)` on both backends in `test_unprintable_cause_in_renew_sleep_never_escapes_into_task_group` and `test_unprintable_cause_in_exit_release_never_replaces_body_exc`); later superseded structurally in `72551e794e676c4355bf54a3c7c2f34d1241a5f7` (see `HB3-A1` / `HB3-A2` / `HB3-N1`) |
| HA2 / HN1 | Astra, Neon | handback (`7f73a13`) | `_FakeSleep.open_pass_through()` did not unblock `fake_sleep.wait_started(n)`, so mutating `self._renew_scope.shield = True` to `pass` hung `test_delayed_shield_keeps_renewing_while_body_drains_under_cancelled_task_group` inside its shielded drain. | fixed in `540ba41c5538d502337ba322323e9e528b1457c4` (`_FakeSleep.open_pass_through()` sets every `_started` and `_gates` event and `wait_started()` returns immediately once pass-through is active; registered `child_ready` and `renew_entered` on `_watchdog`; audited every `wait_started` and shielded wait; verified the no-delayed-shield mutation fails in ~4.6 s across both backends with no hang) |
| HN2 | Neon | handback (`7f73a13`) | Remove avoidable `# noqa` suppressions in `src/`: `FBT001` on `_reconstruct_lease_release_error`, `BLE001` in `_attempt_single_renew`, and `BLE001` in `_exit_body_scope` if restructurable without duplicating cleanup. | fixed in `540ba41c5538d502337ba322323e9e528b1457c4` (derived `timed_out=cause is None` in `_reconstruct_lease_release_error`, caught only `(TransportError, RequestTimeoutError)` in `_attempt_single_renew` so fatal exceptions flow to `_renew_loop`, and replaced `_exit_body_scope` with `try / finally` + `body_exit_returned` + `sys.exception()` in `__aexit__` with zero duplicated cleanup); `_format_exception_cause`'s `BLE001` was then deleted in `72551e794e676c4355bf54a3c7c2f34d1241a5f7`, leaving only the two decision-0018-required `BLE001`s in `src/` (`_renew_loop` and `_run_bounded_release`) |
| HN3 | Neon | handback (`7f73a13`) | `HeldLease`, `HeldLease.expires_at`, `PachinkoClient.hold_lease`, and `PachinkoClient.pull` docstrings must state `expires_at` is not comparable with the local wall clock and falls behind wall time across a host suspend (decision 0018 Section 5), and the docstring test must assert it. | fixed in `540ba41c5538d502337ba322323e9e528b1457c4` (updated all four docstrings in `src/pachinko_client/_hold_lease.py` and `src/pachinko_client/_client.py`, and extended `test_hold_lease_and_pull_docstrings_carry_lost_batch_recovery_and_clock_guidance` to check both phrases on all four) |
| HN4 | Neon | handback (`7f73a13`) | Replace the two `# noqa: S301` `pickle.loads` calls in `tests/test_hold_lease.py` with a restricted `Unpickler`, and add `snapshot(error_view(err))` beside `InvalidArgumentError` assertions for constructor invariants and `hold_lease.__aenter__`. | fixed in `540ba41c5538d502337ba322323e9e528b1457c4` (added `_HoldLeaseErrorUnpickler` removing both `# noqa: S301` suppressions, and added inline `snapshot(error_view(err))` blocks for constructor invariants and `__aenter__` validation generated via `--inline-snapshot=create,fix` and verified with `--inline-snapshot=disable`) |
| HN5 | Neon | handback (`7f73a13`) | Extend the all-paths task-cleanup/sibling matrix with `408` exhaustion, `renew_attempt_timeout` exhaustion, and normal exit cancelling an in-flight renew; remove the `renew_sleep_raises_fatal` exemption from `during_extra_tasks`. | fixed in `540ba41c5538d502337ba322323e9e528b1457c4` (expanded `test_no_helper_task_outlives_hold_lease_and_siblings_keep_running_across_all_paths` from 13 to 16 paths adding `renew_408_exhausted`, `renew_attempt_timeout_exhausted`, and `normal_exit_cancels_inflight_renew`; switched `renew_sleep_raises_fatal` to `sync=False` so it checks `during_extra_tasks == 1` while the body runs) |
| HN6 | Neon | handback (`7f73a13`) | Every review-table row must state the finding and its disposition with commit or reason (specifically `N8`), and include rows for this handback round and the `/implement` code-review. | fixed in `0751695` / `82fd77234c5712058fdf7b531c909f221d766bbb` (expanded `N8` finding and rebuttal reason and added all handback-round and code-review rows) |
| — | `/implement` code-review | handback (`7f73a13`) | No important findings. | — |
| HB2-A1 | Astra | handback round 2 (`82fd77234c5712058fdf7b531c909f221d766bbb`) | `_format_exception_cause` guarded only `str(cause)`; if `__str__` returns a `str` subclass whose `__format__` raises, the f-string after the guard raises, letting `LeaseLostError`/`LeaseReleaseError` escape `_renew_loop` into `task_group` or replace `body_exc` on exit release. | fixed in `a17b8df9edc567bb8a7f04ca06ca2b82a187955c` (moved `return f"{type_name}: {cause}"` inside `try / except Exception` in `_format_exception_cause`; tested `ValueError(10**5000)`, `_BrokenStrError`, `_BrokenFormatError`, and `_HookError` returning `_UnformattableMessage(str)` in sync `test_lease_lost_and_release_error_format_unprintable_causes_defensively`, and `ValueError(10**5000)` and `_HookError` on both backends in `test_unprintable_cause_in_renew_sleep_never_escapes_into_task_group` and `test_unprintable_cause_in_exit_release_never_replaces_body_exc`); later superseded structurally in `72551e794e676c4355bf54a3c7c2f34d1241a5f7` (see `HB3-A1` / `HB3-A2` / `HB3-N1`) |
| — | Neon | handback round 2 (`82fd77234c5712058fdf7b531c909f221d766bbb`) | No findings. | — |
| HB3-A1 | Astra | handback round 3 (`a4fe562f9f313b11111602cecc9ec4c9a6c35518`) | Further hostile-cause escape in `_format_exception_cause` (grouped with `HB3-A2` and `HB3-N1`: `str`-subclass or metaclass `__name__`, or a cause `__format__` raising a `BaseException` subclass); end structurally by stopping cause rendering in error messages. | fixed in `72551e794e676c4355bf54a3c7c2f34d1241a5f7` (deleted `_format_exception_cause` and its `# noqa: BLE001` in `src/pachinko_client/_hold_lease.py`; `LeaseLostError` and `LeaseReleaseError` build their detail solely from validated `lease_id` and `consumer_id` without calling `str`, `repr`, `format`, or `__name__` on `cause`, while keeping the original `cause` on `.cause` and `__cause__`; tested all five hostile causes — `ValueError(10**5000)`, `_HookError` returning `_UnformattableMessage(str)`, `_BadNameError` with `_UnformattableMessage` class `__name__`, `_MetaNameError` with raising metaclass `__name__`, and `_BaseExcFormatError` whose `__format__` raises a `BaseException` subclass — across sync `test_lease_lost_and_release_error_format_unprintable_causes_defensively` [both constructors] and both-backend `test_unprintable_cause_in_renew_sleep_never_escapes_into_task_group` and `test_unprintable_cause_in_exit_release_never_replaces_body_exc`; regenerated `error_view` inline snapshots via `--inline-snapshot=create,fix` and verified with `--inline-snapshot=disable`) |
| HB3-A2 | Astra | handback round 3 (`a4fe562f9f313b11111602cecc9ec4c9a6c35518`) | Further hostile-cause escape in `_format_exception_cause` (grouped with `HB3-A1` and `HB3-N1`; end structurally by stopping cause rendering in error messages). | fixed in `72551e794e676c4355bf54a3c7c2f34d1241a5f7` (same structural fix, 5-cause test matrix across all three tests, and snapshot regeneration as `HB3-A1`) |
| HB3-N1 | Neon | handback round 3 (`a4fe562f9f313b11111602cecc9ec4c9a6c35518`) | Further hostile-cause escape in `_format_exception_cause` (grouped with `HB3-A1` and `HB3-A2`; end structurally by stopping cause rendering in error messages). | fixed in `72551e794e676c4355bf54a3c7c2f34d1241a5f7` (same structural fix, 5-cause test matrix across all three tests, and snapshot regeneration as `HB3-A1`) |
| HB3-N2 | Neon | handback round 3 (`a4fe562f9f313b11111602cecc9ec4c9a6c35518`) | Hand-back's `HB2-A1` row overstated test coverage (`_BrokenFormatError` was only in the sync constructor test, not on both async backends); rewrite `HA1` and `HB2-A1` rows to state exact per-test cause coverage and add `HB3-*` rows. | fixed in `bc3512a594a6ae7ce986634fac36acc5564a1316` (rewrote `HA1` and `HB2-A1` rows above to list the exact causes covered by each sync and async test in each commit, and added `HB3-A1`, `HB3-A2`, `HB3-N1`, and `HB3-N2` rows) |
| — | Astra | handback round 4 (`bc3512a594a6ae7ce986634fac36acc5564a1316`) | No findings. | — |
| — | Neon | handback round 4 (`bc3512a594a6ae7ce986634fac36acc5564a1316`) | No findings. | — |

#### Review runs

Every run used the README's review protocol from the worktree root, Astra (`codex exec -m gpt-6-astra -s read-only`) and Neon (`agy --model gemini-4-neon-high --mode plan`) in parallel, with the upstream sources fetched at `2df967e4149c31a71b515d55093835d84905494e` into `ai_tmp/upstream/`. Neon ran in the maintainer-approved no-shell form for every run (scoped diff saved as a patch file, no shell commands, built-in file tools only). Each run exited 0 for both reviewers, wrote both reviews non-empty on the first attempt (no re-runs), and left the worktree unchanged by the README's `snap` comparison.

| Run | Moment | Scope | Astra | Neon |
| --- | --- | --- | --- | --- |
| `mvp-09-design` | design | `4c49ddc..249418f` (spec confirmation and test plan) | A1, A2 | N1–N9 |
| `mvp-09-design2` | design (fix round) | `6f9a797..0b4f047` | A2-1 | N2-1 to N2-4 |
| `mvp-09-handback` | handback | `main...HEAD` at `7f73a13` | HA1, HA2 | HN1–HN6 |
| `/implement` code-review (high) | handback | `main...HEAD` at `7f73a13` | no important findings | — |
| `mvp-09-handback2` | handback (fix round) | `7f73a13..82fd772` | HB2-A1 | no findings |
| `mvp-09-handback3` | handback (fix round) | `82fd772..a4fe562` | HB3-A1, HB3-A2 | HB3-N1, HB3-N2 |
| `mvp-09-handback4` | handback (fix round) | `a4fe562..bc3512a594a6ae7ce986634fac36acc5564a1316` | no findings | no findings |

### Gate and fail-then-pass evidence

- **`just check` (manager, at `bc3512a594a6ae7ce986634fac36acc5564a1316`):** passed, worktree and index unchanged. `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`; `2837 passed in 224.66s`; last line `wheel_smoke cli: pachinko-client 0.0.0 verified via console script and python -m`. Earlier gates: baseline at `4c49ddc` (`2195 passed`), after the merge of `main` at `6f9a797` (`2576 passed`), `7f73a13` (`2806 passed`), `82fd772` (`2817 passed`), `a4fe562` (`2821 passed`). One gate failed and was fixed: at `0751695`, `typos` flagged the short SHA of the first handback fix commit (its letters read as a misspelling); `82fd772` cites that commit by its full SHA instead, with `_typos.toml` unchanged.
- **`just snapshots` (manager):** run after every pull; it changed no file at `6f9a797`, `7f73a13`, `0751695`, `a4fe562` or the final commit. The root `--help` snapshot is unchanged.
- **`just lint` (`prek`, `lychee`):** passed as part of `just check` above.
- **`just spec-gate`:** passed as part of `just check` above.
- **Merge, not rebase, onto current `main`:** `origin/main` moved to `27a3ee3f87a7ee29aadd13e93f4ad5746eb78ca6` (ticket 08, batch publish) while this ticket was in progress. With a live remote builder and no force-push, the manager brought it in by merge (`6f9a797faa8b02081a3e81a346c8bec1e9a02937`), not rebase. The merge had no conflicts; ticket 08's `PublishRecord`, `BatchPublishOutcome` and `decode_payload` stay in `__all__` and its exact assertions beside this ticket's five names, `just snapshots` changed nothing, and `just check` passed. `origin/main` has not moved since.
- **Local builder checks run on `72551e794e676c4355bf54a3c7c2f34d1241a5f7` (Python 3.15.2 `.venv` synced from `uv.lock`, offline):**
  - `uv run --frozen ruff check .`, `uv run --frozen ruff format --check .`, `uv run --frozen python scripts/check_py_lint.py`: exited `0` (`All checks passed!`, `63 files already formatted`; only the 2 decision-0018-required `BLE001` comments remain in all of `src/` — `_renew_loop` and `_run_bounded_release` — and zero `S301` in `tests/test_hold_lease.py`).
  - `uv run --frozen mypy`, `uv run --frozen python scripts/check_py_typecheck.py`: exited `0` (`Success: no issues found in 63 source files`).
  - `uv run --frozen tach check`, `uv run --frozen tach check-external`, `uv run --frozen python scripts/check_boundaries.py`: exited `0` (`All modules validated!`, `All external dependencies validated!`; zero edits to `tach.toml`, `docs/boundaries.md`, or `tests/test_boundaries.py`).
  - `uv run --frozen python scripts/check_toml.py`: exited `0`.
  - `uv run --frozen python scripts/spec_gate.py`: exited `0` (`alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`).
  - `uv run --frozen python scripts/secret_scan.py`: exited `0` (`gitleaks` and `detect private key` passed).
  - `uv lock --check --offline` and `uv run --frozen python scripts/check_lockfile.py`: exited `0`.
  - Targeted test suites and wheel smoke (`--inline-snapshot=disable`):
    - `tests/test_hold_lease.py tests/test_refusals.py tests/test_pull.py tests/test_api.py`: `598 passed` (`tests/test_hold_lease.py`: `259 passed` on both `asyncio` and `trio`).
    - `tests/test_structured_concurrency.py tests/test_cli.py`: `63 passed`.
    - `uv run --frozen python scripts/wheel_smoke.py`: exited `0` (`sdist`, `api`, and `cli` smoke checks passed).
    - Full `just check`: passed at `bc3512a594a6ae7ce986634fac36acc5564a1316` (manager, above).
  - Coverage verified at `72551e794e676c4355bf54a3c7c2f34d1241a5f7` (`src/pachinko_client/__init__.py` `100.00%`, `src/pachinko_client/_hold_lease.py` `99.17%`; new `src/pachinko_client/_client.py` lines `100.00%` verified at `540ba41c5538d502337ba322323e9e528b1457c4` and unchanged since).

#### Fail-then-pass proof

The manager ran each mutation alone on `bc3512a594a6ae7ce986634fac36acc5564a1316`, the final code commit, then restored the file byte for byte (`git status --short` empty after each). Each target test runs by node id on both backends: `uv run --frozen pytest -q -rf -p no:randomly -p no:tach "tests/test_hold_lease.py::<test>"`. Selecting by node id rather than `-k` keeps the both-backends audit in `tests/conftest.py` quiet about deselected tests. The `2 errors` beside a failure are respx2's teardown check that a mocked route was never called (`RESPX2: some routes were not called!`): the release route under mutation 1, the renew route under mutation 3. Mutations 1 and 2 are the two the ticket asks for; mutation 3 shows the HA2/HN1 watchdog now ends a hang that used to need an external 40 s `timeout` (manager repro at `7f73a13`). The same mutations gave the same results at `5c52a15` and `a4fe562` (mutations 1 and 2) and at `0751695` (all three).

- Mutation 1 targets `test_outer_cancellation_runs_shielded_release_and_propagates`: its release stub awaits `anyio.lowlevel.checkpoint()`, so the unshielded release is cancelled before it is sent.
- Mutation 2 targets `test_renew_lease_not_active_cancels_body_skips_release_and_raises_lease_lost`: with the error swallowed the body is never cancelled and the in-test 2 s watchdog ends it (the run takes about 4 s on two backends, with no hang). No `LeaseLostError` reaches the caller and the exit release is no longer skipped, so the test fails; the captured output shows that release reaching an unmocked route as `LeaseReleaseError`.
- Mutation 3 targets `test_delayed_shield_keeps_renewing_while_body_drains_under_cancelled_task_group`: cancelling the task group stops renewal, so the renew the shielded body waits for never comes and the watchdog ends the test.

##### Mutation 1 (commit `bc3512a594a6ae7ce986634fac36acc5564a1316`): exit release left unshielded

```diff
@@ -599,3 +599,3 @@ class _HoldLeaseContextManager(AbstractAsyncContextManager[HeldLease]):
             if not skip_release:
-                with anyio.CancelScope(shield=True):
+                with anyio.CancelScope(shield=False):
                     release_error = await self._run_bounded_release()
```

With the mutation:

```text
FAILED tests/test_hold_lease.py::test_outer_cancellation_runs_shielded_release_and_propagates[asyncio]
FAILED tests/test_hold_lease.py::test_outer_cancellation_runs_shielded_release_and_propagates[trio]
2 failed, 2 errors in 0.15s
```

Reverted:

```text
2 passed in 0.06s
```

##### Mutation 2 (commit `bc3512a594a6ae7ce986634fac36acc5564a1316`): fatal renew error swallowed

```diff
@@ -401,8 +401,3 @@ class _HoldLeaseContextManager(AbstractAsyncContextManager[HeldLease]):
         """Record a fatal renewal failure and cancel only the body's cancel scope."""
-        self._renew_error = LeaseLostError(
-            self._state.lease_id,
-            self._state.consumer_id,
-            cause,
-        )
-        self._body_scope.cancel()
+        del cause  # mutation: swallow the fatal renew error
 
```

With the mutation:

```text
FAILED tests/test_hold_lease.py::test_renew_lease_not_active_cancels_body_skips_release_and_raises_lease_lost[asyncio]
FAILED tests/test_hold_lease.py::test_renew_lease_not_active_cancels_body_skips_release_and_raises_lease_lost[trio]
2 failed in 4.11s
```

Reverted:

```text
2 passed in 0.11s
```

##### Mutation 3 (commit `bc3512a594a6ae7ce986634fac36acc5564a1316`, watchdog check for HA2/HN1): delayed shield removed

```diff
@@ -555,3 +555,3 @@ class _HoldLeaseContextManager(AbstractAsyncContextManager[HeldLease]):
         # Synchronously shield renewal and enter `body_scope` with zero intervening checkpoint.
-        self._renew_scope.shield = True
+        pass  # mutation: no delayed shield
         self._body_scope.__enter__()
```

With the mutation:

```text
FAILED tests/test_hold_lease.py::test_delayed_shield_keeps_renewing_while_body_drains_under_cancelled_task_group[asyncio]
FAILED tests/test_hold_lease.py::test_delayed_shield_keeps_renewing_while_body_drains_under_cancelled_task_group[trio]
2 failed, 2 errors in 4.16s
```

Reverted:

```text
2 passed in 0.07s
```

### Wire facts and risks

Authoritative upstream pin: `BiscuitBin/pachinko`, branch `quint-spec`, commit `2df967e4149c31a71b515d55093835d84905494e` (`2df967e`, T51 landed; [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) Section 1). Compared with `.scratch/mvp-client/README.md`'s older `6778e9b` pin, T51 landed post-T51 `POST /leases/{lease_id}/release` response shape `{"pocket": "queued" | "idle", "lease_id": "<uuidv7>"}` (matching `ReleaseResult(pocket, lease_id)` from ticket 07); no checkbox text in this ticket was overridden.

#### Wire facts from `docs/reference/http-api.md` at `2df967e`

| Wire fact | `http-api.md` section |
| --- | --- |
| `POST /leases/{lease_id}/renew` with exact JSON body `{"consumer_id": "..."}` answers `200 {"expires_at": <ms>}`; only `pull`, `ack`, `nack`, and `renew` extend a lease, and a refused action extends nothing | Routes |
| `POST /leases/{lease_id}/release` with exact JSON body `{"consumer_id": "..."}` answers `200 {"pocket": "queued" \| "idle", "lease_id": "<uuidv7>"}` (post-T51); release ends the lease and reconciles the held set by each record's mark | Routes (table, `lease_id` paragraph, and lease-end paragraph) |
| `lease_id` is a 36-character hyphenated lower-case UUIDv7 (`8-4-4-4-12`), checked first on lease routes (`400 bad_request` for malformed shape; `409 lease_not_active` for well-formed non-v7 UUIDs such as UUIDv4) | Routes, Errors |
| Refusal check order on lease routes: (1) `400 bad_request`, (2) `409 lease_not_active`, (3) `403 lease_not_yours`; once a lease lapses, every lease route answers `409 lease_not_active`, whereas a late `renew` or `release` applied before the sweep succeeds | Routes |
| A lease not extended lapses after `expires_at` with an unbounded sweep delay (up to one sweep plus the sweep in progress and applying command); the client knows neither `--lease-ttl-ms` nor the clock offset | Routes (lease-end paragraph) |
| A batch lost to `408` or disconnect is recovered via `GET /consumers/{consumer_id}/lease` (returns `lease_id` and held set, does not extend the lease) or `POST /consumers/{consumer_id}/pull` with `{"limit": 0}` (extends the lease, returns no held records, and pre-T46 claims a queued pocket when no lease is held) | Routes (lost-batch paragraph) |
| Cross-cutting refusals and 11-row `(status_code, error)` refusal map (`{"error": "<code>", "message": "<text>"}`), including `408 request_timeout`, `413 body_too_large`, and `503 not_ready`; `renew` is fenced by `lease_id` and safe to retry after `408` or transport failure, whereas `release` is not retried automatically | Routes, Errors, Request timeout, Shutdown |

#### Risks (facts not stated in `http-api.md`)

| Fact relied on | Upstream source and section | Risk and mitigation |
| --- | --- | --- |
| `expires_at` comes from an anchored monotonic clock carrying startup wall-clock error and falling behind true wall time across a host suspend that the monotonic clock does not count | `docs/decisions/0026-clock-model.md`, "Open point 7: the source" | Not owned by `http-api.md`. Mitigated by driving renewal cadence strictly from explicit `policy.renew_interval` (never comparing `expires_at` to local wall time) and documenting the clock semantics (including host suspend) on `HeldLease`, `HeldLease.expires_at`, `PachinkoClient.hold_lease`, and `PachinkoClient.pull`. |
| Canonical vocabulary for **Lease** (exclusive, renewable claim on one pocket; unique id never reused; ended by release or lapse) and **Pocket fate** (`queued` vs `idle`) | `docs/project/terminology.md`, "The domain" ("Lease" and "Pocket fate" rows) | Vocabulary owned by `terminology.md` rather than repeated verbatim in `http-api.md`. Kept aligned with `docs/terminology.md` across types, docstrings, specs, and tests. |

- **Caller-supplied `consumer_id` (risk, not a fix):** `consumer_id` is caller-supplied and passed through `validate_identifier` unchanged, as on every other route; passing a hostile `str` subclass as `consumer_id` is caller misuse, following the same reasoning as the 2026-12-12 maintainer ruling for self-shielding `sleep` callables and transports.

### Spec divergence

- **[`docs/specs/helper.allium`](../../../docs/specs/helper.allium) (amended spec-first in `91277fd`):**
  - **A1 (shutdown-window renewal failure):** Added `stopping_renewal` to `HeldLease.hold_state` (`active -> stopping_renewal`, `renew_failed -> stopping_renewal`, `stopping_renewal -> releasing`), added `ConfirmRenewLoopStopped`, `DeliverShutdownRenewExhausted`, `DeliverShutdownRenewLeaseEnded`, and `DeliverShutdownRenewOtherFatalFailure`, allowed `DeliverBackgroundRenewSuccess` and the fatal `DeliverBackgroundRenew*` triggers on `HeldLeaseServiceSurface` while `hold_state = stopping_renewal` and `renew_error = null`, and updated `@guarantee DelayedShieldingAndNoTaskOutlivesBlock` so the spec matches decision 0018 Section 8 guarantee 7 (reading `renew_error` strictly after `renew_done.wait()`).
  - **N3 (R1 alignment):** Updated `@guarantee CallerOwnedLostBatchRecovery` to include in-flight `ClientClosedError` on `pull` per maintainer ruling R1 of 2026-12-12, matching `docs/specs/lease.allium` (`@guarantee PullRecoverFirstRule`) and `docs/specs/client.allium`.
- Sibling spec files and accepted decision records `0018`, `0019`, and `0020` were not edited.

### Implementation and verification notes

- **N2-1.3 cancellation-only `BaseExceptionGroup` classification:** `_is_pure_cancellation` uses `exc.split(cancelled_cls)[1] is None` and `_classify_body_exit` applies it uniformly to both direct `exc_val` and any `raised_remainder` from `body_scope.__exit__`. `test_cancellation_only_base_exception_group_treated_as_outer_cancellation` runs on both `asyncio` and `trio` and verifies row-8 outer-cancellation propagation with zero notes attached even when exit release fails.
- **No Pact interactions added:** `hold_lease` delegates wire traffic exclusively to `PachinkoClient.renew` and `PachinkoClient.release`, reusing ticket 07's Pact contracts and wire decoders (`parse_json_object`, `JsonObjectReader`, `decode_refusal`, `LeaseId`).
- **`respx2` cancelled-call behaviour:** Continuing ticket 07's hand-back note, `respx2` leaves `route.call_count == 0` when a `side_effect` is cancelled with `BaseException`; `tests/test_hold_lease.py` defines a local `respx2_cancel_router` fixture (`assert_all_called=False, assert_all_mocked=True`) for tests that intentionally cancel an in-flight stub and asserts explicit per-stub entry counters instead.
- **Untouched shared files:** `src/pachinko_client/_errors.py` (N7), `tach.toml`, `docs/boundaries.md`, `tests/test_boundaries.py`, `src/pachinko_client/cli.py`, `tests/test_cli.py`, `tests/test_wheel_smoke.py`, `tests/conftest.py`, `tests/test_pact*.py`, `pyproject.toml`, `uv.lock`, and `docs/decisions/*`.

### Manager notes

- **Builder:** remote Antigravity `agy --remote-agent --model gemini-4-neon-xhigh` (maintainer ruling 2026-12-11 for this design-heavy ticket); no other model was used. Its first launch stopped at "Do you trust the contents of this project?" with Yes preselected, and the manager accepted it with Enter, as the manager brief allows. The builder cloned the repository and pushed only `ticket/09-held-lease-helper` (checked with `git ls-remote origin` at its first push).
- **Probes the manager ran before handing designs over:** the inner-task-group versus explicit mixed `BaseExceptionGroup` behaviour of `body_scope.__exit__` on both backends (design re-review A2-1/N2-1); `sys.exception()` inside `finally` returning the propagating exception, including inside an outer handler, on Python 3.11, 3.12, 3.13, 3.14 and 3.15 (the `__aexit__` restructure in HN2); the guarded f-string for HB2-A1; and every hostile cause from HB3 against both constructors at the final commit.
- **Ending the hostile-cause rounds:** three review rounds (HA1, HB2-A1, HB3) each found a more contrived exception that could break formatting of the cause into the error message. The manager ended it structurally (HB3): the messages no longer render the cause, which stays on `.cause` and `__cause__`. Decision 0018 requires only that `cause` is the original instance, never a string; it says nothing about message text. A hostile `str` subclass passed as the caller's own `consumer_id` is left as caller misuse (see Risks).
- **Rework (maintainer rulings 2026-12-17 and 2026-12-18).** The notes above describe the first design. Since then:
  - **Rulings.** The maintainer reworked PR #25 before merge:
    - live `Batch` and `Lease` objects with `hold()`, `lease.pull(limit)`, and `client.pull` renamed `acquire_lease`;
    - no `LeaseEndedError`. A pull answered under a different lease releases that lease and raises `LeaseLostError`.

    At the maintainer's request, the manager opened [BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115) asking for a pull fenced by lease id. The maintainer also asked for a follow-up ticket on client-side tracking of consumers and outstanding leases (see the proposal above).
  - **The cause in messages is restored.** Round 5, ruled 2026-12-17, reverses the "Ending the hostile-cause rounds" note above. The messages again name the cause, but only its class, through `_safe_cause_class_name`. The manager probed that helper on Python 3.11–3.15 against every earlier hostile cause, plus newline, ANSI-escape and very long names, before handing it over.
  - **Probes before hand-over.** The manager ran these on Python 3.11–3.15 with anyio 4.16.0 and trio 0.35.0, on both backends:
    - the library-owned task group and its unwrap rule, in 14 scenarios;
    - exiting a task group inside a later shield (it raises `RuntimeError` on both backends: M1);
    - a pending outer cancellation when the body raises (trio gives `group[ValueError, Cancelled]`: M2);
    - `split` against top-level filtering (`split` leaks the helper's group: M3);
    - the renew schedule under clock skew and short TTLs, simulated over 30 minutes;
    - a live frozen dataclass bound through a Protocol, checked under mypy.
  - **Design reviews stopped at three.** Each design round found narrower faults that tests could pin down. After the third, the manager sent the builder straight to implementation, and the hand-back reviews of the code took over: five rounds, the last two clean apart from one rebutted wording note.
  - **Review runs.** Every Neon run used the no-shell form. One Neon run (hand-back 2) exited 3 with an empty review after a service-side `NOT_FOUND (code 404)`, not a denied command. The manager moved its log aside and re-ran it once, as the README says, and the re-run wrote a review. Child runs renamed the Rex session several times, and the manager restored `pclient-mvp-09-held-lease-helper` after each.
  - **Mutation exit codes.** Focused `pytest -k` runs exit 1 even when every selected test passes, because the `tests/conftest.py` both-backends audit reports deselected tests as not executed. The mutation evidence reads the outcome lines instead, and the audit was left alone.
  - **Untracked file.** A maintainer sketch file, `foo.py`, untracked and not valid Python, would have failed `ruff check .`. The manager deleted it at the maintainer's request.
