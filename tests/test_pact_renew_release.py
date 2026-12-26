# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Pact consumer contract tests for `renew` and `release` through `PachinkoClient`."""

from http import HTTPStatus

import pytest
from pact import match

from pachinko_client import (
    LeaseId,
    LeaseNotActiveError,
    LeaseNotYoursError,
    PachinkoClient,
    PocketFate,
    ReleaseResult,
    RenewResult,
)
from pact_harness import PactHarness

VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"
EXPIRES_AT = 1_700_000_000_000


async def test_pact_renew_returns_expires_at(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/renew` answering `expires_at`."""
    (
        pact_server.pact.upon_receiving("a renew request for an active lease")
        .given(f"consumer-1 holds active lease {VALID_UUIDV7}")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/renew")
        .with_body({"consumer_id": "consumer-1"}, content_type="application/json")
        .will_respond_with(HTTPStatus.OK)
        .with_body({"expires_at": match.int(EXPIRES_AT)}, content_type="application/json")
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        result = await client.renew(VALID_UUIDV7, "consumer-1")

    assert result == RenewResult(expires_at=EXPIRES_AT)


async def test_pact_release_returns_queued_and_lease_id(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/release` answering `queued` and `lease_id`."""
    (
        pact_server.pact.upon_receiving("a release request whose pocket stays queued")
        .given(f"consumer-1 holds active lease {VALID_UUIDV7} with an unsettled held record")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/release")
        .with_body({"consumer_id": "consumer-1"}, content_type="application/json")
        .will_respond_with(HTTPStatus.OK)
        .with_body(
            {"pocket": "queued", "lease_id": VALID_UUIDV7},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        result = await client.release(VALID_UUIDV7, "consumer-1")

    assert result == ReleaseResult(pocket=PocketFate.QUEUED, lease_id=LeaseId(VALID_UUIDV7))


async def test_pact_release_returns_idle_and_lease_id(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/release` answering `idle` and `lease_id`."""
    (
        pact_server.pact.upon_receiving("a release request whose pocket becomes idle")
        .given(
            f"consumer-1 holds active lease {VALID_UUIDV7} where every held record is acked "
            "and the pocket has no queued or deferred records"
        )
        .with_request("POST", f"/leases/{VALID_UUIDV7}/release")
        .with_body({"consumer_id": "consumer-1"}, content_type="application/json")
        .will_respond_with(HTTPStatus.OK)
        .with_body(
            {"pocket": "idle", "lease_id": VALID_UUIDV7},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        result = await client.release(VALID_UUIDV7, "consumer-1")

    assert result == ReleaseResult(pocket=PocketFate.IDLE, lease_id=LeaseId(VALID_UUIDV7))


async def test_pact_renew_lease_not_active_refusal(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/renew` 409 `lease_not_active` refusal."""
    example_message = "lease is not active"
    (
        pact_server.pact.upon_receiving("a renew request for an inactive lease")
        .given(f"lease {VALID_UUIDV7} is not active")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/renew")
        .with_body({"consumer_id": "consumer-1"}, content_type="application/json")
        .will_respond_with(HTTPStatus.CONFLICT)
        .with_body(
            {"error": "lease_not_active", "message": match.type(example_message)},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        with pytest.raises(LeaseNotActiveError) as exc_info:
            await client.renew(VALID_UUIDV7, "consumer-1")

    assert exc_info.value.status_code == HTTPStatus.CONFLICT
    assert exc_info.value.code == "lease_not_active"
    assert exc_info.value.message == example_message


async def test_pact_renew_lease_not_yours_refusal(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/renew` 403 `lease_not_yours` refusal."""
    example_message = "lease belongs to another consumer"
    (
        pact_server.pact.upon_receiving("a renew request by a different consumer")
        .given(f"consumer-1 holds active lease {VALID_UUIDV7}")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/renew")
        .with_body({"consumer_id": "consumer-2"}, content_type="application/json")
        .will_respond_with(HTTPStatus.FORBIDDEN)
        .with_body(
            {"error": "lease_not_yours", "message": match.type(example_message)},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        with pytest.raises(LeaseNotYoursError) as exc_info:
            await client.renew(VALID_UUIDV7, "consumer-2")

    assert exc_info.value.status_code == HTTPStatus.FORBIDDEN
    assert exc_info.value.code == "lease_not_yours"
    assert exc_info.value.message == example_message


async def test_pact_release_lease_not_active_refusal(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/release` 409 `lease_not_active` refusal."""
    example_message = "lease is not active"
    (
        pact_server.pact.upon_receiving("a release request for an inactive lease")
        .given(f"lease {VALID_UUIDV7} is not active")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/release")
        .with_body({"consumer_id": "consumer-1"}, content_type="application/json")
        .will_respond_with(HTTPStatus.CONFLICT)
        .with_body(
            {"error": "lease_not_active", "message": match.type(example_message)},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        with pytest.raises(LeaseNotActiveError) as exc_info:
            await client.release(VALID_UUIDV7, "consumer-1")

    assert exc_info.value.status_code == HTTPStatus.CONFLICT
    assert exc_info.value.code == "lease_not_active"
    assert exc_info.value.message == example_message


async def test_pact_release_lease_not_yours_refusal(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/release` 403 `lease_not_yours` refusal."""
    example_message = "lease belongs to another consumer"
    (
        pact_server.pact.upon_receiving("a release request by a different consumer")
        .given(f"consumer-1 holds active lease {VALID_UUIDV7}")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/release")
        .with_body({"consumer_id": "consumer-2"}, content_type="application/json")
        .will_respond_with(HTTPStatus.FORBIDDEN)
        .with_body(
            {"error": "lease_not_yours", "message": match.type(example_message)},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        with pytest.raises(LeaseNotYoursError) as exc_info:
            await client.release(VALID_UUIDV7, "consumer-2")

    assert exc_info.value.status_code == HTTPStatus.FORBIDDEN
    assert exc_info.value.code == "lease_not_yours"
    assert exc_info.value.message == example_message
