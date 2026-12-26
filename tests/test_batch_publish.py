# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Library tests for `PublishRecord`, `BatchPublishResult`, and `PachinkoClient.publish_batch`."""

import base64
import json
from dataclasses import FrozenInstanceError, dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, cast

import httpx2
import pytest
import respx2
from inline_snapshot import snapshot

from pachinko_client import (
    BadRequestError,
    BatchPublishOutcome,
    BatchPublishResult,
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
    PublishRecord,
    PullTimeoutError,
    RecordNotHeldError,
    RefusalError,
    RequestTimeoutError,
    TooManyRowsError,
    TransportError,
    TransportTimeoutError,
)
from snapshot_views import case_name, error_view, request_view

if TYPE_CHECKING:
    from collections.abc import Sequence

BASE_URL = "http://pachinko.invalid"
PREFIX_BASE_URL = "http://pachinko.invalid/api/v1"
MIN_INT64 = -(2**63)
MAX_INT64 = (2**63) - 1
T60_OVERLONG_KEY_LEN = 1025
NO_CLIENT_CAP_ROW_COUNT = 1001
TWO_CALLS = 2
EXPECTED_FIVE_OUTCOMES = (
    BatchPublishOutcome.CREATED,
    BatchPublishOutcome.NEW_KEY,
    BatchPublishOutcome.SUPERSEDED,
    BatchPublishOutcome.STALE,
    BatchPublishOutcome.EQUAL_RANK,
)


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
        "row 2 payload exceeds limit",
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
        "outcomes-unknown",
        httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created", "acked"]}),
    ),
    _ProtocolFailureCase(
        "outcomes-empty-string",
        httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created", ""]}),
    ),
    _ProtocolFailureCase(
        "outcomes-non-string-int",
        httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created", 123]}),
    ),
    _ProtocolFailureCase(
        "outcomes-non-string-none",
        httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created", None]}),
    ),
    _ProtocolFailureCase(
        "outcomes-non-string-bool",
        httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created", True]}),
    ),
    _ProtocolFailureCase(
        "outcomes-non-string-object",
        httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created", {}]}),
    ),
    _ProtocolFailureCase(
        "outcomes-missing",
        httpx2.Response(HTTPStatus.OK, json={}),
    ),
    _ProtocolFailureCase(
        "outcomes-string-not-list",
        httpx2.Response(HTTPStatus.OK, json={"outcomes": "created"}),
    ),
    _ProtocolFailureCase(
        "outcomes-object-not-list",
        httpx2.Response(HTTPStatus.OK, json={"outcomes": {}}),
    ),
    _ProtocolFailureCase(
        "outcomes-none-not-list",
        httpx2.Response(HTTPStatus.OK, json={"outcomes": None}),
    ),
    _ProtocolFailureCase(
        "200-json-array",
        httpx2.Response(HTTPStatus.OK, json=["created", "new_key"]),
    ),
    _ProtocolFailureCase(
        "200-invalid-json",
        httpx2.Response(HTTPStatus.OK, content=b"not-json"),
    ),
    _ProtocolFailureCase(
        "status-201",
        httpx2.Response(HTTPStatus.CREATED, json={"outcomes": ["created", "new_key"]}),
    ),
    _ProtocolFailureCase(
        "status-mismatch-400-too-many-rows",
        httpx2.Response(
            HTTPStatus.BAD_REQUEST,
            json={"error": "too_many_rows", "message": "wrong status"},
        ),
    ),
    _ProtocolFailureCase(
        "status-mismatch-413-bad-request",
        httpx2.Response(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            json={"error": "bad_request", "message": "wrong status"},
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
            content=b'{"outcomes": ["created"], "extra": "\xe9"}',
            headers={"Content-Type": "application/json; charset=latin-1"},
        ),
    ),
    _ProtocolFailureCase(
        "json-nan",
        httpx2.Response(
            HTTPStatus.OK,
            content=b'{"outcomes": ["created"], "extra": NaN}',
            headers={"Content-Type": "application/json"},
        ),
    ),
    _ProtocolFailureCase(
        "json-infinity",
        httpx2.Response(
            HTTPStatus.OK,
            content=b'{"outcomes": ["created"], "extra": Infinity}',
            headers={"Content-Type": "application/json"},
        ),
    ),
    _ProtocolFailureCase(
        "json-neg-infinity",
        httpx2.Response(
            HTTPStatus.OK,
            content=b'{"outcomes": ["created"], "extra": -Infinity}',
            headers={"Content-Type": "application/json"},
        ),
    ),
    _ProtocolFailureCase(
        "status-204",
        httpx2.Response(HTTPStatus.NO_CONTENT, content=b""),
    ),
]


def _sample_record(
    pocket_key: str = "orders",
    record_key: str = "rec-1",
    rank: int = 1,
    payload: bytes = b"hello",
) -> PublishRecord:
    return PublishRecord(
        pocket_key=pocket_key,
        record_key=record_key,
        rank=rank,
        payload=payload,
    )


def test_publish_record_valid_construction_and_immutability() -> None:
    """`PublishRecord` accepts valid keys, signed 64-bit rank bounds, and bytes, and is frozen."""
    binary = b"\x00\xff\xfe\r\n"
    records = (
        PublishRecord(pocket_key="orders", record_key="rec-min", rank=MIN_INT64, payload=b""),
        PublishRecord(pocket_key="orders/2026", record_key="rec-0", rank=0, payload=b"hello"),
        PublishRecord(pocket_key="p", record_key="rec-max", rank=MAX_INT64, payload=binary),
    )

    assert records[0].rank == MIN_INT64
    assert records[0].payload == b""
    assert records[1].pocket_key == "orders/2026"
    assert records[2].rank == MAX_INT64
    assert records[2].payload == binary

    def _mutate(obj: object, field: str, value: object) -> None:
        setattr(obj, field, value)

    with pytest.raises(FrozenInstanceError):
        _mutate(records[0], "rank", 2)


@pytest.mark.parametrize("field", ["pocket_key", "record_key"])
@pytest.mark.parametrize(
    "bad_key",
    ["", 123, None, b"bytes-key", "\ud800"],
    ids=["empty", "int", "none", "bytes", "lone-surrogate"],
)
def test_publish_record_rejects_invalid_keys(
    request: pytest.FixtureRequest,
    field: str,
    bad_key: object,
) -> None:
    """`PublishRecord` refuses empty, non-str, and lone-surrogate keys on construction."""
    kwargs: dict[str, object] = {
        "pocket_key": "orders",
        "record_key": "rec-1",
        "rank": 1,
        "payload": b"ok",
    }
    kwargs[field] = bad_key

    with pytest.raises(InvalidArgumentError) as exc_info:
        PublishRecord(
            pocket_key=cast("str", kwargs["pocket_key"]),
            record_key=cast("str", kwargs["record_key"]),
            rank=cast("int", kwargs["rank"]),
            payload=cast("bytes", kwargs["payload"]),
        )

    assert field in str(exc_info.value)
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
            "int-pocket_key": """\
raised| InvalidArgumentError: pocket_key must be a str.
cause| None
""",
            "int-record_key": """\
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
            "bytes-pocket_key": """\
raised| InvalidArgumentError: pocket_key must be a str.
cause| None
""",
            "bytes-record_key": """\
raised| InvalidArgumentError: record_key must be a str.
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
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize(
    "bad_rank",
    [MIN_INT64 - 1, MAX_INT64 + 1, True, False, 1.5, "1", None],
    ids=["below-min", "above-max", "bool-true", "bool-false", "float", "str", "none"],
)
def test_publish_record_rejects_invalid_rank(
    request: pytest.FixtureRequest,
    bad_rank: object,
) -> None:
    """`PublishRecord` refuses out-of-range, bool, and non-int ranks on construction."""
    with pytest.raises(InvalidArgumentError) as exc_info:
        PublishRecord(
            pocket_key="orders",
            record_key="rec-1",
            rank=cast("int", bad_rank),
            payload=b"ok",
        )

    assert "rank" in str(exc_info.value).lower()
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
    "bad_payload",
    ["hello", bytearray(b"hello"), memoryview(b"hello"), None, 123],
    ids=["str", "bytearray", "memoryview", "none", "int"],
)
def test_publish_record_rejects_non_bytes_payload(
    request: pytest.FixtureRequest,
    bad_payload: object,
) -> None:
    """`PublishRecord` refuses non-bytes payloads on construction."""
    with pytest.raises(InvalidArgumentError) as exc_info:
        PublishRecord(
            pocket_key="orders",
            record_key="rec-1",
            rank=1,
            payload=cast("bytes", bad_payload),
        )

    assert "payload" in str(exc_info.value).lower()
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
            "none": """\
raised| InvalidArgumentError: payload must be bytes.
cause| None
""",
            "int": """\
raised| InvalidArgumentError: payload must be bytes.
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize("container", ["list", "tuple"])
async def test_publish_batch_mixed_outcomes_and_exact_wire_body(
    respx2_router: respx2.MockRouter,
    container: str,
) -> None:
    """`publish_batch` sends exact JSON, preserves unencoded keys, and returns ordered outcomes."""
    binary_payload = b"\x00\xff\xfe\r\n"
    raw_records = [
        PublishRecord("orders/2026", "rec-1", MIN_INT64, b""),
        PublishRecord("orders/2026", "rec-2", 0, b"hello"),
        PublishRecord("orders/2026", "rec-1", 10, b"new"),
        PublishRecord("orders/2026", "rec-1", 5, binary_payload),
        PublishRecord("orders/2026", "rec-1", MAX_INT64, b"dup"),
    ]
    records: Sequence[PublishRecord] = tuple(raw_records) if container == "tuple" else raw_records

    route = respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(
            HTTPStatus.OK,
            json={
                "outcomes": ["created", "new_key", "superseded", "stale", "equal_rank"],
                "ignored_future_field": True,
            },
        )
    )

    async with PachinkoClient(BASE_URL) as client:
        result = await client.publish_batch(records)

    assert result == BatchPublishResult(outcomes=EXPECTED_FIVE_OUTCOMES)
    assert isinstance(result.outcomes, tuple)
    assert route.call_count == 1
    sent_request = route.calls[0].request
    assert sent_request.method == "POST"
    assert sent_request.url.raw_path == b"/records"
    decoded_body = json.loads(sent_request.content.decode("utf-8"))
    assert list(decoded_body.keys()) == ["records"]
    assert decoded_body == {
        "records": [
            {
                "pocket_key": "orders/2026",
                "record_key": "rec-1",
                "rank": MIN_INT64,
                "payload": "",
            },
            {
                "pocket_key": "orders/2026",
                "record_key": "rec-2",
                "rank": 0,
                "payload": "aGVsbG8=",
            },
            {
                "pocket_key": "orders/2026",
                "record_key": "rec-1",
                "rank": 10,
                "payload": "bmV3",
            },
            {
                "pocket_key": "orders/2026",
                "record_key": "rec-1",
                "rank": 5,
                "payload": base64.b64encode(binary_payload).decode("ascii"),
            },
            {
                "pocket_key": "orders/2026",
                "record_key": "rec-1",
                "rank": MAX_INT64,
                "payload": "ZHVw",
            },
        ]
    }
    for row in decoded_body["records"]:
        assert set(row.keys()) == {"pocket_key", "record_key", "rank", "payload"}
    assert request_view(respx2_router.calls) == snapshot("""\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders/2026","record_key":"rec-1","rank":-9223372036854775808,
...| "payload":""},{"pocket_key":"orders/2026","record_key":"rec-2","rank":0,"payload":"aGVsbG8
...| ="},{"pocket_key":"orders/2026","record_key":"rec-1","rank":10,"payload":"bmV3"},{"pocket_
...| key":"orders/2026","record_key":"rec-1","rank":5,"payload":"AP/+DQo="},{"pocket_key":"orde
...| rs/2026","record_key":"rec-1","rank":9223372036854775807,"payload":"ZHVw"}]}
""")


@pytest.mark.parametrize("client_mode", ["owned", "supplied"])
@pytest.mark.parametrize("base_url", [BASE_URL, PREFIX_BASE_URL], ids=["root", "prefix"])
async def test_publish_batch_owned_and_supplied_clients_with_prefix(
    respx2_router: respx2.MockRouter,
    client_mode: str,
    base_url: str,
) -> None:
    """`publish_batch` works with owned and supplied `httpx2.AsyncClient` and path prefixes."""
    expected_url = f"{base_url}/records"
    route = respx2_router.post(expected_url).mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created"]})
    )

    if client_mode == "supplied":
        async with (
            httpx2.AsyncClient(base_url="http://ignored.invalid") as supplied,
            PachinkoClient(base_url, http_client=supplied) as client,
        ):
            result = await client.publish_batch([_sample_record()])
    else:
        async with PachinkoClient(base_url) as client:
            result = await client.publish_batch([_sample_record()])

    assert result == BatchPublishResult(outcomes=(BatchPublishOutcome.CREATED,))
    assert route.call_count == 1
    assert str(route.calls[0].request.url) == expected_url
    url_key = "prefix" if base_url == PREFIX_BASE_URL else "root"
    expected = snapshot(
        {
            "root": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
""",
            "prefix": """\
sent| POST http://pachinko.invalid/api/v1/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"rec-1","rank":1,"payload":"aGVsbG8="}]}
""",
        }
    )
    assert request_view(respx2_router.calls) == expected[url_key]


async def test_publish_batch_has_no_client_row_cap(respx2_router: respx2.MockRouter) -> None:
    """A 1,001-row batch travels in one `POST /records` request and returns all 1,001 outcomes."""
    records = [
        PublishRecord(
            pocket_key=f"pocket-{idx % 7}",
            record_key=f"rec-{idx}",
            rank=idx,
            payload=f"row-{idx}".encode(),
        )
        for idx in range(NO_CLIENT_CAP_ROW_COUNT)
    ]
    wire_outcomes = [
        EXPECTED_FIVE_OUTCOMES[idx % len(EXPECTED_FIVE_OUTCOMES)].value
        for idx in range(NO_CLIENT_CAP_ROW_COUNT)
    ]
    expected_outcomes = tuple(BatchPublishOutcome(value) for value in wire_outcomes)

    route = respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcomes": wire_outcomes})
    )

    async with PachinkoClient(BASE_URL) as client:
        result = await client.publish_batch(records)

    assert route.call_count == 1
    decoded = json.loads(route.calls[0].request.content.decode("utf-8"))
    expected_wire_records = [
        {
            "pocket_key": record.pocket_key,
            "record_key": record.record_key,
            "rank": record.rank,
            "payload": base64.b64encode(record.payload).decode("ascii"),
        }
        for record in records
    ]
    assert decoded == {"records": expected_wire_records}
    assert result == BatchPublishResult(outcomes=expected_outcomes)
    assert len(result.outcomes) == NO_CLIENT_CAP_ROW_COUNT


@pytest.mark.parametrize(
    "bad_records",
    [
        [],
        (),
        None,
        {_sample_record()},
        {"records": [_sample_record()]},
        123,
        "abc",
        b"abc",
        bytearray(b"abc"),
        [{"pocket_key": "orders", "record_key": "rec-1", "rank": 1, "payload": b"ok"}],
        [_sample_record(), None],
        [_sample_record(), ("orders", "rec-2", 2, b"ok")],
    ],
    ids=[
        "empty-list",
        "empty-tuple",
        "none",
        "set",
        "dict",
        "int",
        "str",
        "bytes",
        "bytearray",
        "element-dict-at-0",
        "element-none-at-1",
        "element-tuple-at-1",
    ],
)
async def test_publish_batch_rejects_invalid_records_before_sending(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    bad_records: object,
) -> None:
    """Empty, non-Sequence, str/bytes, and non-PublishRecord inputs fail before sending."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await client.publish_batch(cast("Sequence[PublishRecord]", bad_records))

    assert len(respx2_router.calls) == 0
    expected = snapshot(
        {
            "empty-list": """\
raised| InvalidArgumentError: records must not be empty.
cause| None
""",
            "empty-tuple": """\
raised| InvalidArgumentError: records must not be empty.
cause| None
""",
            "none": """\
raised| InvalidArgumentError: records must be a non-empty Sequence of PublishRecord instances.
cause| None
""",
            "set": """\
raised| InvalidArgumentError: records must be a non-empty Sequence of PublishRecord instances.
cause| None
""",
            "dict": """\
raised| InvalidArgumentError: records must be a non-empty Sequence of PublishRecord instances.
cause| None
""",
            "int": """\
raised| InvalidArgumentError: records must be a non-empty Sequence of PublishRecord instances.
cause| None
""",
            "str": """\
raised| InvalidArgumentError: records must be a non-empty Sequence of PublishRecord instances.
cause| None
""",
            "bytes": """\
raised| InvalidArgumentError: records must be a non-empty Sequence of PublishRecord instances.
cause| None
""",
            "bytearray": """\
raised| InvalidArgumentError: records must be a non-empty Sequence of PublishRecord instances.
cause| None
""",
            "element-dict-at-0": """\
raised| InvalidArgumentError: records[0] must be a PublishRecord.
cause| None
""",
            "element-none-at-1": """\
raised| InvalidArgumentError: records[1] must be a PublishRecord.
cause| None
""",
            "element-tuple-at-1": """\
raised| InvalidArgumentError: records[1] must be a PublishRecord.
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize("released", [False, True], ids=["live", "released"])
async def test_publish_batch_rejects_memoryview_records_before_sending(
    respx2_router: respx2.MockRouter,
    *,
    released: bool,
) -> None:
    """Live and released `memoryview` values raise `InvalidArgumentError`, not `ValueError`."""
    view = memoryview(b"abc")
    if released:
        view.release()
    try:
        async with PachinkoClient(BASE_URL) as client:
            with pytest.raises(
                InvalidArgumentError,
                match=r"records must be a non-empty Sequence of PublishRecord instances\.",
            ):
                await client.publish_batch(cast("Sequence[PublishRecord]", view))
    finally:
        view.release()

    assert len(respx2_router.calls) == 0


async def test_publish_batch_rejects_generator_without_consuming_it(
    respx2_router: respx2.MockRouter,
) -> None:
    """A generator passed to `publish_batch` raises `InvalidArgumentError` without advancing it."""
    consumed = False

    def _gen() -> object:
        nonlocal consumed
        consumed = True
        yield _sample_record()

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await client.publish_batch(cast("Sequence[PublishRecord]", _gen()))

    assert consumed is False
    assert len(respx2_router.calls) == 0
    assert error_view(exc_info.value) == snapshot("""\
raised| InvalidArgumentError: records must be a non-empty Sequence of PublishRecord instances.
cause| None
""")


@pytest.mark.parametrize("state", ["unentered", "exited", "closed-supplied"])
@pytest.mark.parametrize(
    "bad_records",
    [[], None, [None]],
    ids=["empty", "none", "non-record-element"],
)
async def test_publish_batch_closed_client_precedes_argument_validation(
    respx2_router: respx2.MockRouter,
    state: str,
    bad_records: object,
) -> None:
    """Closed/unentered client raises `ClientClosedError` before checking `records`."""
    if state == "unentered":
        client = PachinkoClient(BASE_URL)
        with pytest.raises(ClientClosedError) as exc_info:
            await client.publish_batch(cast("Sequence[PublishRecord]", bad_records))
    elif state == "exited":
        async with PachinkoClient(BASE_URL) as client:
            pass
        with pytest.raises(ClientClosedError) as exc_info:
            await client.publish_batch(cast("Sequence[PublishRecord]", bad_records))
    else:
        async with (
            httpx2.AsyncClient() as supplied,
            PachinkoClient(BASE_URL, http_client=supplied) as client,
        ):
            await supplied.aclose()
            with pytest.raises(ClientClosedError) as exc_info:
                await client.publish_batch(cast("Sequence[PublishRecord]", bad_records))

    assert len(respx2_router.calls) == 0
    expected = snapshot(
        {
            "unentered": """\
raised| ClientClosedError: PachinkoClient must be entered as an async context manager and not
...|  closed.
cause| None
""",
            "exited": """\
raised| ClientClosedError: PachinkoClient must be entered as an async context manager and not
...|  closed.
cause| None
""",
            "closed-supplied": """\
raised| ClientClosedError: Supplied httpx2.AsyncClient has been closed.
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[state]


@pytest.mark.parametrize(
    "wire_outcomes",
    [
        [],
        ["created"],
        ["created", "new_key", "stale"],
    ],
    ids=["empty-outcomes", "too-few-outcomes", "too-many-outcomes"],
)
async def test_publish_batch_outcome_count_mismatch_raises_protocol_error(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    wire_outcomes: list[str],
) -> None:
    """An HTTP 200 response whose `outcomes` length differs from rows sent fails closed."""
    respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcomes": wire_outcomes})
    )
    records = [_sample_record(record_key="rec-1"), _sample_record(record_key="rec-2")]

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.publish_batch(records)

    assert exc_info.value.status_code == HTTPStatus.OK
    expected = snapshot(
        {
            "empty-outcomes": """\
raised| ProtocolError: Expected 2 batch publish outcomes, got 0.
status_code| 200
body_excerpt| '{"outcomes":[]}'
cause| None
""",
            "too-few-outcomes": """\
raised| ProtocolError: Expected 2 batch publish outcomes, got 1.
status_code| 200
body_excerpt| '{"outcomes":["created"]}'
cause| None
""",
            "too-many-outcomes": """\
raised| ProtocolError: Expected 2 batch publish outcomes, got 3.
status_code| 200
body_excerpt| '{"outcomes":["created","new_key","stale"]}'
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


async def test_publish_batch_uses_pre_request_snapshot_when_caller_mutates_list(
    respx2_router: respx2.MockRouter,
) -> None:
    """Outcome count compares against the pre-request snapshot tuple, not the caller's list."""
    records_ok = [_sample_record(record_key="rec-1"), _sample_record(record_key="rec-2")]

    def _mutate_and_match_sent(request: httpx2.Request) -> httpx2.Response:
        del request
        records_ok.append(_sample_record(record_key="rec-3"))
        return httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created", "new_key"]})

    respx2_router.post(f"{BASE_URL}/records").mock(side_effect=_mutate_and_match_sent)

    async with PachinkoClient(BASE_URL) as client:
        result = await client.publish_batch(records_ok)

    assert result == BatchPublishResult(
        outcomes=(BatchPublishOutcome.CREATED, BatchPublishOutcome.NEW_KEY)
    )

    records_mismatch = [_sample_record(record_key="rec-1"), _sample_record(record_key="rec-2")]

    def _mutate_and_match_mutated(request: httpx2.Request) -> httpx2.Response:
        del request
        records_mismatch.append(_sample_record(record_key="rec-3"))
        return httpx2.Response(
            HTTPStatus.OK,
            json={"outcomes": ["created", "new_key", "stale"]},
        )

    respx2_router.post(f"{BASE_URL}/records").mock(side_effect=_mutate_and_match_mutated)

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.publish_batch(records_mismatch)

    assert exc_info.value.status_code == HTTPStatus.OK
    assert error_view(exc_info.value) == snapshot("""\
raised| ProtocolError: Expected 2 batch publish outcomes, got 3.
status_code| 200
body_excerpt| '{"outcomes":["created","new_key","stale"]}'
cause| None
""")


@pytest.mark.parametrize(
    "case",
    PROTOCOL_FAILURE_CASES,
    ids=[case.label for case in PROTOCOL_FAILURE_CASES],
)
async def test_publish_batch_protocol_failures_fail_closed(
    respx2_router: respx2.MockRouter,
    case: _ProtocolFailureCase,
) -> None:
    """Malformed outcomes, unexpected statuses, and unknown refusal codes fail closed."""
    respx2_router.post(f"{BASE_URL}/records").mock(return_value=case.response)
    records = [_sample_record(record_key="rec-1"), _sample_record(record_key="rec-2")]

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.publish_batch(records)

    assert exc_info.value.status_code == case.response.status_code
    expected = snapshot(
        {
            "outcomes-unknown": """\
raised| ProtocolError: Unknown value 'acked' at outcomes[1] in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcomes":["created","acked"]}'
cause| ValueError
""",
            "outcomes-empty-string": """\
raised| ProtocolError: Unknown value '' at outcomes[1] in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcomes":["created",""]}'
cause| ValueError
""",
            "outcomes-non-string-int": """\
raised| ProtocolError: Expected string at outcomes[1] in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcomes":["created",123]}'
cause| None
""",
            "outcomes-non-string-none": """\
raised| ProtocolError: Expected string at outcomes[1] in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcomes":["created",null]}'
cause| None
""",
            "outcomes-non-string-bool": """\
raised| ProtocolError: Expected string at outcomes[1] in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcomes":["created",true]}'
cause| None
""",
            "outcomes-non-string-object": """\
raised| ProtocolError: Expected string at outcomes[1] in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcomes":["created",{}]}'
cause| None
""",
            "outcomes-missing": """\
raised| ProtocolError: Expected array field 'outcomes' in HTTP 200 response.
status_code| 200
body_excerpt| '{}'
cause| None
""",
            "outcomes-string-not-list": """\
raised| ProtocolError: Expected array field 'outcomes' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcomes":"created"}'
cause| None
""",
            "outcomes-object-not-list": """\
raised| ProtocolError: Expected array field 'outcomes' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcomes":{}}'
cause| None
""",
            "outcomes-none-not-list": """\
raised| ProtocolError: Expected array field 'outcomes' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcomes":null}'
cause| None
""",
            "200-json-array": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '["created","new_key"]'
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
body_excerpt| '{"outcomes":["created","new_key"]}'
cause| None
""",
            "status-mismatch-400-too-many-rows": """\
raised| ProtocolError: Unexpected refusal pair (400, 'too_many_rows') from service.
status_code| 400
body_excerpt| '{"error":"too_many_rows","message":"wrong status"}'
cause| None
""",
            "status-mismatch-413-bad-request": """\
raised| ProtocolError: Unexpected refusal pair (413, 'bad_request') from service.
status_code| 413
body_excerpt| '{"error":"bad_request","message":"wrong status"}'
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
async def test_publish_batch_strict_utf8_json_constants_and_204_fail_closed(
    respx2_router: respx2.MockRouter,
    client_mode: str,
    case: _ProtocolFailureCase,
) -> None:
    """Invalid UTF-8, NaN/Infinity/-Infinity, and 204 fail closed on owned & supplied clients."""
    respx2_router.post(f"{BASE_URL}/records").mock(return_value=case.response)

    if client_mode == "supplied-follow-redirects":
        async with (
            httpx2.AsyncClient(follow_redirects=True) as supplied,
            PachinkoClient(BASE_URL, http_client=supplied) as client,
        ):
            with pytest.raises(ProtocolError) as exc_info:
                await client.publish_batch([_sample_record()])
    else:
        async with PachinkoClient(BASE_URL) as client:
            with pytest.raises(ProtocolError) as exc_info:
                await client.publish_batch([_sample_record()])

    assert exc_info.value.status_code == case.response.status_code
    expected = snapshot(
        {
            "invalid-utf8-latin1": """\
raised| ProtocolError: Expected valid UTF-8 JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"outcomes": ["created"], "extra": "�"}'
cause| UnicodeDecodeError
""",
            "json-nan": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"outcomes": ["created"], "extra": NaN}'
cause| ValueError
""",
            "json-infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"outcomes": ["created"], "extra": Infinity}'
cause| ValueError
""",
            "json-neg-infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"outcomes": ["created"], "extra": -Infinity}'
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
async def test_publish_batch_does_not_follow_307_redirect(
    respx2_router: respx2.MockRouter,
    client_mode: str,
) -> None:
    """A 307 redirect raises `ProtocolError` after 1 call and never invokes the target."""
    records_url = f"{BASE_URL}/records"
    redirect_target = f"{BASE_URL}/records-redirected"
    route = respx2_router.post(records_url).mock(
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
                await client.publish_batch([_sample_record()])
    else:
        async with PachinkoClient(BASE_URL) as client:
            with pytest.raises(ProtocolError) as exc_info:
                await client.publish_batch([_sample_record()])

    assert exc_info.value.status_code == HTTPStatus.TEMPORARY_REDIRECT
    assert route.call_count == 1
    assert [str(call.request.url) for call in respx2_router.calls] == [records_url]
    assert error_view(exc_info.value) == snapshot("""\
raised| ProtocolError: Expected JSON object in HTTP 307 response body.
status_code| 307
body_excerpt| None
cause| JSONDecodeError
""")


@pytest.mark.parametrize(
    "case",
    ALL_REFUSAL_CASES,
    ids=[case.code for case in ALL_REFUSAL_CASES],
)
async def test_publish_batch_maps_all_eleven_refusals_without_retry(
    respx2_router: respx2.MockRouter,
    case: _RefusalCase,
) -> None:
    """Every row of the 11-row refusal map raises its typed `RefusalError` with 1 attempt."""
    route = respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(
            case.status_code,
            json={"error": case.code, "message": case.message},
        )
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(case.exc_type) as exc_info:
            await client.publish_batch([_sample_record()])

    assert type(exc_info.value) is case.exc_type
    assert not isinstance(exc_info.value, PullTimeoutError)
    assert exc_info.value.status_code == case.status_code
    assert exc_info.value.code == case.code
    assert exc_info.value.message == case.message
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
raised| PayloadTooLargeError: 413 payload_too_large: row 2 payload exceeds limit
status_code| 413
code| 'payload_too_large'
message| 'row 2 payload exceeds limit'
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
    assert error_view(exc_info.value) == expected[case.code]


@pytest.mark.parametrize(
    "case",
    [
        _RefusalCase(
            HTTPStatus.BAD_REQUEST,
            "bad_request",
            "records[1].publisher_id: unknown field `publisher_id`",
            BadRequestError,
        ),
        _RefusalCase(
            HTTPStatus.BAD_REQUEST,
            "bad_request",
            "row 2: invalid base64 payload",
            BadRequestError,
        ),
        _RefusalCase(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            "payload_too_large",
            "row 2 payload exceeds limit",
            PayloadTooLargeError,
        ),
    ],
    ids=["serde-zero-based", "route-base64-one-based", "route-size-one-based"],
)
async def test_publish_batch_preserves_row_naming_messages_verbatim(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    case: _RefusalCase,
) -> None:
    """Both `records[n]` (0-based) and `row N` (1-based) refusal messages pass through verbatim."""
    respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(
            case.status_code,
            json={"error": case.code, "message": case.message},
        )
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(case.exc_type) as exc_info:
            await client.publish_batch([_sample_record(), _sample_record(record_key="rec-2")])

    assert exc_info.value.status_code == case.status_code
    assert exc_info.value.code == case.code
    assert exc_info.value.message == case.message
    expected = snapshot(
        {
            "serde-zero-based": """\
raised| BadRequestError: 400 bad_request: records[1].publisher_id: unknown field `publisher_id`
status_code| 400
code| 'bad_request'
message| 'records[1].publisher_id: unknown field `publisher_id`'
cause| None
""",
            "route-base64-one-based": """\
raised| BadRequestError: 400 bad_request: row 2: invalid base64 payload
status_code| 400
code| 'bad_request'
message| 'row 2: invalid base64 payload'
cause| None
""",
            "route-size-one-based": """\
raised| PayloadTooLargeError: 413 payload_too_large: row 2 payload exceeds limit
status_code| 413
code| 'payload_too_large'
message| 'row 2 payload exceeds limit'
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize(
    ("transport_exc", "expected_exc"),
    [
        (httpx2.ConnectError("connection refused"), TransportError),
        (httpx2.ReadTimeout("timed out reading"), TransportTimeoutError),
    ],
    ids=["connect-error", "read-timeout"],
)
async def test_publish_batch_maps_transport_errors_without_retry(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    transport_exc: Exception,
    expected_exc: type[TransportError],
) -> None:
    """Transport errors map to `TransportError`/`TransportTimeoutError` with 1 attempt."""
    route = respx2_router.post(f"{BASE_URL}/records").mock(side_effect=transport_exc)

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(expected_exc) as exc_info:
            await client.publish_batch([_sample_record()])

    assert type(exc_info.value) is expected_exc
    assert exc_info.value.__cause__ is transport_exc
    assert route.call_count == 1
    expected = snapshot(
        {
            "connect-error": """\
raised| TransportError: HTTP transport error during POST /records: connection refused
cause| ConnectError
""",
            "read-timeout": """\
raised| TransportTimeoutError: HTTP transport timeout during POST /records: timed out reading
cause| ReadTimeout
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize("position", ["pocket_key", "record_key"])
@pytest.mark.parametrize(
    "t60_key",
    ["a\x00b", "a\rb", "a\nb", "a/b", ".", ".."],
    ids=["nul", "cr", "lf", "slash", "dot", "dotdot"],
)
async def test_publish_batch_sends_unlanded_t60_keys_unencoded(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    position: str,
    t60_key: str,
) -> None:
    """Unlanded T60 key rules are not enforced at the pin; keys travel unencoded in JSON."""
    pocket_key = t60_key if position == "pocket_key" else "orders"
    record_key = t60_key if position == "record_key" else "rec-1"
    route = respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created"]})
    )

    async with PachinkoClient(BASE_URL) as client:
        result = await client.publish_batch([PublishRecord(pocket_key, record_key, 1, b"ok")])

    assert result == BatchPublishResult(outcomes=(BatchPublishOutcome.CREATED,))
    assert route.call_count == 1
    decoded = json.loads(route.calls[0].request.content.decode("utf-8"))
    assert decoded["records"][0][position] == t60_key
    expected = snapshot(
        {
            "nul-pocket_key": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"a\\u0000b","record_key":"rec-1","rank":1,"payload":"b2s="}]}
""",
            "nul-record_key": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"a\\u0000b","rank":1,"payload":"b2s="}]}
""",
            "cr-pocket_key": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"a\\rb","record_key":"rec-1","rank":1,"payload":"b2s="}]}
""",
            "cr-record_key": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"a\\rb","rank":1,"payload":"b2s="}]}
""",
            "lf-pocket_key": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"a\\nb","record_key":"rec-1","rank":1,"payload":"b2s="}]}
""",
            "lf-record_key": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"a\\nb","rank":1,"payload":"b2s="}]}
""",
            "slash-pocket_key": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"a/b","record_key":"rec-1","rank":1,"payload":"b2s="}]}
""",
            "slash-record_key": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"a/b","rank":1,"payload":"b2s="}]}
""",
            "dot-pocket_key": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":".","record_key":"rec-1","rank":1,"payload":"b2s="}]}
""",
            "dot-record_key": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":".","rank":1,"payload":"b2s="}]}
""",
            "dotdot-pocket_key": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"..","record_key":"rec-1","rank":1,"payload":"b2s="}]}
""",
            "dotdot-record_key": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"..","rank":1,"payload":"b2s="}]}
""",
        }
    )
    assert request_view(respx2_router.calls) == expected[case_name(request)]


@pytest.mark.parametrize("position", ["pocket_key", "record_key"])
async def test_publish_batch_sends_t60_overlong_1025_byte_key(
    respx2_router: respx2.MockRouter,
    position: str,
) -> None:
    """Keys over T60's unlanded 1,024-byte limit are still sent at the pin in either position."""
    overlong_key = "k" * T60_OVERLONG_KEY_LEN
    pocket_key = overlong_key if position == "pocket_key" else "orders"
    record_key = overlong_key if position == "record_key" else "rec-1"
    route = respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created"]})
    )

    async with PachinkoClient(BASE_URL) as client:
        result = await client.publish_batch([PublishRecord(pocket_key, record_key, 1, b"ok")])

    assert result == BatchPublishResult(outcomes=(BatchPublishOutcome.CREATED,))
    assert route.call_count == 1
    decoded = json.loads(route.calls[0].request.content.decode("utf-8"))
    assert decoded["records"][0][position] == overlong_key


@pytest.mark.parametrize("position", ["pocket_key", "record_key"])
@pytest.mark.parametrize(
    ("raw_key", "encoded_segment"),
    [
        ("a/b", "a%2Fb"),
        ("100%ok", "100%25ok"),
        ("a b", "a%20b"),
        ("é", "%C3%A9"),
        (".", "%2E"),
        ("..", "%2E%2E"),
    ],
    ids=["slash", "percent", "space", "non-ascii", "dot", "dotdot"],
)
async def test_cross_route_unusual_keys_encoded_in_path_but_not_in_batch_json(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    position: str,
    raw_key: str,
    encoded_segment: str,
) -> None:
    """Single `publish` percent-encodes keys in path segments; `publish_batch` keeps them raw."""
    pocket_key = raw_key if position == "pocket_key" else "orders"
    record_key = raw_key if position == "record_key" else "rec-1"
    encoded_pocket = encoded_segment if position == "pocket_key" else "orders"
    encoded_record = encoded_segment if position == "record_key" else "rec-1"
    expected_raw_path = f"/pockets/{encoded_pocket}/records/{encoded_record}".encode("ascii")

    single_url = f"{BASE_URL}/pockets/{encoded_pocket}/records/{encoded_record}"
    single_route = respx2_router.put(single_url)
    single_route.mock(return_value=httpx2.Response(HTTPStatus.OK, json={"outcome": "created"}))
    batch_route = respx2_router.post(f"{BASE_URL}/records").mock(
        return_value=httpx2.Response(HTTPStatus.OK, json={"outcomes": ["created"]})
    )

    async with PachinkoClient(BASE_URL) as client:
        single_outcome = await client.publish(pocket_key, record_key, 1, b"ok")
        batch_result = await client.publish_batch(
            [PublishRecord(pocket_key, record_key, 1, b"ok")]
        )

    assert single_outcome is PublishOutcome.CREATED
    assert batch_result == BatchPublishResult(outcomes=(BatchPublishOutcome.CREATED,))
    assert single_route.call_count == 1
    assert batch_route.call_count == 1
    assert len(respx2_router.calls) == TWO_CALLS
    assert single_route.calls[0].request.url.raw_path == expected_raw_path
    batch_body = json.loads(batch_route.calls[0].request.content.decode("utf-8"))
    assert batch_body == {
        "records": [
            {
                "pocket_key": pocket_key,
                "record_key": record_key,
                "rank": 1,
                "payload": "b2s=",
            }
        ]
    }
    expected = snapshot(
        {
            "slash-pocket_key": """\
sent| PUT http://pachinko.invalid/pockets/a%2Fb/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"a/b","record_key":"rec-1","rank":1,"payload":"b2s="}]}
""",
            "slash-record_key": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/a%2Fb (application/json)
sent| {"rank":1,"payload":"b2s="}
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"a/b","rank":1,"payload":"b2s="}]}
""",
            "percent-pocket_key": """\
sent| PUT http://pachinko.invalid/pockets/100%25ok/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"100%ok","record_key":"rec-1","rank":1,"payload":"b2s="}]}
""",
            "percent-record_key": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/100%25ok (application/json)
sent| {"rank":1,"payload":"b2s="}
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"100%ok","rank":1,"payload":"b2s="}]}
""",
            "space-pocket_key": """\
sent| PUT http://pachinko.invalid/pockets/a%20b/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"a b","record_key":"rec-1","rank":1,"payload":"b2s="}]}
""",
            "space-record_key": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/a%20b (application/json)
sent| {"rank":1,"payload":"b2s="}
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"a b","rank":1,"payload":"b2s="}]}
""",
            "non-ascii-pocket_key": """\
sent| PUT http://pachinko.invalid/pockets/%C3%A9/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"é","record_key":"rec-1","rank":1,"payload":"b2s="}]}
""",
            "non-ascii-record_key": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/%C3%A9 (application/json)
sent| {"rank":1,"payload":"b2s="}
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"é","rank":1,"payload":"b2s="}]}
""",
            "dot-pocket_key": """\
sent| PUT http://pachinko.invalid/pockets/%2E/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":".","record_key":"rec-1","rank":1,"payload":"b2s="}]}
""",
            "dot-record_key": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/%2E (application/json)
sent| {"rank":1,"payload":"b2s="}
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":".","rank":1,"payload":"b2s="}]}
""",
            "dotdot-pocket_key": """\
sent| PUT http://pachinko.invalid/pockets/%2E%2E/records/rec-1 (application/json)
sent| {"rank":1,"payload":"b2s="}
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"..","record_key":"rec-1","rank":1,"payload":"b2s="}]}
""",
            "dotdot-record_key": """\
sent| PUT http://pachinko.invalid/pockets/orders/records/%2E%2E (application/json)
sent| {"rank":1,"payload":"b2s="}
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"orders","record_key":"..","rank":1,"payload":"b2s="}]}
""",
        }
    )
    assert request_view(respx2_router.calls) == expected[case_name(request)]


@pytest.mark.parametrize("position", ["pocket_key", "record_key"])
@pytest.mark.parametrize(
    "bad_key",
    ["", "\ud800", 123],
    ids=["empty", "lone-surrogate", "non-str"],
)
async def test_cross_route_refused_keys_fail_before_sending_on_both_routes(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    position: str,
    bad_key: object,
) -> None:
    """Keys refused by 0018 fail before sending on both `publish` and `publish_batch`."""
    pocket_key = cast("str", bad_key) if position == "pocket_key" else "orders"
    record_key = cast("str", bad_key) if position == "record_key" else "rec-1"

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as single_exc:
            await client.publish(pocket_key, record_key, 1, b"ok")
        with pytest.raises(InvalidArgumentError) as batch_exc:
            await client.publish_batch([PublishRecord(pocket_key, record_key, 1, b"ok")])

    assert str(single_exc.value) == str(batch_exc.value)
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
            "non-str-pocket_key": """\
raised| InvalidArgumentError: pocket_key must be a str.
cause| None
""",
            "non-str-record_key": """\
raised| InvalidArgumentError: record_key must be a str.
cause| None
""",
        }
    )
    assert error_view(batch_exc.value) == expected[case_name(request)]
