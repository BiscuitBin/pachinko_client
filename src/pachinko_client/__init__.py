# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""A synchronous client for the pachinko work queue."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Self

import httpx2

Outcome = Literal["created", "superseded", "stale"]


class PachinkoError(Exception):
    """The queue refused a message; `code` is its reason."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class LeaseNotActive(PachinkoError):
    """The lease has ended: it was released, it lapsed, or a later pull moved on."""


class RecordNotHeld(PachinkoError):
    """The lease does not hold the record: it was never handed out, or is already acked."""


_REFUSALS = {"lease_not_active": LeaseNotActive, "record_not_held": RecordNotHeld}


@dataclass(frozen=True, slots=True)
class Record:
    """One version of a keyed, ranked piece of work; the payload is any JSON value."""

    key: str
    rank: int
    payload: Any


class Pachinko:
    """The queue, as a local object."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080",
        *,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._http = httpx2.Client(base_url=base_url, transport=transport)

    def publish(self, pocket_key: str, record_key: str, rank: int, payload: Any) -> Outcome:
        """Put a record into a pocket, superseding a queued version of lower rank."""
        outcome: Outcome = self._send(
            "publish", pocket_key=pocket_key, record_key=record_key, rank=rank, payload=payload
        )["outcome"]
        return outcome

    def pull(self, consumer_id: str, limit: int = 1) -> Lease | None:
        """Claim up to `limit` records of one pocket, or None when there is nothing to hand out.

        Pulling again says you are done with whatever you did not ack.
        """
        batch = self._send("pull", consumer_id=consumer_id, limit=limit)
        return None if batch is None else Lease(self, batch)

    def close(self) -> None:
        """Close the connections. Leases stay active until released or lapsed."""
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _send(self, message: str, **body: Any) -> Any:
        response = self._http.post(f"/{message}", json=body)
        if response.status_code == httpx2.codes.CONFLICT:
            code = response.json()["error"]
            raise _REFUSALS.get(code, PachinkoError)(code)
        response.raise_for_status()
        return None if response.status_code == httpx2.codes.NO_CONTENT else response.json()


class Lease:
    """A consumer's claim on one pocket, holding the records one pull handed out.

    It lapses `ttl_ms` milliseconds after the last pull, ack or renew under it.
    """

    def __init__(self, queue: Pachinko, batch: dict[str, Any]) -> None:
        self._queue = queue
        self.id: str = batch["lease_id"]
        self.pocket_key: str = batch["pocket_key"]
        self.ttl_ms: int = batch["ttl_ms"]
        self.records = [
            Record(record["record_key"], record["rank"], record["payload"])
            for record in batch["records"]
        ]

    def ack(self, record: Record) -> None:
        """Finish a record: the queue will not hand out this version again."""
        self._queue._send("ack", lease_id=self.id, record_key=record.key)

    def renew(self) -> None:
        """Keep the lease for another `ttl_ms`."""
        self._queue._send("renew", lease_id=self.id)

    def release(self) -> None:
        """End the lease; records not acked are handed out again. Never refused."""
        self._queue._send("release", lease_id=self.id)
