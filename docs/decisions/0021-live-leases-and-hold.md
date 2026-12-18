# 0021: Live lease objects, `lease.hold()`, and `acquire_lease`

## Status

Accepted (2026-12-17). Amends [decision 0012](0012-structured-concurrency.md) and partially supersedes [decision 0018](0018-mvp-client-scope.md) (without editing 0012, 0018, or [0019](0019-client-spec-layout-and-wire-imports.md)).

## Context

Review of PR #25 (the first implementation of ticket 09 under [decision 0018](0018-mvp-client-scope.md) Section 8) showed that `PachinkoClient.hold_lease` exposed too much incidental complexity for a convenience helper:

- Callers had to create and pass an enclosing `anyio` task group, configure or accept `LeaseHoldPolicy`, pass `initial_expires_at`, call `client.renew(...)` manually before holding a lease recovered from `get_lease`, and unwrap or catch `ExceptionGroup` outside their task group.
- Callers still had to pass `lease_id`, `consumer_id`, and `record_key` by hand to `client.ack(...)` and `client.nack(...)`, and could not call `release` inside the held block.
- Separately, round 5 of PR #25 review ruled that `LeaseLostError` and `LeaseReleaseError` messages should name the cause's exception class safely (rather than omitting it completely as in HB3 or calling arbitrary `str`/`__name__` methods as in HA1/HB2-A1).

Callers who want full low-level control already have the route methods on `PachinkoClient`. The maintainer ruled on 2026-12-17 to rework PR #25 before merging so leases are live objects bound to their client, `lease.hold()` owns its own scoped task group and derives renewal timing from `expires_at`, and `PachinkoClient.pull` is renamed to `PachinkoClient.acquire_lease`.

## Decision

### 1. Amendments to decision 0012 and superseded parts of decision 0018

- **Amends [decision 0012](0012-structured-concurrency.md):** Every concurrent task still lives inside an `anyio` task group (`anyio.create_task_group()`), with no detached tasks and `anyio.run` confined to `src/pachinko_client/cli.py`. One library-owned task group is now permitted: the task group created by `Batch.hold()` / `Lease.hold()` in `src/pachinko_client/_hold_lease.py`, strictly scoped to a single `async with` block so no helper task can outlive it. `tests/test_structured_concurrency.py` narrows its `create_task_group` AST check to allow that single call site (with positive and negative controls) while leaving `tests/conftest.py`'s both-backends audit unchanged.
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
  - `Batch` and `Lease` are `@dataclass(frozen=True, slots=True)` subclasses of that shared base with `repr=False, compare=False` private fields for the operations `Protocol` (`_ops`, defaulting to `None` so direct value construction in tests remains possible) and a small mutable private live state (`_live`). Because live replies update `expires_at`, `records`, and `release_result` in place, both classes set `__hash__ = None` (unhashable).
  - Read-only public attributes (external assignment raises `FrozenInstanceError` / `AttributeError`):
    - `lease_id: LeaseId`
    - `consumer_id: str` (new; set by `acquire_lease` and `get_lease`)
    - `pocket_key: str`
    - `expires_at: int` (updated monotonically — rising only: `max(current, reply.expires_at)` — from every `ack`, `nack`, `pull`, and `renew` reply, including background `renew` inside `hold()`)
    - `records`: `tuple[PulledRecord, ...]` on `Batch`, `tuple[HeldRecord, ...]` on `Lease` (extended when `lease.pull(limit)` returns additional records under the same lease)
    - `release_result: ReleaseResult | None = None` (`None` until a `release` succeeds, whether from `lease.release()` or exit release in `hold()`)
  - Equality (`==`) and `repr` cover the six data fields (`lease_id`, `consumer_id`, `pocket_key`, `expires_at`, `records`, `release_result`) and never the client operations or private live state.
- **Live methods** (calling any live method on an unbound `Batch`/`Lease` constructed without a client raises `InvalidArgumentError`; calling on a closed client raises `ClientClosedError`):
  - `ack(record) -> MarkResult` and `nack(record) -> MarkResult`: validate that `record` is a record belonging to `self.records` (`PulledRecord` on `Batch`, `HeldRecord` on `Lease`; otherwise raise `InvalidArgumentError` before sending), delegate to `client.ack(self.lease_id, self.consumer_id, record.record_key)` / `client.nack(self.lease_id, self.consumer_id, record.record_key)` (sending the exact post-T51 JSON body `{"consumer_id": ..., "record_key": ...}` with no `pocket_key` on the wire per `http-api.md` at `2df967e`), update `self.expires_at` monotonically, restart any active `hold()` countdown, and return `MarkResult`. Existing `HeldRecord` snapshots in `Lease.records` are not mutated in place.
  - `renew() -> RenewResult`: delegates to `client.renew(self.lease_id, self.consumer_id)`, updates `self.expires_at` monotonically, restarts any active `hold()` countdown, and returns `RenewResult`.
  - `release() -> ReleaseResult`: delegates to `client.release(self.lease_id, self.consumer_id)`, stores `self.release_result = result`, and — if `self.hold()` is active — stops background renewal cleanly so subsequent body code is not cancelled with a spurious `LeaseLostError` and exit cleanup skips a second release.
  - `pull(limit) -> tuple[PulledRecord, ...]` (on `Batch`) / `tuple[HeldRecord, ...]` (on `Lease`): validates `limit` identically to `acquire_lease`, sends `POST /consumers/{consumer_id}/pull` with `{"limit": limit}` (mapping `408 request_timeout` to `PullTimeoutError(consumer_id=self.consumer_id)` and other refusals/transport/protocol errors uniformly):
    - **Same `lease_id` (`reply.lease_id == self.lease_id`):** fails closed with `ProtocolError` if `reply.pocket_key != self.pocket_key`; appends the new records to `self.records` (converting newly pulled records to `HeldRecord(..., mark=Mark.UNSETTLED)` on `Lease` so `Lease.records` remains strictly `tuple[HeldRecord, ...]` and every returned record belongs to `self.records`); updates `self.expires_at` monotonically and restarts any active `hold()` countdown; returns only the newly pulled records.
    - **Different `lease_id` or `no_pocket` (flagged for design review):** both prove `self.lease_id` has already ended on the service. `self.records` and `self.expires_at` are left untouched, `self` is marked ended on the service (stopping any active `hold()` renewal cleanly and skipping redundant exit `release`), and `lease.pull(limit)` raises **`LeaseEndedError(lease_id=self.lease_id, consumer_id=self.consumer_id, new_batch=...)`** — a direct subclass of `PachinkoError` carrying `new_batch: Batch | None` (`None` on `no_pocket`, or the newly claimed live `Batch` bound to the same `PachinkoClient` when the reply carried a different `lease_id`). This guarantees the newly claimed lease is **never dropped silently** while keeping the happy-path return type directly iterable (`more = await result.pull(10)`). *(Design-review note: if the maintainer prefers zero new exported exception classes over interrupting the body with `LeaseEndedError`, the alternative is a union return `tuple[_RecordT, ...] | Batch | NoPocket`; this choice is flagged explicitly for the Phase 1 design review.)*
  - `hold() -> AbstractAsyncContextManager[Self]`: plain `def` returning an async context manager that yields `self` (so both `async with result.hold():` and `async with result.hold() as held:` work). Calling `hold()` itself raises nothing; all checks run in `__aenter__`.
- **Low-level route methods and CLI:** `PachinkoClient` keeps `acquire_lease` (renamed from `pull`), `get_lease`, `ack`, `nack`, `renew`, `release`, `healthz`, `readyz`, `publish`, and `publish_batch`. `NoPocket` is unchanged. The CLI keeps its `pull` command name and identical JSON stdout/stderr output (`src/pachinko_client/cli.py` calls `client.acquire_lease`).

### 3. `hold()` ownership, lifecycle, and task-group error unwrapping

- **Entry checks in `__aenter__`** (before creating a task group or starting any task):
  1. Unbound `Batch`/`Lease` (`_ops is None`) -> `InvalidArgumentError`.
  2. Client not open (`NEW`, `CLOSED`, or closed supplied `http_client`) -> `ClientClosedError`.
  3. Lease already released (`self.release_result is not None`) or already proven ended on the service -> `InvalidArgumentError`.
  4. Re-entry while already held, or a second `Batch`/`Lease` object for a `lease_id` currently held on the same `PachinkoClient` (`PachinkoClient` tracks active held `lease_id`s in a private set) -> `InvalidArgumentError`.
- **Probed task-group shape** (verified by the manager on Python 3.11–3.15 across both `asyncio` and `trio`, `anyio 4.16.0`, `trio 0.35.0`):
  - **`__aenter__`:**
    1. `await anyio.lowlevel.checkpoint_if_cancelled()` (already-cancelled caller leaks nothing and sends no release).
    2. Record `self` as held on `self._live` and add `self.lease_id` to `client._held_lease_ids`.
    3. `tg = anyio.create_task_group()`; `await tg.__aenter__()`.
    4. `await tg.start(_renew_loop)` with `renew_scope` initially unshielded (`shield=False`). If startup raises, close `tg` via `await tg.__aexit__(...)`, remove `self.lease_id` from `client._held_lease_ids`, clear `is_held`, send no release, and re-raise the original exception.
    5. Synchronously (with zero intervening checkpoint): set `renew_scope.shield = True`, enter `body_scope.__enter__()`, and return `self`.
  - **`__aexit__`:**
    Keep `try / finally` with `sys.exception()` around `body_scope.__exit__(exc_type, exc_val, exc_tb)` so cleanup always runs even if `body_scope.__exit__` raises a stripped remainder from a mixed `BaseExceptionGroup`:
    1. If `body_scope.__exit__(...)` suppresses, the body exception becomes `None`; classify any surviving exception or raised remainder with `split(cancelled_cls)` so a cancellation-only `BaseExceptionGroup` is outer cancellation (row 8) and a mixed group with non-cancellation leaves is `body_exc` (rows 5–7).
    2. Shielded block 1: cancel `renew_scope`, `await renew_done.wait()`, and `await tg.__aexit__(...)`, passing the body exception or `None`. Catch `BaseExceptionGroup` from `tg.__aexit__` and accept it **only** when its single top-level child is the body exception itself, or (on `trio`) a group rebuilt from the body's own group with the exact same leaves by identity; otherwise re-raise it.
    3. Read `renew_error` strictly after `renew_done.wait()`. Skip exit release when `self.release_result is not None` (including when the body called `lease.release()`), when `self` was already proven ended on the service (e.g. via `lease.pull`), or when `isinstance(renew_error.cause, (LeaseNotActiveError, LeaseNotYoursError))`.
    4. Shielded block 2 (outside `tg`, with zero intervening checkpoint from block 1): if not skipped, run bounded exit release under `anyio.move_on_after(_RELEASE_TIMEOUT_SECONDS)` (`5.0` s default, private).
    5. Clear `is_held` and remove `self.lease_id` from `client._held_lease_ids`. Attach secondary `add_note(...)` entries to `body_exc` if applicable.
    6. Resolve per [decision 0018](0018-mvp-client-scope.md) Section 8 precedence table, calling `await anyio.lowlevel.checkpoint_if_cancelled()` on rows 1–4 before returning or raising `LeaseLostError`/`LeaseReleaseError`.
- **Mixed `Cancelled` + `ValueError` behaviour (probed on both backends):**
  - Body's inner task group child raises `ValueError` during lease-loss cancellation: on `trio`, `body_scope.__exit__` raises the stripped `ExceptionGroup([ValueError])`; on `asyncio`, the inner group already dropped `Cancelled`. On both backends, the caller receives that same `ExceptionGroup([ValueError])` with the lease-lost note (naming the renew cause class) and exit release ran (unless skipped).
  - Body's own mixed group under outer cancellation passes through unchanged, just as it would without `hold()`.
  - When the body raises `ValueError` directly, the caller gets the exact same `ValueError` object with `__context__ is None`; when the body raises its own `ExceptionGroup`, the caller gets the exact same `ExceptionGroup` object. `anyio.fail_after` outside or inside the block delivers `TimeoutError`.

### 4. `expires_at`-driven renewal cadence, clock-skew limits, retries, and private test seam

- **No request on entry when `expires_at` is far off; immediate renew when near or past.**
- **Countdown calculation:** Whenever an `expires_at` (ms since Unix epoch) is observed — initially from `self.expires_at` on `hold()` entry, then from any `ack`, `nack`, `pull`, or `renew` reply strictly greater than the current `self.expires_at` (rising-only; stale replies never move `expires_at` backward or reset the countdown):
  - Read `(obs_wall_s, obs_mono_s)` from the wall and monotonic clocks.
  - Estimate `remaining_s = (expires_at / 1000.0) - obs_wall_s` and anchor `expiry_mono = obs_mono_s + remaining_s` on the monotonic clock.
  - Desired renew instant: `obs_mono_s` (immediate) if `remaining_s <= _MIN_RENEW_GAP_SECONDS` (`1.0` s — near or past expiry), otherwise `obs_mono_s + remaining_s / 2.0` (half the estimated remaining time).
  - Enforce `_MIN_RENEW_GAP_SECONDS = 1.0` s between background renews: after a background renew has completed at `last_renew_mono`, `target_mono = max(desired_mono, last_renew_mono + _MIN_RENEW_GAP_SECONDS)`.
  - Sleep `max(0.0, target_mono - monotonic())` inside a per-wait `CancelScope` that any newer `ack`, `nack`, `pull`, or `renew` reply cancels to restart the countdown immediately without spawning another task.
- **Known clock-skew limits and upstream decision 0026 caveats** (simulated by the manager over 30 minutes with the default 300 s `--lease-ttl-ms`, plus 10 s and 3 s TTLs):
  - The service sends no TTL and no current time (`http-api.md` at `2df967e`); its `expires_at` comes from an anchored monotonic clock that carries startup wall-clock error and falls behind wall time across a host suspend (upstream decision 0026, "Open point 7: the source").
  - With no skew, a 300 s lease renews every 150 s (10 s TTL every 5 s; 3 s TTL every 1.5 s); an ack every 20 s produces zero renews.
  - **Two known limits (documented on `Batch`, `Lease`, `hold()`, and `acquire_lease`):**
    1. A service clock **more than one TTL ahead** of the client's wall clock loses the lease (e.g. 200 s ahead renews every 250 s; 299 s ahead every 299.5 s; 301 s ahead waits 300.5 s and lapses).
    2. A service clock **more than one TTL behind** the client's wall clock renews once per second, held to the 1 s minimum gap (e.g. 200 s behind renews every 50 s; 400 s behind renews every 1 s).
- **Retries until estimated expiry:**
  - Each renew attempt is bounded by `anyio.move_on_after` using private `_RENEW_ATTEMPT_TIMEOUT_SECONDS = 10.0` (capped to remaining time before `expiry_mono` on retry attempts; the initial attempt always gets the full attempt bound so a late renew on an already-past lease can succeed before sweep).
  - Retry only `TransportError` (including `TransportTimeoutError` and attempt-timeout expiry) and `RequestTimeoutError` (`408`) with private exponential backoff (`1.0`, `2.0`, `4.0`, `8.0`, `16.0`, capped at `16.0` s) **while before `expiry_mono`**: if the next backoff would reach or pass `expiry_mono` (`monotonic() + backoff >= expiry_mono`) or `monotonic() >= expiry_mono`, stop retrying immediately and record `LeaseLostError(lease_id, consumer_id, cause=last_exc)`.
  - If `ack`, `nack`, `pull`, or explicit `renew` extends `expires_at` while `_renew_loop` is waiting in retry backoff, the per-wait scope cancels and normal half-remaining pacing resumes.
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
- **Kept in `pachinko_client.__all__`:** `LeaseLostError`, `LeaseReleaseError` (plus ticket 08's `PublishRecord`, `BatchPublishOutcome`, `BatchPublishResult`, `decode_payload`, and all route types/errors).
- **Proposed addition to `pachinko_client.__all__` (flagged for design review):** `LeaseEndedError` (excluded from `tach.toml` `expose`). `tach.toml` `expose` stays unchanged at its exact 25 CLI-imported symbols.
- **Specification imports (preserving [decision 0019](0019-client-spec-layout-and-wire-imports.md)'s acyclic graph without editing 0019):** `docs/specs/lease.allium` imports `renew_release` and `settle` (in addition to `wire` and `client`) for live `Batch`/`Lease` methods and `release_result`; `docs/specs/helper.allium` imports `lease` (in addition to `wire`, `client`, and `renew_release`) because `hold()` operates on live `Batch`/`Lease` objects rather than a separate `HeldLease` entity.

## Consequences

- Callers get a concise, hard-to-misuse high-level API (`acquire_lease` / `get_lease` -> `async with lease.hold():` -> `lease.ack` / `lease.nack` / `lease.pull` / `lease.release`) with no manual task-group plumbing, no policy tuning for standard TTLs, no renew-first recovery footgun, and no helper-created `ExceptionGroup` at the `async with` boundary.
- `Batch` and `Lease` are no longer hashable value objects; callers needing low-level stateless route calls still have every route method on `PachinkoClient`.
- Renewal cadence depends on `expires_at - local_wall_clock` and therefore carries the two documented clock-skew limits (more than one TTL ahead loses the lease; more than one TTL behind renews every 1 s).
- **Follow-up ticket proposed for the maintainer:** client-side tracking of consumers and outstanding live leases in a process, so a second `acquire_lease(consumer_id, ...)` while that consumer already holds a live lease on the same client warns or refuses rather than silently letting two tasks compete over one consumer's lease.
