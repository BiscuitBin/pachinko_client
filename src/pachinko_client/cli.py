# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""The `pachinko-client` command: one subcommand for each service route."""

import io
import json
import os
import re
import sys
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Annotated, BinaryIO, NoReturn, TypeAlias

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
    NothingClaimed,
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

# What a command prints, and the code it exits with.
Answer: TypeAlias = tuple[dict[str, object], int]

OK, NOT_READY, NO_POCKET, NO_LEASE, BATCH_EQUAL_RANK, NOTHING_CLAIMED = 0, 3, 4, 5, 6, 7
INTERNAL_ERROR = 1
ERROR_EXIT_CODES: dict[type[PachinkoError], int] = {
    InvalidArgumentError: 2,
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
# Refusals go by their own code.
ERROR_NAMES: dict[type[PachinkoError], str] = {
    InvalidArgumentError: "invalid_argument",
    TransportError: "transport_error",
    TransportTimeoutError: "transport_timeout",
    ProtocolError: "protocol_error",
}

ConsumerId = Annotated[str, typer.Argument(metavar="CONSUMER_ID", help="Consumer id.")]
LeaseIdText = Annotated[str, typer.Argument(metavar="LEASE_ID", help="Id of an active lease.")]
PocketKey = Annotated[str, typer.Argument(metavar="POCKET_KEY", help="Pocket key.")]
RecordKey = Annotated[str, typer.Argument(metavar="RECORD_KEY", help="Record key in the pocket.")]


# ----------------------------------------------------------------- running ---


def _run(ctx: typer.Context, ask: Callable[[PachinkoClient], Awaitable[Answer]]) -> NoReturn:
    """Open the client, `ask` it one thing, print the answer and exit."""

    async def main() -> Answer:
        async with ctx.obj() as client:
            return await ask(client)

    with _reported_errors():
        answer, exit_code = anyio.run(main)
        _print(answer)
    raise typer.Exit(exit_code)


@contextmanager
def _reported_errors() -> Iterator[None]:
    """Print any error as JSON on standard error, and exit with its code."""
    try:
        yield
    except Exception as exc:
        error, exit_code = _describe(exc)
        _print(error, err=True)
        raise typer.Exit(exit_code) from exc


def _connect(base_url: str | None, timeout: float | None, *, trust_env: bool) -> PachinkoClient:
    if not base_url:
        msg = "Missing --base-url option or PACHINKO_BASE_URL."
        raise InvalidArgumentError(msg)
    if timeout is None:
        return PachinkoClient(base_url, trust_env=trust_env)
    return PachinkoClient(base_url, timeout=timeout, trust_env=trust_env)


def _describe(exc: Exception) -> Answer:
    """Return the JSON object and the exit code that report an error."""
    if not isinstance(exc, PachinkoError) or type(exc) not in ERROR_EXIT_CODES:
        return {"error": "internal_error", "message": str(exc)}, INTERNAL_ERROR
    name = exc.code if isinstance(exc, RefusalError) else ERROR_NAMES[type(exc)]
    error: dict[str, object] = {"error": name}
    if isinstance(exc, (RefusalError, ProtocolError)):
        error["status_code"] = exc.status_code
    error["message"] = exc.message if isinstance(exc, RefusalError) else exc.detail
    if isinstance(exc, PullTimeoutError):
        error["consumer_id"] = exc.consumer_id
    return error, ERROR_EXIT_CODES[type(exc)]


def _print(answer: dict[str, object], *, err: bool = False) -> None:
    """Print one line of UTF-8 JSON; a lone surrogate is written as its JSON escape."""
    line = json.dumps(answer, ensure_ascii=False, default=encode_payload)
    try:
        typer.echo(line.encode(errors="backslashreplace"), err=err)
    except OSError:
        # What could not be written is still buffered, and Python would fail on it again at exit.
        with suppress(OSError, ValueError):  # An in-memory stream has no descriptor.
            os.dup2(os.open(os.devnull, os.O_WRONLY), (sys.stderr if err else sys.stdout).fileno())
        raise


# ------------------------------------------------------------------- input ---


def _integer(given: str | int) -> int:
    """Read a plain decimal integer; Typer's own `int` also takes `1.0` and `1_000`."""
    text = str(given)  # An option's default comes through here too, as the `int` it is.
    if not re.fullmatch(r"[+-]?[0-9]+", text):
        msg = f"{text!r} is not a valid integer."
        raise typer.BadParameter(msg)
    return int(text)


def _read(path: str) -> bytes:
    """Read a whole file, or standard input for `-`."""
    try:
        if path == "-":
            return _drain(sys.stdin.buffer if sys.stdin else None)
        with Path(path).open("rb") as stream:
            return _drain(stream)
    except (OSError, ValueError) as exc:
        msg = f"Cannot read {path!r}: {getattr(exc, 'strerror', None) or exc}"
        raise InvalidArgumentError(msg) from exc


def _drain(stream: BinaryIO | None) -> bytes:
    if stream is None:
        msg = "standard input is closed"
        raise ValueError(msg)
    # A read from a non-blocking stream stops at the first gap and would send a cut payload.
    with suppress(io.UnsupportedOperation):  # An in-memory stream has no descriptor.
        if sys.platform != "win32" and not os.get_blocking(stream.fileno()):
            msg = "the stream is non-blocking"
            raise ValueError(msg)
    return stream.read()


def _parse_batch(raw: bytes) -> list[PublishRecord]:
    """Parse JSON Lines, naming the first bad line."""
    records: list[PublishRecord] = []
    for number, line in enumerate(raw.split(b"\n"), start=1):
        if not line.strip(b" \t\r"):
            continue
        try:
            records.append(_parse_row(line))
        except InvalidArgumentError as exc:
            msg = f"Line {number}: {exc}"
            raise InvalidArgumentError(msg) from exc
    if not records:
        msg = "The batch input has no records."
        raise InvalidArgumentError(msg)
    return records


def _parse_row(line: bytes) -> PublishRecord:
    try:
        row = json.loads(
            line.decode(), object_pairs_hook=_unique_keys, parse_constant=_refuse_constant
        )
    except UnicodeDecodeError as exc:
        msg = "not valid UTF-8."
        raise InvalidArgumentError(msg) from exc
    except (ValueError, RecursionError) as exc:
        msg = "not valid JSON."
        raise InvalidArgumentError(msg) from exc
    if not isinstance(row, dict):
        msg = "expected a JSON object."
        raise InvalidArgumentError(msg)
    if row.keys() != {"pocket_key", "record_key", "rank", "payload"}:
        msg = "expected exactly pocket_key, record_key, rank and payload."
        raise InvalidArgumentError(msg)
    return PublishRecord(**{**row, "payload": decode_payload(row["payload"])})


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    unique: dict[str, object] = {}
    for key, value in pairs:
        if key in unique:
            msg = f"repeated key {key!r}."
            raise InvalidArgumentError(msg)
        unique[key] = value
    return unique


def _refuse_constant(constant: str) -> NoReturn:
    msg = f"{constant} is not JSON."
    raise InvalidArgumentError(msg)


# ---------------------------------------------------------------- commands ---


def _print_version(*, requested: bool = True) -> None:
    if requested:
        typer.echo(f"pachinko-client {__version__}")
        raise typer.Exit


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
        typer.Option(envvar="PACHINKO_BASE_URL", help="Base URL of the pachinko service."),
    ] = None,
    timeout: Annotated[
        float | None,
        typer.Option(
            help="Seconds allowed for each phase of a request, a whole upload included."
            " By default 35 to read, 10 to write, and 5 to connect."
        ),
    ] = None,
    trust_env: Annotated[
        bool,
        typer.Option(
            "--trust-env/--no-trust-env",
            help="Honour proxy and certificate environment variables.",
        ),
    ] = False,
) -> None:
    """Pure-Python client CLI for the pachinko work queue."""
    del version
    ctx.obj = partial(_connect, base_url, timeout, trust_env=trust_env)


@app.command("version")
def version_command() -> None:
    """Print the version."""
    _print_version()


@app.command()
def healthz(ctx: typer.Context) -> None:
    """Check that the service process is alive."""

    async def ask(client: PachinkoClient) -> Answer:
        return {"ok": (await client.healthz()).ok}, OK

    _run(ctx, ask)


@app.command()
def readyz(ctx: typer.Context) -> None:
    """Ask whether the service takes requests. Exits 3 if it does not."""

    async def ask(client: PachinkoClient) -> Answer:
        status = await client.readyz()
        if status.ready:
            return {"ready": True}, OK
        return {"ready": False, "message": status.message}, NOT_READY

    _run(ctx, ask)


@app.command()
def publish(
    ctx: typer.Context,
    pocket_key: PocketKey,
    record_key: RecordKey,
    *,
    rank: Annotated[int, typer.Option(metavar="INT", help="Signed 64-bit rank.", parser=_integer)],
    payload_file: Annotated[
        str, typer.Option(metavar="PATH", help="File holding the payload, or - for stdin.")
    ] = "-",
) -> None:
    """Publish one record.

    For a large payload on a slow link, raise the time allowed for the upload before the command:
    `pachinko-client --timeout 60 publish ...`.
    """
    # The input is read outside the event loop, which would hold back Ctrl-C, and only once the
    # client's settings are known to be good.
    with _reported_errors():
        ctx.obj()
        payload = _read(payload_file)

    async def ask(client: PachinkoClient) -> Answer:
        return {"outcome": await client.publish(pocket_key, record_key, rank, payload)}, OK

    _run(ctx, ask)


@app.command()
def publish_batch(
    ctx: typer.Context,
    *,
    input_path: Annotated[
        str,
        typer.Option("--input", metavar="PATH", help="JSON Lines file, or - for stdin."),
    ] = "-",
) -> None:
    """Publish many records. Exits 6 if any row has an equal rank.

    Each line is an object with exactly `pocket_key`, `record_key`, `rank` and `payload` (base64).
    For a large batch on a slow link, raise the time allowed for the upload before the command:
    `pachinko-client --timeout 60 publish-batch ...`.
    """
    with _reported_errors():
        ctx.obj()
        records = _parse_batch(_read(input_path))

    async def ask(client: PachinkoClient) -> Answer:
        outcomes = (await client.publish_batch(records)).outcomes
        equal_rank = BatchPublishOutcome.EQUAL_RANK in outcomes
        return {"outcomes": outcomes}, BATCH_EQUAL_RANK if equal_rank else OK

    _run(ctx, ask)


@app.command()
def pull(
    ctx: typer.Context,
    consumer_id: ConsumerId,
    *,
    limit: Annotated[
        int, typer.Option(metavar="INT", help="Most records to take.", parser=_integer)
    ] = 1,
) -> None:
    """Take records under the consumer's lease.

    Exits 4 if no pocket is queued, and 7 if `--limit 0` found no lease to extend. After a timeout
    or a transport or protocol error, run `lease` before pulling again: the pull may have worked.
    """

    async def ask(client: PachinkoClient) -> Answer:
        result = await client.acquire_lease(consumer_id, limit)
        if isinstance(result, NoPocket):
            return {"outcome": "no_pocket"}, NO_POCKET
        if isinstance(result, NothingClaimed):
            return {"outcome": "nothing_claimed"}, NOTHING_CLAIMED
        return {
            "outcome": "batch",
            "lease_id": result.lease_id.value,
            "pocket_key": result.pocket_key,
            "expires_at": result.expires_at,
            "records": [asdict(record) for record in result.records],
        }, OK

    _run(ctx, ask)


@app.command()
def lease(ctx: typer.Context, consumer_id: ConsumerId) -> None:
    """Read the consumer's active lease, without extending it. Exits 5 if it has none."""

    async def ask(client: PachinkoClient) -> Answer:
        held = await client.get_lease(consumer_id)
        if held is None:
            return {"lease": None}, NO_LEASE
        return {
            "lease": {
                "lease_id": held.lease_id.value,
                "pocket_key": held.pocket_key,
                "expires_at": held.expires_at,
                "records": [asdict(record) for record in held.records],
            }
        }, OK

    _run(ctx, ask)


@app.command()
def ack(
    ctx: typer.Context,
    lease_id: LeaseIdText,
    consumer_id: ConsumerId,
    pocket_key: PocketKey,
    record_key: RecordKey,
) -> None:
    """Mark a held record as done.

    Put `--` before the arguments if one of them starts with `-`.
    """

    async def ask(client: PachinkoClient) -> Answer:
        return asdict(await client.ack(lease_id, consumer_id, pocket_key, record_key)), OK

    _run(ctx, ask)


@app.command()
def nack(
    ctx: typer.Context,
    lease_id: LeaseIdText,
    consumer_id: ConsumerId,
    pocket_key: PocketKey,
    record_key: RecordKey,
) -> None:
    """Mark a held record as not done.

    Put `--` before the arguments if one of them starts with `-`.
    """

    async def ask(client: PachinkoClient) -> Answer:
        return asdict(await client.nack(lease_id, consumer_id, pocket_key, record_key)), OK

    _run(ctx, ask)


@app.command()
def renew(ctx: typer.Context, lease_id: LeaseIdText, consumer_id: ConsumerId) -> None:
    """Extend a lease."""

    async def ask(client: PachinkoClient) -> Answer:
        return asdict(await client.renew(lease_id, consumer_id)), OK

    _run(ctx, ask)


@app.command()
def release(ctx: typer.Context, lease_id: LeaseIdText, consumer_id: ConsumerId) -> None:
    """End a lease and settle what it held."""

    async def ask(client: PachinkoClient) -> Answer:
        result = await client.release(lease_id, consumer_id)
        return {"pocket": result.pocket, "lease_id": result.lease_id.value}, OK

    _run(ctx, ask)
