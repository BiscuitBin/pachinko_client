# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""The Pact V4 contract with `pachinko`, as one table of interactions."""

import base64
import json
import os
import tempfile
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Literal

from pact import Pact, generate, match
from pact.match.matcher import AbstractMatcher, GenericMatcher

import pachinko_client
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
    NoPocket,
    NothingClaimed,
    PachinkoClient,
    PocketFate,
    PublishOutcome,
    PublishRecord,
    PulledRecord,
    ReadinessStatus,
    RefusalError,
    ReleaseResult,
    RenewResult,
)
from routes import LEASE_ID, OTHER_LEASE_ID, REFUSALS

os.environ["PACT_DO_NOT_TRACK"] = "true"

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTRACT_PATH = REPO_ROOT / "pacts" / "pachinko-client-pachinko.json"

CONSUMER = "pachinko-client"
PROVIDER = "pachinko"
PACT_FILENAME = f"{CONSUMER}-{PROVIDER}.json"

UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
UUID_REGEX = f"^{UUID_PATTERN}$"

# A well-formed UUIDv4 that no provider state ever grants.
NEVER_GRANTED = OTHER_LEASE_ID

SPECIAL_POCKET = "jobs/é ?/1"
SPECIAL_POCKET_PATH = "jobs/%C3%A9%20%3F/1"
MAX_BODY_BYTES = 1024
OVERSIZE_PAYLOAD = bytes(MAX_BODY_BYTES)
OVERSIZE_B64 = base64.b64encode(OVERSIZE_PAYLOAD).decode("ascii")
MIN_RANK = -(2**63)
MAX_RANK = 2**63 - 1

State = tuple[str, dict[str, object] | None]

EMPTY: State = ("the queue is empty", None)

# Refusal metadata keyed by wire code: (status_code, error_class, cli_exit_code).
REFUSAL_BY_CODE: dict[str, tuple[int, type[RefusalError], int]] = {
    code: (status, getattr(pachinko_client, error_name), exit_code)
    for code, status, error_name, exit_code in REFUSALS
}


def empty_queue(max_body_bytes: int | None = None) -> State:
    """Provider state: fresh service, optionally with `--max-body-bytes`."""
    if max_body_bytes is None:
        return EMPTY
    return ("the queue is empty", {"max_body_bytes": max_body_bytes})


def queued(*records: dict[str, object]) -> State:
    """Provider state: publish `records` in order through `POST /records`."""
    return ("records are queued", {"records": list(records)})


def leased(consumer_id: str, limit: int = 10) -> State:
    """Provider state: pull as `consumer_id` with `limit`, returning `lease_id`."""
    return ("a consumer holds a lease", {"consumer_id": consumer_id, "limit": limit})


def marked(consumer_id: str, pocket_key: str, record_key: str, mark: str) -> State:
    """Provider state: ack or nack a held record under `consumer_id`'s lease."""
    return (
        "a held record is marked",
        {
            "consumer_id": consumer_id,
            "pocket_key": pocket_key,
            "record_key": record_key,
            "mark": mark,
        },
    )


def released(consumer_id: str) -> State:
    """Provider state: release `consumer_id`'s lease."""
    return ("the lease is released", {"consumer_id": consumer_id})


def lease_path(action: str) -> AbstractMatcher[object]:
    """Match `/leases/<uuid>/<action>` and fill `${lease_id}` from the provider state."""
    return GenericMatcher(
        "regex",
        f"/leases/{LEASE_ID}/{action}",
        regex=rf"^/leases/{UUID_PATTERN}/{action}$",
        generator=generate.provider_state(f"/leases/${{lease_id}}/{action}"),
    )


def lease_id_matcher(example: str = LEASE_ID) -> AbstractMatcher[str]:
    """Match any hyphenated lower-case UUID in a service reply."""
    return match.regex(example, regex=UUID_REGEX)


def jsonl(rows: Iterable[dict[str, object]]) -> bytes:
    """Encode batch rows as JSON Lines for `publish-batch` standard input."""
    return ("\n".join(json.dumps(row) for row in rows) + "\n").encode("utf-8")


@dataclass(frozen=True, slots=True)
class Interaction:
    """One contract interaction, with its library call and CLI command."""

    description: str
    states: tuple[State, ...]
    method: str
    path: str | AbstractMatcher[object]
    body: dict[str, object] | None
    status: int
    reply: str | dict[str, object] | None
    call: Callable[[PachinkoClient], Awaitable[object]]
    result: object
    command: tuple[str, ...]
    answer: dict[str, object]
    error: type[RefusalError] | None = None
    stdin: bytes = b""
    exit_code: int = 0


def _refusal_interaction(
    row: Interaction,
    code: str,
    message: str,
) -> Interaction:
    """Fill a template interaction with refusal status, reply, error, exit code and answer."""
    status, error_cls, exit_code = REFUSAL_BY_CODE[code]
    return Interaction(
        description=row.description,
        states=row.states,
        method=row.method,
        path=row.path,
        body=row.body,
        status=status,
        reply={"error": code, "message": match.type(message)},
        call=row.call,
        result=None,
        command=row.command,
        answer={"error": code, "status_code": status, "message": message},
        error=error_cls,
        stdin=row.stdin,
        exit_code=exit_code,
    )


def _request_template(
    description: str,
    states: tuple[State, ...],
    request: tuple[str, str | AbstractMatcher[object], dict[str, object] | None],
    client_action: tuple[Callable[[PachinkoClient], Awaitable[object]], tuple[str, ...], bytes],
) -> Interaction:
    """Build the request half of a refusal interaction before filling the refusal reply."""
    method, path, body = request
    call, command, stdin = client_action
    return Interaction(
        description=description,
        states=states,
        method=method,
        path=path,
        body=body,
        status=0,
        reply=None,
        call=call,
        result=None,
        command=command,
        answer={},
        stdin=stdin,
    )


README_RECORD_7: dict[str, object] = {
    "pocket_key": "invoices/eu",
    "record_key": "7",
    "rank": 1,
    "payload": "c2VuZA==",
}
README_RECORD_8: dict[str, object] = {
    "pocket_key": "invoices/eu",
    "record_key": "8",
    "rank": 1,
    "payload": "/w==",
}
README_PULLED_7: dict[str, object] = {"record_key": "7", "rank": 1, "payload": "c2VuZA=="}
README_PULLED_8: dict[str, object] = {"record_key": "8", "rank": 1, "payload": "/w=="}

SPECIAL_STORED_RECORD: dict[str, object] = {
    "pocket_key": SPECIAL_POCKET,
    "record_key": "k",
    "rank": 5,
    "payload": "/wA=",
}

ALL_FIVE_BATCH_ROWS: list[dict[str, object]] = [
    {"pocket_key": "b", "record_key": "k", "rank": 1, "payload": ""},
    {"pocket_key": "b", "record_key": "k2", "rank": 1, "payload": ""},
    {"pocket_key": "b", "record_key": "k", "rank": MAX_RANK, "payload": ""},
    {"pocket_key": "b", "record_key": "k", "rank": 1, "payload": ""},
    {"pocket_key": "b", "record_key": "k2", "rank": 1, "payload": ""},
]
BAD_BATCH_ROWS: list[dict[str, object]] = [
    {"pocket_key": "good", "record_key": "k", "rank": 1, "payload": ""},
    {"pocket_key": "a", "record_key": "..", "rank": 1, "payload": ""},
]
OVERSIZE_BATCH_ROWS: list[dict[str, object]] = [
    {"pocket_key": "a", "record_key": "k", "rank": 1, "payload": OVERSIZE_B64},
]

SLASH_CONSUMER_RECORD: dict[str, object] = {
    "pocket_key": "a",
    "record_key": "k",
    "rank": 1,
    "payload": "/wA=",
}

MARK_RECORDS: list[dict[str, object]] = [
    {"pocket_key": "invoices/eu", "record_key": "acked", "rank": 1, "payload": "/wA="},
    {"pocket_key": "invoices/eu", "record_key": "nacked", "rank": 2, "payload": ""},
    {"pocket_key": "invoices/eu", "record_key": "unsettled", "rank": 3, "payload": "bGF0ZXI="},
]


def _mark_rows(action: Literal["ack", "nack"]) -> tuple[Interaction, ...]:
    """Return the eight contract rows for `ack` or `nack`."""
    is_ack = action == "ack"
    same_mark = "acked" if is_ack else "nacked"
    opposite_mark = "nacked" if is_ack else "acked"
    record_key = "7" if is_ack else "8"
    opposite_key = "8" if is_ack else "7"
    same_row = README_RECORD_7 if is_ack else README_RECORD_8
    opposite_row = README_RECORD_8 if is_ack else README_RECORD_7

    def invoke(
        lease_id: str, consumer_id: str, pocket_key: str, key: str
    ) -> Callable[[PachinkoClient], Awaitable[object]]:
        if is_ack:
            return lambda client: client.ack(lease_id, consumer_id, pocket_key, key)
        return lambda client: client.nack(lease_id, consumer_id, pocket_key, key)

    return (
        Interaction(
            description=f"{action} marks a held record",
            states=(
                EMPTY,
                queued(README_RECORD_7, README_RECORD_8),
                leased("consumer-1", 10),
            ),
            method="POST",
            path=lease_path(action),
            body={
                "consumer_id": "consumer-1",
                "pocket_key": "invoices/eu",
                "record_key": record_key,
            },
            status=HTTPStatus.OK,
            reply={"expires_at": match.int(9)},
            call=invoke(LEASE_ID, "consumer-1", "invoices/eu", record_key),
            result=MarkResult(9),
            command=(action, LEASE_ID, "consumer-1", "invoices/eu", record_key),
            answer={"expires_at": 9},
        ),
        Interaction(
            description=f"{action} is idempotent when repeated",
            states=(
                EMPTY,
                queued(same_row),
                leased("consumer-1", 10),
                marked("consumer-1", "invoices/eu", record_key, same_mark),
            ),
            method="POST",
            path=lease_path(action),
            body={
                "consumer_id": "consumer-1",
                "pocket_key": "invoices/eu",
                "record_key": record_key,
            },
            status=HTTPStatus.OK,
            reply={"expires_at": match.int(9)},
            call=invoke(LEASE_ID, "consumer-1", "invoices/eu", record_key),
            result=MarkResult(9),
            command=(action, LEASE_ID, "consumer-1", "invoices/eu", record_key),
            answer={"expires_at": 9},
        ),
        _refusal_interaction(
            _request_template(
                f"{action} refuses a lease id that was never granted",
                (EMPTY,),
                (
                    "POST",
                    f"/leases/{NEVER_GRANTED}/{action}",
                    {
                        "consumer_id": "other",
                        "pocket_key": "invoices/eu",
                        "record_key": "unknown",
                    },
                ),
                (
                    invoke(NEVER_GRANTED, "other", "invoices/eu", "unknown"),
                    (action, NEVER_GRANTED, "other", "invoices/eu", "unknown"),
                    b"",
                ),
            ),
            "lease_not_active",
            "lease is not active",
        ),
        _refusal_interaction(
            _request_template(
                f"{action} refuses a lease held by another consumer",
                (EMPTY, queued(same_row), leased("consumer-1", 10)),
                (
                    "POST",
                    lease_path(action),
                    {
                        "consumer_id": "other",
                        "pocket_key": "invoices/eu",
                        "record_key": "unknown",
                    },
                ),
                (
                    invoke(LEASE_ID, "other", "invoices/eu", "unknown"),
                    (action, LEASE_ID, "other", "invoices/eu", "unknown"),
                    b"",
                ),
            ),
            "lease_not_yours",
            "lease belongs to another consumer",
        ),
        _refusal_interaction(
            _request_template(
                f"{action} refuses an unknown record in the held pocket",
                (EMPTY, queued(same_row), leased("consumer-1", 10)),
                (
                    "POST",
                    lease_path(action),
                    {
                        "consumer_id": "consumer-1",
                        "pocket_key": "invoices/eu",
                        "record_key": "unknown",
                    },
                ),
                (
                    invoke(LEASE_ID, "consumer-1", "invoices/eu", "unknown"),
                    (action, LEASE_ID, "consumer-1", "invoices/eu", "unknown"),
                    b"",
                ),
            ),
            "record_not_held",
            "record is not held under this lease",
        ),
        _refusal_interaction(
            _request_template(
                f"{action} refuses empty pocket and record keys",
                (EMPTY, queued(same_row), leased("consumer-1", 10)),
                (
                    "POST",
                    lease_path(action),
                    {"consumer_id": "consumer-1", "pocket_key": "", "record_key": ""},
                ),
                (
                    invoke(LEASE_ID, "consumer-1", "", ""),
                    (action, LEASE_ID, "consumer-1", "", ""),
                    b"",
                ),
            ),
            "record_not_held",
            "record is not held under this lease",
        ),
        _refusal_interaction(
            _request_template(
                f"{action} refuses a conflicting record key named in another pocket",
                (
                    EMPTY,
                    queued(opposite_row),
                    leased("consumer-1", 10),
                    marked("consumer-1", "invoices/eu", opposite_key, opposite_mark),
                ),
                (
                    "POST",
                    lease_path(action),
                    {
                        "consumer_id": "consumer-1",
                        "pocket_key": "other-pocket",
                        "record_key": opposite_key,
                    },
                ),
                (
                    invoke(LEASE_ID, "consumer-1", "other-pocket", opposite_key),
                    (action, LEASE_ID, "consumer-1", "other-pocket", opposite_key),
                    b"",
                ),
            ),
            "record_not_held",
            "record is not held under this lease",
        ),
        _refusal_interaction(
            _request_template(
                f"{action} refuses a conflicting mark",
                (
                    EMPTY,
                    queued(opposite_row),
                    leased("consumer-1", 10),
                    marked("consumer-1", "invoices/eu", opposite_key, opposite_mark),
                ),
                (
                    "POST",
                    lease_path(action),
                    {
                        "consumer_id": "consumer-1",
                        "pocket_key": "invoices/eu",
                        "record_key": opposite_key,
                    },
                ),
                (
                    invoke(LEASE_ID, "consumer-1", "invoices/eu", opposite_key),
                    (action, LEASE_ID, "consumer-1", "invoices/eu", opposite_key),
                    b"",
                ),
            ),
            "mark_conflict",
            f"record is already marked {opposite_mark}",
        ),
    )


INTERACTIONS: tuple[Interaction, ...] = (
    # -------------------------------------------------------------- probes ---
    Interaction(
        description="healthz answers ok",
        states=(EMPTY,),
        method="GET",
        path="/healthz",
        body=None,
        status=HTTPStatus.OK,
        reply="ok",
        call=lambda client: client.healthz(),
        result=HealthStatus(ok=True),
        command=("healthz",),
        answer={"ok": True},
    ),
    Interaction(
        description="readyz answers ready",
        states=(EMPTY,),
        method="GET",
        path="/readyz",
        body=None,
        status=HTTPStatus.NO_CONTENT,
        reply=None,
        call=lambda client: client.readyz(),
        result=ReadinessStatus(ready=True),
        command=("readyz",),
        answer={"ready": True},
    ),
    # ---------------------------------------------------- PUT /records/{*} ---
    Interaction(
        description="publish creates a record",
        states=(EMPTY,),
        method="PUT",
        path="/records/invoices/eu/7",
        body={"rank": 1, "payload": "c2VuZA=="},
        status=HTTPStatus.OK,
        reply={"outcome": "created"},
        call=lambda client: client.publish("invoices/eu", "7", 1, b"send"),
        result=PublishOutcome.CREATED,
        command=("publish", "invoices/eu", "7", "--rank", "1"),
        stdin=b"send",
        answer={"outcome": "created"},
    ),
    Interaction(
        description="publish adds a new_key to an existing pocket",
        states=(EMPTY, queued(SPECIAL_STORED_RECORD)),
        method="PUT",
        path=f"/records/{SPECIAL_POCKET_PATH}/k%252F%3F",
        body={"rank": 5, "payload": ""},
        status=HTTPStatus.OK,
        reply={"outcome": "new_key"},
        call=lambda client: client.publish(SPECIAL_POCKET, "k%2F?", 5, b""),
        result=PublishOutcome.NEW_KEY,
        command=("publish", SPECIAL_POCKET, "k%2F?", "--rank", "5"),
        answer={"outcome": "new_key"},
    ),
    Interaction(
        description="publish supersedes a lower-ranked record",
        states=(EMPTY, queued(SPECIAL_STORED_RECORD)),
        method="PUT",
        path=f"/records/{SPECIAL_POCKET_PATH}/k",
        body={"rank": MAX_RANK, "payload": "/wA="},
        status=HTTPStatus.OK,
        reply={"outcome": "superseded"},
        call=lambda client: client.publish(SPECIAL_POCKET, "k", MAX_RANK, b"\xff\x00"),
        result=PublishOutcome.SUPERSEDED,
        command=("publish", SPECIAL_POCKET, "k", "--rank", str(MAX_RANK)),
        stdin=b"\xff\x00",
        answer={"outcome": "superseded"},
    ),
    Interaction(
        description="publish marks a lower rank as stale",
        states=(EMPTY, queued(SPECIAL_STORED_RECORD)),
        method="PUT",
        path=f"/records/{SPECIAL_POCKET_PATH}/k",
        body={"rank": MIN_RANK, "payload": ""},
        status=HTTPStatus.OK,
        reply={"outcome": "stale"},
        call=lambda client: client.publish(SPECIAL_POCKET, "k", MIN_RANK, b""),
        result=PublishOutcome.STALE,
        command=("publish", SPECIAL_POCKET, "k", "--rank", str(MIN_RANK)),
        answer={"outcome": "stale"},
    ),
    _refusal_interaction(
        _request_template(
            "publish refuses an equal rank",
            (EMPTY, queued(README_RECORD_7, README_RECORD_8)),
            ("PUT", "/records/invoices/eu/7", {"rank": 1, "payload": "c2VuZCBhZ2Fpbg=="}),
            (
                lambda client: client.publish("invoices/eu", "7", 1, b"send again"),
                ("publish", "invoices/eu", "7", "--rank", "1"),
                b"send again",
            ),
        ),
        "equal_rank",
        "record already exists at rank 1",
    ),
    _refusal_interaction(
        _request_template(
            "publish refuses a record key containing a slash",
            (EMPTY,),
            ("PUT", "/records/a/b%2Fc", {"rank": 1, "payload": ""}),
            (
                lambda client: client.publish("a", "b/c", 1, b""),
                ("publish", "a", "b/c", "--rank", "1"),
                b"",
            ),
        ),
        "bad_request",
        "invalid record key",
    ),
    _refusal_interaction(
        _request_template(
            "publish refuses a body over max_body_bytes",
            (empty_queue(MAX_BODY_BYTES),),
            ("PUT", "/records/a/k", {"rank": 1, "payload": OVERSIZE_B64}),
            (
                lambda client: client.publish("a", "k", 1, OVERSIZE_PAYLOAD),
                ("publish", "a", "k", "--rank", "1"),
                OVERSIZE_PAYLOAD,
            ),
        ),
        "body_too_large",
        "request body too large",
    ),
    # --------------------------------------------------------- POST /records ---
    Interaction(
        description="publish-batch publishes the README's two records",
        states=(EMPTY,),
        method="POST",
        path="/records",
        body={"records": [README_RECORD_7, README_RECORD_8]},
        status=HTTPStatus.OK,
        reply={"outcomes": ["created", "new_key"]},
        call=lambda client: client.publish_batch(
            [
                PublishRecord("invoices/eu", "7", 1, b"send"),
                PublishRecord("invoices/eu", "8", 1, b"\xff"),
            ]
        ),
        result=BatchPublishResult((BatchPublishOutcome.CREATED, BatchPublishOutcome.NEW_KEY)),
        command=("publish-batch",),
        stdin=jsonl([README_RECORD_7, README_RECORD_8]),
        answer={"outcomes": ["created", "new_key"]},
    ),
    Interaction(
        description="publish-batch returns all five outcomes",
        states=(EMPTY,),
        method="POST",
        path="/records",
        body={"records": ALL_FIVE_BATCH_ROWS},
        status=HTTPStatus.OK,
        reply={"outcomes": ["created", "new_key", "superseded", "stale", "equal_rank"]},
        call=lambda client: client.publish_batch(
            [
                PublishRecord("b", "k", 1, b""),
                PublishRecord("b", "k2", 1, b""),
                PublishRecord("b", "k", MAX_RANK, b""),
                PublishRecord("b", "k", 1, b""),
                PublishRecord("b", "k2", 1, b""),
            ]
        ),
        result=BatchPublishResult(
            (
                BatchPublishOutcome.CREATED,
                BatchPublishOutcome.NEW_KEY,
                BatchPublishOutcome.SUPERSEDED,
                BatchPublishOutcome.STALE,
                BatchPublishOutcome.EQUAL_RANK,
            )
        ),
        command=("publish-batch",),
        stdin=jsonl(ALL_FIVE_BATCH_ROWS),
        exit_code=6,
        answer={"outcomes": ["created", "new_key", "superseded", "stale", "equal_rank"]},
    ),
    _refusal_interaction(
        _request_template(
            "publish-batch refuses a dot-dot record key in the second row",
            (EMPTY,),
            ("POST", "/records", {"records": BAD_BATCH_ROWS}),
            (
                lambda client: client.publish_batch(
                    [PublishRecord("good", "k", 1, b""), PublishRecord("a", "..", 1, b"")]
                ),
                ("publish-batch",),
                jsonl(BAD_BATCH_ROWS),
            ),
        ),
        "bad_request",
        "row 2: invalid record key",
    ),
    _refusal_interaction(
        _request_template(
            "publish-batch refuses a body over max_body_bytes",
            (empty_queue(MAX_BODY_BYTES),),
            ("POST", "/records", {"records": OVERSIZE_BATCH_ROWS}),
            (
                lambda client: client.publish_batch(
                    [PublishRecord("a", "k", 1, OVERSIZE_PAYLOAD)]
                ),
                ("publish-batch",),
                jsonl(OVERSIZE_BATCH_ROWS),
            ),
        ),
        "body_too_large",
        "request body too large",
    ),
    # ------------------------------------------ POST /consumers/{id}/pull ---
    Interaction(
        description="pull returns a batch of two records",
        states=(EMPTY, queued(README_RECORD_7, README_RECORD_8)),
        method="POST",
        path="/consumers/consumer-1/pull",
        body={"limit": 10},
        status=HTTPStatus.OK,
        reply={
            "outcome": "batch",
            "lease_id": lease_id_matcher(),
            "pocket_key": "invoices/eu",
            "expires_at": match.int(9),
            "records": [README_PULLED_7, README_PULLED_8],
        },
        call=lambda client: client.pull("consumer-1", 10),
        result=Batch(
            LeaseId(LEASE_ID),
            "invoices/eu",
            9,
            (PulledRecord("7", 1, b"send"), PulledRecord("8", 1, b"\xff")),
        ),
        command=("pull", "consumer-1", "--limit", "10"),
        answer={
            "outcome": "batch",
            "lease_id": LEASE_ID,
            "pocket_key": "invoices/eu",
            "expires_at": 9,
            "records": [README_PULLED_7, README_PULLED_8],
        },
    ),
    Interaction(
        description="pull returns a batch of one record",
        states=(EMPTY, queued(README_RECORD_7)),
        method="POST",
        path="/consumers/consumer-1/pull",
        body={"limit": 10},
        status=HTTPStatus.OK,
        reply={
            "outcome": "batch",
            "lease_id": lease_id_matcher(),
            "pocket_key": "invoices/eu",
            "expires_at": match.int(9),
            "records": [README_PULLED_7],
        },
        call=lambda client: client.pull("consumer-1", 10),
        result=Batch(LeaseId(LEASE_ID), "invoices/eu", 9, (PulledRecord("7", 1, b"send"),)),
        command=("pull", "consumer-1", "--limit", "10"),
        answer={
            "outcome": "batch",
            "lease_id": LEASE_ID,
            "pocket_key": "invoices/eu",
            "expires_at": 9,
            "records": [README_PULLED_7],
        },
    ),
    Interaction(
        description="pull returns a batch for a consumer id with a slash",
        states=(EMPTY, queued(SLASH_CONSUMER_RECORD)),
        method="POST",
        path="/consumers/c%2F1/pull",
        body={"limit": 10},
        status=HTTPStatus.OK,
        reply={
            "outcome": "batch",
            "lease_id": lease_id_matcher(),
            "pocket_key": "a",
            "expires_at": match.int(9),
            "records": [{"record_key": "k", "rank": 1, "payload": "/wA="}],
        },
        call=lambda client: client.pull("c/1", 10),
        result=Batch(LeaseId(LEASE_ID), "a", 9, (PulledRecord("k", 1, b"\xff\x00"),)),
        command=("pull", "c/1", "--limit", "10"),
        answer={
            "outcome": "batch",
            "lease_id": LEASE_ID,
            "pocket_key": "a",
            "expires_at": 9,
            "records": [{"record_key": "k", "rank": 1, "payload": "/wA="}],
        },
    ),
    Interaction(
        description="pull answers no_pocket when the queue is empty",
        states=(EMPTY,),
        method="POST",
        path="/consumers/consumer-1/pull",
        body={"limit": 10},
        status=HTTPStatus.OK,
        reply={"outcome": "no_pocket"},
        call=lambda client: client.pull("consumer-1", 10),
        result=NoPocket(),
        command=("pull", "consumer-1", "--limit", "10"),
        exit_code=4,
        answer={"outcome": "no_pocket"},
    ),
    Interaction(
        description="pull answers nothing_claimed at limit 0 on an empty queue",
        states=(EMPTY,),
        method="POST",
        path="/consumers/consumer-1/pull",
        body={"limit": 0},
        status=HTTPStatus.OK,
        reply={"outcome": "nothing_claimed"},
        call=lambda client: client.pull("consumer-1", 0),
        result=NothingClaimed(),
        command=("pull", "consumer-1", "--limit", "0"),
        exit_code=7,
        answer={"outcome": "nothing_claimed"},
    ),
    Interaction(
        description="pull answers nothing_claimed at limit 0 with a pocket queued",
        states=(EMPTY, queued(README_RECORD_7)),
        method="POST",
        path="/consumers/consumer-1/pull",
        body={"limit": 0},
        status=HTTPStatus.OK,
        reply={"outcome": "nothing_claimed"},
        call=lambda client: client.pull("consumer-1", 0),
        result=NothingClaimed(),
        command=("pull", "consumer-1", "--limit", "0"),
        exit_code=7,
        answer={"outcome": "nothing_claimed"},
    ),
    Interaction(
        description="pull extends a lease with an empty batch at limit 0",
        states=(EMPTY, queued(README_RECORD_7), leased("consumer-1", 10)),
        method="POST",
        path="/consumers/consumer-1/pull",
        body={"limit": 0},
        status=HTTPStatus.OK,
        reply={
            "outcome": "batch",
            "lease_id": lease_id_matcher(),
            "pocket_key": "invoices/eu",
            "expires_at": match.int(9),
            "records": [],
        },
        call=lambda client: client.pull("consumer-1", 0),
        result=Batch(LeaseId(LEASE_ID), "invoices/eu", 9, ()),
        command=("pull", "consumer-1", "--limit", "0"),
        answer={
            "outcome": "batch",
            "lease_id": LEASE_ID,
            "pocket_key": "invoices/eu",
            "expires_at": 9,
            "records": [],
        },
    ),
    Interaction(
        description="pull returns an empty batch when every record of the pocket is held",
        states=(EMPTY, queued(README_RECORD_7), leased("consumer-1", 10)),
        method="POST",
        path="/consumers/consumer-1/pull",
        body={"limit": 10},
        status=HTTPStatus.OK,
        reply={
            "outcome": "batch",
            "lease_id": lease_id_matcher(),
            "pocket_key": "invoices/eu",
            "expires_at": match.int(9),
            "records": [],
        },
        call=lambda client: client.pull("consumer-1", 10),
        result=Batch(LeaseId(LEASE_ID), "invoices/eu", 9, ()),
        command=("pull", "consumer-1", "--limit", "10"),
        answer={
            "outcome": "batch",
            "lease_id": LEASE_ID,
            "pocket_key": "invoices/eu",
            "expires_at": 9,
            "records": [],
        },
    ),
    # ------------------------------------------ GET /consumers/{id}/lease ---
    Interaction(
        description="lease returns the README's unsettled record",
        states=(EMPTY, queued(README_RECORD_7), leased("consumer-1", 10)),
        method="GET",
        path="/consumers/consumer-1/lease",
        body=None,
        status=HTTPStatus.OK,
        reply={
            "lease_id": lease_id_matcher(),
            "pocket_key": "invoices/eu",
            "expires_at": match.int(9),
            "records": [{**README_PULLED_7, "mark": "unsettled"}],
        },
        call=lambda client: client.get_lease("consumer-1"),
        result=Lease(
            LeaseId(LEASE_ID),
            "invoices/eu",
            9,
            (HeldRecord("7", 1, b"send", Mark.UNSETTLED),),
        ),
        command=("lease", "consumer-1"),
        answer={
            "lease": {
                "lease_id": LEASE_ID,
                "pocket_key": "invoices/eu",
                "expires_at": 9,
                "records": [{**README_PULLED_7, "mark": "unsettled"}],
            }
        },
    ),
    Interaction(
        description="lease returns one record of each mark",
        states=(
            EMPTY,
            queued(*MARK_RECORDS),
            leased("c/1", 10),
            marked("c/1", "invoices/eu", "acked", "acked"),
            marked("c/1", "invoices/eu", "nacked", "nacked"),
        ),
        method="GET",
        path="/consumers/c%2F1/lease",
        body=None,
        status=HTTPStatus.OK,
        reply={
            "lease_id": lease_id_matcher(),
            "pocket_key": "invoices/eu",
            "expires_at": match.int(9),
            "records": [
                {"record_key": "acked", "rank": 1, "payload": "/wA=", "mark": "acked"},
                {"record_key": "nacked", "rank": 2, "payload": "", "mark": "nacked"},
                {"record_key": "unsettled", "rank": 3, "payload": "bGF0ZXI=", "mark": "unsettled"},
            ],
        },
        call=lambda client: client.get_lease("c/1"),
        result=Lease(
            LeaseId(LEASE_ID),
            "invoices/eu",
            9,
            (
                HeldRecord("acked", 1, b"\xff\x00", Mark.ACKED),
                HeldRecord("nacked", 2, b"", Mark.NACKED),
                HeldRecord("unsettled", 3, b"later", Mark.UNSETTLED),
            ),
        ),
        command=("lease", "c/1"),
        answer={
            "lease": {
                "lease_id": LEASE_ID,
                "pocket_key": "invoices/eu",
                "expires_at": 9,
                "records": [
                    {"record_key": "acked", "rank": 1, "payload": "/wA=", "mark": "acked"},
                    {"record_key": "nacked", "rank": 2, "payload": "", "mark": "nacked"},
                    {
                        "record_key": "unsettled",
                        "rank": 3,
                        "payload": "bGF0ZXI=",
                        "mark": "unsettled",
                    },
                ],
            }
        },
    ),
    Interaction(
        description="lease answers 204 when the consumer has no lease",
        states=(EMPTY,),
        method="GET",
        path="/consumers/consumer-1/lease",
        body=None,
        status=HTTPStatus.NO_CONTENT,
        reply=None,
        call=lambda client: client.get_lease("consumer-1"),
        result=None,
        command=("lease", "consumer-1"),
        exit_code=5,
        answer={"lease": None},
    ),
    # --------------------------------------- POST /leases/{id}/ack & /nack ---
    *_mark_rows("ack"),
    *_mark_rows("nack"),
    # --------------------------------------------- POST /leases/{id}/renew ---
    Interaction(
        description="renew extends an active lease",
        states=(EMPTY, queued(README_RECORD_7), leased("consumer-1", 10)),
        method="POST",
        path=lease_path("renew"),
        body={"consumer_id": "consumer-1"},
        status=HTTPStatus.OK,
        reply={"expires_at": match.int(9)},
        call=lambda client: client.renew(LEASE_ID, "consumer-1"),
        result=RenewResult(9),
        command=("renew", LEASE_ID, "consumer-1"),
        answer={"expires_at": 9},
    ),
    _refusal_interaction(
        _request_template(
            "renew refuses a lease id that was never granted",
            (EMPTY,),
            ("POST", f"/leases/{NEVER_GRANTED}/renew", {"consumer_id": "other"}),
            (
                lambda client: client.renew(NEVER_GRANTED, "other"),
                ("renew", NEVER_GRANTED, "other"),
                b"",
            ),
        ),
        "lease_not_active",
        "lease is not active",
    ),
    _refusal_interaction(
        _request_template(
            "renew refuses a released lease",
            (EMPTY, queued(README_RECORD_7), leased("consumer-1", 10), released("consumer-1")),
            ("POST", lease_path("renew"), {"consumer_id": "consumer-1"}),
            (
                lambda client: client.renew(LEASE_ID, "consumer-1"),
                ("renew", LEASE_ID, "consumer-1"),
                b"",
            ),
        ),
        "lease_not_active",
        "lease is not active",
    ),
    _refusal_interaction(
        _request_template(
            "renew refuses a lease held by another consumer",
            (EMPTY, queued(README_RECORD_7), leased("consumer-1", 10)),
            ("POST", lease_path("renew"), {"consumer_id": "other"}),
            (
                lambda client: client.renew(LEASE_ID, "other"),
                ("renew", LEASE_ID, "other"),
                b"",
            ),
        ),
        "lease_not_yours",
        "lease belongs to another consumer",
    ),
    # ------------------------------------------- POST /leases/{id}/release ---
    Interaction(
        description="release ends a lease as idle when both README records are marked",
        states=(
            EMPTY,
            queued(README_RECORD_7, README_RECORD_8),
            leased("consumer-1", 10),
            marked("consumer-1", "invoices/eu", "7", "acked"),
            marked("consumer-1", "invoices/eu", "8", "nacked"),
        ),
        method="POST",
        path=lease_path("release"),
        body={"consumer_id": "consumer-1"},
        status=HTTPStatus.OK,
        reply={"pocket": "idle", "lease_id": lease_id_matcher()},
        call=lambda client: client.release(LEASE_ID, "consumer-1"),
        result=ReleaseResult(PocketFate.IDLE, LeaseId(LEASE_ID)),
        command=("release", LEASE_ID, "consumer-1"),
        answer={"pocket": "idle", "lease_id": LEASE_ID},
    ),
    Interaction(
        description="release ends a lease as idle when its only record is acked",
        states=(
            EMPTY,
            queued(README_RECORD_7),
            leased("consumer-1", 10),
            marked("consumer-1", "invoices/eu", "7", "acked"),
        ),
        method="POST",
        path=lease_path("release"),
        body={"consumer_id": "consumer-1"},
        status=HTTPStatus.OK,
        reply={"pocket": "idle", "lease_id": lease_id_matcher()},
        call=lambda client: client.release(LEASE_ID, "consumer-1"),
        result=ReleaseResult(PocketFate.IDLE, LeaseId(LEASE_ID)),
        command=("release", LEASE_ID, "consumer-1"),
        answer={"pocket": "idle", "lease_id": LEASE_ID},
    ),
    Interaction(
        description="release ends a lease as queued when a record is unsettled",
        states=(
            EMPTY,
            queued(README_RECORD_7, README_RECORD_8),
            leased("consumer-1", 10),
            marked("consumer-1", "invoices/eu", "7", "acked"),
        ),
        method="POST",
        path=lease_path("release"),
        body={"consumer_id": "consumer-1"},
        status=HTTPStatus.OK,
        reply={"pocket": "queued", "lease_id": lease_id_matcher()},
        call=lambda client: client.release(LEASE_ID, "consumer-1"),
        result=ReleaseResult(PocketFate.QUEUED, LeaseId(LEASE_ID)),
        command=("release", LEASE_ID, "consumer-1"),
        answer={"pocket": "queued", "lease_id": LEASE_ID},
    ),
    _refusal_interaction(
        _request_template(
            "release refuses a lease id that was never granted",
            (EMPTY,),
            ("POST", f"/leases/{NEVER_GRANTED}/release", {"consumer_id": "other"}),
            (
                lambda client: client.release(NEVER_GRANTED, "other"),
                ("release", NEVER_GRANTED, "other"),
                b"",
            ),
        ),
        "lease_not_active",
        "lease is not active",
    ),
    _refusal_interaction(
        _request_template(
            "release refuses a released lease",
            (EMPTY, queued(README_RECORD_7), leased("consumer-1", 10), released("consumer-1")),
            ("POST", lease_path("release"), {"consumer_id": "consumer-1"}),
            (
                lambda client: client.release(LEASE_ID, "consumer-1"),
                ("release", LEASE_ID, "consumer-1"),
                b"",
            ),
        ),
        "lease_not_active",
        "lease is not active",
    ),
    _refusal_interaction(
        _request_template(
            "release refuses a lease held by another consumer",
            (EMPTY, queued(README_RECORD_7), leased("consumer-1", 10)),
            ("POST", lease_path("release"), {"consumer_id": "other"}),
            (
                lambda client: client.release(LEASE_ID, "other"),
                ("release", LEASE_ID, "other"),
                b"",
            ),
        ),
        "lease_not_yours",
        "lease belongs to another consumer",
    ),
)

BY_DESCRIPTION: dict[str, Interaction] = {row.description: row for row in INTERACTIONS}


def build_pact(rows: Iterable[Interaction] = INTERACTIONS) -> Pact:
    """Build a Pact V4 specification containing `rows`, rejecting duplicate descriptions."""
    row_list = tuple(rows)
    seen: set[str] = set()
    for row in row_list:
        if row.description in seen:
            msg = f"Duplicate interaction description: {row.description!r}"
            raise ValueError(msg)
        seen.add(row.description)

    pact = Pact(CONSUMER, PROVIDER).with_specification("V4")
    for row in row_list:
        interaction = pact.upon_receiving(row.description)
        for state_name, params in row.states:
            if params is None:
                interaction.given(state_name)
            else:
                interaction.given(state_name, params)
        interaction.with_request(row.method, row.path)
        if row.body is not None:
            interaction.with_body(row.body, content_type="application/json")
        interaction.will_respond_with(row.status)
        if isinstance(row.reply, str):
            interaction.with_body(row.reply, content_type="text/plain; charset=utf-8")
        elif row.reply is not None:
            interaction.with_body(row.reply, content_type="application/json")
    return pact


def render_contract(rows: Iterable[Interaction] = INTERACTIONS) -> str:
    """Render `rows` to canonical indented Pact V4 JSON without `metadata.pactRust`."""
    row_list = tuple(rows)
    pact = build_pact(row_list)
    with tempfile.TemporaryDirectory() as tmpdir:
        pact.write_file(tmpdir, overwrite=True)
        raw = (Path(tmpdir) / PACT_FILENAME).read_text(encoding="utf-8")
    data: dict[str, object] = json.loads(raw)
    interactions = data.get("interactions")
    if not isinstance(interactions, list) or len(interactions) != len(row_list):
        found: object = (
            len(interactions) if isinstance(interactions, list) else type(interactions).__name__
        )
        msg = f"Expected {len(row_list)} interactions in written pact, got {found}"
        raise RuntimeError(msg)
    metadata = data.get("metadata")
    if isinstance(metadata, dict):
        metadata.pop("pactRust", None)
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write_contract(path: Path = CONTRACT_PATH) -> Path:
    """Write the rendered Pact contract to `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_contract(), encoding="utf-8")
    return path


if __name__ == "__main__":
    write_contract()
