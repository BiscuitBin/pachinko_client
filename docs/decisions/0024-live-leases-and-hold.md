# 0024: Live leases and `hold()`

## Status

Accepted

Amends [0012](0012-structured-concurrency.md), [0018](0018-mvp-client-scope.md), and [0021](0021-rebuild-server-wire-and-end-to-end-tests.md), which keep their text; where they disagree with this record, this record holds.

## Context

`PachinkoClient.hold_lease` required callers to create and pass an enclosing `anyio` task group, a `LeaseHoldPolicy`, `lease_id`, `consumer_id`, and `initial_expires_at`, while still passing ids and keys to `ack`, `nack`, `renew`, and `release`. Because `hold_lease` waited a fixed interval before renewing, recovering a lease through `get_lease` also required an explicit `renew` call first.

We replace `hold_lease` with live `Batch` and `Lease` objects bound to the client that returned them, and a zero-argument `hold()` context manager on both.

## Decision

### 1. Live `Batch` and `Lease` objects

- `PachinkoClient.pull` is renamed to `PachinkoClient.acquire_lease(consumer_id, limit)`. The CLI `pull` command and its JSON output do not change, and the wire contract does not change.
- `PachinkoClient.hold_lease`, `HeldLease`, `LeaseHoldPolicy`, and `DEFAULT_LEASE_HOLD_POLICY` are removed. `src/pachinko_client/_hold.py` becomes `src/pachinko_client/_lease.py`, holding `Batch`, `Lease`, `PullResult`, their shared private base, and `hold()`. `_wire.py` stays independent of `_lease.py`: `decode_pull` and `decode_lease` return checked fields in a small private value, and `_client.py` builds the bound live objects.
- `Batch` and `Lease` expose six read-only public fields in constructor order: `lease_id`, `consumer_id`, `pocket_key`, `expires_at`, `records`, and `release_result=None`. Equality compares exact type and those six fields; `repr` shows only them; neither type is hashable. Constructing either without a client works for tests; calling any method on an unbound object raises `InvalidArgumentError`.
- Both expose `ack(record)`, `nack(record)`, `pull(limit)`, `renew()`, `release()`, and `hold()`. Every method checks bound, then open client (`ClientClosedError`), then arguments and lease state (`InvalidArgumentError`), sending nothing if a check fails.
- `expires_at` only ever rises, from the reply to any `ack`, `nack`, `pull`, or renewal.
- A lease is marked over once released, or once any request on it answers `lease_not_active` or `lease_not_yours`, or once `pull()` proves it has ended. Once over, `hold()`, `pull()`, and `release()` raise `InvalidArgumentError`; `ack`, `nack`, and `renew` still ask the service.
- `ack(record)` and `nack(record)` accept only a record in `self.records` (otherwise `InvalidArgumentError`). On `Lease`, a `HeldRecord`'s `mark` stays as read.
- Each live object has one lock held around `renew`, `release`, and `pull`, and not around `ack` or `nack`. A call that waited for the lock checks again whether the lease is over before sending.
- Because `POST /consumers/{consumer_id}/pull` is not fenced to a lease ([BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115)), `pull(limit)` on a live object handles every reply:
  - same lease and pocket: appends the new records to `records` (as `HeldRecord` with `Mark.UNSETTLED` on `Lease`) and returns them;
  - same lease and another pocket: raises `ProtocolError`;
  - `NoPocket` or `NothingClaimed`: marks the lease over and raises `LeaseLostError`, sending no release;
  - another lease (at any `limit`, `0` included): marks the lease over, releases the other lease shielded within 5 s unless this client is currently holding it (attaching a note if release failed, timed out, or was skipped), and raises `LeaseLostError`;
  - any failure: propagates as from `acquire_lease`, `PullTimeoutError` included.
  The cause of those `LeaseLostError`s is a `LeaseNotActiveError` whose message states what the pull showed.

### 2. `hold()` owns one task group

- Amends [0012](0012-structured-concurrency.md): `hold()` creates and owns the single `anyio.create_task_group()` allowed in `src/pachinko_client/` (in `_lease.py`). Every other structured-concurrency rule stands. Review enforces the single call site: [0023](0023-test-the-package-not-the-tooling.md) removed the pytest check of such rules.
- What leaves `async with ...hold():` is never an `ExceptionGroup` or `BaseExceptionGroup` created by `hold()`: `LeaseLostError`, `LeaseReleaseError`, or the caller's own exception (including `SystemExit`, `KeyboardInterrupt`, `GeneratorExit`, or a caller-raised `ExceptionGroup`) leaves unchanged. Catching the body's exception inside the task group and raising it after the group closes avoids unpacking exception groups.
- A `SystemExit` or `KeyboardInterrupt` raised in the background renewal task or during exit release cancels the body (when from renewal), still runs the shielded exit release, and is raised bare after the group closes, taking precedence over the body's error and over outer cancellation.
- Calling `hold()` raises nothing by itself. On entry it runs the standard checks, rejects holding the same lease twice on one client (through either object) with `InvalidArgumentError`, and calls `checkpoint_if_cancelled()`. Entering sends nothing and does not wait for a renewal. Startup uses `start_soon` with a scope shielded from the beginning, as in [0021](0021-rebuild-server-wire-and-end-to-end-tests.md) section 3.
- Any live call on the held object that proves the lease is over stops background renewal quietly, whichever task made it, and `hold()` adds no `LeaseLostError`.
- On exit, shielded cleanup stops renewals and releases the lease within 5 s (including any wait for the lock), skipping release if the lease is already over. No task outlives the block. Error precedence and attached notes stay as in [0018](0018-mvp-client-scope.md) section 8, with a renewal-task or exit-release `SystemExit` or `KeyboardInterrupt` first.

### 3. `expires_at`-driven renewals and error messages

- `hold()` compares `expires_at` against the local wall clock, renewing at half the time remaining and at once if 1 s or less remains, with at least 1 s after an attempt before the next cycle (never adding more than 1 s if the local wall clock steps back). Each wait fixes its wall-clock target once and sleeps in steps of at most 30 s, re-reading the wall clock after each step so host suspension wakes promptly without shifting half-time. When a wait ends, if `expires_at` has risen it waits again from the new value without needing an early wake-up; otherwise it renews. Any integer `expires_at` accepted by the decoder is handled without arithmetic overflow.
- Background renewal retries only `TransportError` (timeouts included) and `RequestTimeoutError`, after 1, 2, 4, 8, and then every 16 s while the next attempt would start before `expires_at` by the local clock. The first attempt always runs with a 10 s timeout; retries get 10 s or the time left, whichever is shorter. Waiting for the lock does not count. Any other exception is final.
- One private object holds the clock, sleep, and timing limits for tests; none of them are public.
- `LeaseLostError` and `LeaseReleaseError` messages name `type(cause).__name__` instead of `repr(cause)`, while keeping `cause` on `.cause` and `__cause__`.
- In `docs/specs/`, `LeaseLostError` and `LeaseReleaseError` move to `wire.allium` so both `lease.allium` and `helper.allium` can reference them while keeping the import graph acyclic.

## Consequences

- Callers acquire or recover a lease and hold it with `async with batch.hold():` or `async with lease.hold():`, with no manual task group, no policy tuning, no renew-before-hold step, and no repeated ids or keys.
- `Batch` and `Lease` are no longer hashable value objects; low-level stateless route methods remain on `PachinkoClient`.
- **Clock-skew limits:** `expires_at` comes from the service's clock. A service clock more than one lease lifetime ahead of the client's loses the lease; one that far behind renews every second, without retries.
- **Unfenced `pull()` limit:** `pull()` knows only leases currently inside `hold()` on the same `PachinkoClient`. A lease held by another client or process, or not inside `hold()`, can be released by mistake after a lapse until [BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115) fences pull on the wire.
- **Short leases and stalled calls:** renewals wait while a `pull()` on the same object is in flight, and the first attempt of a renewal may take 10 s, so with a lease much shorter than the service's 300 s default (about 70 s for a stalled pull at the default 35 s read timeout, about 20 s for a stalled renewal), or with no read timeout, the lease can lapse before `hold()` notices.
- **An interrupt inside the HTTP stack's own task group:** if a `SystemExit` or `KeyboardInterrupt` during a renewal or the exit release is already in a `BaseExceptionGroup` when it leaves the HTTP client, for example while it connects, `hold()` lets it out inside a group. Finding the interrupt would mean taking groups apart, which could also drop a cancellation.
- **Quiet stop when a live call sees the lease end:** a live call that shows the lease is over stops the renewals quietly, whichever task made it; if that error is caught, `hold()` reports nothing more and `release_result` stays `None`.
