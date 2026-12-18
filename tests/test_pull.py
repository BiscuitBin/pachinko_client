# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for pull result types and `PachinkoClient.acquire_lease`."""

import inspect
import json
from dataclasses import FrozenInstanceError
from enum import Enum
from http import HTTPStatus
from typing import cast

import anyio
import httpx2
import pytest
import respx2
from inline_snapshot import snapshot

from pachinko_client import (
    BadRequestError,
    Batch,
    BodyTooLargeError,
    ClientClosedError,
    HeldRecord,
    InvalidArgumentError,
    Lease,
    LeaseId,
    LeaseNotActiveError,
    Mark,
    NoPocket,
    NotReadyError,
    PachinkoClient,
    ProtocolError,
    PulledRecord,
    PullResult,
    PullTimeoutError,
    RefusalError,
    TransportError,
    TransportTimeoutError,
    encode_payload,
)
from snapshot_views import case_name, error_view, request_view

BASE_URL = "http://pachinko.invalid"
VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"
VALID_UUIDV4 = "550e8400-e29b-41d4-a716-446655440000"
EXPIRES_AT = 1_700_000_000_000
MIN_RANK = -(2**63)
MAX_RANK = (2**63) - 1
LARGE_LIMIT = 10_000
HUGE_SERIALIZABLE_LIMIT = 2**100
UNSERIALIZABLE_LIMIT = 10**5000
OVERLONG_ASCII_LEN = 70_000
OVERLONG_NON_ASCII_LEN = 12_000
HTTP_OK = 200
HTTP_NO_CONTENT = 204
HTTP_URI_TOO_LONG = 414
HTTP_BAD_GATEWAY = 502


class _HugeLimitEnum(int, Enum):
    HUGE = UNSERIALIZABLE_LIMIT


class _LyingInt(int):
    def __str__(self) -> str:
        return "1"


def _assert_pull_body(request: httpx2.Request, expected_limit: int) -> None:
    """Assert the request body is exact `{"limit": expected_limit}` with true `int` type."""
    assert request.method == "POST"
    decoded: object = json.loads(request.content.decode("utf-8"))
    assert isinstance(decoded, dict)
    assert decoded == {"limit": expected_limit}
    assert type(decoded["limit"]) is int


def _sample_lease_payload() -> dict[str, object]:
    return {
        "lease_id": VALID_UUIDV7,
        "pocket_key": "orders",
        "expires_at": EXPIRES_AT,
        "records": [
            {
                "record_key": "rec-1",
                "rank": 7,
                "payload": encode_payload(b"\x00\xff"),
                "mark": "unsettled",
            },
        ],
    }


def _sample_expected_lease() -> Lease:
    return Lease(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(
            HeldRecord(
                record_key="rec-1",
                rank=7,
                payload=b"\x00\xff",
                mark=Mark.UNSETTLED,
            ),
        ),
    )


def test_pull_types_are_frozen_slotted_and_comparable() -> None:
    """`PulledRecord`, `Batch`, `NoPocket`, and `PullResult` obey decisions 0018 and 0021."""
    record = PulledRecord(record_key="rec-1", rank=42, payload=b"\x00\xff")
    batch = Batch(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(record,),
    )
    no_pocket = NoPocket()

    result_batch: PullResult = batch
    result_none: PullResult = no_pocket

    assert result_batch == Batch(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(PulledRecord(record_key="rec-1", rank=42, payload=b"\x00\xff"),),
    )
    assert batch.consumer_id == "consumer-1"
    assert batch.release_result is None
    assert Batch.__hash__ is None
    batch_obj: object = batch
    with pytest.raises(TypeError):
        hash(batch_obj)
    assert result_none == NoPocket()
    assert not hasattr(record, "__dict__")
    assert not hasattr(batch, "__dict__")
    assert not hasattr(no_pocket, "__dict__")

    def _mutate(obj: object, field: str, value: object) -> None:
        setattr(obj, field, value)

    with pytest.raises(FrozenInstanceError):
        _mutate(batch, "pocket_key", "other")
    with pytest.raises(FrozenInstanceError):
        _mutate(record, "rank", 1)


def test_pull_signature_has_no_default_limit() -> None:
    """`PachinkoClient.acquire_lease(self, consumer_id: str, limit: int)` requires `limit`."""
    assert not hasattr(PachinkoClient, "pull")
    sig = inspect.signature(PachinkoClient.acquire_lease)
    assert list(sig.parameters) == ["self", "consumer_id", "limit"]
    assert sig.parameters["limit"].default is inspect.Parameter.empty


def test_pull_docstring_documents_recover_first_and_clock_rules() -> None:
    """`acquire_lease` docstring documents recover-first, `get_lease`, `limit=0`, and clock."""
    doc = PachinkoClient.acquire_lease.__doc__
    assert doc is not None
    for phrase in (
        "PullTimeoutError",
        "TransportError",
        "TransportTimeoutError",
        "ProtocolError",
        "ClientClosedError",
        "get_lease",
        "does not extend",
        "limit",
        "no held records",
        "nothing_claimed",
        "T46",
        "share one lease",
        "expires_at",
    ):
        assert phrase in doc, f"missing {phrase!r} in PachinkoClient.acquire_lease docstring"


@pytest.mark.parametrize(
    ("lease_id_raw", "pocket_key", "record_key"),
    [
        pytest.param(VALID_UUIDV7, "orders", "rec-1", id="uuidv7-normal"),
        pytest.param(VALID_UUIDV4, "", "", id="uuidv4-empty-keys-allowed-on-decode"),
    ],
)
async def test_pull_decodes_batch_with_records_and_exact_request_body(
    respx2_router: respx2.MockRouter,
    lease_id_raw: str,
    pocket_key: str,
    record_key: str,
) -> None:
    """`pull` sends exact `{"limit": n}` and returns exact whole `Batch` ignoring extra fields."""
    route = respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").respond(
        HTTPStatus.OK,
        json={
            "outcome": "batch",
            "lease_id": lease_id_raw,
            "pocket_key": pocket_key,
            "expires_at": EXPIRES_AT,
            "extra_top": "ignored",
            "records": [
                {
                    "record_key": record_key,
                    "rank": MIN_RANK,
                    "payload": encode_payload(b"\x00\x01\xfe\xff"),
                    "extra_rec": 123,
                },
                {
                    "record_key": "rec-zero",
                    "rank": 0,
                    "payload": "",
                },
                {
                    "record_key": "rec-max",
                    "rank": MAX_RANK,
                    "payload": encode_payload(b"hello"),
                },
            ],
        },
    )

    async with PachinkoClient(BASE_URL) as client:
        result = await client.acquire_lease("consumer-1", 3)

    assert result == Batch(
        lease_id=LeaseId(lease_id_raw),
        consumer_id="consumer-1",
        pocket_key=pocket_key,
        expires_at=EXPIRES_AT,
        records=(
            PulledRecord(record_key=record_key, rank=MIN_RANK, payload=b"\x00\x01\xfe\xff"),
            PulledRecord(record_key="rec-zero", rank=0, payload=b""),
            PulledRecord(record_key="rec-max", rank=MAX_RANK, payload=b"hello"),
        ),
    )
    assert route.call_count == 1
    _assert_pull_body(route.calls[0].request, 3)
    expected = snapshot(
        {
            "01960c90-7c4e-7b2a-9a1b-1234567890ab": Batch(
                lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
                consumer_id="consumer-1",
                pocket_key="orders",
                expires_at=1700000000000,
                records=(
                    PulledRecord(
                        record_key="rec-1", rank=-9223372036854775808, payload=b"\x00\x01\xfe\xff"
                    ),
                    PulledRecord(record_key="rec-zero", rank=0, payload=b""),
                    PulledRecord(record_key="rec-max", rank=9223372036854775807, payload=b"hello"),
                ),
            ),
            "550e8400-e29b-41d4-a716-446655440000": Batch(
                lease_id=LeaseId(value="550e8400-e29b-41d4-a716-446655440000"),
                consumer_id="consumer-1",
                pocket_key="",
                expires_at=1700000000000,
                records=(
                    PulledRecord(
                        record_key="", rank=-9223372036854775808, payload=b"\x00\x01\xfe\xff"
                    ),
                    PulledRecord(record_key="rec-zero", rank=0, payload=b""),
                    PulledRecord(record_key="rec-max", rank=9223372036854775807, payload=b"hello"),
                ),
            ),
        }
    )
    assert result == expected[lease_id_raw]
    assert request_view(respx2_router.calls) == snapshot("""\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":3}
""")


async def test_pull_returns_no_pocket_data(respx2_router: respx2.MockRouter) -> None:
    """`200 {"outcome": "no_pocket"}` returns `NoPocket()` as data and ignores extra keys."""
    route = respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").respond(
        HTTPStatus.OK,
        json={"outcome": "no_pocket", "extra": True},
    )

    async with PachinkoClient(BASE_URL) as client:
        result = await client.acquire_lease("consumer-1", 1)

    assert result == NoPocket()
    assert route.call_count == 1
    _assert_pull_body(route.calls[0].request, 1)
    assert result == snapshot(NoPocket())
    assert request_view(respx2_router.calls) == snapshot("""\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
""")


@pytest.mark.parametrize(
    "limit",
    [
        pytest.param(0, id="zero"),
        pytest.param(1, id="one"),
        pytest.param(LARGE_LIMIT, id="ten-thousand"),
        pytest.param(HUGE_SERIALIZABLE_LIMIT, id="two-to-100"),
    ],
)
async def test_pull_sends_zero_and_large_limits_unclamped(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    limit: int,
) -> None:
    """`limit=0`, `10_000`, and `2**100` are always sent unclamped with true `int` JSON type."""
    route = respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").respond(
        HTTPStatus.OK,
        json={
            "outcome": "batch",
            "lease_id": VALID_UUIDV7,
            "pocket_key": "orders",
            "expires_at": EXPIRES_AT,
            "records": [],
        },
    )

    async with PachinkoClient(BASE_URL) as client:
        result = await client.acquire_lease("consumer-1", limit)

    assert result == Batch(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(),
    )
    assert route.call_count == 1
    _assert_pull_body(route.calls[0].request, limit)
    expected = snapshot(
        {
            "zero": """\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":0}
""",
            "one": """\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1}
""",
            "ten-thousand": """\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":10000}
""",
            "two-to-100": """\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":1267650600228229401496703205376}
""",
        }
    )
    assert request_view(respx2_router.calls) == expected[case_name(request)]


async def test_pull_lifecycle_check_precedes_argument_validation(
    respx2_router: respx2.MockRouter,
) -> None:
    """Unentered, exited, and closed-supplied clients raise `ClientClosedError` on bad inputs."""
    errors: list[ClientClosedError] = []
    unentered = PachinkoClient(BASE_URL)
    with pytest.raises(ClientClosedError) as exc_info:
        await unentered.acquire_lease("", -1)
    errors.append(exc_info.value)
    bool_limit: object = True
    with pytest.raises(ClientClosedError) as exc_info:
        await unentered.acquire_lease("\ud800", cast("int", bool_limit))
    errors.append(exc_info.value)

    closed_owned = PachinkoClient(BASE_URL)
    async with closed_owned:
        pass
    with pytest.raises(ClientClosedError) as exc_info:
        await closed_owned.acquire_lease("", -1)
    errors.append(exc_info.value)

    supplied = httpx2.AsyncClient(trust_env=False)
    async with PachinkoClient(BASE_URL, http_client=supplied) as client:
        await supplied.aclose()
        with pytest.raises(ClientClosedError) as exc_info:
            await client.acquire_lease("", -1)
        errors.append(exc_info.value)

    assert respx2_router.calls.call_count == 0
    assert "\n".join(error_view(error) for error in errors) == snapshot("""\
raised| ClientClosedError: PachinkoClient must be entered as an async context manager and not
...|  closed.
cause| None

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
    ("consumer_id", "limit"),
    [
        pytest.param("", 1, id="empty-consumer-id"),
        pytest.param("\ud800", 1, id="lone-surrogate-consumer-id"),
        pytest.param(123, 1, id="int-consumer-id"),
        pytest.param(None, 1, id="none-consumer-id"),
        pytest.param("consumer-1", -1, id="negative-one-limit"),
        pytest.param("consumer-1", -100, id="negative-hundred-limit"),
        pytest.param("consumer-1", True, id="bool-true-limit"),
        pytest.param("consumer-1", False, id="bool-false-limit"),
        pytest.param("consumer-1", 1.0, id="float-limit"),
        pytest.param("consumer-1", "1", id="str-limit"),
        pytest.param("consumer-1", None, id="none-limit"),
    ],
)
async def test_pull_rejects_invalid_arguments_before_sending(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    consumer_id: object,
    limit: object,
) -> None:
    """Invalid `consumer_id` or `limit` raises `InvalidArgumentError` with zero requests sent."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await client.acquire_lease(cast("str", consumer_id), cast("int", limit))

    assert respx2_router.calls.call_count == 0
    expected = snapshot(
        {
            "empty-consumer-id": """\
raised| InvalidArgumentError: consumer_id must not be empty.
cause| None
""",
            "lone-surrogate-consumer-id": """\
raised| InvalidArgumentError: consumer_id must be valid UTF-8 without lone surrogates.
cause| UnicodeEncodeError
""",
            "int-consumer-id": """\
raised| InvalidArgumentError: consumer_id must be a str.
cause| None
""",
            "none-consumer-id": """\
raised| InvalidArgumentError: consumer_id must be a str.
cause| None
""",
            "negative-one-limit": """\
raised| InvalidArgumentError: limit must be >= 0.
cause| None
""",
            "negative-hundred-limit": """\
raised| InvalidArgumentError: limit must be >= 0.
cause| None
""",
            "bool-true-limit": """\
raised| InvalidArgumentError: limit must be a non-negative int, not bool or another type.
cause| None
""",
            "bool-false-limit": """\
raised| InvalidArgumentError: limit must be a non-negative int, not bool or another type.
cause| None
""",
            "float-limit": """\
raised| InvalidArgumentError: limit must be a non-negative int, not bool or another type.
cause| None
""",
            "str-limit": """\
raised| InvalidArgumentError: limit must be a non-negative int, not bool or another type.
cause| None
""",
            "none-limit": """\
raised| InvalidArgumentError: limit must be a non-negative int, not bool or another type.
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize(
    "huge_limit",
    [
        pytest.param(UNSERIALIZABLE_LIMIT, id="plain-10-pow-5000"),
        pytest.param(_HugeLimitEnum.HUGE, id="int-enum-10-pow-5000"),
        pytest.param(_LyingInt(UNSERIALIZABLE_LIMIT), id="int-subclass-lying-str"),
    ],
)
async def test_pull_rejects_unserializable_huge_limit_chained_from_value_error(
    respx2_router: respx2.MockRouter,
    huge_limit: int,
) -> None:
    """Limits over Python's JSON int-to-str limit fail before sending, chained from ValueError."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await client.acquire_lease("consumer-1", huge_limit)

    assert isinstance(exc_info.value.__cause__, ValueError)
    assert respx2_router.calls.call_count == 0
    # The rest of the message is Python's own and names its configurable digit limit.
    assert str(exc_info.value).startswith("limit cannot be serialized to JSON: ")


@pytest.mark.parametrize(
    "base_spec",
    [
        pytest.param((BASE_URL, b""), id="root"),
        pytest.param((f"{BASE_URL}/api/v1", b"/api/v1"), id="with-prefix"),
    ],
)
@pytest.mark.parametrize(
    "segment_spec",
    [
        pytest.param(("a/b", b"a%2Fb"), id="slash"),
        pytest.param(("100%done", b"100%25done"), id="percent"),
        pytest.param(("a b", b"a%20b"), id="space"),
        pytest.param(("é/日本語", b"%C3%A9%2F%E6%97%A5%E6%9C%AC%E8%AA%9E"), id="non-ascii"),
        pytest.param((".", b"%2E"), id="single-dot"),
        pytest.param(("..", b"%2E%2E"), id="double-dot"),
        pytest.param(("q?x#y+z", b"q%3Fx%23y%2Bz"), id="query-frag-plus"),
    ],
)
@pytest.mark.parametrize("owns_client", [True, False], ids=["owned", "supplied"])
async def test_pull_encodes_consumer_id_path_segment_verbatim(
    respx2_router: respx2.MockRouter,
    base_spec: tuple[str, bytes],
    segment_spec: tuple[str, bytes],
    *,
    owns_client: bool,
) -> None:
    """`pull` percent-encodes `consumer_id` onto the exact wire `raw_path`."""
    raw_base, prefix_bytes = base_spec
    consumer_id, encoded_segment = segment_spec
    expected_raw_path = prefix_bytes + b"/consumers/" + encoded_segment + b"/pull"
    route = respx2_router.route(method="POST", host="pachinko.invalid").respond(
        HTTPStatus.OK,
        json={"outcome": "no_pocket"},
    )

    if owns_client:
        async with PachinkoClient(raw_base) as client:
            assert await client.acquire_lease(consumer_id, 1) == NoPocket()
    else:
        async with (
            httpx2.AsyncClient(trust_env=False) as supplied,
            PachinkoClient(raw_base, http_client=supplied) as client,
        ):
            assert await client.acquire_lease(consumer_id, 1) == NoPocket()

    assert route.call_count == 1
    assert route.calls[0].request.url.raw_path == expected_raw_path
    _assert_pull_body(route.calls[0].request, 1)
    # Both clients must send the same request, so they share one entry.
    expected = snapshot(
        {
            "http://pachinko.invalid a/b": """\
sent| POST http://pachinko.invalid/consumers/a%2Fb/pull (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid/api/v1 a/b": """\
sent| POST http://pachinko.invalid/api/v1/consumers/a%2Fb/pull (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid 100%done": """\
sent| POST http://pachinko.invalid/consumers/100%25done/pull (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid/api/v1 100%done": """\
sent| POST http://pachinko.invalid/api/v1/consumers/100%25done/pull (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid a b": """\
sent| POST http://pachinko.invalid/consumers/a%20b/pull (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid/api/v1 a b": """\
sent| POST http://pachinko.invalid/api/v1/consumers/a%20b/pull (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid é/日本語": """\
sent| POST http://pachinko.invalid/consumers/%C3%A9%2F%E6%97%A5%E6%9C%AC%E8%AA%9E/pull
...|  (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid/api/v1 é/日本語": """\
sent| POST http://pachinko.invalid/api/v1/consumers/%C3%A9%2F%E6%97%A5%E6%9C%AC%E8%AA%9E/pull
...|  (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid .": """\
sent| POST http://pachinko.invalid/consumers/%2E/pull (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid/api/v1 .": """\
sent| POST http://pachinko.invalid/api/v1/consumers/%2E/pull (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid ..": """\
sent| POST http://pachinko.invalid/consumers/%2E%2E/pull (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid/api/v1 ..": """\
sent| POST http://pachinko.invalid/api/v1/consumers/%2E%2E/pull (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid q?x#y+z": """\
sent| POST http://pachinko.invalid/consumers/q%3Fx%23y%2Bz/pull (application/json)
sent| {"limit":1}
""",
            "http://pachinko.invalid/api/v1 q?x#y+z": """\
sent| POST http://pachinko.invalid/api/v1/consumers/q%3Fx%23y%2Bz/pull (application/json)
sent| {"limit":1}
""",
        }
    )
    assert request_view(respx2_router.calls) == expected[f"{raw_base} {consumer_id}"]


@pytest.mark.parametrize(
    "overlong_id",
    [
        pytest.param("a" * OVERLONG_ASCII_LEN, id="ascii-70000"),
        pytest.param("é" * OVERLONG_NON_ASCII_LEN, id="non-ascii-exceeds-after-encoding"),
    ],
)
@pytest.mark.parametrize("owns_client", [True, False], ids=["owned", "supplied"])
async def test_pull_overlong_consumer_id_raises_invalid_argument_with_zero_calls(
    respx2_router: respx2.MockRouter,
    overlong_id: str,
    *,
    owns_client: bool,
) -> None:
    """Overlong consumer ids fail before sending with `InvalidArgumentError` on both clients."""
    if owns_client:
        async with PachinkoClient(BASE_URL) as client:
            with pytest.raises(InvalidArgumentError) as exc_info:
                await client.acquire_lease(overlong_id, 1)
    else:
        async with (
            httpx2.AsyncClient(trust_env=False) as supplied,
            PachinkoClient(BASE_URL, http_client=supplied) as client,
        ):
            with pytest.raises(InvalidArgumentError) as exc_info:
                await client.acquire_lease(overlong_id, 1)

    assert isinstance(exc_info.value.__cause__, httpx2.InvalidURL)
    assert respx2_router.calls.call_count == 0


async def test_pull_http_414_raises_protocol_error(respx2_router: respx2.MockRouter) -> None:
    """A service `414 URI Too Long` on `pull` fails closed with `ProtocolError(414)`."""
    respx2_router.post(f"{BASE_URL}/consumers/short-id/pull").respond(
        HTTP_URI_TOO_LONG,
        content=b"URI Too Long",
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.acquire_lease("short-id", 1)

    assert exc_info.value.status_code == HTTP_URI_TOO_LONG
    assert error_view(exc_info.value) == snapshot("""\
raised| ProtocolError: Expected JSON object in HTTP 414 response body.
status_code| 414
body_excerpt| 'URI Too Long'
cause| JSONDecodeError
""")


async def test_pull_http_204_raises_protocol_error(respx2_router: respx2.MockRouter) -> None:
    """An unexpected HTTP `204` on `pull` fails closed with `ProtocolError(204)`."""
    respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").respond(HTTP_NO_CONTENT)

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.acquire_lease("consumer-1", 1)

    assert exc_info.value.status_code == HTTP_NO_CONTENT
    assert error_view(exc_info.value) == snapshot("""\
raised| ProtocolError: Expected JSON object in HTTP 204 response body.
status_code| 204
body_excerpt| None
cause| JSONDecodeError
""")


@pytest.mark.parametrize(
    "content_type",
    [
        "application/json; charset=latin-1",
        "application/json; charset=utf-16",
        "application/json; charset=hex",
    ],
)
async def test_pull_200_with_hostile_charset_decodes_strictly_as_utf8(
    respx2_router: respx2.MockRouter,
    content_type: str,
) -> None:
    """HTTP `200` pull responses decode raw bytes as UTF-8 regardless of `charset` header."""
    raw_json = json.dumps(
        {
            "outcome": "batch",
            "lease_id": VALID_UUIDV7,
            "pocket_key": "café",
            "expires_at": EXPIRES_AT,
            "records": [
                {
                    "record_key": "日本語",
                    "rank": 1,
                    "payload": encode_payload(b"ok"),
                },
            ],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").respond(
        HTTP_OK,
        content=raw_json,
        headers={"Content-Type": content_type},
    )

    async with PachinkoClient(BASE_URL) as client:
        result = await client.acquire_lease("consumer-1", 1)

    assert result == Batch(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="café",
        expires_at=EXPIRES_AT,
        records=(PulledRecord(record_key="日本語", rank=1, payload=b"ok"),),
    )
    assert result == snapshot(
        Batch(
            lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
            consumer_id="consumer-1",
            pocket_key="café",
            expires_at=1700000000000,
            records=(PulledRecord(record_key="日本語", rank=1, payload=b"ok"),),
        )
    )


@pytest.mark.parametrize(
    "bad_body",
    [
        pytest.param(b"", id="empty-200"),
        pytest.param(b"not-json", id="non-json"),
        pytest.param(b"\xff\xfe", id="invalid-utf8"),
        pytest.param(b"[]", id="json-array"),
        pytest.param(b"{}", id="missing-outcome"),
        pytest.param(b'{"outcome": 123}', id="non-str-outcome"),
        pytest.param(b'{"outcome": ""}', id="empty-outcome"),
        pytest.param(b'{"outcome": "nothing_claimed"}', id="t46-unlanded-nothing-claimed"),
        pytest.param(b'{"outcome": "batch_v2"}', id="unknown-outcome"),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": [],
                }
            ).encode("utf-8"),
            id="missing-lease-id",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7.upper(),
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": [],
                }
            ).encode("utf-8"),
            id="uppercase-lease-id",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": f"{VALID_UUIDV7}\n",
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": [],
                }
            ).encode("utf-8"),
            id="newline-lease-id",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "expires_at": EXPIRES_AT,
                    "records": [],
                }
            ).encode("utf-8"),
            id="missing-pocket-key",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": 123,
                    "expires_at": EXPIRES_AT,
                    "records": [],
                }
            ).encode("utf-8"),
            id="non-str-pocket-key",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "records": [],
                }
            ).encode("utf-8"),
            id="missing-expires-at",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": -1,
                    "records": [],
                }
            ).encode("utf-8"),
            id="negative-expires-at",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": True,
                    "records": [],
                }
            ).encode("utf-8"),
            id="bool-expires-at",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                }
            ).encode("utf-8"),
            id="missing-records",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": "not-a-list",
                }
            ).encode("utf-8"),
            id="non-list-records",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": ["not-an-object"],
                }
            ).encode("utf-8"),
            id="non-object-record-item",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": [{"rank": 1, "payload": ""}],
                }
            ).encode("utf-8"),
            id="missing-record-key",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": 123, "rank": 1, "payload": ""}],
                }
            ).encode("utf-8"),
            id="non-str-record-key",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "payload": ""}],
                }
            ).encode("utf-8"),
            id="missing-rank",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "rank": True, "payload": ""}],
                }
            ).encode("utf-8"),
            id="bool-rank",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "rank": MAX_RANK + 1, "payload": ""}],
                }
            ).encode("utf-8"),
            id="rank-overflow",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "rank": MIN_RANK - 1, "payload": ""}],
                }
            ).encode("utf-8"),
            id="rank-underflow",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "rank": 1}],
                }
            ).encode("utf-8"),
            id="missing-payload",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "rank": 1, "payload": "YWJ="}],
                }
            ).encode("utf-8"),
            id="non-canonical-base64",
        ),
        pytest.param(
            json.dumps(
                {
                    "outcome": "batch",
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "p",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "rank": 1, "payload": "not valid!!!"}],
                }
            ).encode("utf-8"),
            id="invalid-base64",
        ),
        pytest.param(
            b'{"outcome": "no_pocket", "extra": NaN}',
            id="json-nan",
        ),
        pytest.param(
            b'{"outcome": "no_pocket", "extra": Infinity}',
            id="json-infinity",
        ),
        pytest.param(
            b'{"outcome": "no_pocket", "extra": -Infinity}',
            id="json-neg-infinity",
        ),
    ],
)
async def test_pull_fails_closed_with_protocol_error_on_malformed_200(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    bad_body: bytes,
) -> None:
    """Malformed, unknown-outcome, or schema-invalid 200 replies raise `ProtocolError`."""
    respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").respond(
        HTTP_OK,
        content=bad_body,
        headers={"Content-Type": "application/json"},
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.acquire_lease("consumer-1", 1)

    assert exc_info.value.status_code == HTTP_OK
    expected = snapshot(
        {
            "empty-200": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| None
cause| JSONDecodeError
""",
            "non-json": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| 'not-json'
cause| JSONDecodeError
""",
            "invalid-utf8": """\
raised| ProtocolError: Expected valid UTF-8 JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '��'
cause| UnicodeDecodeError
""",
            "json-array": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '[]'
cause| None
""",
            "missing-outcome": """\
raised| ProtocolError: Expected string field 'outcome' in HTTP 200 response.
status_code| 200
body_excerpt| '{}'
cause| None
""",
            "non-str-outcome": """\
raised| ProtocolError: Expected string field 'outcome' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": 123}'
cause| None
""",
            "empty-outcome": """\
raised| ProtocolError: Unknown value '' for enum field 'outcome' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": ""}'
cause| ValueError
""",
            "t46-unlanded-nothing-claimed": """\
raised| ProtocolError: Unknown value 'nothing_claimed' for enum field 'outcome' in HTTP 200
...|  response.
status_code| 200
body_excerpt| '{"outcome": "nothing_claimed"}'
cause| ValueError
""",
            "unknown-outcome": """\
raised| ProtocolError: Unknown value 'batch_v2' for enum field 'outcome' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch_v2"}'
cause| ValueError
""",
            "missing-lease-id": """\
raised| ProtocolError: Expected string field 'lease_id' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "pocket_key": "p", "expires_at": 1700000000000, "records":
...|  []}'
cause| None
""",
            "uppercase-lease-id": """\
raised| ProtocolError: lease_id must be a 36-character hyphenated lower-case UUID.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960C90-7C4E-7B2A-9A1B-1234567890AB",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": []}'
cause| InvalidArgumentError
""",
            "newline-lease-id": """\
raised| ProtocolError: lease_id must be a 36-character hyphenated lower-case UUID.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab\\\\n",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": []}'
cause| InvalidArgumentError
""",
            "missing-pocket-key": """\
raised| ProtocolError: Expected string field 'pocket_key' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "expires_at": 1700000000000, "records": []}'
cause| None
""",
            "non-str-pocket-key": """\
raised| ProtocolError: Expected string field 'pocket_key' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": 123, "expires_at": 1700000000000, "records": []}'
cause| None
""",
            "missing-expires-at": """\
raised| ProtocolError: Missing integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "records": []}'
cause| None
""",
            "negative-expires-at": """\
raised| ProtocolError: Expected non-negative integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": -1, "records": []}'
cause| None
""",
            "bool-expires-at": """\
raised| ProtocolError: Expected integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": true, "records": []}'
cause| None
""",
            "missing-records": """\
raised| ProtocolError: Expected array field 'records' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": 1700000000000}'
cause| None
""",
            "non-list-records": """\
raised| ProtocolError: Expected array field 'records' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": "not-a-list"}'
cause| None
""",
            "non-object-record-item": """\
raised| ProtocolError: Expected JSON object at records[0] in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": ["not-an-object"]}'
cause| None
""",
            "missing-record-key": """\
raised| ProtocolError: Expected string field 'record_key' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": [{"rank": 1, "payload": ""}]}'
cause| None
""",
            "non-str-record-key": """\
raised| ProtocolError: Expected string field 'record_key' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": [{"record_key": 123, "rank":
...|  1, "payload": ""}]}'
cause| None
""",
            "missing-rank": """\
raised| ProtocolError: Missing integer field 'rank' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": [{"record_key": "r",
...|  "payload": ""}]}'
cause| None
""",
            "bool-rank": """\
raised| ProtocolError: Expected integer field 'rank' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": [{"record_key": "r", "rank":
...|  true, "payload": ""}]}'
cause| None
""",
            "rank-overflow": """\
raised| ProtocolError: rank is outside signed 64-bit range [-9223372036854775808,
...|  9223372036854775807].
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": [{"record_key": "r", "rank":
...|  9223372036854775808, "payload": ""}]}'
cause| InvalidArgumentError
""",
            "rank-underflow": """\
raised| ProtocolError: rank is outside signed 64-bit range [-9223372036854775808,
...|  9223372036854775807].
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": [{"record_key": "r", "rank":
...|  -9223372036854775809, "payload": ""}]}'
cause| InvalidArgumentError
""",
            "missing-payload": """\
raised| ProtocolError: Expected string field 'payload' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": [{"record_key": "r", "rank":
...|  1}]}'
cause| None
""",
            "non-canonical-base64": """\
raised| ProtocolError: encoded payload is not canonical padded RFC 4648 standard base64.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": [{"record_key": "r", "rank":
...|  1, "payload": "YWJ="}]}'
cause| InvalidArgumentError
""",
            "invalid-base64": """\
raised| ProtocolError: encoded payload is not valid standard base64.
status_code| 200
body_excerpt| '{"outcome": "batch", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab",
...|  "pocket_key": "p", "expires_at": 1700000000000, "records": [{"record_key": "r", "rank":
...|  1, "payload": "not valid!!!"}]}'
cause| InvalidArgumentError
""",
            "json-nan": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"outcome": "no_pocket", "extra": NaN}'
cause| ValueError
""",
            "json-infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"outcome": "no_pocket", "extra": Infinity}'
cause| ValueError
""",
            "json-neg-infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"outcome": "no_pocket", "extra": -Infinity}'
cause| ValueError
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


async def test_pull_408_raises_pull_timeout_with_raw_consumer_id_and_no_retry(
    respx2_router: respx2.MockRouter,
) -> None:
    """`408 request_timeout` on `pull` raises `PullTimeoutError` with raw unencoded consumer id."""
    raw_id = "consumer/1 %"
    route = respx2_router.post(f"{BASE_URL}/consumers/consumer%2F1%20%25/pull").respond(
        HTTPStatus.REQUEST_TIMEOUT,
        json={"error": "request_timeout", "message": "owner timed out"},
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(PullTimeoutError) as exc_info:
            await client.acquire_lease(raw_id, 2)

    assert route.call_count == 1
    assert exc_info.value.status_code == HTTPStatus.REQUEST_TIMEOUT
    assert exc_info.value.code == "request_timeout"
    assert exc_info.value.message == "owner timed out"
    assert exc_info.value.consumer_id == raw_id
    sequence = request_view(respx2_router.calls) + error_view(exc_info.value)
    assert sequence == snapshot("""\
sent| POST http://pachinko.invalid/consumers/consumer%2F1%20%25/pull (application/json)
sent| {"limit":2}
raised| PullTimeoutError: 408 request_timeout: owner timed out
consumer_id| 'consumer/1 %'
status_code| 408
code| 'request_timeout'
message| 'owner timed out'
cause| None
""")


@pytest.mark.parametrize(
    ("status_code", "wire_code", "expected_cls"),
    [
        pytest.param(HTTPStatus.BAD_REQUEST, "bad_request", BadRequestError, id="400"),
        pytest.param(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            "body_too_large",
            BodyTooLargeError,
            id="413-body",
        ),
        pytest.param(HTTPStatus.SERVICE_UNAVAILABLE, "not_ready", NotReadyError, id="503"),
        pytest.param(
            HTTPStatus.CONFLICT,
            "lease_not_active",
            LeaseNotActiveError,
            id="409-uniform",
        ),
    ],
)
async def test_pull_maps_refusals_without_retrying(
    respx2_router: respx2.MockRouter,
    status_code: HTTPStatus,
    wire_code: str,
    expected_cls: type[RefusalError],
) -> None:
    """`pull` maps service refusals uniformly without automatic retries."""
    route = respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").respond(
        status_code,
        json={"error": wire_code, "message": "wire detail"},
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(expected_cls) as exc_info:
            await client.acquire_lease("consumer-1", 1)

    assert route.call_count == 1
    assert exc_info.value.status_code == status_code
    assert exc_info.value.code == wire_code
    assert exc_info.value.message == "wire detail"
    expected = snapshot(
        {
            "bad_request": """\
raised| BadRequestError: 400 bad_request: wire detail
status_code| 400
code| 'bad_request'
message| 'wire detail'
cause| None
""",
            "body_too_large": """\
raised| BodyTooLargeError: 413 body_too_large: wire detail
status_code| 413
code| 'body_too_large'
message| 'wire detail'
cause| None
""",
            "not_ready": """\
raised| NotReadyError: 503 not_ready: wire detail
status_code| 503
code| 'not_ready'
message| 'wire detail'
cause| None
""",
            "lease_not_active": """\
raised| LeaseNotActiveError: 409 lease_not_active: wire detail
status_code| 409
code| 'lease_not_active'
message| 'wire detail'
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[wire_code]


@pytest.mark.parametrize(
    ("wire_exc", "expected_cls"),
    [
        pytest.param(httpx2.ConnectError("refused"), TransportError, id="connect-error"),
        pytest.param(httpx2.ReadError("disconnected"), TransportError, id="read-error"),
        pytest.param(httpx2.ReadTimeout("timed out"), TransportTimeoutError, id="read-timeout"),
    ],
)
async def test_pull_maps_transport_errors_without_retrying(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    wire_exc: Exception,
    expected_cls: type[TransportError],
) -> None:
    """`pull` maps `httpx2` transport failures without retrying."""
    route = respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").mock(
        side_effect=wire_exc,
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(expected_cls) as exc_info:
            await client.acquire_lease("consumer-1", 1)

    assert route.call_count == 1
    assert exc_info.value.__cause__ is wire_exc
    expected = snapshot(
        {
            "connect-error": """\
raised| TransportError: HTTP transport error during POST /consumers/consumer-1/pull: refused
cause| ConnectError
""",
            "read-error": """\
raised| TransportError: HTTP transport error during POST /consumers/consumer-1/pull:
...|  disconnected
cause| ReadError
""",
            "read-timeout": """\
raised| TransportTimeoutError: HTTP transport timeout during POST /consumers/consumer-1/pull:
...|  timed out
cause| ReadTimeout
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize(
    ("pull_response", "expected_error"),
    [
        pytest.param(
            httpx2.Response(
                HTTPStatus.REQUEST_TIMEOUT,
                json={"error": "request_timeout", "message": "busy"},
            ),
            PullTimeoutError,
            id="408-pull-timeout",
        ),
        pytest.param(
            httpx2.ReadTimeout("read timed out"),
            TransportTimeoutError,
            id="read-timeout",
        ),
        pytest.param(
            httpx2.ReadError("connection reset"),
            TransportError,
            id="non-timeout-disconnect",
        ),
        pytest.param(
            httpx2.Response(HTTP_BAD_GATEWAY, content=b"Bad Gateway"),
            ProtocolError,
            id="proxy-502",
        ),
        pytest.param(
            httpx2.Response(HTTP_OK, content=b'{"outcome": "batch", "records": []}'),
            ProtocolError,
            id="malformed-200-batch",
        ),
    ],
)
async def test_lost_batch_recovery_via_get_lease_after_ambiguous_pull_failure(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    pull_response: httpx2.Response | Exception,
    expected_error: type[Exception],
) -> None:
    """After 408, timeout, disconnect, 502, or bad 200, pull runs once and get_lease recovers."""
    pull_route = respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").mock(
        side_effect=[pull_response],
    )
    lease_route = respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(
        HTTP_OK,
        json=_sample_lease_payload(),
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(expected_error) as exc_info:
            await client.acquire_lease("consumer-1", 2)
        recovered = await client.get_lease("consumer-1")

    assert pull_route.call_count == 1
    assert lease_route.call_count == 1
    assert recovered == _sample_expected_lease()
    pull_call, lease_call = respx2_router.calls
    expected = snapshot(
        {
            "408-pull-timeout": """\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":2}
raised| PullTimeoutError: 408 request_timeout: busy
consumer_id| 'consumer-1'
status_code| 408
code| 'request_timeout'
message| 'busy'
cause| None
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
""",
            "read-timeout": """\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":2}
raised| TransportTimeoutError: HTTP transport timeout during POST /consumers/consumer-1/pull:
...|  read timed out
cause| ReadTimeout
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
""",
            "non-timeout-disconnect": """\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":2}
raised| TransportError: HTTP transport error during POST /consumers/consumer-1/pull: connection
...|  reset
cause| ReadError
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
""",
            "proxy-502": """\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":2}
raised| ProtocolError: Expected JSON object in HTTP 502 response body.
status_code| 502
body_excerpt| 'Bad Gateway'
cause| JSONDecodeError
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
""",
            "malformed-200-batch": """\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":2}
raised| ProtocolError: Expected string field 'lease_id' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome": "batch", "records": []}'
cause| None
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
""",
        }
    )
    sequence = request_view([pull_call]) + error_view(exc_info.value) + request_view([lease_call])
    assert sequence == expected[case_name(request)]
    assert recovered == snapshot(
        Lease(
            lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
            consumer_id="consumer-1",
            pocket_key="orders",
            expires_at=1700000000000,
            records=(
                HeldRecord(record_key="rec-1", rank=7, payload=b"\x00\xff", mark=Mark.UNSETTLED),
            ),
        )
    )


@pytest.mark.parametrize("owns_client", [True, False], ids=["owned", "supplied"])
async def test_lost_batch_recovery_via_get_lease_after_inflight_client_close(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    *,
    owns_client: bool,
) -> None:
    """In-flight client close raises `ClientClosedError`, sends once, and fresh client recovers."""
    started = anyio.Event()
    closed = anyio.Event()
    wire_exc = httpx2.ReadError("connection closed in flight")

    async def _fail_after_close(_request: httpx2.Request) -> httpx2.Response:
        started.set()
        await closed.wait()
        raise wire_exc

    pull_route = respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").mock(
        side_effect=_fail_after_close,
    )
    lease_route = respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(
        HTTP_OK,
        json=_sample_lease_payload(),
    )

    async with anyio.create_task_group() as tg:
        if owns_client:
            owned_client = PachinkoClient(BASE_URL)

            async def _close_owned() -> None:
                await started.wait()
                await owned_client.__aexit__(None, None, None)
                closed.set()

            tg.start_soon(_close_owned)
            async with owned_client:
                with pytest.raises(ClientClosedError) as exc_info:
                    await owned_client.acquire_lease("consumer-1", 2)
        else:
            supplied = httpx2.AsyncClient(trust_env=False)

            async def _close_supplied() -> None:
                await started.wait()
                await supplied.aclose()
                closed.set()

            tg.start_soon(_close_supplied)
            async with PachinkoClient(BASE_URL, http_client=supplied) as client:
                with pytest.raises(ClientClosedError) as exc_info:
                    await client.acquire_lease("consumer-1", 2)

    assert exc_info.value.__cause__ is wire_exc
    assert pull_route.call_count == 1

    async with PachinkoClient(BASE_URL) as working_client:
        recovered = await working_client.get_lease("consumer-1")

    assert lease_route.call_count == 1
    assert recovered == _sample_expected_lease()
    pull_call, lease_call = respx2_router.calls
    expected = snapshot(
        {
            "owned": """\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":2}
raised| ClientClosedError: PachinkoClient transport has been closed.
cause| ReadError
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
""",
            "supplied": """\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":2}
raised| ClientClosedError: Supplied httpx2.AsyncClient has been closed.
cause| ReadError
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
""",
        }
    )
    sequence = request_view([pull_call]) + error_view(exc_info.value) + request_view([lease_call])
    assert sequence == expected[case_name(request)]
    assert recovered == snapshot(
        Lease(
            lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
            consumer_id="consumer-1",
            pocket_key="orders",
            expires_at=1700000000000,
            records=(
                HeldRecord(record_key="rec-1", rank=7, payload=b"\x00\xff", mark=Mark.UNSETTLED),
            ),
        )
    )


async def test_lost_batch_secondary_recovery_via_limit_zero_returns_empty_batch_with_lease_id(
    respx2_router: respx2.MockRouter,
) -> None:
    """`acquire_lease(consumer_id, 0)` returns an empty `Batch` carrying `lease_id`."""
    route = respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").respond(
        HTTP_OK,
        json={
            "outcome": "batch",
            "lease_id": VALID_UUIDV7,
            "pocket_key": "orders",
            "expires_at": EXPIRES_AT,
            "records": [],
        },
    )

    async with PachinkoClient(BASE_URL) as client:
        result = await client.acquire_lease("consumer-1", 0)

    assert route.call_count == 1
    _assert_pull_body(route.calls[0].request, 0)
    assert result == Batch(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(),
    )
    assert request_view(respx2_router.calls) == snapshot("""\
sent| POST http://pachinko.invalid/consumers/consumer-1/pull (application/json)
sent| {"limit":0}
""")
    assert result == snapshot(
        Batch(
            lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
            consumer_id="consumer-1",
            pocket_key="orders",
            expires_at=1700000000000,
            records=(),
        )
    )


async def test_acquire_lease_sets_consumer_id_and_preserves_wire_contract(
    respx2_router: respx2.MockRouter,
) -> None:
    """`acquire_lease` hits `POST /consumers/{id}/pull` and populates `consumer_id`."""
    route = respx2_router.post(f"{BASE_URL}/consumers/worker%2Falpha/pull").respond(
        HTTP_OK,
        json={
            "outcome": "batch",
            "lease_id": VALID_UUIDV7,
            "pocket_key": "orders",
            "expires_at": EXPIRES_AT,
            "records": [
                {
                    "record_key": "rec-1",
                    "rank": 7,
                    "payload": encode_payload(b"ok"),
                },
            ],
        },
    )

    async with PachinkoClient(BASE_URL) as client:
        result = await client.acquire_lease("worker/alpha", limit=5)

    assert isinstance(result, Batch)
    assert result.lease_id == LeaseId(VALID_UUIDV7)
    assert result.consumer_id == "worker/alpha"
    assert result.pocket_key == "orders"
    assert result.expires_at == EXPIRES_AT
    assert result.records == (PulledRecord(record_key="rec-1", rank=7, payload=b"ok"),)
    assert result.release_result is None
    assert route.call_count == 1
    _assert_pull_body(route.calls[0].request, 5)
    assert route.calls[0].request.url.raw_path == b"/consumers/worker%2Falpha/pull"
    assert result == Batch(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="worker/alpha",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(PulledRecord(record_key="rec-1", rank=7, payload=b"ok"),),
    )
    assert result == snapshot(
        Batch(
            lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
            consumer_id="worker/alpha",
            pocket_key="orders",
            expires_at=1700000000000,
            records=(PulledRecord(record_key="rec-1", rank=7, payload=b"ok"),),
        )
    )
