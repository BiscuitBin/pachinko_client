# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Shared pytest fixtures for HTTP harnesses and structured-concurrency enforcement."""

import inspect
import sys
from collections.abc import Generator, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import respx2

from pact_harness import PactHarness, managed_pact_harness

REPO_ROOT = Path(__file__).resolve().parent.parent
PACTS_DIR = REPO_ROOT / "pacts"
_CALL_PASSED_KEY: pytest.StashKey[bool] = pytest.StashKey()

EXPECTED_BACKENDS: frozenset[str] = frozenset({"asyncio", "trio"})
PROTECTED_FIXTURE_NAMES: frozenset[str] = frozenset(
    {"anyio_backend", "anyio_backend_name", "anyio_backend_options"}
)
ANYIO_PLUGIN_MODULE = "anyio.pytest_plugin"

LogicalTestKey = tuple[str, str, tuple[tuple[str, int], ...]]


@dataclass
class _BackendAuditState:
    """Per-session record of expected async tests, ran backends, and policy violations."""

    expected: dict[LogicalTestKey, str] = field(default_factory=dict)
    executed: dict[LogicalTestKey, set[str]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


_AUDIT_KEY: pytest.StashKey[_BackendAuditState] = pytest.StashKey()


def _state(session: pytest.Session) -> _BackendAuditState:
    if _AUDIT_KEY not in session.config.stash:
        session.config.stash[_AUDIT_KEY] = _BackendAuditState()
    return session.config.stash[_AUDIT_KEY]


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


def _logical_key(item: pytest.Function) -> LogicalTestKey | None:
    callspec = getattr(item, "callspec", None)
    if callspec is None:
        return None
    indices = tuple(
        sorted(
            (name, idx)
            for name, idx in callspec.indices.items()
            if name not in PROTECTED_FIXTURE_NAMES
        )
    )
    parent_id = item.parent.nodeid if item.parent is not None else ""
    return (parent_id, item.originalname, indices)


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
    key = _logical_key(item)
    callspec = getattr(item, "callspec", None)
    backend = callspec.params.get("anyio_backend") if callspec is not None else None
    if key is None or not isinstance(backend, str) or backend not in EXPECTED_BACKENDS:
        state.errors.append(
            f"{item.nodeid}: async test did not bind shared anyio_backend ({backend!r})"
        )
        return
    state.expected.setdefault(key, f"{key[0]}::{key[1]}")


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
def pytest_runtest_makereport(
    item: pytest.Item,
    call: pytest.CallInfo[None],
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Record call outcome for Pact publishing and executed backend for async tests."""
    report = yield
    if call.when == "call":
        item.stash[_CALL_PASSED_KEY] = report.passed and not hasattr(report, "wasxfail")
        if _is_async_test_item(item) and not report.skipped:
            assert isinstance(item, pytest.Function)
            key = _logical_key(item)
            callspec = getattr(item, "callspec", None)
            backend = callspec.params.get("anyio_backend") if callspec is not None else None
            if key is not None and isinstance(backend, str):
                _state(item.session).executed.setdefault(key, set()).add(backend)
    return report


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Fail the session if any override occurred or an async test missed a backend."""
    del exitstatus
    state = _state(session)
    errors = list(dict.fromkeys(state.errors))

    if not session.shouldstop and not session.config.option.collectonly:
        for key, label in state.expected.items():
            ran = state.executed.get(key, set())
            missing = sorted(EXPECTED_BACKENDS - ran)
            if missing:
                errors.append(
                    f"async test {label} did not execute on all backends "
                    f"(ran={sorted(ran)}, missing={missing})"
                )

    if errors:
        sys.stderr.write("\nStructured concurrency backend check failed:\n")
        for line in errors:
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
