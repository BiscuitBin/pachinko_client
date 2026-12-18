# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for lease types and `PachinkoClient.get_lease`."""

import inspect
import json
from dataclasses import FrozenInstanceError
from enum import StrEnum
from http import HTTPStatus
from typing import cast

import httpx2
import pytest
import respx2
from inline_snapshot import snapshot

from pachinko_client import (
    BadRequestError,
    ClientClosedError,
    HeldRecord,
    InvalidArgumentError,
    Lease,
    LeaseId,
    Mark,
    NotReadyError,
    PachinkoClient,
    ProtocolError,
    PullTimeoutError,
    RefusalError,
    RequestTimeoutError,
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
OVERLONG_ASCII_LEN = 70_000
OVERLONG_NON_ASCII_LEN = 12_000
HTTP_OK = 200
HTTP_NO_CONTENT = 204
HTTP_URI_TOO_LONG = 414


def test_lease_types_and_mark_enum_are_frozen_slotted_and_exact() -> None:
    """`Mark`, `HeldRecord`, and `Lease` obey decision 0018 Section 5."""
    assert issubclass(Mark, StrEnum)
    assert [(member.name, member.value) for member in Mark] == [
        ("UNSETTLED", "unsettled"),
        ("ACKED", "acked"),
        ("NACKED", "nacked"),
    ]
    held = HeldRecord(
        record_key="rec-1",
        rank=-10,
        payload=b"payload",
        mark=Mark.UNSETTLED,
    )
    lease = Lease(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(held,),
    )

    assert lease == Lease(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(
            HeldRecord(
                record_key="rec-1",
                rank=-10,
                payload=b"payload",
                mark=Mark.UNSETTLED,
            ),
        ),
    )
    assert lease.consumer_id == "consumer-1"
    assert lease.release_result is None
    assert Lease.__hash__ is None
    lease_obj: object = lease
    with pytest.raises(TypeError, match="unhashable"):
        hash(lease_obj)
    assert not hasattr(held, "__dict__")
    assert not hasattr(lease, "__dict__")

    def _mutate(obj: object, field: str, value: object) -> None:
        setattr(obj, field, value)

    with pytest.raises(FrozenInstanceError):
        _mutate(lease, "pocket_key", "other")
    with pytest.raises(FrozenInstanceError):
        _mutate(held, "mark", Mark.ACKED)


def test_get_lease_signature_and_docstring() -> None:
    """`get_lease(self, consumer_id: str)` documents that reading does not extend the lease."""
    sig = inspect.signature(PachinkoClient.get_lease)
    assert list(sig.parameters) == ["self", "consumer_id"]
    doc = PachinkoClient.get_lease.__doc__
    assert doc is not None
    assert "does not extend" in doc
    assert "expires_at" in doc


@pytest.mark.parametrize(
    ("lease_id_raw", "pocket_key", "record_key"),
    [
        pytest.param(VALID_UUIDV7, "orders", "rec-1", id="uuidv7-normal"),
        pytest.param(VALID_UUIDV4, "", "", id="uuidv4-empty-keys-allowed-on-decode"),
    ],
)
async def test_get_lease_decodes_all_marks_and_sends_no_body(
    respx2_router: respx2.MockRouter,
    lease_id_raw: str,
    pocket_key: str,
    record_key: str,
) -> None:
    """`get_lease` returns whole `Lease` with all three marks and sends GET with no body."""
    route = respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(
        HTTP_OK,
        json={
            "lease_id": lease_id_raw,
            "pocket_key": pocket_key,
            "expires_at": EXPIRES_AT,
            "extra_top": "ignored",
            "records": [
                {
                    "record_key": record_key,
                    "rank": MIN_RANK,
                    "payload": encode_payload(b"\x00\xff"),
                    "mark": "unsettled",
                    "extra_rec": 1,
                },
                {
                    "record_key": "rec-acked",
                    "rank": 0,
                    "payload": "",
                    "mark": "acked",
                },
                {
                    "record_key": "rec-nacked",
                    "rank": MAX_RANK,
                    "payload": encode_payload(b"dead-letter-candidate"),
                    "mark": "nacked",
                },
            ],
        },
    )

    async with PachinkoClient(BASE_URL) as client:
        lease = await client.get_lease("consumer-1")

    assert lease == Lease(
        lease_id=LeaseId(lease_id_raw),
        consumer_id="consumer-1",
        pocket_key=pocket_key,
        expires_at=EXPIRES_AT,
        records=(
            HeldRecord(
                record_key=record_key,
                rank=MIN_RANK,
                payload=b"\x00\xff",
                mark=Mark.UNSETTLED,
            ),
            HeldRecord(
                record_key="rec-acked",
                rank=0,
                payload=b"",
                mark=Mark.ACKED,
            ),
            HeldRecord(
                record_key="rec-nacked",
                rank=MAX_RANK,
                payload=b"dead-letter-candidate",
                mark=Mark.NACKED,
            ),
        ),
    )
    assert route.call_count == 1
    assert route.calls[0].request.method == "GET"
    assert route.calls[0].request.content == b""
    expected = snapshot(
        {
            "01960c90-7c4e-7b2a-9a1b-1234567890ab": Lease(
                lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
                consumer_id="consumer-1",
                pocket_key="orders",
                expires_at=1700000000000,
                records=(
                    HeldRecord(
                        record_key="rec-1",
                        rank=-9223372036854775808,
                        payload=b"\x00\xff",
                        mark=Mark.UNSETTLED,
                    ),
                    HeldRecord(record_key="rec-acked", rank=0, payload=b"", mark=Mark.ACKED),
                    HeldRecord(
                        record_key="rec-nacked",
                        rank=9223372036854775807,
                        payload=b"dead-letter-candidate",
                        mark=Mark.NACKED,
                    ),
                ),
            ),
            "550e8400-e29b-41d4-a716-446655440000": Lease(
                lease_id=LeaseId(value="550e8400-e29b-41d4-a716-446655440000"),
                consumer_id="consumer-1",
                pocket_key="",
                expires_at=1700000000000,
                records=(
                    HeldRecord(
                        record_key="",
                        rank=-9223372036854775808,
                        payload=b"\x00\xff",
                        mark=Mark.UNSETTLED,
                    ),
                    HeldRecord(record_key="rec-acked", rank=0, payload=b"", mark=Mark.ACKED),
                    HeldRecord(
                        record_key="rec-nacked",
                        rank=9223372036854775807,
                        payload=b"dead-letter-candidate",
                        mark=Mark.NACKED,
                    ),
                ),
            ),
        }
    )
    assert lease == expected[lease_id_raw]
    assert request_view(respx2_router.calls) == snapshot(
        "sent| GET http://pachinko.invalid/consumers/consumer-1/lease\n"
    )


async def test_get_lease_sets_consumer_id_and_preserves_wire_contract(
    respx2_router: respx2.MockRouter,
) -> None:
    """`get_lease` binds `consumer_id` and `release_result=None` on the returned live `Lease`."""
    route = respx2_router.get(f"{BASE_URL}/consumers/worker-alpha/lease").respond(
        HTTP_OK,
        json={
            "lease_id": VALID_UUIDV7,
            "pocket_key": "orders",
            "expires_at": EXPIRES_AT,
            "records": [
                {
                    "record_key": "rec-1",
                    "rank": 1,
                    "payload": encode_payload(b"hello"),
                    "mark": "unsettled",
                },
            ],
        },
    )

    async with PachinkoClient(BASE_URL) as client:
        lease = await client.get_lease("worker-alpha")

    assert route.call_count == 1
    assert route.calls[0].request.method == "GET"
    assert route.calls[0].request.content == b""
    assert isinstance(lease, Lease)
    assert lease.consumer_id == "worker-alpha"
    assert lease.release_result is None
    assert lease.lease_id == LeaseId(VALID_UUIDV7)
    assert lease.pocket_key == "orders"
    assert lease.expires_at == EXPIRES_AT
    assert lease.records == (
        HeldRecord(record_key="rec-1", rank=1, payload=b"hello", mark=Mark.UNSETTLED),
    )


async def test_get_lease_allows_empty_records_list(respx2_router: respx2.MockRouter) -> None:
    """`get_lease` decodes an active lease holding zero records."""
    respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(
        HTTP_OK,
        json={
            "lease_id": VALID_UUIDV7,
            "pocket_key": "orders",
            "expires_at": EXPIRES_AT,
            "records": [],
        },
    )

    async with PachinkoClient(BASE_URL) as client:
        lease = await client.get_lease("consumer-1")

    assert lease == Lease(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(),
    )
    assert lease == snapshot(
        Lease(
            lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
            consumer_id="consumer-1",
            pocket_key="orders",
            expires_at=1700000000000,
            records=(),
        )
    )


async def test_get_lease_204_empty_body_returns_none(respx2_router: respx2.MockRouter) -> None:
    """HTTP `204` with an empty body returns `None` as data."""
    route = respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(HTTP_NO_CONTENT)

    async with PachinkoClient(BASE_URL) as client:
        lease = await client.get_lease("consumer-1")

    assert lease is None
    assert route.call_count == 1
    assert request_view(respx2_router.calls) == snapshot(
        "sent| GET http://pachinko.invalid/consumers/consumer-1/lease\n"
    )


@pytest.mark.parametrize(
    "content_type",
    [
        "application/json; charset=latin-1",
        "application/json; charset=utf-16",
        "application/json; charset=hex",
    ],
)
async def test_get_lease_200_with_hostile_charset_decodes_strictly_as_utf8(
    respx2_router: respx2.MockRouter,
    content_type: str,
) -> None:
    """HTTP `200` lease responses decode raw bytes as UTF-8 regardless of `charset` header."""
    raw_json = json.dumps(
        {
            "lease_id": VALID_UUIDV7,
            "pocket_key": "café",
            "expires_at": EXPIRES_AT,
            "records": [
                {
                    "record_key": "日本語",
                    "rank": 1,
                    "payload": encode_payload(b"ok"),
                    "mark": "acked",
                },
            ],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(
        HTTP_OK,
        content=raw_json,
        headers={"Content-Type": content_type},
    )

    async with PachinkoClient(BASE_URL) as client:
        lease = await client.get_lease("consumer-1")

    assert lease == Lease(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="café",
        expires_at=EXPIRES_AT,
        records=(HeldRecord(record_key="日本語", rank=1, payload=b"ok", mark=Mark.ACKED),),
    )
    assert lease == snapshot(
        Lease(
            lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
            consumer_id="consumer-1",
            pocket_key="café",
            expires_at=1700000000000,
            records=(HeldRecord(record_key="日本語", rank=1, payload=b"ok", mark=Mark.ACKED),),
        )
    )


async def test_get_lease_lifecycle_check_precedes_argument_validation(
    respx2_router: respx2.MockRouter,
) -> None:
    """Unentered, exited, and closed-supplied clients raise `ClientClosedError` on bad inputs."""
    errors: list[ClientClosedError] = []
    unentered = PachinkoClient(BASE_URL)
    with pytest.raises(ClientClosedError) as exc_info:
        await unentered.get_lease("")
    errors.append(exc_info.value)
    with pytest.raises(ClientClosedError) as exc_info:
        await unentered.get_lease("\ud800")
    errors.append(exc_info.value)

    closed_owned = PachinkoClient(BASE_URL)
    async with closed_owned:
        pass
    with pytest.raises(ClientClosedError) as exc_info:
        await closed_owned.get_lease("")
    errors.append(exc_info.value)

    supplied = httpx2.AsyncClient(trust_env=False)
    async with PachinkoClient(BASE_URL, http_client=supplied) as client:
        await supplied.aclose()
        with pytest.raises(ClientClosedError) as exc_info:
            await client.get_lease("")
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
    "bad_consumer_id",
    [
        pytest.param("", id="empty"),
        pytest.param("\ud800", id="lone-surrogate"),
        pytest.param(123, id="int"),
        pytest.param(None, id="none"),
    ],
)
async def test_get_lease_rejects_invalid_consumer_id_before_sending(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    bad_consumer_id: object,
) -> None:
    """Invalid `consumer_id` raises `InvalidArgumentError` with zero requests sent."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await client.get_lease(cast("str", bad_consumer_id))

    assert respx2_router.calls.call_count == 0
    expected = snapshot(
        {
            "empty": """\
raised| InvalidArgumentError: consumer_id must not be empty.
cause| None
""",
            "lone-surrogate": """\
raised| InvalidArgumentError: consumer_id must be valid UTF-8 without lone surrogates.
cause| UnicodeEncodeError
""",
            "int": """\
raised| InvalidArgumentError: consumer_id must be a str.
cause| None
""",
            "none": """\
raised| InvalidArgumentError: consumer_id must be a str.
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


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
async def test_get_lease_encodes_consumer_id_path_segment_verbatim(
    respx2_router: respx2.MockRouter,
    base_spec: tuple[str, bytes],
    segment_spec: tuple[str, bytes],
    *,
    owns_client: bool,
) -> None:
    """`get_lease` percent-encodes `consumer_id` onto the exact wire `raw_path`."""
    raw_base, prefix_bytes = base_spec
    consumer_id, encoded_segment = segment_spec
    expected_raw_path = prefix_bytes + b"/consumers/" + encoded_segment + b"/lease"
    route = respx2_router.route(method="GET", host="pachinko.invalid").respond(HTTP_NO_CONTENT)

    if owns_client:
        async with PachinkoClient(raw_base) as client:
            assert await client.get_lease(consumer_id) is None
    else:
        async with (
            httpx2.AsyncClient(trust_env=False) as supplied,
            PachinkoClient(raw_base, http_client=supplied) as client,
        ):
            assert await client.get_lease(consumer_id) is None

    assert route.call_count == 1
    assert route.calls[0].request.url.raw_path == expected_raw_path
    # Both clients must send the same request, so they share one entry.
    expected = snapshot(
        {
            "http://pachinko.invalid a/b": """\
get_lease('a/b')
sent| GET http://pachinko.invalid/consumers/a%2Fb/lease
""",
            "http://pachinko.invalid/api/v1 a/b": """\
get_lease('a/b')
sent| GET http://pachinko.invalid/api/v1/consumers/a%2Fb/lease
""",
            "http://pachinko.invalid 100%done": """\
get_lease('100%done')
sent| GET http://pachinko.invalid/consumers/100%25done/lease
""",
            "http://pachinko.invalid/api/v1 100%done": """\
get_lease('100%done')
sent| GET http://pachinko.invalid/api/v1/consumers/100%25done/lease
""",
            "http://pachinko.invalid a b": """\
get_lease('a b')
sent| GET http://pachinko.invalid/consumers/a%20b/lease
""",
            "http://pachinko.invalid/api/v1 a b": """\
get_lease('a b')
sent| GET http://pachinko.invalid/api/v1/consumers/a%20b/lease
""",
            "http://pachinko.invalid é/日本語": """\
get_lease('é/日本語')
sent| GET http://pachinko.invalid/consumers/%C3%A9%2F%E6%97%A5%E6%9C%AC%E8%AA%9E/lease
""",
            "http://pachinko.invalid/api/v1 é/日本語": """\
get_lease('é/日本語')
sent| GET http://pachinko.invalid/api/v1/consumers/%C3%A9%2F%E6%97%A5%E6%9C%AC%E8%AA%9E/lease
""",
            "http://pachinko.invalid .": """\
get_lease('.')
sent| GET http://pachinko.invalid/consumers/%2E/lease
""",
            "http://pachinko.invalid/api/v1 .": """\
get_lease('.')
sent| GET http://pachinko.invalid/api/v1/consumers/%2E/lease
""",
            "http://pachinko.invalid ..": """\
get_lease('..')
sent| GET http://pachinko.invalid/consumers/%2E%2E/lease
""",
            "http://pachinko.invalid/api/v1 ..": """\
get_lease('..')
sent| GET http://pachinko.invalid/api/v1/consumers/%2E%2E/lease
""",
            "http://pachinko.invalid q?x#y+z": """\
get_lease('q?x#y+z')
sent| GET http://pachinko.invalid/consumers/q%3Fx%23y%2Bz/lease
""",
            "http://pachinko.invalid/api/v1 q?x#y+z": """\
get_lease('q?x#y+z')
sent| GET http://pachinko.invalid/api/v1/consumers/q%3Fx%23y%2Bz/lease
""",
        }
    )
    view = f"get_lease({consumer_id!r})\n" + request_view(respx2_router.calls)
    assert view == expected[f"{raw_base} {consumer_id}"]


@pytest.mark.parametrize(
    "overlong_id",
    [
        pytest.param("a" * OVERLONG_ASCII_LEN, id="ascii-70000"),
        pytest.param("é" * OVERLONG_NON_ASCII_LEN, id="non-ascii-exceeds-after-encoding"),
    ],
)
@pytest.mark.parametrize("owns_client", [True, False], ids=["owned", "supplied"])
async def test_get_lease_overlong_consumer_id_raises_invalid_argument_with_zero_calls(
    respx2_router: respx2.MockRouter,
    overlong_id: str,
    *,
    owns_client: bool,
) -> None:
    """Overlong consumer ids fail before sending with `InvalidArgumentError` on both clients."""
    if owns_client:
        async with PachinkoClient(BASE_URL) as client:
            with pytest.raises(InvalidArgumentError) as exc_info:
                await client.get_lease(overlong_id)
    else:
        async with (
            httpx2.AsyncClient(trust_env=False) as supplied,
            PachinkoClient(BASE_URL, http_client=supplied) as client,
        ):
            with pytest.raises(InvalidArgumentError) as exc_info:
                await client.get_lease(overlong_id)

    assert isinstance(exc_info.value.__cause__, httpx2.InvalidURL)
    assert respx2_router.calls.call_count == 0


async def test_get_lease_http_414_raises_protocol_error(respx2_router: respx2.MockRouter) -> None:
    """A service `414 URI Too Long` on `get_lease` fails closed with `ProtocolError(414)`."""
    respx2_router.get(f"{BASE_URL}/consumers/short-id/lease").respond(
        HTTP_URI_TOO_LONG,
        content=b"URI Too Long",
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.get_lease("short-id")

    assert exc_info.value.status_code == HTTP_URI_TOO_LONG
    assert error_view(exc_info.value) == snapshot("""\
raised| ProtocolError: Expected JSON object in HTTP 414 response body.
status_code| 414
body_excerpt| 'URI Too Long'
cause| JSONDecodeError
""")


@pytest.mark.parametrize(
    ("content", "content_type"),
    [
        pytest.param(b"unexpected", "text/plain", id="plain-body"),
        pytest.param(b"{}", "application/json", id="json-body"),
        pytest.param(b"bad", "text/plain; charset=hex", id="hostile-charset-hex"),
        pytest.param(b"x", "text/plain; charset=utf-16", id="hostile-charset-utf16"),
    ],
)
async def test_get_lease_204_with_body_fails_closed_with_protocol_error(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    content: bytes,
    content_type: str,
) -> None:
    """HTTP `204` carrying any non-empty body raises `ProtocolError(204)`."""
    respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(
        HTTP_NO_CONTENT,
        content=content,
        headers={"Content-Type": content_type},
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.get_lease("consumer-1")

    assert exc_info.value.status_code == HTTP_NO_CONTENT
    assert exc_info.value.body_excerpt is not None
    expected = snapshot(
        {
            "plain-body": """\
raised| ProtocolError: Expected empty body on HTTP 204 from GET /consumers/{consumer_id}/lease.
status_code| 204
body_excerpt| 'unexpected'
cause| None
""",
            "json-body": """\
raised| ProtocolError: Expected empty body on HTTP 204 from GET /consumers/{consumer_id}/lease.
status_code| 204
body_excerpt| '{}'
cause| None
""",
            "hostile-charset-hex": """\
raised| ProtocolError: Expected empty body on HTTP 204 from GET /consumers/{consumer_id}/lease.
status_code| 204
body_excerpt| 'bad'
cause| None
""",
            "hostile-charset-utf16": """\
raised| ProtocolError: Expected empty body on HTTP 204 from GET /consumers/{consumer_id}/lease.
status_code| 204
body_excerpt| 'x'
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize(
    "bad_body",
    [
        pytest.param(b"", id="empty-200"),
        pytest.param(b"not-json", id="non-json"),
        pytest.param(b"\xff\xfe", id="invalid-utf8"),
        pytest.param(b"[]", id="json-array"),
        pytest.param(
            json.dumps(
                {
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [],
                }
            ).encode("utf-8"),
            id="missing-lease-id",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7.upper(),
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [],
                }
            ).encode("utf-8"),
            id="uppercase-lease-id",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": f"{VALID_UUIDV7}\n",
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [],
                }
            ).encode("utf-8"),
            id="newline-lease-id",
        ),
        pytest.param(
            json.dumps(
                {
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
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": 99,
                    "expires_at": EXPIRES_AT,
                    "records": [],
                }
            ).encode("utf-8"),
            id="non-str-pocket-key",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "records": [],
                }
            ).encode("utf-8"),
            id="missing-expires-at",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": -1,
                    "records": [],
                }
            ).encode("utf-8"),
            id="negative-expires-at",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": False,
                    "records": [],
                }
            ).encode("utf-8"),
            id="bool-expires-at",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                }
            ).encode("utf-8"),
            id="missing-records",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": "not-a-list",
                }
            ).encode("utf-8"),
            id="non-list-records",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": ["not-an-object"],
                }
            ).encode("utf-8"),
            id="non-object-record-item",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [{"rank": 1, "payload": "", "mark": "unsettled"}],
                }
            ).encode("utf-8"),
            id="missing-record-key",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [
                        {"record_key": 123, "rank": 1, "payload": "", "mark": "unsettled"},
                    ],
                }
            ).encode("utf-8"),
            id="non-str-record-key",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "rank": 1, "payload": "", "mark": "queued"}],
                }
            ).encode("utf-8"),
            id="unknown-mark-queued",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "rank": 1, "payload": "", "mark": "held"}],
                }
            ).encode("utf-8"),
            id="unknown-mark-held",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "rank": 1, "payload": ""}],
                }
            ).encode("utf-8"),
            id="missing-mark",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "rank": 1, "payload": "", "mark": 1}],
                }
            ).encode("utf-8"),
            id="non-str-mark",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "payload": "", "mark": "acked"}],
                }
            ).encode("utf-8"),
            id="missing-rank",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [
                        {"record_key": "r", "rank": True, "payload": "", "mark": "acked"},
                    ],
                }
            ).encode("utf-8"),
            id="bool-rank",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [
                        {"record_key": "r", "rank": MAX_RANK + 1, "payload": "", "mark": "acked"},
                    ],
                }
            ).encode("utf-8"),
            id="rank-overflow",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [{"record_key": "r", "rank": 1, "mark": "acked"}],
                }
            ).encode("utf-8"),
            id="missing-payload",
        ),
        pytest.param(
            json.dumps(
                {
                    "lease_id": VALID_UUIDV7,
                    "pocket_key": "orders",
                    "expires_at": EXPIRES_AT,
                    "records": [
                        {"record_key": "r", "rank": 1, "payload": "YWJ=", "mark": "acked"},
                    ],
                }
            ).encode("utf-8"),
            id="non-canonical-base64",
        ),
        pytest.param(
            (
                '{"lease_id": "' + VALID_UUIDV7 + '", "pocket_key": "orders", '
                '"expires_at": 1, "records": [], "extra": NaN}'
            ).encode("utf-8"),
            id="json-nan",
        ),
        pytest.param(
            (
                '{"lease_id": "' + VALID_UUIDV7 + '", "pocket_key": "orders", '
                '"expires_at": 1, "records": [], "extra": Infinity}'
            ).encode("utf-8"),
            id="json-infinity",
        ),
        pytest.param(
            (
                '{"lease_id": "' + VALID_UUIDV7 + '", "pocket_key": "orders", '
                '"expires_at": 1, "records": [], "extra": -Infinity}'
            ).encode("utf-8"),
            id="json-neg-infinity",
        ),
    ],
)
async def test_get_lease_fails_closed_with_protocol_error_on_malformed_200(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    bad_body: bytes,
) -> None:
    """Malformed, missing-field, bad-mark, or non-standard JSON 200 replies fail closed."""
    respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(
        HTTP_OK,
        content=bad_body,
        headers={"Content-Type": "application/json"},
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.get_lease("consumer-1")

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
            "missing-lease-id": """\
raised| ProtocolError: Expected string field 'lease_id' in HTTP 200 response.
status_code| 200
body_excerpt| '{"pocket_key": "orders", "expires_at": 1700000000000, "records": []}'
cause| None
""",
            "uppercase-lease-id": """\
raised| ProtocolError: lease_id must be a 36-character hyphenated lower-case UUID.
status_code| 200
body_excerpt| '{"lease_id": "01960C90-7C4E-7B2A-9A1B-1234567890AB", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": []}'
cause| InvalidArgumentError
""",
            "newline-lease-id": """\
raised| ProtocolError: lease_id must be a 36-character hyphenated lower-case UUID.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab\\\\n", "pocket_key":
...|  "orders", "expires_at": 1700000000000, "records": []}'
cause| InvalidArgumentError
""",
            "missing-pocket-key": """\
raised| ProtocolError: Expected string field 'pocket_key' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "expires_at":
...|  1700000000000, "records": []}'
cause| None
""",
            "non-str-pocket-key": """\
raised| ProtocolError: Expected string field 'pocket_key' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": 99,
...|  "expires_at": 1700000000000, "records": []}'
cause| None
""",
            "missing-expires-at": """\
raised| ProtocolError: Missing integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "records": []}'
cause| None
""",
            "negative-expires-at": """\
raised| ProtocolError: Expected non-negative integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": -1, "records": []}'
cause| None
""",
            "bool-expires-at": """\
raised| ProtocolError: Expected integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": false, "records": []}'
cause| None
""",
            "missing-records": """\
raised| ProtocolError: Expected array field 'records' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000}'
cause| None
""",
            "non-list-records": """\
raised| ProtocolError: Expected array field 'records' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": "not-a-list"}'
cause| None
""",
            "non-object-record-item": """\
raised| ProtocolError: Expected JSON object at records[0] in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": ["not-an-object"]}'
cause| None
""",
            "missing-record-key": """\
raised| ProtocolError: Expected string field 'record_key' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": [{"rank": 1, "payload": "", "mark":
...|  "unsettled"}]}'
cause| None
""",
            "non-str-record-key": """\
raised| ProtocolError: Expected string field 'record_key' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": [{"record_key": 123, "rank": 1, "payload": "",
...|  "mark": "unsettled"}]}'
cause| None
""",
            "unknown-mark-queued": """\
raised| ProtocolError: Unknown value 'queued' for enum field 'mark' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": [{"record_key": "r", "rank": 1, "payload": "",
...|  "mark": "queued"}]}'
cause| ValueError
""",
            "unknown-mark-held": """\
raised| ProtocolError: Unknown value 'held' for enum field 'mark' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": [{"record_key": "r", "rank": 1, "payload": "",
...|  "mark": "held"}]}'
cause| ValueError
""",
            "missing-mark": """\
raised| ProtocolError: Expected string field 'mark' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": [{"record_key": "r", "rank": 1, "payload": ""}]}'
cause| None
""",
            "non-str-mark": """\
raised| ProtocolError: Expected string field 'mark' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": [{"record_key": "r", "rank": 1, "payload": "",
...|  "mark": 1}]}'
cause| None
""",
            "missing-rank": """\
raised| ProtocolError: Missing integer field 'rank' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": [{"record_key": "r", "payload": "", "mark":
...|  "acked"}]}'
cause| None
""",
            "bool-rank": """\
raised| ProtocolError: Expected integer field 'rank' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": [{"record_key": "r", "rank": true, "payload": "",
...|  "mark": "acked"}]}'
cause| None
""",
            "rank-overflow": """\
raised| ProtocolError: rank is outside signed 64-bit range [-9223372036854775808,
...|  9223372036854775807].
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": [{"record_key": "r", "rank": 9223372036854775808,
...|  "payload": "", "mark": "acked"}]}'
cause| InvalidArgumentError
""",
            "missing-payload": """\
raised| ProtocolError: Expected string field 'payload' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": [{"record_key": "r", "rank": 1, "mark":
...|  "acked"}]}'
cause| None
""",
            "non-canonical-base64": """\
raised| ProtocolError: encoded payload is not canonical padded RFC 4648 standard base64.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1700000000000, "records": [{"record_key": "r", "rank": 1, "payload":
...|  "YWJ=", "mark": "acked"}]}'
cause| InvalidArgumentError
""",
            "json-nan": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1, "records": [], "extra": NaN}'
cause| ValueError
""",
            "json-infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1, "records": [], "extra": Infinity}'
cause| ValueError
""",
            "json-neg-infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "pocket_key": "orders",
...|  "expires_at": 1, "records": [], "extra": -Infinity}'
cause| ValueError
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


async def test_get_lease_408_raises_request_timeout_never_pull_timeout(
    respx2_router: respx2.MockRouter,
) -> None:
    """408 on `get_lease` raises `RequestTimeoutError`, never `PullTimeoutError`."""
    route = respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(
        HTTPStatus.REQUEST_TIMEOUT,
        json={"error": "request_timeout", "message": "owner timed out"},
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(RequestTimeoutError) as exc_info:
            await client.get_lease("consumer-1")

    assert route.call_count == 1
    assert type(exc_info.value) is RequestTimeoutError
    assert not isinstance(exc_info.value, PullTimeoutError)
    assert exc_info.value.status_code == HTTPStatus.REQUEST_TIMEOUT
    assert exc_info.value.code == "request_timeout"
    assert exc_info.value.message == "owner timed out"
    sequence = request_view(respx2_router.calls) + error_view(exc_info.value)
    assert sequence == snapshot("""\
sent| GET http://pachinko.invalid/consumers/consumer-1/lease
raised| RequestTimeoutError: 408 request_timeout: owner timed out
status_code| 408
code| 'request_timeout'
message| 'owner timed out'
cause| None
""")


@pytest.mark.parametrize(
    ("status_code", "wire_code", "expected_cls"),
    [
        pytest.param(HTTPStatus.SERVICE_UNAVAILABLE, "not_ready", NotReadyError, id="503"),
        pytest.param(HTTPStatus.BAD_REQUEST, "bad_request", BadRequestError, id="400-uniform"),
    ],
)
async def test_get_lease_maps_refusals_without_retrying(
    respx2_router: respx2.MockRouter,
    status_code: HTTPStatus,
    wire_code: str,
    expected_cls: type[RefusalError],
) -> None:
    """`get_lease` maps service refusals uniformly without automatic retries."""
    route = respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").respond(
        status_code,
        json={"error": wire_code, "message": "wire detail"},
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(expected_cls) as exc_info:
            await client.get_lease("consumer-1")

    assert route.call_count == 1
    assert exc_info.value.status_code == status_code
    assert exc_info.value.code == wire_code
    assert exc_info.value.message == "wire detail"
    expected = snapshot(
        {
            "not_ready": """\
raised| NotReadyError: 503 not_ready: wire detail
status_code| 503
code| 'not_ready'
message| 'wire detail'
cause| None
""",
            "bad_request": """\
raised| BadRequestError: 400 bad_request: wire detail
status_code| 400
code| 'bad_request'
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
async def test_get_lease_maps_transport_errors_without_retrying(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    wire_exc: Exception,
    expected_cls: type[TransportError],
) -> None:
    """`get_lease` maps `httpx2` transport failures without retrying."""
    route = respx2_router.get(f"{BASE_URL}/consumers/consumer-1/lease").mock(
        side_effect=wire_exc,
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(expected_cls) as exc_info:
            await client.get_lease("consumer-1")

    assert route.call_count == 1
    assert exc_info.value.__cause__ is wire_exc
    expected = snapshot(
        {
            "connect-error": """\
raised| TransportError: HTTP transport error during GET /consumers/consumer-1/lease: refused
cause| ConnectError
""",
            "read-error": """\
raised| TransportError: HTTP transport error during GET /consumers/consumer-1/lease:
...|  disconnected
cause| ReadError
""",
            "read-timeout": """\
raised| TransportTimeoutError: HTTP transport timeout during GET /consumers/consumer-1/lease:
...|  timed out
cause| ReadTimeout
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]
