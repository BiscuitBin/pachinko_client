# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""The Pact V4 contract with `pachinko`, as one table of interactions."""

import json
import os
import tempfile
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

from pact import Pact, generate, match
from pact.match.matcher import AbstractMatcher, GenericMatcher

import pachinko_client
from pachinko_client import (
    Batch,
    HealthStatus,
    LeaseId,
    MarkResult,
    PachinkoClient,
    PulledRecord,
    RefusalError,
)
from routes import LEASE_ID, REFUSALS

os.environ["PACT_DO_NOT_TRACK"] = "true"

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTRACT_PATH = REPO_ROOT / "pacts" / "pachinko-client-pachinko.json"

CONSUMER = "pachinko-client"
PROVIDER = "pachinko"
PACT_FILENAME = f"{CONSUMER}-{PROVIDER}.json"

UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
UUID_REGEX = f"^{UUID_PATTERN}$"

State = tuple[str, dict[str, object] | None]

EMPTY: State = ("the queue is empty", None)

# Refusal metadata keyed by wire code: (status_code, error_class, cli_exit_code).
REFUSAL_BY_CODE: dict[str, tuple[int, type[RefusalError], int]] = {
    code: (status, getattr(pachinko_client, error_name), exit_code)
    for code, status, error_name, exit_code in REFUSALS
}


def queued(*records: dict[str, object]) -> State:
    """Provider state: publish `records` in order through `POST /records`."""
    return ("records are queued", {"records": list(records)})


def leased(consumer_id: str, limit: int = 10) -> State:
    """Provider state: pull as `consumer_id` with `limit`, returning `lease_id`."""
    return ("a consumer holds a lease", {"consumer_id": consumer_id, "limit": limit})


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

INTERACTIONS: tuple[Interaction, ...] = (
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
        description="ack marks a held record",
        states=(
            EMPTY,
            queued(README_RECORD_7, README_RECORD_8),
            leased("consumer-1", 10),
        ),
        method="POST",
        path=lease_path("ack"),
        body={"consumer_id": "consumer-1", "pocket_key": "invoices/eu", "record_key": "7"},
        status=HTTPStatus.OK,
        reply={"expires_at": match.int(9)},
        call=lambda client: client.ack(LEASE_ID, "consumer-1", "invoices/eu", "7"),
        result=MarkResult(9),
        command=("ack", LEASE_ID, "consumer-1", "invoices/eu", "7"),
        answer={"expires_at": 9},
    ),
)

BY_DESCRIPTION: dict[str, Interaction] = {row.description: row for row in INTERACTIONS}


def build_pact(rows: Iterable[Interaction] = INTERACTIONS) -> Pact:
    """Build a Pact V4 specification containing `rows`."""
    os.environ["PACT_DO_NOT_TRACK"] = "true"
    pact = Pact(CONSUMER, PROVIDER).with_specification("V4")
    for row in rows:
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
    pact = build_pact(rows)
    with tempfile.TemporaryDirectory() as tmpdir:
        pact.write_file(tmpdir, overwrite=True)
        raw = (Path(tmpdir) / PACT_FILENAME).read_text(encoding="utf-8")
    data: dict[str, object] = json.loads(raw)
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
