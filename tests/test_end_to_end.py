# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""The client against a real pachinko server."""

from collections.abc import Iterator

import pytest

from pachinko_client import Lease, LeaseNotActive, Pachinko, Record, RecordNotHeld


@pytest.fixture
def queue(server_url: str) -> Iterator[Pachinko]:
    with Pachinko(server_url) as queue:
        yield queue


def pull(queue: Pachinko, consumer_id: str, limit: int = 1) -> Lease:
    lease = queue.pull(consumer_id, limit)
    assert lease is not None
    return lease


def test_publish_outcomes(queue: Pachinko) -> None:
    assert queue.publish("tenant-a", "k1", 1, "old") == "created"
    assert queue.publish("tenant-a", "k1", 2, "new") == "superseded"
    assert queue.publish("tenant-a", "k1", 2, "retry") == "stale"

    assert pull(queue, "worker-1").records == [Record("k1", 2, "new")]


def test_two_consumers_get_two_pockets(queue: Pachinko) -> None:
    queue.publish("tenant-a", "k1", 1, None)
    queue.publish("tenant-b", "k1", 1, None)

    assert pull(queue, "worker-1").pocket_key == "tenant-a"
    assert pull(queue, "worker-2").pocket_key == "tenant-b"
    assert queue.pull("worker-3") is None


def test_a_consumer_acks_its_way_through_the_queue(queue: Pachinko) -> None:
    queue.publish("tenant-a", "k1", 1, "a")
    queue.publish("tenant-a", "k2", 1, "b")
    queue.publish("tenant-b", "k3", 1, "c")

    handled = []
    while lease := queue.pull("worker-1"):
        for record in lease.records:
            handled.append((lease.pocket_key, record.key))
            lease.ack(record)

    assert handled == [("tenant-a", "k1"), ("tenant-a", "k2"), ("tenant-b", "k3")]


def test_unacked_records_come_back(queue: Pachinko) -> None:
    queue.publish("tenant-a", "k1", 1, "done")
    queue.publish("tenant-a", "k2", 1, "not done")
    lease = pull(queue, "worker-1", limit=2)
    lease.ack(lease.records[0])

    again = pull(queue, "worker-1", limit=2)

    assert again.id != lease.id
    assert again.records == [Record("k2", 1, "not done")]


def test_a_released_lease_is_not_active(queue: Pachinko) -> None:
    queue.publish("tenant-a", "k1", 1, None)
    lease = pull(queue, "worker-1")
    lease.renew()

    lease.release()
    lease.release()

    with pytest.raises(LeaseNotActive):
        lease.renew()


def test_an_acked_record_is_not_held(queue: Pachinko) -> None:
    queue.publish("tenant-a", "k1", 1, None)
    lease = pull(queue, "worker-1")
    lease.ack(lease.records[0])

    with pytest.raises(RecordNotHeld):
        lease.ack(lease.records[0])


def test_a_payload_round_trips(queue: Pachinko) -> None:
    payload = {"text": "pâté 🍣", "list": [1, 2.5, True, None, {}], "big": 2**80}
    queue.publish("tenant/a ?", "clé", -(2**63), payload)

    lease = pull(queue, "worker-1")

    assert lease.pocket_key == "tenant/a ?"
    assert lease.records == [Record("clé", -(2**63), payload)]
