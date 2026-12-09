# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Shared pytest fixtures for HTTP contract and transport faking tests."""

from collections.abc import Generator, Iterator
from pathlib import Path

import pytest
import respx2

from pact_harness import PactHarness, managed_pact_harness

REPO_ROOT = Path(__file__).resolve().parent.parent
PACTS_DIR = REPO_ROOT / "pacts"
_CALL_PASSED_KEY: pytest.StashKey[bool] = pytest.StashKey()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item,
    call: pytest.CallInfo[None],
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Record whether the test call phase passed so failed tests never write pacts."""
    report = yield
    if call.when == "call":
        item.stash[_CALL_PASSED_KEY] = report.passed and not hasattr(report, "wasxfail")
    return report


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
