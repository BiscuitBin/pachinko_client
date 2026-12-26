# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""The README's examples run against the real service, and its CLI tables match the CLI."""

import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import typer.main
from typer.core import TyperGroup

from pachinko_client import PachinkoClient, RefusalError
from pachinko_client.cli import ERROR_EXIT_CODES, ERROR_NAMES, app

README = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
DOCUMENTED_URL = "http://127.0.0.1:8080"
SCRIPTS = Path(sys.executable).parent


def example(language: str, containing: str) -> str:
    """Return the README's one `language` example that contains some text."""
    blocks = re.findall(rf"^```{language}\n(.*?)^```$", README, re.MULTILINE | re.DOTALL)
    (found,) = [block for block in blocks if containing in block]
    return str(found)


def table(heading: str) -> dict[str, str]:
    """Return the README table whose first column has this heading, without its code marks."""
    body = README.split(f"| {heading} |", 1)[1].split("\n\n", 1)[0]
    rows = re.findall(r"^\| `(.+?)` \| (.+) \|$", body, re.MULTILINE)
    return dict(rows)


def run(command: Sequence[str], code: str, service_url: str) -> str:
    """Run an example as a reader would, against `service_url`, and return what it printed."""
    assert DOCUMENTED_URL in code
    done = subprocess.run(
        [*command, code.replace(DOCUMENTED_URL, service_url)],
        env=os.environ | {"PATH": f"{SCRIPTS}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")
    return done.stdout


def test_library_example_runs(service_url: str) -> None:
    """The first example publishes, is refused once, and settles both records."""
    printed = run([sys.executable, "-c"], example("python", "hold_lease"), service_url)
    assert printed == "equal_rank\nidle\n"


async def test_recovery_example_finds_the_lost_batch(service_url: str) -> None:
    """The second example finds the records of a pull whose answer was lost."""
    async with PachinkoClient(service_url) as client:
        await client.publish("invoices/eu", "7", 1, b"")
        await client.pull("consumer-1", 1)
    code = example("python", "get_lease")
    assert run([sys.executable, "-c"], code, service_url) == "7 unsettled\n"


def test_cli_example_runs(service_url: str) -> None:
    """The shell example works one record through, and prints three answers."""
    printed = run(["sh", "-euc"], example("sh", "pachinko-client publish"), service_url)
    created, extended, released = printed.splitlines()
    assert created == '{"outcome": "created"}'
    assert extended.startswith('{"expires_at": ')
    assert released.startswith('{"pocket": "idle", "lease_id": ')


def test_command_table_matches_the_cli() -> None:
    """The table has every command, with its arguments in order and all its options."""
    group = typer.main.get_command(app)
    assert isinstance(group, TyperGroup)
    documented = {row.split()[0]: row.split()[1:] for row in table("Command")}
    assert documented.keys() == group.commands.keys()
    for name, command in group.commands.items():
        usage = documented[name]
        params = [param for param in command.params if param.name != "help"]
        arguments = [param.metavar for param in params if param.param_type_name == "argument"]
        options = [param.opts[0] for param in params if param.param_type_name == "option"]
        assert usage[: len(arguments)] == arguments
        assert [word.strip("[") for word in usage if word.strip("[").startswith("--")] == options


def test_exit_code_table_matches_the_cli() -> None:
    """The table has every exit code, and names the error each error code stands for."""
    documented = {int(code): meaning for code, meaning in table("Exit code").items()}
    errors = {code: error for error, code in ERROR_EXIT_CODES.items()}
    data_and_faults = {0, 1, 3, 4, 5, 6, 7}
    assert documented.keys() == data_and_faults | errors.keys()
    for code, error in errors.items():
        name = error.code if issubclass(error, RefusalError) else ERROR_NAMES[error]
        assert documented[code].startswith(f"`{name}`")
