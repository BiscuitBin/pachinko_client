# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the shared refusal decoder and fail-closed protocol handling."""

import json

import pytest

from pachinko_client._errors import (
    BODY_EXCERPT_MAX_CHARS,
    BadRequestError,
    BodyTooLargeError,
    EqualRankError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    MarkConflictError,
    NotReadyError,
    PachinkoError,
    PayloadTooLargeError,
    ProtocolError,
    PullTimeoutError,
    RecordNotHeldError,
    RefusalError,
    RequestTimeoutError,
    TooManyRowsError,
)
from pachinko_client._refusals import REFUSAL_MAP, decode_refusal

EXPECTED_REFUSAL_ROWS: list[tuple[int, str, type[RefusalError]]] = [
    (400, "bad_request", BadRequestError),
    (403, "lease_not_yours", LeaseNotYoursError),
    (404, "record_not_held", RecordNotHeldError),
    (408, "request_timeout", RequestTimeoutError),
    (409, "equal_rank", EqualRankError),
    (409, "lease_not_active", LeaseNotActiveError),
    (409, "mark_conflict", MarkConflictError),
    (413, "too_many_rows", TooManyRowsError),
    (413, "payload_too_large", PayloadTooLargeError),
    (413, "body_too_large", BodyTooLargeError),
    (503, "not_ready", NotReadyError),
]
HTTP_BAD_REQUEST = 400
HTTP_REQUEST_TIMEOUT = 408
HTTP_CONFLICT = 409
HTTP_INTERNAL_SERVER_ERROR = 500
HTTP_BAD_GATEWAY = 502
HTTP_SERVICE_UNAVAILABLE = 503


def test_refusal_map_contains_exact_eleven_rows() -> None:
    """REFUSAL_MAP matches the exact 11-row wire table in http-api.md."""
    assert len(REFUSAL_MAP) == len(EXPECTED_REFUSAL_ROWS)
    for status_code, code, exc_cls in EXPECTED_REFUSAL_ROWS:
        assert REFUSAL_MAP[(status_code, code)] is exc_cls


@pytest.mark.parametrize(("status_code", "code", "exc_cls"), EXPECTED_REFUSAL_ROWS)
def test_decode_refusal_maps_every_documented_row(
    status_code: int,
    code: str,
    exc_cls: type[RefusalError],
) -> None:
    """Every (status_code, code) pair decodes to its exact RefusalError subclass."""
    body = json.dumps({"error": code, "message": "verbatim text", "extra_field": 1})
    err = decode_refusal(status_code, body)
    assert type(err) is exc_cls
    assert isinstance(err, RefusalError)
    assert isinstance(err, PachinkoError)
    assert err.status_code == status_code
    assert err.code == code
    assert err.message == "verbatim text"


def test_decode_refusal_pull_timeout_path() -> None:
    """408 request_timeout with pull_consumer_id yields PullTimeoutError; other codes do not."""
    body = json.dumps({"error": "request_timeout", "message": "owner busy"})
    err = decode_refusal(HTTP_REQUEST_TIMEOUT, body, pull_consumer_id="consumer-1")
    assert type(err) is PullTimeoutError
    assert isinstance(err, RequestTimeoutError)
    assert isinstance(err, RefusalError)
    assert err.status_code == HTTP_REQUEST_TIMEOUT
    assert err.code == "request_timeout"
    assert err.message == "owner busy"
    assert err.consumer_id == "consumer-1"

    other = decode_refusal(
        HTTP_BAD_REQUEST,
        json.dumps({"error": "bad_request", "message": "invalid"}),
        pull_consumer_id="consumer-1",
    )
    assert type(other) is BadRequestError


def test_decode_refusal_unknown_code_fails_closed() -> None:
    """An unknown refusal code fails closed with ProtocolError."""
    body = json.dumps({"error": "future_refusal_code", "message": "not yet known"})
    with pytest.raises(ProtocolError) as exc_info:
        decode_refusal(HTTP_BAD_REQUEST, body)
    assert exc_info.value.status_code == HTTP_BAD_REQUEST
    assert exc_info.value.body_excerpt == body


@pytest.mark.parametrize(
    ("status_code", "code"),
    [
        (HTTP_CONFLICT, "bad_request"),
        (HTTP_BAD_REQUEST, "equal_rank"),
        (HTTP_INTERNAL_SERVER_ERROR, "not_ready"),
        (HTTP_BAD_REQUEST, "request_timeout"),
    ],
)
def test_decode_refusal_known_code_at_wrong_status_fails_closed(
    status_code: int,
    code: str,
) -> None:
    """A known refusal code returned at the wrong HTTP status fails closed with ProtocolError."""
    body = json.dumps({"error": code, "message": "wrong status"})
    with pytest.raises(ProtocolError) as exc_info:
        decode_refusal(status_code, body)
    assert exc_info.value.status_code == status_code
    assert exc_info.value.body_excerpt == body


@pytest.mark.parametrize(
    ("status_code", "body"),
    [
        (HTTP_BAD_GATEWAY, "<html>502 Bad Gateway</html>"),
        (HTTP_INTERNAL_SERVER_ERROR, ""),
        (HTTP_BAD_REQUEST, "[]"),
        (HTTP_BAD_REQUEST, '{"message": "missing error"}'),
        (HTTP_BAD_REQUEST, '{"error": "bad_request"}'),
        (HTTP_BAD_REQUEST, '{"error": 123, "message": "non-string code"}'),
        (HTTP_BAD_REQUEST, '{"error": "bad_request", "message": 456}'),
    ],
)
def test_decode_refusal_malformed_or_non_json_body_fails_closed(
    status_code: int,
    body: str,
) -> None:
    """Non-JSON, empty, or malformed refusal bodies fail closed with ProtocolError."""
    with pytest.raises(ProtocolError) as exc_info:
        decode_refusal(status_code, body)
    assert exc_info.value.status_code == status_code
    expected_excerpt = body or None
    assert exc_info.value.body_excerpt == expected_excerpt


def test_decode_refusal_truncates_body_excerpt_at_256_chars() -> None:
    """Long malformed refusal bodies are truncated to 256 characters in body_excerpt."""
    long_body = "z" * (BODY_EXCERPT_MAX_CHARS + 100)
    with pytest.raises(ProtocolError) as exc_info:
        decode_refusal(HTTP_SERVICE_UNAVAILABLE, long_body)
    assert exc_info.value.status_code == HTTP_SERVICE_UNAVAILABLE
    assert exc_info.value.body_excerpt is not None
    assert len(exc_info.value.body_excerpt) == BODY_EXCERPT_MAX_CHARS
