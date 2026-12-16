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
from inline_snapshot import snapshot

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
from snapshot_views import case_name, error_view, request_view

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
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        "too_many_rows",
        "batch exceeds max rows",
        TooManyRowsError,
    ),
    _RefusalCase(
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        "payload_too_large",
        "row 1 payload exceeds limit",
        PayloadTooLargeError,
    ),
    _RefusalCase(
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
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
            content=b'{"outcome": "created", "extra": "\xe9"}',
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
    assert request_view(respx2_router.calls) == snapshot("""\
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":42,"payload":"aGVsbG8="}
""")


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
    request: pytest.FixtureRequest,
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
    expected = snapshot(
        {
            "pocket_key-plain": """\
sent| PUT http://pachinko.invalid/pockets/plain-key/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "pocket_key-slash": """\
sent| PUT http://pachinko.invalid/pockets/a%2Fb/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "pocket_key-percent": """\
sent| PUT http://pachinko.invalid/pockets/%25/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "pocket_key-space": """\
sent| PUT http://pachinko.invalid/pockets/a%20b/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "pocket_key-non-ascii": """\
sent| PUT http://pachinko.invalid/pockets/%C3%A9/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "pocket_key-dot": """\
sent| PUT http://pachinko.invalid/pockets/%2E/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "pocket_key-dotdot": """\
sent| PUT http://pachinko.invalid/pockets/%2E%2E/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "pocket_key-t60-nul": """\
sent| PUT http://pachinko.invalid/pockets/a%00b/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "pocket_key-t60-cr": """\
sent| PUT http://pachinko.invalid/pockets/a%0Db/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "pocket_key-t60-lf": """\
sent| PUT http://pachinko.invalid/pockets/a%0Ab/records/rec-1 (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "record_key-plain": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/plain-key (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "record_key-slash": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/a%2Fb (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "record_key-percent": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/%25 (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "record_key-space": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/a%20b (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "record_key-non-ascii": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/%C3%A9 (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "record_key-dot": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/%2E (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "record_key-dotdot": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/%2E%2E (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "record_key-t60-nul": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/a%00b (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "record_key-t60-cr": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/a%0Db (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
            "record_key-t60-lf": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/a%0Ab (application/json)
sent| {"rank":1,"payload":"eA=="}
""",
        }
    )
    assert request_view(respx2_router.calls) == expected[case_name(request)]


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
    assert request_view(respx2_router.calls) == snapshot("""\
sent| PUT http://pachinko.invalid/api/v1/pockets/a%2Fb/records/%2E%2E (application/json)
sent| {"rank":0,"payload":"aGk="}
""")


@pytest.mark.parametrize("position", ["pocket_key", "record_key"])
@pytest.mark.parametrize(
    "bad_key",
    ["", "\ud800", 123, b"key", None],
    ids=["empty", "lone-surrogate", "int", "bytes", "none"],
)
async def test_publish_rejects_invalid_keys_before_sending(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    position: str,
    bad_key: object,
) -> None:
    """Empty, non-str, and lone-surrogate keys fail fast naming the argument with zero calls."""
    pocket_key = cast("str", bad_key) if position == "pocket_key" else "orders"
    record_key = cast("str", bad_key) if position == "record_key" else "rec-1"

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError, match=position) as exc_info:
            await client.publish(pocket_key, record_key, 1, b"ok")

    assert len(respx2_router.calls) == 0
    expected = snapshot(
        {
            "empty-pocket_key": """\
raised| InvalidArgumentError: pocket_key must not be empty.
cause| None
""",
            "empty-record_key": """\
raised| InvalidArgumentError: record_key must not be empty.
cause| None
""",
            "lone-surrogate-pocket_key": """\
raised| InvalidArgumentError: pocket_key must be valid UTF-8 without lone surrogates.
cause| UnicodeEncodeError
""",
            "lone-surrogate-record_key": """\
raised| InvalidArgumentError: record_key must be valid UTF-8 without lone surrogates.
cause| UnicodeEncodeError
""",
            "int-pocket_key": """\
raised| InvalidArgumentError: pocket_key must be a str.
cause| None
""",
            "int-record_key": """\
raised| InvalidArgumentError: record_key must be a str.
cause| None
""",
            "bytes-pocket_key": """\
raised| InvalidArgumentError: pocket_key must be a str.
cause| None
""",
            "bytes-record_key": """\
raised| InvalidArgumentError: record_key must be a str.
cause| None
""",
            "none-pocket_key": """\
raised| InvalidArgumentError: pocket_key must be a str.
cause| None
""",
            "none-record_key": """\
raised| InvalidArgumentError: record_key must be a str.
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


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
    [HTTPStatus.REQUEST_URI_TOO_LONG, HTTPStatus.NOT_FOUND],
    ids=["414-empty", "404-empty"],
)
async def test_publish_router_empty_414_and_404_raise_protocol_error(
    request: pytest.FixtureRequest,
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
    expected = snapshot(
        {
            "414-empty": """\
raised| ProtocolError: Expected JSON object in HTTP 414 response body.
status_code| 414
body_excerpt| None
cause| JSONDecodeError
""",
            "404-empty": """\
raised| ProtocolError: Expected JSON object in HTTP 404 response body.
status_code| 404
body_excerpt| None
cause| JSONDecodeError
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize("rank", [MIN_INT64, 0, MAX_INT64], ids=["min-i64", "zero", "max-i64"])
async def test_publish_rank_int64_boundaries_round_trip(
    request: pytest.FixtureRequest,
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
    expected = snapshot(
        {
            "min-i64": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":-9223372036854775808,"payload":"b2s="}
""",
            "zero": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":0,"payload":"b2s="}
""",
            "max-i64": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":9223372036854775807,"payload":"b2s="}
""",
        }
    )
    assert request_view(respx2_router.calls) == expected[case_name(request)]


@pytest.mark.parametrize(
    "bad_rank",
    [MIN_INT64 - 1, MAX_INT64 + 1, True, False, 1.5, "1", None],
    ids=["below-min", "above-max", "bool-true", "bool-false", "float", "str", "none"],
)
async def test_publish_rejects_invalid_and_out_of_range_ranks_before_sending(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    bad_rank: object,
) -> None:
    """Out-of-range, boolean, and non-int ranks raise `InvalidArgumentError` with zero calls."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await client.publish("orders", "rec-1", cast("int", bad_rank), b"ok")

    assert len(respx2_router.calls) == 0
    expected = snapshot(
        {
            "below-min": """\
raised| InvalidArgumentError: rank is outside signed 64-bit range [-9223372036854775808,
...|  9223372036854775807].
cause| None
""",
            "above-max": """\
raised| InvalidArgumentError: rank is outside signed 64-bit range [-9223372036854775808,
...|  9223372036854775807].
cause| None
""",
            "bool-true": """\
raised| InvalidArgumentError: rank must be an int, not bool or another type.
cause| None
""",
            "bool-false": """\
raised| InvalidArgumentError: rank must be an int, not bool or another type.
cause| None
""",
            "float": """\
raised| InvalidArgumentError: rank must be an int, not bool or another type.
cause| None
""",
            "str": """\
raised| InvalidArgumentError: rank must be an int, not bool or another type.
cause| None
""",
            "none": """\
raised| InvalidArgumentError: rank must be an int, not bool or another type.
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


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
    request: pytest.FixtureRequest,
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
    expected = snapshot(
        {
            "empty": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":""}
""",
            "padded-ascii": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"aGVsbG8="}
""",
            "non-utf8-binary": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/rec-1 (application/json)
sent| {"rank":1,"payload":"AP/+gA0K"}
""",
        }
    )
    assert request_view(respx2_router.calls) == expected[case_name(request)]


@pytest.mark.parametrize(
    "bad_payload",
    ["hello", bytearray(b"a"), memoryview(b"a"), 123, None],
    ids=["str", "bytearray", "memoryview", "int", "none"],
)
async def test_publish_rejects_non_bytes_payload_before_sending(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    bad_payload: object,
) -> None:
    """Non-bytes payloads raise `InvalidArgumentError` before sending with zero calls."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await client.publish("orders", "rec-1", 1, cast("bytes", bad_payload))

    assert len(respx2_router.calls) == 0
    expected = snapshot(
        {
            "str": """\
raised| InvalidArgumentError: payload must be bytes.
cause| None
""",
            "bytearray": """\
raised| InvalidArgumentError: payload must be bytes.
cause| None
""",
            "memoryview": """\
raised| InvalidArgumentError: payload must be bytes.
cause| None
""",
            "int": """\
raised| InvalidArgumentError: payload must be bytes.
cause| None
""",
            "none": """\
raised| InvalidArgumentError: payload must be bytes.
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


async def test_publish_on_unentered_or_closed_client_raises_client_closed_even_for_bad_args(
    respx2_router: respx2.MockRouter,
) -> None:
    """Lifecycle guard runs first: unentered/closed clients raise `ClientClosedError`."""
    unentered = PachinkoClient(BASE_URL)
    with pytest.raises(ClientClosedError) as unentered_error:
        await unentered.publish("", "", MAX_INT64 + 1, cast("bytes", "bad"))

    async with PachinkoClient(BASE_URL) as closed_owned:
        pass
    with pytest.raises(ClientClosedError) as closed_error:
        await closed_owned.publish("", "", MAX_INT64 + 1, cast("bytes", "bad"))

    supplied = httpx2.AsyncClient()
    async with PachinkoClient(BASE_URL, http_client=supplied) as client:
        await supplied.aclose()
        with pytest.raises(ClientClosedError) as supplied_error:
            await client.publish("", "", MAX_INT64 + 1, cast("bytes", "bad"))

    assert len(respx2_router.calls) == 0
    errors = (unentered_error, closed_error, supplied_error)
    assert "\n".join(error_view(error.value) for error in errors) == snapshot("""\
raised| ClientClosedError: PachinkoClient must be entered as an async context manager and not
...|  closed.
cause| None

raised| ClientClosedError: PachinkoClient must be entered as an async context manager and not
...|  closed.
cause| None

raised| ClientClosedError: Supplied httpx2.AsyncClient has been closed.
cause| None
""")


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
    expected = snapshot(
        {
            "bad_request": """\
raised| BadRequestError: 400 bad_request: invalid json body
status_code| 400
code| 'bad_request'
message| 'invalid json body'
cause| None
""",
            "lease_not_yours": """\
raised| LeaseNotYoursError: 403 lease_not_yours: lease belongs to another consumer
status_code| 403
code| 'lease_not_yours'
message| 'lease belongs to another consumer'
cause| None
""",
            "record_not_held": """\
raised| RecordNotHeldError: 404 record_not_held: record is not in held set
status_code| 404
code| 'record_not_held'
message| 'record is not in held set'
cause| None
""",
            "request_timeout": """\
raised| RequestTimeoutError: 408 request_timeout: request timed out waiting for owner
status_code| 408
code| 'request_timeout'
message| 'request timed out waiting for owner'
cause| None
""",
            "equal_rank": """\
raised| EqualRankError: 409 equal_rank: record already exists at rank 10
status_code| 409
code| 'equal_rank'
message| 'record already exists at rank 10'
cause| None
""",
            "lease_not_active": """\
raised| LeaseNotActiveError: 409 lease_not_active: lease has already ended
status_code| 409
code| 'lease_not_active'
message| 'lease has already ended'
cause| None
""",
            "mark_conflict": """\
raised| MarkConflictError: 409 mark_conflict: record already marked differently
status_code| 409
code| 'mark_conflict'
message| 'record already marked differently'
cause| None
""",
            "too_many_rows": """\
raised| TooManyRowsError: 413 too_many_rows: batch exceeds max rows
status_code| 413
code| 'too_many_rows'
message| 'batch exceeds max rows'
cause| None
""",
            "payload_too_large": """\
raised| PayloadTooLargeError: 413 payload_too_large: row 1 payload exceeds limit
status_code| 413
code| 'payload_too_large'
message| 'row 1 payload exceeds limit'
cause| None
""",
            "body_too_large": """\
raised| BodyTooLargeError: 413 body_too_large: request body exceeds 16 MiB
status_code| 413
code| 'body_too_large'
message| 'request body exceeds 16 MiB'
cause| None
""",
            "not_ready": """\
raised| NotReadyError: 503 not_ready: stopping
status_code| 503
code| 'not_ready'
message| 'stopping'
cause| None
""",
        }
    )
    assert error_view(exc) == expected[case.code]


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
    expected = snapshot(
        {
            "outcome-equal-rank": """\
raised| ProtocolError: Unknown value 'equal_rank' for enum field 'outcome' in HTTP 200
...|  response.
status_code| 200
body_excerpt| '{"outcome":"equal_rank"}'
cause| ValueError
""",
            "outcome-unknown": """\
raised| ProtocolError: Unknown value 'unknown_value' for enum field 'outcome' in HTTP 200
...|  response.
status_code| 200
body_excerpt| '{"outcome":"unknown_value"}'
cause| ValueError
""",
            "outcome-empty": """\
raised| ProtocolError: Unknown value '' for enum field 'outcome' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome":""}'
cause| ValueError
""",
            "outcome-missing": """\
raised| ProtocolError: Expected string field 'outcome' in HTTP 200 response.
status_code| 200
body_excerpt| '{}'
cause| None
""",
            "outcome-int": """\
raised| ProtocolError: Expected string field 'outcome' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome":123}'
cause| None
""",
            "outcome-none": """\
raised| ProtocolError: Expected string field 'outcome' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome":null}'
cause| None
""",
            "outcome-bool": """\
raised| ProtocolError: Expected string field 'outcome' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome":true}'
cause| None
""",
            "outcome-list": """\
raised| ProtocolError: Expected string field 'outcome' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome":[]}'
cause| None
""",
            "200-json-array": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '["created"]'
cause| None
""",
            "200-invalid-json": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| 'not-json'
cause| JSONDecodeError
""",
            "status-201": """\
raised| ProtocolError: Expected string field 'error' in HTTP 201 response.
status_code| 201
body_excerpt| '{"outcome":"created"}'
cause| None
""",
            "status-mismatch-400-equal-rank": """\
raised| ProtocolError: Unexpected refusal pair (400, 'equal_rank') from service.
status_code| 400
body_excerpt| '{"error":"equal_rank","message":"wrong status"}'
cause| None
""",
            "status-mismatch-409-bad-request": """\
raised| ProtocolError: Unexpected refusal pair (409, 'bad_request') from service.
status_code| 409
body_excerpt| '{"error":"bad_request","message":"wrong status"}'
cause| None
""",
            "unknown-refusal-code": """\
raised| ProtocolError: Unexpected refusal pair (400, 'invalid_record_name') from service.
status_code| 400
body_excerpt| '{"error":"invalid_record_name","message":"future T60 code"}'
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[case.label]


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
    expected = snapshot(
        {
            "invalid-utf8-latin1": """\
raised| ProtocolError: Expected valid UTF-8 JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"outcome": "created", "extra": "�"}'
cause| UnicodeDecodeError
""",
            "json-nan": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"outcome": "created", "extra": NaN}'
cause| ValueError
""",
            "json-infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"outcome": "created", "extra": Infinity}'
cause| ValueError
""",
            "json-neg-infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"outcome": "created", "extra": -Infinity}'
cause| ValueError
""",
            "status-204": """\
raised| ProtocolError: Expected JSON object in HTTP 204 response body.
status_code| 204
body_excerpt| None
cause| JSONDecodeError
""",
        }
    )
    assert error_view(exc_info.value) == expected[case.label]


@pytest.mark.parametrize("client_mode", ["owned", "supplied-follow-redirects"])
async def test_publish_does_not_follow_307_redirect(
    respx2_router: respx2.MockRouter,
    client_mode: str,
) -> None:
    """A 307 redirect raises `ProtocolError` after 1 call and never invokes the target."""
    redirect_target = f"{BASE_URL}/pockets/orders/records/redirected"
    publish_url = f"{BASE_URL}/pockets/orders/records/rec-1"
    publish_route = respx2_router.put(publish_url).mock(
        return_value=httpx2.Response(
            HTTPStatus.TEMPORARY_REDIRECT,
            headers={"Location": redirect_target},
        )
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
    assert [str(call.request.url) for call in respx2_router.calls] == [publish_url]
    assert error_view(exc_info.value) == snapshot("""\
raised| ProtocolError: Expected JSON object in HTTP 307 response body.
status_code| 307
body_excerpt| None
cause| JSONDecodeError
""")


@pytest.mark.parametrize(
    ("transport_exc", "expected_exc"),
    [
        (httpx2.ConnectError("connection refused"), TransportError),
        (httpx2.ReadTimeout("timed out reading"), TransportTimeoutError),
    ],
    ids=["connect-error", "read-timeout"],
)
async def test_publish_maps_transport_errors_without_retry(
    request: pytest.FixtureRequest,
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
    expected = snapshot(
        {
            "connect-error": """\
raised| TransportError: HTTP transport error during PUT /pockets/orders/records/rec-1:
...|  connection refused
cause| ConnectError
""",
            "read-timeout": """\
raised| TransportTimeoutError: HTTP transport timeout during PUT /pockets/orders/records/rec-1:
...|  timed out reading
cause| ReadTimeout
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]
