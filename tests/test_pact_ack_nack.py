# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Pact consumer contract tests for `ack` and `nack` through `PachinkoClient`."""

from http import HTTPStatus

import pytest
from pact import match

from pachinko_client import (
    LeaseNotActiveError,
    LeaseNotYoursError,
    MarkConflictError,
    MarkResult,
    PachinkoClient,
    RecordNotHeldError,
)
from pact_harness import PactHarness

VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"
EXPIRES_AT = 1_700_000_000_000
EXPIRES_AT_EXTENDED = 1_700_000_060_000


async def test_pact_nack_mark_conflict_refusal(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/nack` answering 409 `mark_conflict`."""
    example_message = "record is already marked acked"
    (
        pact_server.pact.upon_receiving("a nack request for a held record already marked acked")
        .given(f"consumer-1 holds active lease {VALID_UUIDV7} with rec-1 already acked")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/nack")
        .with_body(
            {"consumer_id": "consumer-1", "record_key": "rec-1"},
            content_type="application/json",
        )
        .will_respond_with(HTTPStatus.CONFLICT)
        .with_body(
            {"error": "mark_conflict", "message": match.type(example_message)},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        with pytest.raises(MarkConflictError) as exc_info:
            await client.nack(VALID_UUIDV7, "consumer-1", "rec-1")

    assert exc_info.value.status_code == HTTPStatus.CONFLICT
    assert exc_info.value.code == "mark_conflict"
    assert exc_info.value.message == example_message


async def test_pact_ack_record_not_held_refusal(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/ack` answering 404 `record_not_held`."""
    example_message = "record is not held under this lease"
    (
        pact_server.pact.upon_receiving(
            "an ack request for a record not held under the active lease"
        )
        .given(f"consumer-1 holds active lease {VALID_UUIDV7} without missing-rec held")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/ack")
        .with_body(
            {"consumer_id": "consumer-1", "record_key": "missing-rec"},
            content_type="application/json",
        )
        .will_respond_with(HTTPStatus.NOT_FOUND)
        .with_body(
            {"error": "record_not_held", "message": match.type(example_message)},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        with pytest.raises(RecordNotHeldError) as exc_info:
            await client.ack(VALID_UUIDV7, "consumer-1", "missing-rec")

    assert exc_info.value.status_code == HTTPStatus.NOT_FOUND
    assert exc_info.value.code == "record_not_held"
    assert exc_info.value.message == example_message


async def test_pact_ack_first_mark_returns_expires_at(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/ack` answering `200 {"expires_at": ...}`."""
    (
        pact_server.pact.upon_receiving("an ack request for an unsettled held record")
        .given(f"consumer-1 holds active lease {VALID_UUIDV7} with rec-1 unsettled")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/ack")
        .with_body(
            {"consumer_id": "consumer-1", "record_key": "rec-1"},
            content_type="application/json",
        )
        .will_respond_with(HTTPStatus.OK)
        .with_body({"expires_at": match.int(EXPIRES_AT)}, content_type="application/json")
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        result = await client.ack(VALID_UUIDV7, "consumer-1", "rec-1")

    assert result == MarkResult(expires_at=EXPIRES_AT)


async def test_pact_nack_first_mark_returns_expires_at(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/nack` answering `200 {"expires_at": ...}`."""
    (
        pact_server.pact.upon_receiving("a nack request for an unsettled held record")
        .given(f"consumer-1 holds active lease {VALID_UUIDV7} with rec-2 unsettled")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/nack")
        .with_body(
            {"consumer_id": "consumer-1", "record_key": "rec-2"},
            content_type="application/json",
        )
        .will_respond_with(HTTPStatus.OK)
        .with_body({"expires_at": match.int(EXPIRES_AT)}, content_type="application/json")
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        result = await client.nack(VALID_UUIDV7, "consumer-1", "rec-2")

    assert result == MarkResult(expires_at=EXPIRES_AT)


async def test_pact_repeat_ack_returns_expires_at(pact_server: PactHarness) -> None:
    """Pact contract: repeat `POST /leases/{lease_id}/ack` answering `200 {"expires_at": ...}`."""
    (
        pact_server.pact.upon_receiving("a repeat ack request for an already acked held record")
        .given(f"consumer-1 holds active lease {VALID_UUIDV7} with rec-1 already acked")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/ack")
        .with_body(
            {"consumer_id": "consumer-1", "record_key": "rec-1"},
            content_type="application/json",
        )
        .will_respond_with(HTTPStatus.OK)
        .with_body({"expires_at": match.int(EXPIRES_AT_EXTENDED)}, content_type="application/json")
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        result = await client.ack(VALID_UUIDV7, "consumer-1", "rec-1")

    assert result == MarkResult(expires_at=EXPIRES_AT_EXTENDED)


async def test_pact_ack_lease_not_active_refusal(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/ack` answering 409 `lease_not_active`."""
    example_message = "lease is not active"
    (
        pact_server.pact.upon_receiving("an ack request for an inactive lease")
        .given(f"lease {VALID_UUIDV7} is not active")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/ack")
        .with_body(
            {"consumer_id": "consumer-1", "record_key": "rec-1"},
            content_type="application/json",
        )
        .will_respond_with(HTTPStatus.CONFLICT)
        .with_body(
            {"error": "lease_not_active", "message": match.type(example_message)},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        with pytest.raises(LeaseNotActiveError) as exc_info:
            await client.ack(VALID_UUIDV7, "consumer-1", "rec-1")

    assert exc_info.value.status_code == HTTPStatus.CONFLICT
    assert exc_info.value.code == "lease_not_active"
    assert exc_info.value.message == example_message


async def test_pact_ack_lease_not_yours_refusal(pact_server: PactHarness) -> None:
    """Pact contract: `POST /leases/{lease_id}/ack` answering 403 `lease_not_yours`."""
    example_message = "lease belongs to another consumer"
    (
        pact_server.pact.upon_receiving(
            "an ack request from a consumer who does not own the lease"
        )
        .given(f"consumer-1 holds active lease {VALID_UUIDV7} with rec-1 unsettled")
        .with_request("POST", f"/leases/{VALID_UUIDV7}/ack")
        .with_body(
            {"consumer_id": "consumer-2", "record_key": "rec-1"},
            content_type="application/json",
        )
        .will_respond_with(HTTPStatus.FORBIDDEN)
        .with_body(
            {"error": "lease_not_yours", "message": match.type(example_message)},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        with pytest.raises(LeaseNotYoursError) as exc_info:
            await client.ack(VALID_UUIDV7, "consumer-2", "rec-1")

    assert exc_info.value.status_code == HTTPStatus.FORBIDDEN
    assert exc_info.value.code == "lease_not_yours"
    assert exc_info.value.message == example_message
