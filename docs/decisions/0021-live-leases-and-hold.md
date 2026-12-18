# 0021: Live lease objects, `lease.hold()`, and `acquire_lease`

## Status

Accepted (2026-12-17; updated 2026-12-18 with the `lease.pull()` maintainer ruling and design-review fixes). Amends [decision 0012](0012-structured-concurrency.md) and partially supersedes [decision 0018](0018-mvp-client-scope.md) (without editing 0012, 0018, or [0019](0019-client-spec-layout-and-wire-imports.md)).

## Context

Review of PR #25 (the first implementation of ticket 09 under [decision 0018](0018-mvp-client-scope.md) Section 8) showed that `PachinkoClient.hold_lease` exposed too much incidental complexity for a convenience helper:

- Callers had to create and pass an enclosing `anyio` task group, configure or accept `LeaseHoldPolicy`, pass `initial_expires_at`, call `client.renew(...)` manually before holding a lease recovered from `get_lease`, and unwrap or catch `ExceptionGroup` outside their task group.
- Callers still had to pass `lease_id`, `consumer_id`, and `record_key` by hand to `client.ack(...)` and `client.nack(...)`, and could not call `release` inside the held block.
- Separately, round 5 of PR #25 review ruled that `LeaseLostError` and `LeaseReleaseError` messages should name the cause's exception class safely (rather than omitting it completely as in HB3 or calling arbitrary `str`/`__name__` methods as in HA1/HB2-A1).
- On the wire (`POST /consumers/{consumer_id}/pull`), `pachinko`'s pull route carries no `lease_id` to fence continuation pulls. The maintainer requested a fenced pull upstream in [BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115) and ruled on 2026-12-18 that `lease.pull()` adds no new exported error type: if the service answers with a different `lease_id`, the client releases that unwanted lease immediately (best effort, shielded and bounded) and raises `LeaseLostError`.

Callers who want full low-level control already have the route methods on `PachinkoClient`. The maintainer ruled on 2026-12-17 to rework PR #25 before merging so leases are live objects bound to their client, `lease.hold()` owns its own scoped task group and derives renewal timing from `expires_at`, and `PachinkoClient.pull` is renamed to `PachinkoClient.acquire_lease`.

## Decision

### 1. Amendments to decision 0012 and superseded parts of decision 0018

- **Amends [decision 0012](0012-structured-concurrency.md):** Every concurrent task still lives inside an `anyio` task group (`anyio.create_task_group()`), with no detached tasks and `anyio.run` confined to `src/pachinko_client/cli.py`. One library-owned task group is now permitted: the task group created by `Batch.hold()` / `Lease.hold()` in `src/pachinko_client/_hold_lease.py`, strictly scoped to a single `async with` block so no helper task can outlive it. `tests/test_structured_concurrency.py` narrows its `create_task_group` AST check to allow strictly that single call site in `_hold_lease.py` (with positive and negative controls, including catching a second direct or aliased call inside `_hold_lease.py`) while leaving `tests/conftest.py`'s both-backends audit unchanged.
- **Supersedes these parts of [decision 0018](0018-mvp-client-scope.md)** (0018 itself is not edited):
  1. **Section 8 (`Held-lease helper`)** on `PachinkoClient.hold_lease`, the yielded `HeldLease` handle, and the `LeaseHoldPolicy` / `DEFAULT_LEASE_HOLD_POLICY` policy rows.
  2. **The `hold_lease` parameter-validation rows** in Section 8 (`LeaseHoldPolicy and parameter validation`).
  3. **The `hold_lease` lines in Section 6 (`Client lifecycle`)**, replaced by `lease.hold()` entry checks and client-side held-lease tracking.
  4. **The renew-first recovery rule** in Section 8 (`Lost-batch recovery`): recovering via `lease = await client.get_lease(consumer_id)` no longer requires a manual `renew` call before `async with lease.hold():`, because `hold()` renews immediately when `expires_at` is near or past. Recover-first via `get_lease` after an ambiguous `acquire_lease` or `lease.pull` failure (`PullTimeoutError`, `TransportError`, `TransportTimeoutError`, `ProtocolError`, or in-flight `ClientClosedError`) remains the caller's responsibility.
  5. **The frozen-dataclass rows for `Batch` and `Lease`** in Section 5 (`Response validation and result types`) and Section 7 (`Public API surface`).
  6. **The `PachinkoClient.pull` method name** in Section 7: renamed to `PachinkoClient.acquire_lease`. The HTTP route (`POST /consumers/{consumer_id}/pull`), `PullResult`, `PulledRecord`, `PullTimeoutError`, and the CLI command `pachinko-client pull` remain unchanged.
  7. **The statement in Section 5 (`expires_at` clock semantics) and Section 8 (`Renew cadence`) that `expires_at` is not comparable with the local wall clock.** This decision keeps upstream decision 0026's caveats (anchored monotonic service clock carrying startup wall-clock error and falling behind wall time across a host suspend) and adds the explicit clock-skew bounds under which `hold()` estimates remaining time from `expires_at - local_wall_clock`.
- Every other part of [decision 0018](0018-mvp-client-scope.md) remains in force: the 11-row refusal map, fail-closed protocol handling, the 8-row exception-precedence table, shielded bounded exit release, fatal-renew classification (including the 2026-12-12 `ClientClosedError` ruling and unconditional exit bound), release-skip rule on `LeaseNotActiveError`/`LeaseNotYoursError`, `add_note` and `checkpoint_if_cancelled` behaviour, and the CLI contract.

### 2. Target API and live `Batch` / `Lease` objects

```python
result = await client.acquire_lease("c1", limit=10)  # Batch | NoPocket (was client.pull)
if isinstance(result, Batch):
    try:
        async with result.hold():                    # no task group, no policy
            for record in result.records:
                await result.ack(record)
            more = await result.pull(10)             # more records under the same lease
    except LeaseLostError: ...                       # renewal failed; the body was cancelled
    except LeaseReleaseError: ...                    # exit release failed or timed out
    else:
        fate = result.release_result

lease = await client.get_lease("c1")                 # recovery: the same shape, no renew first
if lease is not None:
    async with lease.hold(): ...
```

- **Shared private base and module boundary:** `PachinkoClient.acquire_lease(consumer_id, limit)` returns a live `Batch` (or `NoPocket`), and `PachinkoClient.get_lease(consumer_id)` returns a live `Lease` (or `None`). `Batch` and `Lease` share one private generic base class in `src/pachinko_client/_types.py` that reaches the client solely through a private operations `Protocol`, so `_types.py` never imports `_client.py` or `_hold_lease.py` (preserving an acyclic module graph under `tach`).
- **Representation, attributes, equality, and `repr`:**
  - `Batch` and `Lease` are `@dataclass(frozen=True, slots=True)` subclasses of that shared base with `repr=False, compare=False` private fields for the operations `Protocol` (`_ops`, defaulting to `None` so direct value construction in tests remains possible) and a small mutable private live state (`_live`, which includes a per-object `anyio.Lock`, `is_held`, `ended_on_service`, and schedule/wait state). Because live replies update `expires_at`, `records`, and `release_result` in place, both classes set `__hash__ = None` (unhashable).
  - Read-only public attributes (external assignment raises `FrozenInstanceError` / `AttributeError`):
    - `lease_id: LeaseId`
    - `consumer_id: str` (new; set by `acquire_lease` and `get_lease`)
    - `pocket_key: str`
    - `expires_at: int` (updated monotonically — rising only: `max(current, reply.expires_at)` — from every `ack`, `nack`, `pull`, and `renew` reply, including background `renew` inside `hold()`)
    - `records`: `tuple[PulledRecord, ...]` on `Batch`, `tuple[HeldRecord, ...]` on `Lease` (extended when `lease.pull(limit)` returns additional records under the same lease)
    - `release_result: ReleaseResult | None = None` (`None` until a `release` succeeds, whether from `lease.release()` or exit release in `hold()`)
  - Equality (`==`) and `repr` cover strictly the six data fields (`lease_id`, `consumer_id`, `pocket_key`, `expires_at`, `records`, `release_result`) and never the client operations or private live state.
- **Uniform check order on every live method** (matching route methods):
  1. Unbound object (`_ops is None`) -> `InvalidArgumentError`.
  2. Closed or unentered client (`ensure_open()`) -> `ClientClosedError`.
  3. Method argument and object-state checks -> `InvalidArgumentError`.
- **Serialisation with one per-object `anyio.Lock`:** Each live `Batch`/`Lease` owns one `anyio.Lock` in `_live` that serialises `lease.renew()`, `lease.release()`, `lease.pull()`, and each individual background `renew` attempt (held only for each attempt, never across sleeps or retry backoff). `lease.ack()` and `lease.nack()` do **not** take the lock.
  - The background renew loop acquires the lock **outside** `anyio.move_on_after(attempt_bound)`, so waiting for the lock while `renew()`, `release()`, or `pull()` holds it is never counted as an attempt timeout.
  - Immediately after acquiring the lock, the background renew loop: (1) stops cleanly without sending or recording `LeaseLostError` if the lease is released (`release_result is not None`) or proven ended (`ended_on_service`); (2) recomputes from the current `self.expires_at` and current clocks — if an initial attempt is no longer due because `pull`, `ack`, `nack`, or explicit `renew` extended `self.expires_at` while it waited, releases the lock and returns to waiting without sending; on a retry, if `self.expires_at` advanced, resets retries and returns to normal pacing, otherwise recomputes `remaining = expiry_mono - monotonic()` after acquiring the lock and stops retrying immediately if `remaining <= 0.0` (recording `LeaseLostError(cause=last_exc)` where `last_exc` is the last real attempt exception) without sending or calling `move_on_after`.
  - Similarly, `lease.pull()` re-checks released/ended after acquiring the lock so a queued pull never hits the wire after a concurrent release or confirmed end.
- **Explicit lease actions and observed end (`409 lease_not_active` / `403 lease_not_yours`):** If **any** explicit live method (`ack`, `nack`, `renew`, `release`, or `pull`) is answered `409 lease_not_active` or `403 lease_not_yours`, it persists `self._live.ended_on_service = True`, stops any active `hold()` background renewal cleanly, and causes `hold()` exit cleanup to skip exit release, then raises that refusal directly to the body. Because the body observed the end itself, this alone produces no `LeaseLostError` (and if the body catches the refusal and returns normally, `hold()` returns normally with `release_result = None`).
- **Live methods:**
  - `ack(record) -> MarkResult` and `nack(record) -> MarkResult`: do **not** take the per-object lock. After the unbound and closed-client checks, check `isinstance(record, PulledRecord)` (on `Batch`) / `isinstance(record, HeldRecord)` (on `Lease`) **before** checking `record in self.records` (raising `InvalidArgumentError` before sending on failure); delegate to `client.ack(self.lease_id, self.consumer_id, record.record_key)` / `client.nack(self.lease_id, self.consumer_id, record.record_key)` (sending the exact post-T51 JSON body `{"consumer_id": ..., "record_key": ...}` with no `pocket_key` on the wire per `http-api.md` at `2df967e`); on `409 lease_not_active` / `403 lease_not_yours`, mark `ended_on_service = True` (stopping active `hold()` renewal and skipping exit release) before raising the refusal; on success, update `self.expires_at` monotonically (restarting any active `hold()` countdown when `expires_at` advances) and return `MarkResult`. Existing `HeldRecord` snapshots in `Lease.records` are never mutated in place.
  - `renew() -> RenewResult`: acquires the per-object lock and delegates to `client.renew(self.lease_id, self.consumer_id)`; on `409 lease_not_active` / `403 lease_not_yours`, marks `ended_on_service = True` (stopping active `hold()` renewal and skipping exit release) before propagating the refusal; on success, updates `self.expires_at` monotonically (restarting any active `hold()` countdown when `expires_at` advances) and returns `RenewResult`.
  - `release() -> ReleaseResult`: acquires the per-object lock and delegates to `client.release(self.lease_id, self.consumer_id)`. On success, stores `self.release_result = result` and stops any active `hold()` background renewal cleanly so post-release body code is never cancelled with `LeaseLostError` and exit cleanup skips a second release. On `409 lease_not_active` / `403 lease_not_yours`, leaves `self.release_result` as `None`, marks `ended_on_service = True` (stopping active `hold()` renewal cleanly and skipping exit release), and propagates the refusal. On any other transient failure, `self.release_result` remains `None`, background renewal continues, and exit release still runs.
  - `pull(limit) -> tuple[PulledRecord, ...]` (on `Batch`) / `tuple[HeldRecord, ...]` (on `Lease`): after the unbound and closed-client checks, validates `limit` identically to `acquire_lease` and rejects a lease that is already released (`release_result is not None`) or proven ended (`ended_on_service`) with `InvalidArgumentError` before sending (because `POST /consumers/{consumer_id}/pull` is unfenced by the service — see [BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115)). Then acquires the per-object lock, re-checks released/ended (`InvalidArgumentError`), and sends `POST /consumers/{consumer_id}/pull` with `{"limit": limit}` (mapping `408 request_timeout` to `PullTimeoutError(consumer_id=self.consumer_id)` and other refusals/transport/protocol errors uniformly; if answered `409 lease_not_active` / `403 lease_not_yours`, marks `ended_on_service = True`, stops active `hold()` renewal, skips exit release, and raises the refusal):
    - **Same `lease_id` (`reply.lease_id == self.lease_id`):** fails closed with `ProtocolError` if `reply.pocket_key != self.pocket_key`; appends the new records to `self.records` (converting newly pulled records to `HeldRecord(..., mark=Mark.UNSETTLED)` on `Lease` so `Lease.records` remains strictly `tuple[HeldRecord, ...]` and every returned record belongs to `self.records`); updates `self.expires_at` monotonically and restarts any active `hold()` countdown when `expires_at` advances; returns only the newly pulled records.
    - **Different `lease_id` (`reply.lease_id != self.lease_id`) — workaround for unfenced pull ([BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115)):** proves `self.lease_id` has already ended on the service and the service claimed an unwanted new lease `reply.lease_id` that the caller never meant to claim. `self.records` and `self.expires_at` stay unchanged. Under the per-object lock, mark `self._live.ended_on_service = True` (stopping any active `hold()` renewal cleanly and skipping exit release for `self.lease_id`); then, after releasing the lock (so active renewal stops without waiting on another lease's cleanup), immediately release the unwanted lease `reply.lease_id` best effort inside a shielded cancel scope bounded by `_RELEASE_TIMEOUT_SECONDS` (`5.0` s), and raise `LeaseLostError(self.lease_id, self.consumer_id, cause)` chained `from cause`, where `cause` is a `LeaseNotActiveError(status_code=409, code="lease_not_active", message=...)` matching the refusal decoder's `409 lease_not_active` shape. If releasing the unwanted lease fails or times out, attach the resulting `LeaseReleaseError` text to `LeaseLostError` via `add_note(...)`.
    - **`no_pocket`:** proves `self.lease_id` has already ended on the service with nothing new claimed. `self.records` and `self.expires_at` stay unchanged; mark `self._live.ended_on_service = True` (stopping any active `hold()` renewal cleanly and skipping exit release) and raise the same `LeaseLostError(self.lease_id, self.consumer_id, cause)` chained `from cause` with `LeaseNotActiveError(status_code=409, code="lease_not_active", message=...)` and no release sent.
  - `hold() -> AbstractAsyncContextManager[Self]`: plain `def` returning an async context manager that yields `self` (so both `async with result.hold():` and `async with result.hold() as held:` work). Calling `hold()` itself raises nothing; all checks run in `__aenter__`.
- **Low-level route methods and CLI:** `PachinkoClient` keeps `acquire_lease` (renamed from `pull`), `get_lease`, `ack`, `nack`, `renew`, `release`, `healthz`, `readyz`, `publish`, and `publish_batch`. `NoPocket` is unchanged. The CLI keeps its `pull` command name and identical JSON stdout/stderr output (`src/pachinko_client/cli.py` calls `client.acquire_lease`).

### 3. `hold()` ownership, lifecycle, and task-group error unwrapping

- **Entry checks in `__aenter__`** (strictly in order, before creating a task group or starting any task):
  1. Unbound `Batch`/`Lease` (`_ops is None`) -> `InvalidArgumentError`.
  2. Client not open (`NEW`, `CLOSED`, or closed supplied `http_client`) -> `ClientClosedError`.
  3. Lease already released (`self.release_result is not None`) or already proven ended on the service (`self._live.ended_on_service`, including a prior confirmed `409 lease_not_active` / `403 lease_not_yours` from background renew in either the body or shutdown window or from any explicit live action `ack`/`nack`/`renew`/`release`/`pull`, or a prior `lease.pull()` ending) -> `InvalidArgumentError`.
  4. Re-entry while already held, or a second `Batch`/`Lease` object for a `lease_id` currently held on the same `PachinkoClient` (`PachinkoClient` tracks active held `lease_id`s in a private set) -> `InvalidArgumentError`.
- **Probed task-group shape** (verified by the manager across all 14 scenarios on Python 3.11–3.15 and both `asyncio` and `trio`, `anyio 4.16.0`, `trio 0.35.0`):
  - **`__aenter__`:**
    1. `await anyio.lowlevel.checkpoint_if_cancelled()` (an already-cancelled caller aborts before creating a task group, leaks nothing, and sends no release).
    2. Mark `self._live.is_held = True`, add `self.lease_id` to `client._held_lease_ids`, and track `entered = False` and `tg_entered = False` inside a `try / except / finally` covering both `tg.__aenter__()` and `tg.start(_renew_loop)`:
       - `try`: create `tg = anyio.create_task_group()`, `await tg.__aenter__()` (setting `tg_entered = True` only after it returns), and `await tg.start(_renew_loop)` with `renew_scope` initially unshielded (`shield=False`). Synchronously (with zero intervening checkpoint): set `renew_scope.shield = True`, enter `body_scope.__enter__()`, and set `entered = True`.
       - `except BaseException as exc`: cancel `renew_scope`; if `tg_entered`, exit `tg` via `await tg.__aexit__(type(exc), exc, exc.__traceback__)` (applying the same unwrap rule so the original `exc` re-raises cleanly); send no release; and re-raise the original `exc`.
       - `finally`: if `not entered`, unconditionally clear `self._live.is_held = False` and `client._held_lease_ids.discard(self.lease_id)` — even if `tg.__aexit__` itself raised a bare cancellation or another `BaseException`.
    3. Return `self`.
  - **`__aexit__`:**
    Keep an outer `try / finally` with `sys.exception()` around `body_scope.__exit__(exc_type, exc_val, exc_tb)` (with **no `return`** inside any `finally` so a stripped remainder raised by `body_scope.__exit__` is never discarded). Inside that outer `finally`, wrap cleanup in an inner `try / finally` whose innermost `finally` unconditionally clears `self._live.is_held = False` and `client._held_lease_ids.discard(self.lease_id)` whatever `tg.__aexit__` or the exit release raises (including a bare cancellation or any `BaseException`):
    1. If `body_scope.__exit__(...)` suppresses, the body exception becomes `None`; classify any surviving exception or raised remainder with `split(cancelled_cls)` so a cancellation-only `BaseExceptionGroup` is outer cancellation (row 8) and a mixed group with non-cancellation leaves is `body_exc` (rows 5–7).
    2. **Shielded block 1** (`with anyio.CancelScope(shield=True):`): cancel `renew_scope` and `await renew_done.wait()`, and **nothing more** (exiting `tg` inside this shield violates LIFO cancel-scope nesting and raises `RuntimeError` on both `asyncio` and `trio`).
    3. **Unshielded `tg.__aexit__` wrapped in `try / finally`:**
       - `try`: `await tg.__aexit__(...)`, passing the surviving body exception (or outer cancellation) or `None`. Apply the probed unwrap rule when `body_exc is not None`:
         - If `tg.__aexit__` raises a bare cancellation (`isinstance(tg_exc, cancelled_cls)`), swallow it and keep `body_exc`.
         - If `tg.__aexit__` raises a `BaseExceptionGroup`, **first drop all cancellation-class children** (`_, rest = tg_exc.split(cancelled_cls)` — handling `trio`'s `group[ValueError, Cancelled]` when an outer cancellation is pending), then accept the group **only** when `rest` has exactly one top-level child and that child is `body_exc` itself (by identity) or (on `trio`) a group rebuilt from `body_exc` with the exact same leaves by identity; keep `body_exc`. Otherwise re-raise `tg_exc`.
         - Dropping the cancellation when `body_exc is not None` is safe: the outer cancel scope remains cancelled and delivers again at its next checkpoint; if no checkpoint follows, `body_exc` wins as [decision 0018](0018-mvp-client-scope.md) Section 8 rows 5–7 require.
       - `finally` (always runs even when `tg.__aexit__` raises a bare outer `Cancelled` during normal/helper-cancelled exit, or an unexpected `BaseExceptionGroup`):
         - Read `renew_error` strictly after `renew_done.wait()`. (Confirmed `LeaseNotActiveError`/`LeaseNotYoursError` renew failures in either the body window or the shutdown window also persist `self._live.ended_on_service = True`.)
         - Skip exit release when `self.release_result is not None` (including when the body called `lease.release()`), when `self._live.ended_on_service` is `True` (from confirmed `409`/`403` on background renew or any explicit live action, or from `lease.pull()` different-lease/`no_pocket`), or when `isinstance(renew_error.cause, (LeaseNotActiveError, LeaseNotYoursError))`.
         - **Shielded block 2** (outside `tg`): if not skipped, run bounded exit release under `with anyio.CancelScope(shield=True):` and `anyio.move_on_after(_RELEASE_TIMEOUT_SECONDS)` (`5.0` s default, private).
         - Attach secondary `add_note(...)` entries to `body_exc` when `exit_info.body_exc is not None`.
       - **Tracking rollback `finally`** (wrapping step 3 and Shielded block 2): always clear `self._live.is_held = False` and `client._held_lease_ids.discard(self.lease_id)` whatever `tg.__aexit__` or exit release raises (including bare `Cancelled` or any `BaseException`).
    4. **After the outer `try / finally` completes** (never inside `finally`, so a stripped remainder raised by `body_scope.__exit__` propagates with its notes intact): resolve per [decision 0018](0018-mvp-client-scope.md) Section 8 precedence table, calling `await anyio.lowlevel.checkpoint_if_cancelled()` on rows 1–4 before returning or raising `LeaseLostError`/`LeaseReleaseError`, and skipping `checkpoint_if_cancelled()` on rows 5–7 so `body_exc` wins.
- **Mixed `Cancelled` + `ValueError` and pending outer cancellation behaviour (probed on both backends):**
  - Body's inner task group child raises `ValueError` during lease-loss cancellation: on `trio`, `body_scope.__exit__` raises the stripped `ExceptionGroup([ValueError])`; on `asyncio`, the inner group already dropped `Cancelled`. On both backends, the caller receives that same `ExceptionGroup([ValueError])` with the lease-lost note (naming the renew cause class) and exit release ran (unless skipped).
  - Body cancels an outer scope and then raises `ValueError`: exit release runs, the caller receives that exact `ValueError` (never a `BaseExceptionGroup`), and the outer scope delivers cancellation at its next checkpoint afterwards.
  - Body cancels an outer scope and then returns normally: exit release runs, the outer scope catches the cancellation, and nothing after the `async with` block runs.
  - Body's own mixed group under outer cancellation passes through unchanged, just as it would without `hold()`.
  - When the body raises `ValueError` directly, the caller gets the exact same `ValueError` object with `__context__ is None`; when the body raises its own `ExceptionGroup`, the caller gets the exact same `ExceptionGroup` object. `anyio.fail_after` outside or inside the block delivers `TimeoutError`.

### 4. `expires_at`-driven renewal cadence, clock-skew limits, retries, and private test seam

- **No request on entry when `expires_at` is far off; immediate renew when near or past.**
- **Countdown calculation and rising-only `expires_at`:**
  - The stored `self.expires_at` is **rising-only**: a reply strictly less than the current `self.expires_at` never moves it backward or shortens a wait.
  - Whenever a schedule is computed from `(current_expires_at, obs_wall_s, obs_mono_s)`:
    - Estimate `remaining_s = (current_expires_at / 1000.0) - obs_wall_s` and anchor `expiry_mono = obs_mono_s + remaining_s` on the monotonic clock.
    - Desired renew instant: `obs_mono_s` (immediate) if `remaining_s <= _MIN_RENEW_GAP_SECONDS` (`1.0` s — near or past expiry), otherwise `obs_mono_s + remaining_s / 2.0` (half the estimated remaining time).
    - Enforce `_MIN_RENEW_GAP_SECONDS = 1.0` s between background renews: after a background renew finishes at `last_renew_mono`, `target_mono = max(desired_mono, last_renew_mono + _MIN_RENEW_GAP_SECONDS)`.
    - Sleep `max(0.0, target_mono - monotonic())` inside a per-wait `CancelScope` that any strictly greater `expires_at` from `ack`, `nack`, `pull`, or explicit `renew` cancels to restart the countdown immediately without spawning another task.
  - **Equal `expires_at` after background renew:** After every successful background `renew`, always recompute `(obs_wall_s, obs_mono_s, expiry_mono, desired_mono)` from the current `self.expires_at` even when the reply equals `self.expires_at`, so an equal-expiry reply paces at half the remaining time instead of hammering the service at the 1 s minimum gap.
- **Known clock-skew limits and upstream decision 0026 caveats** (simulated by the manager over 30 minutes with the default 300 s `--lease-ttl-ms`, plus 10 s and 3 s TTLs):
  - The service sends no TTL and no current time (`http-api.md` at `2df967e`); its `expires_at` comes from an anchored monotonic clock that carries startup wall-clock error and falls behind wall time across a host suspend (upstream decision 0026, "Open point 7: the source").
  - With no skew, a 300 s lease renews every 150 s (10 s TTL every 5 s; 3 s TTL every 1.5 s); an ack every 20 s produces zero renews.
  - **Two known limits (documented on `Batch`, `Lease`, `hold()`, and `acquire_lease`):**
    1. A service clock **more than one TTL ahead** of the client's wall clock loses the lease (e.g. 200 s ahead renews every 250 s; 299 s ahead every 299.5 s; 301 s ahead waits 300.5 s and lapses).
    2. A service clock **more than one TTL behind** the client's wall clock renews once per second (held to the 1 s minimum gap, e.g. 200 s behind renews every 50 s; 400 s behind renews every 1 s) and **retries drop to none** in that regime because the estimated expiry is already in the past on every attempt.
- **Retries until estimated expiry:**
  - At every retry decision point (after a failed attempt, when checking backoff cutoff, immediately after waking from a backoff sleep, and immediately **after acquiring the per-object lock** before entering `move_on_after`), derive `expiry_mono` from the **current** anchored `self.expires_at` so any extension arriving from `ack`, `nack`, `pull`, or explicit `renew` while an attempt was in flight, during backoff, or while waiting for the lock counts immediately (resetting retries and returning to normal half-remaining pacing if `self.expires_at` advanced).
  - Never pass a bound `<= 0` to `anyio.move_on_after`, and always acquire the per-object lock **outside** `anyio.move_on_after`: the initial attempt (`attempt == 0`), once still due after acquiring the lock, always uses the full private `_RENEW_ATTEMPT_TIMEOUT_SECONDS` (`10.0` s, strictly `> 0`, so a late renew on an already-past lease still gets a real attempt bound); for retry attempts (`attempt >= 1`), compute `remaining = expiry_mono - monotonic()` after acquiring the lock and if `remaining <= 0.0` release the lock and stop retrying immediately without starting an attempt, else enter `move_on_after(min(_RENEW_ATTEMPT_TIMEOUT_SECONDS, remaining))` (strictly `> 0`).
  - Retry only `TransportError` (including `TransportTimeoutError` and attempt-timeout expiry) and `RequestTimeoutError` (`408`) with private exponential backoff (`1.0`, `2.0`, `4.0`, `8.0`, `16.0`, capped at `16.0` s) while before `expiry_mono`. Stop retrying immediately when `monotonic() >= expiry_mono`, when `monotonic() + backoff >= expiry_mono`, when `monotonic() >= expiry_mono` upon waking from backoff, or when `monotonic() >= expiry_mono` after acquiring the lock, recording `LeaseLostError(lease_id, consumer_id, cause=last_exc)` where `last_exc` is the last real attempt exception.
  - Every other `Exception` (including `LeaseNotActiveError`, `LeaseNotYoursError`, `BadRequestError`, `BodyTooLargeError`, `NotReadyError`, `ProtocolError`, `ClientClosedError`, and any foreign `Exception`) is immediately fatal.
- **Private timing/clock test seam:** All timing constants (`_MIN_RENEW_GAP_SECONDS = 1.0`, `_RENEW_ATTEMPT_TIMEOUT_SECONDS = 10.0`, `_RENEW_RETRY_BASE_DELAY_SECONDS = 1.0`, `_RENEW_RETRY_MAX_DELAY_SECONDS = 16.0`, `_RELEASE_TIMEOUT_SECONDS = 5.0`) and clock/sleep hooks (`wall_time`, `monotonic`, `sleep`) live in a private per-client `_HoldTiming` object (never in any public signature or `__all__`), allowing deterministic testing without mocks or real sleeps beyond tiny bounds where `move_on_after` must fire.

### 5. Guarded cause class name in `LeaseLostError` and `LeaseReleaseError` (round 5)

- `LeaseLostError` detail: `Lease {id} for consumer {consumer!r} was lost ({name}); see the cause attribute.`
- `LeaseReleaseError` detail (`timed_out=False`): `Exit release for lease {id} (consumer {consumer!r}) failed ({name}); see the cause attribute.`
- `LeaseReleaseError` detail (`timed_out=True`): unchanged (`Exit release for lease {id} (consumer {consumer!r}) timed out.`).
- `{name}` comes from this exact helper in `src/pachinko_client/_hold_lease.py` (probed by the manager on Python 3.11–3.15 against raising metaclass `__name__`, hostile `str`-subclass `__name__` raising in `__str__`/`__format__`/`__repr__`/`__len__`/`isidentifier`, newlines, ANSI escapes, and 10,000,000-character names):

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

  Do not simplify it: `type(cause).__name__` runs metaclass properties (re-introducing HB3-A1/A2), and `str(name)`, f-strings, or `name.isidentifier()` run `str`-subclass overrides.
- Because `LeaseLostError`'s message carries `({name})`, the `add_note(...)` attached to `body_exc` under precedence row 7 names the renew cause class automatically.

### 6. Public API surface and spec layout notes

- **Removed from `pachinko_client.__all__`:** `DEFAULT_LEASE_HOLD_POLICY`, `HeldLease`, `LeaseHoldPolicy` (and `PachinkoClient.hold_lease` method removed; `PachinkoClient.pull` renamed to `PachinkoClient.acquire_lease`).
- **Kept in `pachinko_client.__all__` (45 names total; no new exported error types):** `LeaseLostError`, `LeaseReleaseError` (plus ticket 08's `PublishRecord`, `BatchPublishOutcome`, `BatchPublishResult`, `decode_payload`, and all route types/errors). `tach.toml` `expose` stays unchanged at its exact 25 CLI-imported symbols.
- **Specification imports (preserving [decision 0019](0019-client-spec-layout-and-wire-imports.md)'s acyclic graph without editing 0019):** `LeaseLostError` and `LeaseReleaseError` live in `docs/specs/wire.allium` beside `PachinkoError` and `RefusalError` because both `docs/specs/lease.allium` (`Batch.pull` / `Lease.pull`) and `docs/specs/helper.allium` (`Batch.hold` / `Lease.hold`) create them; `docs/specs/lease.allium` imports `wire`, `client`, `settle`, and `renew_release`; `docs/specs/helper.allium` imports `wire`, `client`, `lease`, and `renew_release`.

## Consequences

- Callers get a concise, hard-to-misuse high-level API (`acquire_lease` / `get_lease` -> `async with lease.hold():` -> `lease.ack` / `lease.nack` / `lease.pull` / `lease.release`) with no manual task-group plumbing, no policy tuning for standard TTLs, no renew-first recovery footgun, no new exported error classes, and no helper-created `ExceptionGroup` at the `async with` boundary.
- `Batch` and `Lease` are no longer hashable value objects; callers needing low-level stateless route calls still have every route method on `PachinkoClient`.
- Until upstream [BiscuitBin/pachinko#115](https://github.com/BiscuitBin/pachinko/issues/115) adds a fenced pull route, `lease.pull()` guards released/ended leases client-side and releases any unwanted lease claimed after a silent lapse on a best-effort bounded basis before raising `LeaseLostError`.
- Renewal cadence depends on `expires_at - local_wall_clock` and therefore carries the two documented clock-skew limits (more than one TTL ahead loses the lease; more than one TTL behind renews every 1 s with zero retries).
- **Follow-up ticket proposed for the maintainer:** client-side tracking of consumers and outstanding live leases in a process, so a second `acquire_lease(consumer_id, ...)` while that consumer already holds a live lease on the same client warns or refuses rather than silently letting two tasks compete over one consumer's lease.
