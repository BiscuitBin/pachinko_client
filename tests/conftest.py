# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Shared pytest fixtures for the service, HTTP fakes, and structured-concurrency enforcement."""

import functools
import gc
import inspect
import os
import subprocess
import sys
import warnings
from collections import Counter
from collections.abc import Awaitable, Callable, Generator, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import anyio.lowlevel
import pytest
import respx2

os.environ["PACT_DO_NOT_TRACK"] = "true"

_ACTUAL_BACKEND_KEY: pytest.StashKey[str] = pytest.StashKey()

EXPECTED_BACKENDS: frozenset[str] = frozenset({"asyncio", "trio"})
PROTECTED_FIXTURE_NAMES: frozenset[str] = frozenset(
    {"anyio_backend", "anyio_backend_name", "anyio_backend_options"}
)
ANYIO_PLUGIN_MODULE = "anyio.pytest_plugin"
_BACKEND_CLASS_NAMES: dict[str, str] = {
    "AsyncIOBackend": "asyncio",
    "TrioBackend": "trio",
}

INSTALLED_SERVICE = Path(__file__).resolve().parent.parent / ".tools" / "bin" / "pachinko"

AsyncFuncKey = tuple[str, str, int]
ParamRowKey = tuple[tuple[str, int], ...]


@dataclass
class _BackendAuditState:
    """Per-session record of expected async items, executed backends, and policy violations."""

    retained_items: list[pytest.Item] = field(default_factory=list)
    items_expected: dict[int, tuple[str, str]] = field(default_factory=dict)
    items_executed: dict[int, str] = field(default_factory=dict)
    func_backend_rows: dict[AsyncFuncKey, dict[str, Counter[ParamRowKey]]] = field(
        default_factory=dict
    )
    errors: list[str] = field(default_factory=list)


_AUDIT_KEY: pytest.StashKey[_BackendAuditState] = pytest.StashKey()
_GENERATED_ROWS_KEY: pytest.StashKey[dict[int, tuple[object, int, ParamRowKey]]] = (
    pytest.StashKey()
)


def _state(session: pytest.Session) -> _BackendAuditState:
    if _AUDIT_KEY not in session.config.stash:
        session.config.stash[_AUDIT_KEY] = _BackendAuditState()
    return session.config.stash[_AUDIT_KEY]


def _running_anyio_backend() -> str:
    backend_cls = anyio.lowlevel.current_token().backend_class
    return _BACKEND_CLASS_NAMES.get(backend_cls.__name__, backend_cls.__name__)


def _parse_argnames(raw_argnames: object) -> list[str]:
    if isinstance(raw_argnames, str):
        return [part.strip() for part in raw_argnames.split(",") if part.strip()]
    if isinstance(raw_argnames, Iterable):
        return [str(part).strip() for part in raw_argnames]
    return []


def _is_async_test_item(item: pytest.Item) -> bool:
    if not isinstance(item, pytest.Function):
        return False
    target = inspect.unwrap(item.obj)
    return inspect.iscoroutinefunction(target)


def _check_namespace_for_overrides(obj: object, label: str, errors: list[str]) -> None:
    module_name = getattr(obj, "__name__", None)
    if isinstance(module_name, str) and (
        module_name == ANYIO_PLUGIN_MODULE
        or module_name.startswith(("_pytest.", "pytest", "pluggy"))
    ):
        return
    try:
        namespace = vars(obj)
    except TypeError:
        return
    for attr_name, attr_val in namespace.items():
        if attr_name in PROTECTED_FIXTURE_NAMES:
            errors.append(f"anyio_backend override detected on {label}: {attr_name}")
            continue
        if type(attr_val).__name__ == "FixtureFunctionDefinition":
            fixture_name = getattr(attr_val, "name", None)
            if isinstance(fixture_name, str) and fixture_name in PROTECTED_FIXTURE_NAMES:
                errors.append(
                    f"anyio_backend override detected on {label}: "
                    f"fixture {attr_name} registered as {fixture_name}"
                )


def _extract_generation_row(callspec: object) -> ParamRowKey | None:
    """Return sorted `(argname, index)` pairs from `callspec.indices` excluding `anyio_backend`."""
    raw_indices = getattr(callspec, "indices", None)
    if not isinstance(raw_indices, dict):
        return None
    pairs: list[tuple[str, int]] = []
    for name, index in raw_indices.items():
        if not isinstance(name, str) or isinstance(index, bool) or not isinstance(index, int):
            return None
        if name != "anyio_backend":
            pairs.append((name, index))
    pairs.sort()
    return tuple(pairs)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_generate_tests(metafunc: pytest.Metafunc) -> Generator[None, object, object]:
    """Snapshot each CallSpec's per-parameter row indices before pytest recomputes them.

    During `pytest_generate_tests`, `Metafunc.parametrize` populates `callspec.indices` with the
    true row index for every parameter name. Only after `pytest_generate_tests` returns does
    pytest's `_recompute_direct_params_indices` overwrite direct parameter indices with the
    overall call position. Each generation is tagged with its own generation id so duplicate
    collections of a function are balanced on their own. Retaining `(callspec, generation, row)`
    keeps `callspec` alive so its `id` cannot be reused before `_inspect_item`.
    """
    result = yield
    generated = metafunc.config.stash.setdefault(_GENERATED_ROWS_KEY, {})
    generation = len(generated)
    for callspec in getattr(metafunc, "_calls", ()):
        row = _extract_generation_row(callspec)
        if row is not None:
            generated[id(callspec)] = (callspec, generation, row)
    return result


def _inspect_item(item: pytest.Item, state: _BackendAuditState) -> None:
    for marker in item.iter_markers(name="parametrize"):
        raw = marker.args[0] if marker.args else marker.kwargs.get("argnames")
        bad = [name for name in _parse_argnames(raw) if name in PROTECTED_FIXTURE_NAMES]
        if bad:
            state.errors.append(
                f"{item.nodeid}: local parametrize of {', '.join(bad)} is forbidden"
            )

    if not _is_async_test_item(item):
        return

    assert isinstance(item, pytest.Function)
    callspec = getattr(item, "callspec", None)
    backend = callspec.params.get("anyio_backend") if callspec is not None else None
    if callspec is None or not isinstance(backend, str) or backend not in EXPECTED_BACKENDS:
        state.errors.append(
            f"{item.nodeid}: async test did not bind shared anyio_backend ({backend!r})"
        )
        return
    generated = item.session.config.stash.get(_GENERATED_ROWS_KEY, {})
    recorded = generated.get(id(callspec))
    if recorded is None or recorded[0] is not callspec:
        state.errors.append(
            f"{item.nodeid}: async test has no parameter rows recorded at generation"
        )
        return
    _, generation, row = recorded
    item_id = id(item)
    if item_id not in state.items_expected:
        state.retained_items.append(item)
        state.items_expected[item_id] = (item.nodeid, backend)
        parent_id = item.parent.nodeid if item.parent is not None else ""
        by_backend = state.func_backend_rows.setdefault(
            (parent_id, item.originalname, generation), {}
        )
        by_backend.setdefault(backend, Counter())[row] += 1


def _collect_leaked_coroutines(errors: list[str]) -> None:
    """Detect un-awaited coroutines still alive or finalized at session end."""
    for obj in gc.get_objects():
        if inspect.iscoroutine(obj) and inspect.getcoroutinestate(obj) == inspect.CORO_CREATED:
            qualname = getattr(obj, "__qualname__", repr(obj))
            code = obj.cr_code
            errors.append(
                f"un-awaited coroutine {qualname!r} retained until session finish "
                f"({code.co_filename}:{code.co_firstlineno})"
            )

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        gc.collect()
    for warning in caught:
        text = str(warning.message)
        if "was never awaited" in text:
            errors.append(f"un-awaited coroutine finalized at session finish: {text}")


@pytest.hookimpl(trylast=True)
def pytest_collection_finish(session: pytest.Session) -> None:
    """Check collected items and loaded plugins for backend overrides or local parametrization."""
    state = _state(session)
    seen_ids: set[int] = set()
    for plugin in session.config.pluginmanager.get_plugins():
        if id(plugin) not in seen_ids:
            seen_ids.add(id(plugin))
            _check_namespace_for_overrides(plugin, f"plugin {plugin!r}", state.errors)

    for item in session.items:
        for attr in ("module", "cls"):
            owner = getattr(item, attr, None)
            if owner is not None and id(owner) not in seen_ids:
                seen_ids.add(id(owner))
                _check_namespace_for_overrides(owner, str(owner), state.errors)
        _inspect_item(item, state)


def pytest_deselected(items: Sequence[pytest.Item]) -> None:
    """Track deselected async items so filtering out one backend still fails the suite."""
    if not items:
        return
    state = _state(items[0].session)
    for item in items:
        _inspect_item(item, state)


def pytest_fixture_setup(
    fixturedef: pytest.FixtureDef[object],
    request: pytest.FixtureRequest,
) -> None:
    """Ensure `anyio_backend` and its companion fixtures come only from `anyio.pytest_plugin`."""
    if fixturedef.argname not in PROTECTED_FIXTURE_NAMES:
        return
    if fixturedef.func.__module__ != ANYIO_PLUGIN_MODULE:
        state = _state(request.session)
        state.errors.append(
            f"{request.node.nodeid}: fixture {fixturedef.argname} was overridden by "
            f"{fixturedef.func.__module__}"
        )


@pytest.hookimpl(wrapper=True)
def pytest_pyfunc_call(pyfuncitem: pytest.Function) -> Generator[None, object, object]:
    """Record the actual anyio backend inside the running coroutine before delegating."""
    if not _is_async_test_item(pyfuncitem):
        return (yield)

    orig_obj = cast("Callable[..., Awaitable[object]]", pyfuncitem.obj)

    @functools.wraps(orig_obj)
    async def _audited_coro(*args: object, **kwargs: object) -> object:
        actual_backend = _running_anyio_backend()
        pyfuncitem.stash[_ACTUAL_BACKEND_KEY] = actual_backend
        callspec = getattr(pyfuncitem, "callspec", None)
        expected_label = callspec.params.get("anyio_backend") if callspec is not None else None
        if isinstance(expected_label, str) and actual_backend != expected_label:
            _state(pyfuncitem.session).errors.append(
                f"{pyfuncitem.nodeid}: pytest labelled backend {expected_label!r} "
                f"but coroutine ran on {actual_backend!r}"
            )
        return await orig_obj(*args, **kwargs)

    pyfuncitem.obj = _audited_coro
    try:
        return (yield)
    finally:
        pyfuncitem.obj = orig_obj


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item,
    call: pytest.CallInfo[None],
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Record the backend each async test really ran on."""
    report = yield
    if call.when == "call" and _is_async_test_item(item) and not report.skipped:
        actual_backend = item.stash.get(_ACTUAL_BACKEND_KEY, None)
        if actual_backend is not None:
            _state(item.session).items_executed[id(item)] = actual_backend
    return report


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Fail the session on overrides, missed backends, or retained un-awaited coroutines."""
    del exitstatus
    state = _state(session)
    errors = list(dict.fromkeys(state.errors))

    if not session.shouldstop and not session.config.option.collectonly:
        for item_id, (nodeid, expected_backend) in state.items_expected.items():
            actual_backend = state.items_executed.get(item_id)
            if actual_backend != expected_backend:
                errors.append(
                    f"async test {nodeid} did not execute on expected backend "
                    f"{expected_backend!r} (ran={actual_backend!r})"
                )
        for (parent_id, orig_name, _generation), by_backend in state.func_backend_rows.items():
            asyncio_rows = by_backend.get("asyncio", Counter())
            trio_rows = by_backend.get("trio", Counter())
            asyncio_count = sum(asyncio_rows.values())
            trio_count = sum(trio_rows.values())
            label = f"{parent_id}::{orig_name}"
            if asyncio_count == 0 or trio_count == 0 or asyncio_count != trio_count:
                errors.append(
                    f"async test {label} has unbalanced backend counts "
                    f"(asyncio={asyncio_count}, trio={trio_count})"
                )
            elif asyncio_rows != trio_rows:
                errors.append(
                    f"async test {label} has mismatched backend rows between asyncio and trio"
                )
        _collect_leaked_coroutines(errors)

    if errors:
        sys.stderr.write("\nStructured concurrency check failed:\n")
        for line in dict.fromkeys(errors):
            sys.stderr.write(f"  - {line}\n")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture
def respx2_router() -> Iterator[respx2.MockRouter]:
    """Provide an isolated respx2 router asserting every route is called and matched."""
    with respx2.MockRouter(assert_all_called=True, assert_all_mocked=True) as router:
        yield router


def service_binary() -> str:
    """Return the `pachinko` binary to test against, and fail the test when there is none."""
    binary = Path(os.environ.get("PACHINKO_BIN") or INSTALLED_SERVICE)
    if not os.access(binary, os.X_OK) or binary.is_dir():
        pytest.fail(
            f"no pachinko binary at {binary}: run `just install-service`, or set PACHINKO_BIN"
        )
    return str(binary)


@pytest.fixture
def start_service() -> Iterator[Callable[..., str]]:
    """Return a function that starts a real, empty service with the given flags.

    It answers the service's base URL. Every service started is stopped when the test ends.
    """
    services: list[subprocess.Popen[str]] = []

    def start(*flags: str) -> str:
        command = [service_binary(), "serve", "--listen", "127.0.0.1:0", *flags]
        service = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
        services.append(service)
        assert service.stdout is not None
        line = service.stdout.readline()
        assert line.startswith("listening on "), f"{command} did not start: {line!r}"
        return f"http://{line.removeprefix('listening on ').strip()}"

    try:
        yield start
    finally:
        for service in services:
            service.kill()
            service.communicate()


@pytest.fixture
def service_url(start_service: Callable[..., str]) -> str:
    """Start a service with its default settings and return its base URL."""
    return start_service()
