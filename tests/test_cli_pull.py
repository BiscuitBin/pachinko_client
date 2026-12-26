# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""CLI tests for `pachinko-client pull` and `pachinko-client lease`."""

import json
from collections.abc import Iterable, Sequence
from http import HTTPStatus

import httpx2
import pytest
import respx2
from inline_snapshot import snapshot
from typer import rich_utils
from typer.testing import CliRunner, Result

from pachinko_client import encode_payload
from pachinko_client.cli import app
from snapshot_views import HELP_WIDTH, case_name, cli_transcript

BASE_URL = "http://pachinko.invalid"
VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"
EXPIRES_AT = 1_700_000_000_000
EXIT_OK = 0
EXIT_INVALID_ARGUMENT = 2
EXIT_NO_POCKET = 4
EXIT_NO_LEASE = 5
EXIT_TRANSPORT_ERROR = 10
EXIT_TRANSPORT_TIMEOUT = 11
EXIT_PROTOCOL_ERROR = 12
EXIT_REQUEST_TIMEOUT = 30
EXIT_PULL_TIMEOUT = 31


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


def _assert_pull_body(request: httpx2.Request, expected_limit: int) -> None:
    """Assert decoded pull request body equals `{"limit": expected_limit}` with true `int`."""
    decoded: object = json.loads(request.content.decode("utf-8"))
    assert isinstance(decoded, dict)
    assert decoded == {"limit": expected_limit}
    assert type(decoded["limit"]) is int


def _transcripts(
    runs: Iterable[tuple[Sequence[str], Result]],
    calls: Iterable[respx2.models.Call],
) -> str:
    """Render several runs that each sent exactly one request."""
    return "\n".join(
        cli_transcript(args, result, calls=[call])
        for (args, result), call in zip(runs, calls, strict=True)
    )


def test_cli_pull_batch_default_limit_and_explicit_limits(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`pull` defaults `--limit` to 1, encodes payloads as canonical base64, and exits 0."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    binary_b64 = encode_payload(b"\x00\x01\xfe\xff")
    route = respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").mock(
        side_effect=[
            httpx2.Response(
                HTTPStatus.OK,
                json={
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [
                        {"record_key": "rec-bin", "rank": -5, "payload": binary_b64},
                        {"record_key": "rec-empty", "rank": 0, "payload": ""},
                    ],
                },
            ),
            httpx2.Response(
                HTTPStatus.OK,
                json={
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [],
                },
            ),
            httpx2.Response(
                HTTPStatus.OK,
                json={
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [],
                },
            ),
        ]
    )

    default_args = ["--base-url", BASE_URL, "pull", "consumer-1"]
    default_res = _runner().invoke(app, default_args)
    assert default_res.exit_code == EXIT_OK, default_res.output
    assert default_res.stderr == ""
    assert _parse_single_utf8_json_line(default_res.stdout) == {
        "outcome": "batch",
        "lease_id": VALID_UUIDV7,
        "pocket_key": "orders",
        "expires_at": EXPIRES_AT,
        "records": [
            {"record_key": "rec-bin", "rank": -5, "payload": binary_b64},
            {"record_key": "rec-empty", "rank": 0, "payload": ""},
        ],
    }

    zero_args = ["--base-url", BASE_URL, "pull", "consumer-1", "--limit", "0"]
    zero_res = _runner().invoke(app, zero_args)
    assert zero_res.exit_code == EXIT_OK, zero_res.output
    assert zero_res.stderr == ""
    assert _parse_single_utf8_json_line(zero_res.stdout) == {
        "outcome": "batch",
        "lease_id": VALID_UUIDV7,
        "pocket_key": "orders",
        "expires_at": EXPIRES_AT,
        "records": [],
    }

    five_args = ["--base-url", BASE_URL, "pull", "consumer-1", "--limit", "5"]
    five_res = _runner().invoke(app, five_args)
    assert five_res.exit_code == EXIT_OK, five_res.output
    assert five_res.stderr == ""

    _assert_pull_body(route.calls[0].request, 1)
    _assert_pull_body(route.calls[1].request, 0)
    _assert_pull_body(route.calls[2].request, 5)
    runs = [(default_args, default_res), (zero_args, zero_res), (five_args, five_res)]
    assert _transcripts(runs, respx2_router.calls) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
out| {"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key":
...|  "orders", "expires_at": 1700000000000, "records": [{"record_key": "rec-bin", "rank": -5,
...|  "payload": "AAH+/w=="}, {"record_key": "rec-empty", "rank": 0, "payload": ""}]}
exit 0

$ pachinko-client --base-url http://pachinko.invalid pull consumer-1 --limit 0
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":0}
out| {"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key":
...|  "orders", "expires_at": 1700000000000, "records": []}
exit 0

$ pachinko-client --base-url http://pachinko.invalid pull consumer-1 --limit 5
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":5}
out| {"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key":
...|  "orders", "expires_at": 1700000000000, "records": []}
exit 0
""")


def test_cli_pull_no_pocket_exits_four(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`pull` prints `{"outcome": "no_pocket"}` on stdout (empty stderr) and exits 4."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").respond(
        HTTPStatus.OK,
        json={"outcome": "no_pocket"},
    )

    args = ["--base-url", BASE_URL, "pull", "consumer-1"]
    result = _runner().invoke(app, args)
    assert result.exit_code == EXIT_NO_POCKET, result.output
    assert result.stderr == ""
    assert _parse_single_utf8_json_line(result.stdout) == {"outcome": "no_pocket"}
    assert route.call_count == 1
    _assert_pull_body(route.calls[0].request, 1)
    assert cli_transcript(args, result, calls=respx2_router.calls) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
out| {"outcome": "no_pocket"}
exit 4
""")


def test_cli_pull_invalid_arguments_exit_two_with_zero_requests(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negative `--limit`, empty consumer id, or missing base URL exits 2 with 0 requests."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    transcripts: list[str] = []
    for args in (
        ["pull", "consumer-1"],
        ["--base-url", BASE_URL, "pull", ""],
        ["--base-url", BASE_URL, "pull", "consumer-1", "--limit", "-1"],
    ):
        res = _runner().invoke(app, args)
        assert res.exit_code == EXIT_INVALID_ARGUMENT, (args, res.output)
        assert res.stdout == ""
        err = _parse_single_utf8_json_line(res.stderr)
        assert err["error"] == "invalid_argument"
        assert isinstance(err["message"], str)
        transcripts.append(cli_transcript(args, res, calls=respx2_router.calls))

    assert respx2_router.calls.call_count == 0
    assert "\n".join(transcripts) == snapshot("""\
$ pachinko-client pull consumer-1
sent| nothing
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2

$ pachinko-client --base-url http://pachinko.invalid pull ''
sent| nothing
err| {"error": "invalid_argument", "message": "consumer_id must not be empty."}
exit 2

$ pachinko-client --base-url http://pachinko.invalid pull consumer-1 --limit -1
sent| nothing
err| {"error": "invalid_argument", "message": "limit must be >= 0."}
exit 2
""")


def test_cli_pull_408_exits_31_with_raw_consumer_id_and_encoded_path(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`pull` 408 exits 31 and emits raw unencoded `consumer_id` while encoding the path."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    raw_id = "consumer/1 %"
    route = respx2_router.route(method="POST", host="pachinko.invalid").respond(
        HTTPStatus.REQUEST_TIMEOUT,
        json={"error": "request_timeout", "message": "owner busy"},
    )

    args = ["--base-url", BASE_URL, "pull", raw_id]
    res = _runner().invoke(app, args)
    assert res.exit_code == EXIT_PULL_TIMEOUT, res.output
    assert res.stdout == ""
    assert _parse_single_utf8_json_line(res.stderr) == {
        "error": "request_timeout",
        "status_code": 408,
        "message": "owner busy",
        "consumer_id": raw_id,
    }
    assert route.call_count == 1
    assert route.calls[0].request.url.raw_path == b"/consumers/consumer%2F1%20%25/pull"
    assert cli_transcript(args, res, calls=respx2_router.calls) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid pull 'consumer/1 %'
sent| POST http://pachinko.invalid/consumers/consumer%2F1%20%25/pull (application/json)
sent| {"limit":1}
err| {"error": "request_timeout", "status_code": 408, "message": "owner busy", "consumer_id":
...|  "consumer/1 %"}
exit 31
""")


@pytest.mark.parametrize(
    ("status_code", "wire_code", "expected_exit"),
    [
        pytest.param(400, "bad_request", 20, id="bad_request"),
        pytest.param(409, "equal_rank", 21, id="equal_rank"),
        pytest.param(409, "lease_not_active", 22, id="lease_not_active"),
        pytest.param(403, "lease_not_yours", 23, id="lease_not_yours"),
        pytest.param(404, "record_not_held", 24, id="record_not_held"),
        pytest.param(409, "mark_conflict", 25, id="mark_conflict"),
        pytest.param(413, "too_many_rows", 26, id="too_many_rows"),
        pytest.param(413, "payload_too_large", 27, id="payload_too_large"),
        pytest.param(413, "body_too_large", 28, id="body_too_large"),
        pytest.param(503, "not_ready", 29, id="not_ready"),
    ],
)
def test_cli_pull_refusal_exit_codes(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    wire_code: str,
    expected_exit: int,
) -> None:
    """`pull` maps every non-408 refusal class to its documented exit code and stderr JSON."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").respond(
        status_code,
        json={"error": wire_code, "message": "refusal detail"},
    )

    args = ["--base-url", BASE_URL, "pull", "consumer-1"]
    res = _runner().invoke(app, args)
    assert res.exit_code == expected_exit, res.output
    assert res.stdout == ""
    assert _parse_single_utf8_json_line(res.stderr) == {
        "error": wire_code,
        "status_code": status_code,
        "message": "refusal detail",
    }
    expected = snapshot(
        {
            "bad_request": """\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "bad_request", "status_code": 400, "message": "refusal detail"}
exit 20
""",
            "equal_rank": """\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "equal_rank", "status_code": 409, "message": "refusal detail"}
exit 21
""",
            "lease_not_active": """\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "lease_not_active", "status_code": 409, "message": "refusal detail"}
exit 22
""",
            "lease_not_yours": """\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "lease_not_yours", "status_code": 403, "message": "refusal detail"}
exit 23
""",
            "record_not_held": """\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "record_not_held", "status_code": 404, "message": "refusal detail"}
exit 24
""",
            "mark_conflict": """\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "mark_conflict", "status_code": 409, "message": "refusal detail"}
exit 25
""",
            "too_many_rows": """\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "too_many_rows", "status_code": 413, "message": "refusal detail"}
exit 26
""",
            "payload_too_large": """\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "payload_too_large", "status_code": 413, "message": "refusal detail"}
exit 27
""",
            "body_too_large": """\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "body_too_large", "status_code": 413, "message": "refusal detail"}
exit 28
""",
            "not_ready": """\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "not_ready", "status_code": 503, "message": "refusal detail"}
exit 29
""",
        }
    )
    assert cli_transcript(args, res, calls=respx2_router.calls) == expected[wire_code]


def test_cli_pull_transport_and_protocol_exit_codes(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`pull` maps transport, timeout, and protocol errors to uniform exit codes 10, 11, 12."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").mock(
        side_effect=[
            httpx2.ConnectError("down"),
            httpx2.ReadTimeout("slow"),
            httpx2.Response(HTTPStatus.OK, json={"outcome": "nothing_claimed"}),
        ]
    )

    args = ["--base-url", BASE_URL, "pull", "consumer-1"]
    conn_res = _runner().invoke(app, args)
    assert conn_res.exit_code == EXIT_TRANSPORT_ERROR
    assert conn_res.stdout == ""
    assert _parse_single_utf8_json_line(conn_res.stderr)["error"] == "transport_error"

    timeout_res = _runner().invoke(app, args)
    assert timeout_res.exit_code == EXIT_TRANSPORT_TIMEOUT
    assert timeout_res.stdout == ""
    assert _parse_single_utf8_json_line(timeout_res.stderr)["error"] == "transport_timeout"

    proto_res = _runner().invoke(app, args)
    assert proto_res.exit_code == EXIT_PROTOCOL_ERROR
    assert proto_res.stdout == ""
    proto_err = _parse_single_utf8_json_line(proto_res.stderr)
    assert proto_err["error"] == "protocol_error"
    assert proto_err["status_code"] == HTTPStatus.OK
    runs = [(args, conn_res), (args, timeout_res), (args, proto_res)]
    assert _transcripts(runs, respx2_router.calls) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "transport_error", "message": "HTTP transport error during POST
...|  /consumers/consumer-1/pull: down"}
exit 10

$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "transport_timeout", "message": "HTTP transport timeout during POST
...|  /consumers/consumer-1/pull: slow"}
exit 11

$ pachinko-client --base-url http://pachinko.invalid pull consumer-1
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
err| {"error": "protocol_error", "status_code": 200, "message": "Unknown value
...|  'nothing_claimed' for enum field 'outcome' in HTTP 200 response."}
exit 12
""")


def test_cli_lease_present_prints_exact_json_and_exits_zero(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`lease` prints `{"lease": {...}}` with canonical base64 payloads and marks and exits 0."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    binary_b64 = encode_payload(b"\x01\x02\xfe\xff")
    route = respx2_router.route(method="GET", host="pachinko.invalid").respond(
        HTTPStatus.OK,
        json={
            "lease_id": VALID_UUIDV7,
            "pocket_key": "orders",
            "expires_at": EXPIRES_AT,
            "records": [
                {
                    "record_key": "rec-u",
                    "rank": 1,
                    "payload": binary_b64,
                    "mark": "unsettled",
                },
                {
                    "record_key": "rec-a",
                    "rank": 2,
                    "payload": "",
                    "mark": "acked",
                },
                {
                    "record_key": "rec-n",
                    "rank": 3,
                    "payload": encode_payload(b"nacked"),
                    "mark": "nacked",
                },
            ],
        },
    )

    args = ["--base-url", BASE_URL, "lease", "consumer/1 %"]
    res = _runner().invoke(app, args)
    assert res.exit_code == EXIT_OK, res.output
    assert res.stderr == ""
    assert _parse_single_utf8_json_line(res.stdout) == {
        "lease": {
            "lease_id": VALID_UUIDV7,
            "pocket_key": "orders",
            "expires_at": EXPIRES_AT,
            "records": [
                {
                    "record_key": "rec-u",
                    "rank": 1,
                    "payload": binary_b64,
                    "mark": "unsettled",
                },
                {
                    "record_key": "rec-a",
                    "rank": 2,
                    "payload": "",
                    "mark": "acked",
                },
                {
                    "record_key": "rec-n",
                    "rank": 3,
                    "payload": encode_payload(b"nacked"),
                    "mark": "nacked",
                },
            ],
        }
    }
    assert route.call_count == 1
    assert route.calls[0].request.url.raw_path == b"/consumers/consumer%2F1%20%25/lease"
    assert cli_transcript(args, res, calls=respx2_router.calls) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid lease 'consumer/1 %'
sent| GET http://pachinko.invalid/consumers/consumer%2F1%20%25/lease
out| {"lease": {"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": [{"record_key": "rec-u", "rank": 1, "payload":
...|  "AQL+/w==", "mark": "unsettled"}, {"record_key": "rec-a", "rank": 2, "payload": "",
...|  "mark": "acked"}, {"record_key": "rec-n", "rank": 3, "payload": "bmFja2Vk", "mark":
...|  "nacked"}]}}
exit 0
""")


def test_cli_lease_none_exits_five(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`lease` on 204 prints `{"lease": null}` on stdout (empty stderr) and exits 5."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(
        HTTPStatus.NO_CONTENT,
    )

    args = ["--base-url", BASE_URL, "lease", "consumer-1"]
    res = _runner().invoke(app, args)
    assert res.exit_code == EXIT_NO_LEASE, res.output
    assert res.stderr == ""
    assert _parse_single_utf8_json_line(res.stdout) == {"lease": None}
    assert route.call_count == 1
    assert cli_transcript(args, res, calls=respx2_router.calls) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
out| {"lease": null}
exit 5
""")


def test_cli_lease_invalid_arguments_exit_two_with_zero_requests(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty consumer id or missing base URL on `lease` exits 2 with zero requests."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    transcripts: list[str] = []
    for args in (
        ["lease", "consumer-1"],
        ["--base-url", BASE_URL, "lease", ""],
    ):
        res = _runner().invoke(app, args)
        assert res.exit_code == EXIT_INVALID_ARGUMENT, (args, res.output)
        assert res.stdout == ""
        err = _parse_single_utf8_json_line(res.stderr)
        assert err["error"] == "invalid_argument"
        assert isinstance(err["message"], str)
        transcripts.append(cli_transcript(args, res, calls=respx2_router.calls))

    assert respx2_router.calls.call_count == 0
    assert "\n".join(transcripts) == snapshot("""\
$ pachinko-client lease consumer-1
sent| nothing
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2

$ pachinko-client --base-url http://pachinko.invalid lease ''
sent| nothing
err| {"error": "invalid_argument", "message": "consumer_id must not be empty."}
exit 2
""")


@pytest.mark.parametrize(
    ("status_code", "wire_code", "expected_exit"),
    [
        pytest.param(400, "bad_request", 20, id="bad_request"),
        pytest.param(409, "equal_rank", 21, id="equal_rank"),
        pytest.param(409, "lease_not_active", 22, id="lease_not_active"),
        pytest.param(403, "lease_not_yours", 23, id="lease_not_yours"),
        pytest.param(404, "record_not_held", 24, id="record_not_held"),
        pytest.param(409, "mark_conflict", 25, id="mark_conflict"),
        pytest.param(413, "too_many_rows", 26, id="too_many_rows"),
        pytest.param(413, "payload_too_large", 27, id="payload_too_large"),
        pytest.param(413, "body_too_large", 28, id="body_too_large"),
        pytest.param(503, "not_ready", 29, id="not_ready"),
        pytest.param(408, "request_timeout", EXIT_REQUEST_TIMEOUT, id="request_timeout"),
    ],
)
def test_cli_lease_refusal_exit_codes(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    wire_code: str,
    expected_exit: int,
) -> None:
    """`lease` maps all 11 refusal classes (with 408 exiting 30, never 31)."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(
        status_code,
        json={"error": wire_code, "message": "refusal detail"},
    )

    args = ["--base-url", BASE_URL, "lease", "consumer-1"]
    res = _runner().invoke(app, args)
    assert res.exit_code == expected_exit, res.output
    assert res.stdout == ""
    assert _parse_single_utf8_json_line(res.stderr) == {
        "error": wire_code,
        "status_code": status_code,
        "message": "refusal detail",
    }
    expected = snapshot(
        {
            "bad_request": """\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "bad_request", "status_code": 400, "message": "refusal detail"}
exit 20
""",
            "equal_rank": """\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "equal_rank", "status_code": 409, "message": "refusal detail"}
exit 21
""",
            "lease_not_active": """\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "lease_not_active", "status_code": 409, "message": "refusal detail"}
exit 22
""",
            "lease_not_yours": """\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "lease_not_yours", "status_code": 403, "message": "refusal detail"}
exit 23
""",
            "record_not_held": """\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "record_not_held", "status_code": 404, "message": "refusal detail"}
exit 24
""",
            "mark_conflict": """\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "mark_conflict", "status_code": 409, "message": "refusal detail"}
exit 25
""",
            "too_many_rows": """\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "too_many_rows", "status_code": 413, "message": "refusal detail"}
exit 26
""",
            "payload_too_large": """\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "payload_too_large", "status_code": 413, "message": "refusal detail"}
exit 27
""",
            "body_too_large": """\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "body_too_large", "status_code": 413, "message": "refusal detail"}
exit 28
""",
            "not_ready": """\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "not_ready", "status_code": 503, "message": "refusal detail"}
exit 29
""",
            "request_timeout": """\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "request_timeout", "status_code": 408, "message": "refusal detail"}
exit 30
""",
        }
    )
    assert cli_transcript(args, res, calls=respx2_router.calls) == expected[wire_code]


def test_cli_lease_transport_and_protocol_exit_codes(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`lease` maps transport, timeout, and protocol errors to uniform exit codes 10, 11, 12."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").mock(
        side_effect=[
            httpx2.ConnectError("down"),
            httpx2.ReadTimeout("slow"),
            httpx2.Response(HTTPStatus.NO_CONTENT, content=b"non-empty"),
        ]
    )

    args = ["--base-url", BASE_URL, "lease", "consumer-1"]
    conn_res = _runner().invoke(app, args)
    assert conn_res.exit_code == EXIT_TRANSPORT_ERROR
    assert conn_res.stdout == ""
    assert _parse_single_utf8_json_line(conn_res.stderr)["error"] == "transport_error"

    timeout_res = _runner().invoke(app, args)
    assert timeout_res.exit_code == EXIT_TRANSPORT_TIMEOUT
    assert timeout_res.stdout == ""
    assert _parse_single_utf8_json_line(timeout_res.stderr)["error"] == "transport_timeout"

    proto_res = _runner().invoke(app, args)
    assert proto_res.exit_code == EXIT_PROTOCOL_ERROR
    assert proto_res.stdout == ""
    proto_err = _parse_single_utf8_json_line(proto_res.stderr)
    assert proto_err["error"] == "protocol_error"
    assert proto_err["status_code"] == HTTPStatus.NO_CONTENT
    runs = [(args, conn_res), (args, timeout_res), (args, proto_res)]
    assert _transcripts(runs, respx2_router.calls) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "transport_error", "message": "HTTP transport error during GET
...|  /consumers/consumer-1/lease: down"}
exit 10

$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "transport_timeout", "message": "HTTP transport timeout during GET
...|  /consumers/consumer-1/lease: slow"}
exit 11

$ pachinko-client --base-url http://pachinko.invalid lease consumer-1
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
err| {"error": "protocol_error", "status_code": 204, "message": "Expected empty body on HTTP
...|  204 from GET /consumers/{consumer_id}/lease."}
exit 12
""")


@pytest.mark.parametrize("command", ["pull", "lease"])
def test_cli_pull_and_lease_help(command: str) -> None:
    """`pull --help` and `lease --help` exit 0 and name `CONSUMER_ID` and `--limit INT`."""
    args = [command, "--help"]
    res = _runner().invoke(app, args, prog_name="pachinko-client")

    assert res.exit_code == EXIT_OK, res.output
    assert res.stderr == ""
    assert f"Usage: pachinko-client {command} [OPTIONS] {{CONSUMER_ID}}" in res.stdout
    assert "consumer_id" not in res.stdout
    assert "<int>" not in res.stdout
    limit_rows = [row.split() for row in res.stdout.splitlines() if "--limit" in row]
    assert [row[1:3] for row in limit_rows] == ([["--limit", "INT"]] if command == "pull" else [])
    expected = snapshot(
        {
            "pull": """\
$ pachinko-client pull --help
out|
out|  Usage: pachinko-client pull [OPTIONS] {CONSUMER_ID}
out|
out|  Pull a batch of records for a consumer.
out|
out| ╭─ Arguments ──────────────────────────────────────────────────────────────────────────╮
out| │ *    CONSUMER_ID      <str>  Consumer identifier. [required]                         │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --limit        INT     Maximum number of records to pull. [default: 1]               │
out| │ --help         <bool>  Show this message and exit.                                   │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""",
            "lease": """\
$ pachinko-client lease --help
out|
out|  Usage: pachinko-client lease [OPTIONS] {CONSUMER_ID}
out|
out|  Read a consumer's active lease without extending it.
out|
out| ╭─ Arguments ──────────────────────────────────────────────────────────────────────────╮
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
    assert cli_transcript(args, res) == expected[command]


@pytest.mark.parametrize(
    ("command_args", "reason"),
    [
        pytest.param(
            ["pull"],
            "Missing argument 'CONSUMER_ID'.",
            id="pull-missing-consumer-id",
        ),
        pytest.param(
            ["lease"],
            "Missing argument 'CONSUMER_ID'.",
            id="lease-missing-consumer-id",
        ),
        pytest.param(
            ["pull", "consumer-1", "--limit", "many"],
            "Invalid value for '--limit': Input should be a valid integer",
            id="pull-non-integer-limit",
        ),
    ],
)
def test_cli_pull_and_lease_usage_errors_exit_two_with_zero_requests(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    command_args: list[str],
    reason: str,
) -> None:
    """A missing consumer id or non-integer `--limit` keeps Typer's usage text and exits 2."""
    args = ["--base-url", BASE_URL, *command_args]
    res = _runner().invoke(app, args, prog_name="pachinko-client")

    assert res.exit_code == EXIT_INVALID_ARGUMENT, res.output
    assert res.stdout == ""
    assert f"Usage: pachinko-client {command_args[0]} [OPTIONS] {{CONSUMER_ID}}" in res.stderr
    assert reason in res.stderr
    assert respx2_router.calls.call_count == 0
    expected = snapshot(
        {
            "pull-missing-consumer-id": """\
$ pachinko-client --base-url http://pachinko.invalid pull
sent| nothing
err| Usage: pachinko-client pull [OPTIONS] {CONSUMER_ID}
err| Try 'pachinko-client pull --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing argument 'CONSUMER_ID'.                                                      │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "lease-missing-consumer-id": """\
$ pachinko-client --base-url http://pachinko.invalid lease
sent| nothing
err| Usage: pachinko-client lease [OPTIONS] {CONSUMER_ID}
err| Try 'pachinko-client lease --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing argument 'CONSUMER_ID'.                                                      │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "pull-non-integer-limit": """\
$ pachinko-client --base-url http://pachinko.invalid pull consumer-1 --limit many
sent| nothing
err| Usage: pachinko-client pull [OPTIONS] {CONSUMER_ID}
err| Try 'pachinko-client pull --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Invalid value for '--limit': Input should be a valid integer, unable to parse string │
err| │ as an integer                                                                        │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
        }
    )
    transcript = cli_transcript(args, res, calls=respx2_router.calls)
    assert transcript == expected[case_name(request)]
