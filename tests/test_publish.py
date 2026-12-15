# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Library tests for `PachinkoClient.publish` using `respx2`."""

import base64
import json
from dataclasses import dataclass
from http import HTTPStatus
from typing import cast

import httpx2
import pytest
import respx2

from pachinko_client import (
    BadRequestError,
    BodyTooLargeError,
    ClientClosedError,
    EqualRankError,
    InvalidArgumentError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    MarkConflictError,
    NotReadyError,
    PachinkoClient,
    PayloadTooLargeError,
    ProtocolError,
    PublishOutcome,
    PullTimeoutError,
    RecordNotHeldError,
    RefusalError,
    RequestTimeoutError,
    TooManyRowsError,
    TransportError,
    TransportTimeoutError,
)

BASE_URL = "http://pachinko.invalid"
PREFIX_BASE_URL = "http://pachinko.invalid/api/v1"
MIN_INT64 = -(2**63)
MAX_INT64 = (2**63) - 1
HTTPX_MAX_URL_LEN = 65536
T60_OVERLONG_KEY_LEN = 1025


@dataclass(frozen=True, slots=True)
class _RefusalCase:
    status_code: HTTPStatus
    code: str
    message: str
    exc_type: type[RefusalError]


@dataclass(frozen=True, slots=True)
class _ProtocolFailureCase:
    label: str
    response: httpx2.Response


ALL_REFUSAL_CASES: list[_RefusalCase] = [
    _RefusalCase(HTTPStatus.BAD_REQUEST, "bad_request", "invalid json body", BadRequestError),
    _RefusalCase(
        HTTPStatus.FORBIDDEN,
        "lease_not_yours",
        "lease belongs to another consumer",
        LeaseNotYoursError,
    ),
    _RefusalCase(
        HTTPStatus.NOT_FOUND,
        "record_not_held",
        "record is not in held set",
        RecordNotHeldError,
    ),
    _RefusalCase(
        HTTPStatus.REQUEST_TIMEOUT,
        "request_timeout",
        "request timed out waiting for owner",
        RequestTimeoutError,
    ),
    _RefusalCase(
        HTTPStatus.CONFLICT,
        "equal_rank",
        "record already exists at rank 10",
        EqualRankError,
    ),
    _RefusalCase(
        HTTPStatus.CONFLICT,
        "lease_not_active",
        "lease has already ended",
        LeaseNotActiveError,
    ),
    _RefusalCase(
        HTTPStatus.CONFLICT,
        "mark_conflict",
        "record already marked differently",
        MarkConflictError,
    ),
    _RefusalCase(
        HTTPStatus.CONTENT_TOO_LARGE,
        "too_many_rows",
        "batch exceeds max rows",
        TooManyRowsError,
    ),
    _RefusalCase(
        HTTPStatus.CONTENT_TOO_LARGE,
        "payload_too_large",
        "row 1 payload exceeds limit",
        PayloadTooLargeError,
    ),
    _RefusalCase(
        HTTPStatus.CONTENT_TOO_LARGE,
        "body_too_large",
        "request body exceeds 16 MiB",
        BodyTooLargeError,
    ),
    _RefusalCase(
        HTTPStatus.SERVICE_UNAVAILABLE,
        "not_ready",
        "stopping",
        NotReadyError,
    ),
]

PROTOCOL_FAILURE_CASES: list[_ProtocolFailureCase] = [
    _ProtocolFailureCase(
        "outcome-equal-rank",
        httpx2.Response(HTTPStatus.OK, json={"outcome": "equal_rank"}),
    ),
    _ProtocolFailureCase(
        "outcome-unknown",
        httpx2.Response(HTTPStatus.OK, json={"outcome": "unknown_value"}),
    ),
    _ProtocolFailureCase(
        "outcome-empty",
        httpx2.Response(HTTPStatus.OK, json={"outcome": ""}),
    ),
    _ProtocolFailureCase(
        "outcome-missing",
        httpx2.Response(HTTPStatus.OK, json={}),
    ),
    _ProtocolFailureCase(
        "outcome-int",
        httpx2.Response(HTTPStatus.OK, json={"outcome": 123}),
    ),
    _ProtocolFailureCase(
        "outcome-none",
        httpx2.Response(HTTPStatus.OK, json={"outcome": None}),
    ),
    _ProtocolFailureCase(
        "outcome-bool",
        httpx2.Response(HTTPStatus.OK, json={"outcome": True}),
    ),
    _ProtocolFailureCase(
        "outcome-list",
        httpx2.Response(HTTPStatus.OK, json={"outcome": []}),
    ),
    _ProtocolFailureCase(
        "200-json-array",
        httpx2.Response(HTTPStatus.OK, json=["created"]),
    ),
    _ProtocolFailureCase(
        "200-invalid-json",
        httpx2.Response(HTTPStatus.OK, content=b"not-json"),
    ),
    _ProtocolFailureCase(
        "status-201",
        httpx2.Response(HTTPStatus.CREATED, json={"outcome": "created"}),
    ),
    _ProtocolFailureCase(
        "status-mismatch-400-equal-rank",
        httpx2.Response(
            HTTPStatus.BAD_REQUEST,
            json={"error": "equal_rank", "message": "wrong status"},
        ),
    ),
    _ProtocolFailureCase(
        "status-mismatch-409-bad-request",
        httpx2.Response(
            HTTPStatus.CONFLICT,
            json={"error": "bad_request", "message": "wrong status"},
        ),
    ),
    _ProtocolFailureCase(
        "unknown-refusal-code",
        httpx2.Response(
            HTTPStatus.BAD_REQUEST,
            json={"error": "invalid_record_name", "message": "future T60 code"},
        ),
    ),
]

STRICT_WIRE_FAILURE_CASES: list[_ProtocolFailureCase] = [
    _ProtocolFailureCase(
        "invalid-utf8-latin1",
        httpx2.Response(
            HTTPStatus.OK,
            content=b'{"outcome": "cre\xffated"}',
            headers={"Content-Type": "application/json; charset=latin-1"},
        ),
    ),
    _ProtocolFailureCase(
        "json-nan",
        httpx2.Response(
            HTTPStatus.OK,
            content=b'{"outcome": "created", "extra": NaN}',
            headers={"Content-Type": "application/json"},
        ),
    ),
    _ProtocolFailureCase(
        "json-infinity",
        httpx2.Response(
            HTTPStatus.OK,
            content=b'{"outcome": "created", "extra": Infinity}',
            headers={"Content-Type": "application/json"},
        ),
    ),
    _ProtocolFailureCase(
        "json-neg-infinity",
        httpx2.Response(
            HTTPStatus.OK,
            content=b'{"outcome": "created", "extra": -Infinity}',
            headers={"Content-Type": "application/json"},
        ),
    ),
    _ProtocolFailureCase(
        "status-204",
        httpx2.Response(HTTPStatus.NO_CONTENT, content=b""),
    ),
]


@pytest.mark.parametrize(
    ("wire_outcome", "expected"),
    [
        ("created", PublishOutcome.CREATED),
        ("new_key", PublishOutcome.NEW_KEY),
        ("superseded", PublishOutcome.SUPERSEDED),
        ("stale", PublishOutcome.STALE),
    ],
)
async def test_publish_outcomes_and_exact_two_key_body(
    respx2_router: respx2.MockRouter,
    wire_outcome: str,
    expected: PublishOutcome,
) -> None:
    """`publish` sends PUT with exact two-key body and decodes each `PublishOutcome`."""
    route = respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(
        return_value=httpx2.Response(
            HTTPStatus.OK,
            json={"outcome": wire_outcome, "ignored_future_field": True},
        )
    )

    async with PachinkoClient(BASE_URL) as client:
        outcome = await client.publish("orders", "rec-1", 42, b"hello")

    assert outcome is expected
    assert route.call_count == 1
    request = route.calls.last.request
    assert request.method == "PUT"
    assert request.url.raw_path == b"/pockets/orders/records/rec-1"
    decoded: object = json.loads(request.content.decode("utf-8"))
    assert decoded == {"rank": 42, "payload": "aGVsbG8="}
    assert isinstance(decoded, dict)
    assert set(decoded.keys()) == {"rank", "payload"}


@pytest.mark.parametrize(
    ("raw_key", "encoded_segment"),
    [
        ("plain-key", "plain-key"),
        ("a/b", "a%2Fb"),
        ("%", "%25"),
        ("a b", "a%20b"),
        ("é", "%C3%A9"),
        (".", "%2E"),
        ("..", "%2E%2E"),
        ("a\x00b", "a%00b"),
        ("a\rb", "a%0Db"),
        ("a\nb", "a%0Ab"),
    ],
    ids=[
        "plain",
        "slash",
        "percent",
        "space",
        "non-ascii",
        "dot",
        "dotdot",
        "t60-nul",
        "t60-cr",
        "t60-lf",
    ],
)
@pytest.mark.parametrize("position", ["pocket_key", "record_key"])
async def test_publish_percent_encodes_keys_and_does_not_enforce_t60_rules(
    respx2_router: respx2.MockRouter,
    raw_key: str,
    encoded_segment: str,
    position: str,
) -> None:
    """Keys are percent-encoded in both positions, including `.`/`..` and unlanded T60 chars."""
    if position == "pocket_key":
        pocket_key, record_key = raw_key, "rec-1"
        expected_path = f"/pockets/{encoded_segment}/records/rec-1"
    else:
        pocket_key, record_key = "orders", raw_key
        expected_path = f"/pockets/orders/records/{encoded_segment}"

    route = respx2_router.put(f"{BASE_URL}{expected_path}").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "created"})
    )

    async with PachinkoClient(BASE_URL) as client:
        outcome = await client.publish(pocket_key, record_key, 1, b"x")

    assert outcome is PublishOutcome.CREATED
    assert route.call_count == 1
    assert route.calls.last.request.url.raw_path == expected_path.encode("ascii")


@pytest.mark.parametrize("position", ["pocket_key", "record_key"])
async def test_publish_allows_over_1024_byte_keys_before_t60(
    respx2_router: respx2.MockRouter,
    position: str,
) -> None:
    """Unlanded T60's 1,024-byte full-name cap is not enforced in either key position."""
    long_key = "k" * T60_OVERLONG_KEY_LEN
    if position == "pocket_key":
        pocket_key, record_key = long_key, "r"
        expected_path = f"/pockets/{long_key}/records/r"
    else:
        pocket_key, record_key = "p", long_key
        expected_path = f"/pockets/p/records/{long_key}"

    route = respx2_router.put(f"{BASE_URL}{expected_path}").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "created"})
    )

    async with PachinkoClient(BASE_URL) as client:
        outcome = await client.publish(pocket_key, record_key, 1, b"")

    assert outcome is PublishOutcome.CREATED
    assert route.call_count == 1
    assert route.calls.last.request.url.raw_path == expected_path.encode("ascii")


@pytest.mark.parametrize("client_mode", ["owned", "supplied"])
async def test_publish_preserves_base_url_path_prefix_for_owned_and_supplied_clients(
    respx2_router: respx2.MockRouter,
    client_mode: str,
) -> None:
    """Both owned and supplied clients send encoded paths under a base-URL path prefix."""
    expected_path = "/api/v1/pockets/a%2Fb/records/%2E%2E"
    route = respx2_router.put(f"{BASE_URL}{expected_path}").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "new_key"})
    )

    if client_mode == "supplied":
        async with (
            httpx2.AsyncClient(base_url="http://ignored.invalid/other") as supplied,
            PachinkoClient(PREFIX_BASE_URL, http_client=supplied) as client,
        ):
            outcome = await client.publish("a/b", "..", 0, b"hi")
    else:
        async with PachinkoClient(PREFIX_BASE_URL) as client:
            outcome = await client.publish("a/b", "..", 0, b"hi")

    assert outcome is PublishOutcome.NEW_KEY
    assert route.call_count == 1
    assert route.calls.last.request.url.raw_path == expected_path.encode("ascii")


@pytest.mark.parametrize("position", ["pocket_key", "record_key"])
@pytest.mark.parametrize(
    "bad_key",
    ["", "\ud800", 123, b"key", None],
    ids=["empty", "lone-surrogate", "int", "bytes", "none"],
)
async def test_publish_rejects_invalid_keys_before_sending(
    respx2_router: respx2.MockRouter,
    position: str,
    bad_key: object,
) -> None:
    """Empty, non-str, and lone-surrogate keys fail fast naming the argument with zero calls."""
    pocket_key = cast("str", bad_key) if position == "pocket_key" else "orders"
    record_key = cast("str", bad_key) if position == "record_key" else "rec-1"

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError, match=position):
            await client.publish(pocket_key, record_key, 1, b"ok")

    assert len(respx2_router.calls) == 0


async def test_publish_owned_client_url_over_httpx2_limit_raises_invalid_argument(
    respx2_router: respx2.MockRouter,
) -> None:
    """An owned client route path over 65,536 chars maps `httpx2.InvalidURL` cleanly."""
    overhead = len("/pockets//records/r")
    oversized_pocket = "p" * (HTTPX_MAX_URL_LEN + 1 - overhead)
    assert len(f"/pockets/{oversized_pocket}/records/r") == HTTPX_MAX_URL_LEN + 1

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await client.publish(oversized_pocket, "r", 1, b"")

    assert isinstance(exc_info.value.__cause__, httpx2.InvalidURL)
    assert len(respx2_router.calls) == 0


async def test_publish_supplied_client_absolute_url_length_boundary(
    respx2_router: respx2.MockRouter,
) -> None:
    """A supplied client sends 65,536-char absolute URLs and refuses 65,537-char ones."""
    overhead = len(f"{BASE_URL}/pockets//records/r")
    exact_limit_pocket = "p" * (HTTPX_MAX_URL_LEN - overhead)
    exact_url = f"{BASE_URL}/pockets/{exact_limit_pocket}/records/r"
    assert len(exact_url) == HTTPX_MAX_URL_LEN

    route = respx2_router.put(exact_url).mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "created"})
    )

    async with (
        httpx2.AsyncClient() as supplied,
        PachinkoClient(BASE_URL, http_client=supplied) as client,
    ):
        outcome = await client.publish(exact_limit_pocket, "r", 1, b"ok")
        assert outcome is PublishOutcome.CREATED
        assert route.call_count == 1

        over_limit_pocket = exact_limit_pocket + "p"
        assert len(f"{BASE_URL}/pockets/{over_limit_pocket}/records/r") == HTTPX_MAX_URL_LEN + 1
        with pytest.raises(InvalidArgumentError) as exc_info:
            await client.publish(over_limit_pocket, "r", 1, b"ok")

    assert isinstance(exc_info.value.__cause__, httpx2.InvalidURL)
    assert len(respx2_router.calls) == 1


@pytest.mark.parametrize(
    "status_code",
    [HTTPStatus.URI_TOO_LONG, HTTPStatus.NOT_FOUND],
    ids=["414-empty", "404-empty"],
)
async def test_publish_router_empty_414_and_404_raise_protocol_error(
    respx2_router: respx2.MockRouter,
    status_code: HTTPStatus,
) -> None:
    """An empty 414 URI Too Long or empty router 404 fails closed with `ProtocolError`."""
    respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(
        return_value=httpx2.Response(status_code, content=b"")
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.publish("orders", "rec-1", 1, b"ok")

    assert exc_info.value.status_code == status_code
    assert exc_info.value.body_excerpt is None


@pytest.mark.parametrize("rank", [MIN_INT64, 0, MAX_INT64], ids=["min-i64", "zero", "max-i64"])
async def test_publish_rank_int64_boundaries_round_trip(
    respx2_router: respx2.MockRouter,
    rank: int,
) -> None:
    """Signed 64-bit boundary ranks round-trip intact in the JSON body."""
    route = respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "created"})
    )

    async with PachinkoClient(BASE_URL) as client:
        outcome = await client.publish("orders", "rec-1", rank, b"ok")

    assert outcome is PublishOutcome.CREATED
    assert json.loads(route.calls.last.request.content.decode("utf-8"))["rank"] == rank


@pytest.mark.parametrize(
    "bad_rank",
    [MIN_INT64 - 1, MAX_INT64 + 1, True, False, 1.5, "1", None],
    ids=["below-min", "above-max", "bool-true", "bool-false", "float", "str", "none"],
)
async def test_publish_rejects_invalid_and_out_of_range_ranks_before_sending(
    respx2_router: respx2.MockRouter,
    bad_rank: object,
) -> None:
    """Out-of-range, boolean, and non-int ranks raise `InvalidArgumentError` with zero calls."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError):
            await client.publish("orders", "rec-1", cast("int", bad_rank), b"ok")

    assert len(respx2_router.calls) == 0


@pytest.mark.parametrize(
    ("payload", "expected_b64"),
    [
        (b"", ""),
        (b"hello", "aGVsbG8="),
        (b"\x00\xff\xfe\x80\r\n", base64.b64encode(b"\x00\xff\xfe\x80\r\n").decode("ascii")),
    ],
    ids=["empty", "padded-ascii", "non-utf8-binary"],
)
async def test_publish_payload_bytes_round_trip_as_padded_base64(
    respx2_router: respx2.MockRouter,
    payload: bytes,
    expected_b64: str,
) -> None:
    """Empty, padded, and non-UTF-8 byte payloads encode as canonical padded standard base64."""
    route = respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "created"})
    )

    async with PachinkoClient(BASE_URL) as client:
        outcome = await client.publish("orders", "rec-1", 1, payload)

    assert outcome is PublishOutcome.CREATED
    decoded = json.loads(route.calls.last.request.content.decode("utf-8"))
    assert decoded == {"rank": 1, "payload": expected_b64}


@pytest.mark.parametrize(
    "bad_payload",
    ["hello", bytearray(b"a"), memoryview(b"a"), 123, None],
    ids=["str", "bytearray", "memoryview", "int", "none"],
)
async def test_publish_rejects_non_bytes_payload_before_sending(
    respx2_router: respx2.MockRouter,
    bad_payload: object,
) -> None:
    """Non-bytes payloads raise `InvalidArgumentError` before sending with zero calls."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError):
            await client.publish("orders", "rec-1", 1, cast("bytes", bad_payload))

    assert len(respx2_router.calls) == 0


async def test_publish_on_unentered_or_closed_client_raises_client_closed_even_for_bad_args(
    respx2_router: respx2.MockRouter,
) -> None:
    """Lifecycle guard runs first: unentered/closed clients raise `ClientClosedError`."""
    unentered = PachinkoClient(BASE_URL)
    with pytest.raises(ClientClosedError):
        await unentered.publish("", "", MAX_INT64 + 1, cast("bytes", "bad"))

    async with PachinkoClient(BASE_URL) as closed_owned:
        pass
    with pytest.raises(ClientClosedError):
        await closed_owned.publish("", "", MAX_INT64 + 1, cast("bytes", "bad"))

    supplied = httpx2.AsyncClient()
    async with PachinkoClient(BASE_URL, http_client=supplied) as client:
        await supplied.aclose()
        with pytest.raises(ClientClosedError):
            await client.publish("", "", MAX_INT64 + 1, cast("bytes", "bad"))

    assert len(respx2_router.calls) == 0


@pytest.mark.parametrize(
    "case",
    ALL_REFUSAL_CASES,
    ids=[f"{case.status_code}-{case.code}" for case in ALL_REFUSAL_CASES],
)
async def test_publish_maps_all_eleven_refusal_rows_without_retry(
    respx2_router: respx2.MockRouter,
    case: _RefusalCase,
) -> None:
    """Every row of the 11-code refusal map raises its exact subclass with verbatim fields."""
    route = respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(
        return_value=httpx2.Response(
            case.status_code,
            json={"error": case.code, "message": case.message},
        )
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(case.exc_type) as exc_info:
            await client.publish("orders", "rec-1", 10, b"hello")

    exc = exc_info.value
    assert type(exc) is case.exc_type
    assert not isinstance(exc, PullTimeoutError)
    assert exc.status_code == case.status_code
    assert exc.code == case.code
    assert exc.message == case.message
    assert route.call_count == 1


@pytest.mark.parametrize(
    "case",
    PROTOCOL_FAILURE_CASES,
    ids=[case.label for case in PROTOCOL_FAILURE_CASES],
)
async def test_publish_fails_closed_with_protocol_error(
    respx2_router: respx2.MockRouter,
    case: _ProtocolFailureCase,
) -> None:
    """Unknown/malformed outcomes, 201, unknown codes, and status mismatches fail closed."""
    respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(return_value=case.response)

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.publish("orders", "rec-1", 1, b"ok")

    assert exc_info.value.status_code == case.response.status_code


@pytest.mark.parametrize("client_mode", ["owned", "supplied-follow-redirects"])
@pytest.mark.parametrize(
    "case",
    STRICT_WIRE_FAILURE_CASES,
    ids=[case.label for case in STRICT_WIRE_FAILURE_CASES],
)
async def test_publish_strict_utf8_json_constants_and_204_fail_closed(
    respx2_router: respx2.MockRouter,
    client_mode: str,
    case: _ProtocolFailureCase,
) -> None:
    """Invalid UTF-8, NaN/Infinity/-Infinity, and 204 fail closed on owned & supplied clients."""
    respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(return_value=case.response)

    if client_mode == "supplied-follow-redirects":
        async with (
            httpx2.AsyncClient(follow_redirects=True) as supplied,
            PachinkoClient(BASE_URL, http_client=supplied) as client,
        ):
            with pytest.raises(ProtocolError) as exc_info:
                await client.publish("orders", "rec-1", 1, b"ok")
    else:
        async with PachinkoClient(BASE_URL) as client:
            with pytest.raises(ProtocolError) as exc_info:
                await client.publish("orders", "rec-1", 1, b"ok")

    assert exc_info.value.status_code == case.response.status_code


@pytest.mark.parametrize("client_mode", ["owned", "supplied-follow-redirects"])
async def test_publish_does_not_follow_307_redirect(
    respx2_router: respx2.MockRouter,
    client_mode: str,
) -> None:
    """A 307 redirect raises `ProtocolError` after 1 call and never invokes the target."""
    redirect_target = f"{BASE_URL}/pockets/orders/records/redirected"
    publish_route = respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(
        return_value=httpx2.Response(
            HTTPStatus.TEMPORARY_REDIRECT,
            headers={"Location": redirect_target},
        )
    )
    target_route = respx2_router.put(redirect_target).mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "created"})
    )

    if client_mode == "supplied-follow-redirects":
        async with (
            httpx2.AsyncClient(follow_redirects=True) as supplied,
            PachinkoClient(BASE_URL, http_client=supplied) as client,
        ):
            with pytest.raises(ProtocolError) as exc_info:
                await client.publish("orders", "rec-1", 1, b"ok")
    else:
        async with PachinkoClient(BASE_URL) as client:
            with pytest.raises(ProtocolError) as exc_info:
                await client.publish("orders", "rec-1", 1, b"ok")

    assert exc_info.value.status_code == HTTPStatus.TEMPORARY_REDIRECT
    assert publish_route.call_count == 1
    assert target_route.call_count == 0


@pytest.mark.parametrize(
    ("transport_exc", "expected_exc"),
    [
        (httpx2.ConnectError("connection refused"), TransportError),
        (httpx2.ReadTimeout("timed out reading"), TransportTimeoutError),
    ],
    ids=["connect-error", "read-timeout"],
)
async def test_publish_maps_transport_errors_without_retry(
    respx2_router: respx2.MockRouter,
    transport_exc: Exception,
    expected_exc: type[TransportError],
) -> None:
    """Transport errors map to `TransportError`/`TransportTimeoutError` with 1 attempt."""
    route = respx2_router.put(f"{BASE_URL}/pockets/orders/records/rec-1").mock(
        side_effect=transport_exc
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(expected_exc) as exc_info:
            await client.publish("orders", "rec-1", 1, b"ok")

    assert type(exc_info.value) is expected_exc
    assert exc_info.value.__cause__ is transport_exc
    assert route.call_count == 1
