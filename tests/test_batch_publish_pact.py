# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Pact consumer contract tests for batch publish (`POST /records`)."""

from http import HTTPStatus

import pytest
from pact import match

from pachinko_client import (
    BatchPublishOutcome,
    BatchPublishResult,
    PachinkoClient,
    PayloadTooLargeError,
    PublishRecord,
    TooManyRowsError,
)
from pact_harness import PactHarness


async def test_pact_batch_publish_mixed_outcomes_contract(pact_server: PactHarness) -> None:
    """Pact verifies a mixed batch answering all five outcomes in exact row order."""
    request_body = {
        "records": [
            {
                "pocket_key": "orders/2026",
                "record_key": "rec-1",
                "rank": 1,
                "payload": "aGVsbG8=",
            },
            {
                "pocket_key": "orders/2026",
                "record_key": "rec-2",
                "rank": 2,
                "payload": "bmV3",
            },
            {
                "pocket_key": "orders/2026",
                "record_key": "rec-1",
                "rank": 10,
                "payload": "aGlnaA==",
            },
            {
                "pocket_key": "orders/2026",
                "record_key": "rec-1",
                "rank": 5,
                "payload": "b2xk",
            },
            {
                "pocket_key": "orders/2026",
                "record_key": "rec-1",
                "rank": 10,
                "payload": "ZHVw",
            },
        ]
    }
    (
        pact_server.pact.upon_receiving(
            "a mixed batch publish request answering all five outcomes in row order"
        )
        .given("no pocket exists for orders/2026 for mixed batch publish")
        .with_request("POST", "/records")
        .with_body(request_body, content_type="application/json")
        .will_respond_with(HTTPStatus.OK)
        .with_body(
            {"outcomes": ["created", "new_key", "superseded", "stale", "equal_rank"]},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    records = [
        PublishRecord("orders/2026", "rec-1", 1, b"hello"),
        PublishRecord("orders/2026", "rec-2", 2, b"new"),
        PublishRecord("orders/2026", "rec-1", 10, b"high"),
        PublishRecord("orders/2026", "rec-1", 5, b"old"),
        PublishRecord("orders/2026", "rec-1", 10, b"dup"),
    ]
    async with PachinkoClient(str(base_url)) as client:
        result = await client.publish_batch(records)

    assert result == BatchPublishResult(
        outcomes=(
            BatchPublishOutcome.CREATED,
            BatchPublishOutcome.NEW_KEY,
            BatchPublishOutcome.SUPERSEDED,
            BatchPublishOutcome.STALE,
            BatchPublishOutcome.EQUAL_RANK,
        )
    )


async def test_pact_batch_publish_too_many_rows_refusal_contract(
    pact_server: PactHarness,
) -> None:
    """Pact verifies 413 `too_many_rows` batch refusal via `PachinkoClient.publish_batch`."""
    example_message = "batch has 3 rows, exceeding limit of 2"
    request_body = {
        "records": [
            {"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "YQ=="},
            {"pocket_key": "orders", "record_key": "rec-2", "rank": 1, "payload": "Yg=="},
            {"pocket_key": "orders", "record_key": "rec-3", "rank": 1, "payload": "Yw=="},
        ]
    }
    (
        pact_server.pact.upon_receiving(
            "a batch publish request exceeding the service max batch rows limit"
        )
        .given("the service max batch rows limit is 2")
        .with_request("POST", "/records")
        .with_body(request_body, content_type="application/json")
        .will_respond_with(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        .with_body(
            {"error": "too_many_rows", "message": match.type(example_message)},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    records = [
        PublishRecord("orders", "rec-1", 1, b"a"),
        PublishRecord("orders", "rec-2", 1, b"b"),
        PublishRecord("orders", "rec-3", 1, b"c"),
    ]
    async with PachinkoClient(str(base_url)) as client:
        with pytest.raises(TooManyRowsError) as exc_info:
            await client.publish_batch(records)

    assert exc_info.value.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert exc_info.value.code == "too_many_rows"
    assert exc_info.value.message == example_message


async def test_pact_batch_publish_payload_too_large_refusal_contract(
    pact_server: PactHarness,
) -> None:
    """Pact verifies 413 `payload_too_large` naming the oversized batch row."""
    example_message = "row 2 payload exceeds limit"
    request_body = {
        "records": [
            {"pocket_key": "orders", "record_key": "rec-ok", "rank": 1, "payload": "b2s="},
            {"pocket_key": "orders", "record_key": "rec-big", "rank": 1, "payload": "aGVsbG8="},
        ]
    }
    (
        pact_server.pact.upon_receiving(
            "a batch publish request whose second row payload exceeds max payload bytes"
        )
        .given("the service max payload limit is 4 bytes for batch publish")
        .with_request("POST", "/records")
        .with_body(request_body, content_type="application/json")
        .will_respond_with(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        .with_body(
            {"error": "payload_too_large", "message": match.type(example_message)},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    records = [
        PublishRecord("orders", "rec-ok", 1, b"ok"),
        PublishRecord("orders", "rec-big", 1, b"hello"),
    ]
    async with PachinkoClient(str(base_url)) as client:
        with pytest.raises(PayloadTooLargeError) as exc_info:
            await client.publish_batch(records)

    assert exc_info.value.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert exc_info.value.code == "payload_too_large"
    assert exc_info.value.message == example_message
