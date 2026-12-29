# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Every service route, as the tests call it and as the service answers it."""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from http import HTTPStatus

from pachinko_client import (
    Batch,
    BatchPublishOutcome,
    BatchPublishResult,
    HealthStatus,
    HeldRecord,
    Lease,
    LeaseId,
    Mark,
    MarkResult,
    PachinkoClient,
    PocketFate,
    PublishOutcome,
    PublishRecord,
    PulledRecord,
    ReadinessStatus,
    ReleaseResult,
    RenewResult,
)

BASE_URL = "http://pachinko.invalid"
LEASE_ID = "0197c2f0-0000-7000-8000-000000000001"
OTHER_LEASE_ID = "0197c2f0-0000-4000-8000-000000000002"
RECORD = PublishRecord("a/b", "k", 7, b"\xff\x00")
RECORD_JSON = {"record_key": "k", "rank": 7, "payload": "/wA="}
LEASE_JSON = {"lease_id": LEASE_ID, "pocket_key": "a/b", "expires_at": 9}

# The service's 11 refusals: code, status, error class, CLI exit code.
REFUSALS = [
    ("bad_request", 400, "BadRequestError", 20),
    ("equal_rank", 409, "EqualRankError", 21),
    ("lease_not_active", 409, "LeaseNotActiveError", 22),
    ("lease_not_yours", 403, "LeaseNotYoursError", 23),
    ("record_not_held", 404, "RecordNotHeldError", 24),
    ("mark_conflict", 409, "MarkConflictError", 25),
    ("too_many_rows", 413, "TooManyRowsError", 26),
    ("payload_too_large", 413, "PayloadTooLargeError", 27),
    ("body_too_large", 413, "BodyTooLargeError", 28),
    ("not_ready", 503, "NotReadyError", 29),
    ("request_timeout", 408, "RequestTimeoutError", 30),
]


@dataclass(frozen=True, slots=True)
class Route:
    """One library call, its CLI command, the request both send, and a good reply to it."""

    name: str
    call: Callable[[PachinkoClient], Awaitable[object]]
    command: tuple[str, ...]
    method: str
    path: str
    body: object
    status: int
    reply: object
    result: object

    @property
    def reply_bytes(self) -> bytes:
        """The good reply's raw body."""
        return self.reply if isinstance(self.reply, bytes) else json.dumps(self.reply).encode()


ON_LEASE = (LEASE_ID, "c/1")
ON_RECORD = (*ON_LEASE, "a/b", "")
MARK_BODY = {"consumer_id": "c/1", "pocket_key": "a/b", "record_key": ""}

ROUTES = [
    Route(
        name="healthz",
        call=lambda client: client.healthz(),
        command=("healthz",),
        method="GET",
        path="/healthz",
        body=None,
        status=HTTPStatus.OK,
        reply=b"ok",
        result=HealthStatus(ok=True),
    ),
    Route(
        name="readyz",
        call=lambda client: client.readyz(),
        command=("readyz",),
        method="GET",
        path="/readyz",
        body=None,
        status=HTTPStatus.NO_CONTENT,
        reply=b"",
        result=ReadinessStatus(ready=True),
    ),
    Route(
        name="publish",
        call=lambda client: client.publish("a//./é", "k/ ?", -7, b"\xff\x00"),
        command=("publish", "a//./é", "k/ ?", "--rank", "-7"),
        method="PUT",
        path="/records/a//%2E/%C3%A9/k%2F%20%3F",
        body={"rank": -7, "payload": "/wA="},
        status=HTTPStatus.OK,
        reply={"outcome": "superseded"},
        result=PublishOutcome.SUPERSEDED,
    ),
    Route(
        name="publish-batch",
        call=lambda client: client.publish_batch([RECORD, RECORD]),
        command=("publish-batch",),
        method="POST",
        path="/records",
        body={"records": [{"pocket_key": "a/b", **RECORD_JSON}] * 2},
        status=HTTPStatus.OK,
        reply={"outcomes": ["created", "equal_rank"]},
        result=BatchPublishResult((BatchPublishOutcome.CREATED, BatchPublishOutcome.EQUAL_RANK)),
    ),
    Route(
        name="pull",
        call=lambda client: client.acquire_lease("c/1", 2**100),
        command=("pull", "c/1", "--limit", str(2**100)),
        method="POST",
        path="/consumers/c%2F1/pull",
        body={"limit": 2**100},
        status=HTTPStatus.OK,
        reply={"outcome": "batch", **LEASE_JSON, "records": [RECORD_JSON]},
        result=Batch(LeaseId(LEASE_ID), "c/1", "a/b", 9, (PulledRecord("k", 7, b"\xff\x00"),)),
    ),
    Route(
        name="lease",
        call=lambda client: client.get_lease(".."),
        command=("lease", ".."),
        method="GET",
        path="/consumers/%2E%2E/lease",
        body=None,
        status=HTTPStatus.OK,
        reply={**LEASE_JSON, "records": [{**RECORD_JSON, "mark": "nacked"}]},
        result=Lease(
            LeaseId(LEASE_ID), "..", "a/b", 9, (HeldRecord("k", 7, b"\xff\x00", Mark.NACKED),)
        ),
    ),
    Route(
        name="ack",
        call=lambda client: client.ack(*ON_RECORD),
        command=("ack", *ON_RECORD),
        method="POST",
        path=f"/leases/{LEASE_ID}/ack",
        body=MARK_BODY,
        status=HTTPStatus.OK,
        reply={"expires_at": 9},
        result=MarkResult(9),
    ),
    Route(
        name="nack",
        call=lambda client: client.nack(*ON_RECORD),
        command=("nack", *ON_RECORD),
        method="POST",
        path=f"/leases/{LEASE_ID}/nack",
        body=MARK_BODY,
        status=HTTPStatus.OK,
        reply={"expires_at": 9},
        result=MarkResult(9),
    ),
    Route(
        name="renew",
        call=lambda client: client.renew(*ON_LEASE),
        command=("renew", *ON_LEASE),
        method="POST",
        path=f"/leases/{LEASE_ID}/renew",
        body={"consumer_id": "c/1"},
        status=HTTPStatus.OK,
        reply={"expires_at": 0},
        result=RenewResult(0),
    ),
    Route(
        name="release",
        call=lambda client: client.release(LeaseId(LEASE_ID), "c/1"),
        command=("release", *ON_LEASE),
        method="POST",
        path=f"/leases/{LEASE_ID}/release",
        body={"consumer_id": "c/1"},
        status=HTTPStatus.OK,
        reply={"pocket": "idle", "lease_id": LEASE_ID},
        result=ReleaseResult(PocketFate.IDLE, LeaseId(LEASE_ID)),
    ),
]
BY_NAME = {route.name: route for route in ROUTES}
