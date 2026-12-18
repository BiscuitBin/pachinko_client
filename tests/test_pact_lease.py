# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Pact consumer contract tests for `pull` and `get_lease` through `PachinkoClient`."""

from http import HTTPStatus

from pachinko_client import (
    Batch,
    HeldRecord,
    Lease,
    LeaseId,
    Mark,
    NoPocket,
    PachinkoClient,
    PulledRecord,
    encode_payload,
)
from pact_harness import PactHarness

VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"
EXPIRES_AT = 1_700_000_000_000
MIN_RANK = -(2**63)
MAX_RANK = (2**63) - 1


async def test_pact_pull_batch_with_records(pact_server: PactHarness) -> None:
    """Pact contract: `POST /consumers/{consumer_id}/pull` returning a batch with records."""
    (
        pact_server.pact.upon_receiving("a pull request returning a batch with records")
        .given("no active lease and a queued pocket with two records")
        .with_request("POST", "/consumers/consumer-1/pull")
        .with_body({"limit": 2}, content_type="application/json")
        .will_respond_with(HTTPStatus.OK)
        .with_body(
            {
                "outcome": "batch",
                "lease_id": VALID_UUIDV7,
                "pocket_key": "orders",
                "expires_at": EXPIRES_AT,
                "records": [
                    {
                        "record_key": "rec-1",
                        "rank": MIN_RANK,
                        "payload": encode_payload(b"\x00\xff"),
                    },
                    {
                        "record_key": "rec-2",
                        "rank": MAX_RANK,
                        "payload": encode_payload(b"second"),
                    },
                ],
            },
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        result = await client.acquire_lease("consumer-1", 2)

    assert result == Batch(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(
            PulledRecord(record_key="rec-1", rank=MIN_RANK, payload=b"\x00\xff"),
            PulledRecord(record_key="rec-2", rank=MAX_RANK, payload=b"second"),
        ),
    )


async def test_pact_pull_limit_zero_under_lease_returns_empty_batch(
    pact_server: PactHarness,
) -> None:
    """Pact contract: `POST /consumers/{consumer_id}/pull` with `limit: 0` under a lease."""
    (
        pact_server.pact.upon_receiving("a pull request with limit 0 under an active lease")
        .given("consumer-1 holds an active lease")
        .with_request("POST", "/consumers/consumer-1/pull")
        .with_body({"limit": 0}, content_type="application/json")
        .will_respond_with(HTTPStatus.OK)
        .with_body(
            {
                "outcome": "batch",
                "lease_id": VALID_UUIDV7,
                "pocket_key": "orders",
                "expires_at": EXPIRES_AT,
                "records": [],
            },
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        result = await client.acquire_lease("consumer-1", 0)

    assert result == Batch(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(),
    )


async def test_pact_pull_limit_zero_with_no_lease_and_nothing_queued(
    pact_server: PactHarness,
) -> None:
    """Pact contract: `limit: 0` with no lease and nothing queued answers `no_pocket`."""
    (
        pact_server.pact.upon_receiving(
            "a pull request with limit 0 when no lease is held and no pocket is queued"
        )
        .given("no active lease and no queued pockets")
        .with_request("POST", "/consumers/consumer-1/pull")
        .with_body({"limit": 0}, content_type="application/json")
        .will_respond_with(HTTPStatus.OK)
        .with_body({"outcome": "no_pocket"}, content_type="application/json")
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        result = await client.acquire_lease("consumer-1", 0)

    assert result == NoPocket()


async def test_pact_pull_no_pocket(pact_server: PactHarness) -> None:
    """Pact contract: `POST /consumers/{consumer_id}/pull` answering `no_pocket`."""
    (
        pact_server.pact.upon_receiving("a pull request when no pocket is queued")
        .given("no active lease and no queued pockets")
        .with_request("POST", "/consumers/consumer-1/pull")
        .with_body({"limit": 1}, content_type="application/json")
        .will_respond_with(HTTPStatus.OK)
        .with_body({"outcome": "no_pocket"}, content_type="application/json")
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        result = await client.acquire_lease("consumer-1", 1)

    assert result == NoPocket()


async def test_pact_get_lease_with_records_under_each_mark(pact_server: PactHarness) -> None:
    """Pact contract: `GET /consumers/{consumer_id}/lease` returning `lease_id` and all marks."""
    (
        pact_server.pact.upon_receiving("a lease read with records under each mark")
        .given("consumer-1 holds a lease with unsettled, acked, and nacked records")
        .with_request("GET", "/consumers/consumer-1/lease")
        .will_respond_with(HTTPStatus.OK)
        .with_body(
            {
                "lease_id": VALID_UUIDV7,
                "pocket_key": "orders",
                "expires_at": EXPIRES_AT,
                "records": [
                    {
                        "record_key": "rec-unsettled",
                        "rank": 1,
                        "payload": encode_payload(b"\x01\x02"),
                        "mark": "unsettled",
                    },
                    {
                        "record_key": "rec-acked",
                        "rank": 2,
                        "payload": "",
                        "mark": "acked",
                    },
                    {
                        "record_key": "rec-nacked",
                        "rank": 3,
                        "payload": encode_payload(b"nacked"),
                        "mark": "nacked",
                    },
                ],
            },
            content_type="application/json",
        )
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        lease = await client.get_lease("consumer-1")

    assert lease == Lease(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(
            HeldRecord(
                record_key="rec-unsettled",
                rank=1,
                payload=b"\x01\x02",
                mark=Mark.UNSETTLED,
            ),
            HeldRecord(
                record_key="rec-acked",
                rank=2,
                payload=b"",
                mark=Mark.ACKED,
            ),
            HeldRecord(
                record_key="rec-nacked",
                rank=3,
                payload=b"nacked",
                mark=Mark.NACKED,
            ),
        ),
    )


async def test_pact_get_lease_204_no_active_lease(pact_server: PactHarness) -> None:
    """Pact contract: `GET /consumers/{consumer_id}/lease` answering 204 when no lease is held."""
    (
        pact_server.pact.upon_receiving("a lease read when no lease is active")
        .given("consumer-1 holds no active lease")
        .with_request("GET", "/consumers/consumer-1/lease")
        .will_respond_with(HTTPStatus.NO_CONTENT)
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        lease = await client.get_lease("consumer-1")

    assert lease is None
