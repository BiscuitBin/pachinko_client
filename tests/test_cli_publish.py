# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""CLI tests for `pachinko-client publish` (CliRunner, respx2, Pact, and subprocesses)."""

import base64
import io
import json
import os
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

import httpx2
import pytest
import respx2
from inline_snapshot import snapshot
from typer import rich_utils
from typer.testing import CliRunner

from pachinko_client import InvalidArgumentError
from pachinko_client.cli import _read_binary_stream, _read_payload_bytes, app
from pact_harness import managed_pact_harness
from snapshot_views import HELP_WIDTH, case_name, cli_transcript

BASE_URL = "http://pachinko.invalid"
MIN_INT64 = -(2**63)
MAX_INT64 = (2**63) - 1
EXIT_OK = 0
EXIT_INVALID_ARGUMENT = 2
EXIT_TRANSPORT_ERROR = 10
EXIT_TRANSPORT_TIMEOUT = 11
EXIT_PROTOCOL_ERROR = 12
BINARY_PAYLOAD = b"\xff\x00\xfe\r\nabc"
BINARY_PAYLOAD_B64 = base64.b64encode(BINARY_PAYLOAD).decode("ascii")
MISSING_BASE_URL_MSG = "Missing required --base-url option or PACHINKO_BASE_URL."


@dataclass(frozen=True, slots=True)
class _CliRefusalCase:
    status_code: HTTPStatus
    code: str
    message: str
    exit_code: int


CLI_REFUSAL_CASES: list[_CliRefusalCase] = [
    _CliRefusalCase(HTTPStatus.BAD_REQUEST, "bad_request", "invalid json body", 20),
    _CliRefusalCase(HTTPStatus.CONFLICT, "equal_rank", "record already exists at rank 10", 21),
    _CliRefusalCase(HTTPStatus.CONFLICT, "lease_not_active", "lease ended", 22),
    _CliRefusalCase(HTTPStatus.FORBIDDEN, "lease_not_yours", "owned by another consumer", 23),
    _CliRefusalCase(HTTPStatus.NOT_FOUND, "record_not_held", "record not held", 24),
    _CliRefusalCase(HTTPStatus.CONFLICT, "mark_conflict", "already acked", 25),
    _CliRefusalCase(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "too_many_rows", "too many rows", 26),
    _CliRefusalCase(
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        "payload_too_large",
        "row 1 payload exceeds limit",
        27,
    ),
    _CliRefusalCase(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body_too_large", "body > 16 MiB", 28),
    _CliRefusalCase(HTTPStatus.SERVICE_UNAVAILABLE, "not_ready", "stopping", 29),
    _CliRefusalCase(HTTPStatus.REQUEST_TIMEOUT, "request_timeout", "owner queue timed out", 30),
]


def _runner() -> CliRunner:
    return CliRunner(env={"COLUMNS": "200", "TERMINAL_WIDTH": "200"})


def _console_script() -> str:
    script = shutil.which("pachinko-client", path=str(Path(sys.executable).parent))
    assert script is not None, f"no pachinko-client console script beside {sys.executable}"
    return script


def _closed_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        address: tuple[str, int] = sock.getsockname()
        return address[1]


def _subprocess_env(*, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    for var in (
        "PACHINKO_BASE_URL",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "GITHUB_ACTIONS",
        "FORCE_COLOR",
        "PY_COLORS",
        "CLICOLOR_FORCE",
    ):
        env.pop(var, None)
    env.update(
        {
            "NO_COLOR": "1",
            "_TYPER_FORCE_DISABLE_TERMINAL": "1",
            "COLUMNS": "200",
            "TERMINAL_WIDTH": "200",
        }
    )
    if extra is not None:
        env.update(extra)
    return env


def _parse_single_utf8_json_line(stream: str | bytes) -> dict[str, object]:
    text = stream.decode("utf-8", errors="strict") if isinstance(stream, bytes) else stream
    text.encode("utf-8", errors="strict")
    lines = text.splitlines()
    assert len(lines) == 1, f"expected single JSON line, got {lines!r}"
    parsed: object = json.loads(lines[0])
    assert isinstance(parsed, dict)
    return parsed


@pytest.fixture(autouse=True)
def plain_help_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force plain help of one width regardless of terminal size or CI color settings."""
    monkeypatch.setattr(rich_utils, "FORCE_TERMINAL", False)
    monkeypatch.setattr(rich_utils, "MAX_WIDTH", HELP_WIDTH)


def test_cli_publish_help_matches_spec_metavars() -> None:
    """`publish --help` shows `POCKET_KEY`, `RECORD_KEY`, `--rank INT`, `--payload-file PATH`."""
    result = _runner().invoke(app, ["publish", "--help"], prog_name="pachinko-client")

    assert result.exit_code == EXIT_OK, result.output
    assert result.stderr == ""
    assert "Usage: pachinko-client publish [OPTIONS] {POCKET_KEY} {RECORD_KEY}" in result.stdout
    for token in ("POCKET_KEY", "RECORD_KEY", "--rank", "INT", "--payload-file", "PATH"):
        assert token in result.stdout
    assert "{pocket_key}" not in result.stdout
    assert "{record_key}" not in result.stdout
    assert "<int>" not in result.stdout
    assert cli_transcript(["publish", "--help"], result) == snapshot("""\
$ pachinko-client publish --help
out|
out|  Usage: pachinko-client publish [OPTIONS] {POCKET_KEY} {RECORD_KEY}
out|
out|  Publish one record to a pocket.
out|
out|  The default write timeout (10 s) covers the whole JSON upload, not an idle stall. For
out|  large
out|  payloads on slow links, pass the root `--timeout` option before the command (for
out|  example
out|  `pachinko-client --timeout 60 publish ...`); it sets every HTTP phase, and a value
out|  below 35 s
out|  also lowers the 35 s read timeout sitting above the service's default 30 s request
out|  timeout.
out|
out| ╭─ Arguments ──────────────────────────────────────────────────────────────────────────╮
out| │ *    POCKET_KEY      <str>  Pocket key to publish into. [required]                   │
out| │ *    RECORD_KEY      <str>  Record key within the pocket. [required]                 │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ *  --rank                INT     Signed 64-bit integer rank. [required]              │
out| │    --payload-file        PATH    File path to read raw payload bytes from, or '-'    │
out| │                                  for binary stdin. For large payloads on slow links, │
out| │                                  pass the root --timeout option before the command   │
out| │                                  (e.g. `pachinko-client --timeout 60 publish ...`):  │
out| │                                  it sets every HTTP phase, including the             │
out| │                                  whole-upload write timeout, and a value below 35 s  │
out| │                                  also lowers the 35 s read timeout sitting above the │
out| │                                  service's default 30 s request timeout.             │
out| │                                  [default: -]                                        │
out| │    --help                <bool>  Show this message and exit.                         │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""")


@pytest.mark.parametrize("wire_outcome", ["created", "new_key", "superseded", "stale"])
def test_cli_publish_outcomes(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    wire_outcome: str,
) -> None:
    """`publish` prints single-line outcome JSON to stdout and exits 0 for every outcome."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": wire_outcome})
    )

    args = ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", "7"]
    result = _runner().invoke(app, args, input=b"hello")

    assert result.exit_code == EXIT_OK, result.output
    assert _parse_single_utf8_json_line(result.stdout) == {"outcome": wire_outcome}
    assert result.stderr == ""
    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content.decode("utf-8")) == {
        "rank": 7,
        "payload": "aGVsbG8=",
    }
    expected = snapshot(
        {
            "created": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 7
stdin| b'hello'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":7,"payload":"aGVsbG8="}
out| {"outcome": "created"}
exit 0
""",
            "new_key": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 7
stdin| b'hello'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":7,"payload":"aGVsbG8="}
out| {"outcome": "new_key"}
exit 0
""",
            "superseded": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 7
stdin| b'hello'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":7,"payload":"aGVsbG8="}
out| {"outcome": "superseded"}
exit 0
""",
            "stale": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 7
stdin| b'hello'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":7,"payload":"aGVsbG8="}
out| {"outcome": "stale"}
exit 0
""",
        }
    )
    transcript = cli_transcript(args, result, stdin=b"hello", calls=respx2_router.calls)
    assert transcript == expected[wire_outcome]


@pytest.mark.parametrize(
    "case",
    CLI_REFUSAL_CASES,
    ids=[f"{case.exit_code}-{case.code}" for case in CLI_REFUSAL_CASES],
)
def test_cli_publish_all_eleven_refusal_classes(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    case: _CliRefusalCase,
) -> None:
    """`publish` emits full refusal JSON on stderr and the documented exit code for all 11 rows."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(
        return_value=httpx2.Response(
            case.status_code,
            json={"error": case.code, "message": case.message},
        )
    )

    args = ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", "1"]
    result = _runner().invoke(app, args, input=b"ok")

    assert result.exit_code == case.exit_code
    assert result.stdout == ""
    assert _parse_single_utf8_json_line(result.stderr) == {
        "error": case.code,
        "status_code": int(case.status_code),
        "message": case.message,
    }
    expected = snapshot(
        {
            "bad_request": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
err| {"error": "bad_request", "status_code": 400, "message": "invalid json body"}
exit 20
""",
            "equal_rank": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
err| {"error": "equal_rank", "status_code": 409, "message": "record already exists at rank 10"}
exit 21
""",
            "lease_not_active": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
err| {"error": "lease_not_active", "status_code": 409, "message": "lease ended"}
exit 22
""",
            "lease_not_yours": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
err| {"error": "lease_not_yours", "status_code": 403, "message": "owned by another consumer"}
exit 23
""",
            "record_not_held": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
err| {"error": "record_not_held", "status_code": 404, "message": "record not held"}
exit 24
""",
            "mark_conflict": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
err| {"error": "mark_conflict", "status_code": 409, "message": "already acked"}
exit 25
""",
            "too_many_rows": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
err| {"error": "too_many_rows", "status_code": 413, "message": "too many rows"}
exit 26
""",
            "payload_too_large": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
err| {"error": "payload_too_large", "status_code": 413, "message": "row 1 payload exceeds
...|  limit"}
exit 27
""",
            "body_too_large": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
err| {"error": "body_too_large", "status_code": 413, "message": "body > 16 MiB"}
exit 28
""",
            "not_ready": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
err| {"error": "not_ready", "status_code": 503, "message": "stopping"}
exit 29
""",
            "request_timeout": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
err| {"error": "request_timeout", "status_code": 408, "message": "owner queue timed out"}
exit 30
""",
        }
    )
    transcript = cli_transcript(args, result, stdin=b"ok", calls=respx2_router.calls)
    assert transcript == expected[case.code]


def test_cli_publish_transport_and_protocol_errors(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transport error (10), transport timeout (11), and protocol errors (12) emit stderr JSON."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(
        side_effect=[
            httpx2.ConnectError("connection refused"),
            httpx2.ReadTimeout("timed out"),
            httpx2.Response(HTTPStatus.OK, json={"outcome": "bogus"}),
            httpx2.Response(HTTPStatus.REQUEST_URI_TOO_LONG, content=b""),
        ]
    )

    args = ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", "1"]

    conn = _runner().invoke(app, args, input=b"x")
    assert conn.exit_code == EXIT_TRANSPORT_ERROR
    assert conn.stdout == ""
    assert _parse_single_utf8_json_line(conn.stderr)["error"] == "transport_error"

    timeout = _runner().invoke(app, args, input=b"x")
    assert timeout.exit_code == EXIT_TRANSPORT_TIMEOUT
    assert timeout.stdout == ""
    assert _parse_single_utf8_json_line(timeout.stderr)["error"] == "transport_timeout"

    bad_outcome = _runner().invoke(app, args, input=b"x")
    assert bad_outcome.exit_code == EXIT_PROTOCOL_ERROR
    assert bad_outcome.stdout == ""
    bad_outcome_err = _parse_single_utf8_json_line(bad_outcome.stderr)
    assert bad_outcome_err["error"] == "protocol_error"
    assert bad_outcome_err["status_code"] == HTTPStatus.OK

    uri_too_long = _runner().invoke(app, args, input=b"x")
    assert uri_too_long.exit_code == EXIT_PROTOCOL_ERROR
    assert uri_too_long.stdout == ""
    uri_err = _parse_single_utf8_json_line(uri_too_long.stderr)
    assert uri_err["error"] == "protocol_error"
    assert uri_err["status_code"] == HTTPStatus.REQUEST_URI_TOO_LONG

    runs = (conn, timeout, bad_outcome, uri_too_long)
    assert "\n".join(
        cli_transcript(args, run, stdin=b"x", calls=[call])
        for run, call in zip(runs, respx2_router.calls, strict=True)
    ) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'x'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
err| {"error": "transport_error", "message": "HTTP transport error during PUT
...|  /pockets/orders/records/rec-1: connection refused"}
exit 10

$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'x'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
err| {"error": "transport_timeout", "message": "HTTP transport timeout during PUT
...|  /pockets/orders/records/rec-1: timed out"}
exit 11

$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'x'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
err| {"error": "protocol_error", "status_code": 200, "message": "Unknown value 'bogus' for enum
...|  field 'outcome' in HTTP 200 response."}
exit 12

$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
stdin| b'x'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
err| {"error": "protocol_error", "status_code": 414, "message": "Expected JSON object in HTTP
...|  414 response body."}
exit 12
""")


@pytest.mark.parametrize("source", ["default-stdin", "explicit-dash", "file"])
def test_cli_publish_binary_payload_sources(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source: str,
) -> None:
    """Default stdin, explicit `-`, and `--payload-file PATH` preserve binary bytes."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.put(f"{BASE_URL}/pockets/orders/records/bin-1").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "created"})
    )

    args = ["--base-url", BASE_URL, "publish", "orders", "bin-1", "--rank", "3"]
    stdin_bytes: bytes | None = None
    if source == "default-stdin":
        stdin_bytes = BINARY_PAYLOAD
    elif source == "explicit-dash":
        args.extend(["--payload-file", "-"])
        stdin_bytes = BINARY_PAYLOAD
    else:
        payload_path = tmp_path / "payload.bin"
        payload_path.write_bytes(BINARY_PAYLOAD)
        args.extend(["--payload-file", str(payload_path)])

    result = _runner().invoke(app, args, input=stdin_bytes)

    assert result.exit_code == EXIT_OK, result.output
    assert _parse_single_utf8_json_line(result.stdout) == {"outcome": "created"}
    assert result.stderr == ""
    assert json.loads(route.calls.last.request.content.decode("utf-8")) == {
        "rank": 3,
        "payload": BINARY_PAYLOAD_B64,
    }
    expected = snapshot(
        {
            "default-stdin": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders bin-1 --rank 3
stdin| b'\\xff\\x00\\xfe\\r\\nabc'
sent| PUT http://pachinko.invalid/pockets/orders/records/bin-1 (application/json)
sent| {"rank":3,"payload":"/wD+DQphYmM="}
out| {"outcome": "created"}
exit 0
""",
            "explicit-dash": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders bin-1 --rank 3
...|  --payload-file -
stdin| b'\\xff\\x00\\xfe\\r\\nabc'
sent| PUT http://pachinko.invalid/pockets/orders/records/bin-1 (application/json)
sent| {"rank":3,"payload":"/wD+DQphYmM="}
out| {"outcome": "created"}
exit 0
""",
            "file": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders bin-1 --rank 3
...|  --payload-file <tmp_path>/payload.bin
sent| PUT http://pachinko.invalid/pockets/orders/records/bin-1 (application/json)
sent| {"rank":3,"payload":"/wD+DQphYmM="}
out| {"outcome": "created"}
exit 0
""",
        }
    )
    transcript = cli_transcript(
        args,
        result,
        stdin=stdin_bytes,
        calls=respx2_router.calls,
        replace={str(tmp_path): "<tmp_path>"},
    )
    assert transcript == expected[source]


@pytest.mark.parametrize("source", ["default-stdin", "explicit-dash", "empty-file"])
def test_cli_publish_empty_payload_sources(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source: str,
) -> None:
    """Empty payloads from empty file, default stdin, and explicit `-` send `""`."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.put(f"{BASE_URL}/pockets/orders/records/empty-1").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "created"})
    )

    args = ["--base-url", BASE_URL, "publish", "orders", "empty-1", "--rank", "0"]
    stdin_bytes: bytes | None = None
    if source == "default-stdin":
        stdin_bytes = b""
    elif source == "explicit-dash":
        args.extend(["--payload-file", "-"])
        stdin_bytes = b""
    else:
        empty_file = tmp_path / "empty.bin"
        empty_file.write_bytes(b"")
        args.extend(["--payload-file", str(empty_file)])

    result = _runner().invoke(app, args, input=stdin_bytes)

    assert result.exit_code == EXIT_OK, result.output
    assert _parse_single_utf8_json_line(result.stdout) == {"outcome": "created"}
    assert result.stderr == ""
    assert json.loads(route.calls.last.request.content.decode("utf-8")) == {
        "rank": 0,
        "payload": "",
    }
    expected = snapshot(
        {
            "default-stdin": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders empty-1 --rank 0
stdin| b''
sent| PUT http://pachinko.invalid/pockets/orders/records/empty-1 (application/json)
sent| {"rank":0,"payload":""}
out| {"outcome": "created"}
exit 0
""",
            "explicit-dash": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders empty-1 --rank 0
...|  --payload-file -
stdin| b''
sent| PUT http://pachinko.invalid/pockets/orders/records/empty-1 (application/json)
sent| {"rank":0,"payload":""}
out| {"outcome": "created"}
exit 0
""",
            "empty-file": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders empty-1 --rank 0
...|  --payload-file <tmp_path>/empty.bin
sent| PUT http://pachinko.invalid/pockets/orders/records/empty-1 (application/json)
sent| {"rank":0,"payload":""}
out| {"outcome": "created"}
exit 0
""",
        }
    )
    transcript = cli_transcript(
        args,
        result,
        stdin=stdin_bytes,
        calls=respx2_router.calls,
        replace={str(tmp_path): "<tmp_path>"},
    )
    assert transcript == expected[source]


def test_cli_publish_subprocess_binary_stdin_round_trips_byte_for_byte_against_pact(
    tmp_path: Path,
) -> None:
    """Installed console script publishes non-UTF-8 stdin bytes verbatim against Pact."""
    script = _console_script()
    with managed_pact_harness(tmp_path, should_publish=lambda: False) as harness:
        (
            harness.pact.upon_receiving("a CLI subprocess binary stdin single publish request")
            .given("no pocket exists for orders/bin")
            .with_request("PUT", "/pockets/orders%2Fbin/records/raw-1")
            .with_body(
                {"rank": 9, "payload": BINARY_PAYLOAD_B64},
                content_type="application/json",
            )
            .will_respond_with(HTTPStatus.OK)
            .with_body({"outcome": "created"}, content_type="application/json")
        )
        base_url = harness.start()

        proc = subprocess.run(
            [
                script,
                "--base-url",
                str(base_url),
                "publish",
                "orders/bin",
                "raw-1",
                "--rank",
                "9",
            ],
            input=BINARY_PAYLOAD,
            env=_subprocess_env(extra={"PYTHONIOENCODING": "utf-8"}),
            capture_output=True,
            check=False,
        )

    assert proc.returncode == EXIT_OK, proc.stderr.decode("utf-8", errors="replace")
    assert _parse_single_utf8_json_line(proc.stdout) == {"outcome": "created"}
    assert proc.stderr == b""


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX non-blocking pipes")
@pytest.mark.parametrize("written", [b"part1", b""], ids=["some-bytes", "no-bytes"])
def test_read_payload_bytes_refuses_non_blocking_stdin_unread(
    monkeypatch: pytest.MonkeyPatch,
    written: bytes,
) -> None:
    """Non-blocking stdin is refused before any read, and its shared flag is left alone."""
    read_fd, write_fd = os.pipe()
    os.set_blocking(read_fd, False)
    os.write(write_fd, written)
    os.close(write_fd)
    with io.TextIOWrapper(os.fdopen(read_fd, "rb")) as stdin:
        monkeypatch.setattr(sys, "stdin", stdin)

        with pytest.raises(InvalidArgumentError, match="'-': stdin is non-blocking"):
            _read_payload_bytes("-")

        assert os.get_blocking(read_fd) is False
        assert os.read(read_fd, len(BINARY_PAYLOAD)) == written


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX non-blocking pipes")
def test_cli_publish_subprocess_non_blocking_stdin_exits_2_without_request() -> None:
    """The console script refuses non-blocking stdin with `invalid_argument` JSON and exit 2."""
    base_url = f"http://127.0.0.1:{_closed_loopback_port()}"
    args = ["--base-url", base_url, "publish", "orders", "rec-1", "--rank", "1"]
    read_fd, write_fd = os.pipe()
    try:
        os.set_blocking(read_fd, False)
        os.write(write_fd, b"part1")
        os.close(write_fd)
        proc = subprocess.run(
            [_console_script(), *args],
            stdin=read_fd,
            env=_subprocess_env(),
            capture_output=True,
            check=False,
        )
    finally:
        os.close(read_fd)

    assert proc.returncode == EXIT_INVALID_ARGUMENT, proc.stderr
    assert proc.stdout == b""
    assert _parse_single_utf8_json_line(proc.stderr) == {
        "error": "invalid_argument",
        "message": "Cannot read payload from '-': stdin is non-blocking; pass a file instead.",
    }
    transcript = cli_transcript(args, proc, replace={base_url: "http://127.0.0.1:<port>"})
    assert transcript == snapshot("""\
$ pachinko-client --base-url http://127.0.0.1:<port> publish orders rec-1 --rank 1
err| {"error": "invalid_argument", "message": "Cannot read payload from '-': stdin is
...|  non-blocking; pass a file instead."}
exit 2
""")


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX non-blocking pipes")
@pytest.mark.parametrize("written", [b"part1", b""], ids=["some-bytes", "no-bytes"])
def test_read_binary_stream_refuses_non_blocking_path_unread(written: bytes) -> None:
    """Non-blocking streams opened from a path are refused unread, naming the path as given."""
    read_fd, write_fd = os.pipe()
    os.set_blocking(read_fd, False)
    if written:
        os.write(write_fd, written)
    os.close(write_fd)
    with os.fdopen(read_fd, "rb") as stream:
        with pytest.raises(
            InvalidArgumentError,
            match=r"Cannot read payload from '/dev/stdin': input is non-blocking\.",
        ):
            _read_binary_stream(stream, source="/dev/stdin", label="payload")

        assert os.get_blocking(read_fd) is False
        assert os.read(read_fd, len(BINARY_PAYLOAD)) == written


@pytest.mark.skipif(
    sys.platform != "darwin",
    reason="on Linux opening /dev/stdin on a pipe yields a new blocking descriptor",
)
@pytest.mark.parametrize("written", [b"part1", b""], ids=["some-bytes", "no-bytes"])
def test_cli_publish_subprocess_non_blocking_dev_stdin_exits_2_without_request(
    written: bytes,
) -> None:
    """On macOS, `--payload-file /dev/stdin` on a non-blocking pipe exits 2 without sending."""
    base_url = f"http://127.0.0.1:{_closed_loopback_port()}"
    args = [
        "--base-url",
        base_url,
        "publish",
        "orders",
        "rec-1",
        "--rank",
        "1",
        "--payload-file",
        "/dev/stdin",
    ]
    read_fd, write_fd = os.pipe()
    try:
        os.set_blocking(read_fd, False)
        if written:
            os.write(write_fd, written)
        proc = subprocess.run(
            [_console_script(), *args],
            stdin=read_fd,
            env=_subprocess_env(),
            capture_output=True,
            check=False,
            timeout=10,
        )
    finally:
        os.close(write_fd)
        os.close(read_fd)

    assert proc.returncode == EXIT_INVALID_ARGUMENT, proc.stderr
    assert proc.stdout == b""
    assert _parse_single_utf8_json_line(proc.stderr) == {
        "error": "invalid_argument",
        "message": "Cannot read payload from '/dev/stdin': input is non-blocking.",
    }


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX named pipes")
def test_cli_publish_named_pipe_reads_whole_payload_across_pause(
    respx2_router: respx2.MockRouter,
    tmp_path: Path,
) -> None:
    """A blocking named pipe whose writer pauses between two parts is read whole."""
    fifo_path = tmp_path / "payload.fifo"
    os.mkfifo(fifo_path)
    part1 = BINARY_PAYLOAD[:3]
    part2 = BINARY_PAYLOAD[3:]
    writer_code = (
        "import pathlib, sys, time; "
        "p = pathlib.Path(sys.argv[1]); "
        "f = p.open('wb'); "
        "f.write(bytes.fromhex(sys.argv[2])); f.flush(); "
        "time.sleep(0.05); "
        "f.write(bytes.fromhex(sys.argv[3])); f.flush(); "
        "f.close()"
    )
    route = respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-fifo").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "created"})
    )
    args = [
        "--base-url",
        BASE_URL,
        "publish",
        "orders",
        "rec-fifo",
        "--rank",
        "4",
        "--payload-file",
        str(fifo_path),
    ]
    with subprocess.Popen(
        [sys.executable, "-c", writer_code, str(fifo_path), part1.hex(), part2.hex()],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as writer:
        try:
            result = _runner().invoke(app, args)
            if result.exit_code != EXIT_OK and writer.poll() is None:
                writer.terminate()
            _writer_out, writer_err = writer.communicate(timeout=5)
        except BaseException:
            writer.kill()
            raise

    assert result.exit_code == EXIT_OK, result.output
    assert writer.returncode == 0, writer_err.decode("utf-8", errors="replace")
    assert result.stderr == ""
    assert _parse_single_utf8_json_line(result.stdout) == {"outcome": "created"}
    assert route.call_count == 1
    assert json.loads(route.calls[0].request.content.decode("utf-8")) == {
        "rank": 4,
        "payload": BINARY_PAYLOAD_B64,
    }


@pytest.mark.parametrize(
    "path_kind",
    ["missing", "unnormalized-missing", "empty", "nul-byte", "directory"],
)
def test_cli_publish_unreadable_payload_file_names_path_as_given_and_sends_nothing(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    path_kind: str,
) -> None:
    """Missing, unnormalized, empty, NUL-byte, and directory paths exit 2 naming path as given."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    if path_kind == "missing":
        raw_path = str(tmp_path / "does-not-exist.bin")
    elif path_kind == "unnormalized-missing":
        raw_path = "./missing//file.bin"
    elif path_kind == "empty":
        raw_path = ""
    elif path_kind == "nul-byte":
        raw_path = "bad\x00path"
    else:
        raw_path = str(tmp_path)

    args = ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", "1"]
    args.extend(["--payload-file", raw_path])
    result = _runner().invoke(app, args)

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    err = _parse_single_utf8_json_line(result.stderr)
    assert err["error"] == "invalid_argument"
    message = err["message"]
    assert isinstance(message, str)
    assert repr(raw_path) in message
    assert len(respx2_router.calls) == 0
    expected = snapshot(
        {
            "missing": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
...|  --payload-file <tmp_path>/does-not-exist.bin
sent| nothing
err| {"error": "invalid_argument", "message": "Cannot read payload from
...|  '<tmp_path>/does-not-exist.bin': No such file or directory"}
exit 2
""",
            "unnormalized-missing": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
...|  --payload-file ./missing//file.bin
sent| nothing
err| {"error": "invalid_argument", "message": "Cannot read payload from './missing//file.bin':
...|  No such file or directory"}
exit 2
""",
            "empty": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
...|  --payload-file ''
sent| nothing
err| {"error": "invalid_argument", "message": "Cannot read payload from '': Is a directory"}
exit 2
""",
            "nul-byte": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
...|  --payload-file 'bad⟨U+0000⟩path'
sent| nothing
err| {"error": "invalid_argument", "message": "Cannot read payload from 'bad\\\\x00path':
...|  embedded null byte"}
exit 2
""",
            "directory": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1
...|  --payload-file <tmp_path>
sent| nothing
err| {"error": "invalid_argument", "message": "Cannot read payload from '<tmp_path>': Is a
...|  directory"}
exit 2
""",
        }
    )
    transcript = cli_transcript(
        args,
        result,
        calls=respx2_router.calls,
        replace={str(tmp_path): "<tmp_path>"},
    )
    assert transcript == expected[path_kind]


@pytest.mark.parametrize("fd0_mode", ["closed", "write-only"])
@pytest.mark.parametrize("payload_args", [[], ["--payload-file", "-"]], ids=["default", "dash"])
def test_cli_publish_subprocess_closed_or_write_only_stdin_exits_2_without_request(
    request: pytest.FixtureRequest,
    fd0_mode: str,
    payload_args: list[str],
) -> None:
    """Closed (`<&-`) and write-only (`0>/dev/null`) stdin exit 2 with `invalid_argument` JSON."""
    script = _console_script()
    base_url = f"http://127.0.0.1:{_closed_loopback_port()}"
    args = ["--base-url", base_url, "publish", "orders", "rec-1", "--rank", "1", *payload_args]
    redir = "<&-" if fd0_mode == "closed" else "0>/dev/null"
    proc = subprocess.run(
        ["/bin/sh", "-c", f'exec "$0" "$@" {redir}', script, *args],
        env=_subprocess_env(),
        capture_output=True,
        check=False,
    )

    assert proc.returncode == EXIT_INVALID_ARGUMENT, (
        f"expected exit 2, got {proc.returncode}: {proc.stderr!r}"
    )
    assert proc.stdout == b""
    err = _parse_single_utf8_json_line(proc.stderr)
    assert err["error"] == "invalid_argument"
    message = err["message"]
    assert isinstance(message, str)
    assert "'-'" in message
    if fd0_mode == "write-only":
        assert "Bad file descriptor" in message
    expected = snapshot(
        {
            "default-closed": """\
$ pachinko-client --base-url http://127.0.0.1:<port> publish orders rec-1 --rank 1 <&-
err| {"error": "invalid_argument", "message": "Cannot read payload from '-': stdin is closed."}
exit 2
""",
            "default-write-only": """\
$ pachinko-client --base-url http://127.0.0.1:<port> publish orders rec-1 --rank 1 0>/dev/null
err| {"error": "invalid_argument", "message": "Cannot read payload from '-': Bad file
...|  descriptor"}
exit 2
""",
            "dash-closed": """\
$ pachinko-client --base-url http://127.0.0.1:<port> publish orders rec-1 --rank 1
...|  --payload-file - <&-
err| {"error": "invalid_argument", "message": "Cannot read payload from '-': stdin is closed."}
exit 2
""",
            "dash-write-only": """\
$ pachinko-client --base-url http://127.0.0.1:<port> publish orders rec-1 --rank 1
...|  --payload-file - 0>/dev/null
err| {"error": "invalid_argument", "message": "Cannot read payload from '-': Bad file
...|  descriptor"}
exit 2
""",
        }
    )
    transcript = cli_transcript(
        args,
        proc,
        redirect=redir,
        replace={base_url: "http://127.0.0.1:<port>"},
    )
    assert transcript == expected[case_name(request)]


def test_read_payload_bytes_closed_stdin_buffer_raises_invalid_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A `TextIOWrapper` whose underlying buffer is closed maps `ValueError` to invalid arg."""
    raw_buffer = io.BytesIO(b"ignored")
    wrapper = io.TextIOWrapper(raw_buffer)
    raw_buffer.close()
    monkeypatch.setattr(sys, "stdin", wrapper)

    with pytest.raises(InvalidArgumentError) as exc_info:
        _read_payload_bytes("-")

    assert "'-'" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, ValueError)


@pytest.mark.parametrize("base_url_mode", ["omitted", "empty-flag", "empty-env"])
@pytest.mark.parametrize("payload_args", [[], ["--payload-file", "-"]], ids=["default", "dash"])
def test_cli_publish_subprocess_requires_base_url_before_reading_closed_stdin(
    request: pytest.FixtureRequest,
    base_url_mode: str,
    payload_args: list[str],
) -> None:
    """Missing/empty base URL fails with missing-base-URL error before touching closed stdin."""
    script = _console_script()
    root_args: list[str] = []
    extra_env: dict[str, str] | None = None
    if base_url_mode == "empty-flag":
        root_args = ["--base-url", ""]
    elif base_url_mode == "empty-env":
        extra_env = {"PACHINKO_BASE_URL": ""}

    args = [*root_args, "publish", "orders", "rec-1", "--rank", "1", *payload_args]
    proc = subprocess.run(
        ["/bin/sh", "-c", 'exec "$0" "$@" <&-', script, *args],
        env=_subprocess_env(extra=extra_env),
        capture_output=True,
        check=False,
    )

    assert proc.returncode == EXIT_INVALID_ARGUMENT
    assert proc.stdout == b""
    assert _parse_single_utf8_json_line(proc.stderr) == {
        "error": "invalid_argument",
        "message": MISSING_BASE_URL_MSG,
    }
    expected = snapshot(
        {
            "default-omitted": """\
$ pachinko-client publish orders rec-1 --rank 1 <&-
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
            "default-empty-flag": """\
$ pachinko-client --base-url '' publish orders rec-1 --rank 1 <&-
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
            "default-empty-env": """\
$ PACHINKO_BASE_URL='' pachinko-client publish orders rec-1 --rank 1 <&-
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
            "dash-omitted": """\
$ pachinko-client publish orders rec-1 --rank 1 --payload-file - <&-
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
            "dash-empty-flag": """\
$ pachinko-client --base-url '' publish orders rec-1 --rank 1 --payload-file - <&-
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
            "dash-empty-env": """\
$ PACHINKO_BASE_URL='' pachinko-client publish orders rec-1 --rank 1 --payload-file - <&-
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
        }
    )
    transcript = cli_transcript(args, proc, env=extra_env, redirect="<&-")
    assert transcript == expected[case_name(request)]


@pytest.mark.parametrize(
    ("bad_args", "reason"),
    [
        (["--base-url", BASE_URL, "publish", "orders", "rec-1"], "Missing option '--rank'"),
        (
            [
                "--base-url",
                BASE_URL,
                "publish",
                "orders",
                "rec-1",
                "--rank",
                "1",
                "--payload",
                "inline",
            ],
            "No such option: --payload",
        ),
        (
            ["--base-url", BASE_URL, "publish", "orders", "rec-1", "extra-arg", "--rank", "1"],
            "unexpected extra argument(s) (extra-arg)",
        ),
    ],
    ids=["missing-rank", "unknown-payload-flag", "extra-positional-arg"],
)
def test_cli_publish_typer_syntax_errors_exit_2_with_zero_requests(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    bad_args: list[str],
    reason: str,
) -> None:
    """Missing `--rank`, unknown `--payload`, and extra positional args fail as Typer usage."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)

    result = _runner().invoke(app, bad_args, prog_name="pachinko-client")

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    assert "Usage: pachinko-client publish" in result.stderr
    assert reason in result.stderr
    assert len(respx2_router.calls) == 0
    expected = snapshot(
        {
            "missing-rank": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1
sent| nothing
err| Usage: pachinko-client publish [OPTIONS] {POCKET_KEY} {RECORD_KEY}
err| Try 'pachinko-client publish --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Missing option '--rank'.                                                             │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "unknown-payload-flag": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank 1 --payload
...|  inline
sent| nothing
err| Usage: pachinko-client publish [OPTIONS] {POCKET_KEY} {RECORD_KEY}
err| Try 'pachinko-client publish --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ No such option: --payload (Possible options: --payload-file)                         │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "extra-positional-arg": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 extra-arg --rank 1
sent| nothing
err| Usage: pachinko-client publish [OPTIONS] {POCKET_KEY} {RECORD_KEY}
err| Try 'pachinko-client publish --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Got unexpected extra argument(s) (extra-arg)                                         │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
        }
    )
    transcript = cli_transcript(bad_args, result, calls=respx2_router.calls)
    assert transcript == expected[case_name(request)]


@pytest.mark.parametrize(
    "rank",
    [-42, MIN_INT64, MAX_INT64],
    ids=["negative", "min-i64", "max-i64"],
)
def test_cli_publish_signed_64_bit_ranks_succeed(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    rank: int,
) -> None:
    """Negative, minimum, and maximum signed 64-bit ranks round-trip through the CLI."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "created"})
    )

    args = ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", str(rank)]
    result = _runner().invoke(app, args, input=b"ok")

    assert result.exit_code == EXIT_OK, result.output
    assert _parse_single_utf8_json_line(result.stdout) == {"outcome": "created"}
    assert result.stderr == ""
    assert json.loads(route.calls.last.request.content.decode("utf-8"))["rank"] == rank
    expected = snapshot(
        {
            "negative": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank -42
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":-42,"payload":"b2s="}
out| {"outcome": "created"}
exit 0
""",
            "min-i64": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank
...|  -9223372036854775808
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":-9223372036854775808,"payload":"b2s="}
out| {"outcome": "created"}
exit 0
""",
            "max-i64": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank
...|  9223372036854775807
stdin| b'ok'
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":9223372036854775807,"payload":"b2s="}
out| {"outcome": "created"}
exit 0
""",
        }
    )
    transcript = cli_transcript(args, result, stdin=b"ok", calls=respx2_router.calls)
    assert transcript == expected[case_name(request)]


@pytest.mark.parametrize(
    "rank",
    [MIN_INT64 - 1, MAX_INT64 + 1],
    ids=["below-min-i64", "above-max-i64"],
)
def test_cli_publish_out_of_range_ranks_exit_2_with_zero_requests(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    rank: int,
) -> None:
    """Out-of-range signed 64-bit ranks fail fast with `invalid_argument` JSON and exit 2."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)

    args = ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", str(rank)]
    result = _runner().invoke(app, args, input=b"ok")

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    assert _parse_single_utf8_json_line(result.stderr)["error"] == "invalid_argument"
    assert len(respx2_router.calls) == 0
    expected = snapshot(
        {
            "below-min-i64": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank
...|  -9223372036854775809
stdin| b'ok'
sent| nothing
err| {"error": "invalid_argument", "message": "rank is outside signed 64-bit range
...|  [-9223372036854775808, 9223372036854775807]."}
exit 2
""",
            "above-max-i64": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders rec-1 --rank
...|  9223372036854775808
stdin| b'ok'
sent| nothing
err| {"error": "invalid_argument", "message": "rank is outside signed 64-bit range
...|  [-9223372036854775808, 9223372036854775807]."}
exit 2
""",
        }
    )
    transcript = cli_transcript(args, result, stdin=b"ok", calls=respx2_router.calls)
    assert transcript == expected[case_name(request)]


@pytest.mark.parametrize("position", ["pocket_key", "record_key"])
def test_cli_publish_empty_keys_exit_2_with_zero_requests(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    position: str,
) -> None:
    """Empty `pocket_key` or `record_key` exits 2 with `invalid_argument` JSON and zero calls."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    pocket_key = "" if position == "pocket_key" else "orders"
    record_key = "" if position == "record_key" else "rec-1"

    args = ["--base-url", BASE_URL, "publish", pocket_key, record_key, "--rank", "1"]
    result = _runner().invoke(app, args, input=b"ok")

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    err = _parse_single_utf8_json_line(result.stderr)
    assert err["error"] == "invalid_argument"
    assert position in str(err["message"])
    assert len(respx2_router.calls) == 0
    expected = snapshot(
        {
            "pocket_key": """\
$ pachinko-client --base-url http://pachinko.invalid publish '' rec-1 --rank 1
stdin| b'ok'
sent| nothing
err| {"error": "invalid_argument", "message": "pocket_key must not be empty."}
exit 2
""",
            "record_key": """\
$ pachinko-client --base-url http://pachinko.invalid publish orders '' --rank 1
stdin| b'ok'
sent| nothing
err| {"error": "invalid_argument", "message": "record_key must not be empty."}
exit 2
""",
        }
    )
    transcript = cli_transcript(args, result, stdin=b"ok", calls=respx2_router.calls)
    assert transcript == expected[case_name(request)]


@pytest.mark.parametrize("position", ["pocket_key", "record_key"])
def test_cli_publish_subprocess_non_utf8_argv_keys_exit_2_without_request(
    position: str,
) -> None:
    """Non-UTF-8 raw argv bytes in either key exit 2 with `invalid_argument` JSON."""
    script = _console_script()
    base_url = f"http://127.0.0.1:{_closed_loopback_port()}"
    bad_bytes = b"bad\xffkey"
    pocket_arg = bad_bytes if position == "pocket_key" else b"orders"
    record_arg = bad_bytes if position == "record_key" else b"rec-1"

    args = [b"--base-url", base_url.encode("ascii"), b"publish", pocket_arg, record_arg]
    args.extend([b"--rank", b"1"])
    proc = subprocess.run(
        [os.fsencode(script), *args],
        input=b"ok",
        env=_subprocess_env(),
        capture_output=True,
        check=False,
    )

    assert proc.returncode == EXIT_INVALID_ARGUMENT, (
        f"expected exit 2, got {proc.returncode}: {proc.stderr!r}"
    )
    assert proc.stdout == b""
    err = _parse_single_utf8_json_line(proc.stderr)
    assert err["error"] == "invalid_argument"
    assert position in str(err["message"])
    expected = snapshot(
        {
            "pocket_key": """\
$ pachinko-client --base-url http://127.0.0.1:<port> publish 'bad⟨U+DCFF⟩key' rec-1 --rank 1
stdin| b'ok'
err| {"error": "invalid_argument", "message": "pocket_key must be valid UTF-8 without lone
...|  surrogates."}
exit 2
""",
            "record_key": """\
$ pachinko-client --base-url http://127.0.0.1:<port> publish orders 'bad⟨U+DCFF⟩key' --rank 1
stdin| b'ok'
err| {"error": "invalid_argument", "message": "record_key must be valid UTF-8 without lone
...|  surrogates."}
exit 2
""",
        }
    )
    transcript = cli_transcript(
        [arg.decode("utf-8", errors="surrogateescape") for arg in args],
        proc,
        stdin=b"ok",
        replace={base_url: "http://127.0.0.1:<port>"},
    )
    assert transcript == expected[position]
