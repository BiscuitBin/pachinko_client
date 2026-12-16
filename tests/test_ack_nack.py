# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Library tests for `MarkResult`, `PachinkoClient.ack`, and `PachinkoClient.nack`."""

import inspect
import json
from dataclasses import FrozenInstanceError, dataclass
from http import HTTPStatus
from typing import Literal, cast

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
    MarkResult,
    NotReadyError,
    PachinkoClient,
    ProtocolError,
    PullTimeoutError,
    RecordNotHeldError,
    RefusalError,
    RequestTimeoutError,
    TransportError,
    TransportTimeoutError,
)
from snapshot_views import case_name, error_view, request_view

BASE_URL = "http://pachinko.invalid"
PREFIX_BASE_URL = "http://pachinko.invalid/api/v1"
VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"
VALID_UUIDV4 = "550e8400-e29b-41d4-a716-446655440000"
ODD_VARIANT_UUID = "01960c90-7c4e-7b2a-0a1b-1234567890ab"
EXPIRES_AT = 1_700_000_000_000
EXPIRES_AT_NEXT = 1_700_000_060_000
EXPECTED_TWO_CALLS = 2

MarkAction = Literal["ack", "nack"]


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
    expected_status: HTTPStatus


async def _call_mark(
    client: PachinkoClient,
    action: MarkAction,
    lease_id: LeaseId | str,
    consumer_id: str,
    record_key: str,
) -> MarkResult:
    """Invoke `client.ack` or `client.nack` by action name."""
    if action == "ack":
        return await client.ack(lease_id, consumer_id, record_key)
    return await client.nack(lease_id, consumer_id, record_key)


def _assert_mark_body(
    request: httpx2.Request,
    *,
    consumer_id: str,
    record_key: str,
) -> None:
    """Assert decoded request body is strictly the two-key JSON object without `pocket_key`."""
    decoded: object = json.loads(request.content.decode("utf-8"))
    assert isinstance(decoded, dict)
    assert set(decoded.keys()) == {"consumer_id", "record_key"}
    assert decoded == {"consumer_id": consumer_id, "record_key": record_key}
    assert type(decoded["consumer_id"]) is str
    assert type(decoded["record_key"]) is str


def test_mark_result_is_frozen_slotted_and_documents_service_clock() -> None:
    """`MarkResult` is a frozen, slotted dataclass with `expires_at: int` and clock docstring."""
    result = MarkResult(expires_at=EXPIRES_AT)
    assert result == MarkResult(expires_at=EXPIRES_AT)
    assert result.expires_at == EXPIRES_AT
    assert not hasattr(result, "__dict__")

    def _mutate(obj: object, field: str, value: object) -> None:
        setattr(obj, field, value)

    with pytest.raises(FrozenInstanceError):
        _mutate(result, "expires_at", 0)

    doc = MarkResult.__doc__
    assert doc is not None
    assert "expires_at" in doc
    assert "monotonic" in doc
    assert "wall" in doc


@pytest.mark.parametrize("action", ["ack", "nack"])
def test_ack_and_nack_signatures_and_docstrings(action: MarkAction) -> None:
    """`ack` and `nack` take strictly 3 required positional-or-keyword args and document rules."""
    method = getattr(PachinkoClient, action)
    sig = inspect.signature(method)
    assert list(sig.parameters) == ["self", "lease_id", "consumer_id", "record_key"]
    assert "pocket_key" not in sig.parameters
    for name in ("lease_id", "consumer_id", "record_key"):
        param = sig.parameters[name]
        assert param.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
        assert param.default is inspect.Parameter.empty

    doc = method.__doc__
    assert doc is not None
    normalized = " ".join(doc.split())
    assert f"POST /leases/{{lease_id}}/{action}" in normalized
    assert "expires_at" in normalized
    assert "MarkConflictError" in normalized
    assert "LeaseNotActiveError" in normalized
    assert "RequestTimeoutError" in normalized
    assert "TransportError" in normalized
    assert "TransportTimeoutError" in normalized
    assert "ProtocolError" in normalized
    assert "ClientClosedError" in normalized
    assert "changes and resets nothing" in normalized
    assert "same value" in normalized
    assert "nothing telling a repeat from a first mark" in normalized
    assert "never retried automatically" in normalized
    assert "monotonic" in normalized


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    ("response_json", "expected_expires_at"),
    [
        pytest.param({"expires_at": EXPIRES_AT}, EXPIRES_AT, id="standard"),
        pytest.param({"expires_at": 0}, 0, id="zero-boundary"),
        pytest.param(
            {"expires_at": EXPIRES_AT, "extra_future_field": "ignored"},
            EXPIRES_AT,
            id="extra-field-ignored",
        ),
    ],
)
async def test_ack_and_nack_decode_post_t51_response_and_send_exact_body(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    response_json: dict[str, object],
    expected_expires_at: int,
) -> None:
    """`ack` and `nack` send exact two-key JSON body and decode `200 {"expires_at": <int>}`."""
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").respond(
        HTTPStatus.OK,
        json=response_json,
    )

    async with PachinkoClient(BASE_URL) as client:
        result = await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")

    assert result == MarkResult(expires_at=expected_expires_at)
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    sent = route.calls[0].request
    assert sent.method == "POST"
    assert sent.url.raw_path == f"/leases/{VALID_UUIDV7}/{action}".encode("ascii")
    _assert_mark_body(sent, consumer_id="consumer-1", record_key="rec-1")
    expected_req = snapshot(
        {
            "standard-ack": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
""",
            "standard-nack": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
""",
            "zero-boundary-ack": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
""",
            "zero-boundary-nack": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
""",
            "extra-field-ignored-ack": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
""",
            "extra-field-ignored-nack": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":"rec-1"}
""",
        }
    )
    assert request_view(respx2_router.calls) == expected_req[case_name(request)]


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    "lease_id_raw",
    [
        pytest.param(VALID_UUIDV7, id="uuidv7"),
        pytest.param(VALID_UUIDV4, id="uuidv4"),
        pytest.param(ODD_VARIANT_UUID, id="odd-variant"),
    ],
)
@pytest.mark.parametrize("pass_as_object", [True, False], ids=["LeaseId", "str"])
async def test_ack_and_nack_accept_every_lease_id_held_by_batch(
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    lease_id_raw: str,
    *,
    pass_as_object: bool,
) -> None:
    """Every `Batch` `lease_id` (UUIDv7, UUIDv4, odd variant) works as `LeaseId` or `str`."""
    pull_route = respx2_router.post(f"{BASE_URL}/consumers/consumer-1/pull").respond(
        HTTPStatus.OK,
        json={
            "outcome": "batch",
            "lease_id": lease_id_raw,
            "pocket_key": "orders",
            "expires_at": EXPIRES_AT,
            "records": [{"record_key": "rec-1", "rank": 1, "payload": ""}],
        },
    )
    mark_route = respx2_router.post(f"{BASE_URL}/leases/{lease_id_raw}/{action}").respond(
        HTTPStatus.OK,
        json={"expires_at": EXPIRES_AT_NEXT},
    )

    async with PachinkoClient(BASE_URL) as client:
        pulled = await client.pull("consumer-1", 1)
        assert isinstance(pulled, Batch)
        lease_arg: LeaseId | str = pulled.lease_id if pass_as_object else str(pulled.lease_id)
        result = await _call_mark(client, action, lease_arg, "consumer-1", "rec-1")

    assert result == MarkResult(expires_at=EXPIRES_AT_NEXT)
    assert pull_route.call_count == 1
    assert mark_route.call_count == 1
    assert mark_route.calls[0].request.url.raw_path == f"/leases/{lease_id_raw}/{action}".encode(
        "ascii"
    )
    _assert_mark_body(mark_route.calls[0].request, consumer_id="consumer-1", record_key="rec-1")


@dataclass(frozen=True, slots=True)
class _BodyPair:
    consumer_id: str
    record_key: str


@dataclass(frozen=True, slots=True)
class _ClientTarget:
    base_url: str
    expected_prefix: str
    owns_client: bool


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    "pair",
    [
        pytest.param(_BodyPair("consumer-1", ""), id="empty-record-key"),
        pytest.param(
            _BodyPair("consumer/1 %?#+. ..", "rec/1 %?#+. .."),
            id="special-chars-unencoded",
        ),
        pytest.param(_BodyPair("é/日本語", "é/日本語"), id="non-ascii-utf8-unencoded"),
    ],
)
@pytest.mark.parametrize(
    "target",
    [
        pytest.param(_ClientTarget(BASE_URL, "", owns_client=True), id="owned-root"),
        pytest.param(
            _ClientTarget(PREFIX_BASE_URL, "/api/v1", owns_client=False),
            id="supplied-prefix",
        ),
    ],
)
async def test_ack_and_nack_allow_empty_record_key_and_send_json_fields_unencoded(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    pair: _BodyPair,
    target: _ClientTarget,
) -> None:
    """`record_key == ""` is accepted and JSON body identifiers travel unencoded."""
    route = respx2_router.post(f"{target.base_url}/leases/{VALID_UUIDV7}/{action}").respond(
        HTTPStatus.OK,
        json={"expires_at": EXPIRES_AT},
    )

    if target.owns_client:
        async with PachinkoClient(target.base_url) as client:
            result = await _call_mark(
                client,
                action,
                LeaseId(VALID_UUIDV7),
                pair.consumer_id,
                pair.record_key,
            )
    else:
        async with (
            httpx2.AsyncClient(base_url="http://ignored.invalid") as supplied,
            PachinkoClient(target.base_url, http_client=supplied) as client,
        ):
            result = await _call_mark(
                client,
                action,
                LeaseId(VALID_UUIDV7),
                pair.consumer_id,
                pair.record_key,
            )

    assert result == MarkResult(expires_at=EXPIRES_AT)
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    sent = route.calls[0].request
    assert sent.url.raw_path == f"{target.expected_prefix}/leases/{VALID_UUIDV7}/{action}".encode(
        "ascii"
    )
    _assert_mark_body(sent, consumer_id=pair.consumer_id, record_key=pair.record_key)
    expected_req = snapshot(
        {
            "owned-root-empty-record-key-ack": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":""}
""",
            "owned-root-empty-record-key-nack": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":""}
""",
            "owned-root-special-chars-unencoded-ack": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer/1 %?#+. ..","record_key":"rec/1 %?#+. .."}
""",
            "owned-root-special-chars-unencoded-nack": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer/1 %?#+. ..","record_key":"rec/1 %?#+. .."}
""",
            "owned-root-non-ascii-utf8-unencoded-ack": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"é/日本語","record_key":"é/日本語"}
""",
            "owned-root-non-ascii-utf8-unencoded-nack": """\
sent| POST http://pachinko.invalid/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"é/日本語","record_key":"é/日本語"}
""",
            "supplied-prefix-empty-record-key-ack": """\
sent| POST http://pachinko.invalid/api/v1/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":""}
""",
            "supplied-prefix-empty-record-key-nack": """\
sent| POST http://pachinko.invalid/api/v1/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer-1","record_key":""}
""",
            "supplied-prefix-special-chars-unencoded-ack": """\
sent| POST http://pachinko.invalid/api/v1/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"consumer/1 %?#+. ..","record_key":"rec/1 %?#+. .."}
""",
            "supplied-prefix-special-chars-unencoded-nack": """\
sent| POST http://pachinko.invalid/api/v1/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"consumer/1 %?#+. ..","record_key":"rec/1 %?#+. .."}
""",
            "supplied-prefix-non-ascii-utf8-unencoded-ack": """\
sent| POST http://pachinko.invalid/api/v1/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack
...|  (application/json)
sent| {"consumer_id":"é/日本語","record_key":"é/日本語"}
""",
            "supplied-prefix-non-ascii-utf8-unencoded-nack": """\
sent| POST http://pachinko.invalid/api/v1/leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack
...|  (application/json)
sent| {"consumer_id":"é/日本語","record_key":"é/日本語"}
""",
        }
    )
    assert request_view(respx2_router.calls) == expected_req[case_name(request)]


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    "charset",
    ["latin-1", "utf-16", "hex"],
)
async def test_ack_and_nack_decode_200_strictly_as_utf8_ignoring_charset_header(
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    charset: str,
) -> None:
    """Valid UTF-8 JSON bytes on 200 decode strictly as UTF-8 regardless of `charset=` header."""
    raw = json.dumps({"expires_at": EXPIRES_AT, "note": "é/日本語"}).encode("utf-8")
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").respond(
        HTTPStatus.OK,
        content=raw,
        headers={"Content-Type": f"application/json; charset={charset}"},
    )

    async with PachinkoClient(BASE_URL) as client:
        result = await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")

    assert result == MarkResult(expires_at=EXPIRES_AT)
    assert route.call_count == 1


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    ("first_expiry", "second_expiry"),
    [
        pytest.param(EXPIRES_AT, EXPIRES_AT_NEXT, id="advancing-expiry"),
        pytest.param(EXPIRES_AT, EXPIRES_AT, id="equal-expiry"),
    ],
)
async def test_repeat_ack_and_nack_through_one_client_both_return_mark_result(
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    first_expiry: int,
    second_expiry: int,
) -> None:
    """Sending the same `ack` or `nack` twice via one client returns `MarkResult` both times."""
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").mock(
        side_effect=[
            httpx2.Response(HTTPStatus.OK, json={"expires_at": first_expiry}),
            httpx2.Response(HTTPStatus.OK, json={"expires_at": second_expiry}),
        ]
    )

    async with PachinkoClient(BASE_URL) as client:
        first = await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")
        second = await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")

    assert first == MarkResult(expires_at=first_expiry)
    assert second == MarkResult(expires_at=second_expiry)
    assert route.call_count == EXPECTED_TWO_CALLS
    assert respx2_router.calls.call_count == EXPECTED_TWO_CALLS
    _assert_mark_body(route.calls[0].request, consumer_id="consumer-1", record_key="rec-1")
    _assert_mark_body(route.calls[1].request, consumer_id="consumer-1", record_key="rec-1")


@pytest.mark.parametrize("action", ["ack", "nack"])
async def test_ack_and_nack_cancel_promptly_when_caller_scope_cancelled_in_flight(
    respx2_router: respx2.MockRouter,
    action: MarkAction,
) -> None:
    """Cancelling an in-flight `ack` or `nack` ends promptly (unshielded) and allows retry."""
    entered = anyio.Event()
    release = anyio.Event()
    done = anyio.Event()
    attempts = 0

    async def _handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            entered.set()
            await release.wait()
        return httpx2.Response(HTTPStatus.OK, json={"expires_at": EXPIRES_AT})

    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").mock(
        side_effect=_handler
    )

    async with PachinkoClient(BASE_URL) as client:
        call_scope = anyio.CancelScope()

        async def _in_flight() -> None:
            try:
                with call_scope:
                    await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")
            finally:
                done.set()

        async with anyio.create_task_group() as tg:
            tg.start_soon(_in_flight)
            try:
                await entered.wait()
                call_scope.cancel()
                with anyio.move_on_after(1.0) as wait_scope:
                    await done.wait()
            finally:
                release.set()

        assert not wait_scope.cancelled_caught
        assert call_scope.cancelled_caught is True
        assert attempts == 1

        retried = await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")

    assert retried == MarkResult(expires_at=EXPIRES_AT)
    assert attempts == EXPECTED_TWO_CALLS
    # respx2 does not record the cancelled first call, so only the completed retry is counted.
    assert route.call_count == 1


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize("lifecycle", ["unentered", "closed", "supplied-closed"])
async def test_ack_and_nack_check_open_client_before_validating_arguments(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    lifecycle: str,
) -> None:
    """Unentered, closed, or closed-supplied clients raise `ClientClosedError` first."""
    if lifecycle == "unentered":
        client = PachinkoClient(BASE_URL)
        with pytest.raises(ClientClosedError) as exc_info:
            await _call_mark(client, action, "not-a-uuid", "", "\ud800")
    elif lifecycle == "closed":
        async with PachinkoClient(BASE_URL) as client:
            pass
        with pytest.raises(ClientClosedError) as exc_info:
            await _call_mark(client, action, "not-a-uuid", "", "\ud800")
    else:
        async with (
            httpx2.AsyncClient() as supplied,
            PachinkoClient(BASE_URL, http_client=supplied) as client,
        ):
            await supplied.aclose()
            with pytest.raises(ClientClosedError) as exc_info:
                await _call_mark(client, action, "not-a-uuid", "", "\ud800")

    assert respx2_router.calls.call_count == 0
    expected_err = snapshot(
        {
            "unentered-ack": """\
raised| ClientClosedError: PachinkoClient must be entered as an async context manager and not
...|  closed.
cause| None
""",
            "unentered-nack": """\
raised| ClientClosedError: PachinkoClient must be entered as an async context manager and not
...|  closed.
cause| None
""",
            "closed-ack": """\
raised| ClientClosedError: PachinkoClient must be entered as an async context manager and not
...|  closed.
cause| None
""",
            "closed-nack": """\
raised| ClientClosedError: PachinkoClient must be entered as an async context manager and not
...|  closed.
cause| None
""",
            "supplied-closed-ack": """\
raised| ClientClosedError: Supplied httpx2.AsyncClient has been closed.
cause| None
""",
            "supplied-closed-nack": """\
raised| ClientClosedError: Supplied httpx2.AsyncClient has been closed.
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected_err[case_name(request)]


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    "bad_lease_id",
    [
        pytest.param("", id="empty"),
        pytest.param("01960C90-7C4E-7B2A-9A1B-1234567890AB", id="uppercase"),
        pytest.param("01960c90-7C4e-7b2a-9a1b-1234567890ab", id="mixed-case"),
        pytest.param("01960c907c4e7b2a9a1b1234567890ab", id="unhyphenated"),
        pytest.param("01960c90-7c4e7b2a-9a1b-1234567890ab-", id="wrong-hyphens"),
        pytest.param("01960c90-7c4e-7b2a-9a1b-1234567890ag", id="non-hex"),
        pytest.param(f"{VALID_UUIDV7}\n", id="trailing-newline"),
        pytest.param("01960c90-7c4e-7b2a-9a1b-1234567890a", id="too-short"),
        pytest.param("01960c90-7c4e-7b2a-9a1b-1234567890abc", id="too-long"),
        pytest.param(cast("str", 123), id="non-str-int"),
        pytest.param(cast("str", None), id="non-str-none"),
    ],
)
async def test_ack_and_nack_reject_malformed_lease_id_before_sending(
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    bad_lease_id: str,
) -> None:
    """Malformed `lease_id` shapes raise `InvalidArgumentError` before any request is sent."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await _call_mark(client, action, bad_lease_id, "consumer-1", "rec-1")

    assert respx2_router.calls.call_count == 0
    assert error_view(exc_info.value) == snapshot("""\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""")


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize("pass_as_object", [True, False], ids=["LeaseId", "str"])
async def test_ack_and_nack_send_valid_shape_uuidv4_and_map_409_lease_not_active(
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    *,
    pass_as_object: bool,
) -> None:
    """Well-formed non-v7 UUIDv4 passes client shape check and maps 409 `lease_not_active`."""
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV4}/{action}").respond(
        HTTPStatus.CONFLICT,
        json={"error": "lease_not_active", "message": "lease is not active"},
    )
    lease_arg: LeaseId | str = LeaseId(VALID_UUIDV4) if pass_as_object else VALID_UUIDV4

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(LeaseNotActiveError) as exc_info:
            await _call_mark(client, action, lease_arg, "consumer-1", "rec-1")

    assert type(exc_info.value) is LeaseNotActiveError
    assert exc_info.value.status_code == HTTPStatus.CONFLICT
    assert exc_info.value.code == "lease_not_active"
    assert exc_info.value.message == "lease is not active"
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    assert error_view(exc_info.value) == snapshot("""\
raised| LeaseNotActiveError: 409 lease_not_active: lease is not active
status_code| 409
code| 'lease_not_active'
message| 'lease is not active'
cause| None
""")


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    ("consumer_id", "record_key"),
    [
        pytest.param("", "rec-1", id="empty-consumer-id"),
        pytest.param("\ud800", "rec-1", id="surrogate-consumer-id"),
        pytest.param(cast("str", 123), "rec-1", id="non-str-consumer-id"),
        pytest.param(cast("str", None), "rec-1", id="none-consumer-id"),
        pytest.param("consumer-1", "\ud800", id="surrogate-record-key"),
        pytest.param("consumer-1", cast("str", 123), id="non-str-record-key"),
        pytest.param("consumer-1", cast("str", None), id="none-record-key"),
        pytest.param("consumer-1", cast("str", b"raw"), id="bytes-record-key"),
    ],
)
async def test_ack_and_nack_reject_invalid_consumer_id_and_record_key_before_sending(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    consumer_id: str,
    record_key: str,
) -> None:
    """Invalid `consumer_id` or `record_key` raises `InvalidArgumentError` with 0 calls."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError) as exc_info:
            await _call_mark(client, action, VALID_UUIDV7, consumer_id, record_key)

    assert respx2_router.calls.call_count == 0
    expected_err = snapshot(
        {
            "empty-consumer-id-ack": """\
raised| InvalidArgumentError: consumer_id must not be empty.
cause| None
""",
            "empty-consumer-id-nack": """\
raised| InvalidArgumentError: consumer_id must not be empty.
cause| None
""",
            "surrogate-consumer-id-ack": """\
raised| InvalidArgumentError: consumer_id must be valid UTF-8 without lone surrogates.
cause| UnicodeEncodeError
""",
            "surrogate-consumer-id-nack": """\
raised| InvalidArgumentError: consumer_id must be valid UTF-8 without lone surrogates.
cause| UnicodeEncodeError
""",
            "non-str-consumer-id-ack": """\
raised| InvalidArgumentError: consumer_id must be a str.
cause| None
""",
            "non-str-consumer-id-nack": """\
raised| InvalidArgumentError: consumer_id must be a str.
cause| None
""",
            "none-consumer-id-ack": """\
raised| InvalidArgumentError: consumer_id must be a str.
cause| None
""",
            "none-consumer-id-nack": """\
raised| InvalidArgumentError: consumer_id must be a str.
cause| None
""",
            "surrogate-record-key-ack": """\
raised| InvalidArgumentError: record_key must be valid UTF-8 without lone surrogates.
cause| UnicodeEncodeError
""",
            "surrogate-record-key-nack": """\
raised| InvalidArgumentError: record_key must be valid UTF-8 without lone surrogates.
cause| UnicodeEncodeError
""",
            "non-str-record-key-ack": """\
raised| InvalidArgumentError: record_key must be a str.
cause| None
""",
            "non-str-record-key-nack": """\
raised| InvalidArgumentError: record_key must be a str.
cause| None
""",
            "none-record-key-ack": """\
raised| InvalidArgumentError: record_key must be a str.
cause| None
""",
            "none-record-key-nack": """\
raised| InvalidArgumentError: record_key must be a str.
cause| None
""",
            "bytes-record-key-ack": """\
raised| InvalidArgumentError: record_key must be a str.
cause| None
""",
            "bytes-record-key-nack": """\
raised| InvalidArgumentError: record_key must be a str.
cause| None
""",
        }
    )
    assert error_view(exc_info.value) == expected_err[case_name(request)]


PROTOCOL_FAILURE_CASES: list[_ProtocolFailureCase] = [
    _ProtocolFailureCase(
        "pre-t51-acked",
        httpx2.Response(HTTPStatus.OK, json={"outcome": "acked"}),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "pre-t51-nacked",
        httpx2.Response(HTTPStatus.OK, json={"outcome": "nacked"}),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "unknown-outcome",
        httpx2.Response(HTTPStatus.OK, json={"outcome": "unknown"}),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "missing-expires-at",
        httpx2.Response(HTTPStatus.OK, json={}),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "negative-expires-at",
        httpx2.Response(HTTPStatus.OK, json={"expires_at": -1}),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "bool-true-expires-at",
        httpx2.Response(HTTPStatus.OK, json={"expires_at": True}),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "bool-false-expires-at",
        httpx2.Response(HTTPStatus.OK, json={"expires_at": False}),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "float-expires-at",
        httpx2.Response(HTTPStatus.OK, json={"expires_at": 1.5}),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "str-expires-at",
        httpx2.Response(HTTPStatus.OK, json={"expires_at": "1700000000000"}),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "null-expires-at",
        httpx2.Response(HTTPStatus.OK, json={"expires_at": None}),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "200-empty-body",
        httpx2.Response(HTTPStatus.OK, content=b""),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "200-not-json",
        httpx2.Response(HTTPStatus.OK, content=b"not-json"),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "200-json-array",
        httpx2.Response(HTTPStatus.OK, json=[EXPIRES_AT]),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "200-invalid-utf8",
        httpx2.Response(
            HTTPStatus.OK,
            content=b'{"expires_at": 1, "extra": "\xe9"}',
            headers={"Content-Type": "application/json; charset=latin-1"},
        ),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "200-json-nan",
        httpx2.Response(HTTPStatus.OK, content=b'{"expires_at": NaN}'),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "200-json-infinity",
        httpx2.Response(HTTPStatus.OK, content=b'{"expires_at": Infinity}'),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "200-json-neg-infinity",
        httpx2.Response(HTTPStatus.OK, content=b'{"expires_at": -Infinity}'),
        HTTPStatus.OK,
    ),
    _ProtocolFailureCase(
        "status-204",
        httpx2.Response(HTTPStatus.NO_CONTENT, content=b""),
        HTTPStatus.NO_CONTENT,
    ),
    _ProtocolFailureCase(
        "status-500",
        httpx2.Response(HTTPStatus.INTERNAL_SERVER_ERROR, content=b"internal error"),
        HTTPStatus.INTERNAL_SERVER_ERROR,
    ),
    _ProtocolFailureCase(
        "status-mismatch-409-record-not-held",
        httpx2.Response(
            HTTPStatus.CONFLICT,
            json={"error": "record_not_held", "message": "wrong status"},
        ),
        HTTPStatus.CONFLICT,
    ),
    _ProtocolFailureCase(
        "status-mismatch-404-mark-conflict",
        httpx2.Response(
            HTTPStatus.NOT_FOUND,
            json={"error": "mark_conflict", "message": "wrong status"},
        ),
        HTTPStatus.NOT_FOUND,
    ),
    _ProtocolFailureCase(
        "unknown-refusal-code",
        httpx2.Response(
            HTTPStatus.BAD_REQUEST,
            json={"error": "invalid_record_name", "message": "future T60 code"},
        ),
        HTTPStatus.BAD_REQUEST,
    ),
]


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    "case",
    PROTOCOL_FAILURE_CASES,
    ids=[case.label for case in PROTOCOL_FAILURE_CASES],
)
async def test_ack_and_nack_fail_closed_with_protocol_error_without_retry(
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    case: _ProtocolFailureCase,
) -> None:
    """Pre-T51, malformed 200, and unexpected replies fail closed with `ProtocolError` (1 call)."""
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").mock(
        return_value=case.response
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")

    assert exc_info.value.status_code == case.expected_status
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    expected_err = snapshot(
        {
            "pre-t51-acked": """\
raised| ProtocolError: Missing integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome":"acked"}'
cause| None
""",
            "pre-t51-nacked": """\
raised| ProtocolError: Missing integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome":"nacked"}'
cause| None
""",
            "unknown-outcome": """\
raised| ProtocolError: Missing integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"outcome":"unknown"}'
cause| None
""",
            "missing-expires-at": """\
raised| ProtocolError: Missing integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{}'
cause| None
""",
            "negative-expires-at": """\
raised| ProtocolError: Expected non-negative integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"expires_at":-1}'
cause| None
""",
            "bool-true-expires-at": """\
raised| ProtocolError: Expected integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"expires_at":true}'
cause| None
""",
            "bool-false-expires-at": """\
raised| ProtocolError: Expected integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"expires_at":false}'
cause| None
""",
            "float-expires-at": """\
raised| ProtocolError: Expected integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"expires_at":1.5}'
cause| None
""",
            "str-expires-at": """\
raised| ProtocolError: Expected integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"expires_at":"1700000000000"}'
cause| None
""",
            "null-expires-at": """\
raised| ProtocolError: Expected integer field 'expires_at' in HTTP 200 response.
status_code| 200
body_excerpt| '{"expires_at":null}'
cause| None
""",
            "200-empty-body": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| None
cause| JSONDecodeError
""",
            "200-not-json": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| 'not-json'
cause| JSONDecodeError
""",
            "200-json-array": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '[1700000000000]'
cause| None
""",
            "200-invalid-utf8": """\
raised| ProtocolError: Expected valid UTF-8 JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"expires_at": 1, "extra": "�"}'
cause| UnicodeDecodeError
""",
            "200-json-nan": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"expires_at": NaN}'
cause| ValueError
""",
            "200-json-infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"expires_at": Infinity}'
cause| ValueError
""",
            "200-json-neg-infinity": """\
raised| ProtocolError: Expected JSON object in HTTP 200 response body.
status_code| 200
body_excerpt| '{"expires_at": -Infinity}'
cause| ValueError
""",
            "status-204": """\
raised| ProtocolError: Expected JSON object in HTTP 204 response body.
status_code| 204
body_excerpt| None
cause| JSONDecodeError
""",
            "status-500": """\
raised| ProtocolError: Expected JSON object in HTTP 500 response body.
status_code| 500
body_excerpt| 'internal error'
cause| JSONDecodeError
""",
            "status-mismatch-409-record-not-held": """\
raised| ProtocolError: Unexpected refusal pair (409, 'record_not_held') from service.
status_code| 409
body_excerpt| '{"error":"record_not_held","message":"wrong status"}'
cause| None
""",
            "status-mismatch-404-mark-conflict": """\
raised| ProtocolError: Unexpected refusal pair (404, 'mark_conflict') from service.
status_code| 404
body_excerpt| '{"error":"mark_conflict","message":"wrong status"}'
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
    assert error_view(exc_info.value) == expected_err[case.label]


@pytest.mark.parametrize("action", ["ack", "nack"])
async def test_ack_and_nack_fail_closed_on_overlong_integer_literal_without_retry(
    respx2_router: respx2.MockRouter,
    action: MarkAction,
) -> None:
    """An over-long integer literal in `200` fails closed with `ProtocolError` in 1 call."""
    huge = b'{"expires_at": ' + (b"9" * 5000) + b"}"
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").respond(
        HTTPStatus.OK,
        content=huge,
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")

    assert exc_info.value.status_code == HTTPStatus.OK
    assert isinstance(exc_info.value.__cause__, ValueError)
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize("client_mode", ["owned", "supplied-follow-redirects"])
async def test_ack_and_nack_do_not_follow_307_redirect(
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    client_mode: str,
) -> None:
    """A 307 redirect raises `ProtocolError` after 1 call on owned and supplied clients."""
    route_url = f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}"
    redirect_target = f"{BASE_URL}/leases/{VALID_UUIDV7}/redirected"
    route = respx2_router.post(route_url).mock(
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
                await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")
    else:
        async with PachinkoClient(BASE_URL) as client:
            with pytest.raises(ProtocolError) as exc_info:
                await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")

    assert exc_info.value.status_code == HTTPStatus.TEMPORARY_REDIRECT
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    assert [str(call.request.url) for call in respx2_router.calls] == [route_url]
    assert error_view(exc_info.value) == snapshot("""\
raised| ProtocolError: Expected JSON object in HTTP 307 response body.
status_code| 307
body_excerpt| None
cause| JSONDecodeError
""")


REFUSAL_CASES: list[_RefusalCase] = [
    _RefusalCase(HTTPStatus.BAD_REQUEST, "bad_request", "invalid json body", BadRequestError),
    _RefusalCase(
        HTTPStatus.CONFLICT,
        "lease_not_active",
        "lease has already ended",
        LeaseNotActiveError,
    ),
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
        HTTPStatus.CONFLICT,
        "mark_conflict",
        "record already marked differently",
        MarkConflictError,
    ),
    _RefusalCase(
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        "body_too_large",
        "request body exceeds limit",
        BodyTooLargeError,
    ),
    _RefusalCase(
        HTTPStatus.SERVICE_UNAVAILABLE,
        "not_ready",
        "stopping",
        NotReadyError,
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
        "cross-route refusal still maps",
        EqualRankError,
    ),
]


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    "case",
    REFUSAL_CASES,
    ids=[case.code for case in REFUSAL_CASES],
)
async def test_ack_and_nack_map_refusals_without_retry(
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    case: _RefusalCase,
) -> None:
    """Every refusal (including 503 and 408) maps to its exact subclass in exactly 1 call."""
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").respond(
        case.status_code,
        json={"error": case.code, "message": case.message},
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(case.exc_type) as exc_info:
            await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")

    err = exc_info.value
    assert type(err) is case.exc_type
    assert not isinstance(err, PullTimeoutError)
    assert err.status_code == case.status_code
    assert err.code == case.code
    assert err.message == case.message
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    expected_err = snapshot(
        {
            "bad_request": """\
raised| BadRequestError: 400 bad_request: invalid json body
status_code| 400
code| 'bad_request'
message| 'invalid json body'
cause| None
""",
            "lease_not_active": """\
raised| LeaseNotActiveError: 409 lease_not_active: lease has already ended
status_code| 409
code| 'lease_not_active'
message| 'lease has already ended'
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
            "mark_conflict": """\
raised| MarkConflictError: 409 mark_conflict: record already marked differently
status_code| 409
code| 'mark_conflict'
message| 'record already marked differently'
cause| None
""",
            "body_too_large": """\
raised| BodyTooLargeError: 413 body_too_large: request body exceeds limit
status_code| 413
code| 'body_too_large'
message| 'request body exceeds limit'
cause| None
""",
            "not_ready": """\
raised| NotReadyError: 503 not_ready: stopping
status_code| 503
code| 'not_ready'
message| 'stopping'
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
raised| EqualRankError: 409 equal_rank: cross-route refusal still maps
status_code| 409
code| 'equal_rank'
message| 'cross-route refusal still maps'
cause| None
""",
        }
    )
    assert error_view(err) == expected_err[case.code]


@pytest.mark.parametrize("action", ["ack", "nack"])
async def test_ack_and_nack_distinguish_both_409_codes_by_code_not_status(
    respx2_router: respx2.MockRouter,
    action: MarkAction,
) -> None:
    """`409 lease_not_active` and `409 mark_conflict` are distinguished strictly by wire `code`."""
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").mock(
        side_effect=[
            httpx2.Response(
                HTTPStatus.CONFLICT,
                json={"error": "lease_not_active", "message": "ended"},
            ),
            httpx2.Response(
                HTTPStatus.CONFLICT,
                json={"error": "mark_conflict", "message": "already marked"},
            ),
        ]
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(LeaseNotActiveError) as first_exc:
            await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")
        with pytest.raises(MarkConflictError) as second_exc:
            await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")

    assert type(first_exc.value) is LeaseNotActiveError
    assert not isinstance(first_exc.value, MarkConflictError)
    assert type(second_exc.value) is MarkConflictError
    assert not isinstance(second_exc.value, LeaseNotActiveError)
    assert route.call_count == EXPECTED_TWO_CALLS


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize(
    ("transport_exc", "expected_exc"),
    [
        pytest.param(httpx2.ConnectError("connection refused"), TransportError, id="connect"),
        pytest.param(httpx2.ReadError("connection reset"), TransportError, id="read-error"),
        pytest.param(httpx2.ReadTimeout("timed out"), TransportTimeoutError, id="read-timeout"),
    ],
)
async def test_ack_and_nack_map_transport_errors_without_retry(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    transport_exc: Exception,
    expected_exc: type[TransportError],
) -> None:
    """Transport errors map to `TransportError`/`TransportTimeoutError` in 1 call (no retry)."""
    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").mock(
        side_effect=transport_exc
    )

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(expected_exc) as exc_info:
            await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")

    assert type(exc_info.value) is expected_exc
    assert exc_info.value.__cause__ is transport_exc
    assert route.call_count == 1
    assert respx2_router.calls.call_count == 1
    expected_err = snapshot(
        {
            "connect-ack": """\
raised| TransportError: HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack: connection refused
cause| ConnectError
""",
            "connect-nack": """\
raised| TransportError: HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack: connection refused
cause| ConnectError
""",
            "read-error-ack": """\
raised| TransportError: HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack: connection reset
cause| ReadError
""",
            "read-error-nack": """\
raised| TransportError: HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack: connection reset
cause| ReadError
""",
            "read-timeout-ack": """\
raised| TransportTimeoutError: HTTP transport timeout during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/ack: timed out
cause| ReadTimeout
""",
            "read-timeout-nack": """\
raised| TransportTimeoutError: HTTP transport timeout during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/nack: timed out
cause| ReadTimeout
""",
        }
    )
    assert error_view(exc_info.value) == expected_err[case_name(request)]


@pytest.mark.parametrize("action", ["ack", "nack"])
@pytest.mark.parametrize("owns_client", [True, False], ids=["owned", "supplied"])
async def test_ack_and_nack_in_flight_close_raises_client_closed_and_retry_succeeds(
    respx2_router: respx2.MockRouter,
    action: MarkAction,
    *,
    owns_client: bool,
) -> None:
    """Closing the client mid-request raises `ClientClosedError` (R1); same-mark retry works."""
    entered = anyio.Event()
    closed = anyio.Event()
    calls = 0

    async def _handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            await closed.wait()
            msg = "connection closed in flight"
            raise httpx2.ReadError(msg)
        return httpx2.Response(HTTPStatus.OK, json={"expires_at": EXPIRES_AT})

    route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/{action}").mock(
        side_effect=_handler
    )

    if owns_client:
        client = PachinkoClient(BASE_URL)
        await client.__aenter__()

        async def _closer() -> None:
            await entered.wait()
            await client.__aexit__(None, None, None)
            closed.set()

        async with anyio.create_task_group() as tg:
            tg.start_soon(_closer)
            with pytest.raises(ClientClosedError) as exc_info:
                await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")
    else:
        async with (
            httpx2.AsyncClient() as supplied,
            PachinkoClient(BASE_URL, http_client=supplied) as client,
        ):

            async def _closer() -> None:
                await entered.wait()
                await supplied.aclose()
                closed.set()

            async with anyio.create_task_group() as tg:
                tg.start_soon(_closer)
                with pytest.raises(ClientClosedError) as exc_info:
                    await _call_mark(client, action, VALID_UUIDV7, "consumer-1", "rec-1")

    assert isinstance(exc_info.value.__cause__, httpx2.ReadError)
    assert route.call_count == 1

    async with PachinkoClient(BASE_URL) as working:
        retried = await _call_mark(working, action, VALID_UUIDV7, "consumer-1", "rec-1")

    assert retried == MarkResult(expires_at=EXPIRES_AT)
    assert route.call_count == EXPECTED_TWO_CALLS
