# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Shared refusal decoder mapping upstream 11-row wire refusals."""

from pachinko_client._codecs import parse_json_object, require_str_field
from pachinko_client._errors import (
    BadRequestError,
    BodyTooLargeError,
    EqualRankError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    MarkConflictError,
    NotReadyError,
    PayloadTooLargeError,
    ProtocolError,
    PullTimeoutError,
    RecordNotHeldError,
    RefusalError,
    RequestTimeoutError,
    TooManyRowsError,
    truncate_body_excerpt,
)

_HTTP_REQUEST_TIMEOUT: int = 408

REFUSAL_MAP: dict[tuple[int, str], type[RefusalError]] = {
    (400, "bad_request"): BadRequestError,
    (403, "lease_not_yours"): LeaseNotYoursError,
    (404, "record_not_held"): RecordNotHeldError,
    (408, "request_timeout"): RequestTimeoutError,
    (409, "equal_rank"): EqualRankError,
    (409, "lease_not_active"): LeaseNotActiveError,
    (409, "mark_conflict"): MarkConflictError,
    (413, "too_many_rows"): TooManyRowsError,
    (413, "payload_too_large"): PayloadTooLargeError,
    (413, "body_too_large"): BodyTooLargeError,
    (503, "not_ready"): NotReadyError,
}


def decode_refusal(
    status_code: int,
    body_bytes: bytes,
    *,
    pull_consumer_id: str | None = None,
) -> RefusalError:
    """Decode a non-2xx wire refusal from raw UTF-8 bytes into its typed `RefusalError`."""
    excerpt = truncate_body_excerpt(body_bytes.decode("utf-8", errors="replace"))
    obj = parse_json_object(body_bytes, status_code=status_code)
    code = require_str_field(obj, "error", status_code=status_code, body_excerpt=excerpt)
    message = require_str_field(obj, "message", status_code=status_code, body_excerpt=excerpt)
    exc_cls = REFUSAL_MAP.get((status_code, code))
    if exc_cls is None:
        msg = f"Unexpected refusal pair ({status_code}, {code!r}) from service."
        raise ProtocolError(msg, status_code=status_code, body_excerpt=excerpt)
    if (
        status_code == _HTTP_REQUEST_TIMEOUT
        and code == "request_timeout"
        and pull_consumer_id is not None
    ):
        return PullTimeoutError(
            status_code=status_code,
            code=code,
            message=message,
            consumer_id=pull_consumer_id,
        )
    return exc_cls(status_code=status_code, code=code, message=message)
