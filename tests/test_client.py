# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""What the client sends, and what it makes of each reply. The replies are canned."""

import json
from typing import Any

import httpx2
import pytest

from pachinko_client import LeaseNotActive, Pachinko, PachinkoError, Record, RecordNotHeld

BATCH = {
    "lease_id": "8f6febd1-d6f3-44b7-9938-811ee824d02d",
    "pocket_key": "tenant-a",
    "ttl_ms": 300000,
    "records": [
        {"record_key": "k1", "rank": 1, "payload": {"width": 640}},
        {"record_key": "k2", "rank": 7, "payload": None},
    ],
}


class Wire:
    """Answers each request with the next canned reply, and records what was sent."""

    def __init__(self, *replies: httpx2.Response) -> None:
        self.replies = list(replies)
        self.sent: list[tuple[str, Any]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        self.sent.append((request.url.path, json.loads(request.content)))
        return self.replies.pop(0)


def queue_on(wire: Wire) -> Pachinko:
    return Pachinko(transport=httpx2.MockTransport(wire))


def test_publish_sends_the_record_and_returns_the_outcome() -> None:
    wire = Wire(httpx2.Response(200, json={"outcome": "superseded"}))

    assert queue_on(wire).publish("tenant-a", "k1", 2, {"width": 800}) == "superseded"

    body = {"pocket_key": "tenant-a", "record_key": "k1", "rank": 2, "payload": {"width": 800}}
    assert wire.sent == [("/publish", body)]


def test_pull_returns_none_when_there_is_nothing_to_hand_out() -> None:
    wire = Wire(httpx2.Response(204))

    assert queue_on(wire).pull("worker-1") is None

    assert wire.sent == [("/pull", {"consumer_id": "worker-1", "limit": 1})]


def test_pull_returns_a_lease_with_its_records() -> None:
    wire = Wire(httpx2.Response(200, json=BATCH))

    lease = queue_on(wire).pull("worker-1", limit=10)

    assert wire.sent == [("/pull", {"consumer_id": "worker-1", "limit": 10})]
    assert lease is not None
    assert lease.id == BATCH["lease_id"]
    assert lease.pocket_key == "tenant-a"
    assert lease.ttl_ms == 300000
    assert lease.records == [Record("k1", 1, {"width": 640}), Record("k2", 7, None)]


def test_a_lease_sends_ack_renew_and_release_under_its_id() -> None:
    wire = Wire(httpx2.Response(200, json=BATCH), *[httpx2.Response(204) for _ in range(3)])
    lease = queue_on(wire).pull("worker-1")
    assert lease is not None

    lease.ack(lease.records[0])
    lease.renew()
    lease.release()

    assert wire.sent[1:] == [
        ("/ack", {"lease_id": lease.id, "record_key": "k1"}),
        ("/renew", {"lease_id": lease.id}),
        ("/release", {"lease_id": lease.id}),
    ]


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("lease_not_active", LeaseNotActive),
        ("record_not_held", RecordNotHeld),
        ("not_known_to_this_client", PachinkoError),
    ],
)
def test_a_refusal_raises_the_error_for_its_code(code: str, error: type[PachinkoError]) -> None:
    wire = Wire(httpx2.Response(200, json=BATCH), httpx2.Response(409, json={"error": code}))
    lease = queue_on(wire).pull("worker-1")
    assert lease is not None

    with pytest.raises(PachinkoError) as refusal:
        lease.ack(lease.records[0])

    assert type(refusal.value) is error
    assert refusal.value.code == code


def test_a_malformed_request_raises_the_http_error() -> None:
    wire = Wire(httpx2.Response(422))

    with pytest.raises(httpx2.HTTPStatusError):
        queue_on(wire).pull("worker-1", limit=0)
