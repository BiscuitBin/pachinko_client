# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""The queue as a local object: one method for each thing the service can be asked."""

import re
import traceback
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict
from http import HTTPStatus
from types import TracebackType
from typing import Self, TypeVar

import anyio
import anyio.lowlevel
import httpx2
from anyio.abc import TaskGroup

from pachinko_client._errors import (
    REFUSALS,
    ClientClosedError,
    InvalidArgumentError,
    NotReadyError,
    ProtocolError,
    PullTimeoutError,
    RefusalError,
    RequestTimeoutError,
    TransportError,
    TransportTimeoutError,
)
from pachinko_client._hold import DEFAULT_LEASE_HOLD_POLICY, HeldLease, LeaseHold, LeaseHoldPolicy
from pachinko_client._wire import (
    DEFAULT_TIMEOUT,
    BatchPublishResult,
    ClientTimeout,
    HealthStatus,
    Lease,
    LeaseId,
    MarkResult,
    PublishOutcome,
    PublishRecord,
    PullResult,
    ReadinessStatus,
    ReleaseResult,
    RenewResult,
    checked,
    coerce_lease_id,
    decode_expiry,
    decode_lease,
    decode_object,
    decode_publish,
    decode_publish_batch,
    decode_pull,
    decode_release,
    encode_path_segment,
    encode_payload,
    record_path,
    validate_expiry,
    validate_identifier,
    validate_rank,
    validate_seconds,
)

_T = TypeVar("_T")
_EXCERPT_CHARS = 256
_MAX_PORT = 65535
# Scheme, host (bracketed for IPv6), port and path: no userinfo, query string or fragment, and no
# character in the host that a URL cannot hold there.
_BASE_URL = re.compile(
    r"""https?://(\[[\da-f:.]+\]|[^\s"<>\\^`{|}\[\]/@?#:]+)(:\d*)?(/[^?#]*)?""", re.IGNORECASE
)


class PachinkoClient:
    """An async context manager, entered once, through which a pachinko service is called.

    No method retries by itself. After an error that may hide an applied request (a timeout, a
    `TransportError`, a `ProtocolError`, or a `ClientClosedError` in flight) it is safe to repeat
    any call but two: after `pull`, read `get_lease` first; after `release`, the pocket's fate is
    lost.
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: ClientTimeout | float = DEFAULT_TIMEOUT,
        trust_env: bool | None = None,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        """Check the settings; nothing is opened until the client is entered.

        Args:
            base_url: Where the service listens, with any path prefix.
            timeout: The limit of each phase, or one number of seconds for all of them.
            trust_env: Whether to honour proxy and certificate environment variables.
            http_client: An open HTTP client to send through; it is never closed here.
        """
        if http_client is not None and trust_env is not None:
            msg = "trust_env cannot be set when a caller-supplied http_client is provided."
            raise InvalidArgumentError(msg)
        if not isinstance(timeout, ClientTimeout):
            validate_seconds(timeout, "timeout")
            timeout = ClientTimeout(timeout, timeout, timeout, timeout)
        self._base_url = _normalize_base_url(base_url)
        self._timeout = httpx2.Timeout(**asdict(timeout))
        self._trust_env = bool(trust_env)
        self._supplied = http_client
        self._http: httpx2.AsyncClient | None = None
        self._closed = False

    @property
    def base_url(self) -> str:
        """The service's address, without a trailing slash."""
        return self._base_url

    async def __aenter__(self) -> Self:
        """Open the client."""
        if self._http is not None:
            msg = "PachinkoClient is already open and is single-use."
            raise InvalidArgumentError(msg)
        if self._closed:
            msg = "PachinkoClient is closed and cannot be re-entered."
            raise ClientClosedError(msg)
        if self._supplied is None:
            self._http = self._new_http_client()
        elif self._supplied.is_closed:
            msg = "Cannot enter PachinkoClient with a closed supplied httpx2.AsyncClient."
            raise ClientClosedError(msg)
        else:
            self._http = self._supplied
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Close the client for good, and the HTTP client under it unless it was supplied."""
        http, self._http, self._closed = self._http, None, True
        if http is None or http is self._supplied:
            return
        with anyio.CancelScope(shield=True):
            await http.aclose()
        if exc_type is None:
            await anyio.lowlevel.checkpoint_if_cancelled()

    async def healthz(self) -> HealthStatus:
        """Check that the service process is alive."""
        response = await self._request("GET", "/healthz")
        if response.content != b"ok":
            raise _protocol_error(response, "the body is not exactly 'ok'")
        return HealthStatus()

    async def readyz(self) -> ReadinessStatus:
        """Ask whether the service takes requests."""
        try:
            response = await self._request("GET", "/readyz", expect=(HTTPStatus.NO_CONTENT,))
        except NotReadyError as refusal:
            return ReadinessStatus(ready=False, message=refusal.message)
        _require_empty(response)
        return ReadinessStatus(ready=True)

    async def publish(
        self, pocket_key: str, record_key: str, rank: int, payload: bytes
    ) -> PublishOutcome:
        """Publish one record."""
        self._open_http_client()
        path = record_path(
            validate_identifier(pocket_key, "pocket_key"),
            validate_identifier(record_key, "record_key"),
        )
        body = {"rank": validate_rank(rank), "payload": encode_payload(payload)}
        response = await self._request("PUT", path, body)
        return _decode(response, decode_publish)

    async def publish_batch(self, records: Sequence[PublishRecord]) -> BatchPublishResult:
        """Publish many records in one request; each row succeeds or not by itself."""
        self._open_http_client()
        rows = _batch_rows(records)
        response = await self._request("POST", "/records", {"records": rows})
        outcomes = _decode(response, decode_publish_batch)
        if len(outcomes) != len(rows):
            detail = f"{len(outcomes)} outcomes answer {len(rows)} records"
            raise _protocol_error(response, detail)
        return BatchPublishResult(outcomes)

    async def pull(self, consumer_id: str, limit: int) -> PullResult:
        """Take up to `limit` records of one pocket under the consumer's lease.

        A pull that fails may still have been granted a lease, whose records are not handed out
        again: read `get_lease` before pulling again. `limit=0` only extends an active lease.
        """
        self._open_http_client()
        path = f"/consumers/{_consumer_segment(consumer_id)}/pull"
        try:
            response = await self._request("POST", path, {"limit": _validate_limit(limit)})
        except RequestTimeoutError as refusal:
            raise PullTimeoutError(refusal.message, consumer_id) from refusal
        return _decode(response, decode_pull)

    async def get_lease(self, consumer_id: str) -> Lease | None:
        """Read the consumer's active lease, without extending it."""
        self._open_http_client()
        path = f"/consumers/{_consumer_segment(consumer_id)}/lease"
        response = await self._request("GET", path, expect=(HTTPStatus.OK, HTTPStatus.NO_CONTENT))
        if response.status_code == HTTPStatus.NO_CONTENT:
            _require_empty(response)
            return None
        return _decode(response, decode_lease)

    async def ack(
        self, lease_id: LeaseId | str, consumer_id: str, pocket_key: str, record_key: str
    ) -> MarkResult:
        """Mark a held record as done. The first mark on a record stands."""
        record = {"pocket_key": pocket_key, "record_key": record_key}
        return MarkResult(
            await self._on_lease("ack", lease_id, consumer_id, decode_expiry, record)
        )

    async def nack(
        self, lease_id: LeaseId | str, consumer_id: str, pocket_key: str, record_key: str
    ) -> MarkResult:
        """Mark a held record as not done. The first mark on a record stands."""
        record = {"pocket_key": pocket_key, "record_key": record_key}
        return MarkResult(
            await self._on_lease("nack", lease_id, consumer_id, decode_expiry, record)
        )

    async def renew(self, lease_id: LeaseId | str, consumer_id: str) -> RenewResult:
        """Extend the lease."""
        return RenewResult(await self._on_lease("renew", lease_id, consumer_id, decode_expiry))

    async def release(self, lease_id: LeaseId | str, consumer_id: str) -> ReleaseResult:
        """End the lease and settle what it held."""

        def decode_this_release(reply: dict[str, object]) -> ReleaseResult:
            result = decode_release(reply)
            if result.lease_id != coerce_lease_id(lease_id):
                msg = f"the reply is for lease {result.lease_id}"
                raise ValueError(msg)
            return result

        return await self._on_lease("release", lease_id, consumer_id, decode_this_release)

    @asynccontextmanager
    async def hold_lease(
        self,
        lease_id: LeaseId | str,
        consumer_id: str,
        *,
        task_group: TaskGroup,
        initial_expires_at: int | None = None,
        policy: LeaseHoldPolicy = DEFAULT_LEASE_HOLD_POLICY,
    ) -> AsyncIterator[HeldLease]:
        """Keep a lease renewed for as long as the block runs, then release it.

        If renewal fails for good the block is cancelled and `LeaseLostError` is raised. Do not
        release the lease inside the block.

        Args:
            lease_id: The active lease, from `pull` or `get_lease`.
            consumer_id: The consumer it was granted to.
            task_group: The caller's enclosing task group, which runs the renewals.
            initial_expires_at: What `expires_at` reads until the first renewal.
            policy: When to renew, how to retry, and how long the release may take.
        """
        self._open_http_client()
        hold = LeaseHold(
            self,
            coerce_lease_id(lease_id),
            validate_identifier(consumer_id, "consumer_id"),
            checked(policy, LeaseHoldPolicy, "policy"),
        )
        if initial_expires_at is not None:
            hold.expires_at = validate_expiry(initial_expires_at, "initial_expires_at")
        async with hold.renewed_in(task_group) as held:
            yield held

    async def _on_lease(
        self,
        action: str,
        lease_id: LeaseId | str,
        consumer_id: str,
        decode: Callable[[dict[str, object]], _T],
        record: dict[str, str] | None = None,
    ) -> _T:
        """Ask one thing of a lease, and of one `record` it holds if given."""
        self._open_http_client()
        path = f"/leases/{encode_path_segment(coerce_lease_id(lease_id).value)}/{action}"
        body = {"consumer_id": validate_identifier(consumer_id, "consumer_id")}
        for name, key in (record or {}).items():
            body[name] = validate_identifier(key, name, allow_empty=True)
        return _decode(await self._request("POST", path, body), decode)

    def _new_http_client(self) -> httpx2.AsyncClient:
        try:
            return httpx2.AsyncClient(base_url=self._base_url, trust_env=self._trust_env)
        except (httpx2.InvalidURL, ValueError, ImportError, OSError) as exc:
            msg = f"The environment's proxy or certificate settings cannot be used: {exc}"
            raise InvalidArgumentError(msg) from exc

    def _open_http_client(self) -> httpx2.AsyncClient:
        """Return the HTTP client to send through, or refuse if there is none open."""
        if self._http is None:
            msg = "PachinkoClient must be entered as an async context manager and not closed."
            raise ClientClosedError(msg)
        if self._http.is_closed:
            raise ClientClosedError(self._http_closed_detail())
        return self._http

    def _http_closed_detail(self) -> str:
        owner = "Owned" if self._supplied is None else "Supplied"
        return f"{owner} httpx2.AsyncClient has been closed."

    async def _request(
        self,
        method: str,
        path: str,
        body: object = None,
        *,
        expect: tuple[int, ...] = (HTTPStatus.OK,),
    ) -> httpx2.Response:
        """Send one request and return its reply if the status is one of `expect`.

        Every way a request can fail becomes a `PachinkoError` here, except what a caller's own
        transport or hook raises.
        """
        http = self._open_http_client()
        url = path if self._supplied is None else self._base_url + path
        try:
            response = await http.request(
                method, url, json=body, timeout=self._timeout, follow_redirects=False
            )
        except httpx2.HTTPStatusError as exc:
            raise _protocol_error(exc.response, "a response hook raised for its status") from exc
        except (httpx2.HTTPError, httpx2.CookieConflict, RuntimeError) as exc:
            if http.is_closed:
                raise ClientClosedError(self._http_closed_detail()) from exc
            detail = f"{method} {path} failed: {exc!r}"
            if isinstance(exc, httpx2.TimeoutException):
                raise TransportTimeoutError(detail) from exc
            if isinstance(exc, (httpx2.HTTPError, httpx2.CookieConflict, httpx2.StreamError)):
                raise TransportError(detail) from exc
            raise
        except UnicodeError as exc:
            if not _from_host_lookup(exc):
                raise
            msg = f"{method} {path} failed: {exc!r}"
            raise TransportError(msg) from exc
        except httpx2.InvalidURL as exc:
            msg = f"The request URL is not valid: {exc}"
            raise InvalidArgumentError(msg) from exc
        if response.status_code not in expect:
            raise _refusal(response)
        return response


def _normalize_base_url(raw: str) -> str:
    """Return the canonical form of an http(s) URL that has only a host, a port and a path."""
    text = validate_identifier(raw, "base_url")
    msg = "base_url must be an http(s) URL with a host and no userinfo, query, or fragment."
    if text != text.strip() or not _BASE_URL.fullmatch(text):
        raise InvalidArgumentError(msg)
    try:
        scheme, rest = text.split("://", maxsplit=1)
        url = httpx2.URL(f"{scheme.lower()}://{rest}")  # It keeps `:80` after an upper-case one.
        usable = url.host and (url.port is None or 0 < url.port <= _MAX_PORT)
    except (httpx2.InvalidURL, UnicodeError) as exc:  # `host` decodes IDNA labels.
        raise InvalidArgumentError(msg) from exc
    if not usable:
        raise InvalidArgumentError(msg)
    return str(url).rstrip("/")


def _consumer_segment(consumer_id: str) -> str:
    return encode_path_segment(validate_identifier(consumer_id, "consumer_id"))


def _validate_limit(value: int) -> int:
    limit = checked(value, int, "limit")
    if limit < 0:
        msg = "limit must not be negative."
        raise InvalidArgumentError(msg)
    try:
        str(limit)
    except ValueError as exc:
        msg = "limit has too many digits to send."
        raise InvalidArgumentError(msg) from exc
    return limit


def _batch_rows(records: object) -> list[dict[str, object]]:
    if not isinstance(records, Sequence) or not records:
        msg = "records must be a non-empty sequence of PublishRecord."
        raise InvalidArgumentError(msg)
    rows = [asdict(checked(record, PublishRecord, "each record")) for record in records]
    return [{**row, "payload": encode_payload(row["payload"])} for row in rows]


def _decode(response: httpx2.Response, decode: Callable[[dict[str, object]], _T]) -> _T:
    """Decode a JSON reply, or fail closed."""
    try:
        return decode(decode_object(response.content))
    except (InvalidArgumentError, ValueError, RecursionError) as exc:
        raise _protocol_error(response, str(exc)) from exc


def _require_empty(response: httpx2.Response) -> None:
    if response.content:
        raise _protocol_error(response, "the body should be empty")


def _refusal(response: httpx2.Response) -> RefusalError:
    """Return the error a reply with an unexpected status stands for."""

    def decode(reply: dict[str, object]) -> RefusalError:
        code = checked(reply.get("error"), str, "error")
        message = checked(reply.get("message"), str, "message")
        kind = REFUSALS.get((response.status_code, code))
        if kind is None:
            msg = f"{code!r} is not a refusal of this status"
            raise ValueError(msg)
        return kind(message)

    return _decode(response, decode)


def _protocol_error(response: httpx2.Response, detail: str) -> ProtocolError:
    status_code = response.status_code
    try:
        body = response.content.decode(errors="replace")
    except httpx2.ResponseNotRead:
        body = ""
    return ProtocolError(
        f"Unexpected HTTP {status_code} reply: {detail}",
        status_code=status_code,
        body_excerpt=body[:_EXCERPT_CHARS] or None,
    )


def _from_host_lookup(exc: UnicodeError) -> bool:
    """Tell whether a host name that cannot be encoded was met in the transport's own lookup.

    On trio the lookup's `UnicodeError` reaches us bare, and only its traceback sets it apart from
    one raised by a caller's hook.
    """
    modules = [
        frame.f_globals.get("__name__", "") for frame, _ in traceback.walk_tb(exc.__traceback__)
    ]
    return "socket" in modules and any(name.startswith("httpcore2.") for name in modules)
