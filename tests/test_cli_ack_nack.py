# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""CLI tests for `pachinko-client ack` and `pachinko-client nack`."""

import json
from dataclasses import dataclass
from http import HTTPStatus
from typing import Literal

import httpx2
import pytest
import respx2
from inline_snapshot import snapshot
from typer import rich_utils
from typer.testing import CliRunner

from pachinko_client.cli import app
from snapshot_views import HELP_WIDTH, case_name, cli_transcript

BASE_URL = "http://pachinko.invalid"
VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"
VALID_UUIDV4 = "550e8400-e29b-41d4-a716-446655440000"
EXPIRES_AT = 1_700_000_000_000
EXIT_OK = 0
EXIT_INVALID_ARGUMENT = 2
EXIT_TRANSPORT_ERROR = 10
EXIT_TRANSPORT_TIMEOUT = 11
EXIT_PROTOCOL_ERROR = 12
EXIT_LEASE_NOT_ACTIVE = 22
EXIT_REQUEST_TIMEOUT = 30
EXIT_PULL_TIMEOUT = 31

MarkAction = Literal["ack", "nack"]


@pytest.fixture(autouse=True)
def plain_help_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force plain help of one width regardless of terminal size or CI color settings."""
    monkeypatch.setattr(rich_utils, "FORCE_TERMINAL", False)
    monkeypatch.setattr(rich_utils, "MAX_WIDTH", HELP_WIDTH)


def _runner() -> CliRunner:
    return CliRunner(env={"COLUMNS": "200", "TERMINAL_WIDTH": "200"})


def _parse_single_utf8_json_line(stream: str) -> dict[str, object]:
    """Assert `stream` is one valid UTF-8 JSON object line and return its decoded dict."""
    stream.encode("utf-8", errors="strict")
    lines = stream.splitlines()
    assert len(lines) == 1, f"expected single JSON line, got {lines!r}"
    parsed: object = json.loads(lines[0])
    assert isinstance(parsed, dict)
    return parsed


def _assert_mark_body(
    request: httpx2.Request,
    *,
    consumer_id: str,
    record_key: str,
) -> None:
    """Assert decoded request body is strictly the two-key JSON object without `pocket_key`."""
    decoded: object = json.loads(request.content.decode("utf-8"))
    assert isinstance(decoded, dict)
    assert set(decoded.keys()) == {"consumer_id", "record_key"}
    assert decoded == {"consumer_id": consumer_id, "record_key": record_key}
    assert type(decoded["consumer_id"]) is str
    assert type(decoded["record_key"]) is str


@dataclass(frozen=True, slots=True)
class _SuccessCase:
    consumer_id: str
    record_key: str


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    "case",
    [
        pytest.param(_SuccessCase("consumer-1", "rec-1"), id="standard"),
        pytest.param(_SuccessCase("consumer-1", ""), id="empty-record-key"),
        pytest.param(_SuccessCase("consumer/1 %", "rec/1 ?"), id="special-chars"),
    ],
)
def test_cli_ack_and_nack_success_prints_expires_at_json(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    action: MarkAction,
    case: _SuccessCase,
) -> None:
    """`ack` and `nack` print `{"expires_at": <int>}`, allow empty `RECORD_KEY`, and exit 0."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").respond(
        HTTPStatus.OK,
        json={"expires_at": EXPIRES_AT},
    )

    args = ["--base-url", BASE_URL, action, VALID_UUIDV7, case.consumer_id, case.record_key]
    result = _runner().invoke(app, args)

    assert result.exit_code == EXIT_OK, result.output
    assert result.stderr == ""
    assert _parse_single_utf8_json_line(result.stdout) == {"expires_at": EXPIRES_AT}
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    _assert_mark_body(
        route.calls[0].request,
        consumer_id=case.consumer_id,
        record_key=case.record_key,
    )
    expected = snapshot(
        {
            "standard-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
out| {"expires_at": 1700000000000}
exit 0
""",
            "standard-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
out| {"expires_at": 1700000000000}
exit 0
""",
            "empty-record-key-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 ''
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":""}
out| {"expires_at": 1700000000000}
exit 0
""",
            "empty-record-key-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 ''
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":""}
out| {"expires_at": 1700000000000}
exit 0
""",
            "special-chars-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  'consumer/1 %' 'rec/1 ?'
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer/1 %","record_key":"rec/1 ?"}
out| {"expires_at": 1700000000000}
exit 0
""",
            "special-chars-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  'consumer/1 %' 'rec/1 ?'
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer/1 %","record_key":"rec/1 ?"}
out| {"expires_at": 1700000000000}
exit 0
""",
        }
    )
    assert cli_transcript(args, result, calls=respx2_router.calls) == expected[case_name(request)]


@pytest.mark.parametrize("action", ["ack", "nack"])
def test_cli_ack_and_nack_use_pachinko_base_url_env_var(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    action: MarkAction,
) -> None:
    """`PACHINKO_BASE_URL` supplies the base URL when `--base-url` is omitted."""
    monkeypatch.setenv("PACHINKO_BASE_URL", BASE_URL)
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").respond(
        HTTPStatus.OK,
        json={"expires_at": EXPIRES_AT},
    )

    args = [action, VALID_UUIDV7, "consumer-1", "rec-1"]
    result = _runner().invoke(app, args)

    assert result.exit_code == EXIT_OK, result.output
    assert result.stderr == ""
    assert _parse_single_utf8_json_line(result.stdout) == {"expires_at": EXPIRES_AT}
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    _assert_mark_body(route.calls[0].request, consumer_id="consumer-1", record_key="rec-1")
    expected = snapshot(
        {
            "ack": """\
$ PACHINKO_BASE_URL=http://pachinko.invalid pachinko-client ack
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
out| {"expires_at": 1700000000000}
exit 0
""",
            "nack": """\
$ PACHINKO_BASE_URL=http://pachinko.invalid pachinko-client nack
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
out| {"expires_at": 1700000000000}
exit 0
""",
        }
    )
    transcript = cli_transcript(
        args,
        result,
        env={"PACHINKO_BASE_URL": BASE_URL},
        calls=respx2_router.calls,
    )
    assert transcript == expected[case_name(request)]


@dataclass(frozen=True, slots=True)
class _InvalidArgCase:
    args_tail: tuple[str, ...]
    expected_message: str


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _InvalidArgCase(
                (VALID_UUIDV7, "consumer-1", "rec-1"),
                "Missing required --base-url option or PACHINKO_BASE_URL.",
            ),
            id="missing-base-url",
        ),
        pytest.param(
            _InvalidArgCase(
                ("--with-base", "not-a-uuid", "consumer-1", "rec-1"),
                "lease_id must be a 36-character hyphenated lower-case UUID.",
            ),
            id="malformed-lease-id",
        ),
        pytest.param(
            _InvalidArgCase(
                ("--with-base", "01960C90-7C4E-7B2A-9A1B-1234567890AB", "consumer-1", "rec-1"),
                "lease_id must be a 36-character hyphenated lower-case UUID.",
            ),
            id="uppercase-lease-id",
        ),
        pytest.param(
            _InvalidArgCase(
                ("--with-base", VALID_UUIDV7, "", "rec-1"),
                "consumer_id must not be empty.",
            ),
            id="empty-consumer-id",
        ),
    ],
)
def test_cli_ack_and_nack_invalid_arguments_exit_two_with_zero_requests(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    action: MarkAction,
    case: _InvalidArgCase,
) -> None:
    """Missing base URL, malformed `LEASE_ID`, or empty `CONSUMER_ID` exits 2 with 0 calls."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    if case.args_tail[0] == "--with-base":
        args = ["--base-url", BASE_URL, action, *case.args_tail[1:]]
    else:
        args = [action, *case.args_tail]

    result = _runner().invoke(app, args)

    assert result.exit_code == EXIT_INVALID_ARGUMENT, result.output
    assert result.stdout == ""
    assert _parse_single_utf8_json_line(result.stderr) == {
        "error": "invalid_argument",
        "message": case.expected_message,
    }
    assert respx2_router.calls.call_count == 0
    expected = snapshot(
        {
            "missing-base-url-ack": """\
$ pachinko-client ack 01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1 rec-1
sent| nothing
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
            "missing-base-url-nack": """\
$ pachinko-client nack 01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1 rec-1
sent| nothing
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
            "malformed-lease-id-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack not-a-uuid consumer-1 rec-1
sent| nothing
err| {"error": "invalid_argument", "message": "lease_id must be a 36-character hyphenated
...|  lower-case UUID."}
exit 2
""",
            "malformed-lease-id-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack not-a-uuid consumer-1 rec-1
sent| nothing
err| {"error": "invalid_argument", "message": "lease_id must be a 36-character hyphenated
...|  lower-case UUID."}
exit 2
""",
            "uppercase-lease-id-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960C90-7C4E-7B2A-9A1B-1234567890AB
...|  consumer-1 rec-1
sent| nothing
err| {"error": "invalid_argument", "message": "lease_id must be a 36-character hyphenated
...|  lower-case UUID."}
exit 2
""",
            "uppercase-lease-id-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960C90-7C4E-7B2A-9A1B-1234567890AB
...|  consumer-1 rec-1
sent| nothing
err| {"error": "invalid_argument", "message": "lease_id must be a 36-character hyphenated
...|  lower-case UUID."}
exit 2
""",
            "empty-consumer-id-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  '' rec-1
sent| nothing
err| {"error": "invalid_argument", "message": "consumer_id must not be empty."}
exit 2
""",
            "empty-consumer-id-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  '' rec-1
sent| nothing
err| {"error": "invalid_argument", "message": "consumer_id must not be empty."}
exit 2
""",
        }
    )
    assert cli_transcript(args, result, calls=respx2_router.calls) == expected[case_name(request)]


@dataclass(frozen=True, slots=True)
class _CliRefusalCase:
    status_code: HTTPStatus
    code: str
    message: str
    expected_exit: int


CLI_REFUSAL_CASES: list[_CliRefusalCase] = [
    _CliRefusalCase(HTTPStatus.BAD_REQUEST, "bad_request", "invalid json body", 20),
    _CliRefusalCase(HTTPStatus.CONFLICT, "equal_rank", "cross-route refusal", 21),
    _CliRefusalCase(HTTPStatus.CONFLICT, "lease_not_active", "lease is not active", 22),
    _CliRefusalCase(HTTPStatus.FORBIDDEN, "lease_not_yours", "lease belongs to another", 23),
    _CliRefusalCase(HTTPStatus.NOT_FOUND, "record_not_held", "record is not held", 24),
    _CliRefusalCase(HTTPStatus.CONFLICT, "mark_conflict", "record already marked", 25),
    _CliRefusalCase(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "too_many_rows", "too many rows", 26),
    _CliRefusalCase(
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        "payload_too_large",
        "payload too large",
        27,
    ),
    _CliRefusalCase(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body_too_large", "body too large", 28),
    _CliRefusalCase(HTTPStatus.SERVICE_UNAVAILABLE, "not_ready", "stopping", 29),
    _CliRefusalCase(
        HTTPStatus.REQUEST_TIMEOUT,
        "request_timeout",
        "request timed out",
        EXIT_REQUEST_TIMEOUT,
    ),
]


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    "case",
    CLI_REFUSAL_CASES,
    ids=[case.code for case in CLI_REFUSAL_CASES],
)
def test_cli_ack_and_nack_refusal_exit_codes_and_stderr_json(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    action: MarkAction,
    case: _CliRefusalCase,
) -> None:
    """Every refusal writes exact stderr JSON, empty stdout, 1 request, and its 0018 exit code."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").respond(
        case.status_code,
        json={"error": case.code, "message": case.message},
    )

    args = ["--base-url", BASE_URL, action, VALID_UUIDV7, "consumer-1", "rec-1"]
    result = _runner().invoke(app, args)

    assert result.exit_code == case.expected_exit, result.output
    assert result.exit_code != EXIT_PULL_TIMEOUT
    assert result.stdout == ""
    err = _parse_single_utf8_json_line(result.stderr)
    assert err == {
        "error": case.code,
        "status_code": int(case.status_code),
        "message": case.message,
    }
    assert "consumer_id" not in err
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    expected = snapshot(
        {
            "bad_request-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "bad_request", "status_code": 400, "message": "invalid json body"}
exit 20
""",
            "bad_request-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "bad_request", "status_code": 400, "message": "invalid json body"}
exit 20
""",
            "equal_rank-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "equal_rank", "status_code": 409, "message": "cross-route refusal"}
exit 21
""",
            "equal_rank-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "equal_rank", "status_code": 409, "message": "cross-route refusal"}
exit 21
""",
            "lease_not_active-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "lease_not_active", "status_code": 409, "message": "lease is not active"}
exit 22
""",
            "lease_not_active-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "lease_not_active", "status_code": 409, "message": "lease is not active"}
exit 22
""",
            "lease_not_yours-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "lease_not_yours", "status_code": 403, "message": "lease belongs to another"}
exit 23
""",
            "lease_not_yours-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "lease_not_yours", "status_code": 403, "message": "lease belongs to another"}
exit 23
""",
            "record_not_held-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "record_not_held", "status_code": 404, "message": "record is not held"}
exit 24
""",
            "record_not_held-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "record_not_held", "status_code": 404, "message": "record is not held"}
exit 24
""",
            "mark_conflict-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "mark_conflict", "status_code": 409, "message": "record already marked"}
exit 25
""",
            "mark_conflict-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "mark_conflict", "status_code": 409, "message": "record already marked"}
exit 25
""",
            "too_many_rows-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "too_many_rows", "status_code": 413, "message": "too many rows"}
exit 26
""",
            "too_many_rows-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "too_many_rows", "status_code": 413, "message": "too many rows"}
exit 26
""",
            "payload_too_large-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "payload_too_large", "status_code": 413, "message": "payload too large"}
exit 27
""",
            "payload_too_large-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "payload_too_large", "status_code": 413, "message": "payload too large"}
exit 27
""",
            "body_too_large-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "body_too_large", "status_code": 413, "message": "body too large"}
exit 28
""",
            "body_too_large-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "body_too_large", "status_code": 413, "message": "body too large"}
exit 28
""",
            "not_ready-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "not_ready", "status_code": 503, "message": "stopping"}
exit 29
""",
            "not_ready-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "not_ready", "status_code": 503, "message": "stopping"}
exit 29
""",
            "request_timeout-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "request_timeout", "status_code": 408, "message": "request timed out"}
exit 30
""",
            "request_timeout-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "request_timeout", "status_code": 408, "message": "request timed out"}
exit 30
""",
        }
    )
    assert cli_transcript(args, result, calls=respx2_router.calls) == expected[case_name(request)]


@pytest.mark.parametrize("action", ["ack", "nack"])
def test_cli_ack_and_nack_uuidv4_reaches_service_and_exits_22(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    action: MarkAction,
) -> None:
    """Well-formed UUIDv4 passes CLI validation, hits the wire, and exits 22 on 409."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV4}/{action}").respond(
        HTTPStatus.CONFLICT,
        json={"error": "lease_not_active", "message": "lease is not active"},
    )

    args = ["--base-url", BASE_URL, action, VALID_UUIDV4, "consumer-1", "rec-1"]
    result = _runner().invoke(app, args)

    assert result.exit_code == EXIT_LEASE_NOT_ACTIVE, result.output
    assert result.stdout == ""
    assert _parse_single_utf8_json_line(result.stderr) == {
        "error": "lease_not_active",
        "status_code": int(HTTPStatus.CONFLICT),
        "message": "lease is not active",
    }
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    expected = snapshot(
        {
            "ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 550e8400-e29b-41d4-a716-446655440000
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/550e8400-e29b-41d4-a716-446655440000/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "lease_not_active", "status_code": 409, "message": "lease is not active"}
exit 22
""",
            "nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 550e8400-e29b-41d4-a716-446655440000
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/550e8400-e29b-41d4-a716-446655440000/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "lease_not_active", "status_code": 409, "message": "lease is not active"}
exit 22
""",
        }
    )
    assert cli_transcript(args, result, calls=respx2_router.calls) == expected[case_name(request)]


@dataclass(frozen=True, slots=True)
class _WireErrorCase:
    effect: Exception | httpx2.Response
    expected_exit: int
    expected_error_code: str
    expected_status_code: int | None


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _WireErrorCase(
                httpx2.ConnectError("connection refused"),
                EXIT_TRANSPORT_ERROR,
                "transport_error",
                None,
            ),
            id="transport-error",
        ),
        pytest.param(
            _WireErrorCase(
                httpx2.ReadTimeout("timed out"),
                EXIT_TRANSPORT_TIMEOUT,
                "transport_timeout",
                None,
            ),
            id="transport-timeout",
        ),
        pytest.param(
            _WireErrorCase(
                httpx2.Response(HTTPStatus.OK, json={"outcome": "acked"}),
                EXIT_PROTOCOL_ERROR,
                "protocol_error",
                int(HTTPStatus.OK),
            ),
            id="protocol-error-pre-t51",
        ),
    ],
)
def test_cli_ack_and_nack_transport_and_protocol_errors(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    action: MarkAction,
    case: _WireErrorCase,
) -> None:
    """Transport and protocol errors write exact stderr JSON, empty stdout, and 1 request."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route_url = f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}"
    if isinstance(case.effect, httpx2.Response):
        route = respx2_router.post(route_url).mock(return_value=case.effect)
    else:
        route = respx2_router.post(route_url).mock(side_effect=case.effect)

    args = ["--base-url", BASE_URL, action, VALID_UUIDV7, "consumer-1", "rec-1"]
    result = _runner().invoke(app, args)

    assert result.exit_code == case.expected_exit, result.output
    assert result.stdout == ""
    err = _parse_single_utf8_json_line(result.stderr)
    assert err["error"] == case.expected_error_code
    assert isinstance(err["message"], str)
    assert err["message"] != ""
    if case.expected_status_code is not None:
        assert set(err.keys()) == {"error", "status_code", "message"}
        assert err["status_code"] == case.expected_status_code
    else:
        assert set(err.keys()) == {"error", "message"}
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    expected = snapshot(
        {
            "transport-error-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "transport_error", "message": "HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack: connection refused"}
exit 10
""",
            "transport-error-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "transport_error", "message": "HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack: connection refused"}
exit 10
""",
            "transport-timeout-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "transport_timeout", "message": "HTTP transport timeout during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack: timed out"}
exit 11
""",
            "transport-timeout-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "transport_timeout", "message": "HTTP transport timeout during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack: timed out"}
exit 11
""",
            "protocol-error-pre-t51-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "protocol_error", "status_code": 200, "message": "Missing integer field
...|  'expires_at' in HTTP 200 response."}
exit 12
""",
            "protocol-error-pre-t51-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 rec-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
err| {"error": "protocol_error", "status_code": 200, "message": "Missing integer field
...|  'expires_at' in HTTP 200 response."}
exit 12
""",
        }
    )
    assert cli_transcript(args, result, calls=respx2_router.calls) == expected[case_name(request)]


@pytest.mark.parametrize(
    ("command", "expected_summary"),
    [
        ("ack", "Ack a held record."),
        ("nack", "Nack a held record."),
    ],
)
def test_cli_ack_and_nack_help_lists_explicit_metavars(
    command: str,
    expected_summary: str,
) -> None:
    """`ack --help` and `nack --help` exit 0 and show `LEASE_ID CONSUMER_ID RECORD_KEY`."""
    args = [command, "--help"]
    res = _runner().invoke(app, args, prog_name="pachinko-client")

    assert res.exit_code == EXIT_OK, res.output
    assert res.stderr == ""
    assert (
        f"Usage: pachinko-client {command} [OPTIONS] {{LEASE_ID}} {{CONSUMER_ID}} {{RECORD_KEY}}"
        in res.stdout
    )
    assert expected_summary in res.stdout
    assert (
        f"If a value starts with `-`, put `--` first: `{command} -- LEASE_ID CONSUMER_ID"
        " RECORD_KEY`." in res.stdout
    )
    assert "Without `--`, it can be read as an option, and then nothing is sent." in res.stdout
    for metavar in ("LEASE_ID", "CONSUMER_ID", "RECORD_KEY"):
        assert metavar in res.stdout
    for lower_name in ("lease_id", "consumer_id", "record_key"):
        assert lower_name not in res.stdout
    expected = snapshot(
        {
            "ack": """\
$ pachinko-client ack --help
out|
out|  Usage: pachinko-client ack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}
out|
out|  Ack a held record.
out|
out|  If a value starts with `-`, put `--` first: `ack -- LEASE_ID CONSUMER_ID RECORD_KEY`.
out|
out|  Without `--`, it can be read as an option, and then nothing is sent.
out|
out| ╭─ Arguments ──────────────────────────────────────────────────────────────────────────╮
out| │ *    LEASE_ID         <str>  Active lease identifier. [required]                     │
out| │ *    CONSUMER_ID      <str>  Consumer identifier. [required]                         │
out| │ *    RECORD_KEY       <str>  Held record key (may be empty). [required]              │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --help        <bool>  Show this message and exit.                                    │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""",
            "nack": """\
$ pachinko-client nack --help
out|
out|  Usage: pachinko-client nack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}
out|
out|  Nack a held record.
out|
out|  If a value starts with `-`, put `--` first: `nack -- LEASE_ID CONSUMER_ID RECORD_KEY`.
out|
out|  Without `--`, it can be read as an option, and then nothing is sent.
out|
out| ╭─ Arguments ──────────────────────────────────────────────────────────────────────────╮
out| │ *    LEASE_ID         <str>  Active lease identifier. [required]                     │
out| │ *    CONSUMER_ID      <str>  Consumer identifier. [required]                         │
out| │ *    RECORD_KEY       <str>  Held record key (may be empty). [required]              │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --help        <bool>  Show this message and exit.                                    │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""",
        }
    )
    assert cli_transcript(args, res) == expected[command]


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    ("extra_args", "missing_metavar"),
    [
        pytest.param([], "LEASE_ID", id="missing-lease-id"),
        pytest.param([VALID_UUIDV7], "CONSUMER_ID", id="missing-consumer-id"),
        pytest.param([VALID_UUIDV7, "consumer-1"], "RECORD_KEY", id="missing-record-key"),
    ],
)
def test_cli_ack_and_nack_usage_errors_exit_two_with_zero_requests(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    extra_args: list[str],
    missing_metavar: str,
) -> None:
    """Missing positional args keep Typer's usage text naming exact metavars and exit 2."""
    args = ["--base-url", BASE_URL, action, *extra_args]
    res = _runner().invoke(app, args, prog_name="pachinko-client")

    assert res.exit_code == EXIT_INVALID_ARGUMENT, res.output
    assert res.stdout == ""
    assert (
        f"Usage: pachinko-client {action} [OPTIONS] {{LEASE_ID}} {{CONSUMER_ID}} {{RECORD_KEY}}"
        in res.stderr
    )
    assert f"Missing argument '{missing_metavar}'." in res.stderr
    assert respx2_router.calls.call_count == 0
    expected = snapshot(
        {
            "missing-lease-id-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack
sent| nothing
err| Usage: pachinko-client ack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}
err| Try 'pachinko-client ack --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing argument 'LEASE_ID'.                                                         │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "missing-lease-id-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack
sent| nothing
err| Usage: pachinko-client nack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}
err| Try 'pachinko-client nack --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing argument 'LEASE_ID'.                                                         │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "missing-consumer-id-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
sent| nothing
err| Usage: pachinko-client ack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}
err| Try 'pachinko-client ack --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing argument 'CONSUMER_ID'.                                                      │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "missing-consumer-id-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
sent| nothing
err| Usage: pachinko-client nack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}
err| Try 'pachinko-client nack --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing argument 'CONSUMER_ID'.                                                      │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "missing-record-key-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| nothing
err| Usage: pachinko-client ack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}
err| Try 'pachinko-client ack --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing argument 'RECORD_KEY'.                                                       │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "missing-record-key-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| nothing
err| Usage: pachinko-client nack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}
err| Try 'pachinko-client nack --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing argument 'RECORD_KEY'.                                                       │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
        }
    )
    assert cli_transcript(args, res, calls=respx2_router.calls) == expected[case_name(request)]


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    "record_key",
    [
        pytest.param("--help", id="double-dash-help"),
        pytest.param("-rec", id="single-dash-rec"),
    ],
)
def test_cli_ack_and_nack_dash_prefixed_keys_after_double_dash_succeed(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    action: MarkAction,
    record_key: str,
) -> None:
    """After `--`, dash-prefixed `RECORD_KEY` values reach the JSON body verbatim and exit 0."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").respond(
        HTTPStatus.OK,
        json={"expires_at": EXPIRES_AT},
    )

    args = ["--base-url", BASE_URL, action, "--", VALID_UUIDV7, "consumer-1", record_key]
    result = _runner().invoke(app, args, prog_name="pachinko-client")

    assert result.exit_code == EXIT_OK, result.output
    assert result.stderr == ""
    assert _parse_single_utf8_json_line(result.stdout) == {"expires_at": EXPIRES_AT}
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    _assert_mark_body(
        route.calls[0].request,
        consumer_id="consumer-1",
        record_key=record_key,
    )
    expected = snapshot(
        {
            "double-dash-help-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack --
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1 --help
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"--help"}
out| {"expires_at": 1700000000000}
exit 0
""",
            "double-dash-help-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack --
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1 --help
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"--help"}
out| {"expires_at": 1700000000000}
exit 0
""",
            "single-dash-rec-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack --
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1 -rec
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"-rec"}
out| {"expires_at": 1700000000000}
exit 0
""",
            "single-dash-rec-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack --
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1 -rec
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"-rec"}
out| {"expires_at": 1700000000000}
exit 0
""",
        }
    )
    assert cli_transcript(args, result, calls=respx2_router.calls) == expected[case_name(request)]


@dataclass(frozen=True, slots=True)
class _DashWithoutSeparatorCase:
    record_key: str
    expected_exit_code: int


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    "case",
    [
        pytest.param(_DashWithoutSeparatorCase("--help", EXIT_OK), id="double-dash-help"),
        pytest.param(
            _DashWithoutSeparatorCase("-rec", EXIT_INVALID_ARGUMENT),
            id="single-dash-rec",
        ),
    ],
)
def test_cli_ack_and_nack_dash_prefixed_keys_without_double_dash_send_nothing(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    case: _DashWithoutSeparatorCase,
) -> None:
    """Without `--`, dash-prefixed `RECORD_KEY` is parsed as an option and nothing is sent."""
    args = ["--base-url", BASE_URL, action, VALID_UUIDV7, "consumer-1", case.record_key]
    res = _runner().invoke(app, args, prog_name="pachinko-client")

    assert res.exit_code == case.expected_exit_code, res.output
    assert respx2_router.calls.call_count == 0
    if case.expected_exit_code == EXIT_OK:
        assert res.stderr == ""
        assert (
            f"Usage: pachinko-client {action} [OPTIONS] "
            "{LEASE_ID} {CONSUMER_ID} {RECORD_KEY}" in res.stdout
        )
        assert "Without `--`, it can be read as an option, and then nothing is sent." in res.stdout
    else:
        assert res.stdout == ""
        assert "No such option: -r" in res.stderr
    expected = snapshot(
        {
            "double-dash-help-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 --help
sent| nothing
out|
out|  Usage: pachinko-client ack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}
out|
out|  Ack a held record.
out|
out|  If a value starts with `-`, put `--` first: `ack -- LEASE_ID CONSUMER_ID RECORD_KEY`.
out|
out|  Without `--`, it can be read as an option, and then nothing is sent.
out|
out| ╭─ Arguments ──────────────────────────────────────────────────────────────────────────╮
out| │ *    LEASE_ID         <str>  Active lease identifier. [required]                     │
out| │ *    CONSUMER_ID      <str>  Consumer identifier. [required]                         │
out| │ *    RECORD_KEY       <str>  Held record key (may be empty). [required]              │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --help        <bool>  Show this message and exit.                                    │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""",
            "double-dash-help-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 --help
sent| nothing
out|
out|  Usage: pachinko-client nack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}
out|
out|  Nack a held record.
out|
out|  If a value starts with `-`, put `--` first: `nack -- LEASE_ID CONSUMER_ID RECORD_KEY`.
out|
out|  Without `--`, it can be read as an option, and then nothing is sent.
out|
out| ╭─ Arguments ──────────────────────────────────────────────────────────────────────────╮
out| │ *    LEASE_ID         <str>  Active lease identifier. [required]                     │
out| │ *    CONSUMER_ID      <str>  Consumer identifier. [required]                         │
out| │ *    RECORD_KEY       <str>  Held record key (may be empty). [required]              │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --help        <bool>  Show this message and exit.                                    │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""",
            "single-dash-rec-ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 -rec
sent| nothing
err| Usage: pachinko-client ack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}
err| Try 'pachinko-client ack --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ No such option: -r                                                                   │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "single-dash-rec-nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 -rec
sent| nothing
err| Usage: pachinko-client nack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}
err| Try 'pachinko-client nack --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ No such option: -r                                                                   │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
        }
    )
    assert cli_transcript(args, res, calls=respx2_router.calls) == expected[case_name(request)]


@pytest.mark.parametrize("action", ["ack", "nack"])
def test_cli_ack_and_nack_single_dash_record_key_without_double_dash_succeeds(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    action: MarkAction,
) -> None:
    """A literal `-` `RECORD_KEY` without `--` is parsed as a normal value and sent as `"-"`."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").respond(
        HTTPStatus.OK,
        json={"expires_at": EXPIRES_AT},
    )

    args = ["--base-url", BASE_URL, action, VALID_UUIDV7, "consumer-1", "-"]
    result = _runner().invoke(app, args, prog_name="pachinko-client")

    assert result.exit_code == EXIT_OK, result.output
    assert result.stderr == ""
    assert _parse_single_utf8_json_line(result.stdout) == {"expires_at": EXPIRES_AT}
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    _assert_mark_body(
        route.calls[0].request,
        consumer_id="consumer-1",
        record_key="-",
    )
    expected = snapshot(
        {
            "ack": """\
$ pachinko-client --base-url http://pachinko.invalid ack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 -
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"-"}
out| {"expires_at": 1700000000000}
exit 0
""",
            "nack": """\
$ pachinko-client --base-url http://pachinko.invalid nack 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1 -
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"-"}
out| {"expires_at": 1700000000000}
exit 0
""",
        }
    )
    assert cli_transcript(args, result, calls=respx2_router.calls) == expected[case_name(request)]
