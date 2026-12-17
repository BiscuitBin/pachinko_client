# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""CLI behaviour tests, in-process via CliRunner and out-of-process as installed."""

import importlib.metadata
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from inline_snapshot import snapshot
from typer import rich_utils
from typer.testing import CliRunner

from pachinko_client.cli import app
from snapshot_views import HELP_WIDTH, cli_transcript

USAGE_ERROR = 2


@pytest.fixture(autouse=True)
def plain_help_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force plain help of one width regardless of terminal size or CI color settings."""
    monkeypatch.setattr(rich_utils, "FORCE_TERMINAL", False)
    monkeypatch.setattr(rich_utils, "MAX_WIDTH", HELP_WIDTH)


def runner() -> CliRunner:
    """Build a CliRunner with fixed columns; `plain_help_output` sets the width of help."""
    return CliRunner(env={"COLUMNS": "200", "TERMINAL_WIDTH": "200"})


def version_line() -> str:
    """Return the expected version output from installed package metadata."""
    return f"pachinko-client {importlib.metadata.version('pachinko-client')}\n"


@pytest.mark.parametrize("args", [["--version"], ["version"]])
def test_version_prints_installed_version(
    args: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both `--version` and `version` print `pachinko-client <version>` without a base URL."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    result = runner().invoke(app, args, prog_name="pachinko-client")

    assert result.exit_code == 0, result.output
    assert result.stdout == version_line()
    assert result.stderr == ""
    expected = snapshot(
        {
            "--version": """\
$ pachinko-client --version
out| pachinko-client <version>
exit 0
""",
            "version": """\
$ pachinko-client version
out| pachinko-client <version>
exit 0
""",
        }
    )
    replace = {importlib.metadata.version("pachinko-client"): "<version>"}
    assert cli_transcript(args, result, replace=replace) == expected[args[0]]


def _has_help_token(text: str, token: str) -> bool:
    """Return True iff `token` appears in `text` as a whole token (not inside another word)."""
    return re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", text) is not None


def _has_command_row(text: str, command: str) -> bool:
    """Return True iff `command` starts a row of a Rich panel.

    In the root help only the Commands panel can match, because option rows start with `--`.
    """
    return re.search(rf"^│ {re.escape(command)}(?!\S)", text, re.MULTILINE) is not None


def test_help_lists_version_option_and_command() -> None:
    """`--help` prints usage naming shared options, version, and shipped commands, and exits 0."""
    result = runner().invoke(app, ["--help"], prog_name="pachinko-client")

    assert result.exit_code == 0, result.output
    assert "Usage: pachinko-client [OPTIONS] COMMAND [ARGS]..." in result.stdout
    for token in (
        "--version",
        "--base-url",
        "--timeout",
        "--trust-env",
        "--no-trust-env",
        "Print the version.",
    ):
        assert _has_help_token(result.stdout, token), f"missing whole token {token!r}"
    for command in (
        "healthz",
        "publish",
        "publish-batch",
        "readyz",
        "pull",
        "lease",
        "ack",
        "nack",
        "renew",
        "release",
    ):
        assert _has_command_row(result.stdout, command), f"missing command row {command!r}"
    assert result.stderr == ""
    assert cli_transcript(["--help"], result) == snapshot("""\
$ pachinko-client --help
out|
out|  Usage: pachinko-client [OPTIONS] COMMAND [ARGS]...
out|
out|  Pure-Python client CLI for the pachinko work queue.
out|
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --version                        <bool>   Print the version and exit.                │
out| │ --base-url                       <str>    Base URL of the pachinko service (or set   │
out| │                                           PACHINKO_BASE_URL).                        │
out| │                                           [env var: PACHINKO_BASE_URL]               │
out| │ --timeout                        <float>  Uniform timeout in seconds for all HTTP    │
out| │                                           phases.                                    │
out| │ --trust-env    --no-trust-env    <bool>   Respect HTTP(S)_PROXY and related          │
out| │                                           environment variables.                     │
out| │                                           [default: no-trust-env]                    │
out| │ --help                           <bool>   Show this message and exit.                │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Commands ───────────────────────────────────────────────────────────────────────────╮
out| │ version        Print the version.                                                    │
out| │ healthz        Check whether the pachinko service process is alive.                  │
out| │ readyz         Check whether the pachinko service is ready to serve requests.        │
out| │ publish        Publish one record to a pocket.                                       │
out| │ publish-batch  Publish many records from JSON Lines input.                           │
out| │ pull           Pull a batch of records for a consumer.                               │
out| │ lease          Read a consumer's active lease without extending it.                  │
out| │ ack            Ack a held record.                                                    │
out| │ nack           Nack a held record.                                                   │
out| │ renew          Extend a consumer's active lease.                                     │
out| │ release        Release a consumer's active lease and reconcile its held records.     │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""")


@pytest.mark.parametrize(
    "command",
    [
        "healthz",
        "readyz",
        "publish",
        "publish-batch",
        "pull",
        "lease",
        "ack",
        "nack",
        "renew",
        "release",
    ],
)
def test_command_row_check_catches_any_missing_route_command(command: str) -> None:
    """Dropping any route command's row from real `--help` causes `_has_command_row` to fail."""
    result = runner().invoke(app, ["--help"], prog_name="pachinko-client")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines(keepends=True)
    row_pattern = re.compile(rf"^│ {re.escape(command)}(?!\S)")
    kept = [line for line in lines if not row_pattern.match(line)]
    assert len(kept) == len(lines) - 1, f"expected one help row for {command!r}"
    without_command = "".join(kept)
    assert not _has_command_row(without_command, command)


def test_command_row_check_ignores_command_name_in_other_summary() -> None:
    """A command name only in another command's summary does not satisfy `_has_command_row`."""
    help_text = (
        "╭─ Commands ──────────────────────────────────────────────────────────────────╮\n"
        "│ renew          Extend a consumer's active lease.                            │\n"
        "│ release        Release a consumer's active lease and reconcile its records. │\n"
        "│ publish-batch  Publish multiple records to a pocket.                        │\n"
        "╰─────────────────────────────────────────────────────────────────────────────╯\n"
    )
    assert _has_help_token(help_text, "lease")
    assert not _has_command_row(help_text, "lease")
    assert not _has_command_row(help_text, "publish")
    assert _has_command_row(help_text, "renew")
    assert _has_command_row(help_text, "release")
    assert _has_command_row(help_text, "publish-batch")


def test_no_arguments_prints_help_and_exits_2() -> None:
    """Bare `pachinko-client` prints help naming shared options and shipped commands, exits 2."""
    result = runner().invoke(app, [], prog_name="pachinko-client")

    assert result.exit_code == USAGE_ERROR, result.output
    assert "Usage: pachinko-client [OPTIONS] COMMAND [ARGS]..." in result.stdout
    for token in (
        "--base-url",
        "--timeout",
        "--trust-env",
    ):
        assert _has_help_token(result.stdout, token), f"missing whole token {token!r}"
    for command in (
        "healthz",
        "publish",
        "publish-batch",
        "readyz",
        "pull",
        "lease",
        "ack",
        "nack",
        "renew",
        "release",
    ):
        assert _has_command_row(result.stdout, command), f"missing command row {command!r}"
    assert result.stderr == ""
    assert cli_transcript([], result) == snapshot("""\
$ pachinko-client
out|
out|  Usage: pachinko-client [OPTIONS] COMMAND [ARGS]...
out|
out|  Pure-Python client CLI for the pachinko work queue.
out|
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --version                        <bool>   Print the version and exit.                │
out| │ --base-url                       <str>    Base URL of the pachinko service (or set   │
out| │                                           PACHINKO_BASE_URL).                        │
out| │                                           [env var: PACHINKO_BASE_URL]               │
out| │ --timeout                        <float>  Uniform timeout in seconds for all HTTP    │
out| │                                           phases.                                    │
out| │ --trust-env    --no-trust-env    <bool>   Respect HTTP(S)_PROXY and related          │
out| │                                           environment variables.                     │
out| │                                           [default: no-trust-env]                    │
out| │ --help                           <bool>   Show this message and exit.                │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Commands ───────────────────────────────────────────────────────────────────────────╮
out| │ version        Print the version.                                                    │
out| │ healthz        Check whether the pachinko service process is alive.                  │
out| │ readyz         Check whether the pachinko service is ready to serve requests.        │
out| │ publish        Publish one record to a pocket.                                       │
out| │ publish-batch  Publish many records from JSON Lines input.                           │
out| │ pull           Pull a batch of records for a consumer.                               │
out| │ lease          Read a consumer's active lease without extending it.                  │
out| │ ack            Ack a held record.                                                    │
out| │ nack           Nack a held record.                                                   │
out| │ renew          Extend a consumer's active lease.                                     │
out| │ release        Release a consumer's active lease and reconcile its held records.     │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""")


def test_unknown_command_reports_usage_error() -> None:
    """An unknown command exits 2 and reports the error on stderr."""
    result = runner().invoke(app, ["no-such-command"], prog_name="pachinko-client")

    assert result.exit_code == USAGE_ERROR, result.output
    assert "No such command 'no-such-command'." in result.stderr
    assert result.stdout == ""
    assert cli_transcript(["no-such-command"], result) == snapshot("""\
$ pachinko-client no-such-command
err| Usage: pachinko-client [OPTIONS] COMMAND [ARGS]...
err| Try 'pachinko-client --help' for help.
err| ╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
err| │ No such command 'no-such-command'.                                                   │
err| ╰──────────────────────────────────────────────────────────────────────────────────────╯
exit 2
""")


def run_cli(command: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a CLI invocation out of process without a shell, forcing plain output."""
    env = os.environ.copy()
    for var in ("GITHUB_ACTIONS", "FORCE_COLOR", "PY_COLORS", "CLICOLOR_FORCE"):
        env.pop(var, None)
    env.update(
        {
            "NO_COLOR": "1",
            "_TYPER_FORCE_DISABLE_TERMINAL": "1",
            "COLUMNS": "200",
            "TERMINAL_WIDTH": "200",
        }
    )
    return subprocess.run(
        command,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_installed_console_script_version_and_help() -> None:
    """The installed `pachinko-client` console script handles `--version` and `--help`."""
    script = shutil.which("pachinko-client", path=str(Path(sys.executable).parent))
    assert script is not None, f"no pachinko-client console script beside {sys.executable}"

    version_result = run_cli([script, "--version"])
    assert version_result.returncode == 0, version_result.stderr
    assert version_result.stdout == version_line()

    help_result = run_cli([script, "--help"])
    assert help_result.returncode == 0, help_result.stderr
    assert "--version" in help_result.stdout


def test_python_m_pachinko_client_prints_version() -> None:
    """`python -I -m pachinko_client --version` prints the version line."""
    result = run_cli([sys.executable, "-I", "-m", "pachinko_client", "--version"])

    assert result.returncode == 0, result.stderr
    assert result.stdout == version_line()


def test_run_cli_forces_plain_help_under_ci_color_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Out-of-process `--help` stays plain text even when CI color env vars are set."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("PY_COLORS", "1")
    script = shutil.which("pachinko-client", path=str(Path(sys.executable).parent))
    assert script is not None, f"no pachinko-client console script beside {sys.executable}"

    result = run_cli([script, "--help"])

    assert result.returncode == 0, result.stderr
    assert "\x1b[" not in result.stdout
    assert "--version" in result.stdout


ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")


def _run_installed_with_raw_env(
    args: list[str],
    *,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run installed `pachinko-client` without stripping or suppressing terminal colour vars."""
    script = shutil.which("pachinko-client", path=str(Path(sys.executable).parent))
    assert script is not None, f"no pachinko-client console script beside {sys.executable}"

    env = os.environ.copy()
    for var in (
        "GITHUB_ACTIONS",
        "FORCE_COLOR",
        "PY_COLORS",
        "CLICOLOR",
        "CLICOLOR_FORCE",
        "NO_COLOR",
        "_TYPER_FORCE_DISABLE_TERMINAL",
    ):
        env.pop(var, None)
    env.update({"COLUMNS": "200", "TERMINAL_WIDTH": "200"})
    if extra_env is not None:
        env.update(extra_env)
    return subprocess.run([script, *args], env=env, capture_output=True, text=True, check=False)


@pytest.mark.parametrize(
    ("env_name", "env_value"),
    [
        ("FORCE_COLOR", "1"),
        ("PY_COLORS", "1"),
        ("GITHUB_ACTIONS", "true"),
    ],
)
def test_installed_help_and_errors_emit_ansi_with_expected_content_under_color_env(
    env_name: str,
    env_value: str,
) -> None:
    """Under color env vars, help/error emit ANSI with full content while version stays plain."""
    extra = {env_name: env_value}

    help_proc = _run_installed_with_raw_env(["--help"], extra_env=extra)
    assert help_proc.returncode == 0, help_proc.stderr
    assert help_proc.stderr == ""
    assert "\x1b[" in help_proc.stdout
    plain_help = ANSI_ESCAPE_RE.sub("", help_proc.stdout)
    assert len(plain_help.splitlines()) > 1
    for expected in ("Usage: pachinko-client", "--version", "--help", "version"):
        assert expected in plain_help

    bare_proc = _run_installed_with_raw_env([], extra_env=extra)
    assert bare_proc.returncode == USAGE_ERROR, bare_proc.stderr
    assert bare_proc.stderr == ""
    assert "\x1b[" in bare_proc.stdout
    plain_bare = ANSI_ESCAPE_RE.sub("", bare_proc.stdout)
    assert len(plain_bare.splitlines()) > 1
    for expected in ("Usage: pachinko-client", "--version", "--help", "version"):
        assert expected in plain_bare

    for ver_args in (["--version"], ["version"]):
        ver_proc = _run_installed_with_raw_env(ver_args, extra_env=extra)
        assert ver_proc.returncode == 0, ver_proc.stderr
        assert ver_proc.stderr == ""
        assert "\x1b[" not in ver_proc.stdout
        assert ver_proc.stdout == version_line()

    unknown_proc = _run_installed_with_raw_env(["no-such-command"], extra_env=extra)
    assert unknown_proc.returncode == USAGE_ERROR
    assert unknown_proc.stdout == ""
    assert "\x1b[" in unknown_proc.stderr
    plain_err = ANSI_ESCAPE_RE.sub("", unknown_proc.stderr)
    assert "Usage: pachinko-client" in plain_err
    assert "No such command 'no-such-command'." in plain_err


@pytest.mark.parametrize(
    "extra_env",
    [
        None,
        {"NO_COLOR": "1"},
        {"FORCE_COLOR": "1", "_TYPER_FORCE_DISABLE_TERMINAL": "1"},
    ],
)
def test_installed_help_and_errors_are_plain_when_colour_disabled(
    extra_env: dict[str, str] | None,
) -> None:
    """Non-TTY clean runs and colour opt-out vars emit plain multi-line help and error text."""
    help_proc = _run_installed_with_raw_env(["--help"], extra_env=extra_env)
    assert help_proc.returncode == 0, help_proc.stderr
    assert help_proc.stderr == ""
    assert "\x1b[" not in help_proc.stdout
    assert len(help_proc.stdout.splitlines()) > 1
    for expected in ("Usage: pachinko-client", "--version", "--help", "version"):
        assert expected in help_proc.stdout

    unknown_proc = _run_installed_with_raw_env(["no-such-command"], extra_env=extra_env)
    assert unknown_proc.returncode == USAGE_ERROR
    assert unknown_proc.stdout == ""
    assert "\x1b[" not in unknown_proc.stderr
    assert "Usage: pachinko-client" in unknown_proc.stderr
    assert "No such command 'no-such-command'." in unknown_proc.stderr
