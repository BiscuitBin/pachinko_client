# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Async HTTP client lifecycle, transport error mapping, and route methods."""

import socket
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from enum import Enum, StrEnum
from http import HTTPStatus
from types import TracebackType
from typing import Literal, Protocol, Self
from weakref import WeakKeyDictionary

import anyio
import anyio.lowlevel
import httpx2
from anyio.abc import TaskGroup

from pachinko_client._codecs import (
    JsonObjectReader,
    LeaseId,
    coerce_lease_id,
    encode_path_segment,
    encode_payload,
    parse_json_object,
    validate_identifier,
    validate_pull_limit,
    validate_rank,
)
from pachinko_client._errors import (
    ClientClosedError,
    InvalidArgumentError,
    PachinkoError,
    ProtocolError,
    RefusalError,
    TransportError,
    TransportTimeoutError,
    truncate_body_excerpt,
)
from pachinko_client._hold_lease import (
    DEFAULT_HOLD_TIMING,
    DEFAULT_LEASE_HOLD_POLICY,
    HeldLease,
    HoldLeaseBindings,
    HoldLeaseRequest,
    HoldTiming,
    LeaseHoldPolicy,
    build_pull_lease_lost,
    create_hold_lease_context,
)
from pachinko_client._refusals import decode_refusal
from pachinko_client._types import (
    DEFAULT_TIMEOUT,
    Batch,
    BatchPublishOutcome,
    BatchPublishResult,
    ClientTimeout,
    HealthStatus,
    HeldRecord,
    Lease,
    LeaseOperations,
    Mark,
    MarkResult,
    NoPocket,
    PocketFate,
    PublishOutcome,
    PublishRecord,
    PulledRecord,
    PullResult,
    RawPullReply,
    ReadinessStatus,
    ReleaseResult,
    RenewResult,
)

_ASCII_CONTROL_MAX: int = 0x20
_ASCII_DEL: int = 0x7F
_MIN_PORT: int = 1
_MAX_PORT: int = 65535


class _ClientState(Enum):
    NEW = "new"
    OPEN = "open"
    CLOSED = "closed"


class _PullOutcome(StrEnum):
    BATCH = "batch"
    NO_POCKET = "no_pocket"


def _decode_pulled_record(reader: JsonObjectReader) -> PulledRecord:
    """Decode one pulled record from a pull batch response."""
    return PulledRecord(
        record_key=reader.require_str("record_key"),
        rank=reader.require_rank("rank"),
        payload=reader.require_payload("payload"),
    )


def _decode_pull_response(
    response: httpx2.Response,
    *,
    consumer_id: str,
    ops: LeaseOperations,
) -> RawPullReply:
    """Decode an HTTP 200 pull response into live `Batch` or `NoPocket`, or fail closed."""
    reader = parse_json_object(response.content, status_code=response.status_code)
    outcome = reader.require_enum("outcome", _PullOutcome)
    if outcome is _PullOutcome.NO_POCKET:
        return RawPullReply(result=NoPocket(), body_excerpt=reader.body_excerpt)
    lease_id = reader.require_lease_id("lease_id")
    pocket_key = reader.require_str("pocket_key")
    expires_at = reader.require_non_negative_int("expires_at")
    record_readers = reader.require_object_list("records")
    records = tuple(_decode_pulled_record(item) for item in record_readers)
    batch = Batch(
        lease_id=lease_id,
        consumer_id=consumer_id,
        pocket_key=pocket_key,
        expires_at=expires_at,
        records=records,
        _ops=ops,
    )
    return RawPullReply(result=batch, body_excerpt=reader.body_excerpt)


def _decode_held_record(reader: JsonObjectReader) -> HeldRecord:
    """Decode one held record from a lease-read response."""
    return HeldRecord(
        record_key=reader.require_str("record_key"),
        rank=reader.require_rank("rank"),
        payload=reader.require_payload("payload"),
        mark=reader.require_enum("mark", Mark),
    )


def _decode_lease_response(
    response: httpx2.Response,
    *,
    consumer_id: str,
    ops: LeaseOperations,
) -> Lease:
    """Decode an HTTP 200 lease-read response into a live `Lease`, or fail closed."""
    reader = parse_json_object(response.content, status_code=response.status_code)
    lease_id = reader.require_lease_id("lease_id")
    pocket_key = reader.require_str("pocket_key")
    expires_at = reader.require_non_negative_int("expires_at")
    record_readers = reader.require_object_list("records")
    records = tuple(_decode_held_record(item) for item in record_readers)
    return Lease(
        lease_id=lease_id,
        consumer_id=consumer_id,
        pocket_key=pocket_key,
        expires_at=expires_at,
        records=records,
        _ops=ops,
    )


def _decode_renew_response(response: httpx2.Response) -> RenewResult:
    """Decode an HTTP 200 renew response into `RenewResult`, or fail closed."""
    reader = parse_json_object(response.content, status_code=response.status_code)
    return RenewResult(expires_at=reader.require_non_negative_int("expires_at"))


def _decode_release_response(
    response: httpx2.Response,
    *,
    expected_lease_id: LeaseId,
) -> ReleaseResult:
    """Decode an HTTP 200 release response into `ReleaseResult`, or fail closed."""
    reader = parse_json_object(response.content, status_code=response.status_code)
    pocket = reader.require_enum("pocket", PocketFate)
    returned_lease_id = reader.require_lease_id("lease_id")
    if returned_lease_id.value != expected_lease_id.value:
        msg = (
            f"Mismatched lease_id in HTTP {response.status_code} release response: "
            f"expected {expected_lease_id.value!r}, got {returned_lease_id.value!r}."
        )
        raise reader.protocol_error(msg)
    return ReleaseResult(pocket=pocket, lease_id=returned_lease_id)


class _AsyncCloseable(Protocol):
    """Minimal protocol for an async resource closed under a shielded cancel scope."""

    async def aclose(self) -> None:
        """Close the underlying resource asynchronously."""


async def _shielded_aclose(resource: _AsyncCloseable, *, body_raised: bool) -> None:
    """Close `resource` under a shielded scope and deliver pending cancellation if normal exit."""
    with anyio.CancelScope(shield=True):
        await resource.aclose()
    if not body_raised:
        await anyio.lowlevel.checkpoint_if_cancelled()


def _validate_base_url_characters(base_url: str) -> str:
    """Reject non-str, empty, whitespace-padded, control-char, or lone-surrogate URLs."""
    raw: object = base_url
    if not isinstance(raw, str):
        msg = "base_url must be a str."
        raise InvalidArgumentError(msg)
    if not raw or raw != raw.strip():
        msg = "base_url must be non-empty without leading or trailing whitespace."
        raise InvalidArgumentError(msg)
    if any(ord(ch) < _ASCII_CONTROL_MAX or ord(ch) == _ASCII_DEL for ch in raw):
        msg = "base_url must not contain ASCII control characters."
        raise InvalidArgumentError(msg)
    try:
        raw.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        msg = "base_url must be valid UTF-8 without lone surrogates."
        raise InvalidArgumentError(msg) from exc
    if "?" in raw or "#" in raw:
        msg = "base_url must not contain a query string or fragment."
        raise InvalidArgumentError(msg)
    return raw


def _validate_and_normalize_base_url(base_url: str) -> str:
    """Validate an http/https base URL and return its canonical form without trailing slash."""
    raw = _validate_base_url_characters(base_url)
    scheme_sep = "://"
    if scheme_sep not in raw:
        msg = "base_url must include an http:// or https:// scheme."
        raise InvalidArgumentError(msg)
    scheme_raw, remainder = raw.split(scheme_sep, maxsplit=1)
    authority = remainder.split("/", maxsplit=1)[0]
    if "@" in authority:
        msg = "base_url must not contain userinfo."
        raise InvalidArgumentError(msg)
    if scheme_raw.lower() not in {"http", "https"}:
        msg = "base_url scheme must be 'http' or 'https'."
        raise InvalidArgumentError(msg)

    try:
        parsed = httpx2.URL(raw)
        if not parsed.host:
            msg = "base_url must include a non-empty host."
            raise InvalidArgumentError(msg)
        if parsed.port is not None and not (_MIN_PORT <= parsed.port <= _MAX_PORT):
            msg = f"base_url port must be in {_MIN_PORT}..{_MAX_PORT}."
            raise InvalidArgumentError(msg)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            msg = "base_url must not contain userinfo, query string, or fragment."
            raise InvalidArgumentError(msg)

        normalized_raw_path = parsed.raw_path.rstrip(b"/")
        normalized = parsed.copy_with(
            scheme=parsed.scheme.lower(),
            raw_path=normalized_raw_path,
            query=None,
            fragment=None,
        )
        normalized_str = str(normalized)
        httpx2.URL(normalized_str)
    except httpx2.InvalidURL as exc:
        msg = f"Invalid base_url: {exc}"
        raise InvalidArgumentError(msg) from exc

    return normalized_str


def _coerce_timeout(timeout: ClientTimeout | float) -> ClientTimeout:
    """Validate and coerce `timeout` into a `ClientTimeout` instance."""
    raw: object = timeout
    if isinstance(raw, ClientTimeout):
        return raw
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        msg = "timeout must be a ClientTimeout or positive finite number."
        raise InvalidArgumentError(msg)
    return ClientTimeout(connect=raw, read=raw, write=raw, pool=raw)


def _to_httpx_timeout(timeout: ClientTimeout) -> httpx2.Timeout:
    """Convert a validated `ClientTimeout` to an `httpx2.Timeout`."""
    return httpx2.Timeout(
        connect=timeout.connect,
        read=timeout.read,
        write=timeout.write,
        pool=timeout.pool,
    )


def _closed_client_error(*, owns_client: bool) -> ClientClosedError:
    """Build a `ClientClosedError` distinguishing owned vs supplied HTTP clients."""
    msg = (
        "PachinkoClient transport has been closed."
        if owns_client
        else "Supplied httpx2.AsyncClient has been closed."
    )
    return ClientClosedError(msg)


def _is_transport_socket_unicode_error(exc: UnicodeError) -> bool:
    """Return True iff `exc`'s traceback passes through `httpcore2` into stdlib `socket`.

    Python 3.11 raises plain `UnicodeError` with no cause and no `encodings.idna` frame,
    3.12 raises plain `UnicodeError`, and 3.13+ raises `UnicodeEncodeError`. Across
    Python 3.11-3.15 on asyncio and trio, only the `httpcore2` -> stdlib `socket` frame
    sequence on `exc.__traceback__` is common to all unencodable-host DNS failures.
    """
    seen_httpcore2 = False
    tb = exc.__traceback__
    while tb is not None:
        frame_globals = tb.tb_frame.f_globals
        module_name = frame_globals.get("__name__")
        if isinstance(module_name, str):
            top_level = module_name.split(".", maxsplit=1)[0]
            if top_level == "httpcore2":
                seen_httpcore2 = True
            elif seen_httpcore2 and top_level == "socket" and frame_globals is socket.__dict__:
                return True
        tb = tb.tb_next
    return False


def _map_request_exception(
    exc: Exception,
    *,
    request_label: str,
    owns_client: bool,
    client_is_closed: bool,
) -> PachinkoError | None:
    """Map an `httpx2` or transport socket `UnicodeError` to `PachinkoError`, or `None`."""
    mapped: PachinkoError | None = None
    if client_is_closed and isinstance(
        exc,
        (httpx2.RequestError, httpx2.StreamError, RuntimeError),
    ):
        mapped = _closed_client_error(owns_client=owns_client)
    elif isinstance(exc, httpx2.TimeoutException):
        mapped = TransportTimeoutError(f"HTTP transport timeout during {request_label}: {exc}")
    elif isinstance(exc, (httpx2.RequestError, httpx2.StreamError)):
        mapped = TransportError(f"HTTP transport error during {request_label}: {exc}")
    elif isinstance(exc, httpx2.InvalidURL):
        mapped = InvalidArgumentError(f"Invalid request URL for {request_label}: {exc}")
    elif isinstance(exc, httpx2.HTTPStatusError):
        status_code = exc.response.status_code
        mapped = ProtocolError(
            f"HTTP status error raised by response hook ({status_code}): {exc}",
            status_code=status_code,
            body_excerpt=_response_body_excerpt(exc.response),
        )
    elif isinstance(exc, UnicodeError) and _is_transport_socket_unicode_error(exc):
        mapped = TransportError(f"HTTP transport error during {request_label}: {exc}")
    return mapped


@dataclass(frozen=True, slots=True)
class _ClientLeaseOperations:
    """Private `LeaseOperations` adapter binding live `Batch`/`Lease` methods to one client."""

    ensure_open_fn: Callable[[], None]
    ack_fn: Callable[[LeaseId | str, str, str], Awaitable[MarkResult]]
    nack_fn: Callable[[LeaseId | str, str, str], Awaitable[MarkResult]]
    renew_fn: Callable[[LeaseId | str, str], Awaitable[RenewResult]]
    release_fn: Callable[[LeaseId | str, str], Awaitable[ReleaseResult]]
    pull_raw_fn: Callable[[str, int], Awaitable[RawPullReply]]
    get_timing_fn: Callable[[], HoldTiming]

    def ensure_open(self) -> None:
        self.ensure_open_fn()

    async def ack(
        self,
        lease_id: LeaseId,
        consumer_id: str,
        record_key: str,
    ) -> MarkResult:
        return await self.ack_fn(lease_id, consumer_id, record_key)

    async def nack(
        self,
        lease_id: LeaseId,
        consumer_id: str,
        record_key: str,
    ) -> MarkResult:
        return await self.nack_fn(lease_id, consumer_id, record_key)

    async def renew(
        self,
        lease_id: LeaseId,
        consumer_id: str,
    ) -> RenewResult:
        return await self.renew_fn(lease_id, consumer_id)

    async def release(
        self,
        lease_id: LeaseId,
        consumer_id: str,
    ) -> ReleaseResult:
        return await self.release_fn(lease_id, consumer_id)

    async def pull_raw(
        self,
        consumer_id: str,
        limit: int,
    ) -> RawPullReply:
        return await self.pull_raw_fn(consumer_id, limit)

    async def build_pull_lease_lost(
        self,
        lease_id: LeaseId,
        consumer_id: str,
        *,
        unwanted_lease_id: LeaseId | None,
    ) -> tuple[PachinkoError, Exception]:
        timing = self.get_timing_fn()
        return await build_pull_lease_lost(
            release=self.release_fn,
            release_deadline_seconds=timing.release_timeout,
            lease_id=lease_id,
            consumer_id=consumer_id,
            unwanted_lease_id=unwanted_lease_id,
        )


_CLIENT_HOLD_TIMING: WeakKeyDictionary["PachinkoClient", HoldTiming] = WeakKeyDictionary()
_CLIENT_HELD_LEASE_IDS: WeakKeyDictionary["PachinkoClient", set[LeaseId]] = WeakKeyDictionary()


def configure_hold_timing(client: "PachinkoClient", timing: HoldTiming) -> None:
    """Install a private `HoldTiming` seam on `client` for deterministic tests."""
    _CLIENT_HOLD_TIMING[client] = timing


def get_held_lease_ids(client: "PachinkoClient") -> frozenset[LeaseId]:
    """Return the set of lease ids currently held on `client` (private test helper)."""
    return frozenset(_CLIENT_HELD_LEASE_IDS.get(client, ()))


class PachinkoClient:
    """Single-use async context manager for calling the pachinko HTTP/JSON work-queue service.

    If an owned or caller-supplied HTTP client is closed while a request is in flight, the call
    raises `ClientClosedError`. An `acquire_lease` or `lease.pull` interrupted this way may still
    hold a lease on the service, so callers should check `get_lease` with a working client before
    pulling again.
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: ClientTimeout | float = DEFAULT_TIMEOUT,
        trust_env: bool | None = None,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        """Validate configuration and construct a client in the `NEW` lifecycle state."""
        self._base_url: str = _validate_and_normalize_base_url(base_url)
        self._timeout: ClientTimeout = _coerce_timeout(timeout)
        self._httpx_timeout: httpx2.Timeout = _to_httpx_timeout(self._timeout)

        raw_http_client: object = http_client
        if raw_http_client is not None and not isinstance(raw_http_client, httpx2.AsyncClient):
            msg = "http_client must be an httpx2.AsyncClient or None."
            raise InvalidArgumentError(msg)

        raw_trust_env: object = trust_env
        if raw_http_client is not None:
            if raw_trust_env is not None:
                msg = "trust_env cannot be set when a caller-supplied http_client is provided."
                raise InvalidArgumentError(msg)
            self._trust_env: bool | None = None
        elif raw_trust_env is None:
            self._trust_env = False
        elif not isinstance(raw_trust_env, bool):
            msg = "trust_env must be a bool or None."
            raise InvalidArgumentError(msg)
        else:
            self._trust_env = raw_trust_env

        self._supplied_client: httpx2.AsyncClient | None = http_client
        self._owned_client: httpx2.AsyncClient | None = None
        self._state: _ClientState = _ClientState.NEW
        self._held_lease_ids: set[LeaseId] = set()
        _CLIENT_HELD_LEASE_IDS[self] = self._held_lease_ids
        self._lease_ops: LeaseOperations = _ClientLeaseOperations(
            ensure_open_fn=self._ensure_open,
            ack_fn=self.ack,
            nack_fn=self.nack,
            renew_fn=self.renew,
            release_fn=self.release,
            pull_raw_fn=self._pull_raw,
            get_timing_fn=self._get_hold_timing,
        )

    def _get_hold_timing(self) -> HoldTiming:
        """Return the active private `HoldTiming` configuration for this client."""
        return _CLIENT_HOLD_TIMING.get(self, DEFAULT_HOLD_TIMING)

    @property
    def base_url(self) -> str:
        """Return the canonical normalized base URL without a trailing slash."""
        return self._base_url

    async def __aenter__(self) -> Self:
        """Transition from `NEW` to `OPEN`, opening an owned `httpx2.AsyncClient` if needed."""
        if self._state is _ClientState.OPEN:
            msg = "PachinkoClient is already open and is single-use."
            raise InvalidArgumentError(msg)
        if self._state is _ClientState.CLOSED:
            msg = "PachinkoClient is closed and cannot be re-entered."
            raise ClientClosedError(msg)

        if self._supplied_client is not None:
            if self._supplied_client.is_closed:
                msg = "Cannot enter PachinkoClient with a closed supplied httpx2.AsyncClient."
                raise ClientClosedError(msg)
        elif self._trust_env:
            try:
                self._owned_client = httpx2.AsyncClient(
                    base_url=self._base_url,
                    timeout=self._httpx_timeout,
                    trust_env=True,
                    follow_redirects=False,
                )
            except (httpx2.InvalidURL, ValueError, ImportError, OSError) as exc:
                msg = f"Invalid HTTP client environment configuration: {exc}"
                raise InvalidArgumentError(msg) from exc
        else:
            self._owned_client = httpx2.AsyncClient(
                base_url=self._base_url,
                timeout=self._httpx_timeout,
                trust_env=False,
                follow_redirects=False,
            )

        self._state = _ClientState.OPEN
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Transition to `CLOSED` and close an owned transport under a shielded scope."""
        del exc_val, exc_tb
        if self._state is not _ClientState.OPEN:
            return
        self._state = _ClientState.CLOSED
        owned = self._owned_client
        if owned is not None:
            await _shielded_aclose(owned, body_raised=exc_type is not None)

    def _active_http_client(self) -> tuple[httpx2.AsyncClient, bool]:
        """Return `(http_client, owns_client)` when open, or raise `ClientClosedError`."""
        if self._state is not _ClientState.OPEN:
            msg = "PachinkoClient must be entered as an async context manager and not closed."
            raise ClientClosedError(msg)
        if self._supplied_client is not None:
            if self._supplied_client.is_closed:
                raise _closed_client_error(owns_client=False)
            return self._supplied_client, False
        if self._owned_client is None or self._owned_client.is_closed:
            raise _closed_client_error(owns_client=True)
        return self._owned_client, True

    async def _request(
        self,
        method: str,
        route_path: str,
        *,
        json_body: Mapping[str, object] | None = None,
    ) -> httpx2.Response:
        """Send one non-retried HTTP request and map transport/hook errors to `PachinkoError`.

        When a request fails because the owned or supplied HTTP client was closed while in flight,
        raises `ClientClosedError`. A `pull` interrupted this way may still hold a lease on the
        service, so the caller should check `get_lease` with a working client before pulling again.
        """
        http_client, owns_client = self._active_http_client()
        target = route_path if owns_client else f"{self._base_url}{route_path}"
        try:
            return await http_client.request(
                method,
                target,
                json=json_body,
                timeout=self._httpx_timeout,
                follow_redirects=False,
            )
        except Exception as exc:
            mapped = _map_request_exception(
                exc,
                request_label=f"{method} {route_path}",
                owns_client=owns_client,
                client_is_closed=http_client.is_closed,
            )
            if mapped is not None:
                raise mapped from exc
            raise

    def _decode_refusal(
        self,
        response: httpx2.Response,
        *,
        pull_consumer_id: str | None = None,
    ) -> RefusalError:
        """Decode a non-2xx wire response into a `RefusalError` or raise `ProtocolError`."""
        return decode_refusal(
            response.status_code,
            response.content,
            pull_consumer_id=pull_consumer_id,
        )

    async def healthz(self) -> HealthStatus:
        """Call `GET /healthz` and require HTTP 200 with exact raw bytes `b'ok'`."""
        response = await self._request("GET", "/healthz")
        if response.status_code == HTTPStatus.OK:
            if response.content == b"ok":
                return HealthStatus(ok=True)
            msg = "Expected exact raw bytes b'ok' from GET /healthz."
            raise ProtocolError(
                msg,
                status_code=response.status_code,
                body_excerpt=_response_body_excerpt(response),
            )
        raise self._decode_refusal(response)

    async def readyz(self) -> ReadinessStatus:
        """Call `GET /readyz`, mapping 204 to ready and 503 `not_ready` to not-ready data."""
        response = await self._request("GET", "/readyz")
        if response.status_code == HTTPStatus.NO_CONTENT:
            if response.content:
                msg = "Expected empty body on HTTP 204 from GET /readyz."
                raise ProtocolError(
                    msg,
                    status_code=response.status_code,
                    body_excerpt=_response_body_excerpt(response),
                )
            return ReadinessStatus(ready=True, message=None)
        if response.status_code == HTTPStatus.SERVICE_UNAVAILABLE:
            refusal = decode_refusal(response.status_code, response.content)
            return ReadinessStatus(ready=False, message=refusal.message)
        raise self._decode_refusal(response)

    async def publish(
        self,
        pocket_key: str,
        record_key: str,
        rank: int,
        payload: bytes,
    ) -> PublishOutcome:
        """Publish one record via `PUT /pockets/{pocket_key}/records/{record_key}`.

        The client never retries automatically. Retrying after `RequestTimeoutError` (HTTP 408),
        `TransportError`, or `TransportTimeoutError` is safe, because a publish that timed out may
        still have been applied; a later `PublishOutcome.STALE` or `EqualRankError` shows that the
        rank or a higher one is stored, not that the first attempt landed. Note that
        `ClientTimeout.write` covers the whole JSON upload (not just an idle stall), so a large
        payload on a slow link that hits the write timeout will fail again on retry unless the
        caller passes a larger `ClientTimeout(write=...)`. HTTP 409 `equal_rank` raises
        `EqualRankError` whatever the payload.
        """
        self._active_http_client()
        encoded_pocket = encode_path_segment(validate_identifier(pocket_key, field="pocket_key"))
        encoded_record = encode_path_segment(validate_identifier(record_key, field="record_key"))
        body = {
            "rank": validate_rank(rank),
            "payload": encode_payload(payload),
        }
        response = await self._request(
            "PUT",
            f"/pockets/{encoded_pocket}/records/{encoded_record}",
            json_body=body,
        )
        if response.status_code == HTTPStatus.OK:
            reader = parse_json_object(response.content, status_code=response.status_code)
            return reader.require_enum("outcome", PublishOutcome)
        raise self._decode_refusal(response)

    async def publish_batch(
        self,
        records: Sequence[PublishRecord],
    ) -> BatchPublishResult:
        """Publish many records in one `POST /records` request.

        Rows apply in order and independently, and per-row `equal_rank` is returned as
        `BatchPublishOutcome.EQUAL_RANK` data rather than raising `EqualRankError`. The client
        never retries automatically. Retrying after `RequestTimeoutError` (HTTP 408),
        `TransportError`, or `TransportTimeoutError` is safe, because a batch that timed out may
        still have been applied; per-row `BatchPublishOutcome.STALE` or
        `BatchPublishOutcome.EQUAL_RANK` on retry shows that the rank or a higher one is stored,
        not that the first attempt landed. Note that `ClientTimeout.write` covers the whole JSON
        upload (not just an idle stall), and batch bodies are the largest requests the client
        sends, so a large batch on a slow link that hits the write timeout will fail again on
        retry unless the caller passes a larger `ClientTimeout(write=...)`.
        """
        self._active_http_client()
        snapshot_records = _snapshot_batch_records(records)
        body: dict[str, object] = {
            "records": [
                {
                    "pocket_key": record.pocket_key,
                    "record_key": record.record_key,
                    "rank": record.rank,
                    "payload": encode_payload(record.payload),
                }
                for record in snapshot_records
            ]
        }
        response = await self._request("POST", "/records", json_body=body)
        if response.status_code == HTTPStatus.OK:
            reader = parse_json_object(response.content, status_code=response.status_code)
            outcomes = reader.require_enum_list("outcomes", BatchPublishOutcome)
            if len(outcomes) != len(snapshot_records):
                msg = (
                    f"Expected {len(snapshot_records)} batch publish outcomes, "
                    f"got {len(outcomes)}."
                )
                raise reader.protocol_error(msg)
            return BatchPublishResult(outcomes=outcomes)
        raise self._decode_refusal(response)

    async def _pull_raw(self, consumer_id: str, limit: int) -> RawPullReply:
        """Send `POST /consumers/{consumer_id}/pull` and return decoded `RawPullReply`."""
        self._active_http_client()
        validated_consumer_id = validate_identifier(
            consumer_id,
            field="consumer_id",
            allow_empty=False,
        )
        encoded_consumer_id = encode_path_segment(validated_consumer_id)
        validated_limit = validate_pull_limit(limit)

        response = await self._request(
            "POST",
            f"/consumers/{encoded_consumer_id}/pull",
            json_body={"limit": validated_limit},
        )
        if response.status_code == HTTPStatus.OK:
            return _decode_pull_response(
                response,
                consumer_id=validated_consumer_id,
                ops=self._lease_ops,
            )
        raise self._decode_refusal(response, pull_consumer_id=validated_consumer_id)

    async def acquire_lease(self, consumer_id: str, limit: int) -> PullResult:
        """Call `POST /consumers/{consumer_id}/pull` and return live `Batch` or `NoPocket`.

        Recover-first rule: `acquire_lease` is never retried automatically and is not safe to
        retry blindly. `PullTimeoutError` (`408`), any `TransportError` or `TransportTimeoutError`,
        `ProtocolError` (such as a proxy `502`/`504` after the service applied the pull or a
        malformed `200` batch body), and `ClientClosedError` (when the HTTP client is closed
        while `acquire_lease` is in flight) may each hide an already-granted lease and held
        records that will not be handed out again under that lease.

        Call `get_lease(consumer_id)` with a working client before pulling again. Because
        `get_lease` returns `lease_id` and the held records but does not extend the lease, and
        `hold_lease` waits `policy.renew_interval` before its first renewal, call
        `renew(lease.lease_id, consumer_id)` before entering `hold_lease`::

            async with anyio.create_task_group() as tg:
                lease = await client.get_lease(consumer_id)
                if lease is not None:
                    try:
                        renewed = await client.renew(lease.lease_id, consumer_id)
                        async with client.hold_lease(
                            lease.lease_id,
                            consumer_id,
                            task_group=tg,
                            initial_expires_at=renewed.expires_at,
                        ) as held:
                            ...
                    except LeaseNotActiveError:
                        # Lease lapsed between get_lease and renew; nothing left to hold.
                        ...
                    except LeaseLostError:
                        # Background renewal failed; held records must not be assumed settled.
                        ...
                    except LeaseReleaseError:
                        # Exit release failed or timed out; lease will lapse on the service.
                        ...
                    else:
                        fate = held.release_result

        Calling `acquire_lease` with `limit=0` is the secondary recovery path: under an active
        lease it extends the lease and returns `lease_id` with no held records, but before
        upstream T46 lands it claims a queued pocket if no lease is held (once T46 lands,
        `limit < 1` with no lease will answer `nothing_claimed` without claiming a pocket).

        Two callers sending the same `consumer_id` share one lease. `Batch.expires_at` is
        milliseconds since the Unix epoch on the service's anchored monotonic clock; it is not
        comparable with the local wall clock and falls behind wall time across a host suspend.
        """
        reply = await self._pull_raw(consumer_id, limit)
        return reply.result

    async def get_lease(self, consumer_id: str) -> Lease | None:
        """Call `GET /consumers/{consumer_id}/lease` and return live `Lease` or `None` on 204.

        Reading a lease is read-only and does not extend the lease or mutate service state.
        `Lease.expires_at` is milliseconds since the Unix epoch on the service's anchored
        monotonic clock; it carries startup wall-clock error and falls behind wall time across
        a host suspend.
        """
        self._active_http_client()
        validated_consumer_id = validate_identifier(
            consumer_id,
            field="consumer_id",
            allow_empty=False,
        )
        encoded_consumer_id = encode_path_segment(validated_consumer_id)

        response = await self._request("GET", f"/consumers/{encoded_consumer_id}/lease")
        if response.status_code == HTTPStatus.NO_CONTENT:
            if response.content:
                msg = "Expected empty body on HTTP 204 from GET /consumers/{consumer_id}/lease."
                raise ProtocolError(
                    msg,
                    status_code=response.status_code,
                    body_excerpt=_response_body_excerpt(response),
                )
            return None
        if response.status_code == HTTPStatus.OK:
            return _decode_lease_response(
                response,
                consumer_id=validated_consumer_id,
                ops=self._lease_ops,
            )
        raise self._decode_refusal(response)

    async def _settle(
        self,
        action: Literal["ack", "nack"],
        lease_id: LeaseId | str,
        consumer_id: str,
        record_key: str,
    ) -> MarkResult:
        """Send `POST /leases/{lease_id}/{action}` with exact two-key body and decode expiry."""
        self._active_http_client()
        coerced_lease_id = coerce_lease_id(lease_id)
        encoded_lease_id = encode_path_segment(coerced_lease_id.value)
        validated_consumer_id = validate_identifier(
            consumer_id,
            field="consumer_id",
            allow_empty=False,
        )
        validated_record_key = validate_identifier(
            record_key,
            field="record_key",
            allow_empty=True,
        )

        response = await self._request(
            "POST",
            f"/leases/{encoded_lease_id}/{action}",
            json_body={
                "consumer_id": validated_consumer_id,
                "record_key": validated_record_key,
            },
        )
        if response.status_code == HTTPStatus.OK:
            reader = parse_json_object(response.content, status_code=response.status_code)
            return MarkResult(expires_at=reader.require_non_negative_int("expires_at"))
        raise self._decode_refusal(response)

    async def ack(
        self,
        lease_id: LeaseId | str,
        consumer_id: str,
        record_key: str,
    ) -> MarkResult:
        """Mark a held record acked via `POST /leases/{lease_id}/ack`.

        Sends exact JSON body `{"consumer_id": ..., "record_key": ...}` (unencoded; empty
        `record_key` is accepted). The first mark stands: repeating `ack` sets `expires_at`
        just as a first mark does, may answer the same value, and returns `MarkResult` with
        nothing telling a repeat from a first mark; attempting `nack` on an acked record
        raises `MarkConflictError`. A refused action changes and resets nothing.

        This method is never retried automatically. Retrying the same mark (with a working
        client) after `RequestTimeoutError` (HTTP 408), `TransportError`,
        `TransportTimeoutError`, `ProtocolError`, or `ClientClosedError` is safe because
        the route is fenced to `lease_id`; however, `LeaseNotActiveError` (HTTP 409) after
        the lease ended does not prove whether the first mark applied. `MarkResult.expires_at`
        is milliseconds since the Unix epoch on the service's anchored monotonic clock and is
        not comparable with local wall time.
        """
        return await self._settle("ack", lease_id, consumer_id, record_key)

    async def nack(
        self,
        lease_id: LeaseId | str,
        consumer_id: str,
        record_key: str,
    ) -> MarkResult:
        """Mark a held record nacked via `POST /leases/{lease_id}/nack`.

        Sends exact JSON body `{"consumer_id": ..., "record_key": ...}` (unencoded; empty
        `record_key` is accepted). The first mark stands: repeating `nack` sets `expires_at`
        just as a first mark does, may answer the same value, and returns `MarkResult` with
        nothing telling a repeat from a first mark; attempting `ack` on a nacked record
        raises `MarkConflictError`. A refused action changes and resets nothing.

        This method is never retried automatically. Retrying the same mark (with a working
        client) after `RequestTimeoutError` (HTTP 408), `TransportError`,
        `TransportTimeoutError`, `ProtocolError`, or `ClientClosedError` is safe because
        the route is fenced to `lease_id`; however, `LeaseNotActiveError` (HTTP 409) after
        the lease ended does not prove whether the first mark applied. `MarkResult.expires_at`
        is milliseconds since the Unix epoch on the service's anchored monotonic clock and is
        not comparable with local wall time.
        """
        return await self._settle("nack", lease_id, consumer_id, record_key)

    async def renew(self, lease_id: LeaseId | str, consumer_id: str) -> RenewResult:
        """Call `POST /leases/{lease_id}/renew` and return `RenewResult`.

        `RenewResult.expires_at` is milliseconds since the Unix epoch on the service's anchored
        monotonic clock; it is not comparable with the local wall clock and falls behind wall
        time across a host suspend.

        `renew` is never retried automatically. Retrying after `RequestTimeoutError` (`408`) or a
        transport failure is safe because `renew` is fenced to `lease_id` (extending the same
        lease again, or answering `LeaseNotActiveError` if the lease ended). A late renew applied
        before the service sweeps the lapse succeeds.
        """
        self._active_http_client()
        validated_lease_id = coerce_lease_id(lease_id)
        validated_consumer_id = validate_identifier(
            consumer_id,
            field="consumer_id",
            allow_empty=False,
        )
        encoded_lease_id = encode_path_segment(validated_lease_id.value)

        response = await self._request(
            "POST",
            f"/leases/{encoded_lease_id}/renew",
            json_body={"consumer_id": validated_consumer_id},
        )
        if response.status_code == HTTPStatus.OK:
            return _decode_renew_response(response)
        raise self._decode_refusal(response)

    async def release(self, lease_id: LeaseId | str, consumer_id: str) -> ReleaseResult:
        """Call `POST /leases/{lease_id}/release` and return `ReleaseResult`.

        `release` is never retried automatically and is not safe to retry blindly. After
        `RequestTimeoutError` (`408`), a post-send `TransportError` or `TransportTimeoutError`,
        a `ProtocolError` (such as a proxy `502`/`504` after the service applied the release or a
        malformed `200` body), or `ClientClosedError` (when the HTTP client is closed while
        `release` is in flight), if the first release already applied, a retry answers `409`
        `lease_not_active` (`LeaseNotActiveError`) and the pocket's `PocketFate` (`queued` or
        `idle`) is lost. A late release applied before the service sweeps the lapse succeeds and
        reconciles the held set.
        """
        self._active_http_client()
        validated_lease_id = coerce_lease_id(lease_id)
        validated_consumer_id = validate_identifier(
            consumer_id,
            field="consumer_id",
            allow_empty=False,
        )
        encoded_lease_id = encode_path_segment(validated_lease_id.value)

        response = await self._request(
            "POST",
            f"/leases/{encoded_lease_id}/release",
            json_body={"consumer_id": validated_consumer_id},
        )
        if response.status_code == HTTPStatus.OK:
            return _decode_release_response(response, expected_lease_id=validated_lease_id)
        raise self._decode_refusal(response)

    def _ensure_open(self) -> None:
        """Verify the client and any supplied `httpx2.AsyncClient` are open."""
        self._active_http_client()

    def hold_lease(
        self,
        lease_id: LeaseId | str,
        consumer_id: str,
        *,
        task_group: TaskGroup,
        initial_expires_at: int | None = None,
        policy: LeaseHoldPolicy = DEFAULT_LEASE_HOLD_POLICY,
    ) -> AbstractAsyncContextManager[HeldLease]:
        """Hold an existing lease with background renewal and shielded exit release.

        Starts the background renewal task inside the caller's enclosing `task_group` on
        `__aenter__`, sleeps `policy.renew_interval` before the first `renew` call, yields a
        read-only `HeldLease`, and sends a shielded, bounded `release` on exit unless renewal
        already proved the lease ended (`LeaseNotActiveError` or `LeaseNotYoursError`).

        Call `client.ack(...)` and `client.nack(...)` directly inside the block; do not call
        `client.release(...)` on the held lease inside the body. `HeldLease.expires_at` is
        milliseconds since the Unix epoch on the service's anchored monotonic clock; it is not
        comparable with the local wall clock and falls behind wall time across a host suspend.

        Lost-batch recovery is the caller's responsibility: `hold_lease` only holds an
        existing lease and never calls `pull` or `get_lease`. After `PullTimeoutError`,
        `TransportError`, `TransportTimeoutError`, `ProtocolError`, or in-flight
        `ClientClosedError` on `pull`, call `get_lease(consumer_id)` (with a working client)
        and then `renew(lease.lease_id, consumer_id)` before entering `hold_lease` (because
        `get_lease` does not extend the lease and `hold_lease` waits `policy.renew_interval`
        before its first renew)::

            async with anyio.create_task_group() as tg:
                lease = await client.get_lease(consumer_id)
                if lease is not None:
                    try:
                        renewed = await client.renew(lease.lease_id, consumer_id)
                        async with client.hold_lease(
                            lease.lease_id,
                            consumer_id,
                            task_group=tg,
                            initial_expires_at=renewed.expires_at,
                        ) as held:
                            ...
                    except LeaseNotActiveError:
                        # Lease lapsed between get_lease and renew; nothing left to hold.
                        ...
                    except LeaseLostError:
                        # Background renewal failed; held records must not be assumed settled.
                        ...
                    except LeaseReleaseError:
                        # Exit release failed or timed out; lease will lapse on the service.
                        ...
                    else:
                        fate = held.release_result
        """
        return create_hold_lease_context(
            HoldLeaseBindings(
                ensure_open=self._ensure_open,
                renew=self.renew,
                release=self.release,
            ),
            HoldLeaseRequest(
                lease_id=lease_id,
                consumer_id=consumer_id,
                task_group=task_group,
                initial_expires_at=initial_expires_at,
                policy=policy,
            ),
        )


def _snapshot_batch_records(records: Sequence[PublishRecord]) -> tuple[PublishRecord, ...]:
    """Validate and snapshot `records` into a non-empty immutable tuple before sending."""
    raw: object = records
    if isinstance(raw, (str, bytes, bytearray, memoryview)) or not isinstance(raw, Sequence):
        msg = "records must be a non-empty Sequence of PublishRecord instances."
        raise InvalidArgumentError(msg)
    snapshot_records = tuple(raw)
    if not snapshot_records:
        msg = "records must not be empty."
        raise InvalidArgumentError(msg)
    validated: list[PublishRecord] = []
    for idx, record in enumerate(snapshot_records):
        if not isinstance(record, PublishRecord):
            msg = f"records[{idx}] must be a PublishRecord."
            raise InvalidArgumentError(msg)
        validated.append(record)
    return tuple(validated)


def _response_body_excerpt(response: httpx2.Response) -> str | None:
    """Decode raw response bytes with UTF-8 replacement, or None if unread."""
    try:
        raw = response.content
    except httpx2.ResponseNotRead:
        return None
    return truncate_body_excerpt(raw.decode("utf-8", errors="replace"))
