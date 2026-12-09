# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Command-line interface for pachinko-client."""

from typing import Annotated

import typer

import pachinko_client

app = typer.Typer(name="pachinko-client", no_args_is_help=True, add_completion=False)


def _print_version(*, requested: bool) -> None:
    """Print the package version and exit when `--version` is passed."""
    if requested:
        typer.echo(f"pachinko-client {pachinko_client.__version__}")
        raise typer.Exit


@app.callback()
def main(
    *,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Print the version and exit.",
            is_eager=True,
            callback=lambda value: _print_version(requested=value),
        ),
    ] = False,
) -> None:
    """Pure-Python client CLI for the pachinko work queue."""
    del version


@app.command("version")
def version_command() -> None:
    """Print the version."""
    typer.echo(f"pachinko-client {pachinko_client.__version__}")
