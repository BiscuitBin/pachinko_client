# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Command-line interface for pachinko-client."""

import io
import json
import os
import sys
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Annotated, BinaryIO, NoReturn

import anyio
import typer

from pachinko_client import (
    BadRequestError,
    BatchPublishOutcome,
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
    PublishRecord,
    PullTimeoutError,
    RecordNotHeldError,
    RefusalError,
    RequestTimeoutError,
    TooManyRowsError,
    TransportError,
    TransportTimeoutError,
    __version__,
    decode_payload,
    encode_payload,
)

app = typer.Typer(name="pachinko-client", no_args_is_help=True, add_completion=False)


class _DataOutcome(Enum):
    """Non-error CLI data outcomes mapped alongside error classes in `ERROR_EXIT_CODES`."""

    OK = "ok"
    NOT_READY = "not_ready"
    NO_POCKET = "no_pocket"
    NO_LEASE = "no_lease"
    BATCH_EQUAL_RANK = "batch_equal_rank"


_INTERNAL_ERROR_EXIT_CODE: int = 1

ERROR_EXIT_CODES: dict[type[PachinkoError] | _DataOutcome, int] = {
    _DataOutcome.OK: 0,
    InvalidArgumentError: 2,
    _DataOutcome.NOT_READY: 3,
    _DataOutcome.NO_POCKET: 4,
    _DataOutcome.NO_LEASE: 5,
    _DataOutcome.BATCH_EQUAL_RANK: 6,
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


_BATCH_ROW_KEYS: frozenset[str] = frozenset({"pocket_key", "record_key", "rank", "payload"})


class _DuplicateJsonKeyError(Exception):
    """Internal signal raised when a JSON object repeats a key."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


class _NonStandardJsonConstantError(Exception):
    """Internal signal raised on `NaN`, `Infinity`, or `-Infinity` in JSON input."""

    def __init__(self, constant: str) -> None:
        super().__init__(constant)
        self.constant = constant


def _reject_batch_json_constant(constant: str) -> NoReturn:
    """Reject non-standard JSON constants (`NaN`, `Infinity`, `-Infinity`)."""
    raise _NonStandardJsonConstantError(constant)


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build a JSON object dict, rejecting any repeated key."""
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise _DuplicateJsonKeyError(key)
        obj[key] = value
    return obj


def _parse_batch_json_object(line: str, *, line_no: int) -> dict[str, object]:
    """Parse one non-blank NDJSON line as a strict JSON object with no repeated keys."""
    try:
        parsed: object = json.loads(
            line,
            parse_constant=_reject_batch_json_constant,
            object_pairs_hook=_reject_duplicate_json_keys,
        )
    except _DuplicateJsonKeyError as exc:
        msg = f"Line {line_no}: duplicate JSON key {exc.key!r}."
        raise InvalidArgumentError(msg) from exc
    except _NonStandardJsonConstantError as exc:
        msg = f"Line {line_no}: non-standard JSON constant {exc.constant!r} is not allowed."
        raise InvalidArgumentError(msg) from exc
    except RecursionError as exc:
        msg = f"Line {line_no}: JSON nesting is too deep."
        raise InvalidArgumentError(msg) from exc
    except ValueError as exc:
        msg = f"Line {line_no}: invalid JSON."
        raise InvalidArgumentError(msg) from exc
    if not isinstance(parsed, dict):
        msg = f"Line {line_no}: expected a JSON object."
        raise InvalidArgumentError(msg)
    return parsed


def _build_batch_record(parsed: dict[str, object], *, line_no: int) -> PublishRecord:
    """Validate exact batch row fields, decode canonical base64, and build `PublishRecord`."""
    missing = sorted(_BATCH_ROW_KEYS - parsed.keys())
    if missing:
        msg = f"Line {line_no}: missing required field(s): {', '.join(missing)}."
        raise InvalidArgumentError(msg)
    extra = sorted(parsed.keys() - _BATCH_ROW_KEYS)
    if extra:
        msg = f"Line {line_no}: unknown field(s): {', '.join(extra)}."
        raise InvalidArgumentError(msg)

    pocket_key = parsed["pocket_key"]
    if not isinstance(pocket_key, str):
        msg = f"Line {line_no}: pocket_key must be a str."
        raise InvalidArgumentError(msg)
    record_key = parsed["record_key"]
    if not isinstance(record_key, str):
        msg = f"Line {line_no}: record_key must be a str."
        raise InvalidArgumentError(msg)
    rank = parsed["rank"]
    if isinstance(rank, bool) or not isinstance(rank, int):
        msg = f"Line {line_no}: rank must be an int, not bool or another type."
        raise InvalidArgumentError(msg)
    raw_payload = parsed["payload"]
    if not isinstance(raw_payload, str):
        msg = f"Line {line_no}: payload must be a str."
        raise InvalidArgumentError(msg)

    try:
        payload = decode_payload(raw_payload)
        return PublishRecord(
            pocket_key=pocket_key,
            record_key=record_key,
            rank=rank,
            payload=payload,
        )
    except InvalidArgumentError as exc:
        msg = f"Line {line_no}: {exc}"
        raise InvalidArgumentError(msg) from exc


def _parse_batch_records(raw_bytes: bytes) -> list[PublishRecord]:
    """Split raw NDJSON bytes on LF, decode strict UTF-8 in order, and buffer `PublishRecord`s."""
    records: list[PublishRecord] = []
    for line_no, raw_line in enumerate(raw_bytes.split(b"\n"), start=1):
        try:
            line = raw_line.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            msg = f"Line {line_no}: input is not valid UTF-8."
            raise InvalidArgumentError(msg) from exc
        if line.strip(" \t\r") == "":
            continue
        parsed = _parse_batch_json_object(line, line_no=line_no)
        records.append(_build_batch_record(parsed, line_no=line_no))
    if not records:
        msg = "Batch input contains no records."
        raise InvalidArgumentError(msg)
    return records


def _read_binary_stream(stream: BinaryIO, *, source: str, label: str = "payload") -> bytes:
    """Read a binary stream to end of file, refusing a non-blocking descriptor.

    On a non-blocking stream `stream.read()` stops at the first gap, so a cut input would be
    published as if it were whole.
    """
    with suppress(io.UnsupportedOperation):
        if sys.platform != "win32" and not os.get_blocking(stream.fileno()):
            if source == "-":
                msg = f"Cannot read {label} from '-': stdin is non-blocking; pass a file instead."
            else:
                msg = f"Cannot read {label} from {source!r}: input is non-blocking."
            raise InvalidArgumentError(msg)
    return stream.read()


def _read_payload_bytes(payload_file: str, *, label: str = "payload") -> bytes:
    """Read raw input bytes from `payload_file`, or binary stdin when `payload_file == '-'`."""
    stdin = sys.stdin if payload_file == "-" else None
    if payload_file == "-" and stdin is None:
        msg = f"Cannot read {label} from '-': stdin is closed."
        raise InvalidArgumentError(msg)
    try:
        if stdin is not None:
            return _read_binary_stream(stdin.buffer, source="-", label=label)
        with Path(payload_file).open("rb") as handle:
            return _read_binary_stream(handle, source=payload_file, label=label)
    except (OSError, ValueError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        msg = f"Cannot read {label} from {payload_file!r}: {reason}"
        raise InvalidArgumentError(msg) from exc


@app.command("publish")
def publish_command(
    ctx: typer.Context,
    pocket_key: Annotated[
        str,
        typer.Argument(metavar="POCKET_KEY", help="Pocket key to publish into."),
    ],
    record_key: Annotated[
        str,
        typer.Argument(metavar="RECORD_KEY", help="Record key within the pocket."),
    ],
    *,
    rank: Annotated[
        int,
        typer.Option("--rank", metavar="INT", help="Signed 64-bit integer rank."),
    ],
    payload_file: Annotated[
        str,
        typer.Option(
            "--payload-file",
            metavar="PATH",
            help=(
                "File path to read raw payload bytes from, or '-' for binary stdin. "
                "For large payloads on slow links, pass the root --timeout option before the "
                "command (e.g. `pachinko-client --timeout 60 publish ...`): it sets every HTTP "
                "phase, including the whole-upload write timeout, and a value below 35 s also "
                "lowers the 35 s read timeout sitting above the service's default 30 s request "
                "timeout."
            ),
        ),
    ] = "-",
) -> None:
    """Publish one record to a pocket.

    The default write timeout (10 s) covers the whole JSON upload, not an idle stall. For large
    payloads on slow links, pass the root `--timeout` option before the command (for example
    `pachinko-client --timeout 60 publish ...`); it sets every HTTP phase, and a value below 35 s
    also lowers the 35 s read timeout sitting above the service's default 30 s request timeout.
    """
    _require_cli_options(ctx)
    try:
        payload = _read_payload_bytes(payload_file)
    except InvalidArgumentError as exc:
        _write_json_stderr(_format_error_payload(exc))
        raise typer.Exit(code=ERROR_EXIT_CODES[InvalidArgumentError]) from exc

    async def _op(client: PachinkoClient) -> tuple[dict[str, object], _DataOutcome]:
        outcome = await client.publish(pocket_key, record_key, rank, payload)
        return {"outcome": outcome.value}, _DataOutcome.OK

    _run_client_command(ctx, _op)


@app.command("publish-batch")
def publish_batch_command(
    ctx: typer.Context,
    *,
    input_path: Annotated[
        str,
        typer.Option(
            "--input",
            metavar="PATH",
            help=(
                "File path to read JSON Lines (NDJSON) records from, or '-' for binary stdin. "
                "For large batches on slow links, pass the root --timeout option before the "
                "command (e.g. `pachinko-client --timeout 60 publish-batch ...`): it sets every "
                "HTTP phase, including the whole-upload write timeout, and a value below 35 s "
                "also lowers the 35 s read timeout sitting above the service's default 30 s "
                "request timeout."
            ),
        ),
    ] = "-",
) -> None:
    """Publish many records from JSON Lines input.

    The default write timeout (10 s) covers the whole JSON upload, not an idle stall, and batch
    bodies are the largest requests the client sends. For large batches on slow links, pass the
    root `--timeout` option before the command (for example `pachinko-client --timeout 60
    publish-batch ...`); it sets every HTTP phase, and a value below 35 s also lowers the 35 s
    read timeout sitting above the service's default 30 s request timeout.
    """
    _require_cli_options(ctx)
    try:
        raw_bytes = _read_payload_bytes(input_path, label="batch input")
        records = _parse_batch_records(raw_bytes)
    except InvalidArgumentError as exc:
        _write_json_stderr(_format_error_payload(exc))
        raise typer.Exit(code=ERROR_EXIT_CODES[InvalidArgumentError]) from exc

    async def _op(client: PachinkoClient) -> tuple[dict[str, object], _DataOutcome]:
        result = await client.publish_batch(records)
        outcome = (
            _DataOutcome.BATCH_EQUAL_RANK
            if BatchPublishOutcome.EQUAL_RANK in result.outcomes
            else _DataOutcome.OK
        )
        return {"outcomes": [row_outcome.value for row_outcome in result.outcomes]}, outcome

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
        result = await client.acquire_lease(consumer_id, limit)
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


@app.command("ack")
def ack_command(
    ctx: typer.Context,
    lease_id: Annotated[
        str,
        typer.Argument(metavar="LEASE_ID", help="Active lease identifier."),
    ],
    consumer_id: Annotated[
        str,
        typer.Argument(metavar="CONSUMER_ID", help="Consumer identifier."),
    ],
    record_key: Annotated[
        str,
        typer.Argument(metavar="RECORD_KEY", help="Held record key (may be empty)."),
    ],
) -> None:
    """Ack a held record.

    If a value starts with `-`, put `--` first: `ack -- LEASE_ID CONSUMER_ID RECORD_KEY`.

    Without `--`, it can be read as an option, and then nothing is sent.
    """

    async def _op(client: PachinkoClient) -> tuple[dict[str, object], _DataOutcome]:
        result = await client.ack(lease_id, consumer_id, record_key)
        return {"expires_at": result.expires_at}, _DataOutcome.OK

    _run_client_command(ctx, _op)


@app.command("nack")
def nack_command(
    ctx: typer.Context,
    lease_id: Annotated[
        str,
        typer.Argument(metavar="LEASE_ID", help="Active lease identifier."),
    ],
    consumer_id: Annotated[
        str,
        typer.Argument(metavar="CONSUMER_ID", help="Consumer identifier."),
    ],
    record_key: Annotated[
        str,
        typer.Argument(metavar="RECORD_KEY", help="Held record key (may be empty)."),
    ],
) -> None:
    """Nack a held record.

    If a value starts with `-`, put `--` first: `nack -- LEASE_ID CONSUMER_ID RECORD_KEY`.

    Without `--`, it can be read as an option, and then nothing is sent.
    """

    async def _op(client: PachinkoClient) -> tuple[dict[str, object], _DataOutcome]:
        result = await client.nack(lease_id, consumer_id, record_key)
        return {"expires_at": result.expires_at}, _DataOutcome.OK

    _run_client_command(ctx, _op)


@app.command("renew")
def renew_command(
    ctx: typer.Context,
    lease_id: Annotated[
        str,
        typer.Argument(metavar="LEASE_ID", help="Active lease identifier (UUID)."),
    ],
    consumer_id: Annotated[
        str,
        typer.Argument(metavar="CONSUMER_ID", help="Consumer identifier."),
    ],
) -> None:
    """Extend a consumer's active lease."""

    async def _op(client: PachinkoClient) -> tuple[dict[str, object], _DataOutcome]:
        result = await client.renew(lease_id, consumer_id)
        return {"expires_at": result.expires_at}, _DataOutcome.OK

    _run_client_command(ctx, _op)


@app.command("release")
def release_command(
    ctx: typer.Context,
    lease_id: Annotated[
        str,
        typer.Argument(metavar="LEASE_ID", help="Active lease identifier (UUID)."),
    ],
    consumer_id: Annotated[
        str,
        typer.Argument(metavar="CONSUMER_ID", help="Consumer identifier."),
    ],
) -> None:
    """Release a consumer's active lease and reconcile its held records."""

    async def _op(client: PachinkoClient) -> tuple[dict[str, object], _DataOutcome]:
        result = await client.release(lease_id, consumer_id)
        return (
            {"pocket": result.pocket.value, "lease_id": result.lease_id.value},
            _DataOutcome.OK,
        )

    _run_client_command(ctx, _op)
