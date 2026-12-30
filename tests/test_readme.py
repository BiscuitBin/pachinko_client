# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""The README's examples run against Pact's mock server, and its CLI tables match the CLI."""

import dataclasses
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import typer.main
from pact import match
from typer.core import TyperGroup

from contract import BY_DESCRIPTION, Interaction, build_pact
from pachinko_client import RefusalError
from pachinko_client.cli import ERROR_EXIT_CODES, ERROR_NAMES, app

README = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
DOCUMENTED_URL = "http://127.0.0.1:8080"
SCRIPTS = Path(sys.executable).parent
FAR_FUTURE_EXPIRES_AT = 4_102_444_800_000  # 2100-01-01T00:00:00Z in ms.


def with_far_future_expiry(row: Interaction) -> Interaction:
    """Return a copy of `row` whose reply carries an expiry far in the future."""
    assert isinstance(row.answer.reply, dict)
    reply = {**row.answer.reply, "expires_at": match.int(FAR_FUTURE_EXPIRES_AT)}
    return dataclasses.replace(row, answer=dataclasses.replace(row.answer, reply=reply))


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


def run(command: Sequence[str], code: str, base_url: str) -> str:
    """Run an example as a reader would, against `base_url`, and return what it printed."""
    assert DOCUMENTED_URL in code
    done = subprocess.run(
        [*command, code.replace(DOCUMENTED_URL, base_url)],
        env=os.environ | {"PATH": f"{SCRIPTS}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")
    return done.stdout


def test_publish_example_runs() -> None:
    """The publish example sends two records and handles an equal-rank refusal."""
    rows = (
        BY_DESCRIPTION["publish-batch publishes the README's two records"],
        BY_DESCRIPTION["publish refuses an equal rank"],
    )
    with build_pact(rows).serve(verbose=False) as server:
        printed = run([sys.executable, "-c"], example("python", "publish_batch"), str(server.url))
    assert printed == "equal_rank\n"


def test_consume_example_runs() -> None:
    """The consume example pulls two records and settles both while holding the lease."""
    rows = (
        with_far_future_expiry(BY_DESCRIPTION["pull returns a batch of two records"]),
        BY_DESCRIPTION["ack marks a held record"],
        BY_DESCRIPTION["nack marks a held record"],
        BY_DESCRIPTION["release ends a lease as idle when both README records are marked"],
    )
    with build_pact(rows).serve(verbose=False) as server:
        printed = run([sys.executable, "-c"], example("python", "acquire_lease"), str(server.url))
    assert printed == "idle\n"


def test_recovery_example_finds_the_lost_batch() -> None:
    """The recovery example reads, holds, acks, and releases a recovered lease."""
    rows = (
        with_far_future_expiry(BY_DESCRIPTION["lease returns the README's unsettled record"]),
        BY_DESCRIPTION["ack marks a held record"],
        BY_DESCRIPTION["release ends a lease as idle when its only record is acked"],
    )
    code = example("python", "get_lease")
    with build_pact(rows).serve(verbose=False) as server:
        printed = run([sys.executable, "-c"], code, str(server.url))
    assert printed == "7 unsettled\n"


def test_cli_publish_example_runs() -> None:
    """The shell publish example publishes one record and prints its publish outcome."""
    rows = (BY_DESCRIPTION["publish creates a record"],)
    with build_pact(rows).serve(verbose=False) as server:
        printed = run(["sh", "-euc"], example("sh", "pachinko-client publish"), str(server.url))
    assert printed.splitlines() == ['{"outcome": "created"}']


def test_cli_consume_example_runs() -> None:
    """The shell consume example pulls, acks, and releases one record."""
    rows = (
        BY_DESCRIPTION["pull returns a batch of one record"],
        BY_DESCRIPTION["ack marks a held record"],
        BY_DESCRIPTION["release ends a lease as idle when its only record is acked"],
    )
    with build_pact(rows).serve(verbose=False) as server:
        printed = run(["sh", "-euc"], example("sh", "pachinko-client pull"), str(server.url))
    extended, released = printed.splitlines()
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
