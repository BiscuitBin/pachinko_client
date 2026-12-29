# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Every route: the request it sends, and what it makes of each reply."""

import json
from http import HTTPStatus

import httpx2
import pytest
import respx2
from inline_snapshot import snapshot

import pachinko_client
from pachinko_client import (
    InvalidArgumentError,
    NoPocket,
    NothingClaimed,
    PachinkoClient,
    ProtocolError,
    PublishRecord,
    PullTimeoutError,
    ReadinessStatus,
    RefusalError,
)
from routes import (
    BASE_URL,
    BY_NAME,
    LEASE_ID,
    LEASE_JSON,
    OTHER_LEASE_ID,
    RECORD,
    RECORD_JSON,
    REFUSALS,
    ROUTES,
    Route,
)
from snapshot_views import case_name, error_view, request_view

EXCERPT_CHARS = 256
every_route = pytest.mark.parametrize("route", ROUTES, ids=lambda route: route.name)


@every_route
async def test_route_sends_its_request_and_decodes_the_reply(
    route: Route, respx2_router: respx2.MockRouter, request: pytest.FixtureRequest
) -> None:
    """Each call sends exactly one request, with exactly the documented body."""
    respx2_router.route().respond(route.status, content=route.reply_bytes)

    async with PachinkoClient(BASE_URL) as client:
        result = await route.call(client)

    (sent,) = respx2_router.calls
    assert result == route.result
    assert sent.request.method == route.method
    assert sent.request.url.raw_path.decode() == route.path
    assert (json.loads(sent.request.content) if sent.request.content else None) == route.body
    assert (
        request_view(respx2_router.calls)
        == snapshot(
            {
                "healthz": "sent| GET http://pachinko.invalid/healthz\n",
                "readyz": "sent| GET http://pachinko.invalid/readyz\n",
                "publish": """\
sent| PUT http://pachinko.invalid/records/a//%2E/%C3%A9/k%2F%20%3F (application/json)
sent| {"rank":-7,"payload":"/wA="}
""",
                "publish-batch": """\
sent| POST http://pachinko.invalid/records (application/json)
sent| {"records":[{"pocket_key":"a/b","record_key":"k","rank":7,"payload":"/wA="},{"pocket_key"
...| :"a/b","record_key":"k","rank":7,"payload":"/wA="}]}
""",
                "pull": """\
sent| POST http://pachinko.invalid/consumers/c%2F1/pull (application/json)
sent| {"limit":1267650600228229401496703205376}
""",
                "lease": "sent| GET http://pachinko.invalid/consumers/%2E%2E/lease\n",
                "ack": """\
sent| POST http://pachinko.invalid/leases/0197c2f0-0000-7000-8000-000000000001/ack
...|  (application/json)
sent| {"consumer_id":"c/1","pocket_key":"a/b","record_key":""}
""",
                "nack": """\
sent| POST http://pachinko.invalid/leases/0197c2f0-0000-7000-8000-000000000001/nack
...|  (application/json)
sent| {"consumer_id":"c/1","pocket_key":"a/b","record_key":""}
""",
                "renew": """\
sent| POST http://pachinko.invalid/leases/0197c2f0-0000-7000-8000-000000000001/renew
...|  (application/json)
sent| {"consumer_id":"c/1"}
""",
                "release": """\
sent| POST http://pachinko.invalid/leases/0197c2f0-0000-7000-8000-000000000001/release
...|  (application/json)
sent| {"consumer_id":"c/1"}
""",
            }
        )[case_name(request)]
    )


@pytest.mark.parametrize(
    ("code", "status", "error", "_exit"), REFUSALS, ids=[row[0] for row in REFUSALS]
)
@every_route
async def test_refusal_raises_its_own_error_on_every_route(
    route: Route,
    code: str,
    status: int,
    error: str,
    _exit: int,
    respx2_router: respx2.MockRouter,
) -> None:
    """All 11 refusals mean the same everywhere, but for two; none is retried."""
    respx2_router.route().respond(status, json={"error": code, "message": "why: é", "new": 1})

    async with PachinkoClient(BASE_URL) as client:
        if (route.name, code) == ("readyz", "not_ready"):
            assert await route.call(client) == ReadinessStatus(ready=False, message="why: é")
            return
        with pytest.raises(RefusalError) as caught:
            await route.call(client)

    refusal = caught.value
    assert (refusal.code, refusal.status_code, refusal.message) == (code, status, "why: é")
    assert respx2_router.calls.call_count == 1
    if (route.name, code) == ("pull", "request_timeout"):
        assert isinstance(refusal, PullTimeoutError)
        assert isinstance(refusal, getattr(pachinko_client, error))
        assert refusal.consumer_id == "c/1"
    else:
        assert type(refusal) is getattr(pachinko_client, error)


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (HTTPStatus.CREATED, b"{}"),
        (HTTPStatus.TEMPORARY_REDIRECT, b""),
        (HTTPStatus.NOT_FOUND, b""),
        (HTTPStatus.REQUEST_URI_TOO_LONG, b"too long"),
        (HTTPStatus.INTERNAL_SERVER_ERROR, b'{"error": "internal", "message": "x"}'),
        (HTTPStatus.CONFLICT, b'{"error": "not_ready", "message": "x"}'),
        (HTTPStatus.CONFLICT, b'{"error": "equal_rank"}'),
        (HTTPStatus.CONFLICT, b'{"error": "equal_rank", "message": null}'),
        (HTTPStatus.CONFLICT, b'{"error": ["equal_rank"], "message": "x"}'),
        (HTTPStatus.CONFLICT, b'{"error": "equal_rank", "message": "\xff"}'),
        (HTTPStatus.CONFLICT, b'["equal_rank"]'),
        (HTTPStatus.CONFLICT, b'{"error": "equal_rank", "message": "x", "n": NaN}'),
    ],
)
@every_route
async def test_any_other_status_or_refusal_fails_closed(
    route: Route, status: int, body: bytes, respx2_router: respx2.MockRouter
) -> None:
    """An answer outside the contract is a protocol error, on every route."""
    respx2_router.route().respond(status, content=body, headers={"location": BASE_URL})

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as caught:
            await route.call(client)

    assert caught.value.status_code == status
    assert caught.value.body_excerpt == (body.decode(errors="replace") or None)
    assert respx2_router.calls.call_count == 1


BATCH: dict[str, object] = {"outcome": "batch", **LEASE_JSON, "records": [RECORD_JSON]}
HELD: dict[str, object] = {**LEASE_JSON, "records": [{**RECORD_JSON, "mark": "acked"}]}
BAD_LEASE_FIELDS: list[dict[str, object]] = [
    {"lease_id": None},
    {"lease_id": LEASE_ID.upper()},
    {"pocket_key": None},
    {"expires_at": -1},
    {"expires_at": True},
    {"expires_at": 1.0},
    {"records": None},
    {"records": {}},
    {"records": [1]},
]
BAD_RECORD_FIELDS: list[dict[str, object]] = [
    {"record_key": None},
    {"rank": 2**63},
    {"rank": True},
    {"rank": "1"},
    {"payload": None},
    {"payload": "/wB="},
]


@pytest.mark.parametrize(
    ("name", "reply"),
    [
        *(
            (name, body)
            for name in (
                "publish",
                "publish-batch",
                "pull",
                "lease",
                "ack",
                "nack",
                "renew",
                "release",
            )
            for body in (b"", b"[]", b"\xff", b"{}")
        ),
        ("publish", {"outcome": "equal_rank"}),
        ("publish", {"outcome": 1}),
        ("publish", {"outcome": ["created"]}),
        ("publish-batch", {"outcomes": "created"}),
        ("publish-batch", {"outcomes": ["created"]}),
        ("publish-batch", {"outcomes": ["created"] * 3}),
        ("publish-batch", {"outcomes": ["created", "odd"]}),
        ("publish-batch", {"outcomes": ["created", None]}),
        ("pull", {**BATCH, "outcome": "odd"}),
        *(("pull", BATCH | bad) for bad in BAD_LEASE_FIELDS),
        *(("pull", BATCH | {"records": [RECORD_JSON | bad]}) for bad in BAD_RECORD_FIELDS),
        *(("lease", HELD | bad) for bad in BAD_LEASE_FIELDS),
        *(
            ("lease", HELD | {"records": [{**RECORD_JSON, "mark": "acked"} | bad]})
            for bad in BAD_RECORD_FIELDS
        ),
        ("lease", {**HELD, "records": [RECORD_JSON]}),
        ("lease", {**HELD, "records": [{**RECORD_JSON, "mark": "odd"}]}),
        *(
            (name, {"expires_at": bad})
            for name in ("ack", "nack", "renew")
            for bad in (-1, True, 1.0, "1", None)
        ),
        ("ack", {"outcome": "acked"}),
        ("renew", b'{"expires_at": Infinity}'),
        ("renew", b'{"expires_at": ' + b"9" * 5000 + b"}"),
        ("renew", b'{"expires_at": ' + b"[" * 200_000),
        ("renew", '{"expires_at": 1, "x": "é"}'.encode("latin-1")),
        ("release", {"pocket": "gone", "lease_id": LEASE_ID}),
        ("release", {"pocket": None, "lease_id": LEASE_ID}),
        ("release", {"pocket": "idle"}),
        ("release", {"pocket": "idle", "lease_id": OTHER_LEASE_ID}),
        ("release", {"pocket": "idle", "lease_id": "odd"}),
        ("healthz", b"OK"),
        ("healthz", b"ok\n"),
        ("healthz", b""),
        ("readyz", b"x"),
    ],
)
async def test_malformed_reply_fails_closed(
    name: str, reply: object, respx2_router: respx2.MockRouter
) -> None:
    """A reply that does not decode is never guessed at, whatever charset it claims."""
    route = BY_NAME[name]
    content = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
    headers = {"content-type": "application/json; charset=latin-1"}
    respx2_router.route().respond(route.status, content=content, headers=headers)

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as caught:
            await route.call(client)

    assert caught.value.status_code == route.status


async def test_protocol_error_keeps_the_start_of_the_body(
    respx2_router: respx2.MockRouter,
) -> None:
    """The excerpt is cut by character, with bad bytes replaced."""
    respx2_router.route().respond(502, content="\u00e9".encode() * 300 + b"\xff")

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as caught:
            await client.healthz()

    assert caught.value.body_excerpt == "\u00e9" * EXCERPT_CHARS
    assert error_view(caught.value) == snapshot("""\
raised| ProtocolError: Unexpected HTTP 502 reply: the body is not UTF-8 JSON
status_code| 502
body_excerpt| 'éééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééé
...| éééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééé
...| éééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééééé'
cause| ValueError
""")


@pytest.mark.parametrize(
    ("name", "status", "reply", "result"),
    [
        ("pull", 200, {"outcome": "no_pocket", "new": 1}, NoPocket()),
        ("pull", 200, {"outcome": "nothing_claimed"}, NothingClaimed()),
        ("lease", 204, None, None),
    ],
)
async def test_nothing_to_hand_out_is_data(
    name: str, status: int, reply: object, result: object, respx2_router: respx2.MockRouter
) -> None:
    """No pocket, no claim and no lease are answers, and unknown fields are ignored."""
    content = b"" if reply is None else json.dumps(reply).encode()
    respx2_router.route().respond(status, content=content)

    async with PachinkoClient(BASE_URL) as client:
        assert await BY_NAME[name].call(client) == result


async def test_lease_reply_may_hold_empty_keys_but_204_no_body(
    respx2_router: respx2.MockRouter,
) -> None:
    """A granted lease is never lost to a key the client would not send."""
    empty = {"pocket_key": "", "records": [{**RECORD_JSON, "record_key": "", "mark": "unsettled"}]}
    respx2_router.route().side_effect = [
        httpx2.Response(200, json={**LEASE_JSON, **empty}),
        httpx2.Response(204, content=b"x"),
    ]

    async with PachinkoClient(BASE_URL) as client:
        lease = await client.get_lease("c")
        with pytest.raises(ProtocolError):
            await client.get_lease("c")

    assert lease is not None
    assert (lease.pocket_key, lease.records[0].record_key) == ("", "")


BAD_CALLS = {
    "publish-pocket": lambda client: client.publish("", "k", 1, b""),
    "publish-record": lambda client: client.publish("a", "", 1, b""),
    "publish-surrogate": lambda client: client.publish("a/\ud800", "k", 1, b""),
    "publish-rank": lambda client: client.publish("a", "k", rank=True, payload=b""),
    "publish-payload": lambda client: client.publish("a", "k", 1, "text"),
    "publish-long-url": lambda client: client.publish("a" * 100_000, "k", 1, b""),
    "batch-empty": lambda client: client.publish_batch([]),
    "batch-none": lambda client: client.publish_batch(None),
    "batch-set": lambda client: client.publish_batch({RECORD}),
    "batch-generator": lambda client: client.publish_batch(row for row in [RECORD]),
    "batch-str": lambda client: client.publish_batch("rows"),
    "batch-bytes": lambda client: client.publish_batch(b"rows"),
    "batch-bytearray": lambda client: client.publish_batch(bytearray(b"rows")),
    "batch-memoryview": lambda client: client.publish_batch(memoryview(b"rows")),
    "batch-element": lambda client: client.publish_batch([RECORD, {}]),
    "pull-consumer": lambda client: client.acquire_lease("", 1),
    "pull-negative": lambda client: client.acquire_lease("c", -1),
    "pull-bool": lambda client: client.acquire_lease("c", limit=True),
    "pull-float": lambda client: client.acquire_lease("c", 1.0),
    "pull-huge": lambda client: client.acquire_lease("c", 10**5000),
    "lease-consumer": lambda client: client.get_lease(""),
    "ack-lease-id": lambda client: client.ack("odd", "c", "a", "k"),
    "ack-consumer": lambda client: client.ack(LEASE_ID, "", "a", "k"),
    "nack-surrogate": lambda client: client.nack(LEASE_ID, "c", "a", "\ud800"),
    "renew-lease-id": lambda client: client.renew(None, "c"),
    "release-consumer": lambda client: client.release(LEASE_ID, None),
}


@pytest.mark.parametrize("name", BAD_CALLS)
async def test_bad_argument_is_refused_before_sending(
    name: str, respx2_router: respx2.MockRouter
) -> None:
    """Nothing leaves the client when an argument is bad."""
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(InvalidArgumentError):
            await BAD_CALLS[name](client)

    assert respx2_router.calls.call_count == 0


async def test_batch_is_read_once_before_it_is_sent(respx2_router: respx2.MockRouter) -> None:
    """Changing the list while the request is in flight changes nothing."""
    rows = [RECORD]

    def answer(_request: object) -> httpx2.Response:
        rows.append(PublishRecord("late", "k", 1, b""))
        return httpx2.Response(200, json={"outcomes": ["stale"]})

    respx2_router.route().side_effect = answer

    async with PachinkoClient(BASE_URL) as client:
        assert (await client.publish_batch(rows)).outcomes == ("stale",)


async def test_zero_limit_is_sent(respx2_router: respx2.MockRouter) -> None:
    """`limit=0` is a real question: it extends an active lease."""
    respx2_router.route().respond(200, json={"outcome": "nothing_claimed"})

    async with PachinkoClient(BASE_URL) as client:
        await client.acquire_lease("c", 0)

    assert json.loads(respx2_router.calls.last.request.content) == {"limit": 0}


@pytest.mark.parametrize("action", ["ack", "nack", "renew", "release"])
async def test_lease_actions_put_the_given_id_in_the_path(
    action: str, respx2_router: respx2.MockRouter
) -> None:
    """Each lease action sends the id it was given, proven with two distinct ids."""
    for lease_id in (LEASE_ID, OTHER_LEASE_ID):
        reply: dict[str, object] = (
            {"pocket": "idle", "lease_id": lease_id} if action == "release" else {"expires_at": 9}
        )
        respx2_router.route().respond(200, json=reply)
        async with PachinkoClient(BASE_URL) as client:
            if action == "ack":
                await client.ack(lease_id, "c", "a/b", "k")
            elif action == "nack":
                await client.nack(lease_id, "c", "a/b", "k")
            elif action == "renew":
                await client.renew(lease_id, "c")
            else:
                await client.release(lease_id, "c")

    paths = [call.request.url.raw_path.decode() for call in respx2_router.calls]
    assert paths == [f"/leases/{LEASE_ID}/{action}", f"/leases/{OTHER_LEASE_ID}/{action}"]
