# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""respx2 HTTP transport faking harness tests."""

import importlib.metadata
import importlib.util
from http import HTTPStatus

import pytest
import respx2
from respx2.models import AllMockedAssertionError

from pachinko_client import HealthStatus, PachinkoClient

EXPECTED_CALL_COUNT = 1


async def test_respx2_routes_healthz_and_records_call(respx2_router: respx2.MockRouter) -> None:
    """respx2 intercepts PachinkoClient requests on both anyio backends and records route calls."""
    route = respx2_router.get("http://pachinko.invalid/healthz").respond(
        HTTPStatus.OK,
        content=b"ok",
    )

    async with PachinkoClient("http://pachinko.invalid") as client:
        status = await client.healthz()

    assert status == HealthStatus(ok=True)
    assert route.called
    assert route.call_count == EXPECTED_CALL_COUNT


async def test_respx2_unmatched_request_fails_without_network(
    respx2_router: respx2.MockRouter,
) -> None:
    """An unmatched request raises AllMockedAssertionError instead of hitting the network."""
    async with PachinkoClient("http://pachinko.invalid") as client:
        with pytest.raises(AllMockedAssertionError):
            await client.healthz()

    assert respx2_router.calls.call_count == 0


def test_httpx_package_is_not_installed() -> None:
    """Upstream httpx is absent so only httpx2 and respx2 exist."""
    assert importlib.util.find_spec("httpx") is None
    with pytest.raises(importlib.metadata.PackageNotFoundError):
        importlib.metadata.distribution("httpx")
