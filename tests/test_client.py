# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for PachinkoClient lifecycle, validation, supplied clients, and probe routes."""

from http import HTTPStatus
from typing import cast

import anyio
import anyio.lowlevel
import httpx2
import pytest
import respx2

from pachinko_client import (
    DEFAULT_TIMEOUT,
    ClientClosedError,
    ClientTimeout,
    HealthStatus,
    InvalidArgumentError,
    PachinkoClient,
    ProtocolError,
    ReadinessStatus,
    RequestTimeoutError,
    TransportError,
)
from pachinko_client._client import _shielded_aclose

BASE_URL = "http://pachinko.invalid"
HTTP_OK = 200
HTTP_NO_CONTENT = 204
HTTP_TEMPORARY_REDIRECT = 307
HTTP_BAD_REQUEST = 400
HTTP_REQUEST_TIMEOUT = 408
HTTP_SERVICE_UNAVAILABLE = 503
EXPECTED_SCALAR_TIMEOUT = 12.5


class _FakeCloseable:
    """Non-HTTP async closeable used to test shielded close and cancellation checkpoints."""

    def __init__(self, scope_to_cancel: anyio.CancelScope) -> None:
        self._scope_to_cancel = scope_to_cancel
        self.started = False
        self.finished = False

    async def aclose(self) -> None:
        self.started = True
        self._scope_to_cancel.cancel()
        await anyio.lowlevel.checkpoint()
        self.finished = True


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
        ("HTTP://127.0.0.1:8080/", "http://127.0.0.1:8080"),
        ("HTTPS://example.com:8443/pre/fix///", "https://example.com:8443/pre/fix"),
        ("http://[::1]:8080/api/", "http://[::1]:8080/api"),
    ],
)
def test_base_url_normalization(raw_url: str, expected: str) -> None:
    """Valid http/https base URLs normalize scheme case and strip trailing slashes."""
    client = PachinkoClient(raw_url)
    assert client.base_url == expected


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        " http://127.0.0.1:8080",
        "http://127.0.0.1:8080 ",
        "http://127.0.0.1:8080\n",
        "http://127.0.0.1:8080/\x00",
        "http://127.0.0.1:8080/\x7f",
        "http://127.0.0.1:8080/\ud800",
        "ftp://127.0.0.1:8080",
        "127.0.0.1:8080",
        "http://",
        "http://:8080",
        "http://127.0.0.1:0",
        "http://127.0.0.1:70000",
        "http://user:pass@127.0.0.1:8080",
        "http://@127.0.0.1:8080",
        "http://127.0.0.1:8080?foo=bar",
        "http://127.0.0.1:8080?",
        "http://127.0.0.1:8080#frag",
        "http://127.0.0.1:8080#",
        pytest.param("http://example.com/" + ("é" * 10922), id="encoded-url-10922"),
        pytest.param("http://example.com/" + ("é" * 10923), id="encoded-url-10923"),
        123,
        None,
    ],
)
def test_base_url_rejects_invalid_values(bad_url: object) -> None:
    """Invalid, non-http(s), credentialed, query, fragment, or overlong URLs fail fast."""
    with pytest.raises(InvalidArgumentError):
        PachinkoClient(cast("str", bad_url))


@pytest.mark.parametrize(
    "bad_timeout",
    [
        None,
        True,
        False,
        0,
        -1,
        -0.5,
        float("nan"),
        float("inf"),
        float("-inf"),
        pytest.param(10**400, id="overflow-int"),
        pytest.param(10**5000, id="huge-pos-int"),
        pytest.param(-(10**5000), id="huge-neg-int"),
        "5",
    ],
)
def test_client_rejects_invalid_timeout_values(bad_timeout: object) -> None:
    """PachinkoClient refuses None, bools, non-positive, huge-int, and non-finite timeouts."""
    with pytest.raises(InvalidArgumentError):
        PachinkoClient(BASE_URL, timeout=cast("ClientTimeout | float", bad_timeout))


@pytest.mark.parametrize("bad_trust_env", [1, 0, "true", "false"])
def test_client_rejects_non_bool_trust_env(bad_trust_env: object) -> None:
    """Non-bool trust_env values fail fast with InvalidArgumentError."""
    with pytest.raises(InvalidArgumentError):
        PachinkoClient(BASE_URL, trust_env=cast("bool | None", bad_trust_env))


def test_client_rejects_trust_env_with_supplied_http_client() -> None:
    """Passing non-None trust_env alongside a supplied http_client fails fast."""
    supplied = httpx2.AsyncClient()
    for flag in (False, True):
        with pytest.raises(InvalidArgumentError):
            PachinkoClient(BASE_URL, trust_env=flag, http_client=supplied)


def _owned_http_client(client: PachinkoClient) -> httpx2.AsyncClient:
    """Return the owned httpx2.AsyncClient instance for close-verification tests."""
    owned = vars(client)["_owned_client"]
    assert isinstance(owned, httpx2.AsyncClient)
    return owned


async def test_client_accepts_scalar_timeout_and_default_timeout(
    respx2_router: respx2.MockRouter,
) -> None:
    """Scalar timeout expands to all four phases; omitted timeout uses DEFAULT_TIMEOUT."""
    route = respx2_router.get(f"{BASE_URL}/healthz").respond(HTTPStatus.OK, content=b"ok")

    async with PachinkoClient(BASE_URL) as default_client:
        assert await default_client.healthz() == HealthStatus(ok=True)
    async with PachinkoClient(BASE_URL, timeout=EXPECTED_SCALAR_TIMEOUT) as scalar_client:
        assert await scalar_client.healthz() == HealthStatus(ok=True)

    assert route.calls[0].request.extensions.get("timeout") == {
        "connect": DEFAULT_TIMEOUT.connect,
        "read": DEFAULT_TIMEOUT.read,
        "write": DEFAULT_TIMEOUT.write,
        "pool": DEFAULT_TIMEOUT.pool,
    }
    assert route.calls[1].request.extensions.get("timeout") == {
        "connect": EXPECTED_SCALAR_TIMEOUT,
        "read": EXPECTED_SCALAR_TIMEOUT,
        "write": EXPECTED_SCALAR_TIMEOUT,
        "pool": EXPECTED_SCALAR_TIMEOUT,
    }


async def test_shielded_aclose_delivers_outer_cancellation_on_normal_exit() -> None:
    """_shielded_aclose finishes aclose() under shield and delivers pending cancel when normal."""
    with anyio.CancelScope() as outer:
        closeable = _FakeCloseable(outer)
        await _shielded_aclose(closeable, body_raised=False)
    assert closeable.started is True
    assert closeable.finished is True
    assert outer.cancelled_caught is True


def _fail_body() -> None:
    msg = "caller body failure"
    raise RuntimeError(msg)


async def _raise_and_shielded_aclose(closeable: _FakeCloseable) -> None:
    try:
        _fail_body()
    except RuntimeError:
        await _shielded_aclose(closeable, body_raised=True)
        raise


async def test_shielded_aclose_skips_checkpoint_when_body_raised() -> None:
    """_shielded_aclose completes aclose() and skips checkpoint_if_cancelled when body raised."""
    with anyio.CancelScope() as outer:
        closeable = _FakeCloseable(outer)
        with pytest.raises(RuntimeError, match="caller body failure"):
            await _raise_and_shielded_aclose(closeable)
        assert closeable.started is True
        assert closeable.finished is True
        assert outer.cancel_called is True
        assert outer.cancelled_caught is False


async def test_unentered_and_reentered_client_lifecycle_errors() -> None:
    """NEW client rejects route calls; OPEN client rejects second __aenter__."""
    client = PachinkoClient(BASE_URL)
    with pytest.raises(ClientClosedError):
        await client.healthz()
    with pytest.raises(ClientClosedError):
        await client.readyz()

    async with client as entered:
        assert entered is client
        with pytest.raises(InvalidArgumentError):
            await client.__aenter__()


async def test_owned_client_closes_on_normal_exit_and_blocks_reuse(
    respx2_router: respx2.MockRouter,
) -> None:
    """Owned httpx2.AsyncClient is closed on normal exit and rejects later use or re-entry."""
    respx2_router.get(f"{BASE_URL}/healthz").respond(HTTPStatus.OK, content=b"ok")
    client = PachinkoClient(BASE_URL)

    async with client:
        owned = _owned_http_client(client)
        is_closed_inside = owned.is_closed
        assert not is_closed_inside
        assert await client.healthz() == HealthStatus(ok=True)

    assert owned.is_closed
    with pytest.raises(ClientClosedError):
        await client.healthz()
    with pytest.raises(ClientClosedError):
        await client.__aenter__()


async def _enter_and_raise(
    client: PachinkoClient,
    exc: Exception,
    captured: list[httpx2.AsyncClient] | None = None,
) -> None:
    async with client:
        if captured is not None:
            owned = _owned_http_client(client)
            is_closed_inside = owned.is_closed
            assert not is_closed_inside
            captured.append(owned)
        raise exc


async def test_owned_client_closes_when_body_raises() -> None:
    """Owned httpx2.AsyncClient closes even when the context body raises."""
    client = PachinkoClient(BASE_URL)
    captured: list[httpx2.AsyncClient] = []

    with pytest.raises(ValueError, match="body boom"):
        await _enter_and_raise(client, ValueError("body boom"), captured)

    assert len(captured) == 1
    assert captured[0].is_closed
    with pytest.raises(ClientClosedError):
        await client.readyz()


async def test_owned_client_closes_when_body_is_cancelled() -> None:
    """Owned httpx2.AsyncClient closes inside shielded scope when the context body is cancelled."""
    client = PachinkoClient(BASE_URL)
    owned: httpx2.AsyncClient | None = None

    with anyio.CancelScope() as scope:
        async with client:
            owned = _owned_http_client(client)
            is_closed_inside = owned.is_closed
            assert not is_closed_inside
            scope.cancel()
            await anyio.lowlevel.checkpoint()

    assert scope.cancelled_caught is True
    assert owned is not None
    assert owned.is_closed
    with pytest.raises(ClientClosedError):
        await client.healthz()


async def test_supplied_http_client_not_closed_and_uses_absolute_prefix_url(
    respx2_router: respx2.MockRouter,
) -> None:
    """Supplied http_client stays open across exits and routes absolute URLs with path prefix."""
    route = respx2_router.get("http://service.invalid:8080/prefix/healthz").respond(
        HTTPStatus.OK,
        content=b"ok",
    )

    async with httpx2.AsyncClient(base_url="http://other.invalid:9999") as supplied:
        client = PachinkoClient(
            "http://service.invalid:8080/prefix/",
            http_client=supplied,
        )
        async with client:
            assert await client.healthz() == HealthStatus(ok=True)
        assert supplied.is_closed is False
        with pytest.raises(ClientClosedError):
            await client.healthz()

        # Also stays open after body raises and after body cancellation.
        with pytest.raises(RuntimeError, match="boom"):
            await _enter_and_raise(
                PachinkoClient(BASE_URL, http_client=supplied),
                RuntimeError("boom"),
            )
        assert supplied.is_closed is False

        with anyio.CancelScope() as scope:
            async with PachinkoClient(BASE_URL, http_client=supplied):
                scope.cancel()
                await anyio.lowlevel.checkpoint()
        assert scope.cancelled_caught is True
        assert supplied.is_closed is False

    assert route.call_count == 1


async def test_supplied_http_client_enforces_timeout_and_no_redirects(
    respx2_router: respx2.MockRouter,
) -> None:
    """Supplied http_client gets per-request timeout and follow_redirects=False."""
    observed_timeouts: list[object] = []

    async def _record_request(request: httpx2.Request) -> None:
        observed_timeouts.append(request.extensions.get("timeout"))

    redirect_route = respx2_router.get(f"{BASE_URL}/healthz").respond(
        HTTP_TEMPORARY_REDIRECT,
        headers={"Location": f"{BASE_URL}/elsewhere"},
    )

    async with (
        httpx2.AsyncClient(
            timeout=1.0,
            follow_redirects=True,
            event_hooks={"request": [_record_request]},
        ) as supplied,
        PachinkoClient(BASE_URL, http_client=supplied) as client,
    ):
        with pytest.raises(ProtocolError) as exc_info:
            await client.healthz()

    assert exc_info.value.status_code == HTTP_TEMPORARY_REDIRECT
    assert redirect_route.call_count == 1
    assert observed_timeouts == [
        {
            "connect": DEFAULT_TIMEOUT.connect,
            "read": DEFAULT_TIMEOUT.read,
            "write": DEFAULT_TIMEOUT.write,
            "pool": DEFAULT_TIMEOUT.pool,
        }
    ]


async def test_closed_supplied_http_client_raises_client_closed_error() -> None:
    """A supplied client closed before entry or before a request raises ClientClosedError."""
    # 1. Closed before __aenter__
    closed_supplied = httpx2.AsyncClient()
    await closed_supplied.aclose()
    unentered = PachinkoClient(BASE_URL, http_client=closed_supplied)
    with pytest.raises(ClientClosedError):
        async with unentered:
            pytest.fail("closed supplied client must not enter")

    # 2. Closed while PachinkoClient is OPEN, before calling healthz()
    open_supplied = httpx2.AsyncClient()
    async with PachinkoClient(BASE_URL, http_client=open_supplied) as client:
        await open_supplied.aclose()
        with pytest.raises(ClientClosedError) as err:
            await client.healthz()
    assert "Supplied" in str(err.value)


@pytest.mark.parametrize("owns_client", [False, True], ids=["supplied", "owned"])
@pytest.mark.parametrize(
    "wire_exc",
    [
        pytest.param(httpx2.ReadError("connection closed in flight"), id="read-error"),
        pytest.param(httpx2.ReadTimeout("timed out after close"), id="read-timeout"),
        pytest.param(
            RuntimeError("Cannot send a request, as the client has been closed."),
            id="runtime-error",
        ),
    ],
)
async def test_closing_client_while_request_in_flight_raises_client_closed_error(
    respx2_router: respx2.MockRouter,
    *,
    owns_client: bool,
    wire_exc: Exception,
) -> None:
    """Closing a client during an in-flight request maps ReadError/ReadTimeout/RuntimeError.

    Measured on httpx2 2.18.1: closing an AsyncClient during a real in-flight request raises
    `httpx2.ReadError` on both `asyncio` and `trio`.
    """
    started = anyio.Event()
    closed = anyio.Event()

    async def _fail_after_close(_request: httpx2.Request) -> httpx2.Response:
        started.set()
        await closed.wait()
        raise wire_exc

    respx2_router.get(f"{BASE_URL}/healthz").mock(side_effect=_fail_after_close)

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
                    await owned_client.healthz()
            assert "Supplied" not in str(exc_info.value)
        else:
            supplied = httpx2.AsyncClient(trust_env=False)

            async def _close_supplied() -> None:
                await started.wait()
                await supplied.aclose()
                closed.set()

            tg.start_soon(_close_supplied)
            async with PachinkoClient(BASE_URL, http_client=supplied) as client:
                with pytest.raises(ClientClosedError) as exc_info:
                    await client.healthz()
            assert "Supplied" in str(exc_info.value)

    assert exc_info.value.__cause__ is wire_exc


async def test_healthz_accepts_exact_ok_bytes(respx2_router: respx2.MockRouter) -> None:
    """GET /healthz returns HealthStatus(ok=True) on 200 with exact raw bytes b'ok'."""
    route = respx2_router.get(f"{BASE_URL}/healthz").respond(
        HTTP_OK,
        content=b"ok",
        headers={"Content-Type": "text/plain"},
    )
    async with PachinkoClient(BASE_URL) as client:
        status = await client.healthz()
    assert status == HealthStatus(ok=True)
    assert status.ok is True
    assert route.call_count == 1


@pytest.mark.parametrize(
    ("content", "content_type"),
    [
        (b"ok\n", "text/plain"),
        (b"", "text/plain"),
        (b"OK", "text/plain"),
        (b'{"ok": true}', "application/json"),
        ("ok".encode("utf-16"), "text/plain; charset=utf-16"),
        (b"\xef\xbb\xbfok", "text/plain; charset=utf-8-sig"),
        (b"bad", "text/plain; charset=hex"),
        (b"bad", "text/plain; charset=zlib"),
        (b"x", "text/plain; charset=utf-16"),
    ],
)
async def test_healthz_rejects_non_exact_ok_raw_bytes(
    respx2_router: respx2.MockRouter,
    content: bytes,
    content_type: str,
) -> None:
    """GET /healthz fails closed on any 200 raw bytes other than b'ok' (including bad charsets)."""
    respx2_router.get(f"{BASE_URL}/healthz").respond(
        HTTP_OK,
        content=content,
        headers={"Content-Type": content_type},
    )
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.healthz()
    assert exc_info.value.status_code == HTTP_OK


@pytest.mark.parametrize(
    ("raw_prefix", "expected_prefix"),
    [
        ("/a%2Fb/", "/a%2Fb"),
        ("/a%2541/", "/a%2541"),
        ("/x%3Fy/", "/x%3Fy"),
        ("/a%20b/", "/a%20b"),
        ("//x", "//x"),
        ("//x/", "//x"),
    ],
)
async def test_base_url_preserves_encoded_prefix_for_owned_and_supplied_clients(
    respx2_router: respx2.MockRouter,
    raw_prefix: str,
    expected_prefix: str,
) -> None:
    """Encoded and double-slash path prefixes are preserved verbatim on base_url and raw_path."""
    expected_base = f"{BASE_URL}{expected_prefix}"
    expected_raw_path = f"{expected_prefix}/readyz".encode("ascii")
    route = respx2_router.route(method="GET", host="pachinko.invalid").respond(HTTP_NO_CONTENT)

    async with PachinkoClient(f"{BASE_URL}{raw_prefix}") as owned_client:
        assert owned_client.base_url == expected_base
        assert await owned_client.readyz() == ReadinessStatus(ready=True, message=None)

    async with (
        httpx2.AsyncClient() as supplied,
        PachinkoClient(f"{BASE_URL}{raw_prefix}", http_client=supplied) as supplied_client,
    ):
        assert supplied_client.base_url == expected_base
        assert await supplied_client.readyz() == ReadinessStatus(ready=True, message=None)

    assert [call.request.url.raw_path for call in route.calls] == [
        expected_raw_path,
        expected_raw_path,
    ]


@pytest.mark.parametrize(
    ("content", "content_type"),
    [
        (b"bad", "text/plain; charset=hex"),
        (b"bad", "text/plain; charset=zlib"),
        (b"x", "text/plain; charset=utf-16"),
    ],
)
async def test_readyz_non_empty_204_ignores_hostile_charset_headers(
    respx2_router: respx2.MockRouter,
    content: bytes,
    content_type: str,
) -> None:
    """Non-empty 204 responses with hostile charsets fail closed with ProtocolError."""
    respx2_router.get(f"{BASE_URL}/readyz").respond(
        HTTP_NO_CONTENT,
        content=content,
        headers={"Content-Type": content_type},
    )
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.readyz()
    assert exc_info.value.status_code == HTTP_NO_CONTENT


async def test_readyz_maps_204_and_503_not_ready(respx2_router: respx2.MockRouter) -> None:
    """GET /readyz maps 204 empty to ready=True and 503 not_ready to ready=False with message."""
    respx2_router.get(f"{BASE_URL}/readyz").mock(
        side_effect=[
            httpx2.Response(HTTP_NO_CONTENT),
            httpx2.Response(
                HTTP_SERVICE_UNAVAILABLE,
                json={"error": "not_ready", "message": "starting"},
            ),
            httpx2.Response(
                HTTP_SERVICE_UNAVAILABLE,
                json={"error": "not_ready", "message": "stopping", "extra": 1},
            ),
        ]
    )
    async with PachinkoClient(BASE_URL) as client:
        assert await client.readyz() == ReadinessStatus(ready=True, message=None)
        assert await client.readyz() == ReadinessStatus(ready=False, message="starting")
        assert await client.readyz() == ReadinessStatus(ready=False, message="stopping")


async def test_readyz_fail_closed_and_other_refusals(respx2_router: respx2.MockRouter) -> None:
    """GET /readyz fails closed on malformed 204/503 or bad status and maps other refusals."""
    respx2_router.get(f"{BASE_URL}/readyz").mock(
        side_effect=[
            httpx2.Response(HTTP_NO_CONTENT, content=b"unexpected"),
            httpx2.Response(
                HTTP_SERVICE_UNAVAILABLE,
                json={"error": "bad_request", "message": "wrong"},
            ),
            httpx2.Response(HTTP_SERVICE_UNAVAILABLE, text="plain error"),
            httpx2.Response(
                HTTP_BAD_REQUEST,
                json={"error": "not_ready", "message": "wrong status"},
            ),
            httpx2.Response(
                HTTP_REQUEST_TIMEOUT,
                json={"error": "request_timeout", "message": "busy"},
            ),
        ]
    )
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as non_empty_204:
            await client.readyz()
        assert non_empty_204.value.status_code == HTTP_NO_CONTENT

        with pytest.raises(ProtocolError) as wrong_503:
            await client.readyz()
        assert wrong_503.value.status_code == HTTP_SERVICE_UNAVAILABLE

        with pytest.raises(ProtocolError) as non_json_503:
            await client.readyz()
        assert non_json_503.value.status_code == HTTP_SERVICE_UNAVAILABLE

        with pytest.raises(ProtocolError) as wrong_status_not_ready:
            await client.readyz()
        assert wrong_status_not_ready.value.status_code == HTTP_BAD_REQUEST

        with pytest.raises(RequestTimeoutError) as timeout_err:
            await client.readyz()
        assert timeout_err.value.status_code == HTTP_REQUEST_TIMEOUT
        assert timeout_err.value.code == "request_timeout"


@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
async def test_readyz_rejects_non_standard_json_constants(
    respx2_router: respx2.MockRouter,
    constant: bytes,
) -> None:
    """GET /readyz 503 bodies containing NaN, Infinity, or -Infinity fail closed."""
    body = b'{"error": "not_ready", "message": "starting", "extra": ' + constant + b"}"
    respx2_router.get(f"{BASE_URL}/readyz").respond(
        HTTP_SERVICE_UNAVAILABLE,
        content=body,
        headers={"Content-Type": "application/json"},
    )
    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(ProtocolError) as exc_info:
            await client.readyz()
    assert exc_info.value.status_code == HTTP_SERVICE_UNAVAILABLE
    assert exc_info.value.body_excerpt == body.decode("utf-8")


@pytest.mark.parametrize(
    ("env_var", "env_val", "cause_type"),
    [
        pytest.param(
            "HTTP_PROXY",
            "http://127.0.0.1:abc",
            httpx2.InvalidURL,
            id="malformed-proxy",
        ),
        pytest.param("HTTP_PROXY", "ftp://127.0.0.1:8080", ValueError, id="unsupported-scheme"),
        pytest.param("HTTP_PROXY", "socks5://127.0.0.1:1080", ImportError, id="socks-no-socksio"),
        pytest.param(
            "SSL_CERT_FILE",
            "/nonexistent/pachinko-missing-ca.pem",
            OSError,
            id="missing-ssl-cert-file",
        ),
    ],
)
async def test_trust_env_invalid_proxy_or_cert_env_raises_invalid_argument_and_stays_unopened(
    monkeypatch: pytest.MonkeyPatch,
    env_var: str,
    env_val: str,
    cause_type: type[Exception],
) -> None:
    """With trust_env=True, bad proxy/CA env vars fail __aenter__ with InvalidArgumentError."""
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(env_var, env_val)

    client = PachinkoClient(BASE_URL, trust_env=True)
    with pytest.raises(InvalidArgumentError) as exc_info:
        async with client:
            pytest.fail("bad trust_env config must fail __aenter__")
    assert isinstance(exc_info.value.__cause__, cause_type)

    # Client stayed unopened (NEW): route call raises ClientClosedError and re-entry works
    # once the invalid environment variable is cleared.
    with pytest.raises(ClientClosedError):
        await client.healthz()
    monkeypatch.delenv(env_var, raising=False)
    async with client:
        assert client.base_url == BASE_URL


@pytest.mark.parametrize(
    ("env_var", "env_val"),
    [
        pytest.param("HTTP_PROXY", "http://127.0.0.1:abc", id="malformed-proxy"),
        pytest.param("HTTP_PROXY", "ftp://127.0.0.1:8080", id="unsupported-scheme"),
        pytest.param("HTTP_PROXY", "socks5://127.0.0.1:1080", id="socks-no-socksio"),
        pytest.param(
            "SSL_CERT_FILE",
            "/nonexistent/pachinko-missing-ca.pem",
            id="missing-ssl-cert-file",
        ),
    ],
)
async def test_trust_env_false_ignores_bad_proxy_and_cert_env_vars(
    respx2_router: respx2.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    env_var: str,
    env_val: str,
) -> None:
    """With trust_env=False, bad proxy and CA env vars are ignored and healthz succeeds."""
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(env_var, env_val)

    respx2_router.get(f"{BASE_URL}/healthz").respond(HTTP_OK, content=b"ok")
    async with PachinkoClient(BASE_URL, trust_env=False) as client:
        assert await client.healthz() == HealthStatus(ok=True)


@pytest.mark.parametrize(
    "bad_host_url",
    [
        pytest.param("http://a..b", id="empty-middle-label"),
        pytest.param("http://" + ("a" * 64) + ".invalid", id="overlong-64-char-label"),
    ],
)
@pytest.mark.parametrize("owns_client", [True, False], ids=["owned", "supplied"])
async def test_unencodable_idna_host_raises_transport_error_on_both_backends(
    bad_host_url: str,
    *,
    owns_client: bool,
) -> None:
    """Hosts DNS cannot represent raise exact chained TransportError on asyncio and trio."""
    if owns_client:
        async with PachinkoClient(bad_host_url) as client:
            with pytest.raises(TransportError) as exc_info:
                await client.healthz()
    else:
        async with (
            httpx2.AsyncClient(trust_env=False) as supplied,
            PachinkoClient(bad_host_url, http_client=supplied) as client,
        ):
            with pytest.raises(TransportError) as exc_info:
                await client.healthz()
    assert type(exc_info.value) is TransportError
    assert exc_info.value.__cause__ is not None


async def test_supplied_client_with_unencodable_proxy_host_raises_transport_error() -> None:
    """A supplied client with an unencodable proxy host raises exact chained TransportError."""
    async with (
        httpx2.AsyncClient(proxy="http://a..b:8080", trust_env=False) as supplied,
        PachinkoClient(BASE_URL, http_client=supplied) as client,
    ):
        with pytest.raises(TransportError) as exc_info:
            await client.healthz()
    assert type(exc_info.value) is TransportError
    assert exc_info.value.__cause__ is not None
