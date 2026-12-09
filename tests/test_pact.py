# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Pact consumer contract harness tests."""

import json
from http import HTTPStatus
from pathlib import Path

import httpx2
import pytest
from pact.error import MismatchesError

from git_helpers import run_git
from pact_harness import PactHarness, managed_pact_harness

REPO_ROOT = Path(__file__).resolve().parent.parent
PACTS_DIR = REPO_ROOT / "pacts"
EXPECTED_PACT_FILE = "pachinko-client-pachinko.json"


async def test_pact_healthz_contract(pact_server: PactHarness) -> None:
    """Pact mock server verifies GET /healthz on both anyio backends."""
    assert pact_server.pact.consumer == "pachinko-client"
    assert pact_server.pact.provider == "pachinko"
    (
        pact_server.pact.upon_receiving("a health check request")
        .with_request("GET", "/healthz")
        .will_respond_with(HTTPStatus.OK)
        .with_body("ok", content_type="text/plain")
    )
    base_url = pact_server.start()

    async with httpx2.AsyncClient(base_url=str(base_url)) as client:
        response = await client.get("/healthz")

    assert response.status_code == HTTPStatus.OK
    assert response.text == "ok"


async def test_pact_writes_contract_to_configured_directory(tmp_path: Path) -> None:
    """A matched interaction writes a V4 contract with expected consumer and provider."""
    with managed_pact_harness(tmp_path) as harness:
        (
            harness.pact.upon_receiving("a health check request")
            .with_request("GET", "/healthz")
            .will_respond_with(HTTPStatus.OK)
            .with_body("ok", content_type="text/plain")
        )
        base_url = harness.start()
        async with httpx2.AsyncClient(base_url=str(base_url)) as client:
            response = await client.get("/healthz")
        assert response.status_code == HTTPStatus.OK
        assert response.text == "ok"

    pact_file = tmp_path / EXPECTED_PACT_FILE
    assert pact_file.is_file()
    document = json.loads(pact_file.read_text(encoding="utf-8"))
    assert document["consumer"] == {"name": "pachinko-client"}
    assert document["provider"] == {"name": "pachinko"}
    assert document["metadata"]["pactSpecification"]["version"] == "4.0"
    assert [item["description"] for item in document["interactions"]] == ["a health check request"]


async def _run_mismatched_healthz(output_dir: Path) -> None:
    with managed_pact_harness(output_dir) as harness:
        (
            harness.pact.upon_receiving("a health check request")
            .with_request("GET", "/healthz")
            .will_respond_with(HTTPStatus.OK)
            .with_body("ok", content_type="text/plain")
        )
        base_url = harness.start()
        async with httpx2.AsyncClient(base_url=str(base_url)) as client:
            response = await client.get("/wrong-path")
        assert response.status_code != HTTPStatus.OK


async def test_pact_mismatch_raises_and_skips_writing_contract(tmp_path: Path) -> None:
    """An unmatched request fails mock server verification and writes no pact file."""
    with pytest.raises(MismatchesError):
        await _run_mismatched_healthz(tmp_path)

    assert not (tmp_path / EXPECTED_PACT_FILE).exists()


def test_pacts_output_directory_is_gitignored() -> None:
    """Generated pact contracts write into a gitignored folder."""
    result = run_git(REPO_ROOT, "check-ignore", "-q", str(PACTS_DIR), check_ok=False)
    assert result.returncode == 0
