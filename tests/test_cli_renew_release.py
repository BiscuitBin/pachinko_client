# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""CLI tests for `pachinko-client renew` and `pachinko-client release`."""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from http import HTTPStatus

import httpx2
import pytest
import respx2
from inline_snapshot import snapshot
from typer import rich_utils
from typer.testing import CliRunner, Result

from pachinko_client.cli import app
from snapshot_views import HELP_WIDTH, case_name, cli_transcript

BASE_URL = "http://pachinko.invalid"
VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"
OTHER_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-ffffffffffff"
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
TWO_CALLS = 2
THREE_CALLS = 3


@dataclass(frozen=True, slots=True)
class _RefusalExitCase:
    status_code: int
    wire_code: str
    expected_exit: int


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


def _assert_consumer_body(request: httpx2.Request, expected_consumer_id: str) -> None:
    """Assert decoded request body equals exact `{"consumer_id": expected_consumer_id}`."""
    assert request.method == "POST"
    decoded: object = json.loads(request.content.decode("utf-8"))
    assert isinstance(decoded, dict)
    assert decoded == {"consumer_id": expected_consumer_id}
    assert type(decoded["consumer_id"]) is str


def _transcripts(
    runs: Iterable[tuple[Sequence[str], Result]],
    calls: Iterable[respx2.models.Call],
) -> str:
    """Render several runs that each sent exactly one request."""
    return "\n".join(
        cli_transcript(args, result, calls=[call])
        for (args, result), call in zip(runs, calls, strict=True)
    )


def test_cli_renew_prints_expires_at_json_and_exits_zero(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`renew` prints `{"expires_at": <int>}` on stdout (empty stderr) and exits 0."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=[
            httpx2.Response(HTTPStatus.OK, json={"expires_at": EXPIRES_AT}),
            httpx2.Response(HTTPStatus.OK, json={"expires_at": EXPIRES_AT + 1000}),
        ]
    )

    plain_args = ["--base-url", BASE_URL, "renew", VALID_UUIDV7, "consumer-1"]
    plain_res = _runner().invoke(app, plain_args, prog_name="pachinko-client")
    assert plain_res.exit_code == EXIT_OK, plain_res.output
    assert plain_res.stderr == ""
    assert _parse_single_utf8_json_line(plain_res.stdout) == {"expires_at": EXPIRES_AT}

    special_args = ["--base-url", BASE_URL, "renew", VALID_UUIDV7, "consumer/1 %"]
    special_res = _runner().invoke(app, special_args, prog_name="pachinko-client")
    assert special_res.exit_code == EXIT_OK, special_res.output
    assert special_res.stderr == ""
    assert _parse_single_utf8_json_line(special_res.stdout) == {"expires_at": EXPIRES_AT + 1000}

    assert route.call_count == TWO_CALLS
    _assert_consumer_body(route.calls[0].request, "consumer-1")
    _assert_consumer_body(route.calls[1].request, "consumer/1 %")
    runs = [(plain_args, plain_res), (special_args, special_res)]
    assert _transcripts(runs, respx2_router.calls) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
out| {"expires_at": 1700000000000}
exit 0

$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  'consumer/1 %'
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer/1 %"}
out| {"expires_at": 1700000001000}
exit 0
""")


@pytest.mark.parametrize("wire_pocket", ["queued", "idle"])
def test_cli_release_prints_pocket_and_lease_id_json_and_exits_zero(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    wire_pocket: str,
) -> None:
    """`release` prints `{"pocket": ..., "lease_id": ...}` on stdout and exits 0."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": wire_pocket, "lease_id": VALID_UUIDV7},
    )

    args = ["--base-url", BASE_URL, "release", VALID_UUIDV7, "consumer-1"]
    res = _runner().invoke(app, args, prog_name="pachinko-client")
    assert res.exit_code == EXIT_OK, res.output
    assert res.stderr == ""
    assert _parse_single_utf8_json_line(res.stdout) == {
        "pocket": wire_pocket,
        "lease_id": VALID_UUIDV7,
    }
    assert route.call_count == 1
    _assert_consumer_body(route.calls[0].request, "consumer-1")
    expected = snapshot(
        {
            "queued": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
out| {"pocket": "queued", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab"}
exit 0
""",
            "idle": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
out| {"pocket": "idle", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab"}
exit 0
""",
        }
    )
    assert cli_transcript(args, res, calls=respx2_router.calls) == expected[case_name(request)]


@pytest.mark.parametrize("command", ["renew", "release"])
def test_cli_invalid_arguments_exit_two_with_zero_requests(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    """Missing base URL, malformed `lease_id`, or empty `consumer_id` exits 2 with 0 calls."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    transcripts: list[str] = []
    for args, expected_message in (
        (
            [command, VALID_UUIDV7, "consumer-1"],
            "Missing required --base-url option or PACHINKO_BASE_URL.",
        ),
        (
            ["--base-url", BASE_URL, command, "not-a-uuid", "consumer-1"],
            "lease_id must be a 36-character hyphenated lower-case UUID.",
        ),
        (
            ["--base-url", BASE_URL, command, VALID_UUIDV7.upper(), "consumer-1"],
            "lease_id must be a 36-character hyphenated lower-case UUID.",
        ),
        (
            ["--base-url", BASE_URL, command, VALID_UUIDV7, ""],
            "consumer_id must not be empty.",
        ),
    ):
        res = _runner().invoke(app, args, prog_name="pachinko-client")
        assert res.exit_code == EXIT_INVALID_ARGUMENT, (args, res.output)
        assert res.stdout == ""
        err = _parse_single_utf8_json_line(res.stderr)
        assert err["error"] == "invalid_argument"
        assert err["message"] == expected_message
        transcripts.append(cli_transcript(args, res, calls=respx2_router.calls))

    assert respx2_router.calls.call_count == 0
    expected = snapshot(
        {
            "renew": """\
$ pachinko-client renew 01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| nothing
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2

$ pachinko-client --base-url http://pachinko.invalid renew not-a-uuid consumer-1
sent| nothing
err| {"error": "invalid_argument", "message": "lease_id must be a 36-character hyphenated
...|  lower-case UUID."}
exit 2

$ pachinko-client --base-url http://pachinko.invalid renew 01960C90-7C4E-7B2A-9A1B-1234567890AB
...|  consumer-1
sent| nothing
err| {"error": "invalid_argument", "message": "lease_id must be a 36-character hyphenated
...|  lower-case UUID."}
exit 2

$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  ''
sent| nothing
err| {"error": "invalid_argument", "message": "consumer_id must not be empty."}
exit 2
""",
            "release": """\
$ pachinko-client release 01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| nothing
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2

$ pachinko-client --base-url http://pachinko.invalid release not-a-uuid consumer-1
sent| nothing
err| {"error": "invalid_argument", "message": "lease_id must be a 36-character hyphenated
...|  lower-case UUID."}
exit 2

$ pachinko-client --base-url http://pachinko.invalid release
...|  01960C90-7C4E-7B2A-9A1B-1234567890AB consumer-1
sent| nothing
err| {"error": "invalid_argument", "message": "lease_id must be a 36-character hyphenated
...|  lower-case UUID."}
exit 2

$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab ''
sent| nothing
err| {"error": "invalid_argument", "message": "consumer_id must not be empty."}
exit 2
""",
        }
    )
    assert "\n".join(transcripts) == expected[case_name(request)]


@pytest.mark.parametrize("command", ["renew", "release"])
def test_cli_non_v7_uuidv4_is_sent_and_maps_409_exit_22(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    """Well-formed non-v7 UUIDv4 reaches the wire and maps 409 `lease_not_active` to exit 22."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV4}/{command}").respond(
        HTTPStatus.CONFLICT,
        json={"error": "lease_not_active", "message": "lease not active"},
    )

    args = ["--base-url", BASE_URL, command, VALID_UUIDV4, "consumer-1"]
    res = _runner().invoke(app, args, prog_name="pachinko-client")
    assert res.exit_code == EXIT_LEASE_NOT_ACTIVE, res.output
    assert res.stdout == ""
    assert _parse_single_utf8_json_line(res.stderr) == {
        "error": "lease_not_active",
        "status_code": HTTPStatus.CONFLICT,
        "message": "lease not active",
    }
    assert route.call_count == 1
    _assert_consumer_body(route.calls[0].request, "consumer-1")
    expected = snapshot(
        {
            "renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 550e8400-e29b-41d4-a716-446655440000
...|  consumer-1
sent| POST http://pachinko.invalid/leases/550e8400-e29b-41d4-a716-446655440000/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "lease_not_active", "status_code": 409, "message": "lease not active"}
exit 22
""",
            "release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  550e8400-e29b-41d4-a716-446655440000 consumer-1
sent| POST http://pachinko.invalid/leases/550e8400-e29b-41d4-a716-446655440000/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "lease_not_active", "status_code": 409, "message": "lease not active"}
exit 22
""",
        }
    )
    assert cli_transcript(args, res, calls=respx2_router.calls) == expected[case_name(request)]


@pytest.mark.parametrize("command", ["renew", "release"])
@pytest.mark.parametrize(
    "case",
    [
        pytest.param(_RefusalExitCase(400, "bad_request", 20), id="bad_request"),
        pytest.param(_RefusalExitCase(409, "equal_rank", 21), id="equal_rank"),
        pytest.param(_RefusalExitCase(409, "lease_not_active", 22), id="lease_not_active"),
        pytest.param(_RefusalExitCase(403, "lease_not_yours", 23), id="lease_not_yours"),
        pytest.param(_RefusalExitCase(404, "record_not_held", 24), id="record_not_held"),
        pytest.param(_RefusalExitCase(409, "mark_conflict", 25), id="mark_conflict"),
        pytest.param(_RefusalExitCase(413, "too_many_rows", 26), id="too_many_rows"),
        pytest.param(_RefusalExitCase(413, "payload_too_large", 27), id="payload_too_large"),
        pytest.param(_RefusalExitCase(413, "body_too_large", 28), id="body_too_large"),
        pytest.param(_RefusalExitCase(503, "not_ready", 29), id="not_ready"),
        pytest.param(_RefusalExitCase(408, "request_timeout", 30), id="request_timeout"),
    ],
)
def test_cli_renew_and_release_refusal_exit_codes(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    case: _RefusalExitCase,
) -> None:
    """`renew` and `release` map all 11 refusal classes; 408 exits 30 without `consumer_id`."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{command}").respond(
        case.status_code,
        json={"error": case.wire_code, "message": "refusal detail"},
    )

    args = ["--base-url", BASE_URL, command, VALID_UUIDV7, "consumer-1"]
    res = _runner().invoke(app, args, prog_name="pachinko-client")
    assert res.exit_code == case.expected_exit, res.output
    assert res.exit_code != EXIT_PULL_TIMEOUT
    assert res.stdout == ""
    err = _parse_single_utf8_json_line(res.stderr)
    assert err == {
        "error": case.wire_code,
        "status_code": case.status_code,
        "message": "refusal detail",
    }
    assert "consumer_id" not in err
    assert route.call_count == 1
    expected = snapshot(
        {
            "bad_request-renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "bad_request", "status_code": 400, "message": "refusal detail"}
exit 20
""",
            "bad_request-release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "bad_request", "status_code": 400, "message": "refusal detail"}
exit 20
""",
            "equal_rank-renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "equal_rank", "status_code": 409, "message": "refusal detail"}
exit 21
""",
            "equal_rank-release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "equal_rank", "status_code": 409, "message": "refusal detail"}
exit 21
""",
            "lease_not_active-renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "lease_not_active", "status_code": 409, "message": "refusal detail"}
exit 22
""",
            "lease_not_active-release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "lease_not_active", "status_code": 409, "message": "refusal detail"}
exit 22
""",
            "lease_not_yours-renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "lease_not_yours", "status_code": 403, "message": "refusal detail"}
exit 23
""",
            "lease_not_yours-release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "lease_not_yours", "status_code": 403, "message": "refusal detail"}
exit 23
""",
            "record_not_held-renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "record_not_held", "status_code": 404, "message": "refusal detail"}
exit 24
""",
            "record_not_held-release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "record_not_held", "status_code": 404, "message": "refusal detail"}
exit 24
""",
            "mark_conflict-renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "mark_conflict", "status_code": 409, "message": "refusal detail"}
exit 25
""",
            "mark_conflict-release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "mark_conflict", "status_code": 409, "message": "refusal detail"}
exit 25
""",
            "too_many_rows-renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "too_many_rows", "status_code": 413, "message": "refusal detail"}
exit 26
""",
            "too_many_rows-release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "too_many_rows", "status_code": 413, "message": "refusal detail"}
exit 26
""",
            "payload_too_large-renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "payload_too_large", "status_code": 413, "message": "refusal detail"}
exit 27
""",
            "payload_too_large-release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "payload_too_large", "status_code": 413, "message": "refusal detail"}
exit 27
""",
            "body_too_large-renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "body_too_large", "status_code": 413, "message": "refusal detail"}
exit 28
""",
            "body_too_large-release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "body_too_large", "status_code": 413, "message": "refusal detail"}
exit 28
""",
            "not_ready-renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "not_ready", "status_code": 503, "message": "refusal detail"}
exit 29
""",
            "not_ready-release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "not_ready", "status_code": 503, "message": "refusal detail"}
exit 29
""",
            "request_timeout-renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "request_timeout", "status_code": 408, "message": "refusal detail"}
exit 30
""",
            "request_timeout-release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "request_timeout", "status_code": 408, "message": "refusal detail"}
exit 30
""",
        }
    )
    assert cli_transcript(args, res, calls=respx2_router.calls) == expected[case_name(request)]


@pytest.mark.parametrize("command", ["renew", "release"])
def test_cli_transport_and_protocol_errors_exit_10_11_12(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    """`renew` and `release` map transport (10), timeout (11), and protocol (12) errors."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    bad_200 = (
        httpx2.Response(HTTPStatus.OK, json={})
        if command == "renew"
        else httpx2.Response(HTTPStatus.OK, json={"pocket": "queued"})
    )
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{command}").mock(
        side_effect=[
            httpx2.ConnectError("down"),
            httpx2.ReadTimeout("slow"),
            bad_200,
        ]
    )

    args = ["--base-url", BASE_URL, command, VALID_UUIDV7, "consumer-1"]

    conn_res = _runner().invoke(app, args, prog_name="pachinko-client")
    assert conn_res.exit_code == EXIT_TRANSPORT_ERROR
    assert conn_res.stdout == ""
    assert _parse_single_utf8_json_line(conn_res.stderr)["error"] == "transport_error"

    timeout_res = _runner().invoke(app, args, prog_name="pachinko-client")
    assert timeout_res.exit_code == EXIT_TRANSPORT_TIMEOUT
    assert timeout_res.stdout == ""
    assert _parse_single_utf8_json_line(timeout_res.stderr)["error"] == "transport_timeout"

    proto_res = _runner().invoke(app, args, prog_name="pachinko-client")
    assert proto_res.exit_code == EXIT_PROTOCOL_ERROR
    assert proto_res.stdout == ""
    proto_err = _parse_single_utf8_json_line(proto_res.stderr)
    assert proto_err["error"] == "protocol_error"
    assert proto_err["status_code"] == HTTPStatus.OK

    assert route.call_count == THREE_CALLS
    runs = [(args, conn_res), (args, timeout_res), (args, proto_res)]
    expected = snapshot(
        {
            "renew": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "transport_error", "message": "HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew: down"}
exit 10

$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "transport_timeout", "message": "HTTP transport timeout during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew: slow"}
exit 11

$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "protocol_error", "status_code": 200, "message": "Missing integer field
...|  'expires_at' in HTTP 200 response."}
exit 12
""",
            "release": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "transport_error", "message": "HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release: down"}
exit 10

$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "transport_timeout", "message": "HTTP transport timeout during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release: slow"}
exit 11

$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "protocol_error", "status_code": 200, "message": "Expected string field
...|  'lease_id' in HTTP 200 response."}
exit 12
""",
        }
    )
    assert _transcripts(runs, respx2_router.calls) == expected[case_name(request)]


def test_cli_release_mismatched_lease_id_exits_12(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A `release` 200 carrying a different `lease_id` exits 12 (`protocol_error`)."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "queued", "lease_id": OTHER_UUIDV7},
    )

    args = ["--base-url", BASE_URL, "release", VALID_UUIDV7, "consumer-1"]
    res = _runner().invoke(app, args, prog_name="pachinko-client")
    assert res.exit_code == EXIT_PROTOCOL_ERROR
    assert res.stdout == ""
    err = _parse_single_utf8_json_line(res.stderr)
    assert err["error"] == "protocol_error"
    assert err["status_code"] == HTTPStatus.OK
    assert route.call_count == 1
    assert cli_transcript(args, res, calls=respx2_router.calls) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab consumer-1
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
err| {"error": "protocol_error", "status_code": 200, "message": "Mismatched lease_id in HTTP
...|  200 release response: expected '01960c90-7c4e-7b2a-9a1b-1234567890ab', got
...|  '01960c90-7c4e-7b2a-9a1b-ffffffffffff'."}
exit 12
""")


@pytest.mark.parametrize("command", ["renew", "release"])
def test_cli_renew_and_release_help_sets_explicit_metavars(
    request: pytest.FixtureRequest,
    command: str,
) -> None:
    """`renew --help` and `release --help` exit 0 and show `LEASE_ID` and `CONSUMER_ID`."""
    args = [command, "--help"]
    res = _runner().invoke(app, args, prog_name="pachinko-client")

    assert res.exit_code == EXIT_OK, res.output
    assert res.stderr == ""
    assert f"Usage: pachinko-client {command} [OPTIONS] {{LEASE_ID}} {{CONSUMER_ID}}" in res.stdout
    assert "LEASE_ID" in res.stdout
    assert "CONSUMER_ID" in res.stdout
    assert "lease_id" not in res.stdout
    assert "consumer_id" not in res.stdout
    expected = snapshot(
        {
            "renew": """\
$ pachinko-client renew --help
out|
out|  Usage: pachinko-client renew [OPTIONS] {LEASE_ID} {CONSUMER_ID}
out|
out|  Extend a consumer's active lease.
out|
out| ╭─ Arguments ──────────────────────────────────────────────────────────────────────────╮
out| │ *    LEASE_ID         <str>  Active lease identifier (UUID). [required]              │
out| │ *    CONSUMER_ID      <str>  Consumer identifier. [required]                         │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --help        <bool>  Show this message and exit.                                    │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""",
            "release": """\
$ pachinko-client release --help
out|
out|  Usage: pachinko-client release [OPTIONS] {LEASE_ID} {CONSUMER_ID}
out|
out|  Release a consumer's active lease and reconcile its held records.
out|
out| ╭─ Arguments ──────────────────────────────────────────────────────────────────────────╮
out| │ *    LEASE_ID         <str>  Active lease identifier (UUID). [required]              │
out| │ *    CONSUMER_ID      <str>  Consumer identifier. [required]                         │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --help        <bool>  Show this message and exit.                                    │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""",
        }
    )
    assert cli_transcript(args, res) == expected[case_name(request)]


@pytest.mark.parametrize(
    ("command_args", "reason"),
    [
        pytest.param(
            ["renew"],
            "Missing argument 'LEASE_ID'.",
            id="renew-missing-lease-id",
        ),
        pytest.param(
            ["renew", VALID_UUIDV7],
            "Missing argument 'CONSUMER_ID'.",
            id="renew-missing-consumer-id",
        ),
        pytest.param(
            ["release"],
            "Missing argument 'LEASE_ID'.",
            id="release-missing-lease-id",
        ),
        pytest.param(
            ["release", VALID_UUIDV7],
            "Missing argument 'CONSUMER_ID'.",
            id="release-missing-consumer-id",
        ),
    ],
)
def test_cli_renew_and_release_usage_errors_exit_two_with_zero_requests(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    command_args: list[str],
    reason: str,
) -> None:
    """Missing `LEASE_ID` or `CONSUMER_ID` keeps Typer usage text and exits 2 with 0 calls."""
    args = ["--base-url", BASE_URL, *command_args]
    res = _runner().invoke(app, args, prog_name="pachinko-client")

    assert res.exit_code == EXIT_INVALID_ARGUMENT, res.output
    assert res.stdout == ""
    assert (
        f"Usage: pachinko-client {command_args[0]} [OPTIONS] {{LEASE_ID}} {{CONSUMER_ID}}"
        in res.stderr
    )
    assert reason in res.stderr
    assert respx2_router.calls.call_count == 0
    expected = snapshot(
        {
            "renew-missing-lease-id": """\
$ pachinko-client --base-url http://pachinko.invalid renew
sent| nothing
err| Usage: pachinko-client renew [OPTIONS] {LEASE_ID} {CONSUMER_ID}
err| Try 'pachinko-client renew --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing argument 'LEASE_ID'.                                                         │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "renew-missing-consumer-id": """\
$ pachinko-client --base-url http://pachinko.invalid renew 01960c90-7c4e-7b2a-9a1b-1234567890ab
sent| nothing
err| Usage: pachinko-client renew [OPTIONS] {LEASE_ID} {CONSUMER_ID}
err| Try 'pachinko-client renew --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing argument 'CONSUMER_ID'.                                                      │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "release-missing-lease-id": """\
$ pachinko-client --base-url http://pachinko.invalid release
sent| nothing
err| Usage: pachinko-client release [OPTIONS] {LEASE_ID} {CONSUMER_ID}
err| Try 'pachinko-client release --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing argument 'LEASE_ID'.                                                         │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "release-missing-consumer-id": """\
$ pachinko-client --base-url http://pachinko.invalid release
...|  01960c90-7c4e-7b2a-9a1b-1234567890ab
sent| nothing
err| Usage: pachinko-client release [OPTIONS] {LEASE_ID} {CONSUMER_ID}
err| Try 'pachinko-client release --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing argument 'CONSUMER_ID'.                                                      │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
        }
    )
    assert cli_transcript(args, res, calls=respx2_router.calls) == expected[case_name(request)]
