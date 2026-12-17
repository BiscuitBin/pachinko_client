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

**Status:** ready-for-agent

## Behaviour

Each criterion is a test on both backends.

- [ ] A body that returns normally: the lease was renewed at least once when the body outlasts one interval, and it is released exactly once on exit.
- [ ] A body that raises: the release still runs, and the body's exception reaches the caller unchanged. It is not wrapped in an `ExceptionGroup`, unless 0018 decided otherwise.
- [ ] The caller cancels the scope around the helper: the release still runs, shielded and within its bound, and the cancellation still propagates.
- [ ] A renew answers `lease_not_active` or `lease_not_yours`: the body is cancelled or not, a release is sent or not, and the caller sees the error, each as 0018 decided.
- [ ] A renew fails with a transport error or a 408: the helper behaves as 0018 decided, with a test for each path. If 0018 allows retries, a test shows they stop at 0018's bound.
- [ ] The release fails or exceeds its bound: the helper exits within the bound, and the caller sees what 0018 says. It never hangs.
- [ ] Lost-batch recovery behaves as 0018 decided: done by the helper through the lease read or `limit: 0`, or documented as the caller's job, with an example.
- [ ] No task the helper started outlives the `async with`. A test checks this in every path above. If the helper borrows the caller's task group, the test also shows that the caller's other tasks keep running.

## Library surface

- [ ] The helper and its error types are public under the names 0018 gives. The CLI does not import them, so they go in `__all__` and not in `tach.toml` `expose`. The exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`, and `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` for any new module, are updated in the same change.

## Done

- [ ] `just check` passes
- [ ] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [ ] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Re-run `just check`, then run the `handback` review, and fix or rebut each finding.
- [ ] Fail-then-pass evidence in the hand-back:
  - the cancellation test failing when the release is not shielded, then passing;
  - the failed-renew test failing when the renew error is swallowed, then passing.
- [ ] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections.

## Test plan

### Spec confirmation

Checked [`docs/specs/helper.allium`](../../../docs/specs/helper.allium) by eye against [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) (sections 1, 3, 4, 5, 6, 7, 8, and Consequences), [decision 0019](../../../docs/decisions/0019-client-spec-layout-and-wire-imports.md), [decision 0020](../../../docs/decisions/0020-inline-snapshots.md), [docs/terminology.md](../../../docs/terminology.md), [`docs/specs/wire.allium`](../../../docs/specs/wire.allium), [`docs/specs/client.allium`](../../../docs/specs/client.allium), [`docs/specs/renew_release.allium`](../../../docs/specs/renew_release.allium), this ticket, and the maintainer rulings of 2026-12-12:

- **Result — confirmed with no amendment:** `docs/specs/helper.allium` agrees with decision 0018 Section 8 and the 2026-12-12 maintainer rulings everywhere, so `docs/specs/helper.allium` is left untouched on this branch. Accepted decision records `0018` and `0019` are not edited.
- **Authoritative pin (`2df967e4149c31a71b515d55093835d84905494e`, T51 landed):** Per decision 0018 Section 1 line 52, no checkbox text in this ticket is overridden, and all `respx2` stubs for `POST /leases/{lease_id}/release` return post-T51 `{"pocket": "queued" | "idle", "lease_id": "<uuid>"}` to match `ReleaseResult(pocket, lease_id)`.
- **Maintainer rulings (2026-12-12) confirmed in `helper.allium`:**
  - `ClientClosedError` is fatal immediately in the renew loop, never retried (`@guarantee RetryableVersusFatalRenewAndAttemptBound` line 269 and `DeliverBackgroundRenewOtherFatalFailure` line 529).
  - The exit bound (`policy.release_timeout`) stays unconditional as decision 0018 Section 8 states (`@guarantee ShieldedBoundedReleaseOnExit` lines 285–293); a caller `sleep` or transport that shields itself from cancellation is caller misuse, not something to defend against.
  - Note on R1 (2026-12-12): `@guarantee CallerOwnedLostBatchRecovery` (lines 337–344) matches decision 0018 Section 8 verbatim (`PullTimeoutError`, `TransportError`/`TransportTimeoutError`, or `ProtocolError` on `pull`); `docs/specs/lease.allium` (`@guarantee PullRecoverFirstRule`) and `PachinkoClient.pull`'s docstring also list in-flight `ClientClosedError`. The `hold_lease` and `pull` docstrings will preserve `pull`'s R1 `ClientClosedError` note alongside decision 0018's `get_lease -> renew -> hold_lease` recovery example; `helper.allium` is left untouched unless design review asks to mirror R1 there too.
- **By-eye check of every identifier, field, enum literal, invariant, surface, guarantee, and rule (`alliumpy 3.6.1.post1` does not validate field names in `exposes`/`.created(...)` or enum literals):**
  - Imports `wire`, `client`, and `renew_release` are acyclic and match decision 0019 Section 3.
  - Value types `SleepCallable` (`is_default_anyio_sleep`) and `LeaseHoldPolicy` (`renew_interval`, `renew_attempt_timeout`, `renew_retry_delays`, `release_timeout`, `sleep`) and defaults `default_sleep` and `default_lease_hold_policy` (`30.0`, `10.0`, `[1.0, 2.0, 4.0, 8.0, 16.0]`, `5.0`) match decision 0018 Section 8 exactly.
  - Entities `LeaseLostError` (`lease_id: wire/LeaseId`, `consumer_id: String`, `cause: wire/ExceptionCause`) and `LeaseReleaseError` (`lease_id: wire/LeaseId`, `consumer_id: String`, `cause: wire/ExceptionCause?`, `timed_out: Boolean`, invariants `TimedOutHasNoCause` and `NonTimeoutHasCause`) match decision 0018 sections 3 and 8.
  - Entity `HeldLease` exposes strictly the four public read-only properties (`lease_id`, `consumer_id`, `expires_at`, `release_result`) on `HeldLeaseLibrarySurface`, carries all 12 modelling fields consistently across `.created(...)` in `EnterHoldLeaseWithDefaults` and `EnterHoldLease`, and satisfies invariants `NonEmptyHeldConsumerId`, `NonNegativeHeldExpiry`, `ValidHoldPolicy`, and `ReleaseResultOnlyWhenNotSkipped`.
  - All 17 `@guarantee` blocks on `HeldLeaseLibrarySurface` (`HoldLeaseInputAndPolicyValidation` through `NoCliHelperCommand`) match decision 0018 Section 8 and Section 7.
  - Cross-file references (`client/LibraryCaller`, `client/PachinkoClient` fields `state`, `owns_http_client`, `supplied_client_closed`, `wire/LeaseId`, `wire/ExceptionCause`, `wire/PachinkoError`, `wire/RefusalError`, `wire/InvalidArgumentError`, `wire/Service`, `renew_release/ReleaseResult`) match their owning modules; no free-standing black-box functions appear in `helper.allium`.
  - Background-renew failure rules (`DeliverBackgroundRenewRetryableFailure`, `DeliverBackgroundRenewExhausted`, `DeliverBackgroundRenewLeaseEnded`, `DeliverBackgroundRenewOtherFatalFailure`) cleanly cover every `wire/ExceptionCause` variant (`PachinkoError`, `RefusalError`, and `ForeignException`) with zero overlap and zero gaps (`PullTimeoutError` is listed alongside `RequestTimeoutError` in Allium because both share `code = request_timeout`, matching Python `isinstance(exc, RequestTimeoutError)` even though `renew` never raises `PullTimeoutError`).
  - Exit precedence rules (`ExitHoldLeaseNormalSuccess`, `ExitHoldLeaseReleaseError`, `ExitHoldLeaseLost`, `ExitHoldLeaseBodyException`, `ExitHoldLeaseOuterCancellation`) cover all 8 rows of decision 0018's precedence table cleanly with zero overlap and zero gaps.
- **`just spec-gate`:** MANAGER TO RUN.

### Module layout, import-cycle safety, and shared files

#### Modules added or edited in Phase 2

Internal module DAG stays strictly acyclic (zero import of `_client` from `_hold_lease`, not even under `TYPE_CHECKING`):

`_errors` <- `_codecs` <- `_types`, `_refusals` <- `_hold_lease` <- `_client` <- `__init__` <- `cli` <- `__main__`

1. **`src/pachinko_client/_errors.py`**:
   - Add direct `PachinkoError` subclasses `LeaseLostError` (`lease_id: LeaseId`, `consumer_id: str`, `cause: Exception`) and `LeaseReleaseError` (`lease_id: LeaseId`, `consumer_id: str`, `cause: Exception | None`, `*, timed_out: bool`, validating `TimedOutHasNoCause` and `NonTimeoutHasCause` with `InvalidArgumentError`), both with `__reduce__` helpers so `copy`/`pickle` preserve fields and `__notes__`.
   - Import-cycle hygiene: because `_codecs.py` imports `_errors.py`, `_errors.py` references `LeaseId` only under `if TYPE_CHECKING: from pachinko_client._codecs import LeaseId` with quoted `"LeaseId"` annotations (zero runtime import cycle; `tach check` under `ignore_type_checking_imports = false` is `MANAGER TO RUN` in `just boundaries` because `_errors` and `_codecs` live inside the single declared `pachinko_client` module — if `tach` ever treats intra-module `TYPE_CHECKING` edges as a cycle, we will resolve it cleanly before Phase 2 finishes).
2. **`src/pachinko_client/_hold_lease.py`** *(new private module)*:
   - Defines `LeaseHoldPolicy` (`@dataclass(frozen=True, slots=True)` with `__post_init__` validation of all 5 fields, handling `OverflowError` on huge integers just like `_types._validate_timeout_phase`), `DEFAULT_LEASE_HOLD_POLICY = LeaseHoldPolicy()`, `HeldLease` (`__slots__`, strictly four read-only properties `lease_id`, `consumer_id`, `expires_at`, `release_result`, zero public methods), a local `_LeaseHoldClient(Protocol)` (`_active_http_client`, `renew`, `release`) so `_hold_lease.py` never imports `_client.py` (at runtime or under `TYPE_CHECKING`), `_HoldLeaseContextManager(AbstractAsyncContextManager[HeldLease])`, and `hold_lease(...)` factory.
   - Reuses existing `LeaseId`, `coerce_lease_id`, `validate_identifier`, and delegates HTTP calls exclusively to `client.renew(...)` and `client.release(...)` (which reuse `parse_json_object`/`JsonObjectReader` and `decode_refusal` without forking anything).
   - Follows decision 0018 Section 8 verbatim:
     - plain `def hold_lease(...)` returning `_HoldLeaseContextManager`; calling it raises nothing;
     - `__aenter__` checks `client._active_http_client()` (`ClientClosedError`) before validating `lease_id`, `consumer_id`, `initial_expires_at`, and `policy` (`InvalidArgumentError`), before starting any task;
     - creates `renew_scope = anyio.CancelScope()` (`shield=False`), `renew_done = anyio.Event()`, `body_scope = anyio.CancelScope()`, and runs `await task_group.start(_renew_loop)` (if `start` raises, cancels `renew_scope` synchronously without awaiting `renew_done` or sending `release`, and propagates directly);
     - immediately after `task_group.start` returns — synchronously, with zero `await` and zero checkpoints — sets `renew_scope.shield = True` and enters `body_scope`;
     - `_renew_loop` runs `try: with renew_scope: task_status.started(); ... finally: renew_done.set()`, sleeps `policy.renew_interval` via `policy.sleep` before the first `renew` (never derived from `expires_at`), wraps each attempt in `with anyio.move_on_after(policy.renew_attempt_timeout) as attempt_scope:`, distinguishes `attempt_scope.cancelled_caught` (when `not renew_scope.cancel_called`) as retryable `TransportTimeoutError(f"Lease renew attempt exceeded {policy.renew_attempt_timeout}s deadline")` (`__cause__ = None`) from `renew_scope` cancellation (clean exit, no retry, no error), retries only `TransportError` (including `TransportTimeoutError`) and `RequestTimeoutError` up to `len(policy.renew_retry_delays)` times using `policy.sleep`, resets retries and updates `held.expires_at` on success, treats every other `Exception` (including `ClientClosedError`, non-retryable refusals, `ProtocolError`, foreign transport/hook exceptions, and raising custom `policy.sleep`) as immediately fatal, records `LeaseLostError(lease_id, consumer_id, cause=last_exc)`, cancels `body_scope`, and returns cleanly without raising into `task_group` or cancelling `task_group.cancel_scope`;
     - `__aexit__` exits `body_scope` first, classifies body exit (`outer_cancelled`, `body_raised`, or `normal_or_helper_cancelled`), runs shielded cleanup (`with anyio.CancelScope(shield=True):` cancel `renew_scope`, `await renew_done.wait()`, check `renew_error` after `renew_done.wait()`, skip `release` only if `isinstance(renew_error.cause, (LeaseNotActiveError, LeaseNotYoursError))`, otherwise run `client.release` inside `with anyio.move_on_after(policy.release_timeout):`), and applies the 8-row precedence table (`checkpoint_if_cancelled()` on normal return and `body_scope` cancellation; skipped on non-cancellation `body_exc`; `add_note(...)` for secondary `renew_error`/`release_error`; `raise ... from cause` when `cause` is set; no `ExceptionGroup` at the `async with` boundary).
3. **`src/pachinko_client/_client.py`** *(minimal diff for clean merge with ticket 08)*:
   - Import `DEFAULT_LEASE_HOLD_POLICY`, `HeldLease`, `LeaseHoldPolicy`, and `hold_lease` from `pachinko_client._hold_lease`.
   - Add thin `def hold_lease(self, lease_id: LeaseId | str, consumer_id: str, *, task_group: TaskGroup, initial_expires_at: int | None = None, policy: LeaseHoldPolicy = DEFAULT_LEASE_HOLD_POLICY) -> AbstractAsyncContextManager[HeldLease]:` delegating to `_hold_lease.hold_lease(...)`, with docstring carrying decision 0018 Section 8's lost-batch recovery guidance and `get_lease -> renew -> hold_lease` example plus `expires_at` clock semantics and do-not-call-`release`-in-body warning.
   - Extend `PachinkoClient.pull`'s docstring with decision 0018 Section 8's `get_lease -> renew -> hold_lease` recovery example while keeping ticket 05's R1 `ClientClosedError` note and `limit=0` warning intact.
4. **`src/pachinko_client/__init__.py`**:
   - Import and re-export `DEFAULT_LEASE_HOLD_POLICY`, `HeldLease`, `LeaseHoldPolicy`, `LeaseLostError`, and `LeaseReleaseError` in `RUF022` sort order (40 -> 45 names on this branch at `4c49ddc`; 43 -> 48 names once `main` with ticket 08 is merged).

#### Inventory of shared exact-surface assertions and files

| File and exact lines (at `4c49ddc`) | Existing assertion or control | Phase 2 change | Failure condition preserved |
| --- | --- | --- | --- |
| `src/pachinko_client/__init__.py:51-92`, `tests/test_api.py:64-105`, `scripts/wheel_smoke.py:28-69` | Exact `EXPECTED_PUBLIC_ALL` `list[str]` (40 names on this branch; 43 on `main` after ticket 08) | Add the 5 public names (`DEFAULT_LEASE_HOLD_POLICY`, `HeldLease`, `LeaseHoldPolicy`, `LeaseLostError`, `LeaseReleaseError`) in `RUF022` sort order (45 on this branch; 48 after merging `main`) | Fails on any extra, missing, or reordered export or non-`list` `__all__` |
| `scripts/wheel_smoke.py:70-86, 112-124` (`REQUIRED_SDIST_FILES`, `REQUIRED_PACKAGE_FILES`) | Exact frozensets matching `src/pachinko_client/` (verified by `tests/test_wheel_smoke.py`) | Add `"src/pachinko_client/_hold_lease.py"` to `REQUIRED_SDIST_FILES` and `"pachinko_client/_hold_lease.py"` to `REQUIRED_PACKAGE_FILES` | Fails if `_hold_lease.py` is omitted from sdist/wheel or drifts from `src/pachinko_client/` |
| `tests/test_structured_concurrency.py` | AST scan for `anyio.run` outside `cli.py`, both-backends enforcement, un-awaited coroutine checks | Add AST rule forbidding `anyio.create_task_group` in `src/pachinko_client/` and forbidding `anyio.create_task_group` outside `async with` in `tests/` and `scripts/`, with positive controls in the same change; weaken nothing | Fails if library opens a hidden task group or any test/script creates a task group outside `async with` |
| `README.md:7`, `AGENTS.md:3` | Status sentences noting `hold_lease` is not yet implemented | Update status sentence to include the `hold_lease` library helper (minimal edit to avoid conflict with ticket 08's `publish-batch` update) | Keeps user and agent instructions accurate |

**Shared files explicitly left untouched:** `tach.toml` (all 5 new names stay out of `expose`), `docs/boundaries.md`, `tests/test_boundaries.py`, `src/pachinko_client/cli.py`, `tests/test_cli.py` (root `--help` snapshot must not change), `tests/test_wheel_smoke.py` (no CLI help change), `tests/conftest.py` (both-backends audit untouched), `tests/test_pact*.py` (no Pact interactions added; renew/release wire contracts remain ticket 07's Pact suite), `docs/decisions/0018-mvp-client-scope.md`, `docs/decisions/0019-client-spec-layout-and-wire-imports.md`, `docs/decisions/0020-inline-snapshots.md`, `pyproject.toml`, and `uv.lock`.

### Timing and fake sleep design (`tests/test_hold_lease.py`)

- Every test uses `respx2` only (no mocks, no `unittest`, no `asyncio`/`trio` imports, no `anyio.run`, no local `anyio_backend` override or empty-argname parametrization; every async test runs on both `asyncio` and `trio`).
- All timing-driven tests inject a small hand-written `_FakeSleep` async gate into `policy.sleep`:
  - Records every `delay: float` in `delays: list[float]`.
  - Tracks `active: int` (incremented on entry, decremented in `finally:`) so exit checks prove `active == 0`.
  - Signals a per-call `started` `anyio.Event` and awaits a test-controlled `release` `anyio.Event` gate (never returning instantly in a tight loop), making renewal counts 100% deterministic and identical on both `asyncio` and `trio`.
  - Supports injecting an `Exception` at a chosen call index (both synchronously before awaiting and after awaiting) to test raising custom `policy.sleep`.
- Real wall-clock bounds are used **only** where `anyio.move_on_after(...)` must fire (`renew_attempt_timeout` expiry and `release_timeout` expiry), with a tiny bound (`0.03` s, explained in an inline comment) and a loose upper wall-clock assertion (`< 1.0` s) proving exit never hangs.

### Named tests in `tests/test_hold_lease.py` mapped to criteria, precedence rows, and paths

#### 1. Library surface, types, validation, and call-vs-`__aenter__` contract

| Named test in `tests/test_hold_lease.py` | Criteria / decision 0018 clauses covered |
| --- | --- |
| `test_lease_hold_policy_defaults_immutability_and_validation` | Library surface; 0018 Section 8 `LeaseHoldPolicy` frozen/slotted, `DEFAULT_LEASE_HOLD_POLICY` exact defaults `(30.0, 10.0, (1.0, 2.0, 4.0, 8.0, 16.0), 5.0, anyio.sleep)`, accepts `int`/`float`/`0` in delays/`()`, rejects `bool`, `<= 0` for positive fields, `< 0` in delays, `NaN`/`inf`/`-inf`, huge-int overflow (`10**400`, `10**5000`), non-`tuple` `renew_retry_delays` (`list`, `str`, `None`), non-callable `sleep`; `snapshot(error_view(err))` |
| `test_held_lease_has_strictly_four_readonly_properties_and_no_methods` | Library surface; 0018 Section 8 `HeldLease` public `dir()` is exact `["consumer_id", "expires_at", "lease_id", "release_result"]`, no `ack`/`nack`/`release` or any public callable, attribute set/delete/new-attr raises `AttributeError` |
| `test_lease_lost_and_release_error_hierarchy_invariants_and_pickle` | Library surface; 0018 Section 3 & `helper.allium` direct `PachinkoError` subclasses (not `RefusalError`/`TransportError`), attributes, `LeaseReleaseError` `TimedOutHasNoCause` & `NonTimeoutHasCause` invariants (`InvalidArgumentError` on invalid combinations), `copy`/`pickle` round-trip preserving fields and `__notes__`; `snapshot(error_view(err))` |
| `test_hold_lease_call_is_plain_def_and_raises_nothing_until_aenter` | Library surface; pins `inspect.iscoroutinefunction(PachinkoClient.hold_lease) is False`, exact `inspect.signature` (`["self", "lease_id", "consumer_id", "task_group", "initial_expires_at", "policy"]`, 2 positional / 3 keyword-only), calling `client.hold_lease(...)` on closed/unentered client or with invalid arguments raises nothing until `await cm.__aenter__()` |
| `test_aenter_validation_order_and_invalid_arguments` | Library surface; `NEW`, `CLOSED`, and closed supplied client raise `ClientClosedError` ahead of argument validation (even with bad args, 0 tasks, 0 HTTP calls); open client rejects malformed `lease_id` matrix (empty, uppercase, mixed-case, unhyphenated, non-hex, trailing newline, non-`str`), invalid `consumer_id` (`""`, `"\ud800"`, non-`str`), invalid `initial_expires_at` (`-1`, `True`, `False`, `1.5`, `"1"`), and non-`LeaseHoldPolicy` `policy` (`None`, `{}`) with `InvalidArgumentError` before starting any task (0 calls); `snapshot(error_view(err))` |
| `test_cli_has_no_hold_lease_command` | Library surface & `helper.allium` `@guarantee NoCliHelperCommand`; CLI registers no `hold-lease`/`hold_lease` command and `tach.toml` `expose` excludes all 5 new public names |

#### 2. Startup abort and delayed shielding

| Named test in `tests/test_hold_lease.py` | Criteria / decision 0018 clauses covered |
| --- | --- |
| `test_startup_abort_already_cancelled_caller_runs_no_body_and_sends_no_release` | 0018 Section 8 guarantee 3 (`StartupCancellationSendsNoRelease`); caller scope already cancelled on entry -> `__aenter__` propagates `Cancelled`, body never runs, 0 renew/release requests sent, no helper task left running in `tg` |
| `test_startup_abort_closed_task_group_propagates_runtime_error_and_sends_no_release` | 0018 Section 8 guarantee 3; closed `task_group` -> `__aenter__` propagates `RuntimeError` directly, body never runs, 0 requests sent |
| `test_delayed_shield_keeps_renewing_while_body_drains_under_cancelled_task_group` | 0018 Section 8 guarantee 4 (`DelayedShieldingAndNoTaskOutlivesBlock`); `tg.cancel_scope.cancel()` fires while body drains inside its own `with anyio.CancelScope(shield=True):` -> proves `renew_scope.shield = True` lets a background `renew` fire and update `held.expires_at` while `tg` is cancelled, then `__aexit__` cancels `renew_scope`, finishes shielded exit `release`, and outer cancellation propagates cleanly |

#### 3. Normal return, body exceptions, and `ExceptionGroup` boundaries

| Named test in `tests/test_hold_lease.py` | Criteria / precedence rows / paths covered |
| --- | --- |
| `test_normal_return_renews_multiple_times_and_releases_once_on_exit` | Behaviour #1; Precedence row 1; parametrized over `LeaseId`/`str`, owned/supplied client, base URL with/without path prefix, `PocketFate.QUEUED`/`IDLE`, `initial_expires_at` `None`/`0`/positive `int`; verifies sleep `renew_interval` before first renew (never derived from `expires_at`), multiple consecutive renews updating `held.expires_at`, exact `POST /leases/{lease_id}/renew` and `POST /leases/{lease_id}/release` with exact `{"consumer_id": ...}` body (including special/non-ASCII chars), `held.release_result is None` inside body and `ReleaseResult(pocket, lease_id)` after exit, and well-formed non-v7 UUIDv4 passes client check and hits wire |
| `test_normal_return_before_first_interval_skips_renew_and_releases_once` | Behaviour #1; Precedence row 1; body returns before first sleep gate opens -> 0 renews, exact 1 release, `held.release_result` populated |
| `test_body_exception_runs_release_and_propagates_unchanged` | Behaviour #2; Precedence row 5; body raises `ValueError` -> exit release runs, `held.release_result` populated, exact exception identity propagates unwrapped (no `ExceptionGroup`, no added notes) |
| `test_caller_raised_exception_group_propagates_unchanged` | Behaviour #2; 0018 `NoExceptionGroupAtHoldLeaseBoundary`; body raises `ExceptionGroup` -> exit release runs, exact `ExceptionGroup` propagates unchanged without extra wrapping |
| `test_exceptions_escaping_task_group_wrap_in_exception_group` | Behaviour #2; 0018 Section 8 "At the caller's enclosing `task_group` boundary"; `LeaseLostError`, `LeaseReleaseError`, and `body_exc` are unwrapped inside `tg` and wrapped in `ExceptionGroup` catchable with `except*` outside `tg` on both backends |

#### 4. Renew paths (retryable, attempt timeout vs `renew_scope` cancel, fatal, body-calls-release)

| Named test in `tests/test_hold_lease.py` | Criteria / precedence rows / paths covered |
| --- | --- |
| `test_renew_lease_not_active_cancels_body_skips_release_and_raises_lease_lost` | Behaviour #4; Precedence row 3 (release skipped); **Fail-then-pass mutation #2** (fails if renew error is swallowed); `409 lease_not_active` -> exact 1 renew, 0 retries, 0 release calls, body cancelled, raises `LeaseLostError(lease_id, consumer_id, cause=LeaseNotActiveError)` chained `from cause`, `held.release_result is None`; `snapshot(error_view(err))` |
| `test_renew_lease_not_yours_cancels_body_skips_release_and_raises_lease_lost` | Behaviour #4; Precedence row 3 (release skipped); `403 lease_not_yours` -> exact 1 renew, 0 retries, 0 release calls, body cancelled, raises `LeaseLostError(cause=LeaseNotYoursError)` chained `from cause`, `held.release_result is None`; `snapshot(error_view(err))` |
| `test_renew_lease_not_active_body_returns_normally_without_checkpoint_raises_lease_lost` | Behaviour #4; Precedence row 3 (normal body return after fatal renew); body returns without hitting a checkpoint after `body_scope.cancel()` -> exit release still skipped, raises `LeaseLostError` chained `from cause` |
| `test_body_calling_client_release_then_renew_fires_raises_lease_lost_and_skips_exit_release` | 0018 Section 8 "Do not call `client.release(...)`" outcome 1; body calls `client.release`, subsequent renew gets `409 lease_not_active` -> cancels body, skips exit release, raises `LeaseLostError(cause=LeaseNotActiveError)`, `held.release_result is None` |
| `test_body_calling_client_release_then_exiting_raises_lease_release_error` | 0018 Section 8 "Do not call `client.release(...)`" outcome 2; body calls `client.release` and exits before next renew -> `__aexit__` release gets `409 lease_not_active` -> raises `LeaseReleaseError(cause=LeaseNotActiveError, timed_out=False)`, `held.release_result is None` |
| `test_renew_retries_transport_and_408_and_recovers` | Behaviour #5; parametrized over `httpx2.ConnectError`, `httpx2.ReadError`, `httpx2.ReadTimeout`, and `408 request_timeout`; verifies retry sleeps match `policy.renew_retry_delays`, recovers on retry updating `held.expires_at`, resets retry counter so next cycle sleeps `renew_interval` and starts fresh |
| `test_renew_retries_exhausted_uses_last_cause_matches_delays_and_still_runs_release` | Behaviour #5; Precedence rows 3 & 4; mixed sequence `ConnectError` -> `408 request_timeout` -> `ReadTimeout` with `renew_retry_delays=(0.5, 1.5)` -> exact 3 attempts, exact recorded delays `[renew_interval, 0.5, 1.5]` (no sleep after final attempt), cancels body, STILL sends exit release (verified for both release-succeeds Row 3 with `held.release_result` populated AND release-fails Row 4 with `add_note`), raises `LeaseLostError` whose `cause` and `__cause__` are the final `TransportTimeoutError`; `snapshot(error_view(err))` |
| `test_renew_zero_retry_delays_fails_after_single_attempt_without_retry_sleep` | Behaviour #5; `renew_retry_delays=()` -> 1 attempt, recorded sleeps `[renew_interval]` only, cancels body, still sends exit release, raises `LeaseLostError` |
| `test_renew_attempt_timeout_produces_retryable_transport_timeout_and_recovers` | Behaviour #5; tiny real `renew_attempt_timeout` (with inline comment): stalled attempt exceeds deadline -> converted to retryable `TransportTimeoutError` (`__cause__ is None`), retries after backoff, recovers on attempt 2 updating `held.expires_at` |
| `test_renew_attempt_timeout_exhausted_raises_lease_lost_with_no_inner_cause` | Behaviour #5; tiny real `renew_attempt_timeout` (with inline comment) and `renew_retry_delays=()`: raises `LeaseLostError` with `isinstance(err.cause, TransportTimeoutError)`, `err.cause.__cause__ is None`, `err.__cause__ is err.cause`, still runs exit release; `snapshot(error_view(err))` |
| `test_renew_scope_cancel_during_inflight_renew_not_treated_as_attempt_timeout` | 0018 Section 8 attempt timeout vs `renew_scope` cancellation; generous `renew_attempt_timeout=5.0`, renew blocked on an `anyio.Event`, body returns normally -> `__aexit__` cancels `renew_scope`, renew aborted promptly well under `1.0` s, 0 retries, no `LeaseLostError`, exit release runs and returns normally with `held.release_result` populated |
| `test_renew_other_fatal_errors_do_not_retry_and_still_run_release` | Behaviour #5; Precedence row 3; parametrized over `BadRequestError` (`400`), `BodyTooLargeError` (`413`), `NotReadyError` (`503`), `ProtocolError` (malformed `200` / `500`), and foreign transport/hook `ValueError` -> exact 1 renew, 0 retries, no retry sleep, cancels body, STILL runs exit release, raises `LeaseLostError` chained `from cause`; `snapshot(error_view(err))` |
| `test_renew_client_closed_error_is_fatal_not_retryable` | Maintainer ruling (2026-12-12); Precedence row 4; caller-supplied `httpx2.AsyncClient` closed while held -> exact 1 renew attempt raises `ClientClosedError` (never retried), cancels body, exit release attempted and fails with `LeaseReleaseError(cause=ClientClosedError, timed_out=False)` attached via `add_note(...)`, raises `LeaseLostError(cause=ClientClosedError)` chained `from cause`; `snapshot(error_view(err))` |
| `test_renew_raising_custom_sleep_is_fatal_and_still_runs_release` | 0018 Section 8 fatal rule; custom `policy.sleep` raising `RuntimeError` on initial interval sleep (both synchronous-before-await and after-await) and on retry-backoff sleep after a `408` -> fatal immediately, cancels body, still runs exit release, raises `LeaseLostError(cause=sleep_exc)` chained `from cause`; `snapshot(error_view(err))` |

#### 5. Exit release paths and complete 8-row exception-precedence matrix

| Named test in `tests/test_hold_lease.py` | Criteria / precedence rows / paths covered |
| --- | --- |
| `test_exit_release_failure_raises_lease_release_error` | Behaviour #6; Precedence row 2 (non-timeout); parametrized over `LeaseNotActiveError` (silent lapse), `LeaseNotYoursError`, `RequestTimeoutError` (`408`), `NotReadyError` (`503`), `TransportError`, `TransportTimeoutError`, `ProtocolError`, `ClientClosedError`, and foreign hook `Exception` -> raises `LeaseReleaseError(lease_id, consumer_id, cause=exc, timed_out=False)` chained `from exc`, `held.release_result is None`; `snapshot(error_view(err))` |
| `test_exit_release_timeout_exits_within_bound_and_raises_lease_release_error` | Behaviour #6; Precedence row 2 (timeout); tiny real `release_timeout` (with inline comment): stalled release cancelled at bound, exits well under `1.0` s without hanging, raises `LeaseReleaseError(lease_id, consumer_id, cause=None, timed_out=True)` with `__cause__ is None`, `held.release_result is None`; `snapshot(error_view(err))` |
| `test_outer_cancellation_runs_shielded_release_and_propagates` | Behaviour #3; Precedence row 8 (during body, release ok); **Fail-then-pass mutation #1** (release `respx2` `side_effect` awaits a real checkpoint/gate so an unshielded release is cancelled before completing!) -> verifies shielded release completes and populates `held.release_result`, and outer `Cancelled` propagates unchanged |
| `test_outer_cancellation_bounded_when_release_stalls` | Behaviour #3 & #6; Precedence row 8 (during body, release timeout); tiny real `release_timeout` (with inline comment): outer cancel during body + stalled release exits within bound without hanging, `held.release_result is None`, outer `Cancelled` propagates (not `LeaseReleaseError`) |
| `test_outer_cancellation_propagates_when_release_fails` | Behaviour #3 & #6; Precedence row 8 (during body, release error); outer cancel during body + release fails (`TransportError`, `LeaseNotActiveError`) -> outer `Cancelled` propagates (not `LeaseReleaseError`) |
| `test_outer_cancellation_propagates_when_renew_also_failed` | Behaviour #3; Precedence row 8 (during body with `renew_error`); outer cancel during body alongside `renew_error` (both release-skipped and release-failed) -> outer `Cancelled` propagates (not `LeaseLostError`) |
| `test_precedence_row_3_and_4_normal_and_helper_cancel_with_release_outcomes` | Precedence rows 3 & 4 (`add_note` row 4); covers (3c) helper-cancelled + non-lease-ended renew + release ok (`held.release_result` populated, no notes), (3d) normal-return-after-fatal-renew + release ok, (4a) helper-cancelled + renew failed + release failed (`LeaseLostError` with `LeaseReleaseError` note), (4b) helper-cancelled + renew failed + release timed out (`LeaseLostError` with timeout `LeaseReleaseError` note), and (4c) normal-return-after-fatal-renew + release failed (`LeaseLostError` with note) |
| `test_precedence_row_6_body_exception_attaches_release_error_note` | Precedence row 6 (`add_note` row 6); body raises `body_exc` + exit release fails (both exception and timeout) -> re-raises exact `body_exc` unchanged with `release_error` in `body_exc.__notes__`, `held.release_result is None` |
| `test_precedence_row_7_body_exception_attaches_renew_and_release_notes` | Precedence row 7 (`add_note` row 7); body raises `body_exc` + `renew_error` across (7a) release skipped (`LeaseNotActiveError`, 1 note), (7b) release succeeded (1 note, `held.release_result` populated), and (7c) release failed or timed out (2 notes: `renew_error` and `release_error`, `held.release_result is None`) |
| `test_precedence_checkpoint_if_cancelled_delivers_late_outer_cancel_on_rows_1_to_4` | Precedence row 8 via `checkpoint_if_cancelled()` on rows 1–4; outer scope is cancelled DURING shielded cleanup (inside release `side_effect`, or during `renew_done.wait()` when release is skipped) across Row 1 (normal + release ok), Row 2 (normal + release failed), Row 3 (fatal renew + release ok or skipped), and Row 4 (fatal renew + release failed) -> `checkpoint_if_cancelled()` raises pending outer `Cancelled` after shielded cleanup finishes |
| `test_precedence_body_exception_skips_checkpoint_if_cancelled_on_rows_5_to_7` | Precedence rows 5–7 (`checkpoint_if_cancelled()` skipped); outer scope is cancelled DURING shielded cleanup after body raised `body_exc` across Row 5 (release ok), Row 6 (release failed), and Row 7 (renew + release failed) -> `checkpoint_if_cancelled()` is skipped, exact `body_exc` (with notes on rows 6–7) propagates unchanged while `outer.cancel_called is True` and `outer.cancelled_caught is False` |

#### 6. Lost-batch recovery, task cleanup on every path, and sibling isolation

| Named test in `tests/test_hold_lease.py` | Criteria / decision 0018 clauses covered |
| --- | --- |
| `test_hold_lease_and_pull_docstrings_carry_lost_batch_recovery_and_clock_guidance` | Behaviour #7; asserts `PachinkoClient.hold_lease`, `PachinkoClient.pull`, and `HeldLease` docstrings document `get_lease` -> `renew` -> `hold_lease` recovery guidance and example from decision 0018 Section 8, `expires_at` anchored monotonic clock semantics (upstream decision 0026), and `pull(limit=0)` pre-T46 pocket-claiming warning |
| `test_lost_batch_recovery_workflow_get_lease_renew_hold_lease` | Behaviour #7; runnable test on both backends executing decision 0018 Section 8's `get_lease -> renew -> hold_lease` workflow against `respx2`: (a) active lease recovered, renewed, held with `initial_expires_at=renewed.expires_at`, renewed in background, and released returning `PocketFate`; (b) lease lapses between `get_lease` and `renew` -> `LeaseNotActiveError` caught inside `tg` without disturbing sibling task; (c) `get_lease` returns `None` (`204`) so `hold_lease` is not entered |
| `test_no_helper_task_outlives_hold_lease_and_siblings_keep_running_across_all_paths` | Behaviour #8; parametrized across EVERY path (`normal_return`, `body_raises`, `outer_cancelled`, `renew_lease_not_active`, `renew_lease_not_yours`, `renew_retries_exhausted`, `renew_not_ready_fatal`, `renew_client_closed_fatal`, `renew_sleep_raises_fatal`, `release_fails`, `release_timeout`, `startup_aborted`); keeps a live sibling task ticking in the same `task_group`, snapshots `anyio.get_running_tasks()` task IDs before/during/after `hold_lease`, asserts exact task set restored immediately after `async with` exits (while `tg` stays open), `fake_sleep.active == 0`, zero further renew calls, and the sibling task continues ticking and finishes cleanly |

#### 7. Static structured-concurrency rule (`tests/test_structured_concurrency.py`)

- Add `find_disallowed_create_task_group_calls(...)` plus tests:
  - `test_no_create_task_group_in_library_and_only_in_async_with_elsewhere`: verifies `src/pachinko_client/` never calls `anyio.create_task_group` (no hidden task groups) and every `create_task_group()` call in `tests/` and `scripts/` appears directly as an `ast.AsyncWith` `withitem`'s `context_expr`.
  - `test_create_task_group_ast_scan_positive_controls`: parametrized positive controls proving direct, dotted, and aliased `create_task_group` calls in `src/` and bare `tg = anyio.create_task_group()` outside `async with` in tests are caught.

### Inline snapshots (decision 0020)

- Representative error tests in `tests/test_hold_lease.py` place `snapshot(error_view(err))` from [`tests/snapshot_views.py`](../../../tests/snapshot_views.py) beside ordinary assertions (never in place of them): `LeaseLostError` (`LeaseNotActiveError`, `LeaseNotYoursError`, exhausted `TransportTimeoutError` including attempt timeout, `NotReadyError`, `ClientClosedError`, foreign `Exception`), `LeaseReleaseError` (`LeaseNotActiveError`, `TransportError`, `timed_out=True`), `InvalidArgumentError` (`LeaseHoldPolicy` and `hold_lease.__aenter__`), and `ClientClosedError` (unentered/closed entry).
- Snapshot contents are never hand-written. In Phase 2, populate via `uv run --frozen pytest --inline-snapshot=create,fix tests/test_hold_lease.py` then verify via `uv run --frozen pytest --inline-snapshot=disable tests/test_hold_lease.py` (or `MANAGER TO RUN` `just snapshots` if offline `uv` cannot run).
- Left out of snapshots: normal happy-path multi-renew tests, timing/cancellation/sibling-task tests, `add_note` tests (asserted directly on `exc.__notes__`, which `error_view` does not render), and any OS- or Python-version-varying text. The root `--help` snapshots in `tests/test_cli.py` stay untouched.

### Fail-then-pass evidence plan (`MANAGER TO RUN` in Phase 2)

Both mutations are guaranteed killable against `tests/test_hold_lease.py`:

1. **Unshielded exit release mutation:** changing `with anyio.CancelScope(shield=True):` to `with anyio.CancelScope(shield=False):` around `__aexit__`'s cleanup block in `src/pachinko_client/_hold_lease.py` causes `test_outer_cancellation_runs_shielded_release_and_propagates` to fail on both backends, because its `respx2` release `side_effect` awaits an `anyio.Event` checkpoint (so an unshielded release is cancelled immediately instead of completing and populating `held.release_result`).
2. **Swallowed renew error mutation:** removing `raise renew_error from renew_error.cause` (or swallowing the failure in `_renew_loop`) in `src/pachinko_client/_hold_lease.py` causes `test_renew_lease_not_active_cancels_body_skips_release_and_raises_lease_lost` (and all other fatal-renew tests) to fail on both backends.

### Order of red-green steps (Phase 2, after `design` review clears)

1. **Surface, types, errors, and basic helper (red -> green):**
   - Update `tests/test_api.py` (`EXPECTED_PUBLIC_ALL`) and write surface/type/validation/call-vs-`__aenter__` tests plus the two fail-then-pass tests (`test_outer_cancellation_runs_shielded_release_and_propagates` and `test_renew_lease_not_active_cancels_body_skips_release_and_raises_lease_lost`) in `tests/test_hold_lease.py` (red).
   - Implement `LeaseLostError` and `LeaseReleaseError` in `src/pachinko_client/_errors.py`, `LeaseHoldPolicy`, `DEFAULT_LEASE_HOLD_POLICY`, `HeldLease`, and `_HoldLeaseContextManager`/`hold_lease` in `src/pachinko_client/_hold_lease.py`, thin `PachinkoClient.hold_lease` + updated `pull` docstring in `src/pachinko_client/_client.py`, and re-exports in `src/pachinko_client/__init__.py` (green).
   - Commit and push as soon as the two fail-then-pass tests are green (`PUSHED <sha>`) so the manager can run the mutations early if desired.
2. **Full behavioural, precedence, recovery, and concurrency suite (red -> green -> refactor):**
   - Add all remaining tests in `tests/test_hold_lease.py` (startup abort, delayed shield, attempt timeout vs `renew_scope` cancel, retries & exhaustion, `ClientClosedError` & raising sleep, body-calls-release both outcomes, all 8 precedence rows including every `add_note` and `checkpoint_if_cancelled` row, lost-batch recovery runnable test, task-cleanup & sibling-isolation across all paths) and the static `create_task_group` rule + positive controls in `tests/test_structured_concurrency.py`.
   - Update `scripts/wheel_smoke.py` (`EXPECTED_PUBLIC_ALL`, `REQUIRED_PACKAGE_FILES`, `REQUIRED_SDIST_FILES`), `README.md`, and `AGENTS.md`.
   - Populate/verify inline snapshots (or leave `MANAGER TO RUN`), run all available checks (`pytest`, `mypy`, `ruff`), draft `## Hand-back` (with `MANAGER TO RUN` for `just check`, `just spec-gate`, `just boundaries`, fail-then-pass quotes, and reviews), commit, push, and report `READY FOR REVIEW <sha>`.
