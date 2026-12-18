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
TWO_CALLS = 2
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


@dataclass(frozen=True, slots=True)
class _InvalidArgCase:
    value: object
    expected_message: str
    expected_cause: type[Exception] | None = None


@dataclass(frozen=True, slots=True)
class _Malformed200Case:
    body_bytes: bytes
    expected_reason: str
    expected_cause: type[Exception] | None = None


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
    expected = snapshot(
        {
            "owned-lease-id": (
                """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
""",
                RenewResult(expires_at=1700000000000),
            ),
            "owned-str-special-consumer-zero-expiry": (
                """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer/1 %"}
""",
                RenewResult(expires_at=0),
            ),
            "supplied-prefixed-non-ascii-consumer": (
                """\
sent| POST http://pachinko.invalid/api/v1/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"é/日本語"}
""",
                RenewResult(expires_at=1700000000000),
            ),
        }
    )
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
    expected = snapshot(
        {
            "owned-queued": (
                """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
""",
                ReleaseResult(
                    pocket=PocketFate.QUEUED,
                    lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
                ),
            ),
            "owned-str-idle-special-consumer": (
                """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer/1 %"}
""",
                ReleaseResult(
                    pocket=PocketFate.IDLE,
                    lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
                ),
            ),
            "supplied-prefixed-non-ascii-queued": (
                """\
sent| POST http://pachinko.invalid/api/v1/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"é/日本語"}
""",
                ReleaseResult(
                    pocket=PocketFate.QUEUED,
                    lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
                ),
            ),
        }
    )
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
    assert (renew_res, release_res) == snapshot(
        (
            RenewResult(expires_at=1700000000000),
            ReleaseResult(
                pocket=PocketFate.QUEUED,
                lease_id=LeaseId(value="01960c90-7c4e-7b2a-9a1b-1234567890ab"),
            ),
        )
    )


async def test_renew_and_release_accept_batch_lease_id_shapes(
    respx2_router: respx2.MockRouter,
) -> None:
    """`renew` and `release` accept every `LeaseId` shape that `Batch` can carry."""
    batch_v7 = Batch(
        lease_id=LeaseId(VALID_UUIDV7),
        consumer_id="consumer-1",
        pocket_key="orders",
        expires_at=EXPIRES_AT,
        records=(),
    )
    batch_v4 = Batch(
        lease_id=LeaseId(VALID_UUIDV4),
        consumer_id="consumer-1",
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
    assert request_view(respx2_router.calls) == snapshot("""\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
sent| POST http://pachinko.invalid/leases/550e8400-e29b-41d4-a716-446655440000/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
sent| POST http://pachinko.invalid/leases/550e8400-e29b-41d4-a716-446655440000/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
""")


async def test_renew_and_release_accept_lease_id_subclass(
    respx2_router: respx2.MockRouter,
) -> None:
    """`renew` and `release` accept a `LeaseId` subclass and return a plain `LeaseId`."""

    class _CustomLeaseId(LeaseId):
        pass

    custom_id = _CustomLeaseId(VALID_UUIDV7)
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
        HTTP_OK,
        json={"expires_at": EXPIRES_AT},
    )
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTP_OK,
        json={"pocket": "queued", "lease_id": VALID_UUIDV7},
    )

    async with PachinkoClient(BASE_URL) as client:
        renew_res = await client.renew(custom_id, "consumer-1")
        release_res = await client.release(custom_id, "consumer-1")

    assert renew_res == RenewResult(expires_at=EXPIRES_AT)
    assert release_res == ReleaseResult(pocket=PocketFate.QUEUED, lease_id=LeaseId(VALID_UUIDV7))
    assert type(release_res.lease_id) is LeaseId
    assert respx2_router.calls.call_count == TWO_CALLS
    _assert_consumer_body(respx2_router.calls[0].request, "consumer-1")
    _assert_consumer_body(respx2_router.calls[1].request, "consumer-1")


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
    expected = snapshot(
        {
            "renew": """\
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
""",
            "release": """\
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
""",
        }
    )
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
    assert str(exc_info.value) == "lease_id must be a 36-character hyphenated lower-case UUID."
    assert exc_info.value.__cause__ is None
    expected = snapshot(
        {
            "empty-renew": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "empty-release": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "uppercase-renew": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "uppercase-release": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "mixed-case-renew": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "mixed-case-release": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "unhyphenated-renew": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "unhyphenated-release": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "non-hex-renew": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "non-hex-release": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "too-short-renew": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "too-short-release": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "too-long-renew": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "too-long-release": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "trailing-newline-renew": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "trailing-newline-release": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "dotdot-path-renew": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "dotdot-path-release": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "slash-renew": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "slash-release": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "int-renew": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "int-release": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "none-renew": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "none-release": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
        }
    )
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
    expected = snapshot(
        {
            "str-renew": """\
sent| POST http://pachinko.invalid/leases/550e8400-e29b-41d4-a716-446655440000/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
raised| LeaseNotActiveError: 409 lease_not_active: lease not active
status_code| 409
code| 'lease_not_active'
message| 'lease not active'
cause| None
""",
            "str-release": """\
sent| POST http://pachinko.invalid/leases/550e8400-e29b-41d4-a716-446655440000/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
raised| LeaseNotActiveError: 409 lease_not_active: lease not active
status_code| 409
code| 'lease_not_active'
message| 'lease not active'
cause| None
""",
            "lease-id-renew": """\
sent| POST http://pachinko.invalid/leases/550e8400-e29b-41d4-a716-446655440000/renew
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
raised| LeaseNotActiveError: 409 lease_not_active: lease not active
status_code| 409
code| 'lease_not_active'
message| 'lease not active'
cause| None
""",
            "lease-id-release": """\
sent| POST http://pachinko.invalid/leases/550e8400-e29b-41d4-a716-446655440000/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
raised| LeaseNotActiveError: 409 lease_not_active: lease not active
status_code| 409
code| 'lease_not_active'
message| 'lease not active'
cause| None
""",
        }
    )
    assert (request_view(respx2_router.calls) + error_view(exc_info.value)) == expected[
        case_name(request)
    ]


@pytest.mark.parametrize("route_name", ["renew", "release"])
@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _InvalidArgCase("", "consumer_id must not be empty."),
            id="empty",
        ),
        pytest.param(
            _InvalidArgCase(
                "\ud800",
                "consumer_id must be valid UTF-8 without lone surrogates.",
                UnicodeEncodeError,
            ),
            id="lone-surrogate",
        ),
        pytest.param(
            _InvalidArgCase(123, "consumer_id must be a str."),
            id="int",
        ),
        pytest.param(
            _InvalidArgCase(None, "consumer_id must be a str."),
            id="none",
        ),
    ],
)
async def test_invalid_consumer_id_rejected_before_sending(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    route_name: str,
    case: _InvalidArgCase,
) -> None:
    """Invalid `consumer_id` raises `InvalidArgumentError` with zero requests sent."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await _call_route(client, route_name, VALID_UUIDV7, cast("str", case.value))

    assert respx2_router.calls.call_count == 0
    assert str(exc_info.value) == case.expected_message
    if case.expected_cause is None:
        assert exc_info.value.__cause__ is None
    else:
        assert type(exc_info.value.__cause__) is case.expected_cause
    expected = snapshot(
        {
            "empty-renew": """\
raised| InvalidArgumentError: consumer_id must not be empty.
cause| None
""",
            "empty-release": """\
raised| InvalidArgumentError: consumer_id must not be empty.
cause| None
""",
            "lone-surrogate-renew": """\
raised| InvalidArgumentError: consumer_id must be valid UTF-8 without lone surrogates.
cause| UnicodeEncodeError
""",
            "lone-surrogate-release": """\
raised| InvalidArgumentError: consumer_id must be valid UTF-8 without lone surrogates.
cause| UnicodeEncodeError
""",
            "int-renew": """\
raised| InvalidArgumentError: consumer_id must be a str.
cause| None
""",
            "int-release": """\
raised| InvalidArgumentError: consumer_id must be a str.
cause| None
""",
            "none-renew": """\
raised| InvalidArgumentError: consumer_id must be a str.
cause| None
""",
            "none-release": """\
raised| InvalidArgumentError: consumer_id must be a str.
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _Malformed200Case(b"{}", "Missing integer field 'expires_at'"),
            id="missing-expires-at",
        ),
        pytest.param(
            _Malformed200Case(
                b'{"expires_at": -1}',
                "Expected non-negative integer field 'expires_at'",
            ),
            id="negative-expires-at",
        ),
        pytest.param(
            _Malformed200Case(b'{"expires_at": true}', "Expected integer field 'expires_at'"),
            id="bool-true",
        ),
        pytest.param(
            _Malformed200Case(b'{"expires_at": false}', "Expected integer field 'expires_at'"),
            id="bool-false",
        ),
        pytest.param(
            _Malformed200Case(b'{"expires_at": 1.5}', "Expected integer field 'expires_at'"),
            id="float",
        ),
        pytest.param(
            _Malformed200Case(
                b'{"expires_at": "1700000000000"}',
                "Expected integer field 'expires_at'",
            ),
            id="str",
        ),
        pytest.param(
            _Malformed200Case(b'{"expires_at": null}', "Expected integer field 'expires_at'"),
            id="null",
        ),
        pytest.param(
            _Malformed200Case(b"", "Expected JSON object", json.JSONDecodeError),
            id="empty-body",
        ),
        pytest.param(
            _Malformed200Case(b"not-json", "Expected JSON object", json.JSONDecodeError),
            id="not-json",
        ),
        pytest.param(
            _Malformed200Case(b"[]", "Expected JSON object"),
            id="json-array",
        ),
        pytest.param(
            _Malformed200Case(b"123", "Expected JSON object"),
            id="json-int",
        ),
        pytest.param(
            _Malformed200Case(
                b"\xff\xfe",
                "Expected valid UTF-8 JSON object",
                UnicodeDecodeError,
            ),
            id="invalid-utf8",
        ),
        pytest.param(
            _Malformed200Case(b'{"expires_at": NaN}', "Expected JSON object", ValueError),
            id="nan",
        ),
        pytest.param(
            _Malformed200Case(b'{"expires_at": Infinity}', "Expected JSON object", ValueError),
            id="infinity",
        ),
        pytest.param(
            _Malformed200Case(b'{"expires_at": -Infinity}', "Expected JSON object", ValueError),
            id="neg-infinity",
        ),
    ],
)
async def test_renew_malformed_200_fails_closed_after_single_post(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    case: _Malformed200Case,
) -> None:
    """Malformed HTTP 200 `renew` replies fail closed with `ProtocolError` after 1 `POST`."""
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
        HTTP_OK,
        content=case.body_bytes,
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.renew(VALID_UUIDV7, "consumer-1")

    _assert_single_post(respx2_router)
    assert exc_info.value.status_code == HTTP_OK
    assert case.expected_reason in str(exc_info.value)
    if case.expected_cause is None:
        assert exc_info.value.__cause__ is None
    else:
        assert type(exc_info.value.__cause__) is case.expected_cause
    expected = snapshot(
        {
            "missing-expires-at": """\
raised| ProtocolError: Missing integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{}'
cause| None
""",
            "negative-expires-at": """\
raised| ProtocolError: Expected non-negative integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"expires_at": -1}'
cause| None
""",
            "bool-true": """\
raised| ProtocolError: Expected integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"expires_at": true}'
cause| None
""",
            "bool-false": """\
raised| ProtocolError: Expected integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"expires_at": false}'
cause| None
""",
            "float": """\
raised| ProtocolError: Expected integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"expires_at": 1.5}'
cause| None
""",
            "str": """\
raised| ProtocolError: Expected integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"expires_at": "1700000000000"}'
cause| None
""",
            "null": """\
raised| ProtocolError: Expected integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"expires_at": null}'
cause| None
""",
            "empty-body": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| None
cause| JSONDecodeError
""",
            "not-json": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| 'not-json'
cause| JSONDecodeError
""",
            "json-array": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '[]'
cause| None
""",
            "json-int": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '123'
cause| None
""",
            "invalid-utf8": """\
raised| ProtocolError: Expected valid UTF-8 JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '��'
cause| UnicodeDecodeError
""",
            "nan": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"expires_at": NaN}'
cause| ValueError
""",
            "infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"expires_at": Infinity}'
cause| ValueError
""",
            "neg-infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"expires_at": -Infinity}'
cause| ValueError
""",
        }
    )
    assert error_view(exc_info.value) == expected[case_name(request)]


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _Malformed200Case(b'{"pocket": "queued"}', "Expected string field 'lease_id'"),
            id="pre-t51-queued-missing-lease-id",
        ),
        pytest.param(
            _Malformed200Case(b'{"pocket": "idle"}', "Expected string field 'lease_id'"),
            id="pre-t51-idle-missing-lease-id",
        ),
        pytest.param(
            _Malformed200Case(
                json.dumps({"lease_id": VALID_UUIDV7}).encode("utf-8"),
                "Expected string field 'pocket'",
            ),
            id="missing-pocket",
        ),
        pytest.param(
            _Malformed200Case(
                json.dumps({"pocket": "parked", "lease_id": VALID_UUIDV7}).encode("utf-8"),
                "Unknown value 'parked' for enum field 'pocket'",
                ValueError,
            ),
            id="unknown-pocket-parked",
        ),
        pytest.param(
            _Malformed200Case(
                json.dumps({"pocket": "leased", "lease_id": VALID_UUIDV7}).encode("utf-8"),
                "Unknown value 'leased' for enum field 'pocket'",
                ValueError,
            ),
            id="unknown-pocket-leased",
        ),
        pytest.param(
            _Malformed200Case(
                json.dumps({"pocket": "", "lease_id": VALID_UUIDV7}).encode("utf-8"),
                "Unknown value '' for enum field 'pocket'",
                ValueError,
            ),
            id="empty-pocket",
        ),
        pytest.param(
            _Malformed200Case(
                json.dumps({"pocket": 123, "lease_id": VALID_UUIDV7}).encode("utf-8"),
                "Expected string field 'pocket'",
            ),
            id="int-pocket",
        ),
        pytest.param(
            _Malformed200Case(
                json.dumps({"pocket": None, "lease_id": VALID_UUIDV7}).encode("utf-8"),
                "Expected string field 'pocket'",
            ),
            id="null-pocket",
        ),
        pytest.param(
            _Malformed200Case(
                b'{"pocket": "queued", "lease_id": ""}',
                "lease_id must be a 36-character hyphenated lower-case UUID.",
                InvalidArgumentError,
            ),
            id="empty-lease-id",
        ),
        pytest.param(
            _Malformed200Case(
                json.dumps({"pocket": "queued", "lease_id": VALID_UUIDV7.upper()}).encode("utf-8"),
                "lease_id must be a 36-character hyphenated lower-case UUID.",
                InvalidArgumentError,
            ),
            id="uppercase-lease-id",
        ),
        pytest.param(
            _Malformed200Case(
                json.dumps({"pocket": "queued", "lease_id": VALID_UUIDV7.replace("-", "")}).encode(
                    "utf-8"
                ),
                "lease_id must be a 36-character hyphenated lower-case UUID.",
                InvalidArgumentError,
            ),
            id="unhyphenated-lease-id",
        ),
        pytest.param(
            _Malformed200Case(
                b'{"pocket": "queued", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ag"}',
                "lease_id must be a 36-character hyphenated lower-case UUID.",
                InvalidArgumentError,
            ),
            id="non-hex-lease-id",
        ),
        pytest.param(
            _Malformed200Case(
                json.dumps({"pocket": "queued", "lease_id": f"{VALID_UUIDV7}\n"}).encode("utf-8"),
                "lease_id must be a 36-character hyphenated lower-case UUID.",
                InvalidArgumentError,
            ),
            id="trailing-newline-lease-id",
        ),
        pytest.param(
            _Malformed200Case(
                b'{"pocket": "queued", "lease_id": 123}',
                "Expected string field 'lease_id'",
            ),
            id="int-lease-id",
        ),
        pytest.param(
            _Malformed200Case(
                b'{"pocket": "queued", "lease_id": null}',
                "Expected string field 'lease_id'",
            ),
            id="null-lease-id",
        ),
        pytest.param(
            _Malformed200Case(
                json.dumps({"pocket": "queued", "lease_id": OTHER_UUIDV7}).encode("utf-8"),
                (
                    "Mismatched lease_id in HTTP 200 release response: "
                    f"expected {VALID_UUIDV7!r}, got {OTHER_UUIDV7!r}."
                ),
            ),
            id="mismatched-lease-id",
        ),
        pytest.param(
            _Malformed200Case(b"", "Expected JSON object", json.JSONDecodeError),
            id="empty-body",
        ),
        pytest.param(
            _Malformed200Case(b"not-json", "Expected JSON object", json.JSONDecodeError),
            id="not-json",
        ),
        pytest.param(
            _Malformed200Case(b"[]", "Expected JSON object"),
            id="json-array",
        ),
        pytest.param(
            _Malformed200Case(
                b"\xff\xfe",
                "Expected valid UTF-8 JSON object",
                UnicodeDecodeError,
            ),
            id="invalid-utf8",
        ),
        pytest.param(
            _Malformed200Case(
                f'{{"pocket": "queued", "lease_id": "{VALID_UUIDV7}", "x": NaN}}'.encode(),
                "Expected JSON object",
                ValueError,
            ),
            id="nan",
        ),
        pytest.param(
            _Malformed200Case(
                f'{{"pocket": "queued", "lease_id": "{VALID_UUIDV7}", "x": Infinity}}'.encode(),
                "Expected JSON object",
                ValueError,
            ),
            id="infinity",
        ),
        pytest.param(
            _Malformed200Case(
                f'{{"pocket": "queued", "lease_id": "{VALID_UUIDV7}", "x": -Infinity}}'.encode(),
                "Expected JSON object",
                ValueError,
            ),
            id="neg-infinity",
        ),
    ],
)
async def test_release_malformed_200_fails_closed_after_single_post(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    case: _Malformed200Case,
) -> None:
    """Malformed, pre-T51, or mismatched HTTP 200 `release` replies raise `ProtocolError`."""
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTP_OK,
        content=case.body_bytes,
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.release(VALID_UUIDV7, "consumer-1")

    _assert_single_post(respx2_router)
    assert exc_info.value.status_code == HTTP_OK
    assert case.expected_reason in str(exc_info.value)
    if case.expected_cause is None:
        assert exc_info.value.__cause__ is None
    else:
        assert type(exc_info.value.__cause__) is case.expected_cause
    expected = snapshot(
        {
            "pre-t51-queued-missing-lease-id": """\
raised| ProtocolError: Expected string field 'lease_id' in HTTP 200 response.
status_code| 200
body_excerpt| '{"pocket": "queued"}'
cause| None
""",
            "pre-t51-idle-missing-lease-id": """\
raised| ProtocolError: Expected string field 'lease_id' in HTTP 200 response.
status_code| 200
body_excerpt| '{"pocket": "idle"}'
cause| None
""",
            "missing-pocket": """\
raised| ProtocolError: Expected string field 'pocket' in HTTP 200 response.
status_code| 200
body_excerpt| '{"lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab"}'
cause| None
""",
            "unknown-pocket-parked": """\
raised| ProtocolError: Unknown value 'parked' for enum field 'pocket' in HTTP 200 response.
status_code| 200
body_excerpt| '{"pocket": "parked", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab"}'
cause| ValueError
""",
            "unknown-pocket-leased": """\
raised| ProtocolError: Unknown value 'leased' for enum field 'pocket' in HTTP 200 response.
status_code| 200
body_excerpt| '{"pocket": "leased", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab"}'
cause| ValueError
""",
            "empty-pocket": """\
raised| ProtocolError: Unknown value '' for enum field 'pocket' in HTTP 200 response.
status_code| 200
body_excerpt| '{"pocket": "", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab"}'
cause| ValueError
""",
            "int-pocket": """\
raised| ProtocolError: Expected string field 'pocket' in HTTP 200 response.
status_code| 200
body_excerpt| '{"pocket": 123, "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab"}'
cause| None
""",
            "null-pocket": """\
raised| ProtocolError: Expected string field 'pocket' in HTTP 200 response.
status_code| 200
body_excerpt| '{"pocket": null, "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab"}'
cause| None
""",
            "empty-lease-id": """\
raised| ProtocolError: lease_id must be a 36-character hyphenated lower-case UUID.
status_code| 200
body_excerpt| '{"pocket": "queued", "lease_id": ""}'
cause| InvalidArgumentError
""",
            "uppercase-lease-id": """\
raised| ProtocolError: lease_id must be a 36-character hyphenated lower-case UUID.
status_code| 200
body_excerpt| '{"pocket": "queued", "lease_id": "01960C90-7C4E-7B2A-9A1B-1234567890AB"}'
cause| InvalidArgumentError
""",
            "unhyphenated-lease-id": """\
raised| ProtocolError: lease_id must be a 36-character hyphenated lower-case UUID.
status_code| 200
body_excerpt| '{"pocket": "queued", "lease_id": "01960c907c4e7b2a9a1b1234567890ab"}'
cause| InvalidArgumentError
""",
            "non-hex-lease-id": """\
raised| ProtocolError: lease_id must be a 36-character hyphenated lower-case UUID.
status_code| 200
body_excerpt| '{"pocket": "queued", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ag"}'
cause| InvalidArgumentError
""",
            "trailing-newline-lease-id": """\
raised| ProtocolError: lease_id must be a 36-character hyphenated lower-case UUID.
status_code| 200
body_excerpt| '{"pocket": "queued", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab\\\\n"}'
cause| InvalidArgumentError
""",
            "int-lease-id": """\
raised| ProtocolError: Expected string field 'lease_id' in HTTP 200 response.
status_code| 200
body_excerpt| '{"pocket": "queued", "lease_id": 123}'
cause| None
""",
            "null-lease-id": """\
raised| ProtocolError: Expected string field 'lease_id' in HTTP 200 response.
status_code| 200
body_excerpt| '{"pocket": "queued", "lease_id": null}'
cause| None
""",
            "mismatched-lease-id": """\
raised| ProtocolError: Mismatched lease_id in HTTP 200 release response: expected
...|  '01960c90-7c4e-7b2a-9a1b-1234567890ab', got '01960c90-7c4e-7b2a-9a1b-ffffffffffff'.
status_code| 200
body_excerpt| '{"pocket": "queued", "lease_id": "01960c90-7c4e-7b2a-9a1b-ffffffffffff"}'
cause| None
""",
            "empty-body": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| None
cause| JSONDecodeError
""",
            "not-json": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| 'not-json'
cause| JSONDecodeError
""",
            "json-array": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '[]'
cause| None
""",
            "invalid-utf8": """\
raised| ProtocolError: Expected valid UTF-8 JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '��'
cause| UnicodeDecodeError
""",
            "nan": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"pocket": "queued", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "x":
...|  NaN}'
cause| ValueError
""",
            "infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"pocket": "queued", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "x":
...|  Infinity}'
cause| ValueError
""",
            "neg-infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"pocket": "queued", "lease_id": "01960c90-7c4e-7b2a-9a1b-1234567890ab", "x":
...|  -Infinity}'
cause| ValueError
""",
        }
    )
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
    expected = snapshot(
        {
            "201-created-renew": """\
raised| ProtocolError: Expected string field 'error' in HTTP 201 response.
status_code| 201
body_excerpt| '{}'
cause| None
""",
            "201-created-release": """\
raised| ProtocolError: Expected string field 'error' in HTTP 201 response.
status_code| 201
body_excerpt| '{}'
cause| None
""",
            "204-no-content-renew": """\
raised| ProtocolError: Expected JSON object in HTTP 204 response body.
status_code| 204
body_excerpt| None
cause| JSONDecodeError
""",
            "204-no-content-release": """\
raised| ProtocolError: Expected JSON object in HTTP 204 response body.
status_code| 204
body_excerpt| None
cause| JSONDecodeError
""",
            "307-redirect-not-followed-renew": """\
raised| ProtocolError: Expected JSON object in HTTP 307 response body.
status_code| 307
body_excerpt| None
cause| JSONDecodeError
""",
            "307-redirect-not-followed-release": """\
raised| ProtocolError: Expected JSON object in HTTP 307 response body.
status_code| 307
body_excerpt| None
cause| JSONDecodeError
""",
            "404-empty-renew": """\
raised| ProtocolError: Expected JSON object in HTTP 404 response body.
status_code| 404
body_excerpt| None
cause| JSONDecodeError
""",
            "404-empty-release": """\
raised| ProtocolError: Expected JSON object in HTTP 404 response body.
status_code| 404
body_excerpt| None
cause| JSONDecodeError
""",
            "414-uri-too-long-renew": """\
raised| ProtocolError: Expected JSON object in HTTP 414 response body.
status_code| 414
body_excerpt| 'URI Too Long'
cause| JSONDecodeError
""",
            "414-uri-too-long-release": """\
raised| ProtocolError: Expected JSON object in HTTP 414 response body.
status_code| 414
body_excerpt| 'URI Too Long'
cause| JSONDecodeError
""",
            "500-internal-renew": """\
raised| ProtocolError: Expected JSON object in HTTP 500 response body.
status_code| 500
body_excerpt| 'boom'
cause| JSONDecodeError
""",
            "500-internal-release": """\
raised| ProtocolError: Expected JSON object in HTTP 500 response body.
status_code| 500
body_excerpt| 'boom'
cause| JSONDecodeError
""",
            "502-proxy-renew": """\
raised| ProtocolError: Expected JSON object in HTTP 502 response body.
status_code| 502
body_excerpt| 'bad gateway'
cause| JSONDecodeError
""",
            "502-proxy-release": """\
raised| ProtocolError: Expected JSON object in HTTP 502 response body.
status_code| 502
body_excerpt| 'bad gateway'
cause| JSONDecodeError
""",
            "unknown-refusal-code-renew": """\
raised| ProtocolError: Unexpected refusal pair (409, 'future_refusal_code') from service.
status_code| 409
body_excerpt| '{"error": "future_refusal_code", "message": "unmapped"}'
cause| None
""",
            "unknown-refusal-code-release": """\
raised| ProtocolError: Unexpected refusal pair (409, 'future_refusal_code') from service.
status_code| 409
body_excerpt| '{"error": "future_refusal_code", "message": "unmapped"}'
cause| None
""",
            "known-code-wrong-status-renew": """\
raised| ProtocolError: Unexpected refusal pair (400, 'lease_not_active') from service.
status_code| 400
body_excerpt| '{"error": "lease_not_active", "message": "wrong status"}'
cause| None
""",
            "known-code-wrong-status-release": """\
raised| ProtocolError: Unexpected refusal pair (400, 'lease_not_active') from service.
status_code| 400
body_excerpt| '{"error": "lease_not_active", "message": "wrong status"}'
cause| None
""",
        }
    )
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
    expected = snapshot(
        {
            "proxy-502-then-queued-409": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
raised| ProtocolError: Expected JSON object in HTTP 502 response body.
status_code| 502
body_excerpt| 'proxy timeout'
cause| JSONDecodeError
""",
            "malformed-200-then-queued-409": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
...|  (application/json)
sent| {"consumer_id":"consumer-1"}
raised| ProtocolError: Expected string field 'lease_id' in HTTP 200 response.
status_code| 200
body_excerpt| '{"pocket": "queued"}'
cause| None
""",
        }
    )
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
    expected = snapshot(
        {
            "bad-request-renew": """\
raised| BadRequestError: 400 bad_request: verbatim bad_request detail
status_code| 400
code| 'bad_request'
message| 'verbatim bad_request detail'
cause| None
""",
            "bad-request-release": """\
raised| BadRequestError: 400 bad_request: verbatim bad_request detail
status_code| 400
code| 'bad_request'
message| 'verbatim bad_request detail'
cause| None
""",
            "lease-not-active-renew": """\
raised| LeaseNotActiveError: 409 lease_not_active: verbatim lease_not_active detail
status_code| 409
code| 'lease_not_active'
message| 'verbatim lease_not_active detail'
cause| None
""",
            "lease-not-active-release": """\
raised| LeaseNotActiveError: 409 lease_not_active: verbatim lease_not_active detail
status_code| 409
code| 'lease_not_active'
message| 'verbatim lease_not_active detail'
cause| None
""",
            "lease-not-yours-renew": """\
raised| LeaseNotYoursError: 403 lease_not_yours: verbatim lease_not_yours detail
status_code| 403
code| 'lease_not_yours'
message| 'verbatim lease_not_yours detail'
cause| None
""",
            "lease-not-yours-release": """\
raised| LeaseNotYoursError: 403 lease_not_yours: verbatim lease_not_yours detail
status_code| 403
code| 'lease_not_yours'
message| 'verbatim lease_not_yours detail'
cause| None
""",
            "body-too-large-renew": """\
raised| BodyTooLargeError: 413 body_too_large: verbatim body_too_large detail
status_code| 413
code| 'body_too_large'
message| 'verbatim body_too_large detail'
cause| None
""",
            "body-too-large-release": """\
raised| BodyTooLargeError: 413 body_too_large: verbatim body_too_large detail
status_code| 413
code| 'body_too_large'
message| 'verbatim body_too_large detail'
cause| None
""",
            "request-timeout-renew": """\
raised| RequestTimeoutError: 408 request_timeout: verbatim request_timeout detail
status_code| 408
code| 'request_timeout'
message| 'verbatim request_timeout detail'
cause| None
""",
            "request-timeout-release": """\
raised| RequestTimeoutError: 408 request_timeout: verbatim request_timeout detail
status_code| 408
code| 'request_timeout'
message| 'verbatim request_timeout detail'
cause| None
""",
            "not-ready-renew": """\
raised| NotReadyError: 503 not_ready: verbatim not_ready detail
status_code| 503
code| 'not_ready'
message| 'verbatim not_ready detail'
cause| None
""",
            "not-ready-release": """\
raised| NotReadyError: 503 not_ready: verbatim not_ready detail
status_code| 503
code| 'not_ready'
message| 'verbatim not_ready detail'
cause| None
""",
            "record-not-held-renew": """\
raised| RecordNotHeldError: 404 record_not_held: verbatim record_not_held detail
status_code| 404
code| 'record_not_held'
message| 'verbatim record_not_held detail'
cause| None
""",
            "record-not-held-release": """\
raised| RecordNotHeldError: 404 record_not_held: verbatim record_not_held detail
status_code| 404
code| 'record_not_held'
message| 'verbatim record_not_held detail'
cause| None
""",
            "mark-conflict-renew": """\
raised| MarkConflictError: 409 mark_conflict: verbatim mark_conflict detail
status_code| 409
code| 'mark_conflict'
message| 'verbatim mark_conflict detail'
cause| None
""",
            "mark-conflict-release": """\
raised| MarkConflictError: 409 mark_conflict: verbatim mark_conflict detail
status_code| 409
code| 'mark_conflict'
message| 'verbatim mark_conflict detail'
cause| None
""",
            "equal-rank-renew": """\
raised| EqualRankError: 409 equal_rank: verbatim equal_rank detail
status_code| 409
code| 'equal_rank'
message| 'verbatim equal_rank detail'
cause| None
""",
            "equal-rank-release": """\
raised| EqualRankError: 409 equal_rank: verbatim equal_rank detail
status_code| 409
code| 'equal_rank'
message| 'verbatim equal_rank detail'
cause| None
""",
            "too-many-rows-renew": """\
raised| TooManyRowsError: 413 too_many_rows: verbatim too_many_rows detail
status_code| 413
code| 'too_many_rows'
message| 'verbatim too_many_rows detail'
cause| None
""",
            "too-many-rows-release": """\
raised| TooManyRowsError: 413 too_many_rows: verbatim too_many_rows detail
status_code| 413
code| 'too_many_rows'
message| 'verbatim too_many_rows detail'
cause| None
""",
            "payload-too-large-renew": """\
raised| PayloadTooLargeError: 413 payload_too_large: verbatim payload_too_large detail
status_code| 413
code| 'payload_too_large'
message| 'verbatim payload_too_large detail'
cause| None
""",
            "payload-too-large-release": """\
raised| PayloadTooLargeError: 413 payload_too_large: verbatim payload_too_large detail
status_code| 413
code| 'payload_too_large'
message| 'verbatim payload_too_large detail'
cause| None
""",
        }
    )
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
    expected = snapshot(
        {
            "connect-error-renew": """\
raised| TransportError: HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew: connection refused
cause| ConnectError
""",
            "connect-error-release": """\
raised| TransportError: HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release: connection refused
cause| ConnectError
""",
            "read-error-renew": """\
raised| TransportError: HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew: connection reset
cause| ReadError
""",
            "read-error-release": """\
raised| TransportError: HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release: connection reset
cause| ReadError
""",
            "read-timeout-renew": """\
raised| TransportTimeoutError: HTTP transport timeout during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew: read timed out
cause| ReadTimeout
""",
            "read-timeout-release": """\
raised| TransportTimeoutError: HTTP transport timeout during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release: read timed out
cause| ReadTimeout
""",
            "write-timeout-renew": """\
raised| TransportTimeoutError: HTTP transport timeout during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew: write timed out
cause| WriteTimeout
""",
            "write-timeout-release": """\
raised| TransportTimeoutError: HTTP transport timeout during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release: write timed out
cause| WriteTimeout
""",
        }
    )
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
    expected = snapshot(
        {
            "owned-renew": """\
raised| ClientClosedError: PachinkoClient transport has been closed.
cause| ReadError
""",
            "owned-release": """\
raised| ClientClosedError: PachinkoClient transport has been closed.
cause| ReadError
""",
            "supplied-renew": """\
raised| ClientClosedError: Supplied httpx2.AsyncClient has been closed.
cause| ReadError
""",
            "supplied-release": """\
raised| ClientClosedError: Supplied httpx2.AsyncClient has been closed.
cause| ReadError
""",
        }
    )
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
