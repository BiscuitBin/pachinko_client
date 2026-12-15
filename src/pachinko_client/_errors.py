# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Exception hierarchy and body-excerpt helper for pachinko_client."""

from collections.abc import Callable

BODY_EXCERPT_MAX_CHARS: int = 256
_HTTP_REQUEST_TIMEOUT: int = 408


def truncate_body_excerpt(body: str | None) -> str | None:
    """Return `None` for empty bodies or `body` truncated to 256 characters."""
    if not body:
        return None
    if len(body) <= BODY_EXCERPT_MAX_CHARS:
        return body
    return body[:BODY_EXCERPT_MAX_CHARS]


def _reconstruct_protocol_error(
    exc_cls: type["ProtocolError"],
    detail: str,
    status_code: int,
    body_excerpt: str | None,
) -> "ProtocolError":
    return exc_cls(detail, status_code=status_code, body_excerpt=body_excerpt)


def _reconstruct_refusal_error(
    exc_cls: type["RefusalError"],
    status_code: int,
    code: str,
    message: str,
) -> "RefusalError":
    return exc_cls(status_code=status_code, code=code, message=message)


def _reconstruct_pull_timeout_error(
    exc_cls: type["PullTimeoutError"],
    status_code: int,
    code: str,
    message: str,
    consumer_id: str,
) -> "PullTimeoutError":
    return exc_cls(
        status_code=status_code,
        code=code,
        message=message,
        consumer_id=consumer_id,
    )


class PachinkoError(Exception):
    """Base exception for every client, transport, protocol, and service refusal error."""

    detail: str

    def __init__(self, detail: str) -> None:
        """Store `detail` and initialise the base exception message."""
        self.detail = detail
        super().__init__(detail)


class ClientClosedError(PachinkoError):
    """Raised when an unentered, closed, or externally closed client is used or closed in flight.

    A `pull` interrupted by closing the client while a request is in flight may still have been
    applied by the service and hold a lease; callers should check `get_lease` with a working
    client before pulling again.
    """


class InvalidArgumentError(PachinkoError):
    """Raised when a caller supplies an invalid argument, URL, codec value, or option."""


class TransportError(PachinkoError):
    """Raised when the HTTP transport fails to reach or read from the service."""


class TransportTimeoutError(TransportError):
    """Raised when a client HTTP transport timeout or renew attempt deadline expires."""


class ProtocolError(PachinkoError):
    """Raised when the service returns an unexpected status, unknown refusal, or malformed body."""

    status_code: int
    body_excerpt: str | None

    def __init__(
        self,
        detail: str,
        *,
        status_code: int,
        body_excerpt: str | None = None,
    ) -> None:
        """Record the HTTP status code, diagnostic detail, and optional truncated body excerpt."""
        self.status_code = status_code
        self.body_excerpt = truncate_body_excerpt(body_excerpt)
        super().__init__(detail)

    def __reduce__(
        self,
    ) -> tuple[Callable[..., "ProtocolError"], tuple[object, ...], dict[str, object]]:
        """Support `copy` and `pickle` (including `add_note` notes) despite kw-only `__init__`."""
        return (
            _reconstruct_protocol_error,
            (type(self), self.detail, self.status_code, self.body_excerpt),
            self.__dict__,
        )


class RefusalError(PachinkoError):
    """Base exception for structured non-2xx refusals from the pachinko service."""

    status_code: int
    code: str
    message: str

    def __init__(self, *, status_code: int, code: str, message: str) -> None:
        """Store the wire refusal status code, code, and verbatim service message."""
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(f"{status_code} {code}: {message}")

    def __reduce__(
        self,
    ) -> tuple[Callable[..., "RefusalError"], tuple[object, ...], dict[str, object]]:
        """Support `copy` and `pickle` (including `add_note` notes) despite kw-only `__init__`."""
        return (
            _reconstruct_refusal_error,
            (type(self), self.status_code, self.code, self.message),
            self.__dict__,
        )


class BadRequestError(RefusalError):
    """Service refusal `400 bad_request`."""


class EqualRankError(RefusalError):
    """Service refusal `409 equal_rank`."""


class LeaseNotActiveError(RefusalError):
    """Service refusal `409 lease_not_active`."""


class LeaseNotYoursError(RefusalError):
    """Service refusal `403 lease_not_yours`."""


class RecordNotHeldError(RefusalError):
    """Service refusal `404 record_not_held`."""


class MarkConflictError(RefusalError):
    """Service refusal `409 mark_conflict`."""


class TooManyRowsError(RefusalError):
    """Service refusal `413 too_many_rows`."""


class PayloadTooLargeError(RefusalError):
    """Service refusal `413 payload_too_large`."""


class BodyTooLargeError(RefusalError):
    """Service refusal `413 body_too_large`."""


class NotReadyError(RefusalError):
    """Service refusal `503 not_ready` (on every route except `readyz`)."""


class RequestTimeoutError(RefusalError):
    """Service refusal `408 request_timeout`."""


class PullTimeoutError(RequestTimeoutError):
    """Service refusal `408 request_timeout` on `pull`, signalling recover-first semantics."""

    consumer_id: str

    def __init__(
        self,
        *,
        message: str,
        consumer_id: str,
        status_code: int = _HTTP_REQUEST_TIMEOUT,
        code: str = "request_timeout",
    ) -> None:
        """Record the timed-out pull's `consumer_id` alongside the refusal fields."""
        self.consumer_id = consumer_id
        super().__init__(status_code=status_code, code=code, message=message)

    def __reduce__(
        self,
    ) -> tuple[Callable[..., "PullTimeoutError"], tuple[object, ...], dict[str, object]]:
        """Support `copy` and `pickle` (including `add_note` notes) for `PullTimeoutError`."""
        return (
            _reconstruct_pull_timeout_error,
            (type(self), self.status_code, self.code, self.message, self.consumer_id),
            self.__dict__,
        )
