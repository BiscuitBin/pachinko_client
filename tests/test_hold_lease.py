# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for live `Batch`/`Lease` methods, `lease.hold()`, and Round 5 error formatting."""

import inspect
import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import FrozenInstanceError, dataclass, field
from http import HTTPStatus

import anyio
import anyio.abc
import anyio.lowlevel
import httpx2
import pytest
import respx2
from inline_snapshot import snapshot
from typer.testing import CliRunner

from pachinko_client import (
    BadRequestError,
    Batch,
    BodyTooLargeError,
    ClientClosedError,
    HeldRecord,
    InvalidArgumentError,
    Lease,
    LeaseId,
    LeaseLostError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    LeaseReleaseError,
    Mark,
    MarkResult,
    NotReadyError,
    PachinkoClient,
    PocketFate,
    ProtocolError,
    PulledRecord,
    PullTimeoutError,
    ReleaseResult,
    RenewResult,
    RequestTimeoutError,
    TransportError,
    TransportTimeoutError,
    encode_payload,
)
from pachinko_client._client import configure_hold_timing, get_held_lease_ids
from pachinko_client._hold_lease import HoldTiming, _safe_cause_class_name
from pachinko_client.cli import app as cli_app
from snapshot_views import error_view

BASE_URL = "http://pachinko.invalid"
CONSUMER_ID = "consumer-1"
LEASE_V7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"
LEASE_V7_ALT = "01960c90-7c4e-7b2a-9a1b-abcdef012345"
LEASE_V4 = "550e8400-e29b-41d4-a716-446655440000"
POCKET_KEY = "orders"
RECORD_KEY_1 = "rec-1"
RECORD_KEY_2 = "rec-2"
BASE_WALL_S = 1_700_000_000.0
BASE_MONO_S = 1_000.0
TTL_300_S = 300.0
TTL_10_S = 10.0
TTL_3_S = 3.0
ONE_SECOND = 1.0
TWO_RENEWS = 2
THREE_RENEWS = 3
TWO_CALLS = 2
THREE_CALLS = 3
FOUR_CALLS = 4
FIVE_CALLS = 5
TWO_NOTES = 2
EXTENDED_DELAY_FLOOR_S = 100.0
# Real wall-clock bound used ONLY where anyio.move_on_after must fire (attempt/release timeout).
TINY_TIMEOUT_S = 0.03
LONG_LOCK_SLEEP_S = 0.08
WATCHDOG_BOUND_S = 2.0
HUGE_NAME_LEN = 10_000_000
HUGE_UNPRINTABLE_INT = 10**5000


def _ms(wall_seconds: float) -> int:
    """Convert wall-clock seconds to integer epoch milliseconds."""
    return round(wall_seconds * 1000.0)


def _pulled_record_payload(record_key: str = RECORD_KEY_1, rank: int = 1) -> dict[str, object]:
    return {
        "record_key": record_key,
        "rank": rank,
        "payload": encode_payload(b"payload"),
    }


def _held_record_payload(
    record_key: str = RECORD_KEY_1,
    rank: int = 1,
    mark: str = "unsettled",
) -> dict[str, object]:
    return {
        "record_key": record_key,
        "rank": rank,
        "payload": encode_payload(b"payload"),
        "mark": mark,
    }


def _batch_json(
    *,
    lease_id: str = LEASE_V7,
    pocket_key: str = POCKET_KEY,
    expires_at: int,
    records: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "outcome": "batch",
        "lease_id": lease_id,
        "pocket_key": pocket_key,
        "expires_at": expires_at,
        "records": [_pulled_record_payload()] if records is None else records,
    }


def _lease_json(
    *,
    lease_id: str = LEASE_V7,
    pocket_key: str = POCKET_KEY,
    expires_at: int,
    records: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "lease_id": lease_id,
        "pocket_key": pocket_key,
        "expires_at": expires_at,
        "records": [_held_record_payload()] if records is None else records,
    }


def _release_json(
    *,
    lease_id: str = LEASE_V7,
    pocket: str = "idle",
) -> dict[str, object]:
    return {"pocket": pocket, "lease_id": lease_id}


def _refusal_json(code: str, message: str = "refused") -> dict[str, str]:
    return {"error": code, "message": message}


class _FakeHoldClock:
    """Deterministic fake wall/monotonic clock + gate-controlled sleep for `HoldTiming`."""

    def __init__(
        self,
        *,
        wall_s: float = BASE_WALL_S,
        mono_s: float = BASE_MONO_S,
        auto_advance: bool = False,
    ) -> None:
        self.wall_s = wall_s
        self.mono_s = mono_s
        self.auto_advance = auto_advance
        self.delays: list[float] = []
        self.pass_through = False
        self._started: list[anyio.Event] = []
        self._release: list[anyio.Event] = []
        self._custom_advances: dict[int, tuple[float, float]] = {}

    def wall_time(self) -> float:
        return self.wall_s

    def monotonic(self) -> float:
        return self.mono_s

    def advance(self, delta_s: float, *, wall_delta_s: float | None = None) -> None:
        """Advance virtual monotonic clock (and wall clock by `wall_delta_s` or `delta_s`)."""
        self.mono_s += delta_s
        self.wall_s += delta_s if wall_delta_s is None else wall_delta_s

    def _ensure_slot(self, index: int) -> None:
        while len(self._started) <= index:
            ev_started = anyio.Event()
            ev_release = anyio.Event()
            if self.pass_through:
                ev_started.set()
                ev_release.set()
            self._started.append(ev_started)
            self._release.append(ev_release)

    async def sleep(self, delay: float) -> None:
        idx = len(self.delays)
        self.delays.append(delay)
        self._ensure_slot(idx)
        self._started[idx].set()
        if self.pass_through:
            await anyio.lowlevel.checkpoint()
            return
        if self.auto_advance:
            await anyio.lowlevel.checkpoint()
            self.mono_s += delay
            self.wall_s += delay
            return
        await self._release[idx].wait()
        if idx in self._custom_advances:
            mono_d, wall_d = self._custom_advances.pop(idx)
            self.mono_s += mono_d
            self.wall_s += wall_d
        else:
            self.mono_s += delay
            self.wall_s += delay

    async def wait_started(self, count: int) -> None:
        """Wait until at least `count` sleep calls have started (immediate in pass-through)."""
        if self.pass_through:
            return
        self._ensure_slot(count - 1)
        await self._started[count - 1].wait()

    def release(
        self,
        count: int,
        *,
        mono_advance: float | None = None,
        wall_advance: float | None = None,
    ) -> None:
        """Unblock the `count`-th (1-based) sleep call."""
        idx = count - 1
        self._ensure_slot(idx)
        if mono_advance is not None or wall_advance is not None:
            default_d = self.delays[idx] if idx < len(self.delays) else 0.0
            m_adv = default_d if mono_advance is None else mono_advance
            w_adv = m_adv if wall_advance is None else wall_advance
            self._custom_advances[idx] = (m_adv, w_adv)
        self._release[idx].set()

    async def step(
        self,
        count: int,
        *,
        mono_advance: float | None = None,
        wall_advance: float | None = None,
    ) -> None:
        """Wait for sleep `count` to start, then release it."""
        await self.wait_started(count)
        self.release(count, mono_advance=mono_advance, wall_advance=wall_advance)

    def open_pass_through(self) -> None:
        """Unblock every current and future `sleep` and `wait_started` call (watchdog rescue)."""
        self.pass_through = True
        for ev in self._started:
            ev.set()
        for ev in self._release:
            ev.set()

    def timing(
        self,
        *,
        renew_attempt_timeout: float = 10.0,
        release_timeout: float = 5.0,
    ) -> HoldTiming:
        return HoldTiming(
            renew_attempt_timeout=renew_attempt_timeout,
            release_timeout=release_timeout,
            wall_time=self.wall_time,
            monotonic=self.monotonic,
            sleep=self.sleep,
        )


@dataclass(slots=True)
class _Watchdog:
    """In-test sibling watchdog that opens every gate after a bounded real wait."""

    fired: bool = False
    _done: anyio.Event = field(default_factory=anyio.Event)

    def stop(self) -> None:
        self._done.set()

    def spawn(
        self,
        tg: anyio.abc.TaskGroup,
        *,
        gates: Sequence[anyio.Event] = (),
        clock: _FakeHoldClock | None = None,
        cancel_scopes: Sequence[anyio.CancelScope] = (),
        bound_seconds: float = WATCHDOG_BOUND_S,
    ) -> None:
        tg.start_soon(self._run, gates, clock, cancel_scopes, bound_seconds)

    async def _run(
        self,
        gates: Sequence[anyio.Event],
        clock: _FakeHoldClock | None,
        cancel_scopes: Sequence[anyio.CancelScope],
        bound_seconds: float,
    ) -> None:
        with anyio.move_on_after(bound_seconds):
            await self._done.wait()
            return
        self.fired = True
        if clock is not None:
            clock.open_pass_through()
        for gate in gates:
            gate.set()
        for scope in cancel_scopes:
            scope.cancel()


@pytest.fixture
def hold_router() -> Iterator[respx2.MockRouter]:
    """Provide a mock router enforcing mocking while permitting skipped-route checks."""
    with respx2.MockRouter(assert_all_called=False, assert_all_mocked=True) as router:
        yield router


async def _acquire_batch(
    client: PachinkoClient,
    hold_router: respx2.MockRouter,
    *,
    expires_at: int,
    base_url: str = BASE_URL,
) -> Batch:
    """Acquire a live `Batch` via `acquire_lease`."""
    hold_router.post(f"{base_url}/consumers/{CONSUMER_ID}/pull").respond(
        HTTPStatus.OK,
        json=_batch_json(
            lease_id=LEASE_V7,
            pocket_key=POCKET_KEY,
            expires_at=expires_at,
        ),
    )
    result = await client.acquire_lease(CONSUMER_ID, 5)
    assert isinstance(result, Batch)
    return result


async def _acquire_live_object(
    client: PachinkoClient,
    hold_router: respx2.MockRouter,
    *,
    kind: str,
    expires_at: int,
    base_url: str = BASE_URL,
) -> Batch | Lease:
    """Acquire either a live `Batch` (via `acquire_lease`) or live `Lease` (via `get_lease`)."""
    if kind == "batch":
        return await _acquire_batch(
            client,
            hold_router,
            expires_at=expires_at,
            base_url=base_url,
        )
    hold_router.get(f"{base_url}/consumers/{CONSUMER_ID}/lease").respond(
        HTTPStatus.OK,
        json=_lease_json(
            lease_id=LEASE_V7,
            pocket_key=POCKET_KEY,
            expires_at=expires_at,
        ),
    )
    lease = await client.get_lease(CONSUMER_ID)
    assert isinstance(lease, Lease)
    return lease


async def _ack_record(obj: Batch | Lease, index: int = 0) -> MarkResult:
    """Ack `obj.records[index]` with mypy-clean narrowing over `Batch | Lease`."""
    if isinstance(obj, Batch):
        return await obj.ack(obj.records[index])
    return await obj.ack(obj.records[index])


async def _nack_record(obj: Batch | Lease, index: int = 0) -> MarkResult:
    """Nack `obj.records[index]` with mypy-clean narrowing over `Batch | Lease`."""
    if isinstance(obj, Batch):
        return await obj.nack(obj.records[index])
    return await obj.nack(obj.records[index])


@dataclass(slots=True)
class _GatedReleaseProbe:
    """Gate an HTTP release stub so a test can cancel an outer scope while it is in flight."""

    lease_id: str
    fails: bool = False
    started: anyio.Event = field(default_factory=anyio.Event)
    unblock: anyio.Event = field(default_factory=anyio.Event)
    completed: bool = False
    cancelled: bool = False

    async def handle(self, _request: httpx2.Request) -> httpx2.Response:
        self.started.set()
        try:
            await self.unblock.wait()
        except BaseException:
            self.cancelled = True
            raise
        self.completed = True
        if self.fails:
            return httpx2.Response(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json=_refusal_json("not_ready", "release failed"),
            )
        return httpx2.Response(HTTPStatus.OK, json=_release_json(lease_id=self.lease_id))


# ---------------------------------------------------------------------------
# Criterion 1: Entry with far expires_at vs near/past; recovered Lease direct hold
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_hold_entry_far_expiry_sends_no_immediate_renew(
    hold_router: respx2.MockRouter,
    kind: str,
) -> None:
    """Entering `hold()` with `expires_at` +300 s out sends 0 renews and 1 exit release."""
    clock = _FakeHoldClock()
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": _ms(BASE_WALL_S + 600.0)},
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(pocket="idle"),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        obj = await _acquire_live_object(
            client,
            hold_router,
            kind=kind,
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with anyio.fail_after(WATCHDOG_BOUND_S):
            async with obj.hold() as held:
                assert held is obj
                await clock.wait_started(1)
                assert clock.delays == [pytest.approx(150.0)]
                assert renew_route.call_count == 0

    assert renew_route.call_count == 0
    assert release_route.call_count == 1
    assert obj.release_result == ReleaseResult(pocket=PocketFate.IDLE, lease_id=LeaseId(LEASE_V7))


@pytest.mark.parametrize("kind", ["batch", "lease"])
@pytest.mark.parametrize("remaining_s", [0.5, 1.0, -5.0], ids=["near-0.5s", "edge-1s", "past-5s"])
async def test_hold_entry_near_or_past_expiry_renews_at_once(
    hold_router: respx2.MockRouter,
    kind: str,
    remaining_s: float,
) -> None:
    """Entering `hold()` with `expires_at` <= 1 s away or past renews at once with zero sleep."""
    clock = _FakeHoldClock()
    renewed_at = _ms(BASE_WALL_S + TTL_300_S)
    renewed_event = anyio.Event()

    def _on_renew(_request: httpx2.Request) -> httpx2.Response:
        renewed_event.set()
        return httpx2.Response(HTTPStatus.OK, json={"expires_at": renewed_at})

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_on_renew,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(pocket="queued"),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        obj = await _acquire_live_object(
            client,
            hold_router,
            kind=kind,
            expires_at=_ms(BASE_WALL_S + remaining_s),
        )
        with anyio.fail_after(WATCHDOG_BOUND_S):
            async with obj.hold():
                await renewed_event.wait()
                await clock.wait_started(1)
                assert renew_route.call_count == 1
                assert obj.expires_at == renewed_at
                # First sleep happened AFTER the immediate renew, paced to half of 300 s.
                assert clock.delays == [pytest.approx(150.0)]

    assert release_route.call_count == 1
    assert obj.release_result == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(LEASE_V7),
    )


async def test_recovered_lease_from_get_lease_holds_directly_without_renew_first(
    hold_router: respx2.MockRouter,
) -> None:
    """Recovered `Lease` from `get_lease` enters `lease.hold()` directly with no manual renew."""
    clock = _FakeHoldClock()
    renewed_at = _ms(BASE_WALL_S + TTL_300_S)
    renew_done = anyio.Event()

    def _on_renew(_request: httpx2.Request) -> httpx2.Response:
        renew_done.set()
        return httpx2.Response(HTTPStatus.OK, json={"expires_at": renewed_at})

    hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").respond(
        HTTPStatus.REQUEST_TIMEOUT,
        json=_refusal_json("request_timeout", "owner busy"),
    )
    hold_router.get(f"{BASE_URL}/consumers/{CONSUMER_ID}/lease").respond(
        HTTPStatus.OK,
        json=_lease_json(expires_at=_ms(BASE_WALL_S + 0.2)),
    )
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_on_renew,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(pocket="idle"),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        with pytest.raises(PullTimeoutError):
            await client.acquire_lease(CONSUMER_ID, 5)
        recovered = await client.get_lease(CONSUMER_ID)
        assert isinstance(recovered, Lease)
        # No manual client.renew() needed before lease.hold().
        with anyio.fail_after(WATCHDOG_BOUND_S):
            async with recovered.hold():
                await renew_done.wait()
                assert recovered.expires_at == renewed_at

    assert renew_route.call_count == 1
    assert release_route.call_count == 1
    assert recovered.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(LEASE_V7),
    )


# ---------------------------------------------------------------------------
# Criterion 2: Half-remaining cadence, skew, equal expires_at, ack/nack/pull/renew, 1s gap
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ttl_s", "skew_s", "expected_first_delay", "expected_second_delay"),
    [
        pytest.param(TTL_300_S, 0.0, 150.0, 150.0, id="ttl-300s-no-skew"),
        pytest.param(TTL_10_S, 0.0, 5.0, 5.0, id="ttl-10s-no-skew"),
        pytest.param(TTL_3_S, 0.0, 1.5, 1.5, id="ttl-3s-no-skew"),
        pytest.param(TTL_300_S, 200.0, 250.0, 250.0, id="ttl-300s-200s-ahead"),
        pytest.param(TTL_300_S, 299.0, 299.5, 299.5, id="ttl-300s-299s-ahead"),
        pytest.param(TTL_300_S, -200.0, 50.0, 50.0, id="ttl-300s-200s-behind"),
        pytest.param(TTL_300_S, -400.0, 1.0, 1.0, id="ttl-300s-400s-behind-1s-gap"),
    ],
)
async def test_hold_renews_at_half_remaining_across_ttls_and_clock_skew(
    hold_router: respx2.MockRouter,
    ttl_s: float,
    skew_s: float,
    expected_first_delay: float,
    expected_second_delay: float,
) -> None:
    """Uncontended cadence matches half-remaining formula across TTLs and service clock skews."""
    clock = _FakeHoldClock()
    renew_count = 0

    def _service_expiry() -> int:
        # Service clock = local wall clock + skew_s.
        return _ms(clock.wall_s + skew_s + ttl_s)

    def _on_renew(_request: httpx2.Request) -> httpx2.Response:
        nonlocal renew_count
        renew_count += 1
        return httpx2.Response(HTTPStatus.OK, json={"expires_at": _service_expiry()})

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(side_effect=_on_renew)
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_service_expiry(),
        )
        with anyio.fail_after(WATCHDOG_BOUND_S):
            async with batch.hold():
                await clock.step(1)
                await clock.step(2)
                await clock.wait_started(3)

    assert clock.delays[:2] == [
        pytest.approx(expected_first_delay),
        pytest.approx(expected_second_delay),
    ]
    # For 400 s behind, entry renewed immediately (renew #1) before sleep #1.
    expected_renews = THREE_RENEWS if skew_s <= -ttl_s else TWO_RENEWS
    assert renew_count == expected_renews


async def test_hold_clock_301s_ahead_loses_lease_on_late_renew(
    hold_router: respx2.MockRouter,
) -> None:
    """Service clock 301 s ahead on 300 s TTL waits 300.5 s, hits 409 -> LeaseLostError."""
    clock = _FakeHoldClock()
    skew_s = 301.0
    service_deadline_s = BASE_WALL_S + TTL_300_S

    def _on_renew(_request: httpx2.Request) -> httpx2.Response:
        assert clock.wall_s > service_deadline_s
        return httpx2.Response(
            HTTPStatus.CONFLICT,
            json=_refusal_json("lease_not_active", "lease expired"),
        )

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_on_renew,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    body_gate = anyio.Event()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + skew_s + TTL_300_S),
                )

                async def _drive_clock() -> None:
                    await clock.step(1)

                tg.start_soon(_drive_clock)
                with pytest.raises(LeaseLostError) as exc_info:
                    async with batch.hold():
                        await body_gate.wait()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert clock.delays == [pytest.approx(300.5)]
    assert renew_route.call_count == 1
    assert release_route.call_count == 0
    assert isinstance(exc_info.value.cause, LeaseNotActiveError)


async def test_equal_expires_at_reply_recomputes_schedule_without_hammering(
    hold_router: respx2.MockRouter,
) -> None:
    """Equal `expires_at` reply from background renew paces at half remaining, not 1 s gap (N4)."""
    clock = _FakeHoldClock()
    fixed_expiry = _ms(BASE_WALL_S + TTL_300_S)
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": fixed_expiry},
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=fixed_expiry,
        )
        with anyio.fail_after(WATCHDOG_BOUND_S):
            async with batch.hold():
                # Sleep 1 (150 s) -> equal-expiry renew -> 150 s left -> Sleep 2 (75 s).
                await clock.step(1)
                await clock.step(2)
                await clock.wait_started(3)

    assert clock.delays == [
        pytest.approx(150.0),
        pytest.approx(75.0),
        pytest.approx(37.5),
    ]


async def test_ack_nack_pull_and_renew_push_out_next_background_renew(
    hold_router: respx2.MockRouter,
) -> None:
    """Periodic `ack` (every 20 s), `nack`, `pull`, and `renew` push out background renewal."""
    clock = _FakeHoldClock()
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=lambda _req: httpx2.Response(
            HTTPStatus.OK,
            json={"expires_at": _ms(clock.wall_s + TTL_300_S)},
        ),
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/ack").mock(
        side_effect=lambda _req: httpx2.Response(
            HTTPStatus.OK,
            json={"expires_at": _ms(clock.wall_s + TTL_300_S)},
        ),
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/nack").mock(
        side_effect=lambda _req: httpx2.Response(
            HTTPStatus.OK,
            json={"expires_at": _ms(clock.wall_s + TTL_300_S)},
        ),
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )

    pull_calls = 0

    def _pull_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal pull_calls
        pull_calls += 1
        if pull_calls == 1:
            return httpx2.Response(
                HTTPStatus.OK,
                json=_batch_json(
                    expires_at=_ms(clock.wall_s + TTL_300_S),
                    records=[
                        _pulled_record_payload(RECORD_KEY_1, 1),
                        _pulled_record_payload(RECORD_KEY_2, 2),
                    ],
                ),
            )
        return httpx2.Response(
            HTTPStatus.OK,
            json=_batch_json(
                expires_at=_ms(clock.wall_s + 360.0),
                records=[_pulled_record_payload("rec-3", 3)],
            ),
        )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
            side_effect=_pull_side_effect,
        )
        batch = await client.acquire_lease(CONSUMER_ID, 2)
        assert isinstance(batch, Batch)

        with anyio.fail_after(WATCHDOG_BOUND_S):
            async with batch.hold():
                # Initial sleep #1 scheduled for 150 s.
                await clock.wait_started(1)
                assert clock.delays[0] == pytest.approx(150.0)

                # Ack every 20 s restarts wait_scope without any background renew.
                clock.advance(20.0)
                await batch.ack(batch.records[0])
                await clock.wait_started(2)
                assert clock.delays[1] == pytest.approx(150.0)

                # Nack 20 s later restarts wait_scope again.
                clock.advance(20.0)
                await batch.nack(batch.records[1])
                await clock.wait_started(3)
                assert clock.delays[2] == pytest.approx(150.0)

                # Continuation pull returning +360 s restarts wait_scope to 180 s.
                clock.advance(20.0)
                more = await batch.pull(1)
                assert len(more) == 1
                await clock.wait_started(4)
                assert clock.delays[3] == pytest.approx(180.0)

                # Explicit renew() advancing further restarts wait_scope too.
                clock.advance(100.0)
                await batch.renew()
                await clock.wait_started(5)
                assert clock.delays[4] == pytest.approx(150.0)

    # Only the 1 explicit renew() ran; zero background renews occurred!
    assert renew_route.call_count == 1


async def test_hold_enforces_one_second_minimum_renew_gap(
    hold_router: respx2.MockRouter,
) -> None:
    """Background renews never fire closer together than the 1 s minimum gap."""
    clock = _FakeHoldClock()
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=lambda _req: httpx2.Response(
            HTTPStatus.OK,
            json={"expires_at": _ms(clock.wall_s + 0.4)},
        ),
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + 0.4),
        )
        with anyio.fail_after(WATCHDOG_BOUND_S):
            async with batch.hold():
                # Entry renews immediately, then subsequent sleeps are clamped to 1.0 s.
                await clock.step(1)
                await clock.step(2)
                await clock.wait_started(3)

    assert renew_route.call_count == THREE_RENEWS
    assert clock.delays == [
        pytest.approx(ONE_SECOND),
        pytest.approx(ONE_SECOND),
        pytest.approx(ONE_SECOND),
    ]


async def test_failed_renew_then_short_ack_extension_still_enforces_one_second_minimum_gap(
    hold_router: respx2.MockRouter,
) -> None:
    """Failed renew followed by an expiry extension still enforces the 1 s minimum gap (A1)."""
    clock = _FakeHoldClock()
    renew_started = anyio.Event()
    renew_unblock = anyio.Event()
    renew_times: list[float] = []
    attempt = 0

    async def _renew_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal attempt
        attempt += 1
        renew_times.append(clock.mono_s)
        if attempt == 1:
            renew_started.set()
            await renew_unblock.wait()
            msg = "transient connect failure"
            raise httpx2.ConnectError(msg)
        return httpx2.Response(
            HTTPStatus.OK,
            json={"expires_at": _ms(clock.wall_s + TTL_300_S)},
        )

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_renew_side_effect,
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/ack").respond(
        HTTPStatus.OK,
        json={"expires_at": _ms(BASE_WALL_S + 0.8)},
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(renew_started, renew_unblock), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + 0.5),
                )
                async with batch.hold():
                    # Entry expiry (+0.5 s) triggers immediate renew #1 at BASE_MONO_S.
                    await renew_started.wait()
                    # While renew #1 is in flight, ack() extends expiry slightly (+0.8 s).
                    await batch.ack(batch.records[0])
                    # Release renew #1 so it fails with a retryable TransportError.
                    renew_unblock.set()
                    # Expiry extension resets retries, but the 1 s minimum gap must still hold
                    # before renew #2 fires.
                    await clock.step(1)
                    await clock.wait_started(2)
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == TWO_RENEWS
    assert len(renew_times) == TWO_RENEWS
    assert renew_times[1] - renew_times[0] >= ONE_SECOND
    assert clock.delays[0] == pytest.approx(ONE_SECOND)


async def test_stale_expires_at_reply_never_moves_expiry_backward_or_shortens_wait(
    hold_router: respx2.MockRouter,
) -> None:
    """A stale lower `expires_at` reply keeps `expires_at` rising-only and keeps wait intact."""
    clock = _FakeHoldClock()
    initial_expiry = _ms(BASE_WALL_S + TTL_300_S)
    stale_expiry = _ms(BASE_WALL_S + 5.0)
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/ack").respond(
        HTTPStatus.OK,
        json={"expires_at": stale_expiry},
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/nack").respond(
        HTTPStatus.OK,
        json={"expires_at": stale_expiry},
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_batch(
            client,
            hold_router,
            expires_at=initial_expiry,
        )
        with anyio.fail_after(WATCHDOG_BOUND_S):
            async with batch.hold():
                await clock.wait_started(1)
                mark = await batch.ack(batch.records[0])
                assert mark == MarkResult(expires_at=stale_expiry)
                assert batch.expires_at == initial_expiry
                await anyio.lowlevel.checkpoint()
                # Original 150 s sleep was NOT cancelled or shortened.
                assert len(clock.delays) == 1
                assert clock.delays == [pytest.approx(150.0)]


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_hold_with_enormous_expires_at_clamps_wait_without_overflow(
    hold_router: respx2.MockRouter,
    kind: str,
) -> None:
    """`hold()` with `expires_at = 10**400` bounds each sleep, sends 0 renews, and releases."""
    clock = _FakeHoldClock()
    enormous_expiry = 10**400
    one_day_s = 86_400.0
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": enormous_expiry},
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                obj = await _acquire_live_object(
                    client,
                    hold_router,
                    kind=kind,
                    expires_at=enormous_expiry,
                )
                async with obj.hold():
                    await clock.wait_started(1)
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == 0
    assert release_route.call_count == 1
    assert obj.expires_at == enormous_expiry
    assert clock.delays == [pytest.approx(one_day_s)]
    assert obj.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(LEASE_V7),
    )


async def test_renew_reply_with_enormous_expires_at_clamps_wait_and_keeps_loop_running(
    hold_router: respx2.MockRouter,
) -> None:
    """A renew reply with an enormous `expires_at` chunks sleeps to 1 day without breaking."""
    clock = _FakeHoldClock()
    enormous_first = 10**400
    enormous_second = 10**401
    one_day_s = 86_400.0
    fifty_years_s = 50 * 365 * one_day_s
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=[
            httpx2.Response(HTTPStatus.OK, json={"expires_at": enormous_first}),
            httpx2.Response(HTTPStatus.OK, json={"expires_at": enormous_second}),
        ],
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                async with batch.hold():
                    # Sleep #1 (150 s) -> renew #1 returns 10**400 (100 y cap -> 50 y target).
                    await clock.step(1)
                    # Sleep #2 (1-day chunk): wakes, re-checks target, sleeps chunk #3 (no renew).
                    await clock.step(2)
                    await clock.wait_started(3)
                    assert renew_route.call_count == 1
                    # Advance chunk #3 to the 50-year target -> renew #2 returns 10**401.
                    clock.release(3, mono_advance=fifty_years_s, wall_advance=fifty_years_s)
                    await clock.wait_started(4)
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == TWO_RENEWS
    assert release_route.call_count == 1
    assert batch.expires_at == enormous_second
    assert clock.delays == [
        pytest.approx(150.0),
        pytest.approx(one_day_s),
        pytest.approx(one_day_s),
        pytest.approx(one_day_s),
    ]
    assert batch.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(LEASE_V7),
    )


@pytest.mark.parametrize(
    ("case", "ttl_hours", "expected_initial_sleeps", "renew_elapsed_s"),
    [
        pytest.param("48h-408-at-24h", 48.0, [86_400.0], 0.0, id="48h-408-at-24h"),
        pytest.param("48h-408-at-25h", 48.0, [86_400.0], 3_600.0, id="48h-408-at-25h"),
        pytest.param(
            "72h-chunked-408-at-36h",
            72.0,
            [86_400.0, 43_200.0],
            0.0,
            id="72h-chunked-408-at-36h",
        ),
    ],
)
async def test_long_lease_preserves_full_retry_deadline_and_chunks_sleeps_to_one_day(
    hold_router: respx2.MockRouter,
    case: str,
    ttl_hours: float,
    expected_initial_sleeps: list[float],
    renew_elapsed_s: float,
) -> None:
    """48h/72h leases keep full estimated expiry for retries and chunk waits to <= 1 day (A1)."""
    del case
    clock = _FakeHoldClock()
    ttl_s = ttl_hours * 3_600.0
    attempt = 0

    def _renew_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            if renew_elapsed_s > 0.0:
                clock.advance(renew_elapsed_s)
            return httpx2.Response(
                HTTPStatus.REQUEST_TIMEOUT,
                json=_refusal_json("request_timeout", "renew timed out"),
            )
        return httpx2.Response(
            HTTPStatus.OK,
            json={"expires_at": _ms(clock.wall_s + ttl_s)},
        )

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_renew_side_effect,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + ttl_s),
                )
                async with batch.hold():
                    # Step through all bounded initial sleep chunks to reach half-remaining time.
                    for idx in range(1, len(expected_initial_sleeps) + 1):
                        await clock.step(idx)
                    # Renew #1 answered 408; step the 1 s retry backoff so renew #2 succeeds.
                    retry_sleep = len(expected_initial_sleeps) + 1
                    await clock.step(retry_sleep)
                    await clock.wait_started(retry_sleep + 1)
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == TWO_RENEWS
    assert release_route.call_count == 1
    assert clock.delays[: len(expected_initial_sleeps) + 1] == [
        *(pytest.approx(s) for s in expected_initial_sleeps),
        pytest.approx(ONE_SECOND),
    ]
    assert batch.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(LEASE_V7),
    )


async def test_first_anchor_failure_after_started_records_lease_lost_and_runs_release(
    hold_router: respx2.MockRouter,
) -> None:
    """A failure computing the first anchor happens after `started()` -> `LeaseLostError`."""
    clock = _FakeHoldClock()
    boom = RuntimeError("wall_time exploded on first anchor")

    def _failing_wall_time() -> float:
        raise boom

    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    body_gate = anyio.Event()
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(
                    client,
                    HoldTiming(
                        wall_time=_failing_wall_time,
                        monotonic=clock.monotonic,
                        sleep=clock.sleep,
                    ),
                )
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                with pytest.raises(LeaseLostError) as exc_info:
                    async with batch.hold():
                        await body_gate.wait()
                assert get_held_lease_ids(client) == frozenset()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert exc_info.value.cause is boom
    assert exc_info.value.__cause__ is boom
    assert "(RuntimeError)" in str(exc_info.value)
    assert release_route.call_count == 1
    assert batch.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(LEASE_V7),
    )


# ---------------------------------------------------------------------------
# Criterion 3: Normal exit, in-body release, failed/dup release, lock races
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["batch", "lease"])
@pytest.mark.parametrize("pocket_fate", ["queued", "idle"])
@pytest.mark.parametrize("use_supplied", [False, True], ids=["owned", "supplied"])
async def test_normal_return_renews_and_releases_exactly_once_for_batch_and_lease(
    hold_router: respx2.MockRouter,
    kind: str,
    pocket_fate: str,
    *,
    use_supplied: bool,
) -> None:
    """Normal exit renews when body outlasts half-TTL and releases once, storing release_result."""
    clock = _FakeHoldClock()
    prefixed_url = f"{BASE_URL}/v1/queue"
    renewed_at = _ms(BASE_WALL_S + 450.0)
    renew_route = hold_router.post(f"{prefixed_url}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": renewed_at},
    )
    release_route = hold_router.post(f"{prefixed_url}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(pocket=pocket_fate),
    )

    async def _run(client: PachinkoClient) -> Batch | Lease:
        configure_hold_timing(client, clock.timing())
        obj = await _acquire_live_object(
            client,
            hold_router,
            kind=kind,
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
            base_url=prefixed_url,
        )
        with anyio.fail_after(WATCHDOG_BOUND_S):
            async with obj.hold() as held:
                assert held is obj
                assert held.release_result is None
                await clock.step(1)
                await clock.wait_started(2)
                assert held.expires_at == renewed_at
        return obj

    if use_supplied:
        async with (
            httpx2.AsyncClient(trust_env=False) as supplied,
            PachinkoClient(prefixed_url, http_client=supplied) as client,
        ):
            obj = await _run(client)
            assert not supplied.is_closed
    else:
        async with PachinkoClient(prefixed_url) as client:
            obj = await _run(client)

    assert renew_route.call_count == 1
    assert release_route.call_count == 1
    assert obj.release_result == ReleaseResult(
        pocket=PocketFate(pocket_fate),
        lease_id=LeaseId(LEASE_V7),
    )


async def test_body_calling_lease_release_skips_exit_release_and_stops_renewal(
    hold_router: respx2.MockRouter,
) -> None:
    """Calling `lease.release()` inside `hold()` stops renewal and skips exit release."""
    clock = _FakeHoldClock()
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.CONFLICT,
        json=_refusal_json("lease_not_active", "already released"),
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(pocket="queued"),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with anyio.fail_after(WATCHDOG_BOUND_S):
            async with batch.hold():
                await clock.wait_started(1)
                rel = await batch.release()
                assert rel == ReleaseResult(pocket=PocketFate.QUEUED, lease_id=LeaseId(LEASE_V7))
                assert batch.release_result == rel
                # Post-release body work runs cleanly without LeaseLostError.
                clock.advance(500.0)
                await anyio.lowlevel.checkpoint()

    assert renew_route.call_count == 0
    assert release_route.call_count == 1
    assert batch.release_result == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(LEASE_V7),
    )


async def test_failed_in_body_release_leaves_release_result_none_and_keeps_renewing(
    hold_router: respx2.MockRouter,
) -> None:
    """Transient in-body `release()` failure keeps `release_result=None`, keeps renewing, exits."""
    clock = _FakeHoldClock()
    renewed_at = _ms(BASE_WALL_S + 450.0)
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": renewed_at},
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").mock(
        side_effect=[
            httpx2.Response(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json=_refusal_json("not_ready", "restarting"),
            ),
            httpx2.Response(HTTPStatus.OK, json=_release_json(pocket="idle")),
        ],
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with anyio.fail_after(WATCHDOG_BOUND_S):
            async with batch.hold():
                await clock.wait_started(1)
                with pytest.raises(NotReadyError):
                    await batch.release()
                assert batch.release_result is None
                # Background renewal keeps running after transient release failure.
                await clock.step(1)
                await clock.wait_started(2)
                assert batch.expires_at == renewed_at

    assert renew_route.call_count == 1
    assert release_route.call_count == TWO_CALLS
    assert batch.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(LEASE_V7),
    )


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_second_release_or_release_on_ended_raises_invalid_argument_before_wire(
    hold_router: respx2.MockRouter,
    kind: str,
) -> None:
    """Second `release()` or `release()` on ended object raises `InvalidArgumentError` pre-wire."""
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(pocket="queued"),
    )
    ack_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/ack").respond(
        HTTPStatus.CONFLICT,
        json=_refusal_json("lease_not_active", "ended"),
    )

    async with PachinkoClient(BASE_URL) as client:
        obj1 = await _acquire_live_object(
            client,
            hold_router,
            kind=kind,
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        first = await obj1.release()
        assert first == ReleaseResult(pocket=PocketFate.QUEUED, lease_id=LeaseId(LEASE_V7))
        with pytest.raises(InvalidArgumentError) as dup_exc:
            await obj1.release()
        assert error_view(dup_exc.value) == snapshot("""\
raised| InvalidArgumentError: Cannot call release() on a lease that has already been released.
cause| None
""")
        # Failed second release never alters existing release_result and sends no wire call.
        assert obj1.release_result == first
        assert release_route.call_count == 1

        obj2 = await _acquire_live_object(
            client,
            hold_router,
            kind=kind,
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with pytest.raises(LeaseNotActiveError):
            await _ack_record(obj2)
        assert ack_route.call_count == 1
        with pytest.raises(InvalidArgumentError) as ended_exc:
            await obj2.release()
        assert error_view(ended_exc.value) == snapshot("""\
raised| InvalidArgumentError: Cannot call release() on a lease that has already ended on the
...|  service.
cause| None
""")
        assert obj2.release_result is None
        assert release_route.call_count == 1


class _SerialLockProbe:
    """Track in-flight overlap and start/end order across two serialised endpoints."""

    def __init__(self, first_holder: str) -> None:
        self.first_holder = first_holder
        self.in_flight = 0
        self.max_in_flight = 0
        self.order: list[str] = []
        self.first_entered = anyio.Event()
        self.unblock_first = anyio.Event()

    async def run(self, name: str, response: httpx2.Response) -> httpx2.Response:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        self.order.append(f"{name}-start")
        try:
            if self.first_holder == name:
                self.first_entered.set()
                await self.unblock_first.wait()
            return response
        finally:
            self.order.append(f"{name}-end")
            self.in_flight -= 1

    async def drive_unlock(self, clock: _FakeHoldClock) -> None:
        if self.first_holder == "renew":
            await anyio.lowlevel.checkpoint()
            await anyio.lowlevel.checkpoint()
            self.unblock_first.set()
        else:
            await self.first_entered.wait()
            clock.release(1)
            await anyio.lowlevel.checkpoint()
            await anyio.lowlevel.checkpoint()
            self.unblock_first.set()


@pytest.mark.parametrize("first_holder", ["renew", "release"])
async def test_in_body_release_and_background_renew_serialised_both_lock_acquisition_orders(
    hold_router: respx2.MockRouter,
    first_holder: str,
) -> None:
    """Per-object lock serialises `lease.release()` and background `renew` in both lock orders."""
    clock = _FakeHoldClock()
    probe = _SerialLockProbe(first_holder)

    async def _on_renew(_request: httpx2.Request) -> httpx2.Response:
        return await probe.run(
            "renew",
            httpx2.Response(HTTPStatus.OK, json={"expires_at": _ms(BASE_WALL_S + 450.0)}),
        )

    async def _on_release(_request: httpx2.Request) -> httpx2.Response:
        return await probe.run(
            "release",
            httpx2.Response(HTTPStatus.OK, json=_release_json(pocket="idle")),
        )

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_on_renew,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").mock(
        side_effect=_on_release,
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(probe.first_entered, probe.unblock_first), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                async with batch.hold():
                    await clock.wait_started(1)
                    if first_holder == "renew":
                        clock.release(1)
                        await probe.first_entered.wait()
                    tg.start_soon(probe.drive_unlock, clock)
                    await batch.release()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert probe.max_in_flight == 1
    assert release_route.call_count == 1
    if first_holder == "renew":
        assert probe.order == ["renew-start", "renew-end", "release-start", "release-end"]
        assert renew_route.call_count == 1
    else:
        assert probe.order == ["release-start", "release-end"]
        assert renew_route.call_count == 0


@pytest.mark.parametrize("first_holder", ["renew", "pull"])
async def test_in_body_pull_and_background_renew_serialised_both_lock_acquisition_orders(
    hold_router: respx2.MockRouter,
    first_holder: str,
) -> None:
    """Per-object lock serialises `lease.pull()` and background `renew` in both lock orders."""
    clock = _FakeHoldClock()
    probe = _SerialLockProbe(first_holder)
    pull_calls = 0

    async def _on_renew(_request: httpx2.Request) -> httpx2.Response:
        return await probe.run(
            "renew",
            httpx2.Response(HTTPStatus.OK, json={"expires_at": _ms(BASE_WALL_S + 450.0)}),
        )

    async def _on_pull(_request: httpx2.Request) -> httpx2.Response:
        nonlocal pull_calls
        pull_calls += 1
        if pull_calls == 1:
            return httpx2.Response(
                HTTPStatus.OK,
                json=_batch_json(expires_at=_ms(BASE_WALL_S + TTL_300_S)),
            )
        return await probe.run(
            "pull",
            httpx2.Response(
                HTTPStatus.OK,
                json=_batch_json(
                    expires_at=_ms(BASE_WALL_S + 500.0),
                    records=[_pulled_record_payload(RECORD_KEY_2, 2)],
                ),
            ),
        )

    hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(side_effect=_on_pull)
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_on_renew,
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(probe.first_entered, probe.unblock_first), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                raw = await client.acquire_lease(CONSUMER_ID, 1)
                assert isinstance(raw, Batch)
                async with raw.hold():
                    await clock.wait_started(1)
                    if first_holder == "renew":
                        clock.release(1)
                        await probe.first_entered.wait()
                    tg.start_soon(probe.drive_unlock, clock)
                    more = await raw.pull(1)
                    assert len(more) == 1
                    if first_holder == "pull":
                        await clock.wait_started(2)
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert probe.max_in_flight == 1
    if first_holder == "renew":
        assert probe.order == ["renew-start", "renew-end", "pull-start", "pull-end"]
        assert renew_route.call_count == 1
    else:
        assert probe.order == ["pull-start", "pull-end"]
        assert renew_route.call_count == 0


async def test_explicit_renew_takes_per_object_lock_against_background_renew(
    hold_router: respx2.MockRouter,
) -> None:
    """Explicit `lease.renew()` takes the per-object lock and never overlaps background renew."""
    clock = _FakeHoldClock()
    in_flight = 0
    max_in_flight = 0
    entered = anyio.Event()
    unblock = anyio.Event()

    async def _on_renew(_request: httpx2.Request) -> httpx2.Response:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
            entered.set()
            await unblock.wait()
            return httpx2.Response(
                HTTPStatus.OK,
                json={"expires_at": _ms(BASE_WALL_S + 500.0)},
            )
        finally:
            in_flight -= 1

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_on_renew,
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(entered, unblock), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                async with batch.hold():
                    await clock.wait_started(1)

                    async def _trigger_bg_while_explicit_holds_lock() -> None:
                        await entered.wait()
                        clock.release(1)
                        await anyio.lowlevel.checkpoint()
                        await anyio.lowlevel.checkpoint()
                        unblock.set()

                    tg.start_soon(_trigger_bg_while_explicit_holds_lock)
                    res = await batch.renew()
                    assert res == RenewResult(expires_at=_ms(BASE_WALL_S + 500.0))
                    await clock.wait_started(2)
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert max_in_flight == 1
    # Explicit renew extended expires_at while background waited for lock -> 0 background renews.
    assert renew_route.call_count == 1


async def test_lock_held_longer_than_attempt_bound_never_causes_spurious_timeout(
    hold_router: respx2.MockRouter,
) -> None:
    """Lock wait stays outside `move_on_after(attempt_bound)` so it never times out."""
    clock = _FakeHoldClock()
    pull_started = anyio.Event()
    pull_calls = 0

    async def _pull_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal pull_calls
        pull_calls += 1
        if pull_calls == 1:
            return httpx2.Response(
                HTTPStatus.OK,
                json=_batch_json(expires_at=_ms(BASE_WALL_S + TTL_300_S)),
            )
        pull_started.set()
        # Hold the lock longer than TINY_TIMEOUT_S (0.03 s) using a tiny real sleep so
        # move_on_after WOULD have fired if lock acquisition were inside it.
        await anyio.sleep(LONG_LOCK_SLEEP_S)
        return httpx2.Response(
            HTTPStatus.OK,
            json=_batch_json(
                expires_at=_ms(BASE_WALL_S + TTL_300_S),
                records=[_pulled_record_payload(RECORD_KEY_2, 2)],
            ),
        )

    hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
        side_effect=_pull_side_effect,
    )
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": _ms(BASE_WALL_S + 600.0)},
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    acquired: Batch | None = None

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(pull_started,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(
                    client,
                    clock.timing(renew_attempt_timeout=TINY_TIMEOUT_S),
                )
                raw = await client.acquire_lease(CONSUMER_ID, 1)
                assert isinstance(raw, Batch)
                acquired = raw
                async with raw.hold():
                    await clock.wait_started(1)

                    async def _release_sleep_while_pull_holds_lock() -> None:
                        await pull_started.wait()
                        clock.release(1)

                    tg.start_soon(_release_sleep_while_pull_holds_lock)
                    await raw.pull(1)
                    # Wait for the immediate post-lock renew to succeed and start sleep #2.
                    await clock.wait_started(2)
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == 1
    assert acquired is not None
    assert acquired.expires_at == _ms(BASE_WALL_S + 600.0)


async def test_pull_extending_expiry_while_renew_waits_for_lock_skips_immediate_renew(
    hold_router: respx2.MockRouter,
) -> None:
    """`pull()` advancing `expires_at` while `_renew_loop` waits for lock skips immediate renew."""
    clock = _FakeHoldClock()
    pull_started = anyio.Event()
    pull_release = anyio.Event()
    pull_calls = 0

    async def _pull_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal pull_calls
        pull_calls += 1
        if pull_calls == 1:
            return httpx2.Response(
                HTTPStatus.OK,
                json=_batch_json(expires_at=_ms(BASE_WALL_S + TTL_300_S)),
            )
        pull_started.set()
        await pull_release.wait()
        return httpx2.Response(
            HTTPStatus.OK,
            json=_batch_json(
                expires_at=_ms(BASE_WALL_S + 600.0),
                records=[_pulled_record_payload(RECORD_KEY_2, 2)],
            ),
        )

    hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
        side_effect=_pull_side_effect,
    )
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": _ms(BASE_WALL_S + 900.0)},
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(pull_started, pull_release), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await client.acquire_lease(CONSUMER_ID, 1)
                assert isinstance(batch, Batch)
                async with batch.hold():
                    await clock.wait_started(1)

                    async def _drive() -> None:
                        await pull_started.wait()
                        clock.release(1)
                        await anyio.lowlevel.checkpoint()
                        await anyio.lowlevel.checkpoint()
                        pull_release.set()

                    tg.start_soon(_drive)
                    await batch.pull(1)
                    await clock.wait_started(2)
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == 0
    # After pull extended expiry to +600 s at t=+150 s -> remaining=450 s -> next sleep 225 s.
    assert clock.delays == [pytest.approx(150.0), pytest.approx(225.0)]


async def _invoke_lock_holder(batch: Batch, holder: str) -> None:
    """Invoke the explicit lock-holding method for the N2 due-renew test."""
    if holder == "failing-release":
        with pytest.raises(NotReadyError):
            await batch.release()
    elif holder == "failing-pull":
        with pytest.raises(NotReadyError):
            await batch.pull(1)
    else:
        await batch.pull(1)


def _n2_holder_response(holder: str, initial_expiry: int) -> httpx2.Response:
    """Return the second-call pull response for the N2 lock-held-across-due test."""
    if holder == "failing-pull":
        return httpx2.Response(
            HTTPStatus.SERVICE_UNAVAILABLE,
            json=_refusal_json("not_ready", "busy"),
        )
    return httpx2.Response(
        HTTPStatus.OK,
        json=_batch_json(
            expires_at=initial_expiry,
            records=[_pulled_record_payload(RECORD_KEY_2, 2)],
        ),
    )


async def _drive_n2_lock(
    clock: _FakeHoldClock,
    holder_started: anyio.Event,
    holder_unblock: anyio.Event,
) -> None:
    """Wake the due renew while the explicit op holds the lock, then release the lock."""
    await holder_started.wait()
    clock.release(1)
    await anyio.lowlevel.checkpoint()
    await anyio.lowlevel.checkpoint()
    clock.advance(10.0)
    holder_unblock.set()


@pytest.mark.parametrize("holder", ["failing-release", "failing-pull", "same-expiry-pull"])
async def test_lock_held_across_due_time_without_expiry_advance_sends_renew_immediately(
    hold_router: respx2.MockRouter,
    holder: str,
) -> None:
    """Due renew is sent immediately once lock frees if `expires_at` did not advance (N2)."""
    clock = _FakeHoldClock()
    initial_expiry = _ms(BASE_WALL_S + TTL_300_S)
    holder_started = anyio.Event()
    holder_unblock = anyio.Event()
    renew_done = anyio.Event()
    pull_calls = 0
    release_calls = 0
    delays_at_renew: int | None = None

    async def _pull_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal pull_calls
        pull_calls += 1
        if pull_calls == 1:
            return httpx2.Response(HTTPStatus.OK, json=_batch_json(expires_at=initial_expiry))
        holder_started.set()
        await holder_unblock.wait()
        return _n2_holder_response(holder, initial_expiry)

    async def _release_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal release_calls
        release_calls += 1
        if holder == "failing-release" and release_calls == 1:
            holder_started.set()
            await holder_unblock.wait()
            return httpx2.Response(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json=_refusal_json("not_ready", "busy"),
            )
        return httpx2.Response(HTTPStatus.OK, json=_release_json())

    def _on_renew(_request: httpx2.Request) -> httpx2.Response:
        nonlocal delays_at_renew
        delays_at_renew = len(clock.delays)
        renew_done.set()
        return httpx2.Response(HTTPStatus.OK, json={"expires_at": _ms(clock.wall_s + TTL_300_S)})

    hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
        side_effect=_pull_side_effect,
    )
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_on_renew,
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").mock(
        side_effect=_release_side_effect,
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(holder_started, holder_unblock, renew_done), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                raw = await client.acquire_lease(CONSUMER_ID, 1)
                assert isinstance(raw, Batch)
                async with raw.hold():
                    await clock.wait_started(1)
                    tg.start_soon(_drive_n2_lock, clock, holder_started, holder_unblock)
                    await _invoke_lock_holder(raw, holder)
                    await renew_done.wait()
                    assert delays_at_renew == 1
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == 1


async def test_retry_waiting_for_lock_past_expiry_stops_after_lock_without_sending(
    hold_router: respx2.MockRouter,
) -> None:
    """A retry that waited on the per-object lock past `expiry_mono` stops without sending."""
    clock = _FakeHoldClock()
    initial_expiry = _ms(BASE_WALL_S + 10.0)
    pull_started = anyio.Event()
    pull_unblock = anyio.Event()
    pull_calls = 0

    async def _pull_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal pull_calls
        pull_calls += 1
        if pull_calls == 1:
            return httpx2.Response(HTTPStatus.OK, json=_batch_json(expires_at=initial_expiry))
        pull_started.set()
        await pull_unblock.wait()
        return httpx2.Response(
            HTTPStatus.SERVICE_UNAVAILABLE,
            json=_refusal_json("not_ready", "slow fail"),
        )

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.REQUEST_TIMEOUT,
        json=_refusal_json("request_timeout", "first attempt timed out"),
    )
    hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
        side_effect=_pull_side_effect,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async def _wake_retry_then_expire() -> None:
        await pull_started.wait()
        clock.release(2)
        await anyio.lowlevel.checkpoint()
        await anyio.lowlevel.checkpoint()
        clock.advance(10.0)
        pull_unblock.set()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(pull_started, pull_unblock), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                raw = await client.acquire_lease(CONSUMER_ID, 1)
                assert isinstance(raw, Batch)

                async def _run_hold() -> None:
                    async with raw.hold():
                        await clock.step(1)
                        await clock.wait_started(2)
                        tg.start_soon(_wake_retry_then_expire)
                        with pytest.raises(NotReadyError):
                            await raw.pull(1)
                        await anyio.sleep_forever()

                with pytest.raises(LeaseLostError) as exc_info:
                    await _run_hold()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == 1
    assert release_route.call_count == 1
    assert isinstance(exc_info.value.cause, RequestTimeoutError)


async def test_unlocked_ack_409_and_inflight_renew_409_exits_normally_when_body_catches_ack(
    hold_router: respx2.MockRouter,
) -> None:
    """Unlocked `ack()` 409 + in-flight renew 409 exits normally with no LeaseLostError (N3)."""
    clock = _FakeHoldClock()
    renew_started = anyio.Event()
    renew_unblock = anyio.Event()

    async def _renew_side_effect(_request: httpx2.Request) -> httpx2.Response:
        renew_started.set()
        await renew_unblock.wait()
        return httpx2.Response(
            HTTPStatus.CONFLICT,
            json=_refusal_json("lease_not_active", "expired during renew"),
        )

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_renew_side_effect,
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/ack").respond(
        HTTPStatus.CONFLICT,
        json=_refusal_json("lease_not_active", "expired during ack"),
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(renew_started, renew_unblock), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                async with batch.hold():
                    # Start background renew so it is in flight on renew_unblock.
                    await clock.step(1)
                    await renew_started.wait()
                    # Unlocked ack() gets 409 while background renew is in flight.
                    with pytest.raises(LeaseNotActiveError):
                        await batch.ack(batch.records[0])
                    # Now let the in-flight renew also receive 409.
                    renew_unblock.set()
                    await anyio.lowlevel.checkpoint()
                    await anyio.lowlevel.checkpoint()
                    # Body returns normally after catching ack()'s refusal.
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == 1
    assert release_route.call_count == 0
    assert batch.release_result is None


# ---------------------------------------------------------------------------
# Criterion 4: Body exception identity, ExceptionGroup, Step 4 outside finally, M3
# ---------------------------------------------------------------------------


async def test_body_exception_returns_exact_object_with_no_context_and_runs_release(
    hold_router: respx2.MockRouter,
) -> None:
    """Body raising `ValueError` delivers the exact object with `__context__ is None` + release."""
    clock = _FakeHoldClock()
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(pocket="queued"),
    )
    original = ValueError("body exploded")

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with pytest.raises(ValueError, match="body exploded") as exc_info:
            async with batch.hold():
                raise original

    assert exc_info.value is original
    assert exc_info.value.__context__ is None
    assert not hasattr(exc_info.value, "__notes__")
    assert release_route.call_count == 1
    assert batch.release_result == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(LEASE_V7),
    )


async def test_body_exception_group_returns_exact_same_object(
    hold_router: respx2.MockRouter,
) -> None:
    """An `ExceptionGroup` raised by the body returns the exact same group (never wrapped)."""
    clock = _FakeHoldClock()
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    leaf_a = ValueError("leaf-a")
    leaf_b = KeyError("leaf-b")
    body_group = ExceptionGroup("caller-group", [leaf_a, leaf_b])

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with pytest.raises(ExceptionGroup) as exc_info:
            async with batch.hold():
                raise body_group

    assert exc_info.value is body_group
    assert exc_info.value.exceptions == (leaf_a, leaf_b)
    assert exc_info.value.__context__ is None
    assert release_route.call_count == 1


async def _run_mixed_hold_body(
    *,
    form: str,
    batch: Batch,
    clock: _FakeHoldClock,
    child_err: ValueError,
    child_ready: anyio.Event,
) -> None:
    """Run one mixed `[Cancelled, ValueError]` body form inside `batch.hold()`."""
    cancelled_cls = anyio.get_cancelled_exc_class()
    async with batch.hold():
        if form == "explicit-mixed":
            try:
                await clock.step(1)
                await anyio.sleep_forever()
            except cancelled_cls as cancel_exc:
                msg = "mixed"
                raise BaseExceptionGroup(msg, [cancel_exc, child_err]) from None
        else:
            async with anyio.create_task_group() as inner_tg:

                async def _child() -> None:
                    child_ready.set()
                    try:
                        await anyio.sleep_forever()
                    finally:
                        raise child_err

                inner_tg.start_soon(_child)
                await child_ready.wait()
                await clock.step(1)
                await anyio.sleep_forever()


@pytest.mark.parametrize("form", ["explicit-mixed", "inner-task-group"])
async def test_mixed_cancelled_and_value_error_on_lease_loss_and_outer_cancel(
    hold_router: respx2.MockRouter,
    form: str,
) -> None:
    """Lease-loss cancel + `ValueError` returns stripped `ExceptionGroup([ValueError])` + note."""
    clock = _FakeHoldClock()
    cancelled_cls = anyio.get_cancelled_exc_class()
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.BAD_REQUEST,
        json=_refusal_json("bad_request", "fatal renew"),
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    child_err = ValueError("inner-child-boom")
    child_ready = anyio.Event()
    watchdog = _Watchdog()

    async with anyio.create_task_group() as outer_tg:
        watchdog.spawn(outer_tg, gates=(child_ready,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                tasks_before = len(anyio.get_running_tasks())
                with pytest.raises(ExceptionGroup) as exc_info:
                    await _run_mixed_hold_body(
                        form=form,
                        batch=batch,
                        clock=clock,
                        child_err=child_err,
                        child_ready=child_ready,
                    )
                tasks_after = len(anyio.get_running_tasks())
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert tasks_after == tasks_before
    assert get_held_lease_ids(client) == frozenset()
    assert renew_route.call_count == 1
    assert release_route.call_count == 1
    exc_group: BaseExceptionGroup[BaseException] = exc_info.value
    assert exc_group.subgroup(cancelled_cls) is None
    assert exc_info.value.exceptions == (child_err,)
    notes = getattr(exc_info.value, "__notes__", [])
    assert any("LeaseLostError" in note and "(BadRequestError)" in note for note in notes)


async def test_body_own_mixed_group_under_outer_cancellation_returns_unchanged(
    hold_router: respx2.MockRouter,
) -> None:
    """Body raising its own `[Cancelled, ValueError]` under outer cancel passes through (M3)."""
    clock = _FakeHoldClock()
    cancelled_cls = anyio.get_cancelled_exc_class()
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    leaf = ValueError("body-mixed-leaf")
    body_group: BaseExceptionGroup[BaseException] | None = None

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with anyio.CancelScope() as outer_scope:

            async def _run_own_mixed() -> None:
                nonlocal body_group
                async with batch.hold():
                    outer_scope.cancel()
                    try:
                        await anyio.lowlevel.checkpoint()
                    except cancelled_cls as cancel_exc:
                        msg = "caller-own-mixed"
                        body_group = BaseExceptionGroup(msg, [cancel_exc, leaf])
                        raise body_group from None

            with pytest.raises(BaseExceptionGroup) as exc_info:
                await _run_own_mixed()
            assert exc_info.value is body_group
            assert exc_info.value.message == "caller-own-mixed"
            assert exc_info.value.subgroup(ValueError) is not None
            assert exc_info.value.subgroup(cancelled_cls) is not None

    assert release_route.call_count == 1


# ---------------------------------------------------------------------------
# Criterion 5: Outer cancel, M1/M2/N3/N4/N6, fail_after, delayed shield, combined
# ---------------------------------------------------------------------------


async def test_outer_cancellation_runs_shielded_release_and_propagates(
    hold_router: respx2.MockRouter,
) -> None:
    """Outer cancel runs shielded release (checkpointing stub) and propagates (Mutation 1)."""
    clock = _FakeHoldClock()
    body_entered = anyio.Event()
    release_completed = False

    async def _checkpointing_release(_request: httpx2.Request) -> httpx2.Response:
        nonlocal release_completed
        # Real checkpoint ensures Mutation 1 (unshielded block 2) fails deterministically.
        await anyio.lowlevel.checkpoint()
        release_completed = True
        return httpx2.Response(HTTPStatus.OK, json=_release_json(pocket="queued"))

    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").mock(
        side_effect=_checkpointing_release,
    )
    watchdog = _Watchdog()
    after_block_ran = False

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_entered,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                with anyio.CancelScope() as outer_scope:

                    async def _cancel_outer() -> None:
                        await body_entered.wait()
                        outer_scope.cancel()

                    tg.start_soon(_cancel_outer)
                    async with batch.hold():
                        body_entered.set()
                        await anyio.sleep_forever()
                    after_block_ran = True
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert outer_scope.cancelled_caught
    assert not after_block_ran
    assert release_completed
    assert release_route.call_count == 1
    assert batch.release_result == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(LEASE_V7),
    )
    assert get_held_lease_ids(client) == frozenset()


async def test_outer_cancel_at_tg_exit_still_runs_bounded_release_and_clears_tracking(
    hold_router: respx2.MockRouter,
) -> None:
    """Outer cancel at unshielded `tg.__aexit__` still runs release and clears tracking."""
    clock = _FakeHoldClock()
    renew_started = anyio.Event()
    release_completed = False

    async def _release_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal release_completed
        await anyio.lowlevel.checkpoint()
        release_completed = True
        return httpx2.Response(HTTPStatus.OK, json=_release_json())

    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").mock(
        side_effect=_release_side_effect,
    )

    async def _cancel_during_renew_shutdown(_request: httpx2.Request) -> httpx2.Response:
        renew_started.set()
        try:
            await anyio.sleep_forever()
        finally:
            # Cancel outer scope right before Shielded block 1 finishes so tg.__aexit__ sees it.
            outer_scope.cancel()
        raise AssertionError  # pragma: no cover

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_cancel_during_renew_shutdown,
    )
    watchdog = _Watchdog()
    after_block = False

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(renew_started,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                with anyio.CancelScope() as outer_scope:
                    async with batch.hold():
                        await clock.step(1)
                        await renew_started.wait()
                    after_block = True
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert outer_scope.cancelled_caught
    assert not after_block
    assert release_completed
    assert release_route.call_count == 1
    assert get_held_lease_ids(client) == frozenset()


async def test_outer_cancel_pending_when_body_raises_delivers_body_exc_then_outer_cancel(
    hold_router: respx2.MockRouter,
) -> None:
    """Body cancels outer scope then raises `ValueError`: `ValueError` wins, then cancel (M2a)."""
    clock = _FakeHoldClock()
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    original = ValueError("wins-over-pending-outer-cancel")
    after_checkpoint_ran = False

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with anyio.CancelScope() as outer_scope:

            async def _run_cancel_and_raise() -> None:
                async with batch.hold():
                    outer_scope.cancel()
                    raise original

            with pytest.raises(ValueError, match="wins-over-pending-outer-cancel") as exc_info:
                await _run_cancel_and_raise()
            assert exc_info.value is original
            assert release_route.call_count == 1
            # Outer scope remains cancelled and delivers at the next checkpoint afterwards.
            await anyio.lowlevel.checkpoint()
            after_checkpoint_ran = True

    assert outer_scope.cancelled_caught
    assert not after_checkpoint_ran
    assert get_held_lease_ids(client) == frozenset()


async def test_outer_cancel_pending_when_body_returns_delivers_outer_cancel_after_release(
    hold_router: respx2.MockRouter,
) -> None:
    """Body cancels outer scope then returns: release runs, outer catches cancel (M2b)."""
    clock = _FakeHoldClock()
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    after_block_ran = False

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with anyio.CancelScope() as outer_scope:
            async with batch.hold():
                outer_scope.cancel()
            after_block_ran = True

    assert outer_scope.cancelled_caught
    assert not after_block_ran
    assert release_route.call_count == 1
    assert batch.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(LEASE_V7),
    )


async def test_outer_move_on_after_cancels_cleanly_and_runs_release(
    hold_router: respx2.MockRouter,
) -> None:
    """Outer `anyio.move_on_after` cancels `hold()` cleanly and runs shielded exit release."""
    clock = _FakeHoldClock()
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        # Tiny real move_on_after bound because anyio.move_on_after must actually fire.
        with anyio.move_on_after(TINY_TIMEOUT_S) as scope:
            async with batch.hold():
                await anyio.sleep_forever()

    assert scope.cancelled_caught
    assert release_route.call_count == 1
    assert get_held_lease_ids(client) == frozenset()


@pytest.mark.parametrize("placement", ["outside", "inside"])
async def test_fail_after_outside_and_inside_hold_delivers_timeout_error_and_releases(
    hold_router: respx2.MockRouter,
    placement: str,
) -> None:
    """`anyio.fail_after` outside or inside `hold()` delivers `TimeoutError` after release."""
    clock = _FakeHoldClock()
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )

        async def _run_fail_after() -> None:
            # Tiny real fail_after bound because anyio.fail_after must actually fire.
            if placement == "outside":
                with anyio.fail_after(TINY_TIMEOUT_S):
                    async with batch.hold():
                        await anyio.sleep_forever()
            else:
                async with batch.hold():
                    with anyio.fail_after(TINY_TIMEOUT_S):
                        await anyio.sleep_forever()

        with pytest.raises(TimeoutError):
            await _run_fail_after()

    assert release_route.call_count == 1
    assert get_held_lease_ids(client) == frozenset()


async def test_delayed_shield_keeps_renewing_while_body_drains_under_outer_cancellation(
    hold_router: respx2.MockRouter,
) -> None:
    """Delayed shield on `renew_scope` keeps renewing while cancelled body drains (Mutation 3)."""
    clock = _FakeHoldClock()
    renew_count = 0
    second_renew_done = anyio.Event()

    def _on_renew(_request: httpx2.Request) -> httpx2.Response:
        nonlocal renew_count
        renew_count += 1
        if renew_count >= TWO_RENEWS:
            second_renew_done.set()
        return httpx2.Response(
            HTTPStatus.OK,
            json={"expires_at": _ms(clock.wall_s + TTL_300_S)},
        )

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(side_effect=_on_renew)
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    body_entered = anyio.Event()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(
            tg,
            gates=(body_entered, second_renew_done),
            clock=clock,
        )
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                with anyio.CancelScope() as outer_scope:

                    async def _cancel_outer() -> None:
                        await body_entered.wait()
                        outer_scope.cancel()

                    tg.start_soon(_cancel_outer)
                    async with batch.hold():
                        try:
                            body_entered.set()
                            await anyio.sleep_forever()
                        finally:
                            # Body drains in a shielded scope; renewal MUST keep running!
                            with anyio.CancelScope(shield=True):
                                await clock.step(1)
                                await clock.step(2)
                                await second_renew_done.wait()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert outer_scope.cancelled_caught
    assert renew_count >= TWO_RENEWS
    assert release_route.call_count == 1


async def test_outer_cancel_and_lease_loss_arriving_together(
    hold_router: respx2.MockRouter,
) -> None:
    """Simultaneous outer cancel and lease loss propagates outer cancellation cleanly."""
    clock = _FakeHoldClock()
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.CONFLICT,
        json=_refusal_json("lease_not_active", "expired"),
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    after_block = False

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                with anyio.CancelScope() as outer_scope:
                    async with batch.hold():
                        await clock.wait_started(1)
                        # Trigger both lease loss and outer cancel concurrently.
                        clock.release(1)
                        outer_scope.cancel()
                        await anyio.sleep_forever()
                    after_block = True
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert outer_scope.cancelled_caught
    assert not after_block
    assert release_route.call_count <= 1
    assert get_held_lease_ids(client) == frozenset()


# ---------------------------------------------------------------------------
# Criterion 6: Fatal renew, confirmed end persistence, retries, shutdown window
# ---------------------------------------------------------------------------


async def test_renew_fatal_lease_not_active_cancels_body_skips_release_and_raises_lease_lost(
    hold_router: respx2.MockRouter,
) -> None:
    """409 `lease_not_active` cancels body, skips exit release, raises LeaseLostError (Mut 2)."""
    clock = _FakeHoldClock()
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.CONFLICT,
        json=_refusal_json("lease_not_active", "lease expired"),
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    body_gate = anyio.Event()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )

                async def _trigger_renew() -> None:
                    await clock.step(1)

                tg.start_soon(_trigger_renew)
                with pytest.raises(LeaseLostError) as exc_info:
                    async with batch.hold():
                        await body_gate.wait()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    err = exc_info.value
    assert renew_route.call_count == 1
    assert release_route.call_count == 0
    assert batch.release_result is None
    assert err.lease_id == LeaseId(LEASE_V7)
    assert err.consumer_id == CONSUMER_ID
    assert isinstance(err.cause, LeaseNotActiveError)
    assert err.__cause__ is err.cause
    assert error_view(err) == snapshot("""\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost (LeaseNotActiveError); see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| LeaseNotActiveError('409 lease_not_active: lease expired')
cause| LeaseNotActiveError
""")


async def test_renew_fatal_lease_not_yours_cancels_body_skips_release_and_raises_lease_lost(
    hold_router: respx2.MockRouter,
) -> None:
    """403 `lease_not_yours` cancels body, skips exit release, and raises plain LeaseLostError."""
    clock = _FakeHoldClock()
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.FORBIDDEN,
        json=_refusal_json("lease_not_yours", "wrong consumer"),
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    body_gate = anyio.Event()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )

                async def _trigger_renew() -> None:
                    await clock.step(1)

                tg.start_soon(_trigger_renew)
                with pytest.raises(LeaseLostError) as exc_info:
                    async with batch.hold():
                        await body_gate.wait()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == 1
    assert release_route.call_count == 0
    assert isinstance(exc_info.value.cause, LeaseNotYoursError)
    assert exc_info.value.__cause__ is exc_info.value.cause


def _raise_shutdown_refusal(refusal_code: str) -> None:
    """Raise the confirmed 409/403 refusal for the shutdown-window persistence test."""
    if refusal_code == "lease_not_active":
        raise LeaseNotActiveError(
            status_code=HTTPStatus.CONFLICT,
            code="lease_not_active",
            message="expired on shutdown",
        )
    raise LeaseNotYoursError(
        status_code=HTTPStatus.FORBIDDEN,
        code="lease_not_yours",
        message="wrong owner on shutdown",
    )


@pytest.mark.parametrize("window", ["body-window", "shutdown-window"])
@pytest.mark.parametrize(
    ("status_code", "refusal_code"),
    [
        pytest.param(HTTPStatus.CONFLICT, "lease_not_active", id="409-lease-not-active"),
        pytest.param(HTTPStatus.FORBIDDEN, "lease_not_yours", id="403-lease-not-yours"),
    ],
)
async def test_confirmed_lease_end_persists_across_body_and_shutdown_windows_blocking_second_hold(
    hold_router: respx2.MockRouter,
    window: str,
    status_code: HTTPStatus,
    refusal_code: str,
) -> None:
    """Confirmed 409/403 end persists across body & shutdown windows, blocking second hold/pull."""
    clock = _FakeHoldClock()
    renew_started = anyio.Event()
    body_gate = anyio.Event()

    async def _renew_side_effect(_request: httpx2.Request) -> httpx2.Response:
        if window == "shutdown-window":
            renew_started.set()
            try:
                await anyio.sleep_forever()
            finally:
                _raise_shutdown_refusal(refusal_code)
        return httpx2.Response(status_code, json=_refusal_json(refusal_code, "ended"))

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_renew_side_effect,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate, renew_started), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )

                async def _run_loss_window() -> None:
                    if window == "body-window":
                        tg.start_soon(clock.step, 1)
                        async with batch.hold():
                            await body_gate.wait()
                    else:
                        async with batch.hold():
                            await clock.step(1)
                            await renew_started.wait()

                with pytest.raises(LeaseLostError):
                    await _run_loss_window()

                tasks_before = len(anyio.get_running_tasks())
                calls_before = len(hold_router.calls)
                with pytest.raises(InvalidArgumentError):
                    async with batch.hold():
                        pytest.fail("body must not run on ended lease")
                with pytest.raises(InvalidArgumentError):
                    await batch.pull(1)
                with pytest.raises(InvalidArgumentError):
                    await batch.release()
                assert len(anyio.get_running_tasks()) == tasks_before
                assert len(hold_router.calls) == calls_before
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == 1
    assert release_route.call_count == 0


_FATAL_RENEW_RESPONSES: dict[str, tuple[HTTPStatus, dict[str, str] | None, bytes | None]] = {
    "400-bad-request": (HTTPStatus.BAD_REQUEST, _refusal_json("bad_request", "invalid"), None),
    "413-body-too-large": (
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        _refusal_json("body_too_large", "too large"),
        None,
    ),
    "503-not-ready": (
        HTTPStatus.SERVICE_UNAVAILABLE,
        _refusal_json("not_ready", "draining"),
        None,
    ),
    "protocol-error": (HTTPStatus.OK, None, b"not-json"),
}
_FATAL_RENEW_CAUSE_TYPES: dict[str, type[Exception]] = {
    "400-bad-request": BadRequestError,
    "413-body-too-large": BodyTooLargeError,
    "503-not-ready": NotReadyError,
    "protocol-error": ProtocolError,
    "foreign-exception": ValueError,
    "sleep-raises": RuntimeError,
}


def _assert_fatal_renew_outcome(
    case: str,
    err: LeaseLostError,
    renew_calls: int,
    release_calls: int,
) -> None:
    """Assert expected cause type, release count, and notes for one fatal-renew case."""
    assert renew_calls == (0 if case == "sleep-raises" else 1)
    if case == "client-closed-inflight":
        assert isinstance(err.cause, ClientClosedError)
        notes = getattr(err, "__notes__", [])
        assert any("LeaseReleaseError" in note and "(ClientClosedError)" in note for note in notes)
        assert release_calls == 0
    else:
        assert release_calls == 1
        assert isinstance(err.cause, _FATAL_RENEW_CAUSE_TYPES[case])


@pytest.mark.parametrize(
    "case",
    [
        "400-bad-request",
        "413-body-too-large",
        "503-not-ready",
        "protocol-error",
        "client-closed-inflight",
        "foreign-exception",
        "sleep-raises",
    ],
)
async def test_renew_other_fatal_errors_and_client_closed_are_fatal_and_run_release(
    hold_router: respx2.MockRouter,
    case: str,
) -> None:
    """Non-retryable renew errors (incl. in-flight ClientClosedError) are fatal & run release."""
    clock = _FakeHoldClock()
    renew_started = anyio.Event()
    client_closed = anyio.Event()
    sleep_boom = RuntimeError("custom sleep exploded")
    foreign_boom = ValueError("foreign hook boom")

    async def _sleep_maybe_raises(delay: float) -> None:
        if case == "sleep-raises":
            clock.delays.append(delay)
            raise sleep_boom
        await clock.sleep(delay)

    async def _renew_side_effect(_request: httpx2.Request) -> httpx2.Response:
        if case in _FATAL_RENEW_RESPONSES:
            status, json_body, raw_body = _FATAL_RENEW_RESPONSES[case]
            return (
                httpx2.Response(status, json=json_body)
                if json_body is not None
                else httpx2.Response(status, content=raw_body or b"")
            )
        if case == "client-closed-inflight":
            renew_started.set()
            await client_closed.wait()
            msg = "connection closed"
            raise httpx2.ReadError(msg)
        raise foreign_boom

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_renew_side_effect,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    body_gate = anyio.Event()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate, renew_started, client_closed), clock=clock)
        try:
            supplied = httpx2.AsyncClient(trust_env=False)
            async with PachinkoClient(BASE_URL, http_client=supplied) as client:
                configure_hold_timing(
                    client,
                    HoldTiming(
                        wall_time=clock.wall_time,
                        monotonic=clock.monotonic,
                        sleep=_sleep_maybe_raises,
                    ),
                )
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                if case == "client-closed-inflight":

                    async def _close_supplied() -> None:
                        await clock.step(1)
                        await renew_started.wait()
                        await supplied.aclose()
                        client_closed.set()

                    tg.start_soon(_close_supplied)
                elif case != "sleep-raises":
                    tg.start_soon(clock.step, 1)

                with pytest.raises(LeaseLostError) as exc_info:
                    async with batch.hold():
                        await body_gate.wait()

            await supplied.aclose()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert len(clock.delays) == 1
    _assert_fatal_renew_outcome(
        case,
        exc_info.value,
        renew_route.call_count,
        release_route.call_count,
    )


@pytest.mark.parametrize("close_mode", ["supplied-http-client", "pachinko-client"])
async def test_renew_client_closed_before_attempt_is_fatal_with_no_request_or_retry(
    hold_router: respx2.MockRouter,
    close_mode: str,
) -> None:
    """Closing the client while renew sleeps is fatal with 0 requests, 0 retries, & note (N6)."""
    clock = _FakeHoldClock()
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": _ms(BASE_WALL_S + 600.0)},
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    body_gate = anyio.Event()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate,), clock=clock)
        try:
            supplied = httpx2.AsyncClient(trust_env=False)
            client = (
                PachinkoClient(BASE_URL, http_client=supplied)
                if close_mode == "supplied-http-client"
                else PachinkoClient(BASE_URL)
            )
            await client.__aenter__()
            try:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )

                async def _close_while_sleeping() -> None:
                    await clock.wait_started(1)
                    if close_mode == "supplied-http-client":
                        await supplied.aclose()
                    else:
                        await client.__aexit__(None, None, None)
                    clock.release(1)

                tg.start_soon(_close_while_sleeping)
                with pytest.raises(LeaseLostError) as exc_info:
                    async with batch.hold():
                        await body_gate.wait()
                assert get_held_lease_ids(client) == frozenset()
            finally:
                await client.__aexit__(None, None, None)
                await supplied.aclose()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == 0
    assert release_route.call_count == 0
    assert len(clock.delays) == 1
    assert batch.release_result is None
    err = exc_info.value
    assert isinstance(err.cause, ClientClosedError)
    assert err.__cause__ is err.cause
    assert "(ClientClosedError)" in str(err)
    notes = getattr(err, "__notes__", [])
    assert len(notes) == 1
    assert "LeaseReleaseError" in notes[0]
    assert "(ClientClosedError)" in notes[0]


@pytest.mark.parametrize("outcome", ["recovers", "turns-into-409"])
async def test_renew_retries_transport_and_408_with_backoff_and_recovers(
    hold_router: respx2.MockRouter,
    outcome: str,
) -> None:
    """Retries `TransportError`, `TransportTimeoutError`, and `408` with 1s, 2s, 4s backoff."""
    clock = _FakeHoldClock()
    renewed_at = _ms(BASE_WALL_S + 600.0)
    final_response = (
        httpx2.Response(HTTPStatus.OK, json={"expires_at": renewed_at})
        if outcome == "recovers"
        else httpx2.Response(
            HTTPStatus.CONFLICT,
            json=_refusal_json("lease_not_active", "lapsed during retry"),
        )
    )
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=[
            httpx2.ConnectError("transient connect"),
            httpx2.ReadTimeout("transient read timeout"),
            httpx2.Response(
                HTTPStatus.REQUEST_TIMEOUT,
                json=_refusal_json("request_timeout", "busy"),
            ),
            final_response,
        ],
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    body_gate = anyio.Event()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                if outcome == "recovers":
                    async with batch.hold():
                        # Sleep 1: 150s pacing; sleeps 2-4: 1s, 2s, 4s backoff; sleep 5: pacing.
                        await clock.step(1)
                        await clock.step(2)
                        await clock.step(3)
                        await clock.step(4)
                        await clock.wait_started(5)
                        assert batch.expires_at == renewed_at
                else:

                    async def _drive() -> None:
                        await clock.step(1)
                        await clock.step(2)
                        await clock.step(3)
                        await clock.step(4)

                    tg.start_soon(_drive)
                    with pytest.raises(LeaseLostError) as exc_info:
                        async with batch.hold():
                            await body_gate.wait()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == FOUR_CALLS
    assert clock.delays[:4] == [
        pytest.approx(150.0),
        pytest.approx(1.0),
        pytest.approx(2.0),
        pytest.approx(4.0),
    ]
    if outcome == "recovers":
        assert release_route.call_count == 1
    else:
        assert isinstance(exc_info.value.cause, LeaseNotActiveError)
        assert release_route.call_count == 0


async def test_renew_retries_stop_at_estimated_expiry_and_run_release(
    hold_router: respx2.MockRouter,
) -> None:
    """Exponential backoff (1, 2, 4, 8, 16, 16...) stops before `expiry_mono`, keeping cause."""
    clock = _FakeHoldClock(auto_advance=True)
    # 100 s TTL -> first attempt at t=50 s (50 s remaining).
    # Backoff delays fitting strictly before 100 s: 1, 2, 4, 8, 16, 16 (at t=97);
    # next 16 would land at 113 >= 100 -> stop with 7 attempts total!
    last_err = httpx2.ReadError("final attempt error")
    responses: list[object] = [
        httpx2.ConnectError("attempt 1"),
        httpx2.ConnectError("attempt 2"),
        httpx2.ConnectError("attempt 3"),
        httpx2.ConnectError("attempt 4"),
        httpx2.ConnectError("attempt 5"),
        httpx2.ConnectError("attempt 6"),
        last_err,
    ]
    call_idx = 0

    def _on_renew(_request: httpx2.Request) -> httpx2.Response:
        nonlocal call_idx
        item = responses[call_idx]
        call_idx += 1
        assert isinstance(item, Exception)
        raise item

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_on_renew,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    body_gate = anyio.Event()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + 100.0),
                )
                with pytest.raises(LeaseLostError) as exc_info:
                    async with batch.hold():
                        await body_gate.wait()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == len(responses)
    assert clock.delays == [
        pytest.approx(50.0),
        pytest.approx(1.0),
        pytest.approx(2.0),
        pytest.approx(4.0),
        pytest.approx(8.0),
        pytest.approx(16.0),
        pytest.approx(16.0),
    ]
    assert release_route.call_count == 1
    assert isinstance(exc_info.value.cause, TransportError)
    assert exc_info.value.cause.__cause__ is last_err


async def test_renew_attempt_timeout_produces_retryable_transport_timeout(
    hold_router: respx2.MockRouter,
) -> None:
    """A stalled renew exceeding `renew_attempt_timeout` yields retryable timeout error."""
    clock = _FakeHoldClock()
    stalled_gate = anyio.Event()
    renewed_at = _ms(BASE_WALL_S + 600.0)
    attempts = 0

    async def _renew_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            # Wait forever so real move_on_after(TINY_TIMEOUT_S) fires on attempt 1.
            await stalled_gate.wait()
        return httpx2.Response(HTTPStatus.OK, json={"expires_at": renewed_at})

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_renew_side_effect,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(stalled_gate,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                # Tiny real attempt timeout because move_on_after must fire on attempt 1.
                configure_hold_timing(
                    client,
                    clock.timing(renew_attempt_timeout=TINY_TIMEOUT_S),
                )
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                async with batch.hold():
                    # Sleep 1 (150 s) -> attempt 1 times out -> sleep 2 (1 s) -> attempt 2 ok.
                    await clock.step(1)
                    await clock.step(2)
                    await clock.wait_started(3)
                    assert batch.expires_at == renewed_at
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert attempts == TWO_CALLS
    assert renew_route.call_count == 1
    assert clock.delays[:2] == [pytest.approx(150.0), pytest.approx(1.0)]
    assert release_route.call_count == 1


@pytest.mark.parametrize(
    "remaining_s",
    [-10.0, -100.0],
    ids=["past-expiry-10s", "clock-400s-behind-on-300s-ttl"],
)
async def test_renew_past_expiry_and_clock_behind_drops_retries_to_none(
    hold_router: respx2.MockRouter,
    remaining_s: float,
) -> None:
    """When `expires_at` is already past (incl. >1 TTL behind), 1 attempt runs & 0 retries."""
    clock = _FakeHoldClock()
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=httpx2.ConnectError("transient failure"),
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    body_gate = anyio.Event()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + remaining_s),
                )
                with pytest.raises(LeaseLostError) as exc_info:
                    async with batch.hold():
                        await body_gate.wait()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert renew_route.call_count == 1
    assert clock.delays == []
    assert release_route.call_count == 1
    assert isinstance(exc_info.value.cause, TransportError)


async def _run_retry_edge_scenario(
    *,
    scenario: str,
    batch: Batch,
    clock: _FakeHoldClock,
    attempt_started: anyio.Event,
    attempt_unblock: anyio.Event,
) -> LeaseLostError | None:
    """Execute one N7 retry edge scenario inside `batch.hold()`."""
    if scenario == "ack-extends-during-attempt":
        async with batch.hold():
            await clock.step(1)
            await attempt_started.wait()
            await batch.ack(batch.records[0])
            attempt_unblock.set()
            await clock.wait_started(2)
            assert clock.delays[1] > EXTENDED_DELAY_FLOOR_S
        return None
    if scenario == "ack-extends-during-backoff":
        async with batch.hold():
            await clock.step(1)
            await clock.wait_started(2)
            assert clock.delays[1] == pytest.approx(1.0)
            await batch.ack(batch.records[0])
            await clock.wait_started(3)
            assert clock.delays[2] > EXTENDED_DELAY_FLOOR_S
        return None

    async def _run_exhausting_hold() -> None:
        async with batch.hold():
            await clock.step(1)
            if scenario == "expiry-passes-during-backoff":
                await clock.step(2, mono_advance=20.0, wall_advance=20.0)
            else:
                await clock.step(2)
            await anyio.sleep_forever()

    with pytest.raises(LeaseLostError) as exc_info:
        await _run_exhausting_hold()
    return exc_info.value


@pytest.mark.parametrize(
    "scenario",
    [
        "ack-extends-during-attempt",
        "ack-extends-during-backoff",
        "expiry-passes-during-backoff",
        "retry-clamps-attempt-bound-positive",
    ],
)
async def test_renew_retry_uses_current_expiry_rechecks_after_backoff_and_never_passes_non_positive_bound(  # noqa: E501 -- exact rework test-plan name
    hold_router: respx2.MockRouter,
    scenario: str,
) -> None:
    """Retry decisions use latest `expires_at`, re-check post-backoff, and keep bounds > 0 (N7)."""
    clock = _FakeHoldClock()
    attempt_started = anyio.Event()
    attempt_unblock = anyio.Event()
    attempts = 0

    async def _renew_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        if scenario == "ack-extends-during-attempt" and attempts == 1:
            attempt_started.set()
            await attempt_unblock.wait()
            msg = "transient during ack"
            raise httpx2.ConnectError(msg)
        if scenario == "retry-clamps-attempt-bound-positive":
            if attempts == 1:
                msg = "first fail"
                raise httpx2.ConnectError(msg)
            # Remaining is TINY_TIMEOUT_S (< 10 s); wait so clamped bound fires.
            await attempt_unblock.wait()
        msg = "retryable failure"
        raise httpx2.ConnectError(msg)

    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_renew_side_effect,
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/ack").respond(
        HTTPStatus.OK,
        json={"expires_at": _ms(BASE_WALL_S + 600.0)},
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    lost_err: LeaseLostError | None = None

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(attempt_started, attempt_unblock), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                initial_ttl = (
                    2.0 + (2.0 * TINY_TIMEOUT_S)
                    if scenario == "retry-clamps-attempt-bound-positive"
                    else 10.0
                )
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + initial_ttl),
                )
                lost_err = await _run_retry_edge_scenario(
                    scenario=scenario,
                    batch=batch,
                    clock=clock,
                    attempt_started=attempt_started,
                    attempt_unblock=attempt_unblock,
                )
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert release_route.call_count == 1
    assert renew_route.call_count == 1
    if scenario == "expiry-passes-during-backoff":
        assert lost_err is not None
        assert isinstance(lost_err.cause, TransportError)
    elif scenario == "retry-clamps-attempt-bound-positive":
        assert attempts == TWO_CALLS
        assert lost_err is not None
        assert isinstance(lost_err.cause, TransportTimeoutError)
    else:
        assert lost_err is None


async def test_inflight_renew_failing_during_exit_shutdown_still_raises_lease_lost(
    hold_router: respx2.MockRouter,
) -> None:
    """In-flight renew raising `RuntimeError` on shutdown cancel raises `LeaseLostError` (A1)."""
    clock = _FakeHoldClock()
    renew_started = anyio.Event()
    shutdown_boom = RuntimeError("hook failed in finally during shutdown")

    async def _renew_side_effect(_request: httpx2.Request) -> httpx2.Response:
        renew_started.set()
        try:
            await anyio.sleep_forever()
        finally:
            raise shutdown_boom
        raise AssertionError  # pragma: no cover

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_renew_side_effect,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(renew_started,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )

                async def _run_shutdown_hold() -> None:
                    async with batch.hold():
                        await clock.step(1)
                        await renew_started.wait()
                        # Body returns while renew is in flight -> shutdown cancel triggers boom.

                with pytest.raises(LeaseLostError) as exc_info:
                    await _run_shutdown_hold()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert exc_info.value.cause is shutdown_boom
    assert exc_info.value.__cause__ is shutdown_boom
    assert "(RuntimeError)" in str(exc_info.value)
    assert release_route.call_count == 1


@pytest.mark.parametrize(
    ("case", "ttl_s", "expected_cause_type"),
    [
        pytest.param("past-expiry-transport", -10.0, TransportError, id="past-expiry-transport"),
        pytest.param(
            "past-expiry-timeout",
            -10.0,
            TransportTimeoutError,
            id="past-expiry-timeout",
        ),
        pytest.param("past-expiry-408", -10.0, RequestTimeoutError, id="past-expiry-408"),
        pytest.param("far-expiry-transport", TTL_300_S, None, id="far-expiry-transport"),
    ],
)
async def test_inflight_retryable_renew_during_exit_shutdown_follows_exhaustion_spec(
    hold_router: respx2.MockRouter,
    case: str,
    ttl_s: float,
    expected_cause_type: type[Exception] | None,
) -> None:
    """Retryable renew finishing during shutdown raises `LeaseLostError` iff retries exhausted."""
    clock = _FakeHoldClock()
    renew_started = anyio.Event()
    cancelled_cls = anyio.get_cancelled_exc_class()

    async def _renew_side_effect(_request: httpx2.Request) -> httpx2.Response:
        renew_started.set()
        if case == "past-expiry-408":
            try:
                await anyio.sleep_forever()
            except cancelled_cls:
                return httpx2.Response(
                    HTTPStatus.REQUEST_TIMEOUT,
                    json=_refusal_json("request_timeout", "renew timed out at shutdown"),
                )
        try:
            await anyio.sleep_forever()
        finally:
            if case == "past-expiry-timeout":
                msg = "read timed out during shutdown"
                raise httpx2.ReadTimeout(msg)
            msg = "connection reset during shutdown"
            raise httpx2.ConnectError(msg)

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(
        side_effect=_renew_side_effect,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(renew_started,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + ttl_s),
                )

                async def _run_shutdown_hold() -> None:
                    async with batch.hold():
                        if ttl_s > ONE_SECOND:
                            await clock.step(1)
                        await renew_started.wait()
                        # Body returns while the retryable renew is in flight.

                if expected_cause_type is None:
                    await _run_shutdown_hold()
                else:
                    with pytest.raises(LeaseLostError) as exc_info:
                        await _run_shutdown_hold()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert release_route.call_count == 1
    assert batch.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(LEASE_V7),
    )
    if expected_cause_type is not None:
        assert isinstance(exc_info.value.cause, expected_cause_type)
        assert exc_info.value.__cause__ is exc_info.value.cause
        assert f"({expected_cause_type.__name__})" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Criterion 7: Exit release failures, timeout, all 8 precedence rows, cancel group
# ---------------------------------------------------------------------------


_EXIT_RELEASE_RESPONSES: dict[str, tuple[HTTPStatus, dict[str, str] | None, bytes | None]] = {
    "409": (HTTPStatus.CONFLICT, _refusal_json("lease_not_active", "expired"), None),
    "403": (HTTPStatus.FORBIDDEN, _refusal_json("lease_not_yours", "wrong owner"), None),
    "408": (HTTPStatus.REQUEST_TIMEOUT, _refusal_json("request_timeout", "timed out"), None),
    "503": (HTTPStatus.SERVICE_UNAVAILABLE, _refusal_json("not_ready", "draining"), None),
    "protocol": (HTTPStatus.OK, None, b"bad-json"),
}


@pytest.mark.parametrize(
    ("case", "expected_cause_type"),
    [
        pytest.param("409", LeaseNotActiveError, id="409-lease-not-active"),
        pytest.param("403", LeaseNotYoursError, id="403-lease-not-yours"),
        pytest.param("408", RequestTimeoutError, id="408-request-timeout"),
        pytest.param("503", NotReadyError, id="503-not-ready"),
        pytest.param("transport", TransportError, id="transport-error"),
        pytest.param("protocol", ProtocolError, id="protocol-error"),
        pytest.param("closed", ClientClosedError, id="client-closed"),
        pytest.param("foreign", RuntimeError, id="foreign-exception"),
    ],
)
async def test_exit_release_failure_raises_plain_lease_release_error(
    hold_router: respx2.MockRouter,
    case: str,
    expected_cause_type: type[Exception],
) -> None:
    """Every exit release failure class raises plain `LeaseReleaseError` with original cause."""
    clock = _FakeHoldClock()
    foreign_err = RuntimeError("release hook exploded")

    def _release_side_effect(_request: httpx2.Request) -> httpx2.Response:
        if case in _EXIT_RELEASE_RESPONSES:
            status, json_body, raw_body = _EXIT_RELEASE_RESPONSES[case]
            return (
                httpx2.Response(status, json=json_body)
                if json_body is not None
                else httpx2.Response(status, content=raw_body or b"")
            )
        if case == "transport":
            msg = "connection reset"
            raise httpx2.ConnectError(msg)
        raise foreign_err

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").mock(
        side_effect=_release_side_effect,
    )

    supplied = httpx2.AsyncClient(trust_env=False)
    async with PachinkoClient(BASE_URL, http_client=supplied) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )

        async def _run_exit_release_fail() -> None:
            async with batch.hold():
                if case == "closed":
                    await supplied.aclose()

        with pytest.raises(LeaseReleaseError) as exc_info:
            await _run_exit_release_fail()
    await supplied.aclose()

    err = exc_info.value
    assert type(err) is LeaseReleaseError
    assert err.lease_id == LeaseId(LEASE_V7)
    assert err.consumer_id == CONSUMER_ID
    assert err.timed_out is False
    assert isinstance(err.cause, expected_cause_type)
    assert err.__cause__ is err.cause
    assert batch.release_result is None
    if case == "409":
        assert error_view(err) == snapshot("""\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') failed (LeaseNotActiveError); see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| LeaseNotActiveError('409 lease_not_active: expired')
timed_out| False
cause| LeaseNotActiveError
""")


async def test_exit_release_timeout_exits_within_bound_and_raises_lease_release_error(
    hold_router: respx2.MockRouter,
) -> None:
    """A stalled exit release exceeds `release_timeout` and raises plain `LeaseReleaseError`."""
    clock = _FakeHoldClock()
    stalled_gate = anyio.Event()

    async def _stalled_release(_request: httpx2.Request) -> httpx2.Response:
        await stalled_gate.wait()
        return httpx2.Response(HTTPStatus.OK, json=_release_json())

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").mock(side_effect=_stalled_release)
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(stalled_gate,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                # Tiny real release_timeout because move_on_after must fire.
                configure_hold_timing(client, clock.timing(release_timeout=TINY_TIMEOUT_S))
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                start = anyio.current_time()
                with pytest.raises(LeaseReleaseError) as exc_info:
                    async with batch.hold():
                        pass
                elapsed = anyio.current_time() - start
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert elapsed < 1.0
    err = exc_info.value
    assert err.timed_out is True
    assert err.cause is None
    assert err.__cause__ is None
    assert batch.release_result is None
    assert error_view(err) == snapshot("""\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') timed out.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| None
timed_out| True
cause| None
""")


@dataclass(frozen=True, slots=True)
class _HoldDriver:
    """Shared test harness objects passed to multi-path `hold()` helpers."""

    batch: Batch
    clock: _FakeHoldClock
    tg: anyio.abc.TaskGroup
    body_gate: anyio.Event


async def _run_precedence_rows_1_to_4(
    row: str,
    driver: _HoldDriver,
    release_route: respx2.Route,
) -> None:
    """Run rows 1 through 4 of the Decision 0018 Section 8 precedence table."""
    batch = driver.batch
    if row == "row1-normal-released":
        async with batch.hold():
            pass
        assert batch.release_result is not None
        assert release_route.call_count == 1
        return
    if row == "row1-normal-observed-end-skipped":
        async with batch.hold():
            with pytest.raises(LeaseNotActiveError):
                await batch.ack(batch.records[0])
        assert batch.release_result is None
        assert release_route.call_count == 0
        return
    if row == "row2-normal-release-failed":
        with pytest.raises(LeaseReleaseError) as rel_exc:
            async with batch.hold():
                pass
        assert isinstance(rel_exc.value.cause, NotReadyError)
        return
    if row == "row3-lost-late-outer-cancel-checkpoint":
        # N4: body catches body_scope cancel, cancels outer_scope synchronously,
        # and returns normally -> checkpoint_if_cancelled() delivers outer cancel.
        with anyio.CancelScope() as outer_scope:
            driver.tg.start_soon(driver.clock.step, 1)
            async with batch.hold():
                try:
                    await driver.body_gate.wait()
                except anyio.get_cancelled_exc_class():
                    outer_scope.cancel()
        assert outer_scope.cancelled_caught
        assert release_route.call_count == 0
        return

    driver.tg.start_soon(driver.clock.step, 1)
    with pytest.raises(LeaseLostError) as lost_exc:
        async with batch.hold():
            await driver.body_gate.wait()
    if row == "row4-lost-and-release-failed":
        notes = getattr(lost_exc.value, "__notes__", [])
        assert len(notes) == 1
        assert "LeaseReleaseError" in notes[0]
        assert "(NotReadyError)" in notes[0]
    else:
        assert not hasattr(lost_exc.value, "__notes__")
        expected_rel = 0 if row == "row3-lost-release-skipped" else 1
        assert release_route.call_count == expected_rel


async def _run_precedence_rows_5_to_8(
    row: str,
    driver: _HoldDriver,
    release_route: respx2.Route,
) -> None:
    """Run rows 5 through 8 of the Decision 0018 Section 8 precedence table."""
    batch = driver.batch
    body_err = RuntimeError(f"body-error-{row}")
    if row in {"row5-body-exc-release-ok", "row6-body-exc-and-release-failed"}:
        with pytest.raises(RuntimeError) as caught:
            async with batch.hold():
                raise body_err
        assert caught.value is body_err
        if row == "row5-body-exc-release-ok":
            assert not hasattr(caught.value, "__notes__")
            assert release_route.call_count == 1
        else:
            notes = getattr(caught.value, "__notes__", [])
            assert len(notes) == 1
            assert "LeaseReleaseError" in notes[0]
            assert "(NotReadyError)" in notes[0]
        return

    if row == "row7-body-exc-lost-and-release-failed":
        driver.tg.start_soon(driver.clock.step, 1)

        async def _run_row7() -> None:
            async with batch.hold():
                try:
                    await driver.body_gate.wait()
                finally:
                    raise body_err

        with pytest.raises(RuntimeError) as caught:
            await _run_row7()
        assert caught.value is body_err
        notes = getattr(caught.value, "__notes__", [])
        assert len(notes) == TWO_NOTES
        assert any("LeaseLostError" in n and "(BadRequestError)" in n for n in notes)
        assert any("LeaseReleaseError" in n and "(NotReadyError)" in n for n in notes)
        return

    # row8: outer cancel wins over release failure with no notes.
    with anyio.CancelScope() as outer_scope:
        async with batch.hold():
            outer_scope.cancel()
            await anyio.lowlevel.checkpoint()
    assert outer_scope.cancelled_caught
    assert release_route.call_count == 1


@pytest.mark.parametrize(
    "row",
    [
        "row1-normal-released",
        "row1-normal-observed-end-skipped",
        "row2-normal-release-failed",
        "row3-lost-release-ok",
        "row3-lost-release-skipped",
        "row3-lost-late-outer-cancel-checkpoint",
        "row4-lost-and-release-failed",
        "row5-body-exc-release-ok",
        "row6-body-exc-and-release-failed",
        "row7-body-exc-lost-and-release-failed",
        "row8-outer-cancel-and-release-failed",
    ],
)
async def test_precedence_all_eight_rows_and_checkpoint_if_cancelled(
    hold_router: respx2.MockRouter,
    row: str,
) -> None:
    """Every Decision 0018 Section 8 precedence row, `add_note`, and `checkpoint_if_cancelled`."""
    clock = _FakeHoldClock()
    renew_status = (
        HTTPStatus.CONFLICT
        if row in {"row3-lost-release-skipped", "row3-lost-late-outer-cancel-checkpoint"}
        else HTTPStatus.BAD_REQUEST
    )
    renew_code = "lease_not_active" if renew_status == HTTPStatus.CONFLICT else "bad_request"
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        renew_status,
        json=_refusal_json(renew_code, "renew failed"),
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/ack").respond(
        HTTPStatus.CONFLICT,
        json=_refusal_json("lease_not_active", "ack observed end"),
    )
    release_fails = row in {
        "row2-normal-release-failed",
        "row4-lost-and-release-failed",
        "row6-body-exc-and-release-failed",
        "row7-body-exc-lost-and-release-failed",
        "row8-outer-cancel-and-release-failed",
    }
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.SERVICE_UNAVAILABLE if release_fails else HTTPStatus.OK,
        json=_refusal_json("not_ready", "release failed") if release_fails else _release_json(),
    )
    watchdog = _Watchdog()
    body_gate = anyio.Event()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                driver = _HoldDriver(batch=batch, clock=clock, tg=tg, body_gate=body_gate)
                if row.startswith(("row1", "row2", "row3", "row4")):
                    await _run_precedence_rows_1_to_4(row, driver, release_route)
                else:
                    await _run_precedence_rows_5_to_8(row, driver, release_route)
        finally:
            watchdog.stop()

    assert not watchdog.fired


@pytest.mark.parametrize(
    "row",
    [
        "row1-normal-release-ok",
        "row2-normal-release-failed",
        "row3-lost-release-ok",
        "row4-lost-and-release-failed",
    ],
)
async def test_late_outer_cancel_during_shielded_release_delivers_cancel_across_rows_1_to_4(
    hold_router: respx2.MockRouter,
    row: str,
) -> None:
    """Outer cancel during Shielded block 2 lets release finish, then delivers cancel (N3)."""
    clock = _FakeHoldClock()
    renew_fails = row in {"row3-lost-release-ok", "row4-lost-and-release-failed"}
    release_fails = row in {"row2-normal-release-failed", "row4-lost-and-release-failed"}
    probe = _GatedReleaseProbe(lease_id=LEASE_V7, fails=release_fails)
    body_gate = anyio.Event()
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.SERVICE_UNAVAILABLE,
        json=_refusal_json("not_ready", "renew failed"),
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").mock(
        side_effect=probe.handle,
    )
    watchdog = _Watchdog()
    outer_scope = anyio.CancelScope()
    after_hold_ran = False
    unexpected_error: BaseException | None = None

    async def _cancel_during_release() -> None:
        await probe.started.wait()
        outer_scope.cancel()
        for _ in range(FIVE_CALLS):
            await anyio.lowlevel.checkpoint()
        probe.unblock.set()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(
            tg,
            gates=(probe.started, probe.unblock, body_gate),
            clock=clock,
            cancel_scopes=(outer_scope,),
        )
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                tg.start_soon(_cancel_during_release)
                if renew_fails:
                    tg.start_soon(clock.step, 1)
                with outer_scope:
                    try:
                        async with batch.hold():
                            if renew_fails:
                                await body_gate.wait()
                        # No checkpoint after async with: only hold()'s own
                        # checkpoint_if_cancelled() can deliver outer_scope's cancel.
                        after_hold_ran = True
                    except (LeaseLostError, LeaseReleaseError) as err:
                        unexpected_error = err
                assert get_held_lease_ids(client) == frozenset()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert probe.completed
    assert not probe.cancelled
    assert release_route.call_count == 1
    assert outer_scope.cancelled_caught
    assert not after_hold_ran
    assert unexpected_error is None
    expected_result = (
        None
        if release_fails
        else ReleaseResult(pocket=PocketFate.IDLE, lease_id=LeaseId(LEASE_V7))
    )
    assert batch.release_result == expected_result


async def test_cancellation_only_base_exception_group_treated_as_outer_cancellation(
    hold_router: respx2.MockRouter,
) -> None:
    """A cancellation-only `BaseExceptionGroup` follows row 8: release runs, no notes added."""
    clock = _FakeHoldClock()
    cancelled_cls = anyio.get_cancelled_exc_class()
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.SERVICE_UNAVAILABLE,
        json=_refusal_json("not_ready", "release failed"),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with anyio.CancelScope() as outer_scope:
            async with batch.hold():
                outer_scope.cancel()
                try:
                    await anyio.lowlevel.checkpoint()
                except cancelled_cls as cancel_exc:
                    msg = "cancel-only-group"
                    raise BaseExceptionGroup(msg, [cancel_exc]) from None

    assert outer_scope.cancelled_caught
    assert release_route.call_count == 1
    assert get_held_lease_ids(client) == frozenset()


# ---------------------------------------------------------------------------
# Criterion 8: Startup cancel, tg.start abort rollback, BaseException rollback, no leaked tasks
# ---------------------------------------------------------------------------


async def test_startup_cancellation_leaks_nothing_and_sends_no_release(
    hold_router: respx2.MockRouter,
) -> None:
    """Entering `hold()` under an already-cancelled scope aborts cleanly with 0 releases/tasks."""
    clock = _FakeHoldClock()
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": _ms(BASE_WALL_S + 600.0)},
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    body_ran = False

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        tasks_before = len(anyio.get_running_tasks())
        with anyio.CancelScope() as outer_scope:
            outer_scope.cancel()
            async with batch.hold():
                body_ran = True
        tasks_after = len(anyio.get_running_tasks())

        assert outer_scope.cancelled_caught
        assert not body_ran
        assert renew_route.call_count == 0
        assert release_route.call_count == 0
        assert tasks_after == tasks_before
        assert get_held_lease_ids(client) == frozenset()

        # Because tracking rolled back cleanly, a subsequent hold() succeeds!
        async with batch.hold():
            pass
        assert release_route.call_count == 1


async def test_startup_abort_during_tg_start_rolls_back_tracking_and_tg(
    hold_router: respx2.MockRouter,
) -> None:
    """Cancel during `tg.start` proves rollback ran and `_renew_loop` never anchored (N1)."""
    clock = _FakeHoldClock()
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    outer_scope = anyio.CancelScope()
    timing_calls = 0
    wall_time_calls = 0
    observed_held_ids: frozenset[LeaseId] = frozenset()
    body_ran = False

    def _counting_wall_time() -> float:
        nonlocal wall_time_calls
        wall_time_calls += 1
        return clock.wall_s

    def _make_timing() -> HoldTiming:
        return HoldTiming(
            wall_time=_counting_wall_time,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )

    async with PachinkoClient(BASE_URL) as client:

        def _cancel_before_tg_start() -> HoldTiming:
            nonlocal timing_calls, observed_held_ids
            timing_calls += 1
            if timing_calls == 1:
                # Fires in __aenter__ strictly after is_held=True, held_lease_ids.add, and
                # tg.__aenter__(), and strictly before tg.start(_renew_loop).
                observed_held_ids = get_held_lease_ids(client)
                outer_scope.cancel()
            return _make_timing()

        configure_hold_timing(client, _cancel_before_tg_start)
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )

        # Pre-cancelled entry must abort at __aenter__'s entry checkpoint BEFORE get_timing().
        with anyio.CancelScope() as pre_cancelled:
            pre_cancelled.cancel()
            async with batch.hold():
                body_ran = True
        assert pre_cancelled.cancelled_caught
        assert timing_calls == 0

        tasks_before = len(anyio.get_running_tasks())
        with outer_scope:
            async with batch.hold():
                body_ran = True

        tasks_after = len(anyio.get_running_tasks())
        assert timing_calls == 1
        assert observed_held_ids == frozenset({LeaseId(LEASE_V7)})
        assert outer_scope.cancelled_caught
        assert not body_ran
        assert wall_time_calls == 0
        assert clock.delays == []
        assert release_route.call_count == 0
        assert batch.release_result is None
        assert tasks_after == tasks_before
        assert get_held_lease_ids(client) == frozenset()

        # Subsequent hold() must succeed, proving is_held and _held_lease_ids rolled back.
        async with batch.hold():
            pass
        assert release_route.call_count == 1


class _AbortBaseException(BaseException):
    """Non-Exception BaseException used to prove tracking rollback runs in `finally`."""


async def test_tracking_rollback_runs_in_finally_even_on_base_exception_in_release(
    hold_router: respx2.MockRouter,
) -> None:
    """Single tracking-rollback `finally` clears `is_held` & `_held_lease_ids` on BaseException."""
    clock = _FakeHoldClock()
    first = True

    def _release_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal first
        if first:
            first = False
            msg = "fatal base exception during release"
            raise _AbortBaseException(msg)
        return httpx2.Response(HTTPStatus.OK, json=_release_json())

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").mock(
        side_effect=_release_side_effect,
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with pytest.raises(_AbortBaseException):
            async with batch.hold():
                assert LeaseId(LEASE_V7) in get_held_lease_ids(client)

        assert get_held_lease_ids(client) == frozenset()
        # Because `is_held` and `_held_lease_ids` cleared in finally, re-holding works!
        async with batch.hold():
            pass
        assert get_held_lease_ids(client) == frozenset()
        assert batch.release_result is not None


async def _run_outlives_path(
    path: str,
    driver: _HoldDriver,
    renew_started: anyio.Event,
) -> None:
    """Execute one exit path for the no-helper-task-outlives matrix."""
    batch = driver.batch
    if path == "normal":
        async with batch.hold():
            await driver.clock.step(1)
            await driver.clock.wait_started(2)
        return
    if path == "body-raises":
        boom = ValueError("boom")
        with pytest.raises(ValueError, match="boom"):
            async with batch.hold():
                raise boom
        return
    if path == "outer-cancel":
        with anyio.CancelScope() as outer_scope:
            async with batch.hold():
                outer_scope.cancel()
                await anyio.lowlevel.checkpoint()
        return
    if path == "normal-cancels-inflight-renew":
        async with batch.hold():
            await driver.clock.step(1)
            await renew_started.wait()
        return
    if path in {"release-fails", "release-timeout"}:
        with pytest.raises(LeaseReleaseError):
            async with batch.hold():
                pass
        return
    if path == "renew-409":
        driver.tg.start_soon(driver.clock.step, 1)
    with pytest.raises(LeaseLostError):
        async with batch.hold():
            await driver.body_gate.wait()


@pytest.mark.parametrize(
    "path",
    [
        "normal",
        "body-raises",
        "outer-cancel",
        "renew-409",
        "renew-408-exhausted",
        "renew-attempt-timeout-exhausted",
        "normal-cancels-inflight-renew",
        "release-fails",
        "release-timeout",
    ],
)
async def test_no_helper_task_outlives_hold_across_all_paths(
    hold_router: respx2.MockRouter,
    path: str,
) -> None:
    """No helper task outlives `hold()` and `_held_lease_ids` empties on every exit path."""
    clock = _FakeHoldClock(
        auto_advance=path in {"renew-408-exhausted", "renew-attempt-timeout-exhausted"},
    )
    renew_started = anyio.Event()
    stalled_gate = anyio.Event()

    async def _renew_side_effect(_request: httpx2.Request) -> httpx2.Response:
        if path == "renew-409":
            return httpx2.Response(
                HTTPStatus.CONFLICT,
                json=_refusal_json("lease_not_active", "expired"),
            )
        if path == "renew-408-exhausted":
            return httpx2.Response(
                HTTPStatus.REQUEST_TIMEOUT,
                json=_refusal_json("request_timeout", "busy"),
            )
        if path in {"renew-attempt-timeout-exhausted", "normal-cancels-inflight-renew"}:
            renew_started.set()
            await stalled_gate.wait()
        return httpx2.Response(
            HTTPStatus.OK,
            json={"expires_at": _ms(clock.wall_s + TTL_300_S)},
        )

    async def _release_side_effect(_request: httpx2.Request) -> httpx2.Response:
        if path == "release-fails":
            return httpx2.Response(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json=_refusal_json("not_ready", "unavailable"),
            )
        if path == "release-timeout":
            await stalled_gate.wait()
        return httpx2.Response(HTTPStatus.OK, json=_release_json())

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(side_effect=_renew_side_effect)
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").mock(
        side_effect=_release_side_effect,
    )
    watchdog = _Watchdog()
    body_gate = anyio.Event()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate, renew_started, stalled_gate), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                attempt_to = TINY_TIMEOUT_S if path == "renew-attempt-timeout-exhausted" else 10.0
                release_to = TINY_TIMEOUT_S if path == "release-timeout" else 5.0
                configure_hold_timing(
                    client,
                    clock.timing(
                        renew_attempt_timeout=attempt_to,
                        release_timeout=release_to,
                    ),
                )
                initial_ttl = (
                    -1.0
                    if path == "renew-attempt-timeout-exhausted"
                    else (4.0 if path == "renew-408-exhausted" else TTL_300_S)
                )
                batch = await _acquire_batch(
                    client,
                    hold_router,
                    expires_at=_ms(BASE_WALL_S + initial_ttl),
                )
                tasks_before = len(anyio.get_running_tasks())
                driver = _HoldDriver(batch=batch, clock=clock, tg=tg, body_gate=body_gate)
                await _run_outlives_path(path, driver, renew_started)
                assert len(anyio.get_running_tasks()) == tasks_before
                assert get_held_lease_ids(client) == frozenset()
        finally:
            watchdog.stop()

    assert not watchdog.fired


# ---------------------------------------------------------------------------
# Criterion 9: Live pull continuation, unfenced pull workaround, hold() entry checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_live_batch_and_lease_pull_appends_records_and_refreshes_expiry(
    hold_router: respx2.MockRouter,
    kind: str,
) -> None:
    """`pull(limit)` on live `Batch`/`Lease` appends records, advances `expires_at`, handles 0."""
    initial_exp = _ms(BASE_WALL_S + 100.0)
    second_exp = _ms(BASE_WALL_S + 200.0)
    third_exp = _ms(BASE_WALL_S + 250.0)
    pull_responses = [
        httpx2.Response(
            HTTPStatus.OK,
            json=_batch_json(
                expires_at=second_exp,
                records=[_pulled_record_payload(RECORD_KEY_2, 2)],
            ),
        ),
        httpx2.Response(
            HTTPStatus.OK,
            json=_batch_json(expires_at=third_exp, records=[]),
        ),
    ]
    if kind == "batch":
        pull_responses.insert(
            0,
            httpx2.Response(HTTPStatus.OK, json=_batch_json(expires_at=initial_exp)),
        )
    else:
        hold_router.get(f"{BASE_URL}/consumers/{CONSUMER_ID}/lease").respond(
            HTTPStatus.OK,
            json=_lease_json(expires_at=initial_exp),
        )
    pull_route = hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
        side_effect=pull_responses,
    )

    async with PachinkoClient(BASE_URL) as client:
        obj: Batch | Lease
        if kind == "batch":
            pulled = await client.acquire_lease(CONSUMER_ID, 1)
            assert isinstance(pulled, Batch)
            obj = pulled
        else:
            fetched = await client.get_lease(CONSUMER_ID)
            assert isinstance(fetched, Lease)
            obj = fetched

        more = await obj.pull(5)
        assert len(more) == 1
        assert obj.expires_at == second_exp
        if kind == "batch":
            assert more == (PulledRecord(record_key=RECORD_KEY_2, rank=2, payload=b"payload"),)
            assert obj.records == (
                PulledRecord(record_key=RECORD_KEY_1, rank=1, payload=b"payload"),
                PulledRecord(record_key=RECORD_KEY_2, rank=2, payload=b"payload"),
            )
        else:
            assert more == (
                HeldRecord(
                    record_key=RECORD_KEY_2,
                    rank=2,
                    payload=b"payload",
                    mark=Mark.UNSETTLED,
                ),
            )
            assert obj.records == (
                HeldRecord(
                    record_key=RECORD_KEY_1,
                    rank=1,
                    payload=b"payload",
                    mark=Mark.UNSETTLED,
                ),
                HeldRecord(
                    record_key=RECORD_KEY_2,
                    rank=2,
                    payload=b"payload",
                    mark=Mark.UNSETTLED,
                ),
            )
        assert more[0] in obj.records

        # limit=0 continuation returns empty tuple and still advances expires_at.
        empty_more = await obj.pull(0)
        assert empty_more == ()
        assert obj.expires_at == third_exp

    expected_calls = THREE_CALLS if kind == "batch" else TWO_CALLS
    assert pull_route.call_count == expected_calls


def _assert_unwanted_release_notes(err: LeaseLostError, outcome: str) -> None:
    """Assert `LeaseLostError` attributes and unwanted-lease release notes."""
    assert err.lease_id == LeaseId(LEASE_V7)
    assert err.consumer_id == CONSUMER_ID
    assert isinstance(err.cause, LeaseNotActiveError)
    assert err.cause.status_code == HTTPStatus.CONFLICT
    assert err.cause.code == "lease_not_active"
    assert err.__cause__ is err.cause
    notes = getattr(err, "__notes__", [])
    if outcome == "ok":
        assert notes == []
    elif outcome == "fails":
        assert len(notes) == 1
        assert LEASE_V7_ALT in notes[0]
        assert "LeaseReleaseError" in notes[0]
        assert "(NotReadyError)" in notes[0]
    else:
        assert len(notes) == 1
        assert LEASE_V7_ALT in notes[0]
        assert "timed out" in notes[0]


@pytest.mark.parametrize("kind", ["batch", "lease"])
@pytest.mark.parametrize("unwanted_release_outcome", ["ok", "fails", "times-out"])
async def test_live_pull_different_lease_id_releases_unwanted_lease_and_raises_lease_lost(
    hold_router: respx2.MockRouter,
    kind: str,
    unwanted_release_outcome: str,
) -> None:
    """Different `lease_id` releases unwanted lease (shielded, bounded) -> `LeaseLostError`."""
    clock = _FakeHoldClock()
    initial_exp = _ms(BASE_WALL_S + TTL_300_S)
    stalled_gate = anyio.Event()
    unwanted_release_attempts = 0

    async def _unwanted_release(_request: httpx2.Request) -> httpx2.Response:
        nonlocal unwanted_release_attempts
        unwanted_release_attempts += 1
        if unwanted_release_outcome == "fails":
            return httpx2.Response(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json=_refusal_json("not_ready", "unwanted release refused"),
            )
        if unwanted_release_outcome == "times-out":
            await stalled_gate.wait()
        return httpx2.Response(HTTPStatus.OK, json=_release_json(lease_id=LEASE_V7_ALT))

    pull_responses = [
        httpx2.Response(
            HTTPStatus.OK,
            json=_batch_json(
                lease_id=LEASE_V7_ALT,
                expires_at=_ms(BASE_WALL_S + 900.0),
                records=[_pulled_record_payload(RECORD_KEY_2, 2)],
            ),
        ),
    ]
    if kind == "batch":
        pull_responses.insert(
            0,
            httpx2.Response(HTTPStatus.OK, json=_batch_json(expires_at=initial_exp)),
        )
    else:
        hold_router.get(f"{BASE_URL}/consumers/{CONSUMER_ID}/lease").respond(
            HTTPStatus.OK,
            json=_lease_json(expires_at=initial_exp),
        )
    hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
        side_effect=pull_responses,
    )
    unwanted_rel_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7_ALT}/release").mock(
        side_effect=_unwanted_release,
    )
    orig_rel_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(lease_id=LEASE_V7),
    )
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(stalled_gate,), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                release_to = TINY_TIMEOUT_S if unwanted_release_outcome == "times-out" else 5.0
                configure_hold_timing(client, clock.timing(release_timeout=release_to))
                raw: object = (
                    await client.acquire_lease(CONSUMER_ID, 1)
                    if kind == "batch"
                    else await client.get_lease(CONSUMER_ID)
                )
                assert isinstance(raw, (Batch, Lease))
                obj = raw
                orig_records = obj.records
                with pytest.raises(LeaseLostError) as exc_info:
                    async with obj.hold():
                        await obj.pull(5)
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert obj.records == orig_records
    assert obj.expires_at == initial_exp
    assert obj.release_result is None
    assert unwanted_release_attempts == 1
    if unwanted_release_outcome != "times-out":
        assert unwanted_rel_route.call_count == 1
    assert orig_rel_route.call_count == 0
    _assert_unwanted_release_notes(exc_info.value, unwanted_release_outcome)


async def _acquire_for_different_lease_pull(
    client: PachinkoClient,
    hold_router: respx2.MockRouter,
    *,
    kind: str,
    initial_exp: int,
) -> Batch | Lease:
    """Stub initial acquisition + different-lease continuation pull and return the live object."""
    pull_responses = [
        httpx2.Response(
            HTTPStatus.OK,
            json=_batch_json(
                lease_id=LEASE_V7_ALT,
                expires_at=_ms(BASE_WALL_S + 900.0),
                records=[_pulled_record_payload(RECORD_KEY_2, 2)],
            ),
        ),
    ]
    if kind == "batch":
        pull_responses.insert(
            0,
            httpx2.Response(HTTPStatus.OK, json=_batch_json(expires_at=initial_exp)),
        )
    else:
        hold_router.get(f"{BASE_URL}/consumers/{CONSUMER_ID}/lease").respond(
            HTTPStatus.OK,
            json=_lease_json(expires_at=initial_exp),
        )
    hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
        side_effect=pull_responses,
    )
    if kind == "batch":
        pulled = await client.acquire_lease(CONSUMER_ID, 1)
        assert isinstance(pulled, Batch)
        return pulled
    fetched = await client.get_lease(CONSUMER_ID)
    assert isinstance(fetched, Lease)
    return fetched


@pytest.mark.parametrize("kind", ["batch", "lease"])
@pytest.mark.parametrize("outcome", ["completes", "times-out"])
async def test_live_pull_different_lease_id_unwanted_release_runs_shielded_under_outer_cancel(
    hold_router: respx2.MockRouter,
    kind: str,
    outcome: str,
) -> None:
    """Outer cancel during unwanted-lease release still lets release finish or hit bound (A3)."""
    clock = _FakeHoldClock()
    probe = _GatedReleaseProbe(lease_id=LEASE_V7_ALT)
    unwanted_rel_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7_ALT}/release").mock(
        side_effect=probe.handle,
    )
    watchdog = _Watchdog()
    raised_lost: LeaseLostError | None = None
    after_checkpoint_ran = False
    outer_scope = anyio.CancelScope()

    async def _cancel_while_in_flight() -> None:
        await probe.started.wait()
        outer_scope.cancel()
        if outcome == "completes":
            for _ in range(FIVE_CALLS):
                await anyio.lowlevel.checkpoint()
            probe.unblock.set()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(
            tg,
            gates=(probe.started, probe.unblock),
            clock=clock,
            cancel_scopes=(outer_scope,),
        )
        try:
            async with PachinkoClient(BASE_URL) as client:
                release_to = TINY_TIMEOUT_S if outcome == "times-out" else 5.0
                configure_hold_timing(client, clock.timing(release_timeout=release_to))
                obj = await _acquire_for_different_lease_pull(
                    client,
                    hold_router,
                    kind=kind,
                    initial_exp=_ms(BASE_WALL_S + TTL_300_S),
                )
                tg.start_soon(_cancel_while_in_flight)
                with outer_scope:
                    try:
                        await obj.pull(5)
                    except LeaseLostError as err:
                        raised_lost = err
                    await anyio.lowlevel.checkpoint()
                    after_checkpoint_ran = True
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert outer_scope.cancelled_caught
    assert not after_checkpoint_ran
    assert raised_lost is not None
    if outcome == "completes":
        assert probe.completed
        assert not probe.cancelled
        assert unwanted_rel_route.call_count == 1
        _assert_unwanted_release_notes(raised_lost, "ok")
    else:
        assert not probe.completed
        assert probe.cancelled
        _assert_unwanted_release_notes(raised_lost, "times-out")


@dataclass(frozen=True, slots=True)
class _HeldDifferentLeaseRoutes:
    """Route handles for the CR1 two-live-objects different-lease pull test."""

    pull_route: respx2.Route
    first_release_route: respx2.Route
    second_renew_route: respx2.Route
    second_release_route: respx2.Route


async def _setup_two_live_objects_for_held_pull(
    client: PachinkoClient,
    hold_router: respx2.MockRouter,
    *,
    kind: str,
) -> tuple[Batch | Lease, Batch, _HeldDifferentLeaseRoutes]:
    """Acquire `LEASE_V7` and `LEASE_V7_ALT` and stub continuation `pull()` -> `LEASE_V7_ALT`."""
    initial_exp = _ms(BASE_WALL_S + TTL_300_S)
    second_renewed_exp = _ms(BASE_WALL_S + 450.0)
    pull_responses = [
        httpx2.Response(
            HTTPStatus.OK,
            json=_batch_json(
                lease_id=LEASE_V7_ALT,
                expires_at=initial_exp,
                records=[_pulled_record_payload(RECORD_KEY_2, 2)],
            ),
        ),
        httpx2.Response(
            HTTPStatus.OK,
            json=_batch_json(
                lease_id=LEASE_V7_ALT,
                expires_at=_ms(BASE_WALL_S + 400.0),
                records=[_pulled_record_payload("rec-3", 3)],
            ),
        ),
    ]
    if kind == "batch":
        pull_responses.insert(
            0,
            httpx2.Response(HTTPStatus.OK, json=_batch_json(expires_at=initial_exp)),
        )
    else:
        hold_router.get(f"{BASE_URL}/consumers/{CONSUMER_ID}/lease").respond(
            HTTPStatus.OK,
            json=_lease_json(expires_at=initial_exp),
        )
    pull_route = hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
        side_effect=pull_responses,
    )
    first_release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(lease_id=LEASE_V7),
    )
    second_renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7_ALT}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": second_renewed_exp},
    )
    second_release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7_ALT}/release").respond(
        HTTPStatus.OK,
        json=_release_json(lease_id=LEASE_V7_ALT),
    )
    if kind == "batch":
        first_raw = await client.acquire_lease(CONSUMER_ID, 1)
        assert isinstance(first_raw, Batch)
        first: Batch | Lease = first_raw
    else:
        fetched = await client.get_lease(CONSUMER_ID)
        assert isinstance(fetched, Lease)
        first = fetched
    second = await client.acquire_lease(CONSUMER_ID, 1)
    assert isinstance(second, Batch)
    routes = _HeldDifferentLeaseRoutes(
        pull_route=pull_route,
        first_release_route=first_release_route,
        second_renew_route=second_renew_route,
        second_release_route=second_release_route,
    )
    return first, second, routes


async def _assert_ended_live_object_rejects_actions(obj: Batch | Lease) -> None:
    """Verify an ended live object rejects `pull()`, `release()`, and `hold()` pre-wire."""
    with pytest.raises(InvalidArgumentError):
        await obj.pull(1)
    with pytest.raises(InvalidArgumentError):
        await obj.release()
    with pytest.raises(InvalidArgumentError):
        async with obj.hold():
            pytest.fail("ended object must not enter hold()")


async def _pull_first_expecting_lease_lost(
    first: Batch | Lease,
    clock_first: _FakeHoldClock,
    *,
    first_held: bool,
) -> LeaseLostError:
    """Call `first.pull(5)` (inside or outside `first.hold()`) and return `LeaseLostError`."""

    async def _run() -> None:
        if first_held:
            async with first.hold():
                await clock_first.wait_started(1)
                await first.pull(5)
        else:
            await first.pull(5)

    with pytest.raises(LeaseLostError) as exc_info:
        await _run()
    return exc_info.value


def _assert_held_by_client_pull_lost(err: LeaseLostError) -> None:
    """Assert `LeaseLostError` fields and skip-release note when this client holds the reply id."""
    assert err.lease_id == LeaseId(LEASE_V7)
    assert err.consumer_id == CONSUMER_ID
    assert isinstance(err.cause, LeaseNotActiveError)
    assert err.cause.status_code == HTTPStatus.CONFLICT
    assert err.cause.code == "lease_not_active"
    assert LEASE_V7_ALT in err.cause.message
    assert err.__cause__ is err.cause
    notes = getattr(err, "__notes__", [])
    assert len(notes) == 1
    assert LEASE_V7_ALT in notes[0]
    assert "not released" in notes[0]
    assert "this client holds it" in notes[0]


def _make_two_timing_factory(
    first_timing: HoldTiming,
    second_timing: HoldTiming,
) -> Callable[[], HoldTiming]:
    """Return `first_timing` on call 1 and `second_timing` thereafter."""
    timings = (first_timing, second_timing)
    calls = 0

    def _next() -> HoldTiming:
        nonlocal calls
        timing = timings[min(calls, len(timings) - 1)]
        calls += 1
        return timing

    return _next


async def _hold_until_allowed(
    obj: Batch,
    scope: anyio.CancelScope,
    entered: anyio.Event,
    allow_exit: anyio.Event,
    exited: anyio.Event,
) -> None:
    """Enter `obj.hold()`, signal `entered`, wait for `allow_exit`, and always signal `exited`."""
    with scope:
        try:
            async with obj.hold():
                entered.set()
                await allow_exit.wait()
        finally:
            exited.set()


@pytest.mark.parametrize("kind", ["batch", "lease"])
@pytest.mark.parametrize("first_held", [False, True])
async def test_live_pull_different_lease_id_skips_release_when_held_by_same_client(
    hold_router: respx2.MockRouter,
    kind: str,
    *,
    first_held: bool,
) -> None:
    """Different `lease_id` held on the same client skips release and notes why (CR1)."""
    clock_second, clock_first = _FakeHoldClock(), _FakeHoldClock()
    second_entered, allow_second_exit, second_exited = (
        anyio.Event(),
        anyio.Event(),
        anyio.Event(),
    )
    second_scope, main_scope = anyio.CancelScope(), anyio.CancelScope()
    watchdog = _Watchdog()
    raised_lost: LeaseLostError | None = None

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(
            client,
            _make_two_timing_factory(clock_second.timing(), clock_first.timing()),
        )
        first, second, routes = await _setup_two_live_objects_for_held_pull(
            client,
            hold_router,
            kind=kind,
        )
        orig_records, orig_exp = first.records, first.expires_at
        async with anyio.create_task_group() as tg:
            watchdog.spawn(
                tg,
                gates=(second_entered, allow_second_exit, second_exited),
                clock=clock_second,
                cancel_scopes=(second_scope, main_scope),
            )
            try:
                tg.start_soon(
                    _hold_until_allowed,
                    second,
                    second_scope,
                    second_entered,
                    allow_second_exit,
                    second_exited,
                )
                with main_scope:
                    await second_entered.wait()
                    await clock_second.wait_started(1)
                    assert get_held_lease_ids(client) == frozenset({LeaseId(LEASE_V7_ALT)})

                    raised_lost = await _pull_first_expecting_lease_lost(
                        first,
                        clock_first,
                        first_held=first_held,
                    )
                    assert routes.second_release_route.call_count == 0
                    assert routes.first_release_route.call_count == 0
                    assert get_held_lease_ids(client) == frozenset({LeaseId(LEASE_V7_ALT)})

                    await clock_second.step(1)
                    await clock_second.wait_started(2)
                    assert routes.second_renew_route.call_count == 1
                    assert second.expires_at == _ms(BASE_WALL_S + 450.0)
                    assert routes.second_release_route.call_count == 0

                    await _assert_ended_live_object_rejects_actions(first)
                    allow_second_exit.set()
                    await second_exited.wait()
            finally:
                watchdog.stop()
        assert get_held_lease_ids(client) == frozenset()

    assert not watchdog.fired
    assert raised_lost is not None
    _assert_held_by_client_pull_lost(raised_lost)
    assert error_view(raised_lost) == snapshot("""\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost (LeaseNotActiveError); see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| LeaseNotActiveError('409 lease_not_active: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab is
...|  no longer active (pull returned different lease 01960c90-7c4e-7b2a-9a1b-abcdef012345).')
cause| LeaseNotActiveError
""")
    assert first.records == orig_records
    assert first.expires_at == orig_exp
    assert first.release_result is None
    assert routes.first_release_route.call_count == 0
    assert routes.second_release_route.call_count == 1
    expected_pulls = THREE_CALLS if kind == "batch" else TWO_CALLS
    assert routes.pull_route.call_count == expected_pulls
    assert second.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(LEASE_V7_ALT),
    )


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_live_pull_no_pocket_marks_ended_and_raises_lease_lost_with_no_release(
    hold_router: respx2.MockRouter,
    kind: str,
) -> None:
    """`no_pocket` on `lease.pull()` marks ended, sends 0 releases, and raises `LeaseLostError`."""
    clock = _FakeHoldClock()
    initial_exp = _ms(BASE_WALL_S + TTL_300_S)
    pull_responses = [httpx2.Response(HTTPStatus.OK, json={"outcome": "no_pocket"})]
    if kind == "batch":
        pull_responses.insert(
            0,
            httpx2.Response(HTTPStatus.OK, json=_batch_json(expires_at=initial_exp)),
        )
    else:
        hold_router.get(f"{BASE_URL}/consumers/{CONSUMER_ID}/lease").respond(
            HTTPStatus.OK,
            json=_lease_json(expires_at=initial_exp),
        )
    hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
        side_effect=pull_responses,
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        if kind == "batch":
            raw = await client.acquire_lease(CONSUMER_ID, 1)
            assert isinstance(raw, Batch)
            obj: Batch | Lease = raw
        else:
            raw_lease = await client.get_lease(CONSUMER_ID)
            assert isinstance(raw_lease, Lease)
            obj = raw_lease

        orig_records = obj.records
        with pytest.raises(LeaseLostError) as exc_info:
            async with obj.hold():
                await obj.pull(5)

        # Confirmed end blocks subsequent pull/release/hold before hitting the wire.
        with pytest.raises(InvalidArgumentError):
            await obj.pull(1)
        with pytest.raises(InvalidArgumentError):
            async with obj.hold():
                pytest.fail("body must not run on ended lease")

    err = exc_info.value
    assert isinstance(err.cause, LeaseNotActiveError)
    assert err.cause.status_code == HTTPStatus.CONFLICT
    assert err.cause.code == "lease_not_active"
    assert err.__cause__ is err.cause
    assert obj.records == orig_records
    assert obj.expires_at == initial_exp
    assert obj.release_result is None
    assert release_route.call_count == 0


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_live_pull_on_released_or_ended_lease_raises_invalid_argument_before_wire(
    hold_router: respx2.MockRouter,
    kind: str,
) -> None:
    """`pull()` on a released or proven-ended object raises `InvalidArgumentError` pre-wire."""
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/ack").respond(
        HTTPStatus.CONFLICT,
        json=_refusal_json("lease_not_active", "ended"),
    )

    async with PachinkoClient(BASE_URL) as client:
        obj1 = await _acquire_live_object(
            client,
            hold_router,
            kind=kind,
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        await obj1.release()
        calls_before = len(hold_router.calls)
        with pytest.raises(InvalidArgumentError):
            await obj1.pull(5)
        assert len(hold_router.calls) == calls_before

        obj2 = await _acquire_live_object(
            client,
            hold_router,
            kind=kind,
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with pytest.raises(LeaseNotActiveError):
            await _ack_record(obj2)
        calls_before = len(hold_router.calls)
        with pytest.raises(InvalidArgumentError):
            await obj2.pull(5)
        assert len(hold_router.calls) == calls_before


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_live_pull_same_lease_mismatched_pocket_key_raises_protocol_error(
    hold_router: respx2.MockRouter,
    kind: str,
) -> None:
    """Same `lease_id` with a mismatched `pocket_key` fails closed with `ProtocolError`."""
    initial_exp = _ms(BASE_WALL_S + TTL_300_S)
    pull_responses = [
        httpx2.Response(
            HTTPStatus.OK,
            json=_batch_json(
                lease_id=LEASE_V7,
                pocket_key="wrong-pocket",
                expires_at=_ms(BASE_WALL_S + 600.0),
                records=[_pulled_record_payload(RECORD_KEY_2, 2)],
            ),
        ),
    ]
    if kind == "batch":
        pull_responses.insert(
            0,
            httpx2.Response(HTTPStatus.OK, json=_batch_json(expires_at=initial_exp)),
        )
    else:
        hold_router.get(f"{BASE_URL}/consumers/{CONSUMER_ID}/lease").respond(
            HTTPStatus.OK,
            json=_lease_json(expires_at=initial_exp),
        )
    hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
        side_effect=pull_responses,
    )

    async with PachinkoClient(BASE_URL) as client:
        if kind == "batch":
            raw = await client.acquire_lease(CONSUMER_ID, 1)
            assert isinstance(raw, Batch)
            obj: Batch | Lease = raw
        else:
            raw_lease = await client.get_lease(CONSUMER_ID)
            assert isinstance(raw_lease, Lease)
            obj = raw_lease

        orig_records = obj.records
        with pytest.raises(ProtocolError) as exc_info:
            await obj.pull(5)

    assert exc_info.value.status_code == HTTPStatus.OK
    assert "pocket_key" in str(exc_info.value)
    assert obj.records == orig_records
    assert obj.expires_at == initial_exp


async def test_hold_rejects_reentry_duplicate_lease_id_already_released_ended_unbound_and_closed(
    hold_router: respx2.MockRouter,
) -> None:
    """`hold()` raises nothing; `__aenter__` rejects unbound, closed, released, ended, dup."""
    clock = _FakeHoldClock()
    unbound = Batch(
        lease_id=LeaseId(LEASE_V7),
        consumer_id=CONSUMER_ID,
        pocket_key=POCKET_KEY,
        expires_at=_ms(BASE_WALL_S + TTL_300_S),
        records=(),
    )
    # Calling hold() itself raises nothing; error comes from __aenter__.
    unbound_cm = unbound.hold()
    with pytest.raises(InvalidArgumentError) as unbound_exc:
        async with unbound_cm:
            pytest.fail("unbound hold must fail in __aenter__")
    assert error_view(unbound_exc.value) == snapshot("""\
raised| InvalidArgumentError: Batch is not bound to a PachinkoClient; obtain one from
...|  PachinkoClient.acquire_lease() or PachinkoClient.get_lease().
cause| None
""")

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        second_obj_same_id = await _acquire_live_object(
            client,
            hold_router,
            kind="lease",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )

        async with batch.hold():
            # Re-entry on same object raises InvalidArgumentError.
            reentry_cm = batch.hold()
            with pytest.raises(InvalidArgumentError) as reentry_exc:
                async with reentry_cm:
                    pytest.fail("re-entry must fail")
            assert error_view(reentry_exc.value) == snapshot("""\
raised| InvalidArgumentError: Cannot re-enter hold() while this lease is already held.
cause| None
""")

            # Second object for same lease_id on same client raises InvalidArgumentError.
            dup_cm = second_obj_same_id.hold()
            with pytest.raises(InvalidArgumentError) as dup_exc:
                async with dup_cm:
                    pytest.fail("duplicate lease_id must fail")
            assert error_view(dup_exc.value) == snapshot("""\
raised| InvalidArgumentError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab is already held on
...|  this PachinkoClient.
cause| None
""")

        # After normal exit release, re-holding released batch raises InvalidArgumentError.
        released_cm = batch.hold()
        with pytest.raises(InvalidArgumentError) as released_exc:
            async with released_cm:
                pytest.fail("already released must fail")
        assert error_view(released_exc.value) == snapshot("""\
raised| InvalidArgumentError: Cannot enter hold() on a lease that has already been released.
cause| None
""")

    # After client exit, entering hold() on a live object raises ClientClosedError.
    closed_cm = second_obj_same_id.hold()
    with pytest.raises(ClientClosedError) as closed_exc:
        async with closed_cm:
            pytest.fail("closed client must fail")
    assert error_view(closed_exc.value) == snapshot("""\
raised| ClientClosedError: PachinkoClient must be entered as an async context manager and not
...|  closed.
cause| None
""")


# ---------------------------------------------------------------------------
# Criterion 10: Delegated live methods, explicit 409/403 inside hold(), check order, eq/repr
# ---------------------------------------------------------------------------


class _HostileEqObject:
    """Object whose `__eq__` explodes if membership is checked before `isinstance`."""

    def __eq__(self, _other: object) -> bool:
        msg = "__eq__ must not be called before isinstance check"
        raise AssertionError(msg)

    __hash__ = None  # type: ignore[assignment]


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_live_batch_and_lease_delegated_methods_and_expiry_updates(
    hold_router: respx2.MockRouter,
    kind: str,
) -> None:
    """`ack`/`nack`/`renew`/`release` delegate wire bodies, update `expires_at`, guard type."""
    exp0 = _ms(BASE_WALL_S + 100.0)
    exp1 = _ms(BASE_WALL_S + 120.0)
    exp2 = _ms(BASE_WALL_S + 110.0)  # stale lower expiry -> rising-only keeps exp1
    exp3 = _ms(BASE_WALL_S + 150.0)

    ack_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/ack").respond(
        HTTPStatus.OK,
        json={"expires_at": exp1},
    )
    nack_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/nack").respond(
        HTTPStatus.OK,
        json={"expires_at": exp2},
    )
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": exp3},
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(pocket="queued"),
    )

    async with PachinkoClient(BASE_URL) as client:
        if kind == "batch":
            hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").respond(
                HTTPStatus.OK,
                json=_batch_json(
                    expires_at=exp0,
                    records=[
                        _pulled_record_payload(RECORD_KEY_1, 1),
                        _pulled_record_payload(RECORD_KEY_2, 2),
                    ],
                ),
            )
            raw = await client.acquire_lease(CONSUMER_ID, 2)
            assert isinstance(raw, Batch)
            obj: Batch | Lease = raw
        else:
            hold_router.get(f"{BASE_URL}/consumers/{CONSUMER_ID}/lease").respond(
                HTTPStatus.OK,
                json=_lease_json(
                    expires_at=exp0,
                    records=[
                        _held_record_payload(RECORD_KEY_1, 1, "unsettled"),
                        _held_record_payload(RECORD_KEY_2, 2, "unsettled"),
                    ],
                ),
            )
            raw_lease = await client.get_lease(CONSUMER_ID)
            assert isinstance(raw_lease, Lease)
            obj = raw_lease

        # isinstance runs BEFORE membership: hostile __eq__ and wrong record type fail cleanly.
        with pytest.raises(InvalidArgumentError):
            await obj.ack(_HostileEqObject())  # type: ignore[arg-type]
        with pytest.raises(InvalidArgumentError):
            await obj.nack(_HostileEqObject())  # type: ignore[arg-type]
        if isinstance(obj, Batch):
            with pytest.raises(InvalidArgumentError):
                await obj.ack(PulledRecord(record_key="not-held", rank=1, payload=b"x"))
            ack_res = await obj.ack(obj.records[0])
        else:
            with pytest.raises(InvalidArgumentError):
                await obj.ack(
                    HeldRecord(
                        record_key="not-held",
                        rank=1,
                        payload=b"x",
                        mark=Mark.UNSETTLED,
                    ),
                )
            ack_res = await obj.ack(obj.records[0])
        assert ack_res == MarkResult(expires_at=exp1)
        assert obj.expires_at == exp1
        assert json.loads(ack_route.calls[0].request.content) == {
            "consumer_id": CONSUMER_ID,
            "record_key": RECORD_KEY_1,
        }

        nack_res = await _nack_record(obj, 1)
        assert nack_res == MarkResult(expires_at=exp2)
        assert obj.expires_at == exp1  # rising-only!
        assert json.loads(nack_route.calls[0].request.content) == {
            "consumer_id": CONSUMER_ID,
            "record_key": RECORD_KEY_2,
        }

        # Existing HeldRecord snapshots in Lease.records are NEVER mutated in place.
        if isinstance(obj, Lease):
            assert obj.records[0].mark is Mark.UNSETTLED
            assert obj.records[1].mark is Mark.UNSETTLED

        renew_res = await obj.renew()
        assert renew_res == RenewResult(expires_at=exp3)
        assert obj.expires_at == exp3
        assert renew_route.call_count == 1

        rel_res = await obj.release()
        assert rel_res == ReleaseResult(pocket=PocketFate.QUEUED, lease_id=LeaseId(LEASE_V7))
        assert obj.release_result == rel_res
        assert release_route.call_count == 1


async def _call_explicit_action(batch: Batch, action: str) -> None:
    """Invoke one explicit live method on `batch`."""
    if action == "ack":
        await batch.ack(batch.records[0])
    elif action == "nack":
        await batch.nack(batch.records[0])
    elif action == "renew":
        await batch.renew()
    elif action == "release":
        await batch.release()
    else:
        await batch.pull(1)


@pytest.mark.parametrize("action", ["ack", "nack", "renew", "release", "pull"])
@pytest.mark.parametrize(
    ("status_code", "refusal_code", "expected_cls"),
    [
        pytest.param(
            HTTPStatus.CONFLICT,
            "lease_not_active",
            LeaseNotActiveError,
            id="409-lease-not-active",
        ),
        pytest.param(
            HTTPStatus.FORBIDDEN,
            "lease_not_yours",
            LeaseNotYoursError,
            id="403-lease-not-yours",
        ),
    ],
)
async def test_explicit_live_actions_409_403_inside_hold_mark_ended_skip_exit_release_and_raise_refusal(  # noqa: E501 -- exact rework test-plan name
    hold_router: respx2.MockRouter,
    action: str,
    status_code: HTTPStatus,
    refusal_code: str,
    expected_cls: type[Exception],
) -> None:
    """Explicit 409/403 inside `hold()` marks ended, skips exit release, raises refusal."""
    clock = _FakeHoldClock()
    refusal_resp = httpx2.Response(status_code, json=_refusal_json(refusal_code, "ended"))
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/ack").respond(
        status_code,
        json=_refusal_json(refusal_code, "ended"),
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/nack").respond(
        status_code,
        json=_refusal_json(refusal_code, "ended"),
    )
    renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").respond(
        status_code,
        json=_refusal_json(refusal_code, "ended"),
    )
    release_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        status_code,
        json=_refusal_json(refusal_code, "ended"),
    )
    pull_responses: list[httpx2.Response] = [
        httpx2.Response(
            HTTPStatus.OK,
            json=_batch_json(expires_at=_ms(BASE_WALL_S + TTL_300_S)),
        ),
    ]
    if action == "pull":
        pull_responses.append(refusal_resp)
    hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
        side_effect=pull_responses,
    )

    async with PachinkoClient(BASE_URL) as client:
        configure_hold_timing(client, clock.timing())
        raw = await client.acquire_lease(CONSUMER_ID, 1)
        assert isinstance(raw, Batch)

        # Body catches the refusal and returns normally -> hold() exits normally, release skipped!
        with anyio.fail_after(WATCHDOG_BOUND_S):
            async with raw.hold():
                await clock.wait_started(1)
                with pytest.raises(expected_cls):
                    await _call_explicit_action(raw, action)
                # Advance virtual clock: background renewal stopped cleanly and never cancels body.
                clock.advance(500.0)
                await anyio.lowlevel.checkpoint()

        assert raw.release_result is None
        expected_rel_calls = 1 if action == "release" else 0
        expected_renew_calls = 1 if action == "renew" else 0
        assert release_route.call_count == expected_rel_calls
        assert renew_route.call_count == expected_renew_calls

        # Subsequent hold(), pull(), and release() are all blocked before wire.
        calls_before = len(hold_router.calls)
        with pytest.raises(InvalidArgumentError):
            async with raw.hold():
                pytest.fail("must not enter hold on ended batch")
        with pytest.raises(InvalidArgumentError):
            await raw.pull(1)
        with pytest.raises(InvalidArgumentError):
            await raw.release()
        assert len(hold_router.calls) == calls_before


async def test_live_methods_check_order_unbound_then_closed_then_args_and_state(
    hold_router: respx2.MockRouter,
) -> None:
    """Live methods check (1) unbound, (2) closed client, (3) arguments/state in order."""
    rec = PulledRecord(record_key=RECORD_KEY_1, rank=1, payload=b"x")
    unbound = Batch(
        lease_id=LeaseId(LEASE_V7),
        consumer_id=CONSUMER_ID,
        pocket_key=POCKET_KEY,
        expires_at=_ms(BASE_WALL_S + TTL_300_S),
        records=(rec,),
    )
    # 1. Unbound ALWAYS raises InvalidArgumentError first (even with bad args).
    with pytest.raises(InvalidArgumentError):
        await unbound.ack("bad")  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        await unbound.nack("bad")  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        await unbound.renew()
    with pytest.raises(InvalidArgumentError):
        await unbound.release()
    with pytest.raises(InvalidArgumentError):
        await unbound.pull(-1)
    with pytest.raises(InvalidArgumentError):
        async with unbound.hold():
            pytest.fail("unbound hold must fail")

    # 2. Bound object on closed client raises ClientClosedError before args or released state.
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    async with PachinkoClient(BASE_URL) as client:
        batch = await _acquire_live_object(
            client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        await batch.release()

    with pytest.raises(ClientClosedError):
        await batch.ack("bad")  # type: ignore[arg-type]
    with pytest.raises(ClientClosedError):
        await batch.nack("bad")  # type: ignore[arg-type]
    with pytest.raises(ClientClosedError):
        await batch.renew()
    with pytest.raises(ClientClosedError):
        await batch.release()
    with pytest.raises(ClientClosedError):
        await batch.pull(-1)
    with pytest.raises(ClientClosedError):
        async with batch.hold():
            pytest.fail("closed client must raise ClientClosedError before released state")

    # 3. Bound object on open client checks argument/state errors -> InvalidArgumentError.
    async with PachinkoClient(BASE_URL) as open_client:
        open_batch = await _acquire_live_object(
            open_client,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with pytest.raises(InvalidArgumentError):
            await open_batch.pull(-1)
        bool_limit: int = True
        with pytest.raises(InvalidArgumentError):
            await open_batch.pull(bool_limit)


async def test_live_batch_and_lease_equality_repr_before_and_after_live_updates(
    hold_router: respx2.MockRouter,
) -> None:
    """Equality and `repr` cover the 6 data fields before & after live updates; unhashable."""
    exp0 = _ms(BASE_WALL_S + 100.0)
    exp1 = _ms(BASE_WALL_S + 200.0)
    exp2 = _ms(BASE_WALL_S + 300.0)

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/ack").respond(
        HTTPStatus.OK,
        json={"expires_at": exp1},
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(pocket="idle"),
    )
    hold_router.post(f"{BASE_URL}/consumers/{CONSUMER_ID}/pull").mock(
        side_effect=[
            httpx2.Response(HTTPStatus.OK, json=_batch_json(expires_at=exp0)),
            httpx2.Response(
                HTTPStatus.OK,
                json=_batch_json(
                    expires_at=exp2,
                    records=[_pulled_record_payload(RECORD_KEY_2, 2)],
                ),
            ),
        ],
    )

    async with PachinkoClient(BASE_URL) as client:
        raw = await client.acquire_lease(CONSUMER_ID, 1)
        assert isinstance(raw, Batch)

        # Before updates: live Batch equals an unbound Batch with identical 6 fields.
        value_before = Batch(
            lease_id=LeaseId(LEASE_V7),
            consumer_id=CONSUMER_ID,
            pocket_key=POCKET_KEY,
            expires_at=exp0,
            records=(PulledRecord(record_key=RECORD_KEY_1, rank=1, payload=b"payload"),),
        )
        assert raw == value_before
        assert repr(raw) == repr(value_before)
        assert "_ops" not in repr(raw)
        assert "_live" not in repr(raw)
        assert Batch.__hash__ is None
        assert Lease.__hash__ is None

        # Batch and Lease are never equal even with identical empty records.
        empty_batch = Batch(
            lease_id=LeaseId(LEASE_V7),
            consumer_id=CONSUMER_ID,
            pocket_key=POCKET_KEY,
            expires_at=exp0,
            records=(),
        )
        empty_lease = Lease(
            lease_id=LeaseId(LEASE_V7),
            consumer_id=CONSUMER_ID,
            pocket_key=POCKET_KEY,
            expires_at=exp0,
            records=(),
        )
        assert empty_batch != empty_lease

        # After live ack(), pull(), and release(): equality & repr reflect the updated data fields.
        await raw.ack(raw.records[0])
        assert raw != value_before
        assert raw.expires_at == exp1

        await raw.pull(1)
        assert raw.expires_at == exp2
        assert len(raw.records) == TWO_CALLS

        rel = await raw.release()
        value_after = Batch(
            lease_id=LeaseId(LEASE_V7),
            consumer_id=CONSUMER_ID,
            pocket_key=POCKET_KEY,
            expires_at=exp2,
            records=(
                PulledRecord(record_key=RECORD_KEY_1, rank=1, payload=b"payload"),
                PulledRecord(record_key=RECORD_KEY_2, rank=2, payload=b"payload"),
            ),
            release_result=rel,
        )
        assert raw == value_after
        assert repr(raw) == repr(value_after)

        def _mutate(target: object, attr: str, val: object) -> None:
            setattr(target, attr, val)

        with pytest.raises(FrozenInstanceError):
            _mutate(raw, "expires_at", 0)
        with pytest.raises(FrozenInstanceError):
            _mutate(raw, "release_result", None)


# ---------------------------------------------------------------------------
# Criterion 11: Round 5 guarded cause class name, hostile causes, body notes, constructors
# ---------------------------------------------------------------------------


def _build_hostile_causes() -> list[tuple[str, Exception, str]]:
    """Build every probed hostile cause paired with its expected safe class name."""

    class _RaisingNameMeta(type):
        @property
        def __name__(cls) -> str:  # type: ignore[override]
            msg = "metaclass __name__ exploded"
            raise RuntimeError(msg)

    class _MetaNameBoomError(Exception, metaclass=_RaisingNameMeta):
        pass

    class _HostileStrName(str):
        __slots__ = ()

        def __str__(self) -> str:
            msg = "hostile __str__"
            raise ValueError(msg)

        def __format__(self, _spec: str) -> str:
            msg = "hostile __format__"
            raise ValueError(msg)

        def __repr__(self) -> str:
            msg = "hostile __repr__"
            raise ValueError(msg)

        def __len__(self) -> int:
            msg = "hostile __len__"
            raise ValueError(msg)

        def isidentifier(self) -> bool:
            msg = "hostile isidentifier"
            raise ValueError(msg)

    class _HostileStrClassNameError(Exception):
        pass

    _HostileStrClassNameError.__name__ = _HostileStrName("SafeLookingName")

    class _NewlineNameError(Exception):
        pass

    _NewlineNameError.__name__ = "Bad\nName"

    class _AnsiNameError(Exception):
        pass

    _AnsiNameError.__name__ = "\x1b[31mRedError\x1b[0m"

    class _HugeNameError(Exception):
        pass

    _HugeNameError.__name__ = "A" * HUGE_NAME_LEN

    class _BaseExcFormatError(Exception):
        def __format__(self, _spec: str) -> str:
            msg = "base exception format"
            raise _AbortBaseException(msg)

    return [
        ("huge-int-value-error", ValueError(HUGE_UNPRINTABLE_INT), "ValueError"),
        ("raising-metaclass-name", _MetaNameBoomError("boom"), "_MetaNameBoomError"),
        ("hostile-str-subclass-name", _HostileStrClassNameError("boom"), "SafeLookingName"),
        ("newline-in-name", _NewlineNameError("boom"), "<unnamed exception class>"),
        ("ansi-escape-in-name", _AnsiNameError("boom"), "<unnamed exception class>"),
        ("ten-million-char-name", _HugeNameError("boom"), "<unnamed exception class>"),
        ("base-exc-format", _BaseExcFormatError("boom"), "_BaseExcFormatError"),
    ]


def test_safe_cause_class_name_rejects_hostile_causes_for_both_error_types() -> None:
    """`_safe_cause_class_name` and both lease error types handle every hostile cause safely."""
    lease_id = LeaseId(LEASE_V7)
    for label, cause, expected_name in _build_hostile_causes():
        safe = _safe_cause_class_name(cause)
        assert type(safe) is str, label
        assert safe == expected_name, label

        lost = LeaseLostError(lease_id, CONSUMER_ID, cause)
        assert lost.cause is cause
        assert str(lost) == (
            f"Lease {LEASE_V7} for consumer {CONSUMER_ID!r} was lost ({expected_name}); "
            "see the cause attribute."
        ), label

        rel = LeaseReleaseError(lease_id, CONSUMER_ID, cause, timed_out=False)
        assert rel.cause is cause
        assert str(rel) == (
            f"Exit release for lease {LEASE_V7} (consumer {CONSUMER_ID!r}) "
            f"failed ({expected_name}); see the cause attribute."
        ), label


def test_safe_cause_class_name_rejects_hostile_str_subclass_and_fails_if_simplified_to_str() -> (
    None
):
    """A `str`-subclass `__name__` raising in str/format/isidentifier is safe (Mutation 4)."""

    class _ExplodingStr(str):
        __slots__ = ()

        def __str__(self) -> str:
            msg = "simplified str(name) must fail here"
            raise RuntimeError(msg)

        def __format__(self, _spec: str) -> str:
            msg = "simplified format must fail here"
            raise RuntimeError(msg)

        def isidentifier(self) -> bool:
            msg = "simplified name.isidentifier() must fail here"
            raise RuntimeError(msg)

    class _CustomCauseError(Exception):
        pass

    _CustomCauseError.__name__ = _ExplodingStr("ExplodingStrCause")
    cause = _CustomCauseError("secret")

    # Mutation 4 (replacing `str.__str__(...)` with `str(...)`) raises RuntimeError right here.
    safe_name = _safe_cause_class_name(cause)
    assert type(safe_name) is str
    assert safe_name == "ExplodingStrCause"

    lost = LeaseLostError(LeaseId(LEASE_V7), CONSUMER_ID, cause)
    assert "(ExplodingStrCause)" in str(lost)
    rel = LeaseReleaseError(LeaseId(LEASE_V7), CONSUMER_ID, cause, timed_out=False)
    assert "(ExplodingStrCause)" in str(rel)


@pytest.mark.parametrize("case_index", range(7))
async def test_hostile_cause_in_renew_and_exit_release_never_escapes_or_replaces_body_exc(
    hold_router: respx2.MockRouter,
    case_index: int,
) -> None:
    """Hostile causes in renew or release never escape into caller tg or replace `body_exc`."""
    _label, cause, expected_name = _build_hostile_causes()[case_index]
    clock = _FakeHoldClock()
    sibling_finished = False

    def _raise_hostile(_request: httpx2.Request) -> httpx2.Response:
        raise cause

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(side_effect=_raise_hostile)
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    body_gate = anyio.Event()

    # (a) Hostile cause in background renew -> plain LeaseLostError, sibling task keeps running.
    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate,), clock=clock)
        try:

            async def _sibling() -> None:
                nonlocal sibling_finished
                await clock.step(1)
                await anyio.lowlevel.checkpoint()
                sibling_finished = True

            tg.start_soon(_sibling)
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + TTL_300_S),
                )
                with pytest.raises(LeaseLostError) as lost_info:
                    async with batch.hold():
                        await body_gate.wait()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert sibling_finished
    assert lost_info.value.cause is cause
    assert f"({expected_name})" in str(lost_info.value)

    # (b) Hostile cause in exit release while body raises RuntimeError -> RuntimeError wins + note.
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").mock(side_effect=_raise_hostile)
    body_err = RuntimeError("caller body error")
    async with PachinkoClient(BASE_URL) as client2:
        configure_hold_timing(client2, _FakeHoldClock().timing())
        batch2 = await _acquire_live_object(
            client2,
            hold_router,
            kind="batch",
            expires_at=_ms(BASE_WALL_S + TTL_300_S),
        )
        with pytest.raises(RuntimeError, match="caller body error") as body_info:
            async with batch2.hold():
                raise body_err

    assert body_info.value is body_err
    notes = getattr(body_info.value, "__notes__", [])
    assert len(notes) == 1
    assert "LeaseReleaseError" in notes[0]
    assert f"({expected_name})" in notes[0]


@pytest.mark.parametrize(
    ("renew_mode", "expected_cause_name"),
    [
        pytest.param("409", "LeaseNotActiveError", id="lease-not-active"),
        pytest.param("timeout", "TransportTimeoutError", id="transport-timeout"),
    ],
)
async def test_body_exception_note_names_renew_cause_class_when_renewal_lost(
    hold_router: respx2.MockRouter,
    renew_mode: str,
    expected_cause_name: str,
) -> None:
    """When body raises and renewal is lost (row 7), `body_exc.__notes__` names the cause class."""
    clock = _FakeHoldClock(auto_advance=renew_mode == "timeout")
    stalled_gate = anyio.Event()

    async def _on_renew(_request: httpx2.Request) -> httpx2.Response:
        if renew_mode == "409":
            return httpx2.Response(
                HTTPStatus.CONFLICT,
                json=_refusal_json("lease_not_active", "expired"),
            )
        await stalled_gate.wait()
        return httpx2.Response(HTTPStatus.OK, json={"expires_at": _ms(BASE_WALL_S + 600.0)})

    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/renew").mock(side_effect=_on_renew)
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(),
    )
    watchdog = _Watchdog()
    body_gate = anyio.Event()
    body_err = ValueError("body failed during loss")

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, gates=(body_gate, stalled_gate), clock=clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(
                    client,
                    clock.timing(
                        renew_attempt_timeout=TINY_TIMEOUT_S if renew_mode == "timeout" else 10.0,
                    ),
                )
                initial_ttl = -1.0 if renew_mode == "timeout" else TTL_300_S
                batch = await _acquire_live_object(
                    client,
                    hold_router,
                    kind="batch",
                    expires_at=_ms(BASE_WALL_S + initial_ttl),
                )
                if renew_mode == "409":

                    async def _drive() -> None:
                        await clock.step(1)

                    tg.start_soon(_drive)

                async def _run_body_err_during_loss() -> None:
                    async with batch.hold():
                        try:
                            await body_gate.wait()
                        finally:
                            raise body_err

                with pytest.raises(ValueError, match="body failed during loss") as exc_info:
                    await _run_body_err_during_loss()
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert exc_info.value is body_err
    notes = getattr(exc_info.value, "__notes__", [])
    assert any("LeaseLostError" in note and f"({expected_cause_name})" in note for note in notes)


def test_error_constructors_enforce_invariants_and_snapshots() -> None:
    """`LeaseLostError` and `LeaseReleaseError` enforce spec invariants and format snapshots."""
    lid = LeaseId(LEASE_V7)
    with pytest.raises(InvalidArgumentError) as bad_lid:
        LeaseLostError(LEASE_V7, CONSUMER_ID, RuntimeError("x"))  # type: ignore[arg-type]
    assert error_view(bad_lid.value) == snapshot("""\
raised| InvalidArgumentError: lease_id must be a LeaseId instance.
cause| None
""")

    with pytest.raises(InvalidArgumentError):
        LeaseLostError(lid, "", RuntimeError("x"))
    with pytest.raises(InvalidArgumentError):
        LeaseLostError(lid, CONSUMER_ID, "not-an-exception")  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        LeaseLostError(lid, CONSUMER_ID, _AbortBaseException("x"))  # type: ignore[arg-type]

    with pytest.raises(InvalidArgumentError) as bad_timed_out_cause:
        LeaseReleaseError(lid, CONSUMER_ID, RuntimeError("x"), timed_out=True)
    assert error_view(bad_timed_out_cause.value) == snapshot("""\
raised| InvalidArgumentError: cause must be None when timed_out is True.
cause| None
""")

    with pytest.raises(InvalidArgumentError) as bad_non_timeout:
        LeaseReleaseError(lid, CONSUMER_ID, None, timed_out=False)
    assert error_view(bad_non_timeout.value) == snapshot("""\
raised| InvalidArgumentError: cause must be an Exception instance when timed_out is False.
cause| None
""")

    with pytest.raises(InvalidArgumentError):
        LeaseReleaseError(lid, CONSUMER_ID, None, timed_out=1)  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        LeaseReleaseError(LEASE_V7, CONSUMER_ID, None, timed_out=True)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Criterion 12: README target API example, CLI unchanged, docstrings
# ---------------------------------------------------------------------------


def _stub_readme_example_routes(
    hold_router: respx2.MockRouter,
    *,
    exp0: int,
    exp1: int,
    exp2: int,
    exp3: int,
) -> respx2.Route:
    """Register `respx2` stubs for both flows of the README target-API example."""
    hold_router.post(f"{BASE_URL}/consumers/c1/pull").mock(
        side_effect=[
            httpx2.Response(
                HTTPStatus.OK,
                json=_batch_json(
                    expires_at=exp0,
                    records=[_pulled_record_payload(RECORD_KEY_1, 1)],
                ),
            ),
            httpx2.Response(
                HTTPStatus.OK,
                json=_batch_json(
                    expires_at=exp2,
                    records=[_pulled_record_payload(RECORD_KEY_2, 2)],
                ),
            ),
        ],
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/ack").respond(
        HTTPStatus.OK,
        json={"expires_at": exp1},
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7}/release").respond(
        HTTPStatus.OK,
        json=_release_json(pocket="idle"),
    )
    hold_router.get(f"{BASE_URL}/consumers/c1/lease").respond(
        HTTPStatus.OK,
        json=_lease_json(
            lease_id=LEASE_V7_ALT,
            expires_at=_ms(BASE_WALL_S + 0.5),
        ),
    )
    alt_renew_route = hold_router.post(f"{BASE_URL}/leases/{LEASE_V7_ALT}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": exp3},
    )
    hold_router.post(f"{BASE_URL}/leases/{LEASE_V7_ALT}/release").respond(
        HTTPStatus.OK,
        json=_release_json(lease_id=LEASE_V7_ALT, pocket="queued"),
    )
    return alt_renew_route


async def test_readme_target_api_example_runs_against_respx2(
    hold_router: respx2.MockRouter,
) -> None:
    """The exact Target API / README snippet runs verbatim against `respx2` on both backends."""
    clock = _FakeHoldClock()
    flow2_clock = _FakeHoldClock()
    exp3 = _ms(BASE_WALL_S + 360.0)
    alt_renew_route = _stub_readme_example_routes(
        hold_router,
        exp0=_ms(BASE_WALL_S + TTL_300_S),
        exp1=_ms(BASE_WALL_S + 320.0),
        exp2=_ms(BASE_WALL_S + 340.0),
        exp3=exp3,
    )

    fate: ReleaseResult | None = None
    more: tuple[PulledRecord, ...] = ()
    recovered_fate: ReleaseResult | None = None
    recovered_lease: Lease | None = None
    watchdog = _Watchdog()

    async with anyio.create_task_group() as tg:
        watchdog.spawn(tg, clock=flow2_clock)
        try:
            async with PachinkoClient(BASE_URL) as client:
                configure_hold_timing(client, clock.timing())

                # Exact Target API flow 1: acquire_lease -> hold() -> ack -> pull(10).
                result = await client.acquire_lease("c1", limit=10)
                if isinstance(result, Batch):
                    try:
                        async with result.hold():
                            for record in result.records:
                                await result.ack(record)
                            more = await result.pull(10)
                    except LeaseLostError:
                        pytest.fail("unexpected LeaseLostError")
                    except LeaseReleaseError:
                        pytest.fail("unexpected LeaseReleaseError")
                    else:
                        fate = result.release_result

                # Exact Target API flow 2: get_lease -> hold() directly with no renew first.
                # Fresh clock ensures flow 2 genuinely waits for LEASE_V7_ALT's immediate renew.
                configure_hold_timing(client, flow2_clock.timing())
                lease = await client.get_lease("c1")
                if lease is not None:
                    async with lease.hold():
                        await flow2_clock.wait_started(1)
                    recovered_fate = lease.release_result
                    recovered_lease = lease
        finally:
            watchdog.stop()

    assert not watchdog.fired
    assert len(more) == 1
    assert fate == ReleaseResult(pocket=PocketFate.IDLE, lease_id=LeaseId(LEASE_V7))
    assert alt_renew_route.call_count == 1
    assert recovered_lease is not None
    assert recovered_lease.expires_at == exp3
    assert recovered_fate == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(LEASE_V7_ALT),
    )


def test_cli_pull_unchanged_and_no_hold_command() -> None:
    """CLI keeps `pull` command (calling `acquire_lease`) and adds no `hold` command."""
    runner = CliRunner()
    help_result = runner.invoke(cli_app, ["--help"])
    assert help_result.exit_code == 0
    assert "pull" in help_result.stdout
    assert "hold" not in help_result.stdout

    bad = runner.invoke(cli_app, ["hold"])
    assert bad.exit_code != 0


def test_hold_and_acquire_lease_docstrings_document_clock_skew_and_recovery() -> None:
    """Public docstrings document clock-skew limits, host suspend, and recovery guidance."""
    acquire_doc = inspect.getdoc(PachinkoClient.acquire_lease) or ""
    get_lease_doc = inspect.getdoc(PachinkoClient.get_lease) or ""
    batch_doc = inspect.getdoc(Batch) or ""
    lease_doc = inspect.getdoc(Lease) or ""
    hold_doc = inspect.getdoc(Batch.hold) or ""
    mark_doc = inspect.getdoc(MarkResult) or ""
    renew_doc = inspect.getdoc(RenewResult) or ""
    client_ack_doc = inspect.getdoc(PachinkoClient.ack) or ""
    client_nack_doc = inspect.getdoc(PachinkoClient.nack) or ""
    client_renew_doc = inspect.getdoc(PachinkoClient.renew) or ""

    for token in (
        "get_lease",
        "hold()",
        "ClientClosedError",
        "LeaseLostError",
        "LeaseReleaseError",
        "anchored monotonic",
        "host suspend",
        "limit=0",
        "T46",
    ):
        assert token in acquire_doc, f"missing {token!r} in acquire_lease docstring"
    assert "hold_lease" not in acquire_doc

    for name, raw_doc in (
        ("Batch", batch_doc),
        ("Lease", lease_doc),
        ("Batch.hold", hold_doc),
        ("PachinkoClient.acquire_lease", acquire_doc),
    ):
        normalized = " ".join(raw_doc.split())
        assert "more than one TTL ahead" in normalized, f"missing ahead limit in {name}"
        assert "more than one TTL behind" in normalized, f"missing behind limit in {name}"
        assert "zero retries" in normalized, f"missing zero-retries caveat in {name}"

    for name, raw_doc in (
        ("Batch", batch_doc),
        ("Lease", lease_doc),
        ("PachinkoClient.acquire_lease", acquire_doc),
        ("PachinkoClient.get_lease", get_lease_doc),
        ("PachinkoClient.ack", client_ack_doc),
        ("PachinkoClient.nack", client_nack_doc),
        ("PachinkoClient.renew", client_renew_doc),
        ("MarkResult", mark_doc),
        ("RenewResult", renew_doc),
    ):
        normalized = " ".join(raw_doc.split())
        assert "anchored monotonic" in normalized, f"missing anchored monotonic in {name}"
        assert "host suspend" in normalized, f"missing host suspend in {name}"
        assert "startup wall-clock error" in normalized, f"missing startup error in {name}"

    for name, raw_doc in (
        ("PachinkoClient.ack", client_ack_doc),
        ("PachinkoClient.nack", client_nack_doc),
        ("PachinkoClient.renew", client_renew_doc),
        ("MarkResult", mark_doc),
        ("RenewResult", renew_doc),
    ):
        normalized = " ".join(raw_doc.split())
        assert "as an exact timestamp" in normalized, f"missing exact-timestamp caveat in {name}"
        assert "documented skew limits" in normalized, f"missing skew-limits wording in {name}"
