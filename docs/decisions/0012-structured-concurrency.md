# 0012: Structured concurrency

## Status

Accepted

## Context

Mixing `asyncio` and `trio` directly, spawning detached background tasks, or managing ad-hoc event loops creates resource leaks, swallowed exceptions, and backend-specific bugs. As a pure-Python `anyio` client library, `pachinko-client` must behave identically on both `asyncio` and `trio` without owning or leaking an event loop.

## Decision

- Every concurrent task lives inside an `anyio` task group (`anyio.create_task_group()`) owned by the caller.
- Nothing spawns detached tasks or runs its own event loop; only the CLI entry point (`src/pachinko_client/cli.py`) may call `anyio.run`.
- Cancellation and timeouts use `anyio` cancel scopes (`anyio.CancelScope`, `anyio.fail_after`, `anyio.move_on_after`).
- Ruff's `ASYNC` rule family stays enabled through `select = ["ALL"]` with none ignored.
- `trio` is a development-only dependency (never imported in code), allowing the `anyio` pytest plugin (`anyio_mode = auto`) to execute every async test on both `asyncio` and `trio` through its single shared `anyio_backend` fixture.
- Suite-level enforcement (`tests/conftest.py`) verifies inside each running coroutine via `anyio.lowlevel.current_token()` which backend actually executed, failing the test session if any test or `conftest.py` overrides or locally parametrizes `anyio_backend` (or its companion fixtures), or if any async test fails to execute on both `asyncio` and `trio`.
- An AST test fails if `anyio.run` (including dotted `anyio.*` bindings and aliased imports) is called anywhere outside `src/pachinko_client/cli.py`. `pytest.ini` (`filterwarnings = error`) fails the suite on dropped un-awaited coroutines during tests, and `pytest_sessionfinish` inspects retained `CORO_CREATED` coroutines and runs `gc.collect()` so module-retained un-awaited coroutines also fail the session.

## Consequences

- Library code stays backend-agnostic and composable inside any caller's `anyio` task group or cancel scope.
- Tests cannot silently skip `trio` or `asyncio`, nor hide leaked un-awaited coroutines.
