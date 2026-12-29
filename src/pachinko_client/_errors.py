# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Every error the client raises, and the service's refusal codes they come from."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pachinko_client._wire import LeaseId


class PachinkoError(Exception):
    """Root of every error this package raises."""

    def __init__(self, detail: str) -> None:
        """Keep `detail`, the human-readable reason."""
        super().__init__(detail)
        self.detail = detail

    def __reduce__(self) -> tuple[object, ...]:
        """Copy and pickle as the error stands, whatever its subclass's `__init__` takes."""
        return Exception.__new__, (type(self), *self.args), vars(self)


class ClientClosedError(PachinkoError):
    """The client, or the HTTP client under it, is not open."""


class InvalidArgumentError(PachinkoError):
    """An argument was refused before anything was sent."""


class TransportError(PachinkoError):
    """The request or its reply was lost on the way."""


class TransportTimeoutError(TransportError):
    """The request took longer than the client waits."""


class ProtocolError(PachinkoError):
    """The service answered something its wire contract does not allow."""

    def __init__(self, detail: str, *, status_code: int, body_excerpt: str | None = None) -> None:
        """Keep the reply's status and the start of its body, if one was read."""
        super().__init__(detail)
        self.status_code = status_code
        self.body_excerpt = body_excerpt


class RefusalError(PachinkoError):
    """The service refused the request; each subclass is one `(status_code, code)` pair."""

    status_code: int
    code: str

    def __init__(self, message: str) -> None:
        """Keep the service's `message` verbatim."""
        super().__init__(f"{self.status_code} {self.code}: {message}")
        self.message = message


class BadRequestError(RefusalError):
    """The service could not accept the request as written."""

    status_code = 400
    code = "bad_request"


class LeaseNotYoursError(RefusalError):
    """Another consumer holds the lease."""

    status_code = 403
    code = "lease_not_yours"


class RecordNotHeldError(RefusalError):
    """The lease holds no such record."""

    status_code = 404
    code = "record_not_held"


class RequestTimeoutError(RefusalError):
    """The service gave up on the request, which may still have been applied."""

    status_code = 408
    code = "request_timeout"


class PullTimeoutError(RequestTimeoutError):
    """A pull timed out and may hide a granted lease: read `get_lease` before pulling again."""

    def __init__(self, message: str, consumer_id: str) -> None:
        """Keep the consumer whose lease may need recovering."""
        super().__init__(message)
        self.consumer_id = consumer_id


class EqualRankError(RefusalError):
    """A record with the same name and rank is already stored."""

    status_code = 409
    code = "equal_rank"


class LeaseNotActiveError(RefusalError):
    """The lease has ended, or never existed."""

    status_code = 409
    code = "lease_not_active"


class MarkConflictError(RefusalError):
    """The record already carries the opposite mark."""

    status_code = 409
    code = "mark_conflict"


class TooManyRowsError(RefusalError):
    """The batch has more rows than the service takes."""

    status_code = 413
    code = "too_many_rows"


class PayloadTooLargeError(RefusalError):
    """A payload is larger than the service takes."""

    status_code = 413
    code = "payload_too_large"


class BodyTooLargeError(RefusalError):
    """The request body is larger than the service takes."""

    status_code = 413
    code = "body_too_large"


class NotReadyError(RefusalError):
    """The service is not serving yet, or no longer."""

    status_code = 503
    code = "not_ready"


REFUSALS: dict[tuple[int, str], type[RefusalError]] = {
    (refusal.status_code, refusal.code): refusal
    for refusal in (
        BadRequestError,
        LeaseNotYoursError,
        RecordNotHeldError,
        RequestTimeoutError,
        EqualRankError,
        LeaseNotActiveError,
        MarkConflictError,
        TooManyRowsError,
        PayloadTooLargeError,
        BodyTooLargeError,
        NotReadyError,
    )
}


class LeaseLostError(PachinkoError):
    """The lease can no longer be relied on: renewal failed for good, or a pull showed it ended."""

    def __init__(self, lease_id: "LeaseId", consumer_id: str, cause: Exception) -> None:
        """Keep the failure as `cause`."""
        super().__init__(f"Lease {lease_id} of {consumer_id!r} was lost: {type(cause).__name__}")
        self.lease_id = lease_id
        self.consumer_id = consumer_id
        self.cause = cause


class LeaseReleaseError(PachinkoError):
    """The release that ends `hold()` failed, or took too long when `cause` is `None`."""

    def __init__(
        self, lease_id: "LeaseId", consumer_id: str, cause: Exception | None, *, timed_out: bool
    ) -> None:
        """Keep the failure as `cause`, or `None` if `timed_out`."""
        reason = "timed out" if timed_out else f"failed: {type(cause).__name__}"
        super().__init__(f"Release of lease {lease_id} of {consumer_id!r} {reason}")
        self.lease_id = lease_id
        self.consumer_id = consumer_id
        self.cause = cause
        self.timed_out = timed_out
