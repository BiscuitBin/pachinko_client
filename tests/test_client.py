# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""The client's own life: its settings, opening, closing, and lost requests."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from http import HTTPStatus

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
    TransportError,
    TransportTimeoutError,
)
from routes import BASE_URL, ROUTES, Route

ENVIRONMENT = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)
ownership = pytest.mark.parametrize("owned", [True, False], ids=["owned", "supplied"])


@asynccontextmanager
async def opened(base_url: str = BASE_URL, *, owned: bool) -> AsyncIterator[PachinkoClient]:
    """Open a client over its own HTTP client, or over a supplied one."""
    if owned:
        async with PachinkoClient(base_url) as client:
            yield client
        return
    async with (
        httpx2.AsyncClient(base_url="http://other.invalid", trust_env=False) as http_client,
        PachinkoClient(base_url, http_client=http_client) as client,
    ):
        yield client


# ---------------------------------------------------------------- settings ---


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("HTTP://Host.invalid:80/", "http://host.invalid"),
        ("https://h.invalid:8443/a%2Fb/é//", "https://h.invalid:8443/a%2Fb/%C3%A9"),
        ("http://[::1]:1/x", "http://[::1]:1/x"),
        ("http://münchen.invalid", "http://xn--mnchen-3ya.invalid"),
    ],
)
def test_base_url_has_one_canonical_form(raw: str, canonical: str) -> None:
    """Scheme and host are lower-cased, trailing slashes go, and doing it twice changes nothing."""
    assert PachinkoClient(raw).base_url == canonical
    assert PachinkoClient(canonical).base_url == canonical


@pytest.mark.parametrize(
    "raw",
    [
        *("", "h", "ftp://h", "http:/h", "http://", "http://:80", "http://h:0", "http://h:65536"),
        *("http://h:x", "http://u@h", "http://@h", "http://h?q", "http://h/?", "http://h#f"),
        *(" http://h", "http://h\n", "http://h/\x01", "http://h/\x7f", "http://a b", "http://["),
        *("http://\ud800", "http://a_.xn--a", "http://\u2024", b"http://h", None),
    ],
)
def test_base_url_refuses_anything_else(raw: str) -> None:
    """Only an http(s) scheme, a host, a port and a path make a base URL."""
    with pytest.raises(InvalidArgumentError):
        PachinkoClient(raw)


@pytest.mark.parametrize("timeout", [0, -1, True, float("nan"), float("inf"), "1", None])
def test_timeout_number_is_checked(timeout: float) -> None:
    """One number stands for four phases and must suit them all."""
    with pytest.raises(InvalidArgumentError):
        PachinkoClient(BASE_URL, timeout=timeout)


@pytest.mark.parametrize(
    ("setting", "sent"),
    [
        (DEFAULT_TIMEOUT, {"connect": 5.0, "read": 35.0, "write": 10.0, "pool": 5.0}),
        (3, {"connect": 3, "read": 3, "write": 3, "pool": 3}),
        (ClientTimeout(read=None), {"connect": 5.0, "read": None, "write": 10.0, "pool": 5.0}),
    ],
)
async def test_supplied_client_gets_our_url_timeout_and_no_redirects(
    setting: ClientTimeout | float,
    sent: dict[str, float | None],
    respx2_router: respx2.MockRouter,
) -> None:
    """Every request carries the settings, whatever the supplied client's own say."""
    respx2_router.route().respond(302, headers={"location": "http://other.invalid"})

    async with httpx2.AsyncClient(
        base_url="http://other.invalid", follow_redirects=True, timeout=99, trust_env=False
    ) as http_client:
        async with PachinkoClient(
            BASE_URL + "/x%2Fy/", timeout=setting, http_client=http_client
        ) as client:
            with pytest.raises(ProtocolError):
                await client.healthz()
        assert not http_client.is_closed

    (call,) = respx2_router.calls
    assert str(call.request.url) == BASE_URL + "/x%2Fy/healthz"
    assert call.request.extensions["timeout"] == sent


async def test_owned_client_keeps_the_path_prefix_and_dot_segments(
    respx2_router: respx2.MockRouter,
) -> None:
    """Joining the base URL and the path does not normalize either again."""
    respx2_router.route().respond(200, json={"outcome": "created"})

    async with PachinkoClient(BASE_URL + "/x%2Fy") as client:
        await client.publish("..", ".", 1, b"")

    assert respx2_router.calls.last.request.url.raw_path == b"/x%2Fy/records/%2E%2E/%2E"
    assert respx2_router.calls.last.request.extensions["timeout"]["read"] == DEFAULT_TIMEOUT.read


@pytest.mark.parametrize("trust_env", [True, False])
async def test_trust_env_belongs_to_owned_clients(*, trust_env: bool) -> None:
    """A supplied client has already decided."""
    async with httpx2.AsyncClient(trust_env=False) as http_client:
        with pytest.raises(InvalidArgumentError, match="trust_env cannot be set"):
            PachinkoClient(BASE_URL, trust_env=trust_env, http_client=http_client)


@pytest.mark.parametrize(
    ("name", "value", "cause"),
    [
        ("HTTP_PROXY", "http://127.0.0.1:abc", httpx2.InvalidURL),
        ("HTTP_PROXY", "ftp://127.0.0.1:8080", ValueError),
        ("HTTP_PROXY", "socks5://127.0.0.1:1080", ImportError),
        ("SSL_CERT_FILE", "/nonexistent/ca.pem", OSError),
    ],
)
async def test_bad_environment_matters_only_if_trusted(
    name: str,
    value: str,
    cause: type[Exception],
    monkeypatch: pytest.MonkeyPatch,
    respx2_router: respx2.MockRouter,
) -> None:
    """A bad proxy or certificate setting stops the client opening, and it may try again."""
    respx2_router.route().respond(200, content=b"ok")
    for variable in ENVIRONMENT:
        monkeypatch.delenv(variable, raising=False)
        monkeypatch.delenv(variable.lower(), raising=False)
    monkeypatch.setenv(name, value)

    async with PachinkoClient(BASE_URL) as client:
        assert await client.healthz() == HealthStatus()
    trusting = PachinkoClient(BASE_URL, trust_env=True)
    with pytest.raises(InvalidArgumentError) as caught:
        await trusting.__aenter__()
    assert isinstance(caught.value.__cause__, cause)
    monkeypatch.delenv(name)
    async with trusting as client:
        assert await client.healthz() == HealthStatus()


# --------------------------------------------------------------- lifecycle ---


@pytest.mark.parametrize("route", ROUTES, ids=lambda route: route.name)
async def test_routes_need_an_open_client(route: Route, respx2_router: respx2.MockRouter) -> None:
    """Before entering, after leaving, or over a closed HTTP client, nothing is sent."""
    client = PachinkoClient(BASE_URL)
    with pytest.raises(ClientClosedError, match="must be entered"):
        await route.call(client)
    async with client:
        pass
    with pytest.raises(ClientClosedError, match="must be entered"):
        await route.call(client)

    http_client = httpx2.AsyncClient(trust_env=False)
    async with PachinkoClient(BASE_URL, http_client=http_client) as client:
        await http_client.aclose()
        with pytest.raises(ClientClosedError, match="Supplied"):
            await route.call(client)

    assert respx2_router.calls.call_count == 0


async def test_closed_client_wins_over_a_bad_argument() -> None:
    """The state is checked first."""
    with pytest.raises(ClientClosedError):
        await PachinkoClient(BASE_URL).publish_batch([])


async def test_client_is_entered_once() -> None:
    """An open client refuses a second entry, and a closed one stays closed."""
    client = PachinkoClient(BASE_URL)
    async with client:
        with pytest.raises(InvalidArgumentError, match="already open"):
            await client.__aenter__()
    with pytest.raises(ClientClosedError, match="cannot be re-entered"):
        await client.__aenter__()


async def test_client_does_not_open_over_a_closed_http_client() -> None:
    """The supplied client must still be usable."""
    http_client = httpx2.AsyncClient(trust_env=False)
    await http_client.aclose()

    with pytest.raises(ClientClosedError, match="closed supplied"):
        await PachinkoClient(BASE_URL, http_client=http_client).__aenter__()


@pytest.mark.parametrize("body_raises", [True, False])
async def test_close_finishes_under_cancellation(*, body_raises: bool) -> None:
    """A cancellation during close arrives after it, unless the body has its own error."""
    closed: list[bool] = []

    class SlowToClose(httpx2.AsyncClient):
        async def aclose(self) -> None:
            outer.cancel()
            await anyio.lowlevel.checkpoint()
            await super().aclose()
            closed.append(self.is_closed)

    class SlowClient(PachinkoClient):
        def _new_http_client(self) -> httpx2.AsyncClient:
            return SlowToClose(base_url=self.base_url, trust_env=False)

    error = KeyError("body")

    async def use_client() -> None:
        async with SlowClient(BASE_URL):
            if body_raises:
                raise error
        pytest.fail("the cancellation was lost")

    with anyio.CancelScope() as outer:
        if body_raises:
            with pytest.raises(KeyError) as caught:
                await use_client()
            assert caught.value is error
        else:
            await use_client()

    assert closed == [True]
    assert outer.cancelled_caught is not body_raises


# ----------------------------------------------------------- lost requests ---


@pytest.mark.parametrize(
    ("raised", "error"),
    [
        (httpx2.ConnectError("x"), TransportError),
        (httpx2.RemoteProtocolError("x"), TransportError),
        (httpx2.DecodingError("x"), TransportError),
        (httpx2.TooManyRedirects("x"), TransportError),
        (httpx2.StreamClosed(), TransportError),
        (httpx2.HTTPError("x"), TransportError),
        (httpx2.CookieConflict("x"), TransportError),
        (httpx2.ReadTimeout("x"), TransportTimeoutError),
        (httpx2.PoolTimeout("x"), TransportTimeoutError),
        (httpx2.InvalidURL("x"), InvalidArgumentError),
    ],
)
@ownership
async def test_http_errors_become_ours(
    raised: Exception, error: type[Exception], respx2_router: respx2.MockRouter, *, owned: bool
) -> None:
    """No httpx2 error gets out, and none is retried."""
    respx2_router.route().side_effect = raised

    async with opened(owned=owned) as client:
        with pytest.raises(error) as caught:
            await client.healthz()

    assert type(caught.value) is error
    assert caught.value.__cause__ is raised
    assert respx2_router.calls.call_count == 1


@pytest.mark.parametrize(
    "raised", [KeyError("x"), RuntimeError("x"), UnicodeEncodeError("idna", "a..b", 2, 3, "empty")]
)
async def test_foreign_errors_are_left_alone(
    raised: Exception, respx2_router: respx2.MockRouter
) -> None:
    """What a caller's own transport or hook raises is the caller's."""
    respx2_router.route().side_effect = raised

    async with PachinkoClient(BASE_URL) as client:
        with pytest.raises(type(raised)) as caught:
            await client.healthz()

    assert caught.value is raised


@pytest.mark.parametrize(
    "raised",
    [
        httpx2.ReadTimeout("x"),
        httpx2.StreamClosed(),
        httpx2.HTTPError("x"),
        httpx2.CookieConflict("x"),
        RuntimeError("x"),
    ],
)
@ownership
async def test_closing_during_a_request_reads_as_closed(
    raised: Exception, respx2_router: respx2.MockRouter, *, owned: bool
) -> None:
    """However the lost request fails, the reason is the closed client."""
    http_client = None if owned else httpx2.AsyncClient(trust_env=False)
    client = PachinkoClient(BASE_URL, http_client=http_client)

    async def close_and_fail(_request: httpx2.Request) -> httpx2.Response:
        if http_client is None:
            await client.__aexit__(None, None, None)
        else:
            await http_client.aclose()
        raise raised

    respx2_router.route().side_effect = close_and_fail

    async with client:
        with pytest.raises(ClientClosedError) as caught:
            await client.acquire_lease("c", 1)

    assert caught.value.__cause__ is raised


@pytest.mark.parametrize("host", ["a..b", "a" * 64 + ".invalid"])
@ownership
async def test_host_that_dns_cannot_carry_is_a_transport_error(host: str, *, owned: bool) -> None:
    """The lookup fails alike on both backends, though trio raises a bare `UnicodeError`."""
    async with opened(f"http://{host}", owned=owned) as client:
        with pytest.raises(TransportError) as caught:
            await client.healthz()

    assert caught.value.__cause__ is not None


async def test_proxy_that_dns_cannot_carry_is_a_transport_error() -> None:
    """A proxy's host is looked up in the same way."""
    async with (
        httpx2.AsyncClient(proxy="http://a..b:8080", trust_env=False) as http_client,
        PachinkoClient(BASE_URL, http_client=http_client) as client,
    ):
        with pytest.raises(TransportError):
            await client.healthz()


async def _raise_for_status(response: httpx2.Response) -> None:
    response.raise_for_status()


async def _read_twice(response: httpx2.Response) -> None:
    await response.aclose()
    await response.aread()


async def _look_up_a_bad_host(_response: httpx2.Response) -> None:
    "a..b".encode("idna")


@pytest.mark.parametrize(
    ("hook", "error"),
    [
        (_raise_for_status, ProtocolError),
        (_read_twice, TransportError),
        (_look_up_a_bad_host, UnicodeError),
    ],
)
async def test_response_hook_errors(
    hook: Callable[[httpx2.Response], Awaitable[None]],
    error: type[Exception],
    respx2_router: respx2.MockRouter,
) -> None:
    """A hook's httpx2 error is mapped like any other; its `UnicodeError` is not a lookup."""

    async def body() -> AsyncIterator[bytes]:
        yield b"unread"

    respx2_router.route().respond(500, content=body())

    async with (
        httpx2.AsyncClient(event_hooks={"response": [hook]}, trust_env=False) as http_client,
        PachinkoClient(BASE_URL, http_client=http_client) as client,
    ):
        with pytest.raises(error) as caught:
            await client.healthz()

    if isinstance(caught.value, ProtocolError):
        assert caught.value.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        assert caught.value.body_excerpt is None
        assert isinstance(caught.value.__cause__, httpx2.HTTPStatusError)
