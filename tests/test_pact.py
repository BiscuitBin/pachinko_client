# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Pact consumer contract harness tests."""

import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

import httpx2
import pytest
from pact.error import MismatchesError, MissingRequest, RequestNotFound
from typer.testing import CliRunner

from git_helpers import isolated_git_env, run_git
from pachinko_client import (
    ClientClosedError,
    HealthStatus,
    PachinkoClient,
    ProtocolError,
    ReadinessStatus,
    TransportError,
)
from pachinko_client.cli import app
from pact_harness import PactHarness, managed_pact_harness

REPO_ROOT = Path(__file__).resolve().parent.parent
PACTS_DIR = REPO_ROOT / "pacts"
CHECK_SCRIPT = REPO_ROOT / "scripts" / "check.py"
EXPECTED_PACT_FILE = "pachinko-client-pachinko.json"
CLI_NOT_READY_EXIT = 3
CLI_TRANSPORT_ERROR_EXIT = 10
CLI_BAD_REQUEST_EXIT = 20


def _closed_loopback_port() -> int:
    """Bind an ephemeral loopback port and close it immediately for failure controls."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        address: tuple[str, int] = sock.getsockname()
        return address[1]


async def test_pact_healthz_contract(pact_server: PactHarness) -> None:
    """Pact mock server verifies GET /healthz through PachinkoClient on both anyio backends."""
    assert pact_server.pact.consumer == "pachinko-client"
    assert pact_server.pact.provider == "pachinko"
    (
        pact_server.pact.upon_receiving("a health check request")
        .with_request("GET", "/healthz")
        .will_respond_with(HTTPStatus.OK)
        .with_body("ok", content_type="text/plain")
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        status = await client.healthz()

    assert status == HealthStatus(ok=True)


@dataclass(frozen=True, slots=True)
class _ReadyzContractCase:
    provider_state: str
    description: str
    status_code: HTTPStatus
    body: dict[str, str] | None
    expected: ReadinessStatus


READYZ_CONTRACT_CASES: list[_ReadyzContractCase] = [
    _ReadyzContractCase(
        provider_state="the service is serving",
        description="a readiness check request when serving",
        status_code=HTTPStatus.NO_CONTENT,
        body=None,
        expected=ReadinessStatus(ready=True, message=None),
    ),
    _ReadyzContractCase(
        provider_state="the service is starting",
        description="a readiness check request when starting",
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        body={"error": "not_ready", "message": "starting"},
        expected=ReadinessStatus(ready=False, message="starting"),
    ),
    _ReadyzContractCase(
        provider_state="the service is stopping",
        description="a readiness check request when stopping",
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        body={"error": "not_ready", "message": "stopping"},
        expected=ReadinessStatus(ready=False, message="stopping"),
    ),
]


@pytest.mark.parametrize(
    "case",
    READYZ_CONTRACT_CASES,
    ids=[case.provider_state for case in READYZ_CONTRACT_CASES],
)
async def test_pact_readyz_contracts(
    pact_server: PactHarness,
    case: _ReadyzContractCase,
) -> None:
    """Pact mock server verifies all three GET /readyz provider states via PachinkoClient."""
    interaction = (
        pact_server.pact.upon_receiving(case.description)
        .given(case.provider_state)
        .with_request("GET", "/readyz")
        .will_respond_with(case.status_code)
    )
    if case.body is not None:
        interaction.with_body(case.body, content_type="application/json")
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url)) as client:
        status = await client.readyz()

    assert status == case.expected


async def test_pact_ignores_proxy_env_on_both_backends(
    pact_server: PactHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Owned client honours trust_env=True and defaults to trust_env=False against proxies."""
    unreachable_proxy = f"http://127.0.0.1:{_closed_loopback_port()}"
    for env_var in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        monkeypatch.setenv(env_var, unreachable_proxy)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)

    (
        pact_server.pact.upon_receiving("a health check request")
        .with_request("GET", "/healthz")
        .will_respond_with(HTTPStatus.OK)
        .with_body("ok", content_type="text/plain")
    )
    base_url = pact_server.start()

    async with PachinkoClient(str(base_url), trust_env=True) as proxied_client:
        with pytest.raises(TransportError) as exc_info:
            await proxied_client.healthz()
    assert isinstance(exc_info.value.__cause__, httpx2.ConnectError)

    async with PachinkoClient(str(base_url)) as client:
        status = await client.healthz()

    assert status == HealthStatus(ok=True)


def test_cli_trust_env_and_no_trust_env_against_pact_proxy(
    pact_server: PactHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI `--trust-env` hits the unreachable loopback proxy while `--no-trust-env` bypasses it."""
    unreachable_proxy = f"http://127.0.0.1:{_closed_loopback_port()}"
    for env_var in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        monkeypatch.setenv(env_var, unreachable_proxy)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)

    (
        pact_server.pact.upon_receiving("a health check request")
        .with_request("GET", "/healthz")
        .will_respond_with(HTTPStatus.OK)
        .with_body("ok", content_type="text/plain")
    )
    base_url = pact_server.start()
    cli_runner = CliRunner(env={"COLUMNS": "200", "TERMINAL_WIDTH": "200"})

    proxied = cli_runner.invoke(app, ["--base-url", str(base_url), "--trust-env", "healthz"])
    assert proxied.exit_code == CLI_TRANSPORT_ERROR_EXIT
    assert proxied.stdout == ""
    assert json.loads(proxied.stderr)["error"] == "transport_error"

    direct = cli_runner.invoke(app, ["--base-url", str(base_url), "--no-trust-env", "healthz"])
    assert direct.exit_code == 0, direct.output
    assert json.loads(direct.stdout) == {"ok": True}
    assert direct.stderr == ""


async def test_pact_response_hook_raise_for_status_unread_body_maps_to_protocol_error(
    tmp_path: Path,
) -> None:
    """A response hook calling raise_for_status before body read maps to ProtocolError."""

    async def _raise_for_status(response: httpx2.Response) -> None:
        response.raise_for_status()

    with managed_pact_harness(tmp_path, should_publish=lambda: False) as harness:
        (
            harness.pact.upon_receiving("a readiness check request when starting")
            .given("the service is starting")
            .with_request("GET", "/readyz")
            .will_respond_with(HTTPStatus.SERVICE_UNAVAILABLE)
            .with_body(
                {"error": "not_ready", "message": "starting"},
                content_type="application/json",
            )
        )
        base_url = harness.start()
        async with (
            httpx2.AsyncClient(
                trust_env=False,
                event_hooks={"response": [_raise_for_status]},
            ) as supplied,
            PachinkoClient(str(base_url), http_client=supplied) as client,
        ):
            with pytest.raises(ProtocolError) as exc_info:
                await client.readyz()

    assert exc_info.value.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert exc_info.value.body_excerpt is None


@pytest.mark.parametrize("hook_action", ["read-content", "iterate", "close"])
async def test_pact_response_hook_stream_errors_map_to_transport_error(
    tmp_path: Path,
    hook_action: str,
) -> None:
    """A response hook causing httpx2.StreamError maps to chained TransportError."""

    async def _stream_hook(response: httpx2.Response) -> None:
        if hook_action == "read-content":
            _ = response.content
        elif hook_action == "iterate":
            async for _chunk in response.aiter_bytes():
                pass
        else:
            await response.aclose()

    with managed_pact_harness(tmp_path / hook_action, should_publish=lambda: False) as harness:
        (
            harness.pact.upon_receiving(f"a health check with stream hook {hook_action}")
            .with_request("GET", "/healthz")
            .will_respond_with(HTTPStatus.OK)
            .with_body("ok", content_type="text/plain")
        )
        base_url = harness.start()
        async with (
            httpx2.AsyncClient(
                trust_env=False,
                event_hooks={"response": [_stream_hook]},
            ) as supplied,
            PachinkoClient(str(base_url), http_client=supplied) as client,
        ):
            with pytest.raises(TransportError) as exc_info:
                await client.healthz()

    assert isinstance(exc_info.value.__cause__, httpx2.StreamError)


async def test_pact_response_hook_stream_error_with_closed_client_prefers_client_closed(
    tmp_path: Path,
) -> None:
    """When a hook closes the supplied client and triggers StreamError, ClientClosedError wins."""
    supplied = httpx2.AsyncClient(trust_env=False)

    async def _close_client_and_response(response: httpx2.Response) -> None:
        await supplied.aclose()
        await response.aclose()

    supplied.event_hooks["response"].append(_close_client_and_response)

    with managed_pact_harness(tmp_path / "closed-stream", should_publish=lambda: False) as harness:
        (
            harness.pact.upon_receiving("a health check closing client and stream in hook")
            .with_request("GET", "/healthz")
            .will_respond_with(HTTPStatus.OK)
            .with_body("ok", content_type="text/plain")
        )
        base_url = harness.start()
        async with PachinkoClient(str(base_url), http_client=supplied) as client:
            with pytest.raises(ClientClosedError) as exc_info:
                await client.healthz()

    assert isinstance(exc_info.value.__cause__, httpx2.StreamError)
    assert "Supplied" in str(exc_info.value)


def test_cli_subprocess_emits_utf8_bytes_under_latin1_io_encoding(tmp_path: Path) -> None:
    """Installed CLI writes strict UTF-8 JSON bytes even when PYTHONIOENCODING=latin-1."""
    script = shutil.which("pachinko-client", path=str(Path(sys.executable).parent))
    assert script is not None, f"no pachinko-client console script beside {sys.executable}"

    env = os.environ.copy()
    env.pop("PACHINKO_BASE_URL", None)
    env["PYTHONIOENCODING"] = "latin-1"

    with managed_pact_harness(tmp_path / "readyz", should_publish=lambda: False) as harness:
        (
            harness.pact.upon_receiving("a readiness check with chinese message")
            .with_request("GET", "/readyz")
            .will_respond_with(HTTPStatus.SERVICE_UNAVAILABLE)
            .with_body(
                {"error": "not_ready", "message": "启动中"},
                content_type="application/json",
            )
        )
        base_url = harness.start()
        readyz_proc = subprocess.run(
            [script, "--base-url", str(base_url), "readyz"],
            env=env,
            capture_output=True,
            check=False,
        )

    assert readyz_proc.returncode == CLI_NOT_READY_EXIT, readyz_proc.stderr
    assert readyz_proc.stderr == b""
    assert readyz_proc.stdout == '{"ready": false, "message": "启动中"}\n'.encode()

    with managed_pact_harness(tmp_path / "healthz", should_publish=lambda: False) as harness:
        (
            harness.pact.upon_receiving("a health check refusal with non-ascii message")
            .with_request("GET", "/healthz")
            .will_respond_with(HTTPStatus.BAD_REQUEST)
            .with_body(
                {"error": "bad_request", "message": "é启动中"},
                content_type="application/json",
            )
        )
        base_url = harness.start()
        healthz_proc = subprocess.run(
            [script, "--base-url", str(base_url), "healthz"],
            env=env,
            capture_output=True,
            check=False,
        )

    assert healthz_proc.returncode == CLI_BAD_REQUEST_EXIT, healthz_proc.stderr
    assert healthz_proc.stdout == b""
    expected_stderr = (
        '{"error": "bad_request", "status_code": 400, "message": "é启动中"}\n'
    ).encode()
    assert healthz_proc.stderr == expected_stderr


async def test_pact_writes_contract_to_configured_directory(tmp_path: Path) -> None:
    """A matched interaction writes a V4 contract with expected consumer and provider."""
    with managed_pact_harness(tmp_path) as harness:
        (
            harness.pact.upon_receiving("a health check request")
            .with_request("GET", "/healthz")
            .will_respond_with(HTTPStatus.OK)
            .with_body("ok", content_type="text/plain")
        )
        base_url = harness.start()
        async with PachinkoClient(str(base_url)) as client:
            status = await client.healthz()
        assert status == HealthStatus(ok=True)

    pact_file = tmp_path / EXPECTED_PACT_FILE
    assert pact_file.is_file()
    document = json.loads(pact_file.read_text(encoding="utf-8"))
    assert document["consumer"] == {"name": "pachinko-client"}
    assert document["provider"] == {"name": "pachinko"}
    assert document["metadata"]["pactSpecification"]["version"] == "4.0"
    assert [item["description"] for item in document["interactions"]] == ["a health check request"]


async def test_pact_harness_skips_writing_when_should_publish_is_false(tmp_path: Path) -> None:
    """Matched interactions still skip writing when the publish predicate is false."""
    with managed_pact_harness(tmp_path, should_publish=lambda: False) as harness:
        (
            harness.pact.upon_receiving("a health check request")
            .with_request("GET", "/healthz")
            .will_respond_with(HTTPStatus.OK)
            .with_body("ok", content_type="text/plain")
        )
        base_url = harness.start()
        async with PachinkoClient(str(base_url)) as client:
            status = await client.healthz()
        assert status == HealthStatus(ok=True)

    assert not (tmp_path / EXPECTED_PACT_FILE).exists()


def test_pact_post_match_assertion_failure_writes_no_contract(tmp_path: Path) -> None:
    """A failing test body after a matched Pact request writes no pact file."""
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "pytest.ini", tmp_path / "pytest.ini")
    shutil.copy2(REPO_ROOT / "tests" / "conftest.py", tests_dir / "conftest.py")
    shutil.copy2(REPO_ROOT / "tests" / "pact_harness.py", tests_dir / "pact_harness.py")
    (tests_dir / "test_match_then_fail.py").write_text(
        """from http import HTTPStatus

from pachinko_client import HealthStatus, PachinkoClient
from pact_harness import PactHarness


async def test_match_then_fail(pact_server: PactHarness) -> None:
    (
        pact_server.pact.upon_receiving("a health check request")
        .with_request("GET", "/healthz")
        .will_respond_with(HTTPStatus.OK)
        .with_body("ok", content_type="text/plain")
    )
    base_url = pact_server.start()
    async with PachinkoClient(str(base_url)) as client:
        status = await client.healthz()
    assert status == HealthStatus(ok=True)
    assert status != HealthStatus(ok=True)
""",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(tests_dir)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "AssertionError" in result.stdout
    assert not (tmp_path / "pacts" / EXPECTED_PACT_FILE).exists()


async def _run_mismatched_healthz(output_dir: Path) -> None:
    with managed_pact_harness(output_dir) as harness:
        (
            harness.pact.upon_receiving("a health check request")
            .with_request("GET", "/healthz")
            .will_respond_with(HTTPStatus.OK)
            .with_body("ok", content_type="text/plain")
        )
        base_url = harness.start()
        async with PachinkoClient(f"{base_url}/wrong") as client:
            with pytest.raises(ProtocolError):
                await client.healthz()


async def test_pact_mismatch_raises_and_skips_writing_contract(tmp_path: Path) -> None:
    """An unmatched request fails with RequestNotFound for /wrong/healthz and writes no file."""
    with pytest.raises(MismatchesError) as exc_info:
        await _run_mismatched_healthz(tmp_path)

    mismatches = exc_info.value.mismatches
    assert any(
        isinstance(mismatch, RequestNotFound)
        and mismatch.method == "GET"
        and mismatch.path == "/wrong/healthz"
        for mismatch in mismatches
    ), mismatches
    assert any(
        isinstance(mismatch, MissingRequest)
        and mismatch.method == "GET"
        and mismatch.path == "/healthz"
        for mismatch in mismatches
    ), mismatches
    assert not (tmp_path / EXPECTED_PACT_FILE).exists()


async def _run_connection_failure(output_dir: Path) -> None:
    closed_port = _closed_loopback_port()
    with managed_pact_harness(output_dir) as harness:
        (
            harness.pact.upon_receiving("a health check request")
            .with_request("GET", "/healthz")
            .will_respond_with(HTTPStatus.OK)
            .with_body("ok", content_type="text/plain")
        )
        harness.start()
        async with PachinkoClient(f"http://127.0.0.1:{closed_port}") as client:
            with pytest.raises(TransportError) as exc_info:
                await client.healthz()
        assert isinstance(exc_info.value.__cause__, httpx2.ConnectError)


async def test_pact_connection_failure_does_not_report_request_not_found(
    tmp_path: Path,
) -> None:
    """A connection failure yields MissingRequest only, never RequestNotFound."""
    with pytest.raises(MismatchesError) as exc_info:
        await _run_connection_failure(tmp_path)

    mismatches = exc_info.value.mismatches
    assert any(
        isinstance(mismatch, MissingRequest)
        and mismatch.method == "GET"
        and mismatch.path == "/healthz"
        for mismatch in mismatches
    ), mismatches
    assert not any(isinstance(mismatch, RequestNotFound) for mismatch in mismatches), mismatches
    assert not (tmp_path / EXPECTED_PACT_FILE).exists()


def test_pacts_output_directory_is_gitignored() -> None:
    """Generated pact contracts write into the anchored root /pacts/ folder."""
    dir_check = run_git(REPO_ROOT, "check-ignore", "-q", str(PACTS_DIR), check_ok=False)
    assert dir_check.returncode == 0
    file_check = run_git(
        REPO_ROOT,
        "check-ignore",
        "-q",
        str(PACTS_DIR / EXPECTED_PACT_FILE),
        check_ok=False,
    )
    assert file_check.returncode == 0


def test_nested_pacts_directory_is_not_gitignored(tmp_path: Path) -> None:
    """Nested pacts/ paths remain untracked and are caught by the worktree guard."""
    nested_check = run_git(
        REPO_ROOT,
        "check-ignore",
        "-q",
        "src/pachinko_client/pacts/leak.json",
        check_ok=False,
    )
    assert nested_check.returncode == 1

    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init")
    (repo / ".gitignore").write_text(
        (REPO_ROOT / ".gitignore").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (repo / "src" / "pachinko_client").mkdir(parents=True)
    (repo / "src" / "pachinko_client" / "__init__.py").write_text("", encoding="utf-8")
    run_git(repo, "add", ".gitignore", "src/pachinko_client/__init__.py")
    run_git(repo, "commit", "-m", "initial")

    fake_script = tmp_path / "fake_just.py"
    fake_script.write_text(
        """
import sys
from pathlib import Path

step = sys.argv[1]
if step == "root-pact":
    Path("pacts").mkdir(exist_ok=True)
    Path("pacts/root.json").write_text("{}\\n", encoding="utf-8")
elif step == "nested-pact":
    nested = Path("src/pachinko_client/pacts")
    nested.mkdir(parents=True, exist_ok=True)
    (nested / "leak.json").write_text("{}\\n", encoding="utf-8")
""",
        encoding="utf-8",
    )
    launcher = tmp_path / "fake-just"
    launcher.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(fake_script))} "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)

    ok_proc = subprocess.run(
        [sys.executable, str(CHECK_SCRIPT), "--just", str(launcher), "root-pact"],
        cwd=repo,
        env=isolated_git_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr

    leak_proc = subprocess.run(
        [sys.executable, str(CHECK_SCRIPT), "--just", str(launcher), "nested-pact"],
        cwd=repo,
        env=isolated_git_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert leak_proc.returncode != 0
    assert "src/pachinko_client/pacts/leak.json" in leak_proc.stderr
