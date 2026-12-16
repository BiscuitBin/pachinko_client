# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""CLI tests for shared root options, probe commands, JSON output, and unified exit codes."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from typing import Protocol

import httpx2
import pytest
import respx2
import typer
from inline_snapshot import snapshot
from typer.testing import CliRunner

from pachinko_client import (
    DEFAULT_TIMEOUT,
    BadRequestError,
    BodyTooLargeError,
    ClientClosedError,
    EqualRankError,
    InvalidArgumentError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    MarkConflictError,
    NotReadyError,
    PachinkoClient,
    PachinkoError,
    PayloadTooLargeError,
    ProtocolError,
    PullTimeoutError,
    RecordNotHeldError,
    RequestTimeoutError,
    TooManyRowsError,
    TransportError,
    TransportTimeoutError,
)
from pachinko_client.cli import (
    ERROR_EXIT_CODES,
    _DataOutcome,
    _run_client_command,
    app,
    main,
)
from snapshot_views import case_name, cli_transcript

BASE_URL = "http://pachinko.invalid"
EXIT_OK = 0
EXIT_INTERNAL_ERROR = 1
EXIT_INVALID_ARGUMENT = 2
EXIT_NOT_READY = 3
EXIT_TRANSPORT_ERROR = 10
EXIT_TRANSPORT_TIMEOUT = 11
EXIT_PROTOCOL_ERROR = 12
EXIT_BAD_REQUEST = 20
EXIT_NOT_READY_REFUSAL = 29
EXIT_PULL_TIMEOUT = 31
CUSTOM_TIMEOUT = 12.5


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


def test_cli_healthz_healthy_non_ok_and_refusal(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`healthz` prints `{"ok": true}` on 200 ok, exit 12 on bad body, exit 29 on 503."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    respx2_router.get(f"{BASE_URL}/healthz").mock(
        side_effect=[
            httpx2.Response(HTTPStatus.OK, content=b"ok"),
            httpx2.Response(HTTPStatus.OK, content=b"bad"),
            httpx2.Response(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json={"error": "not_ready", "message": "starting"},
            ),
        ]
    )

    ok_result = _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])
    assert ok_result.exit_code == EXIT_OK, ok_result.output
    assert _parse_single_utf8_json_line(ok_result.stdout) == {"ok": True}
    assert ok_result.stderr == ""

    bad_result = _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])
    assert bad_result.exit_code == EXIT_PROTOCOL_ERROR
    assert bad_result.stdout == ""
    bad_err = _parse_single_utf8_json_line(bad_result.stderr)
    assert bad_err["error"] == "protocol_error"
    assert bad_err["status_code"] == HTTPStatus.OK

    not_ready_result = _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])
    assert not_ready_result.exit_code == EXIT_NOT_READY_REFUSAL
    assert not_ready_result.stdout == ""
    assert _parse_single_utf8_json_line(not_ready_result.stderr) == {
        "error": "not_ready",
        "status_code": HTTPStatus.SERVICE_UNAVAILABLE,
        "message": "starting",
    }

    args = ["--base-url", BASE_URL, "healthz"]
    runs = (ok_result, bad_result, not_ready_result)
    transcripts = [
        cli_transcript(args, run, calls=[call])
        for run, call in zip(runs, respx2_router.calls, strict=True)
    ]
    assert "\n".join(transcripts) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid healthz
sent| GET http://pachinko.invalid/healthz
out| {"ok": true}
exit 0

$ pachinko-client --base-url http://pachinko.invalid healthz
sent| GET http://pachinko.invalid/healthz
err| {"error": "protocol_error", "status_code": 200, "message": "Expected exact raw bytes b'ok'
...|  from GET /healthz."}
exit 12

$ pachinko-client --base-url http://pachinko.invalid healthz
sent| GET http://pachinko.invalid/healthz
err| {"error": "not_ready", "status_code": 503, "message": "starting"}
exit 29
""")


def test_cli_readyz_ready_and_not_ready_outcomes(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`readyz` writes JSON to stdout and exits 0 on 204 or 3 on 503 not_ready."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    respx2_router.get(f"{BASE_URL}/readyz").mock(
        side_effect=[
            httpx2.Response(HTTPStatus.NO_CONTENT),
            httpx2.Response(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json={"error": "not_ready", "message": "starting"},
            ),
            httpx2.Response(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json={"error": "not_ready", "message": "stopping"},
            ),
        ]
    )

    ready_res = _runner().invoke(app, ["--base-url", BASE_URL, "readyz"])
    assert ready_res.exit_code == EXIT_OK
    assert _parse_single_utf8_json_line(ready_res.stdout) == {"ready": True}
    assert ready_res.stderr == ""

    starting_res = _runner().invoke(app, ["--base-url", BASE_URL, "readyz"])
    assert starting_res.exit_code == EXIT_NOT_READY
    assert _parse_single_utf8_json_line(starting_res.stdout) == {
        "ready": False,
        "message": "starting",
    }
    assert starting_res.stderr == ""

    stopping_res = _runner().invoke(app, ["--base-url", BASE_URL, "readyz"])
    assert stopping_res.exit_code == EXIT_NOT_READY
    assert _parse_single_utf8_json_line(stopping_res.stdout) == {
        "ready": False,
        "message": "stopping",
    }
    assert stopping_res.stderr == ""

    args = ["--base-url", BASE_URL, "readyz"]
    runs = (ready_res, starting_res, stopping_res)
    transcripts = [
        cli_transcript(args, run, calls=[call])
        for run, call in zip(runs, respx2_router.calls, strict=True)
    ]
    assert "\n".join(transcripts) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid readyz
sent| GET http://pachinko.invalid/readyz
out| {"ready": true}
exit 0

$ pachinko-client --base-url http://pachinko.invalid readyz
sent| GET http://pachinko.invalid/readyz
out| {"ready": false, "message": "starting"}
exit 3

$ pachinko-client --base-url http://pachinko.invalid readyz
sent| GET http://pachinko.invalid/readyz
out| {"ready": false, "message": "stopping"}
exit 3
""")


def test_cli_handles_lone_surrogates_in_refusal_and_readyz_json(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refusal or not-ready messages containing lone surrogates emit valid UTF-8 JSON lines."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    respx2_router.get(f"{BASE_URL}/healthz").respond(
        HTTPStatus.BAD_REQUEST,
        content=b'{"error": "bad_request", "message": "\\ud800"}',
        headers={"Content-Type": "application/json"},
    )
    respx2_router.get(f"{BASE_URL}/readyz").respond(
        HTTPStatus.SERVICE_UNAVAILABLE,
        content=b'{"error": "not_ready", "message": "\\ud800"}',
        headers={"Content-Type": "application/json"},
    )

    healthz_res = _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])
    assert healthz_res.exit_code == EXIT_BAD_REQUEST
    assert healthz_res.stdout == ""
    assert _parse_single_utf8_json_line(healthz_res.stderr) == {
        "error": "bad_request",
        "status_code": HTTPStatus.BAD_REQUEST,
        "message": "\ud800",
    }

    readyz_res = _runner().invoke(app, ["--base-url", BASE_URL, "readyz"])
    assert readyz_res.exit_code == EXIT_NOT_READY
    assert readyz_res.stderr == ""
    assert _parse_single_utf8_json_line(readyz_res.stdout) == {
        "ready": False,
        "message": "\ud800",
    }

    healthz_call, readyz_call = respx2_router.calls
    transcripts = [
        cli_transcript(["--base-url", BASE_URL, "healthz"], healthz_res, calls=[healthz_call]),
        cli_transcript(["--base-url", BASE_URL, "readyz"], readyz_res, calls=[readyz_call]),
    ]
    assert "\n".join(transcripts) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid healthz
sent| GET http://pachinko.invalid/healthz
err| {"error": "bad_request", "status_code": 400, "message": "\\ud800"}
exit 20

$ pachinko-client --base-url http://pachinko.invalid readyz
sent| GET http://pachinko.invalid/readyz
out| {"ready": false, "message": "\\ud800"}
exit 3
""")


def test_cli_root_base_url_env_precedence_and_missing_or_invalid_options(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shared root options honour precedence and fail with exit 2 and 0 requests when invalid."""
    env_url = "http://env-host.invalid"
    flag_url = "http://flag-host.invalid"
    env_route = respx2_router.get(f"{env_url}/healthz").respond(HTTPStatus.OK, content=b"ok")
    flag_route = respx2_router.get(f"{flag_url}/healthz").respond(HTTPStatus.OK, content=b"ok")

    monkeypatch.setenv("PACHINKO_BASE_URL", env_url)
    env_res = _runner().invoke(app, ["healthz"])
    assert env_res.exit_code == EXIT_OK
    assert _parse_single_utf8_json_line(env_res.stdout) == {"ok": True}
    assert env_route.call_count == 1

    flag_args = ["--base-url", flag_url, "healthz"]
    flag_res = _runner().invoke(app, flag_args)
    assert flag_res.exit_code == EXIT_OK
    assert _parse_single_utf8_json_line(flag_res.stdout) == {"ok": True}
    assert flag_route.call_count == 1
    env = {"PACHINKO_BASE_URL": env_url}
    env_call, flag_call = respx2_router.calls
    transcripts = [
        cli_transcript(["healthz"], env_res, env=env, calls=[env_call]),
        cli_transcript(flag_args, flag_res, env=env, calls=[flag_call]),
    ]

    # Clear PACHINKO_BASE_URL explicitly so shell state cannot mask missing-base-URL errors.
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    for bad_args in (
        ["healthz"],
        ["readyz"],
        ["--base-url", "", "healthz"],
        ["--base-url", "ftp://bad.invalid", "healthz"],
        ["--base-url", BASE_URL, "--timeout", "0", "healthz"],
        ["--base-url", BASE_URL, "--timeout", "-1", "healthz"],
        ["--base-url", BASE_URL, "--timeout", "nan", "healthz"],
    ):
        res = _runner().invoke(app, bad_args)
        assert res.exit_code == EXIT_INVALID_ARGUMENT, (bad_args, res.output)
        assert res.stdout == ""
        err = _parse_single_utf8_json_line(res.stderr)
        assert err["error"] == "invalid_argument"
        assert isinstance(err["message"], str)
        transcripts.append(cli_transcript(bad_args, res, calls=respx2_router.calls[2:]))

    monkeypatch.setenv("PACHINKO_BASE_URL", "")
    empty_env_res = _runner().invoke(app, ["healthz"])
    assert empty_env_res.exit_code == EXIT_INVALID_ARGUMENT
    assert empty_env_res.stdout == ""
    assert _parse_single_utf8_json_line(empty_env_res.stderr)["error"] == "invalid_argument"
    env = {"PACHINKO_BASE_URL": ""}
    calls = respx2_router.calls[2:]
    transcripts.append(cli_transcript(["healthz"], empty_env_res, env=env, calls=calls))
    assert "\n".join(transcripts) == snapshot("""\
$ PACHINKO_BASE_URL=http://env-host.invalid pachinko-client healthz
sent| GET http://env-host.invalid/healthz
out| {"ok": true}
exit 0

$ PACHINKO_BASE_URL=http://env-host.invalid pachinko-client --base-url http://flag-host.invalid
...|  healthz
sent| GET http://flag-host.invalid/healthz
out| {"ok": true}
exit 0

$ pachinko-client healthz
sent| nothing
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2

$ pachinko-client readyz
sent| nothing
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2

$ pachinko-client --base-url '' healthz
sent| nothing
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2

$ pachinko-client --base-url ftp://bad.invalid healthz
sent| nothing
err| {"error": "invalid_argument", "message": "base_url scheme must be 'http' or 'https'."}
exit 2

$ pachinko-client --base-url http://pachinko.invalid --timeout 0 healthz
sent| nothing
err| {"error": "invalid_argument", "message": "ClientTimeout.connect must be a positive finite
...|  number."}
exit 2

$ pachinko-client --base-url http://pachinko.invalid --timeout -1 healthz
sent| nothing
err| {"error": "invalid_argument", "message": "ClientTimeout.connect must be a positive finite
...|  number."}
exit 2

$ pachinko-client --base-url http://pachinko.invalid --timeout nan healthz
sent| nothing
err| {"error": "invalid_argument", "message": "ClientTimeout.connect must be a positive finite
...|  number."}
exit 2

$ PACHINKO_BASE_URL='' pachinko-client healthz
sent| nothing
err| {"error": "invalid_argument", "message": "Missing required --base-url option or
...|  PACHINKO_BASE_URL."}
exit 2
""")


def test_cli_timeout_omitted_uses_default_and_explicit_sets_uniform_phases(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Omitting `--timeout` uses DEFAULT_TIMEOUT; passing `--timeout` sets all 4 phases."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    route = respx2_router.get(f"{BASE_URL}/healthz").respond(HTTPStatus.OK, content=b"ok")

    default_res = _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])
    assert default_res.exit_code == EXIT_OK

    custom_res = _runner().invoke(
        app,
        ["--base-url", BASE_URL, "--timeout", str(CUSTOM_TIMEOUT), "healthz"],
    )
    assert custom_res.exit_code == EXIT_OK

    assert route.calls[0].request.extensions.get("timeout") == {
        "connect": DEFAULT_TIMEOUT.connect,
        "read": DEFAULT_TIMEOUT.read,
        "write": DEFAULT_TIMEOUT.write,
        "pool": DEFAULT_TIMEOUT.pool,
    }
    assert route.calls[1].request.extensions.get("timeout") == {
        "connect": CUSTOM_TIMEOUT,
        "read": CUSTOM_TIMEOUT,
        "write": CUSTOM_TIMEOUT,
        "pool": CUSTOM_TIMEOUT,
    }


def test_cli_transport_errors_map_to_exit_10_and_11(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ConnectError maps to exit 10 (`transport_error`) and ReadTimeout to exit 11."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    respx2_router.get(f"{BASE_URL}/healthz").mock(
        side_effect=[
            httpx2.ConnectError("connection refused"),
            httpx2.ReadTimeout("timed out"),
        ]
    )

    connect_res = _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])
    assert connect_res.exit_code == EXIT_TRANSPORT_ERROR
    assert connect_res.stdout == ""
    assert _parse_single_utf8_json_line(connect_res.stderr)["error"] == "transport_error"

    timeout_res = _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])
    assert timeout_res.exit_code == EXIT_TRANSPORT_TIMEOUT
    assert timeout_res.stdout == ""
    assert _parse_single_utf8_json_line(timeout_res.stderr)["error"] == "transport_timeout"

    args = ["--base-url", BASE_URL, "healthz"]
    runs = (connect_res, timeout_res)
    transcripts = [
        cli_transcript(args, run, calls=[call])
        for run, call in zip(runs, respx2_router.calls, strict=True)
    ]
    assert "\n".join(transcripts) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid healthz
sent| GET http://pachinko.invalid/healthz
err| {"error": "transport_error", "message": "HTTP transport error during GET /healthz:
...|  connection refused"}
exit 10

$ pachinko-client --base-url http://pachinko.invalid healthz
sent| GET http://pachinko.invalid/healthz
err| {"error": "transport_timeout", "message": "HTTP transport timeout during GET /healthz:
...|  timed out"}
exit 11
""")


@pytest.mark.parametrize(
    ("env_var", "env_val"),
    [
        pytest.param("HTTP_PROXY", "http://127.0.0.1:abc", id="malformed-proxy-url"),
        pytest.param("HTTP_PROXY", "ftp://127.0.0.1:8080", id="unsupported-proxy-scheme"),
        pytest.param("HTTP_PROXY", "socks5://127.0.0.1:1080", id="socks-without-socksio"),
        pytest.param("SSL_CERT_FILE", "/nonexistent/pachinko-ca.pem", id="missing-ssl-cert"),
    ],
)
def test_cli_trust_env_invalid_proxy_or_cert_env_exits_two(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    env_var: str,
    env_val: str,
) -> None:
    """With `--trust-env`, bad proxy or CA env vars fail cleanly with exit 2."""
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "PACHINKO_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(env_var, env_val)

    args = ["--base-url", BASE_URL, "--trust-env", "healthz"]
    res = _runner().invoke(app, args)
    assert res.exit_code == EXIT_INVALID_ARGUMENT, res.output
    assert res.stdout == ""
    err = _parse_single_utf8_json_line(res.stderr)
    assert err["error"] == "invalid_argument"
    assert isinstance(err["message"], str)
    expected = snapshot(
        {
            "malformed-proxy-url": """\
$ HTTP_PROXY=http://127.0.0.1:abc pachinko-client --base-url http://pachinko.invalid
...|  --trust-env healthz
err| {"error": "invalid_argument", "message": "Invalid HTTP client environment configuration:
...|  Invalid port: 'abc'"}
exit 2
""",
            "unsupported-proxy-scheme": """\
$ HTTP_PROXY=ftp://127.0.0.1:8080 pachinko-client --base-url http://pachinko.invalid
...|  --trust-env healthz
err| {"error": "invalid_argument", "message": "Invalid HTTP client environment configuration:
...|  Unknown scheme for proxy URL URL('ftp://127.0.0.1:8080')"}
exit 2
""",
            "socks-without-socksio": """\
$ HTTP_PROXY=socks5://127.0.0.1:1080 pachinko-client --base-url http://pachinko.invalid
...|  --trust-env healthz
err| {"error": "invalid_argument", "message": "Invalid HTTP client environment configuration:
...|  Using SOCKS proxy, but the 'socksio' package is not installed. Make sure to install httpx
...|  using `pip install httpx[socks]`."}
exit 2
""",
            "missing-ssl-cert": """\
$ SSL_CERT_FILE=/nonexistent/pachinko-ca.pem pachinko-client --base-url http://pachinko.invalid
...|  --trust-env healthz
err| {"error": "invalid_argument", "message": "Invalid HTTP client environment configuration:
...|  [Errno 2] No such file or directory"}
exit 2
""",
        }
    )
    assert cli_transcript(args, res, env={env_var: env_val}) == expected[case_name(request)]


def test_cli_no_trust_env_ignores_bad_proxy_env_var(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With `--no-trust-env`, bad proxy env vars are ignored and `healthz` succeeds."""
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "PACHINKO_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:abc")

    respx2_router.get(f"{BASE_URL}/healthz").respond(HTTPStatus.OK, content=b"ok")
    res = _runner().invoke(app, ["--base-url", BASE_URL, "--no-trust-env", "healthz"])
    assert res.exit_code == EXIT_OK, res.output
    assert res.stderr == ""
    assert _parse_single_utf8_json_line(res.stdout) == {"ok": True}


def test_cli_stream_error_exits_ten(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An httpx2.StreamError out of a request maps to TransportError and CLI exit 10."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=httpx2.StreamClosed())

    args = ["--base-url", BASE_URL, "healthz"]
    res = _runner().invoke(app, args)
    assert res.exit_code == EXIT_TRANSPORT_ERROR, res.output
    assert res.stdout == ""
    assert _parse_single_utf8_json_line(res.stderr)["error"] == "transport_error"
    assert cli_transcript(args, res, calls=respx2_router.calls) == snapshot("""\
$ pachinko-client --base-url http://pachinko.invalid healthz
sent| GET http://pachinko.invalid/healthz
err| {"error": "transport_error", "message": "HTTP transport error during GET /healthz:
...|  Attempted to read or stream content, but the stream has been closed."}
exit 10
""")


class _CliResult(Protocol):
    exit_code: int

    @property
    def stdout(self) -> str: ...
    @property
    def stderr(self) -> str: ...
    @property
    def output(self) -> str: ...


def _invoke_runner_raising(exc: Exception) -> _CliResult:
    """Invoke a minimal Typer app backed by `_run_client_command` raising `exc`."""
    test_app = typer.Typer(add_completion=False)
    test_app.callback()(main)

    @test_app.command("probe")
    def _probe(ctx: typer.Context) -> None:
        async def _op(_client: PachinkoClient) -> tuple[dict[str, object], _DataOutcome]:
            raise exc

        _run_client_command(ctx, _op)

    return _runner().invoke(test_app, ["--base-url", BASE_URL, "probe"])


def _trigger_readyz_204(router: respx2.MockRouter) -> _CliResult:
    router.get(f"{BASE_URL}/readyz").respond(HTTPStatus.NO_CONTENT)
    return _runner().invoke(app, ["--base-url", BASE_URL, "readyz"])


def _trigger_readyz_503(router: respx2.MockRouter) -> _CliResult:
    router.get(f"{BASE_URL}/readyz").respond(
        HTTPStatus.SERVICE_UNAVAILABLE,
        json={"error": "not_ready", "message": "starting"},
    )
    return _runner().invoke(app, ["--base-url", BASE_URL, "readyz"])


def _trigger_missing_base_url(_router: respx2.MockRouter) -> _CliResult:
    return _runner().invoke(app, ["healthz"])


def _trigger_healthz_side_effect(effect: Exception) -> Callable[[respx2.MockRouter], _CliResult]:
    def _run(router: respx2.MockRouter) -> _CliResult:
        router.get(f"{BASE_URL}/healthz").mock(side_effect=effect)
        return _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])

    return _run


def _trigger_bad_healthz(router: respx2.MockRouter) -> _CliResult:
    router.get(f"{BASE_URL}/healthz").respond(HTTPStatus.OK, content=b"nope")
    return _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])


def _trigger_refusal(
    status_code: int,
    refusal_code: str,
) -> Callable[[respx2.MockRouter], _CliResult]:
    def _run(router: respx2.MockRouter) -> _CliResult:
        router.get(f"{BASE_URL}/healthz").respond(
            status_code,
            json={"error": refusal_code, "message": "wire detail"},
        )
        return _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])

    return _run


def _trigger_pull_no_pocket(router: respx2.MockRouter) -> _CliResult:
    router.post(f"{BASE_URL}/consumers/consumer-1/pull").respond(
        HTTPStatus.OK,
        json={"outcome": "no_pocket"},
    )
    return _runner().invoke(app, ["--base-url", BASE_URL, "pull", "consumer-1"])


def _trigger_lease_204(router: respx2.MockRouter) -> _CliResult:
    router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(HTTPStatus.NO_CONTENT)
    return _runner().invoke(app, ["--base-url", BASE_URL, "lease", "consumer-1"])


def _trigger_batch_equal_rank(router: respx2.MockRouter) -> _CliResult:
    router.post(f"{BASE_URL}/records").respond(
        HTTPStatus.OK,
        json={"outcomes": ["created", "equal_rank"]},
    )
    rows = (
        '{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "YQ=="}\n'
        '{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": "YQ=="}\n'
    )
    return _runner().invoke(
        app,
        ["--base-url", BASE_URL, "publish-batch"],
        input=rows.encode("utf-8"),
    )


def _trigger_direct_exception(exc: Exception) -> Callable[[respx2.MockRouter], _CliResult]:
    def _run(_router: respx2.MockRouter) -> _CliResult:
        return _invoke_runner_raising(exc)

    return _run


@dataclass(frozen=True, slots=True)
class _ExitCodeCase:
    key: type[PachinkoError] | _DataOutcome | None
    expected_code: int
    stream: str
    expected_json: dict[str, object]
    trigger: Callable[[respx2.MockRouter], _CliResult]


UNIFIED_EXIT_CODE_CASES: list[_ExitCodeCase] = [
    _ExitCodeCase(_DataOutcome.OK, 0, "stdout", {"ready": True}, _trigger_readyz_204),
    _ExitCodeCase(
        InvalidArgumentError,
        2,
        "stderr",
        {
            "error": "invalid_argument",
            "message": "Missing required --base-url option or PACHINKO_BASE_URL.",
        },
        _trigger_missing_base_url,
    ),
    _ExitCodeCase(
        _DataOutcome.NOT_READY,
        3,
        "stdout",
        {"ready": False, "message": "starting"},
        _trigger_readyz_503,
    ),
    _ExitCodeCase(
        _DataOutcome.NO_POCKET,
        4,
        "stdout",
        {"outcome": "no_pocket"},
        _trigger_pull_no_pocket,
    ),
    _ExitCodeCase(
        _DataOutcome.NO_LEASE,
        5,
        "stdout",
        {"lease": None},
        _trigger_lease_204,
    ),
    _ExitCodeCase(
        _DataOutcome.BATCH_EQUAL_RANK,
        6,
        "stdout",
        {"outcomes": ["created", "equal_rank"]},
        _trigger_batch_equal_rank,
    ),
    _ExitCodeCase(
        TransportError,
        10,
        "stderr",
        {
            "error": "transport_error",
            "message": "HTTP transport error during GET /healthz: down",
        },
        _trigger_healthz_side_effect(httpx2.ConnectError("down")),
    ),
    _ExitCodeCase(
        TransportTimeoutError,
        11,
        "stderr",
        {
            "error": "transport_timeout",
            "message": "HTTP transport timeout during GET /healthz: slow",
        },
        _trigger_healthz_side_effect(httpx2.ReadTimeout("slow")),
    ),
    _ExitCodeCase(
        ProtocolError,
        12,
        "stderr",
        {
            "error": "protocol_error",
            "status_code": 200,
            "message": "Expected exact raw bytes b'ok' from GET /healthz.",
        },
        _trigger_bad_healthz,
    ),
    _ExitCodeCase(
        BadRequestError,
        20,
        "stderr",
        {"error": "bad_request", "status_code": 400, "message": "wire detail"},
        _trigger_refusal(400, "bad_request"),
    ),
    _ExitCodeCase(
        EqualRankError,
        21,
        "stderr",
        {"error": "equal_rank", "status_code": 409, "message": "wire detail"},
        _trigger_refusal(409, "equal_rank"),
    ),
    _ExitCodeCase(
        LeaseNotActiveError,
        22,
        "stderr",
        {"error": "lease_not_active", "status_code": 409, "message": "wire detail"},
        _trigger_refusal(409, "lease_not_active"),
    ),
    _ExitCodeCase(
        LeaseNotYoursError,
        23,
        "stderr",
        {"error": "lease_not_yours", "status_code": 403, "message": "wire detail"},
        _trigger_refusal(403, "lease_not_yours"),
    ),
    _ExitCodeCase(
        RecordNotHeldError,
        24,
        "stderr",
        {"error": "record_not_held", "status_code": 404, "message": "wire detail"},
        _trigger_refusal(404, "record_not_held"),
    ),
    _ExitCodeCase(
        MarkConflictError,
        25,
        "stderr",
        {"error": "mark_conflict", "status_code": 409, "message": "wire detail"},
        _trigger_refusal(409, "mark_conflict"),
    ),
    _ExitCodeCase(
        TooManyRowsError,
        26,
        "stderr",
        {"error": "too_many_rows", "status_code": 413, "message": "wire detail"},
        _trigger_refusal(413, "too_many_rows"),
    ),
    _ExitCodeCase(
        PayloadTooLargeError,
        27,
        "stderr",
        {"error": "payload_too_large", "status_code": 413, "message": "wire detail"},
        _trigger_refusal(413, "payload_too_large"),
    ),
    _ExitCodeCase(
        BodyTooLargeError,
        28,
        "stderr",
        {"error": "body_too_large", "status_code": 413, "message": "wire detail"},
        _trigger_refusal(413, "body_too_large"),
    ),
    _ExitCodeCase(
        NotReadyError,
        29,
        "stderr",
        {"error": "not_ready", "status_code": 503, "message": "wire detail"},
        _trigger_refusal(503, "not_ready"),
    ),
    _ExitCodeCase(
        RequestTimeoutError,
        30,
        "stderr",
        {"error": "request_timeout", "status_code": 408, "message": "wire detail"},
        _trigger_refusal(408, "request_timeout"),
    ),
    _ExitCodeCase(
        PullTimeoutError,
        31,
        "stderr",
        {
            "error": "request_timeout",
            "status_code": 408,
            "message": "busy",
            "consumer_id": "worker-7",
        },
        _trigger_direct_exception(
            PullTimeoutError(
                status_code=HTTPStatus.REQUEST_TIMEOUT,
                code="request_timeout",
                message="busy",
                consumer_id="worker-7",
            )
        ),
    ),
    _ExitCodeCase(
        None,
        EXIT_INTERNAL_ERROR,
        "stderr",
        {"error": "internal_error", "message": "closed"},
        _trigger_direct_exception(ClientClosedError("closed")),
    ),
    _ExitCodeCase(
        None,
        EXIT_INTERNAL_ERROR,
        "stderr",
        {"error": "internal_error", "message": "unexpected"},
        _trigger_healthz_side_effect(RuntimeError("unexpected")),
    ),
]


def _assert_case_output(case: _ExitCodeCase, result: _CliResult) -> None:
    assert result.exit_code == case.expected_code, (case, result.output)
    if case.stream == "stdout":
        assert result.stderr == ""
        assert _parse_single_utf8_json_line(result.stdout) == case.expected_json
        return
    assert result.stdout == ""
    assert _parse_single_utf8_json_line(result.stderr) == case.expected_json


def test_unified_error_exit_codes_table_and_all_outcomes(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every row in unified ERROR_EXIT_CODES plus fallbacks emits exact exit code and JSON."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    table_cases = [case for case in UNIFIED_EXIT_CODE_CASES if case.key is not None]
    assert set(ERROR_EXIT_CODES.keys()) == {case.key for case in table_cases}
    for case in table_cases:
        assert case.key is not None
        assert ERROR_EXIT_CODES[case.key] == case.expected_code

    for case in UNIFIED_EXIT_CODE_CASES:
        respx2_router.clear()
        result = case.trigger(respx2_router)
        _assert_case_output(case, result)
