# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""CLI tests for shared root options, probe commands, JSON output, and unified exit codes."""

import json
from dataclasses import dataclass
from http import HTTPStatus

import httpx2
import pytest
import respx2
import typer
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

    flag_res = _runner().invoke(app, ["--base-url", flag_url, "healthz"])
    assert flag_res.exit_code == EXIT_OK
    assert _parse_single_utf8_json_line(flag_res.stdout) == {"ok": True}
    assert flag_route.call_count == 1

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

    monkeypatch.setenv("PACHINKO_BASE_URL", "")
    empty_env_res = _runner().invoke(app, ["healthz"])
    assert empty_env_res.exit_code == EXIT_INVALID_ARGUMENT
    assert empty_env_res.stdout == ""
    assert _parse_single_utf8_json_line(empty_env_res.stderr)["error"] == "invalid_argument"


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


@dataclass(frozen=True, slots=True)
class _ExitCodeCase:
    key: type[PachinkoError] | _DataOutcome | None
    expected_code: int
    stream: str
    expected_error: str | None
    trigger_kind: str
    status_code: int | None = None
    refusal_code: str | None = None


UNIFIED_EXIT_CODE_CASES: list[_ExitCodeCase] = [
    _ExitCodeCase(_DataOutcome.OK, 0, "stdout", None, "readyz_204"),
    _ExitCodeCase(InvalidArgumentError, 2, "stderr", "invalid_argument", "missing_base_url"),
    _ExitCodeCase(_DataOutcome.NOT_READY, 3, "stdout", None, "readyz_503"),
    _ExitCodeCase(TransportError, 10, "stderr", "transport_error", "connect_error"),
    _ExitCodeCase(TransportTimeoutError, 11, "stderr", "transport_timeout", "read_timeout"),
    _ExitCodeCase(ProtocolError, 12, "stderr", "protocol_error", "bad_healthz", 200),
    _ExitCodeCase(BadRequestError, 20, "stderr", "bad_request", "refusal", 400, "bad_request"),
    _ExitCodeCase(EqualRankError, 21, "stderr", "equal_rank", "refusal", 409, "equal_rank"),
    _ExitCodeCase(
        LeaseNotActiveError,
        22,
        "stderr",
        "lease_not_active",
        "refusal",
        409,
        "lease_not_active",
    ),
    _ExitCodeCase(
        LeaseNotYoursError,
        23,
        "stderr",
        "lease_not_yours",
        "refusal",
        403,
        "lease_not_yours",
    ),
    _ExitCodeCase(
        RecordNotHeldError,
        24,
        "stderr",
        "record_not_held",
        "refusal",
        404,
        "record_not_held",
    ),
    _ExitCodeCase(
        MarkConflictError,
        25,
        "stderr",
        "mark_conflict",
        "refusal",
        409,
        "mark_conflict",
    ),
    _ExitCodeCase(
        TooManyRowsError,
        26,
        "stderr",
        "too_many_rows",
        "refusal",
        413,
        "too_many_rows",
    ),
    _ExitCodeCase(
        PayloadTooLargeError,
        27,
        "stderr",
        "payload_too_large",
        "refusal",
        413,
        "payload_too_large",
    ),
    _ExitCodeCase(
        BodyTooLargeError,
        28,
        "stderr",
        "body_too_large",
        "refusal",
        413,
        "body_too_large",
    ),
    _ExitCodeCase(NotReadyError, 29, "stderr", "not_ready", "refusal", 503, "not_ready"),
    _ExitCodeCase(
        RequestTimeoutError,
        30,
        "stderr",
        "request_timeout",
        "refusal",
        408,
        "request_timeout",
    ),
    _ExitCodeCase(
        PullTimeoutError,
        31,
        "stderr",
        "request_timeout",
        "pull_timeout",
        408,
        "request_timeout",
    ),
    _ExitCodeCase(None, EXIT_INTERNAL_ERROR, "stderr", "internal_error", "client_closed"),
    _ExitCodeCase(None, EXIT_INTERNAL_ERROR, "stderr", "internal_error", "runtime_error"),
]


def _invoke_runner_raising(exc: Exception) -> object:
    """Invoke a minimal Typer app backed by `_run_client_command` raising `exc`."""
    test_app = typer.Typer(add_completion=False)
    test_app.callback()(main)

    @test_app.command("probe")
    def _probe(ctx: typer.Context) -> None:
        async def _op(_client: PachinkoClient) -> tuple[dict[str, object], _DataOutcome]:
            raise exc

        _run_client_command(ctx, _op)

    return _runner().invoke(test_app, ["--base-url", BASE_URL, "probe"])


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
        if case.trigger_kind == "readyz_204":
            respx2_router.get(f"{BASE_URL}/readyz").respond(HTTPStatus.NO_CONTENT)
            result = _runner().invoke(app, ["--base-url", BASE_URL, "readyz"])
        elif case.trigger_kind == "readyz_503":
            respx2_router.get(f"{BASE_URL}/readyz").respond(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json={"error": "not_ready", "message": "starting"},
            )
            result = _runner().invoke(app, ["--base-url", BASE_URL, "readyz"])
        elif case.trigger_kind == "missing_base_url":
            result = _runner().invoke(app, ["healthz"])
        elif case.trigger_kind == "connect_error":
            respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=httpx2.ConnectError("down"))
            result = _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])
        elif case.trigger_kind == "read_timeout":
            respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=httpx2.ReadTimeout("slow"))
            result = _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])
        elif case.trigger_kind == "bad_healthz":
            respx2_router.get(f"{BASE_URL}/healthz").respond(HTTPStatus.OK, content=b"nope")
            result = _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])
        elif case.trigger_kind == "refusal":
            assert case.status_code is not None
            assert case.refusal_code is not None
            respx2_router.get(f"{BASE_URL}/healthz").respond(
                case.status_code,
                json={"error": case.refusal_code, "message": "wire detail"},
            )
            result = _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])
        elif case.trigger_kind == "pull_timeout":
            raw_result = _invoke_runner_raising(
                PullTimeoutError(
                    status_code=HTTPStatus.REQUEST_TIMEOUT,
                    code="request_timeout",
                    message="busy",
                    consumer_id="worker-7",
                )
            )
            assert hasattr(raw_result, "exit_code")
            result = raw_result
        elif case.trigger_kind == "client_closed":
            raw_result = _invoke_runner_raising(ClientClosedError("closed"))
            assert hasattr(raw_result, "exit_code")
            result = raw_result
        else:
            respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=RuntimeError("unexpected"))
            result = _runner().invoke(app, ["--base-url", BASE_URL, "healthz"])

        assert result.exit_code == case.expected_code, (case, result.output)
        if case.stream == "stdout":
            assert result.stderr == ""
            payload = _parse_single_utf8_json_line(result.stdout)
            if case.key is _DataOutcome.OK:
                assert payload == {"ready": True}
            else:
                assert payload == {"ready": False, "message": "starting"}
        else:
            assert result.stdout == ""
            payload = _parse_single_utf8_json_line(result.stderr)
            assert payload["error"] == case.expected_error
            if case.status_code is not None:
                assert payload["status_code"] == case.status_code
            if case.key is PullTimeoutError:
                assert payload["consumer_id"] == "worker-7"
