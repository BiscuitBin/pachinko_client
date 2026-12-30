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
from urllib.parse import quote

from pact import Pact, generate, match
from pact.match.matcher import AbstractMatcher, GenericMatcher

import pachinko_client as pc
from pachinko_client import PachinkoClient, PublishRecord, RefusalError
from routes import LEASE_ID, OTHER_LEASE_ID, REFUSALS

os.environ["PACT_DO_NOT_TRACK"] = "true"

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTRACT_PATH = REPO_ROOT / "pacts" / "pachinko-client-pachinko.json"
CONSUMER, PROVIDER = "pachinko-client", "pachinko"
PACT_FILENAME = f"{CONSUMER}-{PROVIDER}.json"

UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
UUID_REGEX = f"^{UUID_PATTERN}$"
SECOND_LEASE_ID = "0197c2f0-0000-7000-8000-000000000003"  # Second valid UUIDv7.
SECOND_EXPIRES_AT = 42
NEVER_GRANTED = OTHER_LEASE_ID  # Well-formed UUIDv4 that no provider state ever grants.

C1, POCKET, SPECIAL_POCKET = "consumer-1", "invoices/eu", "jobs/é ?/1"
MAX_BODY_BYTES = 1024
OVERSIZE = bytes(MAX_BODY_BYTES)
MIN_RANK, MAX_RANK = -(2**63), 2**63 - 1

State = tuple[str, dict[str, object] | None]
LeaseAction = Literal["ack", "nack", "renew", "release"]
EMPTY: State = ("the queue is empty", None)
EMPTY_SMALL: State = ("the queue is empty", {"max_body_bytes": MAX_BODY_BYTES})

REFUSAL_BY_CODE: dict[str, tuple[int, type[RefusalError], int]] = {
    code: (status, getattr(pc, error_name), exit_code)
    for code, status, error_name, exit_code in REFUSALS
}
REFUSAL_MESSAGES = {
    "bad_request": "invalid record key",
    "equal_rank": "record already exists at rank 1",
    "lease_not_active": "lease is not active",
    "lease_not_yours": "lease belongs to another consumer",
    "record_not_held": "record is not held under this lease",
    "body_too_large": "request body too large",
}


@dataclass(frozen=True, slots=True)
class Request:
    """One wire request, its library call, and its CLI command."""

    method: str
    path: str
    body: dict[str, object] | None
    call: Callable[[PachinkoClient], Awaitable[object]]
    command: tuple[str, ...]
    stdin: bytes = b""
    state_lease_path: bool = False


@dataclass(frozen=True, slots=True)
class Answer:
    """One wire reply, its library result or error, and its CLI output and exit code."""

    status: int
    reply: str | dict[str, object] | None
    result: object
    printed: dict[str, object]
    error: type[RefusalError] | None = None
    exit_code: int = 0


@dataclass(frozen=True, slots=True)
class Interaction:
    """One contract interaction: description, provider states, request, and answer."""

    description: str
    states: tuple[State, ...]
    request: Request
    answer: Answer


def _enc(segment: str) -> str:
    return quote(segment, safe="-._~")


def _b64(payload: bytes) -> str:
    return base64.b64encode(payload).decode("ascii")


def _wire_record(rec: PublishRecord, mark: str | None = None) -> dict[str, object]:
    out: dict[str, object] = {
        "record_key": rec.record_key,
        "rank": rec.rank,
        "payload": _b64(rec.payload),
    }
    return out | {"mark": mark} if mark is not None else out


def _wire_row(rec: PublishRecord) -> dict[str, object]:
    return {"pocket_key": rec.pocket_key, **_wire_record(rec)}


def _queued(*records: PublishRecord) -> State:
    return ("records are queued", {"records": [_wire_row(r) for r in records]})


def _leased(consumer_id: str, limit: int = 10) -> State:
    return ("a consumer holds a lease", {"consumer_id": consumer_id, "limit": limit})


def _marked(consumer_id: str, pocket_key: str, record_key: str, mark: str) -> State:
    return (
        "a held record is marked",
        {
            "consumer_id": consumer_id,
            "pocket_key": pocket_key,
            "record_key": record_key,
            "mark": mark,
        },
    )


def _released(consumer_id: str) -> State:
    return ("the lease is released", {"consumer_id": consumer_id})


def _lease_path_matcher(path: str) -> AbstractMatcher[object]:
    action = path.rsplit("/", 1)[1]
    return GenericMatcher(
        "regex",
        path,
        regex=rf"^/leases/{UUID_PATTERN}/{action}$",
        generator=generate.provider_state(f"/leases/${{lease_id}}/{action}"),
    )


# ---------------------------------------------- request & answer builders ---


def publish(pocket_key: str, record_key: str, rank: int, payload: bytes = b"") -> Request:
    """Build a `PUT /records/{*name}` request."""
    pocket_path = "/".join(_enc(part) for part in pocket_key.split("/"))
    return Request(
        "PUT",
        f"/records/{pocket_path}/{_enc(record_key)}",
        {"rank": rank, "payload": _b64(payload)},
        lambda c: c.publish(pocket_key, record_key, rank, payload),
        ("publish", pocket_key, record_key, "--rank", str(rank)),
        payload,
    )


def publish_batch(*records: PublishRecord) -> Request:
    """Build a `POST /records` batch publish request."""
    rows = [_wire_row(r) for r in records]
    stdin = ("\n".join(json.dumps(r) for r in rows) + "\n").encode("utf-8")
    return Request(
        "POST",
        "/records",
        {"records": rows},
        lambda c: c.publish_batch(list(records)),
        ("publish-batch",),
        stdin,
    )


def pull(consumer_id: str, limit: int = 10) -> Request:
    """Build a `POST /consumers/{consumer_id}/pull` request."""
    return Request(
        "POST",
        f"/consumers/{_enc(consumer_id)}/pull",
        {"limit": limit},
        lambda c: c.acquire_lease(consumer_id, limit),
        ("pull", consumer_id, "--limit", str(limit)),
    )


def on_lease(action: LeaseAction, lease_id: str, consumer_id: str, *record_name: str) -> Request:
    """Build a lease action request: literal path on serve, generator in contract when leased."""
    body: dict[str, object] = {"consumer_id": consumer_id}
    if record_name:
        body["pocket_key"], body["record_key"] = record_name

    async def call(client: PachinkoClient) -> object:
        if action == "ack":
            return await client.ack(lease_id, consumer_id, record_name[0], record_name[1])
        if action == "nack":
            return await client.nack(lease_id, consumer_id, record_name[0], record_name[1])
        if action == "renew":
            return await client.renew(lease_id, consumer_id)
        return await client.release(lease_id, consumer_id)

    return Request(
        "POST",
        f"/leases/{lease_id}/{action}",
        body,
        call,
        (action, lease_id, consumer_id, *record_name),
        state_lease_path=lease_id != NEVER_GRANTED,
    )


def _read_lease(consumer_id: str) -> Request:
    return Request(
        "GET",
        f"/consumers/{_enc(consumer_id)}/lease",
        None,
        lambda c: c.get_lease(consumer_id),
        ("lease", consumer_id),
    )


def refused(code: str, message: str | None = None) -> Answer:
    """Build a structured refusal answer from `routes.REFUSALS`."""
    status, error_cls, exit_code = REFUSAL_BY_CODE[code]
    text = REFUSAL_MESSAGES[code] if message is None else message
    return Answer(
        status,
        {"error": code, "message": match.type(text)},
        None,
        {"error": code, "status_code": status, "message": text},
        error=error_cls,
        exit_code=exit_code,
    )


def _published(outcome: str) -> Answer:
    return Answer(
        HTTPStatus.OK, {"outcome": outcome}, pc.PublishOutcome(outcome), {"outcome": outcome}
    )


def _batch_published(*outcomes: str) -> Answer:
    parsed = tuple(pc.BatchPublishOutcome(name) for name in outcomes)
    names = list(outcomes)
    return Answer(
        HTTPStatus.OK,
        {"outcomes": names},
        pc.BatchPublishResult(parsed),
        {"outcomes": names},
        exit_code=6 if "equal_rank" in outcomes else 0,
    )


def _batch_answer(
    pocket_key: str,
    *records: PublishRecord,
    consumer_id: str = C1,
    lease_id: str = LEASE_ID,
    expires_at: int = 9,
) -> Answer:
    base: dict[str, object] = {
        "outcome": "batch",
        "pocket_key": pocket_key,
        "records": [_wire_record(r) for r in records],
    }
    pulled = tuple(pc.PulledRecord(r.record_key, r.rank, r.payload) for r in records)
    return Answer(
        HTTPStatus.OK,
        {
            "lease_id": match.regex(lease_id, regex=UUID_REGEX),
            "expires_at": match.int(expires_at),
            **base,
        },
        pc.Batch(pc.LeaseId(lease_id), consumer_id, pocket_key, expires_at, pulled),
        {"lease_id": lease_id, "expires_at": expires_at, **base},
    )


def _lease_answer(
    pocket_key: str,
    *items: tuple[PublishRecord, str],
    consumer_id: str = C1,
    lease_id: str = LEASE_ID,
    expires_at: int = 9,
) -> Answer:
    base: dict[str, object] = {
        "pocket_key": pocket_key,
        "records": [_wire_record(r, m) for r, m in items],
    }
    held = tuple(pc.HeldRecord(r.record_key, r.rank, r.payload, pc.Mark(m)) for r, m in items)
    return Answer(
        HTTPStatus.OK,
        {
            "lease_id": match.regex(lease_id, regex=UUID_REGEX),
            "expires_at": match.int(expires_at),
            **base,
        },
        pc.Lease(pc.LeaseId(lease_id), consumer_id, pocket_key, expires_at, held),
        {"lease": {"lease_id": lease_id, "expires_at": expires_at, **base}},
    )


def _release_answer(fate: str) -> Answer:
    return Answer(
        HTTPStatus.OK,
        {"pocket": fate, "lease_id": match.regex(LEASE_ID, regex=UUID_REGEX)},
        pc.ReleaseResult(pc.PocketFate(fate), pc.LeaseId(LEASE_ID)),
        {"pocket": fate, "lease_id": LEASE_ID},
    )


MARKED = Answer(HTTPStatus.OK, {"expires_at": match.int(9)}, pc.MarkResult(9), {"expires_at": 9})
RENEWED = Answer(HTTPStatus.OK, {"expires_at": match.int(9)}, pc.RenewResult(9), {"expires_at": 9})
NO_POCKET = Answer(
    HTTPStatus.OK, {"outcome": "no_pocket"}, pc.NoPocket(), {"outcome": "no_pocket"}, exit_code=4
)
NOTHING_CLAIMED = Answer(
    HTTPStatus.OK,
    {"outcome": "nothing_claimed"},
    pc.NothingClaimed(),
    {"outcome": "nothing_claimed"},
    exit_code=7,
)


# -------------------------------------------------------- contract table ---

REC_7 = PublishRecord(POCKET, "7", 1, b"send")
REC_8 = PublishRecord(POCKET, "8", 1, b"\xff")
SPECIAL_REC = PublishRecord(SPECIAL_POCKET, "k", 5, b"\xff\x00")
SLASH_RECS = (
    PublishRecord("a", "z", 2, b"\xff\x00"),
    PublishRecord("a", "a", 1, b""),
    PublishRecord("a", "m", 3, b""),
)
ALL_FIVE = (
    PublishRecord("b", "k", 1, b""),
    PublishRecord("b", "k2", 1, b""),
    PublishRecord("b", "k", MAX_RANK, b""),
    PublishRecord("b", "k", 1, b""),
    PublishRecord("b", "k2", 1, b""),
)
MARK_ROWS = (
    PublishRecord(POCKET, "unsettled", 2, b"later"),
    PublishRecord(POCKET, "acked", 3, b"\xff\x00"),
    PublishRecord(POCKET, "nacked", 1, b""),
)
HELD_7 = (EMPTY, _queued(REC_7), _leased(C1))
RELEASED_7 = (*HELD_7, _released(C1))


def _mark_rows(action: Literal["ack", "nack"]) -> tuple[Interaction, ...]:
    same_mark, opp_mark = ("acked", "nacked") if action == "ack" else ("nacked", "acked")
    key, opp_key = ("7", "8") if action == "ack" else ("8", "7")
    same_rec, opp_rec = (REC_7, REC_8) if action == "ack" else (REC_8, REC_7)
    held_same = (EMPTY, _queued(same_rec), _leased(C1))
    held_opp = (EMPTY, _queued(opp_rec), _leased(C1), _marked(C1, POCKET, opp_key, opp_mark))
    return (
        Interaction(
            f"{action} marks a held record",
            (EMPTY, _queued(REC_7, REC_8), _leased(C1)),
            on_lease(action, LEASE_ID, C1, POCKET, key),
            MARKED,
        ),
        Interaction(
            f"{action} is idempotent when repeated",
            (*held_same, _marked(C1, POCKET, key, same_mark)),
            on_lease(action, LEASE_ID, C1, POCKET, key),
            MARKED,
        ),
        Interaction(
            f"{action} refuses a lease id that was never granted",
            (EMPTY,),
            on_lease(action, NEVER_GRANTED, "other", POCKET, "unknown"),
            refused("lease_not_active"),
        ),
        Interaction(
            f"{action} refuses a lease held by another consumer",
            held_same,
            on_lease(action, LEASE_ID, "other", POCKET, "unknown"),
            refused("lease_not_yours"),
        ),
        Interaction(
            f"{action} refuses an unknown record in the held pocket",
            held_same,
            on_lease(action, LEASE_ID, C1, POCKET, "unknown"),
            refused("record_not_held"),
        ),
        Interaction(
            f"{action} refuses empty pocket and record keys",
            held_same,
            on_lease(action, LEASE_ID, C1, "", ""),
            refused("record_not_held"),
        ),
        Interaction(
            f"{action} refuses a conflicting record key named in another pocket",
            held_opp,
            on_lease(action, LEASE_ID, C1, "other-pocket", opp_key),
            refused("record_not_held"),
        ),
        Interaction(
            f"{action} refuses a conflicting mark",
            held_opp,
            on_lease(action, LEASE_ID, C1, POCKET, opp_key),
            refused("mark_conflict", f"record is already marked {opp_mark}"),
        ),
    )


def _control_refusals(action: Literal["renew", "release"]) -> tuple[Interaction, ...]:
    return (
        Interaction(
            f"{action} refuses a lease id that was never granted",
            (EMPTY,),
            on_lease(action, NEVER_GRANTED, "other"),
            refused("lease_not_active"),
        ),
        Interaction(
            f"{action} refuses a released lease",
            RELEASED_7,
            on_lease(action, LEASE_ID, "other"),
            refused("lease_not_active"),
        ),
        Interaction(
            f"{action} refuses a lease held by another consumer",
            HELD_7,
            on_lease(action, LEASE_ID, "other"),
            refused("lease_not_yours"),
        ),
    )


INTERACTIONS: tuple[Interaction, ...] = (
    # Probes.
    Interaction(
        "healthz answers ok",
        (EMPTY,),
        Request("GET", "/healthz", None, lambda c: c.healthz(), ("healthz",)),
        Answer(HTTPStatus.OK, "ok", pc.HealthStatus(ok=True), {"ok": True}),
    ),
    Interaction(
        "readyz answers ready",
        (EMPTY,),
        Request("GET", "/readyz", None, lambda c: c.readyz(), ("readyz",)),
        Answer(HTTPStatus.NO_CONTENT, None, pc.ReadinessStatus(ready=True), {"ready": True}),
    ),
    # Single publish.
    Interaction(
        "publish creates a record",
        (EMPTY,),
        publish(POCKET, "7", 1, b"send"),
        _published("created"),
    ),
    Interaction(
        "publish adds a new_key to an existing pocket",
        (EMPTY, _queued(SPECIAL_REC)),
        publish(SPECIAL_POCKET, "k%2F?", 5),
        _published("new_key"),
    ),
    Interaction(
        "publish supersedes a lower-ranked record",
        (EMPTY, _queued(SPECIAL_REC)),
        publish(SPECIAL_POCKET, "k", MAX_RANK, b"\xff\x00"),
        _published("superseded"),
    ),
    Interaction(
        "publish marks a lower rank as stale",
        (EMPTY, _queued(SPECIAL_REC)),
        publish(SPECIAL_POCKET, "k", MIN_RANK),
        _published("stale"),
    ),
    Interaction(
        "publish refuses an equal rank",
        (EMPTY, _queued(REC_7, REC_8)),
        publish(POCKET, "7", 1, b"send again"),
        refused("equal_rank"),
    ),
    Interaction(
        "publish refuses a record key containing a slash",
        (EMPTY,),
        publish("a", "b/c", 1),
        refused("bad_request"),
    ),
    Interaction(
        "publish refuses a body over max_body_bytes",
        (EMPTY_SMALL,),
        publish("a", "b/c", 1, OVERSIZE),
        refused("body_too_large"),
    ),
    # Batch publish.
    Interaction(
        "publish-batch publishes the README's two records",
        (EMPTY,),
        publish_batch(REC_7, REC_8),
        _batch_published("created", "new_key"),
    ),
    Interaction(
        "publish-batch returns all five outcomes",
        (EMPTY,),
        publish_batch(*ALL_FIVE),
        _batch_published("created", "new_key", "superseded", "stale", "equal_rank"),
    ),
    Interaction(
        "publish-batch refuses a dot-dot record key in the second row",
        (EMPTY,),
        publish_batch(PublishRecord("good", "k", 1, b""), PublishRecord("a", "..", 1, b"")),
        refused("bad_request", "row 2: invalid record key"),
    ),
    Interaction(
        "publish-batch refuses a body over max_body_bytes",
        (EMPTY_SMALL,),
        publish_batch(PublishRecord("a", "..", 1, OVERSIZE)),
        refused("body_too_large"),
    ),
    # Pull.
    Interaction(
        "pull returns a batch of two records",
        (EMPTY, _queued(REC_7, REC_8)),
        pull(C1, 10),
        _batch_answer(POCKET, REC_7, REC_8),
    ),
    Interaction(
        "pull returns a batch of one record",
        (EMPTY, _queued(REC_7)),
        pull(C1, 10),
        _batch_answer(POCKET, REC_7),
    ),
    Interaction(
        "pull returns a batch for a consumer id with a slash",
        (EMPTY, _queued(*SLASH_RECS)),
        pull("c/1", 10),
        _batch_answer(
            "a",
            *SLASH_RECS,
            consumer_id="c/1",
            lease_id=SECOND_LEASE_ID,
            expires_at=SECOND_EXPIRES_AT,
        ),
    ),
    Interaction(
        "pull answers no_pocket when the queue is empty", (EMPTY,), pull(C1, 10), NO_POCKET
    ),
    Interaction(
        "pull answers nothing_claimed at limit 0 on an empty queue",
        (EMPTY,),
        pull(C1, 0),
        NOTHING_CLAIMED,
    ),
    Interaction(
        "pull answers nothing_claimed at limit 0 with a pocket queued",
        (EMPTY, _queued(REC_7)),
        pull(C1, 0),
        NOTHING_CLAIMED,
    ),
    Interaction(
        "pull extends a lease with an empty batch at limit 0",
        (EMPTY, _queued(REC_7, REC_8), _leased(C1, 1)),
        pull(C1, 0),
        _batch_answer(POCKET),
    ),
    Interaction(
        "pull returns an empty batch when every record of the pocket is held",
        HELD_7,
        pull(C1, 10),
        _batch_answer(POCKET),
    ),
    # Lease read.
    Interaction(
        "lease returns the README's unsettled record",
        HELD_7,
        _read_lease(C1),
        _lease_answer(POCKET, (REC_7, "unsettled")),
    ),
    Interaction(
        "lease returns one record of each mark",
        (
            EMPTY,
            _queued(*MARK_ROWS),
            _leased("c/1"),
            _marked("c/1", POCKET, "acked", "acked"),
            _marked("c/1", POCKET, "nacked", "nacked"),
        ),
        _read_lease("c/1"),
        _lease_answer(
            POCKET,
            (MARK_ROWS[0], "unsettled"),
            (MARK_ROWS[1], "acked"),
            (MARK_ROWS[2], "nacked"),
            consumer_id="c/1",
            lease_id=SECOND_LEASE_ID,
            expires_at=SECOND_EXPIRES_AT,
        ),
    ),
    Interaction(
        "lease answers 204 when the consumer has no lease",
        (EMPTY,),
        _read_lease(C1),
        Answer(HTTPStatus.NO_CONTENT, None, None, {"lease": None}, exit_code=5),
    ),
    # Ack and nack.
    *_mark_rows("ack"),
    *_mark_rows("nack"),
    # Renew.
    Interaction("renew extends an active lease", HELD_7, on_lease("renew", LEASE_ID, C1), RENEWED),
    *_control_refusals("renew"),
    # Release.
    Interaction(
        "release ends a lease as idle when both README records are marked",
        (
            EMPTY,
            _queued(REC_7, REC_8),
            _leased(C1),
            _marked(C1, POCKET, "7", "acked"),
            _marked(C1, POCKET, "8", "nacked"),
        ),
        on_lease("release", LEASE_ID, C1),
        _release_answer("idle"),
    ),
    Interaction(
        "release ends a lease as idle when its only record is acked",
        (*HELD_7, _marked(C1, POCKET, "7", "acked")),
        on_lease("release", LEASE_ID, C1),
        _release_answer("idle"),
    ),
    Interaction(
        "release ends a lease as queued when a record is unsettled",
        (EMPTY, _queued(REC_7, REC_8), _leased(C1), _marked(C1, POCKET, "7", "acked")),
        on_lease("release", LEASE_ID, C1),
        _release_answer("queued"),
    ),
    *_control_refusals("release"),
)

BY_DESCRIPTION: dict[str, Interaction] = {row.description: row for row in INTERACTIONS}


# ----------------------------------------------------------- Pact output ---


def build_pact(rows: Iterable[Interaction] = INTERACTIONS, *, for_contract: bool = False) -> Pact:
    """Build a Pact V4 specification; serve exact paths by default, generators for the contract."""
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
        path: str | AbstractMatcher[object] = (
            _lease_path_matcher(row.request.path)
            if for_contract and row.request.state_lease_path
            else row.request.path
        )
        interaction.with_request(row.request.method, path)
        if row.request.body is not None:
            interaction.with_body(row.request.body, content_type="application/json")
        interaction.will_respond_with(row.answer.status)
        if isinstance(row.answer.reply, str):
            interaction.with_body(row.answer.reply, content_type="text/plain; charset=utf-8")
        elif row.answer.reply is not None:
            interaction.with_body(row.answer.reply, content_type="application/json")
    return pact


def render_contract(rows: Iterable[Interaction] = INTERACTIONS) -> bytes:
    """Render `rows` to canonical UTF-8 Pact V4 JSON bytes without `metadata.pactRust`."""
    row_list = tuple(rows)
    pact = build_pact(row_list, for_contract=True)
    with tempfile.TemporaryDirectory() as tmpdir:
        pact.write_file(tmpdir, overwrite=True)
        raw = (Path(tmpdir) / PACT_FILENAME).read_bytes()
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
    return (json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def write_contract(path: Path = CONTRACT_PATH) -> Path:
    """Write the rendered Pact contract bytes to `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(render_contract())
    return path


if __name__ == "__main__":
    write_contract()
