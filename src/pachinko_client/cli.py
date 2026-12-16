# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Command-line interface for pachinko-client."""

import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Annotated

import anyio
import typer

from pachinko_client import (
    BadRequestError,
    BodyTooLargeError,
    EqualRankError,
    InvalidArgumentError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    MarkConflictError,
    NoPocket,
    NotReadyError,
    PachinkoClient,
    PachinkoError,
    PayloadTooLargeError,
    ProtocolError,
    PullTimeoutError,
    RecordNotHeldError,
    RefusalError,
    RequestTimeoutError,
    TooManyRowsError,
    TransportError,
    TransportTimeoutError,
    __version__,
    encode_payload,
)

app = typer.Typer(name="pachinko-client", no_args_is_help=True, add_completion=False)


class _DataOutcome(Enum):
    """Non-error CLI data outcomes mapped alongside error classes in `ERROR_EXIT_CODES`."""

    OK = "ok"
    NOT_READY = "not_ready"
    NO_POCKET = "no_pocket"
    NO_LEASE = "no_lease"


_INTERNAL_ERROR_EXIT_CODE: int = 1

ERROR_EXIT_CODES: dict[type[PachinkoError] | _DataOutcome, int] = {
    _DataOutcome.OK: 0,
    InvalidArgumentError: 2,
    _DataOutcome.NOT_READY: 3,
    _DataOutcome.NO_POCKET: 4,
    _DataOutcome.NO_LEASE: 5,
    TransportError: 10,
    TransportTimeoutError: 11,
    ProtocolError: 12,
    BadRequestError: 20,
    EqualRankError: 21,
    LeaseNotActiveError: 22,
    LeaseNotYoursError: 23,
    RecordNotHeldError: 24,
    MarkConflictError: 25,
    TooManyRowsError: 26,
    PayloadTooLargeError: 27,
    BodyTooLargeError: 28,
    NotReadyError: 29,
    RequestTimeoutError: 30,
    PullTimeoutError: 31,
}


@dataclass(frozen=True, slots=True)
class _CliOptions:
    """Raw shared root CLI options stored on `ctx.obj`."""

    base_url: str | None
    timeout: float | None
    trust_env: bool


@dataclass(frozen=True, slots=True)
class _ValidatedCliOptions:
    """Shared root CLI options after requiring a non-empty base URL."""

    base_url: str
    timeout: float | None
    trust_env: bool


def _dump_json_line_bytes(payload: Mapping[str, object]) -> bytes:
    """Serialize `payload` to one valid UTF-8 JSON line as raw `bytes`."""
    rendered = json.dumps(payload, ensure_ascii=False)
    try:
        return rendered.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        return json.dumps(payload, ensure_ascii=True).encode("utf-8", errors="strict")


def _write_json_stdout(payload: Mapping[str, object]) -> None:
    """Write a single valid UTF-8 JSON object line to stdout."""
    typer.echo(_dump_json_line_bytes(payload))


def _write_json_stderr(payload: Mapping[str, object]) -> None:
    """Write a single valid UTF-8 JSON object line to stderr."""
    typer.echo(_dump_json_line_bytes(payload), err=True)


def _format_error_payload(exc: Exception) -> dict[str, object]:
    """Format a `PachinkoError` or unexpected exception into its documented stderr JSON schema."""
    if isinstance(exc, RefusalError):
        payload: dict[str, object] = {
            "error": exc.code,
            "status_code": exc.status_code,
            "message": exc.message,
        }
        if isinstance(exc, PullTimeoutError):
            payload["consumer_id"] = exc.consumer_id
        return payload
    if isinstance(exc, ProtocolError):
        return {
            "error": "protocol_error",
            "status_code": exc.status_code,
            "message": str(exc),
        }
    if isinstance(exc, TransportTimeoutError):
        return {"error": "transport_timeout", "message": str(exc)}
    if isinstance(exc, TransportError):
        return {"error": "transport_error", "message": str(exc)}
    if isinstance(exc, InvalidArgumentError):
        return {"error": "invalid_argument", "message": str(exc)}
    return {"error": "internal_error", "message": str(exc)}


def _require_cli_options(ctx: typer.Context) -> _ValidatedCliOptions:
    """Require a non-empty base URL from root options or exit with `invalid_argument`."""
    options = ctx.obj
    if not isinstance(options, _CliOptions) or not options.base_url:
        _write_json_stderr(
            {
                "error": "invalid_argument",
                "message": "Missing required --base-url option or PACHINKO_BASE_URL.",
            }
        )
        raise typer.Exit(code=ERROR_EXIT_CODES[InvalidArgumentError])
    return _ValidatedCliOptions(
        base_url=options.base_url,
        timeout=options.timeout,
        trust_env=options.trust_env,
    )


def _build_client(options: _ValidatedCliOptions) -> PachinkoClient:
    """Construct `PachinkoClient`, omitting `timeout` when `--timeout` was not given."""
    if options.timeout is None:
        return PachinkoClient(options.base_url, trust_env=options.trust_env)
    return PachinkoClient(
        options.base_url,
        timeout=options.timeout,
        trust_env=options.trust_env,
    )


def _run_client_command(
    ctx: typer.Context,
    operation: Callable[[PachinkoClient], Awaitable[tuple[dict[str, object], _DataOutcome]]],
) -> None:
    """Execute one async client command through the CLI's single `anyio.run` call site."""
    options = _require_cli_options(ctx)

    async def _runner() -> tuple[dict[str, object], _DataOutcome]:
        async with _build_client(options) as client:
            return await operation(client)

    try:
        payload, outcome = anyio.run(_runner)
    except typer.Exit:
        raise
    except PachinkoError as exc:
        _write_json_stderr(_format_error_payload(exc))
        exit_code = ERROR_EXIT_CODES.get(type(exc), _INTERNAL_ERROR_EXIT_CODE)
        raise typer.Exit(code=exit_code) from exc
    except Exception as exc:
        _write_json_stderr(_format_error_payload(exc))
        raise typer.Exit(code=_INTERNAL_ERROR_EXIT_CODE) from exc

    _write_json_stdout(payload)
    raise typer.Exit(code=ERROR_EXIT_CODES[outcome])


def _print_version(*, requested: bool) -> None:
    """Print the package version and exit when `--version` is passed."""
    if requested:
        typer.echo(f"pachinko-client {__version__}")
        raise typer.Exit(code=ERROR_EXIT_CODES[_DataOutcome.OK])


@app.callback()
def main(
    ctx: typer.Context,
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
    base_url: Annotated[
        str | None,
        typer.Option(
            "--base-url",
            envvar="PACHINKO_BASE_URL",
            help="Base URL of the pachinko service (or set PACHINKO_BASE_URL).",
        ),
    ] = None,
    timeout: Annotated[
        float | None,
        typer.Option(
            "--timeout",
            help="Uniform timeout in seconds for all HTTP phases.",
        ),
    ] = None,
    trust_env: Annotated[
        bool,
        typer.Option(
            "--trust-env/--no-trust-env",
            help="Respect HTTP(S)_PROXY and related environment variables.",
        ),
    ] = False,
) -> None:
    """Pure-Python client CLI for the pachinko work queue."""
    del version
    ctx.obj = _CliOptions(base_url=base_url, timeout=timeout, trust_env=trust_env)


@app.command("version")
def version_command() -> None:
    """Print the version."""
    typer.echo(f"pachinko-client {__version__}")


@app.command("healthz")
def healthz_command(ctx: typer.Context) -> None:
    """Check whether the pachinko service process is alive."""

    async def _op(client: PachinkoClient) -> tuple[dict[str, object], _DataOutcome]:
        status = await client.healthz()
        return {"ok": status.ok}, _DataOutcome.OK

    _run_client_command(ctx, _op)


@app.command("readyz")
def readyz_command(ctx: typer.Context) -> None:
    """Check whether the pachinko service is ready to serve requests."""

    async def _op(client: PachinkoClient) -> tuple[dict[str, object], _DataOutcome]:
        status = await client.readyz()
        if status.ready:
            return {"ready": True}, _DataOutcome.OK
        return {"ready": False, "message": status.message}, _DataOutcome.NOT_READY

    _run_client_command(ctx, _op)


@app.command("pull")
def pull_command(
    ctx: typer.Context,
    consumer_id: Annotated[
        str,
        typer.Argument(metavar="CONSUMER_ID", help="Consumer identifier."),
    ],
    *,
    limit: Annotated[
        int,
        typer.Option("--limit", metavar="INT", help="Maximum number of records to pull."),
    ] = 1,
) -> None:
    """Pull a batch of records for a consumer."""

    async def _op(client: PachinkoClient) -> tuple[dict[str, object], _DataOutcome]:
        result = await client.pull(consumer_id, limit)
        if isinstance(result, NoPocket):
            return {"outcome": "no_pocket"}, _DataOutcome.NO_POCKET
        return (
            {
                "outcome": "batch",
                "lease_id": result.lease_id.value,
                "pocket_key": result.pocket_key,
                "expires_at": result.expires_at,
                "records": [
                    {
                        "record_key": record.record_key,
                        "rank": record.rank,
                        "payload": encode_payload(record.payload),
                    }
                    for record in result.records
                ],
            },
            _DataOutcome.OK,
        )

    _run_client_command(ctx, _op)


@app.command("lease")
def lease_command(
    ctx: typer.Context,
    consumer_id: Annotated[
        str,
        typer.Argument(metavar="CONSUMER_ID", help="Consumer identifier."),
    ],
) -> None:
    """Read a consumer's active lease without extending it."""

    async def _op(client: PachinkoClient) -> tuple[dict[str, object], _DataOutcome]:
        lease = await client.get_lease(consumer_id)
        if lease is None:
            return {"lease": None}, _DataOutcome.NO_LEASE
        return (
            {
                "lease": {
                    "lease_id": lease.lease_id.value,
                    "pocket_key": lease.pocket_key,
                    "expires_at": lease.expires_at,
                    "records": [
                        {
                            "record_key": record.record_key,
                            "rank": record.rank,
                            "payload": encode_payload(record.payload),
                            "mark": record.mark.value,
                        }
                        for record in lease.records
                    ],
                }
            },
            _DataOutcome.OK,
        )

    _run_client_command(ctx, _op)
