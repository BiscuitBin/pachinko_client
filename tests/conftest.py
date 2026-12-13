# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Shared pytest fixtures for HTTP harnesses and structured-concurrency enforcement."""

import functools
import gc
import inspect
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

from pact_harness import PactHarness, managed_pact_harness

REPO_ROOT = Path(__file__).resolve().parent.parent
PACTS_DIR = REPO_ROOT / "pacts"
_CALL_PASSED_KEY: pytest.StashKey[bool] = pytest.StashKey()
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

AsyncFuncKey = tuple[str, str]
ParamRowKey = tuple[str, ...]


@dataclass
class _BackendAuditState:
    """Per-session record of expected async items, executed backends, and policy violations."""

    retained_items: list[pytest.Item] = field(default_factory=list)
    items_expected: dict[int, tuple[str, str]] = field(default_factory=dict)
    items_executed: dict[int, str] = field(default_factory=dict)
    func_backend_idlists: dict[AsyncFuncKey, dict[str, Counter[ParamRowKey]]] = field(
        default_factory=dict
    )
    errors: list[str] = field(default_factory=list)


_AUDIT_KEY: pytest.StashKey[_BackendAuditState] = pytest.StashKey()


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


def _extract_idlist(callspec: object, backend: str) -> ParamRowKey | None:
    """Return the full `tuple(callspec._idlist)` if it is a `list[str]` containing `backend`."""
    raw_idlist = getattr(callspec, "_idlist", None)
    if (
        not isinstance(raw_idlist, list)
        or not all(isinstance(part, str) for part in raw_idlist)
        or backend not in raw_idlist
    ):
        return None
    return tuple(raw_idlist)


def _compare_backend_idlists(
    asyncio_idlists: Counter[ParamRowKey],
    trio_idlists: Counter[ParamRowKey],
    label: str,
) -> str | None:
    """Find the unique backend id position across both backends and compare remaining rows.

    A valid suite always has exactly one position where every item's id equals its own backend,
    because a second such position would mean another parameter always equals the backend, which
    is itself a skew.
    """
    lengths = {len(ids) for ids in asyncio_idlists} | {len(ids) for ids in trio_idlists}
    if len(lengths) != 1:
        return (
            f"async test {label}: backend id position cannot be determined "
            "so rows cannot be compared (inconsistent id lengths)"
        )
    width = next(iter(lengths))
    positions = [
        idx
        for idx in range(width)
        if all(ids[idx] == "asyncio" for ids in asyncio_idlists)
        and all(ids[idx] == "trio" for ids in trio_idlists)
    ]
    if len(positions) != 1:
        return (
            f"async test {label}: backend id position cannot be determined "
            f"so rows cannot be compared (candidate positions={positions})"
        )
    pos = positions[0]
    asyncio_rows: Counter[ParamRowKey] = Counter()
    for ids, count in asyncio_idlists.items():
        asyncio_rows[ids[:pos] + ids[pos + 1 :]] += count
    trio_rows: Counter[ParamRowKey] = Counter()
    for ids, count in trio_idlists.items():
        trio_rows[ids[:pos] + ids[pos + 1 :]] += count
    if asyncio_rows != trio_rows:
        return f"async test {label} has mismatched backend rows between asyncio and trio"
    return None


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
    idlist = _extract_idlist(callspec, backend)
    if idlist is None:
        state.errors.append(
            f"{item.nodeid}: async test callspec._idlist is missing or lacks backend {backend!r}"
        )
        return
    item_id = id(item)
    if item_id not in state.items_expected:
        state.retained_items.append(item)
        state.items_expected[item_id] = (item.nodeid, backend)
        parent_id = item.parent.nodeid if item.parent is not None else ""
        by_backend = state.func_backend_idlists.setdefault((parent_id, item.originalname), {})
        by_backend.setdefault(backend, Counter())[idlist] += 1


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
    """Record call outcome for Pact publishing and executed backend for async tests."""
    report = yield
    if call.when == "call":
        item.stash[_CALL_PASSED_KEY] = report.passed and not hasattr(report, "wasxfail")
        if _is_async_test_item(item) and not report.skipped:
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
        for (parent_id, orig_name), by_backend in state.func_backend_idlists.items():
            asyncio_idlists = by_backend.get("asyncio", Counter())
            trio_idlists = by_backend.get("trio", Counter())
            asyncio_count = sum(asyncio_idlists.values())
            trio_count = sum(trio_idlists.values())
            label = f"{parent_id}::{orig_name}"
            if asyncio_count == 0 or trio_count == 0 or asyncio_count != trio_count:
                errors.append(
                    f"async test {label} has unbalanced backend counts "
                    f"(asyncio={asyncio_count}, trio={trio_count})"
                )
            else:
                row_error = _compare_backend_idlists(asyncio_idlists, trio_idlists, label)
                if row_error is not None:
                    errors.append(row_error)
        _collect_leaked_coroutines(errors)

    if errors:
        sys.stderr.write("\nStructured concurrency check failed:\n")
        for line in dict.fromkeys(errors):
            sys.stderr.write(f"  - {line}\n")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(scope="session")
def pacts_dir() -> Path:
    """Prepare the gitignored pacts directory once per test session."""
    PACTS_DIR.mkdir(parents=True, exist_ok=True)
    for stale_file in PACTS_DIR.glob("*.json"):
        stale_file.unlink()
    return PACTS_DIR


@pytest.fixture
def pact_server(pacts_dir: Path, request: pytest.FixtureRequest) -> Iterator[PactHarness]:
    """Provide a per-test Pact contract harness that manages the mock server."""
    with managed_pact_harness(
        pacts_dir,
        should_publish=lambda: request.node.stash.get(_CALL_PASSED_KEY, False),
    ) as harness:
        yield harness


@pytest.fixture
def respx2_router() -> Iterator[respx2.MockRouter]:
    """Provide an isolated respx2 router asserting every route is called and matched."""
    with respx2.MockRouter(assert_all_called=True, assert_all_mocked=True) as router:
        yield router
