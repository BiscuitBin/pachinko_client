# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""CLI tests for `pachinko-client publish` (CliRunner, respx2, Pact, and subprocesses)."""

import base64
import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

import httpx2
import pytest
import respx2
from typer import rich_utils
from typer.testing import CliRunner

from pachinko_client import InvalidArgumentError
from pachinko_client.cli import _read_payload_bytes, app
from pact_harness import managed_pact_harness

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
NONBLOCKING_PAYLOAD = b"part1part2"
NONBLOCKING_PAYLOAD_B64 = base64.b64encode(NONBLOCKING_PAYLOAD).decode("ascii")
PIPE_POLL_INTERVAL_S = 0.01
PIPE_DEADLINE_S = 30.0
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
    """Force plain text help output regardless of terminal or CI color settings."""
    monkeypatch.setattr(rich_utils, "FORCE_TERMINAL", False)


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

    result = _runner().invoke(
        app,
        ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", "7"],
        input=b"hello",
    )

    assert result.exit_code == EXIT_OK, result.output
    assert _parse_single_utf8_json_line(result.stdout) == {"outcome": wire_outcome}
    assert result.stderr == ""
    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content.decode("utf-8")) == {
        "rank": 7,
        "payload": "aGVsbG8=",
    }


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

    result = _runner().invoke(
        app,
        ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", "1"],
        input=b"ok",
    )

    assert result.exit_code == case.exit_code
    assert result.stdout == ""
    assert _parse_single_utf8_json_line(result.stderr) == {
        "error": case.code,
        "status_code": int(case.status_code),
        "message": case.message,
    }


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

    conn = _runner().invoke(
        app, ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", "1"], input=b"x"
    )
    assert conn.exit_code == EXIT_TRANSPORT_ERROR
    assert conn.stdout == ""
    assert _parse_single_utf8_json_line(conn.stderr)["error"] == "transport_error"

    timeout = _runner().invoke(
        app, ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", "1"], input=b"x"
    )
    assert timeout.exit_code == EXIT_TRANSPORT_TIMEOUT
    assert timeout.stdout == ""
    assert _parse_single_utf8_json_line(timeout.stderr)["error"] == "transport_timeout"

    bad_outcome = _runner().invoke(
        app, ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", "1"], input=b"x"
    )
    assert bad_outcome.exit_code == EXIT_PROTOCOL_ERROR
    assert bad_outcome.stdout == ""
    bad_outcome_err = _parse_single_utf8_json_line(bad_outcome.stderr)
    assert bad_outcome_err["error"] == "protocol_error"
    assert bad_outcome_err["status_code"] == HTTPStatus.OK

    uri_too_long = _runner().invoke(
        app, ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", "1"], input=b"x"
    )
    assert uri_too_long.exit_code == EXIT_PROTOCOL_ERROR
    assert uri_too_long.stdout == ""
    uri_err = _parse_single_utf8_json_line(uri_too_long.stderr)
    assert uri_err["error"] == "protocol_error"
    assert uri_err["status_code"] == HTTPStatus.REQUEST_URI_TOO_LONG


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


def test_cli_publish_subprocess_nonblocking_pipe_reads_full_payload_against_pact(
    tmp_path: Path,
) -> None:
    """Non-blocking stdin pipe is switched to blocking so split writes are not truncated."""
    if sys.platform == "win32":
        pytest.skip("os.set_blocking pipe test requires POSIX")
    script = _console_script()
    read_fd, write_fd = os.pipe()
    read_closed = False
    write_closed = False
    proc: subprocess.Popen[bytes] | None = None
    try:
        os.set_blocking(read_fd, False)
        with managed_pact_harness(tmp_path, should_publish=lambda: False) as harness:
            (
                harness.pact.upon_receiving(
                    "a CLI subprocess non-blocking pipe single publish request"
                )
                .given("no pocket exists for orders/pipe")
                .with_request("PUT", "/pockets/orders%2Fpipe/records/pipe-1")
                .with_body(
                    {"rank": 1, "payload": NONBLOCKING_PAYLOAD_B64},
                    content_type="application/json",
                )
                .will_respond_with(HTTPStatus.OK)
                .with_body({"outcome": "created"}, content_type="application/json")
            )
            base_url = harness.start()

            os.write(write_fd, b"part1")
            proc = subprocess.Popen(
                [
                    script,
                    "--base-url",
                    str(base_url),
                    "publish",
                    "orders/pipe",
                    "pipe-1",
                    "--rank",
                    "1",
                ],
                stdin=read_fd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_subprocess_env(),
            )

            deadline = time.monotonic() + PIPE_DEADLINE_S
            while time.monotonic() < deadline:
                if proc.poll() is not None or os.get_blocking(read_fd):
                    break
                time.sleep(PIPE_POLL_INTERVAL_S)

            with contextlib.suppress(BrokenPipeError):
                os.write(write_fd, b"part2")
            os.close(write_fd)
            write_closed = True

            stdout, stderr = proc.communicate(timeout=PIPE_DEADLINE_S)
            os.close(read_fd)
            read_closed = True
    finally:
        if not write_closed:
            os.close(write_fd)
        if not read_closed:
            os.close(read_fd)
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=PIPE_DEADLINE_S)

    assert proc.returncode == EXIT_OK, stderr.decode("utf-8", errors="replace")
    assert _parse_single_utf8_json_line(stdout) == {"outcome": "created"}
    assert stderr == b""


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

    result = _runner().invoke(
        app,
        [
            "--base-url",
            BASE_URL,
            "publish",
            "orders",
            "rec-1",
            "--rank",
            "1",
            "--payload-file",
            raw_path,
        ],
    )

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    err = _parse_single_utf8_json_line(result.stderr)
    assert err["error"] == "invalid_argument"
    message = err["message"]
    assert isinstance(message, str)
    assert repr(raw_path) in message
    assert len(respx2_router.calls) == 0


@pytest.mark.parametrize("fd0_mode", ["closed", "write-only"])
@pytest.mark.parametrize("payload_args", [[], ["--payload-file", "-"]], ids=["default", "dash"])
def test_cli_publish_subprocess_closed_or_write_only_stdin_exits_2_without_request(
    fd0_mode: str,
    payload_args: list[str],
) -> None:
    """Closed (`<&-`) and write-only (`0>/dev/null`) stdin exit 2 with `invalid_argument` JSON."""
    script = _console_script()
    closed_port = _closed_loopback_port()
    redir = "<&-" if fd0_mode == "closed" else "0>/dev/null"
    proc = subprocess.run(
        [
            "/bin/sh",
            "-c",
            f'exec "$0" "$@" {redir}',
            script,
            "--base-url",
            f"http://127.0.0.1:{closed_port}",
            "publish",
            "orders",
            "rec-1",
            "--rank",
            "1",
            *payload_args,
        ],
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

    proc = subprocess.run(
        [
            "/bin/sh",
            "-c",
            'exec "$0" "$@" <&-',
            script,
            *root_args,
            "publish",
            "orders",
            "rec-1",
            "--rank",
            "1",
            *payload_args,
        ],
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


@pytest.mark.parametrize(
    "bad_args",
    [
        ["--base-url", BASE_URL, "publish", "orders", "rec-1"],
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
        ["--base-url", BASE_URL, "publish", "orders", "rec-1", "extra-arg", "--rank", "1"],
    ],
    ids=["missing-rank", "unknown-payload-flag", "extra-positional-arg"],
)
def test_cli_publish_typer_syntax_errors_exit_2_with_zero_requests(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    bad_args: list[str],
) -> None:
    """Missing `--rank`, unknown `--payload`, and extra positional args fail as Typer usage."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)

    result = _runner().invoke(app, bad_args, prog_name="pachinko-client")

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    assert "Usage: pachinko-client publish" in result.stderr
    assert len(respx2_router.calls) == 0


@pytest.mark.parametrize(
    "rank",
    [-42, MIN_INT64, MAX_INT64],
    ids=["negative", "min-i64", "max-i64"],
)
def test_cli_publish_signed_64_bit_ranks_succeed(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    rank: int,
) -> None:
    """Negative, minimum, and maximum signed 64-bit ranks round-trip through the CLI."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "created"})
    )

    result = _runner().invoke(
        app,
        ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", str(rank)],
        input=b"ok",
    )

    assert result.exit_code == EXIT_OK, result.output
    assert _parse_single_utf8_json_line(result.stdout) == {"outcome": "created"}
    assert result.stderr == ""
    assert json.loads(route.calls.last.request.content.decode("utf-8"))["rank"] == rank


@pytest.mark.parametrize(
    "rank",
    [MIN_INT64 - 1, MAX_INT64 + 1],
    ids=["below-min-i64", "above-max-i64"],
)
def test_cli_publish_out_of_range_ranks_exit_2_with_zero_requests(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    rank: int,
) -> None:
    """Out-of-range signed 64-bit ranks fail fast with `invalid_argument` JSON and exit 2."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)

    result = _runner().invoke(
        app,
        ["--base-url", BASE_URL, "publish", "orders", "rec-1", "--rank", str(rank)],
        input=b"ok",
    )

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    assert _parse_single_utf8_json_line(result.stderr)["error"] == "invalid_argument"
    assert len(respx2_router.calls) == 0


@pytest.mark.parametrize("position", ["pocket_key", "record_key"])
def test_cli_publish_empty_keys_exit_2_with_zero_requests(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    position: str,
) -> None:
    """Empty `pocket_key` or `record_key` exits 2 with `invalid_argument` JSON and zero calls."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    pocket_key = "" if position == "pocket_key" else "orders"
    record_key = "" if position == "record_key" else "rec-1"

    result = _runner().invoke(
        app,
        ["--base-url", BASE_URL, "publish", pocket_key, record_key, "--rank", "1"],
        input=b"ok",
    )

    assert result.exit_code == EXIT_INVALID_ARGUMENT
    assert result.stdout == ""
    err = _parse_single_utf8_json_line(result.stderr)
    assert err["error"] == "invalid_argument"
    assert position in str(err["message"])
    assert len(respx2_router.calls) == 0


@pytest.mark.parametrize("position", ["pocket_key", "record_key"])
def test_cli_publish_subprocess_non_utf8_argv_keys_exit_2_without_request(
    position: str,
) -> None:
    """Non-UTF-8 raw argv bytes in either key exit 2 with `invalid_argument` JSON."""
    script = _console_script()
    closed_port = _closed_loopback_port()
    bad_bytes = b"bad\xffkey"
    pocket_arg = bad_bytes if position == "pocket_key" else b"orders"
    record_arg = bad_bytes if position == "record_key" else b"rec-1"

    proc = subprocess.run(
        [
            os.fsencode(script),
            b"--base-url",
            f"http://127.0.0.1:{closed_port}".encode("ascii"),
            b"publish",
            pocket_arg,
            record_arg,
            b"--rank",
            b"1",
        ],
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
