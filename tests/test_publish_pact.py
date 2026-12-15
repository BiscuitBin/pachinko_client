# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Pact consumer contract tests for single publish (`PUT /pockets/.../records/...`)."""

from dataclasses import dataclass
from http import HTTPStatus

import pytest
from pact import match

from pachinko_client import (
    EqualRankError,
    PachinkoClient,
    PayloadTooLargeError,
    PublishOutcome,
)
from pact_harness import PactHarness


@dataclass(frozen=True, slots=True)
class _PublishOutcomePactCase:
    provider_state: str
    description: str
    pocket_key: str
    record_key: str
    encoded_path: str
    rank: int
    payload: bytes
    encoded_payload: str
    wire_outcome: str
    expected: PublishOutcome


PUBLISH_OUTCOME_PACT_CASES: list[_PublishOutcomePactCase] = [
    _PublishOutcomePactCase(
        provider_state="no pocket exists for orders/2026",
        description="a single publish request that creates a new pocket",
        pocket_key="orders/2026",
        record_key="item/1",
        encoded_path="/pockets/orders%2F2026/records/item%2F1",
        rank=1,
        payload=b"hello",
        encoded_payload="aGVsbG8=",
        wire_outcome="created",
        expected=PublishOutcome.CREATED,
    ),
    _PublishOutcomePactCase(
        provider_state="pocket orders exists without record rec-2",
        description="a single publish request that adds a new record key to an existing pocket",
        pocket_key="orders",
        record_key="rec-2",
        encoded_path="/pockets/orders/records/rec-2",
        rank=10,
        payload=b"hello",
        encoded_payload="aGVsbG8=",
        wire_outcome="new_key",
        expected=PublishOutcome.NEW_KEY,
    ),
    _PublishOutcomePactCase(
        provider_state="pocket orders has record rec-1 at rank 5",
        description=(
            "a single publish request that supersedes an existing record with a higher rank"
        ),
        pocket_key="orders",
        record_key="rec-1",
        encoded_path="/pockets/orders/records/rec-1",
        rank=10,
        payload=b"new",
        encoded_payload="bmV3",
        wire_outcome="superseded",
        expected=PublishOutcome.SUPERSEDED,
    ),
    _PublishOutcomePactCase(
        provider_state="pocket orders has record rec-1 at rank 10",
        description="a single publish request with a lower rank than stored",
        pocket_key="orders",
        record_key="rec-1",
        encoded_path="/pockets/orders/records/rec-1",
        rank=5,
        payload=b"old",
        encoded_payload="b2xk",
        wire_outcome="stale",
        expected=PublishOutcome.STALE,
    ),
]


@pytest.mark.parametrize(
    "case",
    PUBLISH_OUTCOME_PACT_CASES,
    ids=[case.wire_outcome for case in PUBLISH_OUTCOME_PACT_CASES],
)
async def test_pact_publish_outcome_contracts(
    pact_server: PactHarness,
    case: _PublishOutcomePactCase,
) -> None:
    """Pact mock server verifies all four single-publish outcome interactions via the client."""
    (
        pact_server.pact.upon_receiving(case.description)
        .given(case.provider_state)
        .with_request("PUT", case.encoded_path)
        .with_body(
            {"rank": case.rank, "payload": case.encoded_payload},
            content_type="application/json",
        )
        .will_respond_with(HTTPStatus.OK)
        .with_body({"outcome": case.wire_outcome}, content_type="application/json")
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        outcome = await client.publish(case.pocket_key, case.record_key, case.rank, case.payload)

    assert outcome is case.expected


async def test_pact_publish_equal_rank_refusal_contract(pact_server: PactHarness) -> None:
    """Pact mock server verifies 409 `equal_rank` single-publish refusal via PachinkoClient."""
    example_message = "record already exists at rank 10"
    (
        pact_server.pact.upon_receiving("a single publish request with the same rank as stored")
        .given("pocket orders has record rec-1 at rank 10 for equal rank refusal")
        .with_request("PUT", "/pockets/orders/records/rec-1")
        .with_body({"rank": 10, "payload": "ZHVw"}, content_type="application/json")
        .will_respond_with(HTTPStatus.CONFLICT)
        .with_body(
            {"error": "equal_rank", "message": match.type(example_message)},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        with pytest.raises(EqualRankError) as exc_info:
            await client.publish("orders", "rec-1", 10, b"dup")

    assert exc_info.value.status_code == HTTPStatus.CONFLICT
    assert exc_info.value.code == "equal_rank"
    assert exc_info.value.message == example_message


async def test_pact_publish_payload_too_large_refusal_contract(pact_server: PactHarness) -> None:
    """Pact mock server verifies 413 `payload_too_large` single-publish refusal cleanly."""
    example_message = "row 1 payload exceeds limit"
    (
        pact_server.pact.upon_receiving(
            "a single publish request whose payload exceeds max payload bytes"
        )
        .given("the service max payload limit is 4 bytes")
        .with_request("PUT", "/pockets/orders/records/rec-big")
        .with_body({"rank": 1, "payload": "aGVsbG8="}, content_type="application/json")
        .will_respond_with(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        .with_body(
            {"error": "payload_too_large", "message": match.type(example_message)},
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        with pytest.raises(PayloadTooLargeError) as exc_info:
            await client.publish("orders", "rec-big", 1, b"hello")

    assert exc_info.value.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert exc_info.value.code == "payload_too_large"
    assert exc_info.value.message == example_message
