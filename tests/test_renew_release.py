# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for renew/release result types and `PachinkoClient.renew` / `release`."""

import inspect
import json
from dataclasses import FrozenInstanceError, dataclass
from enum import StrEnum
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
    EqualRankError,
    InvalidArgumentError,
    LeaseId,
    LeaseNotActiveError,
    LeaseNotYoursError,
    MarkConflictError,
    NotReadyError,
    PachinkoClient,
    PayloadTooLargeError,
    PocketFate,
    ProtocolError,
    PullTimeoutError,
    RecordNotHeldError,
    RefusalError,
    ReleaseResult,
    RenewResult,
    RequestTimeoutError,
    TooManyRowsError,
    TransportError,
    TransportTimeoutError,
)
from snapshot_views import case_name, error_view, request_view

BASE_URL = "http://pachinko.invalid"
PREFIXED_BASE_URL = "http://pachinko.invalid/api/v1"
VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"
OTHER_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-ffffffffffff"
VALID_UUIDV4 = "550e8400-e29b-41d4-a716-446655440000"
EXPIRES_AT = 1_700_000_000_000
HTTP_OK = 200
HTTP_CREATED = 201
HTTP_NO_CONTENT = 204
HTTP_TEMPORARY_REDIRECT = 307
HTTP_BAD_REQUEST = 400
HTTP_FORBIDDEN = 403
HTTP_NOT_FOUND = 404
HTTP_REQUEST_TIMEOUT = 408
HTTP_CONFLICT = 409
HTTP_PAYLOAD_TOO_LARGE = 413
HTTP_URI_TOO_LONG = 414
HTTP_INTERNAL_SERVER_ERROR = 500
HTTP_BAD_GATEWAY = 502
HTTP_SERVICE_UNAVAILABLE = 503
CANCEL_BOUND_SECONDS = 1.0
FOUR_CALLS = 4


@dataclass(frozen=True, slots=True)
class _RenewSuccessCase:
    lease_id_arg: LeaseId | str
    consumer_id: str
    base_url: str
    owns_client: bool
    expires_at: int


@dataclass(frozen=True, slots=True)
class _ReleaseSuccessCase:
    lease_id_arg: LeaseId | str
    consumer_id: str
    base_url: str
    owns_client: bool
    wire_pocket: str
    expected_fate: PocketFate


@dataclass(frozen=True, slots=True)
class _UnexpectedResponseCase:
    status_code: int
    body_bytes: bytes
    headers: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class _RefusalCase:
    status_code: int
    wire_code: str
    expected_cls: type[RefusalError]


async def _call_route(
    client: PachinkoClient,
    route_name: str,
    lease_id: LeaseId | str,
    consumer_id: str,
) -> RenewResult | ReleaseResult:
    """Invoke either `renew` or `release` on `client`."""
    if route_name == "renew":
        return await client.renew(lease_id, consumer_id)
    return await client.release(lease_id, consumer_id)


def _assert_single_post(router: respx2.MockRouter) -> httpx2.Request:
    """Assert exactly one `POST` request was sent and return it."""
    assert router.calls.call_count == 1
    request: object = router.calls[0].request
    assert isinstance(request, httpx2.Request)
    assert request.method == "POST"
    return request


def _assert_consumer_body(request: httpx2.Request, expected_consumer_id: str) -> None:
    """Assert decoded JSON request body equals exact `{"consumer_id": expected_consumer_id}`."""
    assert request.method == "POST"
    decoded: object = json.loads(request.content.decode("utf-8"))
    assert isinstance(decoded, dict)
    assert decoded == {"consumer_id": expected_consumer_id}
    assert type(decoded["consumer_id"]) is str


def test_renew_and_release_types_are_frozen_slotted_and_comparable() -> None:
    """`PocketFate`, `RenewResult`, and `ReleaseResult` obey decision 0018 Section 5."""
    assert issubclass(PocketFate, StrEnum)
    assert [(member.name, member.value) for member in PocketFate] == [
        ("QUEUED", "queued"),
        ("IDLE", "idle"),
    ]
    assert str(PocketFate.QUEUED) == "queued"
    assert str(PocketFate.IDLE) == "idle"

    renew_result = RenewResult(expires_at=EXPIRES_AT)
    release_queued = ReleaseResult(pocket=PocketFate.QUEUED, lease_id=LeaseId(VALID_UUIDV7))
    release_idle = ReleaseResult(pocket=PocketFate.IDLE, lease_id=LeaseId(VALID_UUIDV7))

    assert renew_result == RenewResult(expires_at=EXPIRES_AT)
    assert renew_result.expires_at == EXPIRES_AT
    assert release_queued == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(VALID_UUIDV7),
    )
    assert release_idle == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(VALID_UUIDV7),
    )
    assert release_queued != release_idle
    assert not hasattr(renew_result, "__dict__")
    assert not hasattr(release_queued, "__dict__")

    def _mutate(obj: object, field: str, value: object) -> None:
        setattr(obj, field, value)

    with pytest.raises(FrozenInstanceError):
        _mutate(renew_result, "expires_at", 0)
    with pytest.raises(FrozenInstanceError):
        _mutate(release_queued, "pocket", PocketFate.IDLE)
    with pytest.raises(FrozenInstanceError):
        _mutate(release_queued, "lease_id", LeaseId(VALID_UUIDV7))


def test_renew_and_release_signatures_require_lease_id_and_consumer_id() -> None:
    """`renew` and `release` take `(self, lease_id, consumer_id)` with no defaults."""
    for method in (PachinkoClient.renew, PachinkoClient.release):
        sig = inspect.signature(method)
        assert list(sig.parameters) == ["self", "lease_id", "consumer_id"]
        for name in ("lease_id", "consumer_id"):
            param = sig.parameters[name]
            assert param.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
            assert param.default is inspect.Parameter.empty


def test_renew_result_and_renew_docstrings_document_clock_suspend_and_no_retry() -> None:
    """`RenewResult` and `renew` docstrings document service clock, host suspend, and no retry."""
    result_doc = RenewResult.__doc__
    assert result_doc is not None
    for phrase in (
        "expires_at",
        "milliseconds",
        "Unix epoch",
        "not comparable",
        "local",
        "host suspend",
    ):
        assert phrase in result_doc, f"missing {phrase!r} in RenewResult docstring"

    renew_doc = PachinkoClient.renew.__doc__
    assert renew_doc is not None
    for phrase in (
        "expires_at",
        "milliseconds",
        "Unix epoch",
        "not comparable",
        "local",
        "host suspend",
        "never retried",
        "408",
        "lease_id",
    ):
        assert phrase in renew_doc, f"missing {phrase!r} in PachinkoClient.renew docstring"


def test_release_docstring_documents_ambiguous_retry_hazard() -> None:
    """`release` docstring documents no automatic retry and lost `PocketFate` after ambiguity."""
    release_doc = PachinkoClient.release.__doc__
    assert release_doc is not None
    for phrase in (
        "never retried",
        "408",
        "RequestTimeoutError",
        "TransportError",
        "TransportTimeoutError",
        "ProtocolError",
        "ClientClosedError",
        "lease_not_active",
        "PocketFate",
    ):
        assert phrase in release_doc, f"missing {phrase!r} in PachinkoClient.release docstring"


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _RenewSuccessCase(
                lease_id_arg=LeaseId(VALID_UUIDV7),
                consumer_id="consumer-1",
                base_url=BASE_URL,
                owns_client=True,
                expires_at=EXPIRES_AT,
            ),
            id="owned-lease-id",
        ),
        pytest.param(
            _RenewSuccessCase(
                lease_id_arg=VALID_UUIDV7,
                consumer_id="consumer/1 %",
                base_url=BASE_URL,
                owns_client=True,
                expires_at=0,
            ),
            id="owned-str-special-consumer-zero-expiry",
        ),
        pytest.param(
            _RenewSuccessCase(
                lease_id_arg=LeaseId(VALID_UUIDV7),
                consumer_id="é/日本語",
                base_url=PREFIXED_BASE_URL,
                owns_client=False,
                expires_at=EXPIRES_AT,
            ),
            id="supplied-prefixed-non-ascii-consumer",
        ),
    ],
)
async def test_renew_succeeds_with_exact_body_and_ignores_extra_fields(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    case: _RenewSuccessCase,
) -> None:
    """`renew` sends exact `{"consumer_id": ...}` and returns `RenewResult`."""
    expected_path = (
        f"/api/v1/leases/{VALID_UUIDV7}/renew"
        if case.base_url == PREFIXED_BASE_URL
        else f"/leases/{VALID_UUIDV7}/renew"
    )
    respx2_router.post(f"{case.base_url}/leases/{VALID_UUIDV7}/renew").respond(
        HTTP_OK,
        json={"expires_at": case.expires_at, "future_field": "ignored"},
    )

    if case.owns_client:
        async with PachinkoClient(case.base_url) as client:
            result = await client.renew(case.lease_id_arg, case.consumer_id)
    else:
        async with (
            httpx2.AsyncClient(trust_env=False) as supplied,
            PachinkoClient(case.base_url, http_client=supplied) as client,
        ):
            result = await client.renew(case.lease_id_arg, case.consumer_id)

    assert result == RenewResult(expires_at=case.expires_at)
    sent = _assert_single_post(respx2_router)
    assert sent.url.raw_path == expected_path.encode("ascii")
    _assert_consumer_body(sent, case.consumer_id)
    expected = snapshot()
    assert (request_view(respx2_router.calls), result) == expected[case_name(request)]


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _ReleaseSuccessCase(
                lease_id_arg=LeaseId(VALID_UUIDV7),
                consumer_id="consumer-1",
                base_url=BASE_URL,
                owns_client=True,
                wire_pocket="queued",
                expected_fate=PocketFate.QUEUED,
            ),
            id="owned-queued",
        ),
        pytest.param(
            _ReleaseSuccessCase(
                lease_id_arg=VALID_UUIDV7,
                consumer_id="consumer/1 %",
                base_url=BASE_URL,
                owns_client=True,
                wire_pocket="idle",
                expected_fate=PocketFate.IDLE,
            ),
            id="owned-str-idle-special-consumer",
        ),
        pytest.param(
            _ReleaseSuccessCase(
                lease_id_arg=LeaseId(VALID_UUIDV7),
                consumer_id="é/日本語",
                base_url=PREFIXED_BASE_URL,
                owns_client=False,
                wire_pocket="queued",
                expected_fate=PocketFate.QUEUED,
            ),
            id="supplied-prefixed-non-ascii-queued",
        ),
    ],
)
async def test_release_succeeds_with_exact_body_and_ignores_extra_fields(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    case: _ReleaseSuccessCase,
) -> None:
    """`release` sends exact `{"consumer_id": ...}` and returns `ReleaseResult`."""
    expected_path = (
        f"/api/v1/leases/{VALID_UUIDV7}/release"
        if case.base_url == PREFIXED_BASE_URL
        else f"/leases/{VALID_UUIDV7}/release"
    )
    respx2_router.post(f"{case.base_url}/leases/{VALID_UUIDV7}/release").respond(
        HTTP_OK,
        json={
            "pocket": case.wire_pocket,
            "lease_id": VALID_UUIDV7,
            "future_field": "ignored",
        },
    )

    if case.owns_client:
        async with PachinkoClient(case.base_url) as client:
            result = await client.release(case.lease_id_arg, case.consumer_id)
    else:
        async with (
            httpx2.AsyncClient(trust_env=False) as supplied,
            PachinkoClient(case.base_url, http_client=supplied) as client,
        ):
            result = await client.release(case.lease_id_arg, case.consumer_id)

    assert result == ReleaseResult(pocket=case.expected_fate, lease_id=LeaseId(VALID_UUIDV7))
    sent = _assert_single_post(respx2_router)
    assert sent.url.raw_path == expected_path.encode("ascii")
    _assert_consumer_body(sent, case.consumer_id)
    expected = snapshot()
    assert (request_view(respx2_router.calls), result) == expected[case_name(request)]


@pytest.mark.parametrize(
    "content_type",
    [
        pytest.param("application/json; charset=latin-1", id="latin-1"),
        pytest.param("application/json; charset=utf-16", id="utf-16"),
        pytest.param("application/json; charset=hex", id="hex"),
    ],
)
async def test_renew_and_release_decode_utf8_despite_hostile_charset(
    respx2_router: respx2.MockRouter,
    content_type: str,
) -> None:
    """200 JSON bodies decode strictly as UTF-8 regardless of `Content-Type` `charset`."""
    renew_bytes = json.dumps(
        {"expires_at": EXPIRES_AT, "note": "é/日本語"},
        ensure_ascii=False,
    ).encode("utf-8")
    release_bytes = json.dumps(
        {"pocket": "queued", "lease_id": VALID_UUIDV7, "note": "é/日本語"},
        ensure_ascii=False,
    ).encode("utf-8")
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
        HTTP_OK,
        content=renew_bytes,
        headers={"Content-Type": content_type},
    )
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTP_OK,
        content=release_bytes,
        headers={"Content-Type": content_type},
    )

    async with PachinkoClient(BASE_URL) as client:
        renew_res = await client.renew(VALID_UUIDV7, "consumer-1")
        release_res = await client.release(VALID_UUIDV7, "consumer-1")

    assert renew_res == RenewResult(expires_at=EXPIRES_AT)
    assert release_res == ReleaseResult(pocket=PocketFate.QUEUED, lease_id=LeaseId(VALID_UUIDV7))
    assert (renew_res, release_res) == snapshot()


async def test_renew_and_release_accept_batch_lease_id_shapes(
    respx2_router: respx2.MockRouter,
) -> None:
    """`renew` and `release` accept every `LeaseId` shape that `Batch` can carry."""
    batch_v7 = Batch(
        lease_id=LeaseId(VALID_UUIDV7),
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(),
    )
    batch_v4 = Batch(
        lease_id=LeaseId(VALID_UUIDV4),
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(),
    )
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
        HTTP_OK,
        json={"expires_at": EXPIRES_AT + 1000},
    )
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTP_OK,
        json={"pocket": "idle", "lease_id": VALID_UUIDV7},
    )
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV4}/renew").respond(
        HTTP_CONFLICT,
        json={"error": "lease_not_active", "message": "not active"},
    )
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV4}/release").respond(
        HTTP_CONFLICT,
        json={"error": "lease_not_active", "message": "not active"},
    )

    async with PachinkoClient(BASE_URL) as client:
        renewed = await client.renew(batch_v7.lease_id, "consumer-1")
        released = await client.release(batch_v7.lease_id, "consumer-1")
        with pytest.raises(LeaseNotActiveError):
            await client.renew(batch_v4.lease_id, "consumer-1")
        with pytest.raises(LeaseNotActiveError):
            await client.release(batch_v4.lease_id, "consumer-1")

    assert renewed == RenewResult(expires_at=EXPIRES_AT + 1000)
    assert released == ReleaseResult(pocket=PocketFate.IDLE, lease_id=batch_v7.lease_id)
    assert respx2_router.calls.call_count == FOUR_CALLS
    assert request_view(respx2_router.calls) == snapshot()


@pytest.mark.parametrize("route_name", ["renew", "release"])
async def test_lifecycle_check_precedes_argument_validation(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    route_name: str,
) -> None:
    """Unentered, closed, and closed-supplied clients raise `ClientClosedError` on bad inputs."""
    errors: list[ClientClosedError] = []

    unentered = PachinkoClient(BASE_URL)
    with pytest.raises(ClientClosedError) as exc_info:
        await _call_route(unentered, route_name, "not-a-uuid", "")
    errors.append(exc_info.value)
    with pytest.raises(ClientClosedError) as exc_info:
        await _call_route(unentered, route_name, VALID_UUIDV7, "\ud800")
    errors.append(exc_info.value)

    closed_owned = PachinkoClient(BASE_URL)
    async with closed_owned:
        pass
    with pytest.raises(ClientClosedError) as exc_info:
        await _call_route(closed_owned, route_name, "not-a-uuid", "")
    errors.append(exc_info.value)

    supplied = httpx2.AsyncClient(trust_env=False)
    async with PachinkoClient(BASE_URL, http_client=supplied) as client:
        await supplied.aclose()
        with pytest.raises(ClientClosedError) as exc_info:
            await _call_route(client, route_name, "not-a-uuid", "")
        errors.append(exc_info.value)

    assert respx2_router.calls.call_count == 0
    expected = snapshot()
    assert "\n".join(error_view(err) for err in errors) == expected[case_name(request)]


@pytest.mark.parametrize("route_name", ["renew", "release"])
@pytest.mark.parametrize(
    "bad_lease_id",
    [
        pytest.param("", id="empty"),
        pytest.param(VALID_UUIDV7.upper(), id="uppercase"),
        pytest.param("01960c90-7c4e-7b2a-9a1b-1234567890AB", id="mixed-case"),
        pytest.param(VALID_UUIDV7.replace("-", ""), id="unhyphenated"),
        pytest.param("01960c90-7c4e-7b2a-9a1b-1234567890ag", id="non-hex"),
        pytest.param("01960c90-7c4e-7b2a-9a1b-1234567890a", id="too-short"),
        pytest.param(f"{VALID_UUIDV7}0", id="too-long"),
        pytest.param(f"{VALID_UUIDV7}\n", id="trailing-newline"),
        pytest.param("../other", id="dotdot-path"),
        pytest.param("a/b", id="slash"),
        pytest.param(123, id="int"),
        pytest.param(None, id="none"),
    ],
)
async def test_malformed_lease_id_rejected_before_sending(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    route_name: str,
    bad_lease_id: object,
) -> None:
    """Malformed `lease_id` fails fast with `InvalidArgumentError` and zero requests sent."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await _call_route(client, route_name, cast("str", bad_lease_id), "consumer-1")

    assert respx2_router.calls.call_count == 0
    expected = snapshot()
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize("route_name", ["renew", "release"])
@pytest.mark.parametrize(
    "uuidv4_arg",
    [
        pytest.param(VALID_UUIDV4, id="str"),
        pytest.param(LeaseId(VALID_UUIDV4), id="lease-id"),
    ],
)
async def test_valid_shape_non_v7_uuid_is_sent_and_maps_409_lease_not_active(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    route_name: str,
    uuidv4_arg: LeaseId | str,
) -> None:
    """Well-formed non-v7 UUID passes client shape check and maps 409 `lease_not_active`."""
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV4}/{route_name}").respond(
        HTTP_CONFLICT,
        json={"error": "lease_not_active", "message": "lease not active"},
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(LeaseNotActiveError) as exc_info:
            await _call_route(client, route_name, uuidv4_arg, "consumer-1")

    sent = _assert_single_post(respx2_router)
    assert sent.url.raw_path == f"/leases/{VALID_UUIDV4}/{route_name}".encode("ascii")
    _assert_consumer_body(sent, "consumer-1")
    assert exc_info.value.status_code == HTTP_CONFLICT
    assert exc_info.value.code == "lease_not_active"
    assert exc_info.value.message == "lease not active"
    expected = snapshot()
    assert (request_view(respx2_router.calls) + error_view(exc_info.value)) == expected[
        case_name(request)
    ]


@pytest.mark.parametrize("route_name", ["renew", "release"])
@pytest.mark.parametrize(
    "bad_consumer_id",
    [
        pytest.param("", id="empty"),
        pytest.param("\ud800", id="lone-surrogate"),
        pytest.param(123, id="int"),
        pytest.param(None, id="none"),
    ],
)
async def test_invalid_consumer_id_rejected_before_sending(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    route_name: str,
    bad_consumer_id: object,
) -> None:
    """Invalid `consumer_id` raises `InvalidArgumentError` with zero requests sent."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await _call_route(client, route_name, VALID_UUIDV7, cast("str", bad_consumer_id))

    assert respx2_router.calls.call_count == 0
    expected = snapshot()
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize(
    "body_bytes",
    [
        pytest.param(b"{}", id="missing-expires-at"),
        pytest.param(b'{"expires_at": -1}', id="negative-expires-at"),
        pytest.param(b'{"expires_at": true}', id="bool-true"),
        pytest.param(b'{"expires_at": false}', id="bool-false"),
        pytest.param(b'{"expires_at": 1.5}', id="float"),
        pytest.param(b'{"expires_at": "1700000000000"}', id="str"),
        pytest.param(b'{"expires_at": null}', id="null"),
        pytest.param(b"", id="empty-body"),
        pytest.param(b"not-json", id="not-json"),
        pytest.param(b"[]", id="json-array"),
        pytest.param(b"123", id="json-int"),
        pytest.param(b"\xff\xfe", id="invalid-utf8"),
        pytest.param(b'{"expires_at": NaN}', id="nan"),
        pytest.param(b'{"expires_at": Infinity}', id="infinity"),
        pytest.param(b'{"expires_at": -Infinity}', id="neg-infinity"),
    ],
)
async def test_renew_malformed_200_fails_closed_after_single_post(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    body_bytes: bytes,
) -> None:
    """Malformed HTTP 200 `renew` replies fail closed with `ProtocolError` after 1 `POST`."""
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
        HTTP_OK,
        content=body_bytes,
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.renew(VALID_UUIDV7, "consumer-1")

    _assert_single_post(respx2_router)
    assert exc_info.value.status_code == HTTP_OK
    expected = snapshot()
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize(
    "body_bytes",
    [
        pytest.param(b'{"pocket": "queued"}', id="pre-t51-queued-missing-lease-id"),
        pytest.param(b'{"pocket": "idle"}', id="pre-t51-idle-missing-lease-id"),
        pytest.param(
            json.dumps({"lease_id": VALID_UUIDV7}).encode("utf-8"),
            id="missing-pocket",
        ),
        pytest.param(
            json.dumps({"pocket": "parked", "lease_id": VALID_UUIDV7}).encode("utf-8"),
            id="unknown-pocket-parked",
        ),
        pytest.param(
            json.dumps({"pocket": "leased", "lease_id": VALID_UUIDV7}).encode("utf-8"),
            id="unknown-pocket-leased",
        ),
        pytest.param(
            json.dumps({"pocket": "", "lease_id": VALID_UUIDV7}).encode("utf-8"),
            id="empty-pocket",
        ),
        pytest.param(
            json.dumps({"pocket": 123, "lease_id": VALID_UUIDV7}).encode("utf-8"),
            id="int-pocket",
        ),
        pytest.param(
            json.dumps({"pocket": None, "lease_id": VALID_UUIDV7}).encode("utf-8"),
            id="null-pocket",
        ),
        pytest.param(b'{"pocket": "queued", "lease_id": ""}', id="empty-lease-id"),
        pytest.param(
            json.dumps({"pocket": "queued", "lease_id": VALID_UUIDV7.upper()}).encode("utf-8"),
            id="uppercase-lease-id",
        ),
        pytest.param(
            json.dumps({"pocket": "queued", "lease_id": VALID_UUIDV7.replace("-", "")}).encode(
                "utf-8"
            ),
            id="unhyphenated-lease-id",
        ),
        pytest.param(
            b'{"pocket": "queued", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ag"}',
            id="non-hex-lease-id",
        ),
        pytest.param(
            json.dumps({"pocket": "queued", "lease_id": f"{VALID_UUIDV7}\n"}).encode("utf-8"),
            id="trailing-newline-lease-id",
        ),
        pytest.param(b'{"pocket": "queued", "lease_id": 123}', id="int-lease-id"),
        pytest.param(b'{"pocket": "queued", "lease_id": null}', id="null-lease-id"),
        pytest.param(
            json.dumps({"pocket": "queued", "lease_id": OTHER_UUIDV7}).encode("utf-8"),
            id="mismatched-lease-id",
        ),
        pytest.param(b"", id="empty-body"),
        pytest.param(b"not-json", id="not-json"),
        pytest.param(b"[]", id="json-array"),
        pytest.param(b"\xff\xfe", id="invalid-utf8"),
        pytest.param(
            f'{{"pocket": "queued", "lease_id": "{VALID_UUIDV7}", "x": NaN}}'.encode(),
            id="nan",
        ),
        pytest.param(
            f'{{"pocket": "queued", "lease_id": "{VALID_UUIDV7}", "x": Infinity}}'.encode(),
            id="infinity",
        ),
        pytest.param(
            f'{{"pocket": "queued", "lease_id": "{VALID_UUIDV7}", "x": -Infinity}}'.encode(),
            id="neg-infinity",
        ),
    ],
)
async def test_release_malformed_200_fails_closed_after_single_post(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    body_bytes: bytes,
) -> None:
    """Malformed, pre-T51, or mismatched HTTP 200 `release` replies raise `ProtocolError`."""
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTP_OK,
        content=body_bytes,
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.release(VALID_UUIDV7, "consumer-1")

    _assert_single_post(respx2_router)
    assert exc_info.value.status_code == HTTP_OK
    expected = snapshot()
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize("route_name", ["renew", "release"])
@pytest.mark.parametrize(
    "case",
    [
        pytest.param(_UnexpectedResponseCase(HTTP_CREATED, b"{}"), id="201-created"),
        pytest.param(_UnexpectedResponseCase(HTTP_NO_CONTENT, b""), id="204-no-content"),
        pytest.param(
            _UnexpectedResponseCase(
                HTTP_TEMPORARY_REDIRECT,
                b"",
                {"Location": f"{BASE_URL}/other"},
            ),
            id="307-redirect-not-followed",
        ),
        pytest.param(_UnexpectedResponseCase(HTTP_NOT_FOUND, b""), id="404-empty"),
        pytest.param(
            _UnexpectedResponseCase(HTTP_URI_TOO_LONG, b"URI Too Long"),
            id="414-uri-too-long",
        ),
        pytest.param(
            _UnexpectedResponseCase(HTTP_INTERNAL_SERVER_ERROR, b"boom"),
            id="500-internal",
        ),
        pytest.param(_UnexpectedResponseCase(HTTP_BAD_GATEWAY, b"bad gateway"), id="502-proxy"),
        pytest.param(
            _UnexpectedResponseCase(
                HTTP_CONFLICT,
                b'{"error": "future_refusal_code", "message": "unmapped"}',
            ),
            id="unknown-refusal-code",
        ),
        pytest.param(
            _UnexpectedResponseCase(
                HTTP_BAD_REQUEST,
                b'{"error": "lease_not_active", "message": "wrong status"}',
            ),
            id="known-code-wrong-status",
        ),
    ],
)
async def test_unexpected_status_and_invalid_refusals_raise_protocol_error(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    route_name: str,
    case: _UnexpectedResponseCase,
) -> None:
    """Unexpected statuses, unknown refusal codes, and status mismatches raise `ProtocolError`."""
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{route_name}").respond(
        case.status_code,
        content=case.body_bytes,
        headers=case.headers,
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await _call_route(client, route_name, VALID_UUIDV7, "consumer-1")

    _assert_single_post(respx2_router)
    assert exc_info.value.status_code == case.status_code
    expected = snapshot()
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize(
    ("first_response", "expected_status"),
    [
        pytest.param(
            httpx2.Response(HTTP_BAD_GATEWAY, content=b"proxy timeout"),
            HTTP_BAD_GATEWAY,
            id="proxy-502-then-queued-409",
        ),
        pytest.param(
            httpx2.Response(HTTP_OK, content=b'{"pocket": "queued"}'),
            HTTP_OK,
            id="malformed-200-then-queued-409",
        ),
    ],
)
async def test_release_ambiguous_first_answer_never_retries_into_queued_409(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    first_response: httpx2.Response,
    expected_status: int,
) -> None:
    """Ambiguous `release` answer (`502` or bad `200`) raises `ProtocolError` after 1 POST."""
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").mock(
        side_effect=[
            first_response,
            httpx2.Response(
                HTTP_CONFLICT,
                json={"error": "lease_not_active", "message": "already released"},
            ),
        ]
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.release(VALID_UUIDV7, "consumer-1")

    _assert_single_post(respx2_router)
    assert exc_info.value.status_code == expected_status
    expected = snapshot()
    assert (request_view(respx2_router.calls) + error_view(exc_info.value)) == expected[
        case_name(request)
    ]


@pytest.mark.parametrize("route_name", ["renew", "release"])
@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _RefusalCase(HTTP_BAD_REQUEST, "bad_request", BadRequestError),
            id="bad-request",
        ),
        pytest.param(
            _RefusalCase(HTTP_CONFLICT, "lease_not_active", LeaseNotActiveError),
            id="lease-not-active",
        ),
        pytest.param(
            _RefusalCase(HTTP_FORBIDDEN, "lease_not_yours", LeaseNotYoursError),
            id="lease-not-yours",
        ),
        pytest.param(
            _RefusalCase(HTTP_PAYLOAD_TOO_LARGE, "body_too_large", BodyTooLargeError),
            id="body-too-large",
        ),
        pytest.param(
            _RefusalCase(HTTP_REQUEST_TIMEOUT, "request_timeout", RequestTimeoutError),
            id="request-timeout",
        ),
        pytest.param(
            _RefusalCase(HTTP_SERVICE_UNAVAILABLE, "not_ready", NotReadyError),
            id="not-ready",
        ),
        pytest.param(
            _RefusalCase(HTTP_NOT_FOUND, "record_not_held", RecordNotHeldError),
            id="record-not-held",
        ),
        pytest.param(
            _RefusalCase(HTTP_CONFLICT, "mark_conflict", MarkConflictError),
            id="mark-conflict",
        ),
        pytest.param(
            _RefusalCase(HTTP_CONFLICT, "equal_rank", EqualRankError),
            id="equal-rank",
        ),
        pytest.param(
            _RefusalCase(HTTP_PAYLOAD_TOO_LARGE, "too_many_rows", TooManyRowsError),
            id="too-many-rows",
        ),
        pytest.param(
            _RefusalCase(HTTP_PAYLOAD_TOO_LARGE, "payload_too_large", PayloadTooLargeError),
            id="payload-too-large",
        ),
    ],
)
async def test_all_refusals_mapped_without_retry_and_408_is_not_pull_timeout(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    route_name: str,
    case: _RefusalCase,
) -> None:
    """Every 11-row refusal maps after 1 `POST`; 408 raises `RequestTimeoutError`."""
    message = f"verbatim {case.wire_code} detail"
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{route_name}").mock(
        side_effect=[
            httpx2.Response(
                case.status_code,
                json={"error": case.wire_code, "message": message},
            ),
            httpx2.Response(
                HTTP_OK,
                json=(
                    {"expires_at": EXPIRES_AT}
                    if route_name == "renew"
                    else {"pocket": "queued", "lease_id": VALID_UUIDV7}
                ),
            ),
        ]
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(case.expected_cls) as exc_info:
            await _call_route(client, route_name, VALID_UUIDV7, "consumer-1")

    _assert_single_post(respx2_router)
    err = exc_info.value
    assert type(err) is case.expected_cls
    assert not isinstance(err, PullTimeoutError)
    assert err.status_code == case.status_code
    assert err.code == case.wire_code
    assert err.message == message
    expected = snapshot()
    assert error_view(err) == expected[case_name(request)]


@pytest.mark.parametrize("route_name", ["renew", "release"])
@pytest.mark.parametrize(
    ("transport_exc", "expected_cls"),
    [
        pytest.param(
            httpx2.ConnectError("connection refused"),
            TransportError,
            id="connect-error",
        ),
        pytest.param(
            httpx2.ReadError("connection reset"),
            TransportError,
            id="read-error",
        ),
        pytest.param(
            httpx2.ReadTimeout("read timed out"),
            TransportTimeoutError,
            id="read-timeout",
        ),
        pytest.param(
            httpx2.WriteTimeout("write timed out"),
            TransportTimeoutError,
            id="write-timeout",
        ),
    ],
)
async def test_transport_errors_are_mapped_chained_and_never_retried(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    route_name: str,
    transport_exc: Exception,
    expected_cls: type[TransportError],
) -> None:
    """Transport errors map to `TransportError` / `TransportTimeoutError` after exact 1 `POST`."""
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{route_name}").mock(
        side_effect=[
            transport_exc,
            httpx2.Response(
                HTTP_OK,
                json=(
                    {"expires_at": EXPIRES_AT}
                    if route_name == "renew"
                    else {"pocket": "queued", "lease_id": VALID_UUIDV7}
                ),
            ),
        ]
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(expected_cls) as exc_info:
            await _call_route(client, route_name, VALID_UUIDV7, "consumer-1")

    _assert_single_post(respx2_router)
    assert type(exc_info.value) is expected_cls
    assert exc_info.value.__cause__ is transport_exc
    expected = snapshot()
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize("route_name", ["renew", "release"])
async def test_inflight_cancellation_propagates_with_single_attempt(
    route_name: str,
) -> None:
    """Cancelling an in-flight `renew` or `release` propagates, makes 1 attempt, never returns."""
    attempts = 0
    cancelled = False
    finished = False
    started = anyio.Event()
    ok_payload: dict[str, object] = (
        {"expires_at": EXPIRES_AT}
        if route_name == "renew"
        else {"pocket": "queued", "lease_id": VALID_UUIDV7}
    )

    async def _slow_side_effect(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts, cancelled
        assert request.method == "POST"
        attempts += 1
        started.set()
        try:
            with anyio.move_on_after(CANCEL_BOUND_SECONDS):
                await anyio.sleep_forever()
        except anyio.get_cancelled_exc_class():
            cancelled = True
            raise
        return httpx2.Response(HTTP_OK, json=ok_payload)

    with respx2.MockRouter(assert_all_called=False, assert_all_mocked=True) as router:
        router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{route_name}").mock(
            side_effect=_slow_side_effect
        )
        async with PachinkoClient(BASE_URL) as client:

            async def _invoke() -> None:
                nonlocal finished
                await _call_route(client, route_name, VALID_UUIDV7, "consumer-1")
                finished = True

            async with anyio.create_task_group() as tg:
                tg.start_soon(_invoke)
                await started.wait()
                tg.cancel_scope.cancel()

    assert attempts == 1
    assert cancelled is True
    assert finished is False


@pytest.mark.parametrize("route_name", ["renew", "release"])
@pytest.mark.parametrize("client_mode", ["owned", "supplied"])
async def test_inflight_client_close_raises_client_closed_error(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    route_name: str,
    client_mode: str,
) -> None:
    """Closing an owned or supplied HTTP client in flight raises `ClientClosedError`."""
    owns_client = client_mode == "owned"
    supplied = httpx2.AsyncClient(trust_env=False) if not owns_client else None
    client = (
        PachinkoClient(BASE_URL) if owns_client else PachinkoClient(BASE_URL, http_client=supplied)
    )
    cause = httpx2.ReadError("closed mid-flight")

    async def _close_in_flight(_request: httpx2.Request) -> httpx2.Response:
        if owns_client:
            await client.__aexit__(None, None, None)
        else:
            assert supplied is not None
            await supplied.aclose()
        raise cause

    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{route_name}").mock(
        side_effect=_close_in_flight
    )

    async with client:
        with pytest.raises(ClientClosedError) as exc_info:
            await _call_route(client, route_name, VALID_UUIDV7, "consumer-1")

    _assert_single_post(respx2_router)
    assert exc_info.value.__cause__ is cause
    expected = snapshot()
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize("route_name", ["renew", "release"])
async def test_helper_error_taxonomy_distinguishes_refusal_408_transport_protocol_closed(
    respx2_router: respx2.MockRouter,
    route_name: str,
) -> None:
    """Ticket 09's helper can tell apart refusals, 408, transport, protocol, and closed errors."""
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{route_name}")
    route.mock(
        side_effect=[
            httpx2.Response(
                HTTPStatus.CONFLICT,
                json={"error": "lease_not_active", "message": "ended"},
            ),
            httpx2.Response(
                HTTPStatus.REQUEST_TIMEOUT,
                json={"error": "request_timeout", "message": "timed out"},
            ),
            httpx2.ConnectError("down"),
            httpx2.Response(HTTPStatus.BAD_GATEWAY, content=b"proxy"),
        ]
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(LeaseNotActiveError) as refusal_info:
            await _call_route(client, route_name, VALID_UUIDV7, "consumer-1")
        with pytest.raises(RequestTimeoutError) as timeout_info:
            await _call_route(client, route_name, VALID_UUIDV7, "consumer-1")
        with pytest.raises(TransportError) as transport_info:
            await _call_route(client, route_name, VALID_UUIDV7, "consumer-1")
        with pytest.raises(ProtocolError) as protocol_info:
            await _call_route(client, route_name, VALID_UUIDV7, "consumer-1")

    with pytest.raises(ClientClosedError) as closed_info:
        await _call_route(client, route_name, VALID_UUIDV7, "consumer-1")

    refusal_err: Exception = refusal_info.value
    timeout_err: Exception = timeout_info.value
    transport_err: Exception = transport_info.value
    protocol_err: Exception = protocol_info.value
    closed_err: Exception = closed_info.value

    assert isinstance(refusal_err, RefusalError)
    assert not isinstance(refusal_err, RequestTimeoutError)
    assert not isinstance(refusal_err, TransportError)

    assert isinstance(timeout_err, RequestTimeoutError)
    assert isinstance(timeout_err, RefusalError)
    assert not isinstance(timeout_err, PullTimeoutError)
    assert not isinstance(timeout_err, TransportError)

    assert isinstance(transport_err, TransportError)
    assert not isinstance(transport_err, RefusalError)
    assert not isinstance(transport_err, ProtocolError)

    assert not isinstance(protocol_err, RefusalError)
    assert not isinstance(protocol_err, TransportError)
    assert isinstance(protocol_err, ProtocolError)

    assert isinstance(closed_err, ClientClosedError)
    assert not isinstance(closed_err, RefusalError)
    assert not isinstance(closed_err, TransportError)
    assert route.call_count == FOUR_CALLS
