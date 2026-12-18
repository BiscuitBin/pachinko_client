# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the shared refusal decoder and fail-closed protocol handling."""

import copy
import io
import json
import pickle

import httpx2
import pytest
import respx2

import pachinko_client
from pachinko_client import PachinkoClient
from pachinko_client._codecs import LeaseId
from pachinko_client._errors import (
    BODY_EXCERPT_MAX_CHARS,
    BadRequestError,
    BodyTooLargeError,
    ClientClosedError,
    EqualRankError,
    InvalidArgumentError,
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
    TransportError,
    TransportTimeoutError,
)
from pachinko_client._hold_lease import LeaseLostError, LeaseReleaseError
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
    body = json.dumps({"error": code, "message": "verbatim text", "extra_field": 1}).encode()
    err = decode_refusal(status_code, body)
    assert type(err) is exc_cls
    assert isinstance(err, RefusalError)
    assert isinstance(err, PachinkoError)
    assert err.status_code == status_code
    assert err.code == code
    assert err.message == "verbatim text"


def test_decode_refusal_pull_timeout_path() -> None:
    """408 request_timeout with pull_consumer_id yields PullTimeoutError; other codes do not."""
    body = json.dumps({"error": "request_timeout", "message": "owner busy"}).encode()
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
        json.dumps({"error": "bad_request", "message": "invalid"}).encode(),
        pull_consumer_id="consumer-1",
    )
    assert type(other) is BadRequestError


def test_decode_refusal_unknown_code_fails_closed() -> None:
    """An unknown refusal code fails closed with ProtocolError."""
    body = json.dumps({"error": "future_refusal_code", "message": "not yet known"})
    with pytest.raises(ProtocolError) as exc_info:
        decode_refusal(HTTP_BAD_REQUEST, body.encode())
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
        decode_refusal(status_code, body.encode())
    assert exc_info.value.status_code == status_code
    assert exc_info.value.body_excerpt == body


@pytest.mark.parametrize(
    ("status_code", "body"),
    [
        (HTTP_BAD_GATEWAY, b"<html>502 Bad Gateway</html>"),
        (HTTP_INTERNAL_SERVER_ERROR, b""),
        (HTTP_BAD_REQUEST, b"[]"),
        (HTTP_BAD_REQUEST, b'{"message": "missing error"}'),
        (HTTP_BAD_REQUEST, b'{"error": "bad_request"}'),
        (HTTP_BAD_REQUEST, b'{"error": 123, "message": "non-string code"}'),
        (HTTP_BAD_REQUEST, b'{"error": "bad_request", "message": 456}'),
        (HTTP_BAD_REQUEST, b'{"error": "bad_request", "message": "x", "n": ' + b"9" * 5000 + b"}"),
        (HTTP_BAD_REQUEST, (b"[" * 2000) + (b"]" * 2000)),
        (HTTP_BAD_REQUEST, b'{"error": "bad_request", "message": "\xff\xfe"}'),
    ],
)
def test_decode_refusal_malformed_or_non_json_body_fails_closed(
    status_code: int,
    body: bytes,
) -> None:
    """Non-JSON, invalid-UTF-8, oversized-int, deeply nested, or bad refusal bodies fail closed."""
    with pytest.raises(ProtocolError) as exc_info:
        decode_refusal(status_code, body)
    assert exc_info.value.status_code == status_code
    decoded = body.decode("utf-8", errors="replace")
    expected_excerpt = decoded[:BODY_EXCERPT_MAX_CHARS] or None
    assert exc_info.value.body_excerpt == expected_excerpt


def test_decode_refusal_truncates_body_excerpt_at_256_chars() -> None:
    """Long malformed refusal bodies are truncated to 256 characters in body_excerpt."""
    long_body = b"z" * (BODY_EXCERPT_MAX_CHARS + 100)
    with pytest.raises(ProtocolError) as exc_info:
        decode_refusal(HTTP_SERVICE_UNAVAILABLE, long_body)
    assert exc_info.value.status_code == HTTP_SERVICE_UNAVAILABLE
    assert exc_info.value.body_excerpt is not None
    assert len(exc_info.value.body_excerpt) == BODY_EXCERPT_MAX_CHARS


BASE_URL = "http://pachinko.invalid"
HTTP_CREATED = 201
HTTP_FOUND = 302
HTTP_TEMPORARY_REDIRECT = 307
HTTP_NOT_FOUND = 404
HTTP_URI_TOO_LONG = 414


@pytest.mark.parametrize(("status_code", "code", "exc_cls"), EXPECTED_REFUSAL_ROWS)
async def test_client_refusal_decoder_table_through_respx2(
    respx2_router: respx2.MockRouter,
    status_code: int,
    code: str,
    exc_cls: type[RefusalError],
) -> None:
    """Every row of the 11-row Errors table raises its typed RefusalError via respx2."""
    route = respx2_router.get(f"{BASE_URL}/healthz").respond(
        status_code,
        json={"error": code, "message": f"detail for {code}"},
    )
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(exc_cls) as exc_info:
            await client.healthz()
    assert type(exc_info.value) is exc_cls
    assert not isinstance(exc_info.value, PullTimeoutError)
    assert exc_info.value.status_code == status_code
    assert exc_info.value.code == code
    assert exc_info.value.message == f"detail for {code}"
    assert route.call_count == 1


@pytest.mark.parametrize(
    ("status_code", "body", "content_type"),
    [
        (HTTP_BAD_REQUEST, '{"error": "unknown_code", "message": "x"}', "application/json"),
        (HTTP_CONFLICT, '{"error": "bad_request", "message": "wrong"}', "application/json"),
        (HTTP_BAD_GATEWAY, "<html>bad gateway</html>", "text/html"),
        (HTTP_BAD_REQUEST, '{"message": "no error key"}', "application/json"),
        (HTTP_NOT_FOUND, "", "text/plain"),
        (HTTP_URI_TOO_LONG, "", "text/plain"),
        (HTTP_INTERNAL_SERVER_ERROR, "", "text/plain"),
        (HTTP_CREATED, "created", "text/plain"),
        (HTTP_FOUND, "", "text/plain"),
        (HTTP_TEMPORARY_REDIRECT, "", "text/plain"),
    ],
)
async def test_client_fails_closed_on_protocol_violations_through_respx2(
    respx2_router: respx2.MockRouter,
    status_code: int,
    body: str,
    content_type: str,
) -> None:
    """Unknown codes, wrong statuses, non-JSON, and unexpected statuses fail closed."""
    headers = {"Content-Type": content_type}
    if status_code in {HTTP_FOUND, HTTP_TEMPORARY_REDIRECT}:
        headers["Location"] = f"{BASE_URL}/redirected"
    route = respx2_router.get(f"{BASE_URL}/healthz").respond(
        status_code,
        content=body.encode("utf-8"),
        headers=headers,
    )
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.healthz()
    assert exc_info.value.status_code == status_code
    assert route.call_count == 1


async def test_client_rejects_invalid_utf8_refusal_even_with_latin1_charset(
    respx2_router: respx2.MockRouter,
) -> None:
    """Raw refusal bytes are decoded as strict UTF-8 regardless of charset header."""
    raw = b'{"error": "bad_request", "message": "bad\xe9"}'
    respx2_router.get(f"{BASE_URL}/healthz").respond(
        HTTP_BAD_REQUEST,
        content=raw,
        headers={"Content-Type": "application/json; charset=latin-1"},
    )
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.healthz()
    assert exc_info.value.status_code == HTTP_BAD_REQUEST
    assert exc_info.value.body_excerpt == '{"error": "bad_request", "message": "bad\ufffd"}'


@pytest.mark.parametrize(
    "content_type",
    [
        "application/json; charset=hex",
        "application/json; charset=zlib",
        "application/json; charset=utf-16",
    ],
)
async def test_client_refusal_ignores_hostile_charset_headers(
    respx2_router: respx2.MockRouter,
    content_type: str,
) -> None:
    """Hostile charset headers (hex, zlib, utf-16 no BOM) never raise raw codec errors."""
    respx2_router.get(f"{BASE_URL}/healthz").mock(
        side_effect=[
            httpx2.Response(
                HTTP_BAD_REQUEST,
                content=b'{"error": "bad_request", "message": "x"}',
                headers={"Content-Type": content_type},
            ),
            httpx2.Response(
                HTTP_BAD_REQUEST,
                content=b"\xff",
                headers={"Content-Type": content_type},
            ),
        ]
    )
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(BadRequestError) as refusal_err:
            await client.healthz()
        assert refusal_err.value.message == "x"

        with pytest.raises(ProtocolError) as proto_err:
            await client.healthz()
        assert proto_err.value.status_code == HTTP_BAD_REQUEST
        assert proto_err.value.body_excerpt == "\ufffd"


async def test_client_maps_transport_errors_through_respx2(
    respx2_router: respx2.MockRouter,
) -> None:
    """ConnectError, ReadTimeout, ConnectTimeout, and closed connections map cleanly."""
    connect_exc = httpx2.ConnectError("connection refused")
    respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=connect_exc)
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(TransportError) as err:
            await client.healthz()
    assert type(err.value) is TransportError
    assert err.value.__cause__ is connect_exc

    read_timeout_exc = httpx2.ReadTimeout("timed out reading")
    respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=read_timeout_exc)
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(TransportTimeoutError) as timeout_err:
            await client.healthz()
    assert isinstance(timeout_err.value, TransportError)
    assert timeout_err.value.__cause__ is read_timeout_exc

    connect_timeout_exc = httpx2.ConnectTimeout("timed out connecting")
    respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=connect_timeout_exc)
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(TransportTimeoutError) as connect_timeout_err:
            await client.healthz()
    assert connect_timeout_err.value.__cause__ is connect_timeout_exc

    closed_exc = httpx2.RemoteProtocolError("server disconnected without sending a response")
    respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=closed_exc)
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(TransportError) as closed_err:
            await client.healthz()
    assert type(closed_err.value) is TransportError
    assert closed_err.value.__cause__ is closed_exc

    read_err_exc = httpx2.ReadError("connection reset by peer")
    respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=read_err_exc)
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(TransportError) as read_err:
            await client.healthz()
    assert type(read_err.value) is TransportError
    assert read_err.value.__cause__ is read_err_exc


async def test_client_maps_invalid_url_http_status_hook_and_propagates_foreign_exc(
    respx2_router: respx2.MockRouter,
) -> None:
    """InvalidURL -> InvalidArgumentError; HTTPStatusError -> ProtocolError; foreign passes."""
    invalid_url_exc = httpx2.InvalidURL("URL too long")
    respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=invalid_url_exc)
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as inv_err:
            await client.healthz()
    assert inv_err.value.__cause__ is invalid_url_exc

    async def _raise_for_status(response: httpx2.Response) -> None:
        await response.aread()
        response.raise_for_status()

    respx2_router.get(f"{BASE_URL}/healthz").respond(
        HTTP_INTERNAL_SERVER_ERROR,
        text="upstream failure",
    )
    async with (
        httpx2.AsyncClient(event_hooks={"response": [_raise_for_status]}) as supplied,
        PachinkoClient(BASE_URL, http_client=supplied) as client,
    ):
        with pytest.raises(ProtocolError) as proto_err:
            await client.healthz()
    assert proto_err.value.status_code == HTTP_INTERNAL_SERVER_ERROR
    assert proto_err.value.body_excerpt == "upstream failure"
    assert isinstance(proto_err.value.__cause__, httpx2.HTTPStatusError)

    respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=ValueError("foreign boom"))
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ValueError, match="foreign boom"):
            await client.healthz()

    async def _foreign_hook(_response: httpx2.Response) -> None:
        msg = "hook foreign boom"
        raise KeyError(msg)

    respx2_router.get(f"{BASE_URL}/healthz").respond(200, content=b"ok")
    async with (
        httpx2.AsyncClient(event_hooks={"response": [_foreign_hook]}) as supplied,
        PachinkoClient(BASE_URL, http_client=supplied) as client,
    ):
        with pytest.raises(KeyError, match="hook foreign boom"):
            await client.healthz()


@pytest.mark.parametrize(
    "target_base_url",
    [
        pytest.param(BASE_URL, id="good-host"),
        pytest.param("http://a..b", id="bad-host"),
    ],
)
@pytest.mark.parametrize(
    "hook_exc",
    [
        pytest.param(UnicodeError("label empty or too long"), id="plain-unicode-error"),
        pytest.param(
            UnicodeEncodeError("utf-8", "x", 0, 1, "hook encode boom"),
            id="utf8-unicode-encode-error",
        ),
        pytest.param(
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "hook decode boom"),
            id="utf8-unicode-decode-error",
        ),
        pytest.param(
            UnicodeEncodeError("idna", "x", 0, 1, "hook idna boom"),
            id="idna-unicode-encode-error",
        ),
    ],
)
async def test_caller_request_hook_unicode_error_propagates_unchanged(
    target_base_url: str,
    hook_exc: UnicodeError,
) -> None:
    """Request hooks raising UTF-8 or IDNA UnicodeError pass through on good and bad hosts."""

    async def _bad_unicode_hook(_request: httpx2.Request) -> None:
        raise hook_exc

    async with (
        httpx2.AsyncClient(
            trust_env=False,
            event_hooks={"request": [_bad_unicode_hook]},
        ) as supplied,
        PachinkoClient(target_base_url, http_client=supplied) as client,
    ):
        with pytest.raises(type(hook_exc)) as exc_info:
            await client.healthz()
    assert exc_info.value is hook_exc


@pytest.mark.parametrize(
    "hook_exc",
    [
        pytest.param(UnicodeError("label empty or too long"), id="plain-unicode-error"),
        pytest.param(
            UnicodeEncodeError("utf-8", "x", 0, 1, "hook encode boom"),
            id="utf8-unicode-encode-error",
        ),
        pytest.param(
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "hook decode boom"),
            id="utf8-unicode-decode-error",
        ),
        pytest.param(
            UnicodeEncodeError("idna", "x", 0, 1, "hook idna boom"),
            id="idna-unicode-encode-error",
        ),
    ],
)
async def test_caller_response_hook_unicode_error_propagates_unchanged(
    respx2_router: respx2.MockRouter,
    hook_exc: UnicodeError,
) -> None:
    """Response hooks raising plain, UTF-8, or IDNA UnicodeError pass through unchanged."""

    async def _bad_unicode_hook(_response: httpx2.Response) -> None:
        raise hook_exc

    respx2_router.get(f"{BASE_URL}/healthz").respond(200, content=b"ok")
    async with (
        httpx2.AsyncClient(
            trust_env=False,
            event_hooks={"response": [_bad_unicode_hook]},
        ) as supplied,
        PachinkoClient(BASE_URL, http_client=supplied) as client,
    ):
        with pytest.raises(type(hook_exc)) as exc_info:
            await client.healthz()
    assert exc_info.value is hook_exc


async def test_owned_client_respx2_unicode_decode_error_propagates_unchanged(
    respx2_router: respx2.MockRouter,
) -> None:
    """A respx2 side effect raising UnicodeDecodeError on an owned client passes through."""
    decode_exc = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
    respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=decode_exc)
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(UnicodeDecodeError) as exc_info:
            await client.healthz()
    assert exc_info.value is decode_exc


async def test_no_automatic_retry_on_408_503_or_transport_failure(
    respx2_router: respx2.MockRouter,
) -> None:
    """408 request_timeout, 503 not_ready, and transport errors are never retried automatically."""
    route_408 = respx2_router.get(f"{BASE_URL}/healthz").respond(
        HTTP_REQUEST_TIMEOUT,
        json={"error": "request_timeout", "message": "busy"},
    )
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(RequestTimeoutError):
            await client.healthz()
    assert route_408.call_count == 1

    respx2_router.clear()
    route_503_healthz = respx2_router.get(f"{BASE_URL}/healthz").respond(
        HTTP_SERVICE_UNAVAILABLE,
        json={"error": "not_ready", "message": "stopping"},
    )
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(NotReadyError):
            await client.healthz()
    assert route_503_healthz.call_count == 1

    respx2_router.clear()
    route_503_readyz = respx2_router.get(f"{BASE_URL}/readyz").respond(
        HTTP_SERVICE_UNAVAILABLE,
        json={"error": "not_ready", "message": "starting"},
    )
    async with PachinkoClient(BASE_URL) as client:
        status = await client.readyz()
    assert status.ready is False
    assert route_503_readyz.call_count == 1

    respx2_router.clear()
    route_conn = respx2_router.get(f"{BASE_URL}/healthz").mock(
        side_effect=httpx2.ConnectError("down"),
    )
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(TransportError):
            await client.healthz()
    assert route_conn.call_count == 1

    respx2_router.clear()
    route_timeout = respx2_router.get(f"{BASE_URL}/healthz").mock(
        side_effect=httpx2.ReadTimeout("slow"),
    )
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(TransportTimeoutError):
            await client.healthz()
    assert route_timeout.call_count == 1


@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
def test_decode_refusal_rejects_non_standard_json_constants(constant: bytes) -> None:
    """Refusal bodies containing NaN, Infinity, or -Infinity fail closed with ProtocolError."""
    body = b'{"error": "bad_request", "message": "x", "extra": ' + constant + b"}"
    with pytest.raises(ProtocolError) as exc_info:
        decode_refusal(HTTP_BAD_REQUEST, body)
    assert exc_info.value.status_code == HTTP_BAD_REQUEST
    assert exc_info.value.body_excerpt == body.decode("utf-8")


def _sample_exported_errors() -> list[PachinkoError]:
    """Construct one instance of every exported PachinkoError class."""
    sample_lease_id = LeaseId("01960c90-7c4e-7b2a-9a1b-1234567890ab")
    samples: list[PachinkoError] = [
        PachinkoError("base detail"),
        ClientClosedError("client closed"),
        InvalidArgumentError("bad arg"),
        TransportError("socket closed"),
        TransportTimeoutError("read timed out"),
        ProtocolError("bad wire", status_code=HTTP_BAD_GATEWAY, body_excerpt="<html>502</html>"),
        RefusalError(status_code=HTTP_BAD_REQUEST, code="bad_request", message="verbatim"),
        *[
            exc_cls(status_code=status_code, code=code, message="refusal message")
            for status_code, code, exc_cls in EXPECTED_REFUSAL_ROWS
        ],
        PullTimeoutError(
            status_code=HTTP_REQUEST_TIMEOUT,
            code="request_timeout",
            message="owner busy",
            consumer_id="worker-9",
        ),
        LeaseLostError(
            sample_lease_id,
            "consumer-1",
            LeaseNotActiveError(
                status_code=HTTP_CONFLICT,
                code="lease_not_active",
                message="lease lapsed",
            ),
        ),
        LeaseReleaseError(
            sample_lease_id,
            "consumer-1",
            TransportError("socket closed"),
            timed_out=False,
        ),
        LeaseReleaseError(
            sample_lease_id,
            "consumer-1",
            None,
            timed_out=True,
        ),
    ]
    return samples


def _assert_same_error(original: PachinkoError, restored: object) -> None:
    """Assert a copied or unpickled error preserves class, message, notes, and all attributes."""
    assert type(restored) is type(original)
    assert isinstance(restored, PachinkoError)
    assert str(restored) == str(original)
    assert restored.args == original.args
    assert restored.detail == original.detail
    assert getattr(restored, "__notes__", None) == getattr(original, "__notes__", None)
    if isinstance(original, ProtocolError):
        assert isinstance(restored, ProtocolError)
        assert restored.status_code == original.status_code
        assert restored.body_excerpt == original.body_excerpt
    if isinstance(original, RefusalError):
        assert isinstance(restored, RefusalError)
        assert restored.status_code == original.status_code
        assert restored.code == original.code
        assert restored.message == original.message
    if isinstance(original, PullTimeoutError):
        assert isinstance(restored, PullTimeoutError)
        assert restored.consumer_id == original.consumer_id
    if isinstance(original, LeaseLostError):
        assert isinstance(restored, LeaseLostError)
        assert restored.lease_id == original.lease_id
        assert restored.consumer_id == original.consumer_id
        assert type(restored.cause) is type(original.cause)
        assert str(restored.cause) == str(original.cause)
    if isinstance(original, LeaseReleaseError):
        assert isinstance(restored, LeaseReleaseError)
        assert restored.lease_id == original.lease_id
        assert restored.consumer_id == original.consumer_id
        assert restored.timed_out is original.timed_out
        if original.cause is None:
            assert restored.cause is None
        else:
            assert type(restored.cause) is type(original.cause)
            assert str(restored.cause) == str(original.cause)


_ALLOWED_PICKLE_MODULES = frozenset(
    {
        "pachinko_client._codecs",
        "pachinko_client._errors",
        "pachinko_client._hold_lease",
    },
)


class _ErrorUnpickler(pickle.Unpickler):
    """Restricted unpickler allowing only pachinko_client error and codec globals."""

    def find_class(self, module: str, name: str) -> object:
        """Allow only pachinko_client error, lease-helper, and codec pickle globals."""
        if module not in _ALLOWED_PICKLE_MODULES:
            msg = f"Unexpected pickle global: {module}.{name}"
            raise pickle.UnpicklingError(msg)
        return super().find_class(module, name)


def test_all_exported_errors_round_trip_copy_deepcopy_and_pickle() -> None:
    """Every exported PachinkoError subclass supports copy, deepcopy, and pickle with notes."""
    samples = _sample_exported_errors()
    exported_error_classes = {
        obj
        for name in pachinko_client.__all__
        if isinstance((obj := getattr(pachinko_client, name)), type)
        and issubclass(obj, PachinkoError)
    }
    assert {type(exc) for exc in samples} == exported_error_classes

    for exc in samples:
        exc.add_note("attached context note")
        _assert_same_error(exc, copy.copy(exc))
        _assert_same_error(exc, copy.deepcopy(exc))
        raw = pickle.dumps(exc)
        restored = _ErrorUnpickler(io.BytesIO(raw)).load()
        _assert_same_error(exc, restored)
