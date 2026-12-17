# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""CLI tests for `pachinko-client publish-batch` (CliRunner, respx2, Pact, and subprocesses)."""

import base64
import errno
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
EXIT_BATCH_EQUAL_RANK = 6
EXIT_TRANSPORT_ERROR = 10
EXIT_TRANSPORT_TIMEOUT = 11
EXIT_PROTOCOL_ERROR = 12
NO_CLIENT_CAP_ROW_COUNT = 1001
BINARY_PAYLOAD = b"\xff\x00\xfe\r\nabc"
BINARY_PAYLOAD_B64 = base64.b64encode(BINARY_PAYLOAD).decode("ascii")
MISSING_BASE_URL_MSG = "Missing required --base-url option or PACHINKO_BASE_URL."
VALID_ROW_JSON = (
    '{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}'
)
VALID_ROW_BYTES = f"{VALID_ROW_JSON}\n".encode()
OVERLONG_INT_DIGITS = 4305
# Python 3.15 accepts about 65,000 levels here; 3.11 accepts about 1,000.
DEEP_NESTING_DEPTH = 200_000


@dataclass(frozen=True, slots=True)
class _CliRefusalCase:
    status_code: HTTPStatus
    code: str
    message: str
    exit_code: int


@dataclass(frozen=True, slots=True)
class _BadRowCase:
    label: str
    raw_line: bytes
    expected_substring: str
    snapshot_safe: bool = True


CLI_REFUSAL_CASES: list[_CliRefusalCase] = [
    _CliRefusalCase(
        HTTPStatus.BAD_REQUEST,
        "bad_request",
        "records[1].publisher_id: unknown field `publisher_id`",
        20,
    ),
    _CliRefusalCase(HTTPStatus.CONFLICT, "equal_rank", "record already exists at rank 10", 21),
    _CliRefusalCase(HTTPStatus.CONFLICT, "lease_not_active", "lease ended", 22),
    _CliRefusalCase(HTTPStatus.FORBIDDEN, "lease_not_yours", "owned by another consumer", 23),
    _CliRefusalCase(HTTPStatus.NOT_FOUND, "record_not_held", "record not held", 24),
    _CliRefusalCase(HTTPStatus.CONFLICT, "mark_conflict", "already acked", 25),
    _CliRefusalCase(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "too_many_rows", "too many rows", 26),
    _CliRefusalCase(
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        "payload_too_large",
        "row 2 payload exceeds limit",
        27,
    ),
    _CliRefusalCase(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body_too_large", "body > 16 MiB", 28),
    _CliRefusalCase(HTTPStatus.SERVICE_UNAVAILABLE, "not_ready", "stopping", 29),
    _CliRefusalCase(HTTPStatus.REQUEST_TIMEOUT, "request_timeout", "owner queue timed out", 30),
]

BAD_ROW_CASES: list[_BadRowCase] = [
    _BadRowCase("invalid-utf8", b"\xff\xfe", "not valid UTF-8"),
    _BadRowCase("invalid-json", b"{not json", "invalid JSON"),
    _BadRowCase(
        "two-objects-bare-cr",
        f"{VALID_ROW_JSON}\r{VALID_ROW_JSON}".encode(),
        "invalid JSON",
    ),
    _BadRowCase("non-json-ws-vtab", b"\x0b", "invalid JSON"),
    _BadRowCase("non-json-ws-ff", b"\x0c", "invalid JSON"),
    _BadRowCase("non-json-ws-nbsp", "\u00a0".encode(), "invalid JSON"),
    _BadRowCase("non-json-ws-ls", "\u2028".encode(), "invalid JSON"),
    _BadRowCase("bom-alone", b"\xef\xbb\xbf", "invalid JSON"),
    _BadRowCase("bom-before-valid-row", b"\xef\xbb\xbf" + VALID_ROW_JSON.encode(), "invalid JSON"),
    _BadRowCase(
        "json-nan",
        b'{"pocket_key": "p", "record_key": "k", "rank": NaN, "payload": ""}',
        "NaN",
    ),
    _BadRowCase(
        "json-infinity",
        b'{"pocket_key": "p", "record_key": "k", "rank": Infinity, "payload": ""}',
        "Infinity",
    ),
    _BadRowCase(
        "json-neg-infinity",
        b'{"pocket_key": "p", "record_key": "k", "rank": -Infinity, "payload": ""}',
        "-Infinity",
    ),
    _BadRowCase(
        "overlong-int",
        (
            '{"pocket_key": "p", "record_key": "k", "rank": '
            + ("9" * OVERLONG_INT_DIGITS)
            + ', "payload": ""}'
        ).encode(),
        "invalid JSON",
        snapshot_safe=False,
    ),
    _BadRowCase(
        "deep-nesting",
        ("[" * DEEP_NESTING_DEPTH + "]" * DEEP_NESTING_DEPTH).encode(),
        "nesting is too deep",
        snapshot_safe=False,
    ),
    _BadRowCase(
        "repeated-key",
        b'{"pocket_key": "p", "record_key": "k", "rank": 1, "rank": 2, "payload": ""}',
        "duplicate JSON key 'rank'",
    ),
    _BadRowCase("non-object-array", b'["orders", "rec-1", 1, ""]', "expected a JSON object"),
    _BadRowCase("non-object-string", b'"orders"', "expected a JSON object"),
    _BadRowCase("non-object-int", b"123", "expected a JSON object"),
    _BadRowCase("non-object-null", b"null", "expected a JSON object"),
    _BadRowCase(
        "missing-key",
        b'{"pocket_key": "p", "record_key": "k", "rank": 1}',
        "missing required field(s): payload",
    ),
    _BadRowCase(
        "extra-key",
        b'{"pocket_key": "p", "record_key": "k", "rank": 1, "payload": "", "extra": 1}',
        "unknown field(s): extra",
    ),
    _BadRowCase(
        "rank-bool",
        b'{"pocket_key": "p", "record_key": "k", "rank": true, "payload": ""}',
        "rank must be an int",
    ),
    _BadRowCase(
        "rank-float",
        b'{"pocket_key": "p", "record_key": "k", "rank": 1.5, "payload": ""}',
        "rank must be an int",
    ),
    _BadRowCase(
        "pocket-key-non-str",
        b'{"pocket_key": 123, "record_key": "k", "rank": 1, "payload": ""}',
        "pocket_key must be a str",
    ),
    _BadRowCase(
        "record-key-non-str",
        b'{"pocket_key": "p", "record_key": 123, "rank": 1, "payload": ""}',
        "record_key must be a str",
    ),
    _BadRowCase(
        "payload-non-str",
        b'{"pocket_key": "p", "record_key": "k", "rank": 1, "payload": 123}',
        "payload must be a str",
    ),
    _BadRowCase(
        "empty-pocket-key",
        b'{"pocket_key": "", "record_key": "k", "rank": 1, "payload": ""}',
        "pocket_key must not be empty",
    ),
    _BadRowCase(
        "empty-record-key",
        b'{"pocket_key": "p", "record_key": "", "rank": 1, "payload": ""}',
        "record_key must not be empty",
    ),
    _BadRowCase(
        "lone-surrogate-key",
        b'{"pocket_key": "\\ud800", "record_key": "k", "rank": 1, "payload": ""}',
        "without lone surrogates",
    ),
    _BadRowCase(
        "rank-out-of-range",
        (
            f'{{"pocket_key": "p", "record_key": "k", "rank": {MAX_INT64 + 1}, "payload": ""}}'
        ).encode(),
        "outside signed 64-bit range",
    ),
    _BadRowCase(
        "base64-unpadded",
        b'{"pocket_key": "p", "record_key": "k", "rank": 1, "payload": "aGVsbG8"}',
        "multiple of 4",
    ),
    _BadRowCase(
        "base64-whitespace",
        b'{"pocket_key": "p", "record_key": "k", "rank": 1, "payload": "aGVs bG="}',
        "not valid standard base64",
    ),
    _BadRowCase(
        "base64-non-canonical-bits",
        b'{"pocket_key": "p", "record_key": "k", "rank": 1, "payload": "YR=="}',
        "not canonical padded",
    ),
    _BadRowCase(
        "base64-urlsafe",
        b'{"pocket_key": "p", "record_key": "k", "rank": 1, "payload": "ab-_"}',
        "not valid standard base64",
    ),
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


def test_cli_publish_batch_help_matches_spec_metavars_and_timeout_note() -> None:
    """`publish-batch --help` shows `--input PATH`, default `-`, and write-timeout guidance."""
    result = _runner().invoke(app, ["publish-batch", "--help"], prog_name="pachinko-client")

    assert result.exit_code == EXIT_OK, result.output
    assert result.stderr == ""
    assert "Usage: pachinko-client publish-batch [OPTIONS]" in result.stdout
    for token in ("--input", "PATH", "default: -", "--timeout", "35 s", "30 s"):
        assert token in result.stdout
    assert "<str>" not in result.stdout
    assert cli_transcript(["publish-batch", "--help"], result) == snapshot("""\
$ pachinko-client publish-batch --help
out|
out|  Usage: pachinko-client publish-batch [OPTIONS]
out|
out|  Publish many records from JSON Lines input.
out|
out|  The default write timeout (10 s) covers the whole JSON upload, not an idle stall, and
out|  batch
out|  bodies are the largest requests the client sends. For large batches on slow links,
out|  pass the
out|  root `--timeout` option before the command (for example `pachinko-client --timeout 60
out|  publish-batch ...`); it sets every HTTP phase, and a value below 35 s also lowers the
out|  35 s
out|  read timeout sitting above the service's default 30 s request timeout.
out|
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --input        PATH    File path to read JSON Lines (NDJSON) records from, or '-'    │
out| │                        for binary stdin. For large batches on slow links, pass the   │
out| │                        root --timeout option before the command (e.g.                │
out| │                        `pachinko-client --timeout 60 publish-batch ...`): it sets    │
out| │                        every HTTP phase, including the whole-upload write timeout,   │
out| │                        and a value below 35 s also lowers the 35 s read timeout      │
out| │                        sitting above the service's default 30 s request timeout.     │
out| │                        [default: -]                                                  │
out| │ --help         <bool>  Show this message and exit.                                   │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""")


@pytest.mark.parametrize(
    ("bad_args", "reason"),
    [
        (["--base-url", BASE_URL, "publish-batch", "extra-arg"], "unexpected extra argument"),
        (["--base-url", BASE_URL, "publish-batch", "--file", "rows.jsonl"], "No such option"),
        (["--base-url", BASE_URL, "publish-batch", "--input"], "requires an argument"),
    ],
    ids=["extra-positional", "unknown-file-option", "input-missing-value"],
)
def test_cli_publish_batch_typer_usage_errors_exit_2_with_zero_requests(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    bad_args: list[str],
    reason: str,
) -> None:
    """Typer usage errors exit 2 with Typer stderr output and zero HTTP requests."""
    result = _runner().invoke(app, bad_args, prog_name="pachinko-client")

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    assert reason in result.stderr
    assert len(respx2_router.calls) == 0
    expected = snapshot(
        {
            "extra-positional": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch extra-arg
sent| nothing
err| Usage: pachinko-client publish-batch [OPTIONS]
err| Try 'pachinko-client publish-batch --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Got unexpected extra argument(s) (extra-arg)                                         │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "unknown-file-option": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch --file rows.jsonl
sent| nothing
err| Usage: pachinko-client publish-batch [OPTIONS]
err| Try 'pachinko-client publish-batch --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ No such option: --file                                                               │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
            "input-missing-value": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch --input
sent| nothing
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ Option '--input' requires an argument.                                               │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""",
        }
    )
    transcript = cli_transcript(bad_args, result, calls=respx2_router.calls)
    assert transcript == expected[case_name(request)]


def test_cli_publish_batch_all_applied_exits_0(respx2_router: respx2.MockRouter) -> None:
    """When no row is `equal_rank`, `publish-batch` writes JSON outcomes to stdout and exits 0."""
    wire_outcomes = ["created", "new_key", "superseded", "stale"]
    route = respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcomes": wire_outcomes})
    )
    stdin_bytes = (
        b'{"pocket_key": "orders/2026", "record_key": "r1", "rank": 1, "payload": ""}\n'
        b'{"pocket_key": "orders/2026", "record_key": "r2", "rank": 2, "payload": "aGVsbG8="}\n'
        b'{"pocket_key": "orders/2026", "record_key": "r1", "rank": 10, "payload": "bmV3"}\n'
        b'{"pocket_key": "orders/2026", "record_key": "r1", "rank": 5, "payload": "b2xk"}'
    )

    args = ["--base-url", BASE_URL, "publish-batch"]
    result = _runner().invoke(app, args, input=stdin_bytes)

    assert result.exit_code == EXIT_OK, result.output
    assert result.stderr == ""
    assert _parse_single_utf8_json_line(result.stdout) == {"outcomes": wire_outcomes}
    assert route.call_count == 1
    transcript = cli_transcript(args, result, stdin=stdin_bytes, calls=respx2_router.calls)
    assert transcript == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders/2026", "record_key": "r1", "rank": 1, "payload":
...|  ""}\\n{"pocket_key": "orders/2026", "record_key": "r2", "rank": 2, "payload":
...|  "aGVsbG8="}\\n{"pocket_key": "orders/2026", "record_key": "r1", "rank": 10, "payload":
...|  "bmV3"}\\n{"pocket_key": "orders/2026", "record_key": "r1", "rank": 5, "payload":
...|  "b2xk"}'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders/2026","record_key":"r1","rank":1,"payload":""},{"pocket
...| _key":"orders/2026","record_key":"r2","rank":2,"payload":"aGVsbG8="},{"pocket_key":"orders
...| /2026","record_key":"r1","rank":10,"payload":"bmV3"},{"pocket_key":"orders/2026","record_k
...| ey":"r1","rank":5,"payload":"b2xk"}]}
out| {"outcomes": ["created", "new_key", "superseded", "stale"]}
exit 0
""")


@pytest.mark.parametrize(
    "wire_outcomes",
    [
        ["created", "equal_rank", "stale"],
        ["equal_rank", "equal_rank"],
    ],
    ids=["mixed-equal-rank", "all-equal-rank"],
)
def test_cli_publish_batch_with_equal_rank_exits_6(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    wire_outcomes: list[str],
) -> None:
    """When any row is `equal_rank`, `publish-batch` writes stdout JSON and exits 6."""
    route = respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcomes": wire_outcomes})
    )
    stdin_bytes = "\n".join(
        f'{{"pocket_key": "orders", "record_key": "r{idx}", "rank": {idx}, "payload": "YQ=="}}'
        for idx in range(len(wire_outcomes))
    ).encode("utf-8")

    args = ["--base-url", BASE_URL, "publish-batch"]
    result = _runner().invoke(app, args, input=stdin_bytes)

    assert result.exit_code == EXIT_BATCH_EQUAL_RANK, result.output
    assert result.stderr == ""
    assert _parse_single_utf8_json_line(result.stdout) == {"outcomes": wire_outcomes}
    assert route.call_count == 1
    expected = snapshot(
        {
            "mixed-equal-rank": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "r0", "rank": 0, "payload":
...|  "YQ=="}\\n{"pocket_key": "orders", "record_key": "r1", "rank": 1, "payload":
...|  "YQ=="}\\n{"pocket_key": "orders", "record_key": "r2", "rank": 2, "payload": "YQ=="}'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"r0","rank":0,"payload":"YQ=="},{"pocket_
...| key":"orders","record_key":"r1","rank":1,"payload":"YQ=="},{"pocket_key":"orders","record_
...| key":"r2","rank":2,"payload":"YQ=="}]}
out| {"outcomes": ["created", "equal_rank", "stale"]}
exit 6
""",
            "all-equal-rank": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "r0", "rank": 0, "payload":
...|  "YQ=="}\\n{"pocket_key": "orders", "record_key": "r1", "rank": 1, "payload": "YQ=="}'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"r0","rank":0,"payload":"YQ=="},{"pocket_
...| key":"orders","record_key":"r1","rank":1,"payload":"YQ=="}]}
out| {"outcomes": ["equal_rank", "equal_rank"]}
exit 6
""",
        }
    )
    transcript = cli_transcript(args, result, stdin=stdin_bytes, calls=respx2_router.calls)
    assert transcript == expected[case_name(request)]


def test_cli_publish_batch_has_no_client_row_cap(
    respx2_router: respx2.MockRouter,
    tmp_path: Path,
) -> None:
    """A 1,001-row NDJSON file sends one `POST /records` holding all rows and returns all 1,001."""
    input_file = tmp_path / "large.jsonl"
    expected_wire_records = [
        {
            "pocket_key": f"pocket-{idx % 5}",
            "record_key": f"rec-{idx}",
            "rank": idx,
            "payload": base64.b64encode(f"v{idx}".encode()).decode("ascii"),
        }
        for idx in range(NO_CLIENT_CAP_ROW_COUNT)
    ]
    lines = [json.dumps(row) for row in expected_wire_records]
    input_file.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    wire_outcomes = [
        "created" if idx % 2 == 0 else "new_key" for idx in range(NO_CLIENT_CAP_ROW_COUNT)
    ]

    route = respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcomes": wire_outcomes})
    )

    result = _runner().invoke(
        app,
        ["--base-url", BASE_URL, "publish-batch", "--input", str(input_file)],
    )

    assert result.exit_code == EXIT_OK, result.output
    assert result.stderr == ""
    assert _parse_single_utf8_json_line(result.stdout) == {"outcomes": wire_outcomes}
    assert route.call_count == 1
    decoded = json.loads(route.calls[0].request.content.decode("utf-8"))
    assert decoded == {"records": expected_wire_records}


@pytest.mark.parametrize(
    "case",
    CLI_REFUSAL_CASES,
    ids=[case.code for case in CLI_REFUSAL_CASES],
)
def test_cli_publish_batch_maps_all_eleven_refusals(
    respx2_router: respx2.MockRouter,
    case: _CliRefusalCase,
) -> None:
    """All 11 refusal rows emit exact stderr JSON and exit codes 20-30."""
    respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(
            case.status_code,
            json={"error": case.code, "message": case.message},
        )
    )
    args = ["--base-url", BASE_URL, "publish-batch"]
    result = _runner().invoke(app, args, input=VALID_ROW_BYTES)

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
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
err| {"error": "bad_request", "status_code": 400, "message": "records[1].publisher_id: unknown
...|  field `publisher_id`"}
exit 20
""",
            "equal_rank": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
err| {"error": "equal_rank", "status_code": 409, "message": "record already exists at rank 10"}
exit 21
""",
            "lease_not_active": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
err| {"error": "lease_not_active", "status_code": 409, "message": "lease ended"}
exit 22
""",
            "lease_not_yours": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
err| {"error": "lease_not_yours", "status_code": 403, "message": "owned by another consumer"}
exit 23
""",
            "record_not_held": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
err| {"error": "record_not_held", "status_code": 404, "message": "record not held"}
exit 24
""",
            "mark_conflict": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
err| {"error": "mark_conflict", "status_code": 409, "message": "already acked"}
exit 25
""",
            "too_many_rows": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
err| {"error": "too_many_rows", "status_code": 413, "message": "too many rows"}
exit 26
""",
            "payload_too_large": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
err| {"error": "payload_too_large", "status_code": 413, "message": "row 2 payload exceeds
...|  limit"}
exit 27
""",
            "body_too_large": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
err| {"error": "body_too_large", "status_code": 413, "message": "body > 16 MiB"}
exit 28
""",
            "not_ready": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
err| {"error": "not_ready", "status_code": 503, "message": "stopping"}
exit 29
""",
            "request_timeout": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
err| {"error": "request_timeout", "status_code": 408, "message": "owner queue timed out"}
exit 30
""",
        }
    )
    transcript = cli_transcript(args, result, stdin=VALID_ROW_BYTES, calls=respx2_router.calls)
    assert transcript == expected[case.code]


def test_cli_publish_batch_transport_and_protocol_errors(
    respx2_router: respx2.MockRouter,
) -> None:
    """Transport error (10), transport timeout (11), and protocol error (12) emit stderr JSON."""
    args = ["--base-url", BASE_URL, "publish-batch"]

    respx2_router.post(f"{BASE_URL}/records").mock(
        side_effect=httpx2.ConnectError("connection refused")
    )
    conn_result = _runner().invoke(app, args, input=VALID_ROW_BYTES)
    assert conn_result.exit_code == EXIT_TRANSPORT_ERROR
    assert conn_result.stdout == ""
    assert _parse_single_utf8_json_line(conn_result.stderr)["error"] == "transport_error"
    assert cli_transcript(args, conn_result, stdin=VALID_ROW_BYTES) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
err| {"error": "transport_error", "message": "HTTP transport error during POST /records:
...|  connection refused"}
exit 10
""")

    respx2_router.clear()
    respx2_router.post(f"{BASE_URL}/records").mock(side_effect=httpx2.ReadTimeout("timed out"))
    timeout_result = _runner().invoke(app, args, input=VALID_ROW_BYTES)
    assert timeout_result.exit_code == EXIT_TRANSPORT_TIMEOUT
    assert timeout_result.stdout == ""
    assert _parse_single_utf8_json_line(timeout_result.stderr)["error"] == "transport_timeout"
    assert cli_transcript(args, timeout_result, stdin=VALID_ROW_BYTES) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
err| {"error": "transport_timeout", "message": "HTTP transport timeout during POST /records:
...|  timed out"}
exit 11
""")

    respx2_router.clear()
    respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created", "stale"]})
    )
    proto_result = _runner().invoke(app, args, input=VALID_ROW_BYTES)
    assert proto_result.exit_code == EXIT_PROTOCOL_ERROR
    assert proto_result.stdout == ""
    proto_err = _parse_single_utf8_json_line(proto_result.stderr)
    assert proto_err["error"] == "protocol_error"
    assert proto_err["status_code"] == HTTPStatus.OK
    assert cli_transcript(args, proto_result, stdin=VALID_ROW_BYTES) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "aGVsbG8="}\\n'
err| {"error": "protocol_error", "status_code": 200, "message": "Expected 1 batch publish
...|  outcomes, got 2."}
exit 12
""")


@pytest.mark.parametrize("source", ["file", "default-stdin", "dash-stdin"])
def test_cli_publish_batch_input_sources_and_extreme_values(
    respx2_router: respx2.MockRouter,
    tmp_path: Path,
    source: str,
) -> None:
    """`--input PATH`, default stdin, and `--input -` send binary payloads, extremes, and keys."""
    ndjson_bytes = "\n".join(
        [
            json.dumps(
                {
                    "pocket_key": "orders/é",
                    "record_key": "100% ok",
                    "rank": MIN_INT64,
                    "payload": "",
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "pocket_key": "..",
                    "record_key": "a/b\x00c",
                    "rank": MAX_INT64,
                    "payload": BINARY_PAYLOAD_B64,
                },
                ensure_ascii=False,
            ),
        ]
    ).encode("utf-8")
    route = respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created", "new_key"]})
    )

    args = ["--base-url", BASE_URL, "publish-batch"]
    stdin_bytes: bytes | None = None
    if source == "file":
        input_file = tmp_path / "batch.jsonl"
        input_file.write_bytes(ndjson_bytes)
        args.extend(["--input", str(input_file)])
    elif source == "dash-stdin":
        args.extend(["--input", "-"])
        stdin_bytes = ndjson_bytes
    else:
        stdin_bytes = ndjson_bytes

    result = _runner().invoke(app, args, input=stdin_bytes)

    assert result.exit_code == EXIT_OK, result.output
    assert result.stderr == ""
    assert _parse_single_utf8_json_line(result.stdout) == {"outcomes": ["created", "new_key"]}
    assert route.call_count == 1
    decoded = json.loads(route.calls[0].request.content.decode("utf-8"))
    assert decoded == {
        "records": [
            {
                "pocket_key": "orders/é",
                "record_key": "100% ok",
                "rank": MIN_INT64,
                "payload": "",
            },
            {
                "pocket_key": "..",
                "record_key": "a/b\x00c",
                "rank": MAX_INT64,
                "payload": BINARY_PAYLOAD_B64,
            },
        ]
    }
    expected = snapshot(
        {
            "file": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch --input
...|  <tmp_path>/batch.jsonl
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders/é","record_key":"100%
...|  ok","rank":-9223372036854775808,"payload":""},{"pocket_key":"..","record_key":"a/b\\u0000
...| c","rank":9223372036854775807,"payload":"/wD+DQphYmM="}]}
out| {"outcomes": ["created", "new_key"]}
exit 0
""",
            "default-stdin": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders/\\xc3\\xa9", "record_key": "100% ok", "rank":
...|  -9223372036854775808, "payload": ""}\\n{"pocket_key": "..", "record_key":
...|  "a/b\\\\u0000c", "rank": 9223372036854775807, "payload": "/wD+DQphYmM="}'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders/é","record_key":"100%
...|  ok","rank":-9223372036854775808,"payload":""},{"pocket_key":"..","record_key":"a/b\\u0000
...| c","rank":9223372036854775807,"payload":"/wD+DQphYmM="}]}
out| {"outcomes": ["created", "new_key"]}
exit 0
""",
            "dash-stdin": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch --input -
stdin| b'{"pocket_key": "orders/\\xc3\\xa9", "record_key": "100% ok", "rank":
...|  -9223372036854775808, "payload": ""}\\n{"pocket_key": "..", "record_key":
...|  "a/b\\\\u0000c", "rank": 9223372036854775807, "payload": "/wD+DQphYmM="}'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders/é","record_key":"100%
...|  ok","rank":-9223372036854775808,"payload":""},{"pocket_key":"..","record_key":"a/b\\u0000
...| c","rank":9223372036854775807,"payload":"/wD+DQphYmM="}]}
out| {"outcomes": ["created", "new_key"]}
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


def test_cli_publish_batch_subprocess_binary_stdin_non_ascii_with_ascii_io_encoding(
    tmp_path: Path,
) -> None:
    """Console script reads UTF-8 stdin in binary mode even under PYTHONIOENCODING=ascii."""
    script = _console_script()
    ndjson_bytes = (
        json.dumps(
            {
                "pocket_key": "orders/é",
                "record_key": "raw-é",
                "rank": 9,
                "payload": BINARY_PAYLOAD_B64,
            },
            ensure_ascii=False,
        )
        + "\n"
    ).encode("utf-8")

    with managed_pact_harness(tmp_path, should_publish=lambda: False) as harness:
        (
            harness.pact.upon_receiving("a CLI subprocess binary stdin batch publish request")
            .given("no pocket exists for orders/é for CLI subprocess batch publish")
            .with_request("POST", "/records")
            .with_body(
                {
                    "records": [
                        {
                            "pocket_key": "orders/é",
                            "record_key": "raw-é",
                            "rank": 9,
                            "payload": BINARY_PAYLOAD_B64,
                        }
                    ]
                },
                content_type="application/json",
            )
            .will_respond_with(HTTPStatus.OK)
            .with_body({"outcomes": ["created"]}, content_type="application/json")
        )
        base_url = harness.start()

        proc = subprocess.run(
            [script, "--base-url", str(base_url), "publish-batch"],
            input=ndjson_bytes,
            env=_subprocess_env(extra={"PYTHONIOENCODING": "ascii"}),
            capture_output=True,
            check=False,
        )

    assert proc.returncode == EXIT_OK, proc.stderr.decode("utf-8", errors="replace")
    assert _parse_single_utf8_json_line(proc.stdout) == {"outcomes": ["created"]}
    assert proc.stderr == b""


def test_cli_publish_batch_lf_splitting_u2028_crlf_blank_lines_and_bare_cr_whitespace(
    respx2_router: respx2.MockRouter,
) -> None:
    """U+2028 inside JSON, CRLF, JSON-whitespace blank lines, and bare CR between tokens work."""
    row_u2028 = (
        '{"pocket_key": "p\u20281", "record_key": "rec-1", "rank": 1, "payload": "YQ=="}'
    ).encode("utf-8")
    row_bare_cr = (
        b'{\r"pocket_key":\r"p2",\r"record_key":\r"k2",\r"rank":\r2,\r"payload":\r"Yg=="\r}'
    )
    stdin_bytes = b" \t\r\n\r\n" + row_u2028 + b"\r\n\t \n" + row_bare_cr + b"\n   \r"
    route = respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created", "new_key"]})
    )

    args = ["--base-url", BASE_URL, "publish-batch"]
    result = _runner().invoke(app, args, input=stdin_bytes)

    assert result.exit_code == EXIT_OK, result.output
    assert result.stderr == ""
    assert _parse_single_utf8_json_line(result.stdout) == {"outcomes": ["created", "new_key"]}
    assert route.call_count == 1
    decoded = json.loads(route.calls[0].request.content.decode("utf-8"))
    assert decoded == {
        "records": [
            {"pocket_key": "p\u20281", "record_key": "rec-1", "rank": 1, "payload": "YQ=="},
            {"pocket_key": "p2", "record_key": "k2", "rank": 2, "payload": "Yg=="},
        ]
    }
    transcript = cli_transcript(args, result, stdin=stdin_bytes, calls=respx2_router.calls)
    assert transcript == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b' \\t\\r\\n\\r\\n{"pocket_key": "p\\xe2\\x80\\xa81", "record_key": "rec-1", "rank": 1,
...|  "payload": "YQ=="}\\r\\n\\t
...|  \\n{\\r"pocket_key":\\r"p2",\\r"record_key":\\r"k2",\\r"rank":\\r2,\\r"payload":\\r"Yg=="
...| \\r}\\n   \\r'
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"p⟨U+2028⟩1","record_key":"rec-1","rank":1,"payload":"YQ=="},{"
...| pocket_key":"p2","record_key":"k2","rank":2,"payload":"Yg=="}]}
out| {"outcomes": ["created", "new_key"]}
exit 0
""")


def test_cli_publish_batch_line_numbers_count_blank_lines(
    respx2_router: respx2.MockRouter,
) -> None:
    """A bad row after blank lines reports its 1-based line number counting the blank lines."""
    stdin_bytes = b"\n \t\r\n{bad json}\n"
    args = ["--base-url", BASE_URL, "publish-batch"]
    result = _runner().invoke(app, args, input=stdin_bytes)

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    err = _parse_single_utf8_json_line(result.stderr)
    assert err["error"] == "invalid_argument"
    assert err["message"] == "Line 3: invalid JSON."
    assert len(respx2_router.calls) == 0
    transcript = cli_transcript(args, result, stdin=stdin_bytes, calls=respx2_router.calls)
    assert transcript == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'\\n \\t\\r\\n{bad json}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 3: invalid JSON."}
exit 2
""")


@pytest.mark.parametrize(
    "empty_input",
    [b"", b"\n", b" \t\r\n\r\n   \t"],
    ids=["empty", "single-lf", "only-json-whitespace-lines"],
)
def test_cli_publish_batch_zero_non_blank_lines_exits_2(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    empty_input: bytes,
) -> None:
    """Empty input or blank-lines-only input exits 2 with `invalid_argument` and zero requests."""
    args = ["--base-url", BASE_URL, "publish-batch"]
    result = _runner().invoke(app, args, input=empty_input)

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    err = _parse_single_utf8_json_line(result.stderr)
    assert err["error"] == "invalid_argument"
    assert "no records" in str(err["message"]).lower()
    assert len(respx2_router.calls) == 0
    expected = snapshot(
        {
            "empty": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b''
sent| nothing
err| {"error": "invalid_argument", "message": "Batch input contains no records."}
exit 2
""",
            "single-lf": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Batch input contains no records."}
exit 2
""",
            "only-json-whitespace-lines": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b' \\t\\r\\n\\r\\n   \\t'
sent| nothing
err| {"error": "invalid_argument", "message": "Batch input contains no records."}
exit 2
""",
        }
    )
    transcript = cli_transcript(args, result, stdin=empty_input, calls=respx2_router.calls)
    assert transcript == expected[case_name(request)]


@pytest.mark.parametrize(
    "case",
    BAD_ROW_CASES,
    ids=[case.label for case in BAD_ROW_CASES],
)
def test_cli_publish_batch_rejects_every_row_error_on_line_1(
    respx2_router: respx2.MockRouter,
    case: _BadRowCase,
) -> None:
    """Every row error kind on line 1 exits 2 naming `Line 1` with zero HTTP requests."""
    stdin_bytes = case.raw_line + b"\n"
    args = ["--base-url", BASE_URL, "publish-batch"]
    result = _runner().invoke(app, args, input=stdin_bytes)

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    err = _parse_single_utf8_json_line(result.stderr)
    assert err["error"] == "invalid_argument"
    message = err["message"]
    assert isinstance(message, str)
    assert message.startswith("Line 1:")
    assert case.expected_substring in message
    assert len(respx2_router.calls) == 0
    if case.snapshot_safe:
        expected = snapshot(
            {
                "invalid-utf8": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'\\xff\\xfe\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: input is not valid UTF-8."}
exit 2
""",
                "invalid-json": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{not json\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: invalid JSON."}
exit 2
""",
                "two-objects-bare-cr": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload":
...|  "aGVsbG8="}\\r{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload":
...|  "aGVsbG8="}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: invalid JSON."}
exit 2
""",
                "non-json-ws-vtab": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'\\x0b\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: invalid JSON."}
exit 2
""",
                "non-json-ws-ff": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'\\x0c\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: invalid JSON."}
exit 2
""",
                "non-json-ws-nbsp": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'\\xc2\\xa0\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: invalid JSON."}
exit 2
""",
                "non-json-ws-ls": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'\\xe2\\x80\\xa8\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: invalid JSON."}
exit 2
""",
                "bom-alone": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'\\xef\\xbb\\xbf\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: invalid JSON."}
exit 2
""",
                "bom-before-valid-row": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'\\xef\\xbb\\xbf{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload":
...|  "aGVsbG8="}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: invalid JSON."}
exit 2
""",
                "json-nan": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": NaN, "payload": ""}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: non-standard JSON constant 'NaN' is not
...|  allowed."}
exit 2
""",
                "json-infinity": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": Infinity, "payload": ""}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: non-standard JSON constant 'Infinity' is
...|  not allowed."}
exit 2
""",
                "json-neg-infinity": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": -Infinity, "payload": ""}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: non-standard JSON constant '-Infinity'
...|  is not allowed."}
exit 2
""",
                "repeated-key": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": 1, "rank": 2, "payload": ""}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: duplicate JSON key 'rank'."}
exit 2
""",
                "non-object-array": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'["orders", "rec-1", 1, ""]\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: expected a JSON object."}
exit 2
""",
                "non-object-string": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'"orders"\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: expected a JSON object."}
exit 2
""",
                "non-object-int": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'123\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: expected a JSON object."}
exit 2
""",
                "non-object-null": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'null\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: expected a JSON object."}
exit 2
""",
                "missing-key": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": 1}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: missing required field(s): payload."}
exit 2
""",
                "extra-key": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": 1, "payload": "", "extra": 1}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: unknown field(s): extra."}
exit 2
""",
                "rank-bool": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": true, "payload": ""}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: rank must be an int, not bool or another
...|  type."}
exit 2
""",
                "rank-float": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": 1.5, "payload": ""}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: rank must be an int, not bool or another
...|  type."}
exit 2
""",
                "pocket-key-non-str": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": 123, "record_key": "k", "rank": 1, "payload": ""}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: pocket_key must be a str."}
exit 2
""",
                "record-key-non-str": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": 123, "rank": 1, "payload": ""}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: record_key must be a str."}
exit 2
""",
                "payload-non-str": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": 1, "payload": 123}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: payload must be a str."}
exit 2
""",
                "empty-pocket-key": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "", "record_key": "k", "rank": 1, "payload": ""}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: pocket_key must not be empty."}
exit 2
""",
                "empty-record-key": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "", "rank": 1, "payload": ""}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: record_key must not be empty."}
exit 2
""",
                "lone-surrogate-key": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "\\\\ud800", "record_key": "k", "rank": 1, "payload": ""}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: pocket_key must be valid UTF-8 without
...|  lone surrogates."}
exit 2
""",
                "rank-out-of-range": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": 9223372036854775808, "payload": ""}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: rank is outside signed 64-bit range
...|  [-9223372036854775808, 9223372036854775807]."}
exit 2
""",
                "base64-unpadded": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": 1, "payload": "aGVsbG8"}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: encoded payload length must be a
...|  multiple of 4."}
exit 2
""",
                "base64-whitespace": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": 1, "payload": "aGVs bG="}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: encoded payload is not valid standard
...|  base64."}
exit 2
""",
                "base64-non-canonical-bits": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": 1, "payload": "YR=="}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: encoded payload is not canonical padded
...|  RFC 4648 standard base64."}
exit 2
""",
                "base64-urlsafe": """\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{"pocket_key": "p", "record_key": "k", "rank": 1, "payload": "ab-_"}\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: encoded payload is not valid standard
...|  base64."}
exit 2
""",
            }
        )
        transcript = cli_transcript(args, result, stdin=stdin_bytes, calls=respx2_router.calls)
        assert transcript == expected[case.label]


@pytest.mark.parametrize(
    "case",
    BAD_ROW_CASES,
    ids=[case.label for case in BAD_ROW_CASES],
)
def test_cli_publish_batch_rejects_every_row_error_on_line_2_after_valid_line_1(
    respx2_router: respx2.MockRouter,
    case: _BadRowCase,
) -> None:
    """Every row error kind on line 2 after a valid line 1 exits 2 naming `Line 2`, 0 calls."""
    stdin_bytes = VALID_ROW_BYTES + case.raw_line + b"\n"
    args = ["--base-url", BASE_URL, "publish-batch"]
    result = _runner().invoke(app, args, input=stdin_bytes)

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    err = _parse_single_utf8_json_line(result.stderr)
    assert err["error"] == "invalid_argument"
    message = err["message"]
    assert isinstance(message, str)
    assert message.startswith("Line 2:")
    assert case.expected_substring in message
    assert len(respx2_router.calls) == 0


def test_cli_publish_batch_reports_first_bad_line_in_order(
    respx2_router: respx2.MockRouter,
) -> None:
    """Lines are decoded and parsed in order so the first bad line wins (including UTF-8)."""
    stdin_bytes = b"{bad line 1}\n\xff\xfe\n"
    args = ["--base-url", BASE_URL, "publish-batch"]
    result = _runner().invoke(app, args, input=stdin_bytes)

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    assert _parse_single_utf8_json_line(result.stderr) == {
        "error": "invalid_argument",
        "message": "Line 1: invalid JSON.",
    }
    assert len(respx2_router.calls) == 0
    transcript = cli_transcript(args, result, stdin=stdin_bytes, calls=respx2_router.calls)
    assert transcript == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid publish-batch
stdin| b'{bad line 1}\\n\\xff\\xfe\\n'
sent| nothing
err| {"error": "invalid_argument", "message": "Line 1: invalid JSON."}
exit 2
""")


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX non-blocking pipes")
@pytest.mark.parametrize("written", [VALID_ROW_BYTES, b""], ids=["some-bytes", "no-bytes"])
def test_read_batch_input_refuses_non_blocking_stdin_unread(
    monkeypatch: pytest.MonkeyPatch,
    written: bytes,
) -> None:
    """Non-blocking stdin is refused before reading batch input and its flag stays unchanged."""
    read_fd, write_fd = os.pipe()
    os.set_blocking(read_fd, False)
    os.write(write_fd, written)
    os.close(write_fd)
    with io.TextIOWrapper(os.fdopen(read_fd, "rb")) as stdin:
        monkeypatch.setattr(sys, "stdin", stdin)

        with pytest.raises(InvalidArgumentError, match="'-': stdin is non-blocking"):
            _read_payload_bytes("-", label="batch input")

        assert os.get_blocking(read_fd) is False
        assert os.read(read_fd, len(VALID_ROW_BYTES)) == written


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX non-blocking pipes")
def test_cli_publish_batch_subprocess_non_blocking_stdin_exits_2_without_request() -> None:
    """The console script refuses non-blocking stdin with `invalid_argument` JSON and exit 2."""
    base_url = f"http://127.0.0.1:{_closed_loopback_port()}"
    args = ["--base-url", base_url, "publish-batch"]
    read_fd, write_fd = os.pipe()
    try:
        os.set_blocking(read_fd, False)
        os.write(write_fd, VALID_ROW_BYTES)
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
        "message": (
            "Cannot read batch input from '-': stdin is non-blocking; pass a file instead."
        ),
    }
    transcript = cli_transcript(args, proc, replace={base_url: "http://127.0.0.1:<port>"})
    assert transcript == snapshot("""\
$ pachinko-client --base-url http://127.0.0.1:<port> publish-batch
err| {"error": "invalid_argument", "message": "Cannot read batch input from '-': stdin is
...|  non-blocking; pass a file instead."}
exit 2
""")


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX non-blocking pipes")
@pytest.mark.parametrize("written", [VALID_ROW_BYTES, b""], ids=["some-bytes", "no-bytes"])
def test_read_binary_stream_refuses_non_blocking_batch_path_unread(written: bytes) -> None:
    """Non-blocking streams opened from a batch path are refused unread, naming the path."""
    read_fd, write_fd = os.pipe()
    os.set_blocking(read_fd, False)
    if written:
        os.write(write_fd, written)
    os.close(write_fd)
    with os.fdopen(read_fd, "rb") as stream:
        with pytest.raises(
            InvalidArgumentError,
            match=r"Cannot read batch input from '/dev/stdin': input is non-blocking\.",
        ):
            _read_binary_stream(stream, source="/dev/stdin", label="batch input")

        assert os.get_blocking(read_fd) is False
        assert os.read(read_fd, len(VALID_ROW_BYTES)) == written


@pytest.mark.skipif(
    sys.platform != "darwin",
    reason="on Linux opening /dev/stdin on a pipe yields a new blocking descriptor",
)
@pytest.mark.parametrize("written", [VALID_ROW_BYTES, b""], ids=["some-bytes", "no-bytes"])
def test_cli_publish_batch_subprocess_non_blocking_dev_stdin_exits_2_without_request(
    written: bytes,
) -> None:
    """On macOS, `--input /dev/stdin` on a non-blocking pipe exits 2 without sending."""
    base_url = f"http://127.0.0.1:{_closed_loopback_port()}"
    args = ["--base-url", base_url, "publish-batch", "--input", "/dev/stdin"]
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
        "message": "Cannot read batch input from '/dev/stdin': input is non-blocking.",
    }


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX named pipes")
def test_cli_publish_batch_named_pipe_reads_whole_batch_across_pause(
    respx2_router: respx2.MockRouter,
    tmp_path: Path,
) -> None:
    """A blocking named pipe whose writer pauses between two parts is read whole."""
    fifo_path = tmp_path / "batch.fifo"
    os.mkfifo(fifo_path)
    expected_records = [
        {"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "YQ=="},
        {"pocket_key": "orders", "record_key": "rec-2", "rank": 2, "payload": BINARY_PAYLOAD_B64},
        {"pocket_key": "orders", "record_key": "rec-3", "rank": 3, "payload": ""},
    ]
    ndjson = ("\n".join(json.dumps(row) for row in expected_records) + "\n").encode("utf-8")
    split_at = len(ndjson) // 2
    part1 = ndjson[:split_at]
    part2 = ndjson[split_at:]
    writer_code = (
        "import pathlib, sys, time; "
        "p = pathlib.Path(sys.argv[1]); "
        "f = p.open('wb'); "
        "f.write(bytes.fromhex(sys.argv[2])); f.flush(); "
        "time.sleep(0.05); "
        "f.write(bytes.fromhex(sys.argv[3])); f.flush(); "
        "f.close()"
    )
    route = respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(
            HTTPStatus.OK,
            json={"outcomes": ["created", "new_key", "superseded"]},
        )
    )
    args = ["--base-url", BASE_URL, "publish-batch", "--input", str(fifo_path)]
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
    assert _parse_single_utf8_json_line(result.stdout) == {
        "outcomes": ["created", "new_key", "superseded"],
    }
    assert route.call_count == 1
    assert json.loads(route.calls[0].request.content.decode("utf-8")) == {
        "records": expected_records,
    }


@pytest.mark.parametrize(
    "path_kind",
    ["missing", "unnormalized-missing", "empty", "nul-byte", "directory"],
)
def test_cli_publish_batch_unreadable_input_file_names_path_as_given_and_sends_nothing(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    path_kind: str,
) -> None:
    """Missing, unnormalized, empty, NUL-byte, and directory paths exit 2 naming path as given."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    if path_kind == "missing":
        raw_path = str(tmp_path / "does-not-exist.jsonl")
    elif path_kind == "unnormalized-missing":
        raw_path = "./missing//file.jsonl"
    elif path_kind == "empty":
        raw_path = ""
    elif path_kind == "nul-byte":
        raw_path = "bad\x00path"
    else:
        raw_path = str(tmp_path)

    args = ["--base-url", BASE_URL, "publish-batch", "--input", raw_path]
    result = _runner().invoke(app, args)

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    err = _parse_single_utf8_json_line(result.stderr)
    assert err["error"] == "invalid_argument"
    message = err["message"]
    assert isinstance(message, str)
    prefix = f"Cannot read batch input from {raw_path!r}: "
    assert message.startswith(prefix), message
    reason = message.removeprefix(prefix)
    assert reason.strip() != ""
    if path_kind in {"missing", "unnormalized-missing"}:
        assert reason == os.strerror(errno.ENOENT)
    elif path_kind in {"empty", "directory"} and sys.platform != "win32":
        assert reason == os.strerror(errno.EISDIR)
    elif path_kind == "nul-byte":
        assert "null" in reason.lower()
    assert len(respx2_router.calls) == 0


@pytest.mark.parametrize("fd0_mode", ["closed", "write-only"])
@pytest.mark.parametrize("input_args", [[], ["--input", "-"]], ids=["default", "dash"])
def test_cli_publish_batch_subprocess_closed_or_write_only_stdin_exits_2(
    request: pytest.FixtureRequest,
    fd0_mode: str,
    input_args: list[str],
) -> None:
    """Closed (`<&-`) and write-only (`0>/dev/null`) stdin exit 2 with `invalid_argument` JSON."""
    script = _console_script()
    base_url = f"http://127.0.0.1:{_closed_loopback_port()}"
    args = ["--base-url", base_url, "publish-batch", *input_args]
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
    if fd0_mode == "closed":
        assert message == "Cannot read batch input from '-': stdin is closed."
        expected = snapshot(
            {
                "default-closed": """\
$ pachinko-client --base-url http://127.0.0.1:<port> publish-batch <&-
err| {"error": "invalid_argument", "message": "Cannot read batch input from '-': stdin is
...|  closed."}
exit 2
""",
                "dash-closed": """\
$ pachinko-client --base-url http://127.0.0.1:<port> publish-batch --input - <&-
err| {"error": "invalid_argument", "message": "Cannot read batch input from '-': stdin is
...|  closed."}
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
    else:
        assert "Bad file descriptor" in message


def test_read_batch_input_closed_stdin_buffer_raises_invalid_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A `TextIOWrapper` whose underlying buffer is closed maps `ValueError` to invalid arg."""
    raw_buffer = io.BytesIO(b"ignored")
    wrapper = io.TextIOWrapper(raw_buffer)
    raw_buffer.close()
    monkeypatch.setattr(sys, "stdin", wrapper)

    with pytest.raises(InvalidArgumentError) as exc_info:
        _read_payload_bytes("-", label="batch input")

    assert "batch input" in str(exc_info.value)
    assert "'-'" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, ValueError)


@pytest.mark.parametrize("base_url_mode", ["omitted", "empty-flag", "empty-env"])
@pytest.mark.parametrize("input_args", [[], ["--input", "-"]], ids=["default", "dash"])
def test_cli_publish_batch_subprocess_requires_base_url_before_reading_closed_stdin(
    request: pytest.FixtureRequest,
    base_url_mode: str,
    input_args: list[str],
) -> None:
    """Missing/empty base URL fails with missing-base-URL error before touching closed stdin."""
    script = _console_script()
    root_args: list[str] = []
    extra_env: dict[str, str] | None = None
    if base_url_mode == "empty-flag":
        root_args = ["--base-url", ""]
    elif base_url_mode == "empty-env":
        extra_env = {"PACHINKO_BASE_URL": ""}

    args = [*root_args, "publish-batch", *input_args]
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
$ pachinko-client publish-batch <&-
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
            "default-empty-flag": """\
$ pachinko-client --base-url '' publish-batch <&-
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
            "default-empty-env": """\
$ PACHINKO_BASE_URL='' pachinko-client publish-batch <&-
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
            "dash-omitted": """\
$ pachinko-client publish-batch --input - <&-
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
            "dash-empty-flag": """\
$ pachinko-client --base-url '' publish-batch --input - <&-
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
            "dash-empty-env": """\
$ PACHINKO_BASE_URL='' pachinko-client publish-batch --input - <&-
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""",
        }
    )
    transcript = cli_transcript(args, proc, env=extra_env, redirect="<&-")
    assert transcript == expected[case_name(request)]
