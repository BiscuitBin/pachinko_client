# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""CLI tests for `pachinko-client pull` and `pachinko-client lease`."""

import json
from http import HTTPStatus

import httpx2
import pytest
import respx2
from typer.testing import CliRunner

from pachinko_client import encode_payload
from pachinko_client.cli import app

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

    default_res = _runner().invoke(app, ["--base-url", BASE_URL, "pull", "consumer-1"])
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

    zero_res = _runner().invoke(
        app,
        ["--base-url", BASE_URL, "pull", "consumer-1", "--limit", "0"],
    )
    assert zero_res.exit_code == EXIT_OK, zero_res.output
    assert zero_res.stderr == ""
    assert _parse_single_utf8_json_line(zero_res.stdout) == {
        "outcome": "batch",
        "lease_id": VALID_UUIDV7,
        "pocket_key": "orders",
        "expires_at": EXPIRES_AT,
        "records": [],
    }

    five_res = _runner().invoke(
        app,
        ["--base-url", BASE_URL, "pull", "consumer-1", "--limit", "5"],
    )
    assert five_res.exit_code == EXIT_OK, five_res.output
    assert five_res.stderr == ""

    _assert_pull_body(route.calls[0].request, 1)
    _assert_pull_body(route.calls[1].request, 0)
    _assert_pull_body(route.calls[2].request, 5)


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

    result = _runner().invoke(app, ["--base-url", BASE_URL, "pull", "consumer-1"])
    assert result.exit_code == EXIT_NO_POCKET, result.output
    assert result.stderr == ""
    assert _parse_single_utf8_json_line(result.stdout) == {"outcome": "no_pocket"}
    assert route.call_count == 1
    _assert_pull_body(route.calls[0].request, 1)


def test_cli_pull_invalid_arguments_exit_two_with_zero_requests(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negative `--limit`, empty consumer id, or missing base URL exits 2 with 0 requests."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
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

    assert respx2_router.calls.call_count == 0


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

    res = _runner().invoke(app, ["--base-url", BASE_URL, "pull", raw_id])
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

    res = _runner().invoke(app, ["--base-url", BASE_URL, "pull", "consumer-1"])
    assert res.exit_code == expected_exit, res.output
    assert res.stdout == ""
    assert _parse_single_utf8_json_line(res.stderr) == {
        "error": wire_code,
        "status_code": status_code,
        "message": "refusal detail",
    }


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

    conn_res = _runner().invoke(app, ["--base-url", BASE_URL, "pull", "consumer-1"])
    assert conn_res.exit_code == EXIT_TRANSPORT_ERROR
    assert conn_res.stdout == ""
    assert _parse_single_utf8_json_line(conn_res.stderr)["error"] == "transport_error"

    timeout_res = _runner().invoke(app, ["--base-url", BASE_URL, "pull", "consumer-1"])
    assert timeout_res.exit_code == EXIT_TRANSPORT_TIMEOUT
    assert timeout_res.stdout == ""
    assert _parse_single_utf8_json_line(timeout_res.stderr)["error"] == "transport_timeout"

    proto_res = _runner().invoke(app, ["--base-url", BASE_URL, "pull", "consumer-1"])
    assert proto_res.exit_code == EXIT_PROTOCOL_ERROR
    assert proto_res.stdout == ""
    proto_err = _parse_single_utf8_json_line(proto_res.stderr)
    assert proto_err["error"] == "protocol_error"
    assert proto_err["status_code"] == HTTPStatus.OK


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

    res = _runner().invoke(app, ["--base-url", BASE_URL, "lease", "consumer/1 %"])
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


def test_cli_lease_none_exits_five(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`lease` on 204 prints `{"lease": null}` on stdout (empty stderr) and exits 5."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(
        HTTPStatus.NO_CONTENT,
    )

    res = _runner().invoke(app, ["--base-url", BASE_URL, "lease", "consumer-1"])
    assert res.exit_code == EXIT_NO_LEASE, res.output
    assert res.stderr == ""
    assert _parse_single_utf8_json_line(res.stdout) == {"lease": None}
    assert route.call_count == 1


def test_cli_lease_invalid_arguments_exit_two_with_zero_requests(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty consumer id or missing base URL on `lease` exits 2 with zero requests."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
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

    assert respx2_router.calls.call_count == 0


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

    res = _runner().invoke(app, ["--base-url", BASE_URL, "lease", "consumer-1"])
    assert res.exit_code == expected_exit, res.output
    assert res.stdout == ""
    assert _parse_single_utf8_json_line(res.stderr) == {
        "error": wire_code,
        "status_code": status_code,
        "message": "refusal detail",
    }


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

    conn_res = _runner().invoke(app, ["--base-url", BASE_URL, "lease", "consumer-1"])
    assert conn_res.exit_code == EXIT_TRANSPORT_ERROR
    assert conn_res.stdout == ""
    assert _parse_single_utf8_json_line(conn_res.stderr)["error"] == "transport_error"

    timeout_res = _runner().invoke(app, ["--base-url", BASE_URL, "lease", "consumer-1"])
    assert timeout_res.exit_code == EXIT_TRANSPORT_TIMEOUT
    assert timeout_res.stdout == ""
    assert _parse_single_utf8_json_line(timeout_res.stderr)["error"] == "transport_timeout"

    proto_res = _runner().invoke(app, ["--base-url", BASE_URL, "lease", "consumer-1"])
    assert proto_res.exit_code == EXIT_PROTOCOL_ERROR
    assert proto_res.stdout == ""
    proto_err = _parse_single_utf8_json_line(proto_res.stderr)
    assert proto_err["error"] == "protocol_error"
    assert proto_err["status_code"] == HTTPStatus.NO_CONTENT
