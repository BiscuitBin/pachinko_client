# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Live `Batch` and `Lease` methods and `hold()`: cadence, retries, `pull()`, and precedence."""

import dataclasses
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field

import anyio
import anyio.lowlevel
import httpx2
import pytest
import respx2

from pachinko_client import (
    BadRequestError,
    Batch,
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
    TransportError,
    TransportTimeoutError,
)
from pachinko_client._lease import HoldTiming
from routes import BASE_URL, LEASE_ID, OTHER_LEASE_ID, REFUSALS

RELEASED = ReleaseResult(PocketFate.IDLE, LeaseId(LEASE_ID))
STATUS_OF = {code: status for code, status, *_ in REFUSALS}
HANG = "hang"
PULLED = PulledRecord("k", 7, b"\xff\x00")
HELD = HeldRecord("k", 7, b"\xff\x00", Mark.UNSETTLED)
RECORD_JSON = {"record_key": "k", "rank": 7, "payload": "/wA="}
Step = int | str | type[BaseException] | dict[str, object]
Live = Batch | Lease
Body = Callable[[Live], Awaitable[None]]
NOW = 1_000.0
EXPIRY_300S = 1_300_000


@pytest.fixture
def router() -> Iterator[respx2.MockRouter]:
    """Fake the service, allowing for requests that are never sent or never answered."""
    with respx2.mock(assert_all_called=False) as fake:
        yield fake


async def wait_to_be_cancelled() -> None:
    """Fail by name, instead of hanging the run, if no cancellation comes."""
    await anyio.sleep(5)
    pytest.fail("nothing cancelled this wait")


class FakeClock:
    """A wall clock whose `sleep` advances it and parks once `turns` wakes are spent."""

    def __init__(
        self,
        start: float = NOW,
        *,
        turns: int | None = 0,
        should_park: Callable[[int], bool] | None = None,
        on_wake: Callable[[int, float], None] | None = None,
        before_wake: Callable[[int], Awaitable[None]] | None = None,
    ) -> None:
        """Start at `start` seconds and wake until `turns` or `should_park` parks."""
        self.current = start
        self.turns = turns
        self.should_park = should_park
        self.on_wake = on_wake
        self.before_wake = before_wake
        self.delays: list[float] = []

    def now(self) -> float:
        """Return the current fake wall time in seconds."""
        return self.current

    async def sleep(self, delay: float) -> None:
        """Record `delay`, checkpoint, and advance `current` unless parked."""
        self.delays.append(delay)
        turn = len(self.delays)
        await anyio.lowlevel.checkpoint()
        park = (
            self.should_park(turn)
            if self.turns is None and self.should_park is not None
            else turn > (self.turns or 0)
        )
        if park:
            await wait_to_be_cancelled()
        if self.before_wake is not None:
            await self.before_wake(turn)
        self.current += delay
        if self.on_wake is not None:
            self.on_wake(turn, delay)


@dataclass
class Service:
    """Scripted replies for acquire_lease, get_lease, ack, nack, renew, release, and pull."""

    renews: list[Step]
    release: Step = 0
    pulls: list[Step] = field(default_factory=list)
    marks: list[Step] = field(default_factory=list)
    lease_id: str = LEASE_ID
    consumer_id: str = "c"
    pocket_key: str = "a/b"
    initial_expires_at: int = EXPIRY_300S
    clock_start: float = NOW

    def __post_init__(self) -> None:
        """Prepare recording state and default fake clock."""
        self.renews = list(self.renews)
        self.pulls = list(self.pulls)
        self.marks = list(self.marks)
        self.on_release: Callable[[], None] = lambda: None
        self.on_renew: Callable[[], None] = lambda: None
        self.renewing = anyio.Event()
        self.sent: list[tuple[str, str]] = []
        self.clock = FakeClock(
            self.clock_start,
            turns=None,
            should_park=lambda _turn: not self.renews,
        )

    def mount(self, router: respx2.MockRouter) -> "Service":
        """Attach this scripted service to `router`."""
        router.route().side_effect = self._answer
        return self

    async def _answer(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.raw_path.decode()
        await anyio.lowlevel.checkpoint()
        if request.method == "GET" and path.endswith("/lease"):
            self.sent.append(("get_lease", path))
            return httpx2.Response(
                200,
                json={
                    "lease_id": self.lease_id,
                    "pocket_key": self.pocket_key,
                    "expires_at": self.initial_expires_at,
                    "records": [{**RECORD_JSON, "mark": "unsettled"}],
                },
            )
        if path.endswith("/pull"):
            self.sent.append(("pull", path))
            if self.pulls:
                return await self._reply("pull", self.pulls.pop(0))
            return httpx2.Response(
                200,
                json={
                    "outcome": "batch",
                    "lease_id": self.lease_id,
                    "pocket_key": self.pocket_key,
                    "expires_at": self.initial_expires_at,
                    "records": [RECORD_JSON],
                },
            )
        action = path.rpartition("/")[2]
        assert action in {"ack", "nack", "renew", "release"}
        self.sent.append((action, path))
        if action in {"ack", "nack"}:
            step = self.marks.pop(0) if self.marks else self.initial_expires_at + 5_000
            return await self._reply(action, step)
        if action == "renew":
            self.renewing.set()
            self.on_renew()
            step = self.renews.pop(0)
            return await self._reply(action, step)
        self.on_release()
        return await self._reply("release", self.release, path_lease=path.split("/")[2])

    async def _reply(
        self, action: str, step: Step, *, path_lease: str | None = None
    ) -> httpx2.Response:
        await anyio.lowlevel.checkpoint()
        if step == HANG:
            await wait_to_be_cancelled()
        if isinstance(step, type):
            raise step(action)
        if isinstance(step, str):
            return httpx2.Response(STATUS_OF[step], json={"error": step, "message": "why"})
        if isinstance(step, dict):
            return httpx2.Response(200, json=step)
        if action == "release":
            return httpx2.Response(
                200, json={"pocket": "idle", "lease_id": path_lease or self.lease_id}
            )
        return httpx2.Response(200, json={"expires_at": step})

    def timing(
        self,
        *,
        attempt_timeout: float | None = None,
        release_timeout: float | None = None,
        use_real_sleep: bool = False,
        min_gap: float = 1.0,
    ) -> HoldTiming:
        """Build a private `HoldTiming` wired to `self.clock`."""
        # Use a short real timeout only when every call under that limit is scripted to hang.
        default_attempt = (
            10.0
            if HANG not in self.renews
            else (0.05 if all(step == HANG for step in self.renews) else 0.5)
        )
        return HoldTiming(
            now=self.clock.now,
            sleep=anyio.sleep if use_real_sleep else self.clock.sleep,
            min_gap=min_gap,
            attempt_timeout=default_attempt if attempt_timeout is None else attempt_timeout,
            release_timeout=(
                (0.05 if self.release == HANG else 5.0)
                if release_timeout is None
                else release_timeout
            ),
        )

    @property
    def actions(self) -> list[str]:
        """Return just the action names sent so far."""
        return [action for action, _ in self.sent]

    async def acquire(
        self,
        client: PachinkoClient,
        *,
        kind: str = "batch",
        timing: HoldTiming | None = None,
    ) -> Live:
        """Acquire a bound `Batch` or `Lease` and attach `timing`."""
        client._hold_timing = timing or self.timing()  # noqa: SLF001 -- private test seam.
        if kind == "lease":
            got = await client.get_lease(self.consumer_id)
            assert isinstance(got, Lease)
            return got
        got_pull = await client.acquire_lease(self.consumer_id, 10)
        assert isinstance(got_pull, Batch)
        return got_pull

    async def hold(
        self,
        body: Body,
        *,
        kind: str = "batch",
        timing: HoldTiming | None = None,
    ) -> tuple[BaseException | None, Live]:
        """Acquire, hold around `body`, and return what left the block with the live object."""
        handles: list[Live] = []
        error: BaseException | None = None
        async with PachinkoClient(BASE_URL) as client:
            live = await self.acquire(client, kind=kind, timing=timing)
            handles.append(live)
            try:
                async with live.hold() as held:
                    assert held is live
                    await body(held)
            except (Exception, SystemExit, KeyboardInterrupt) as exc:  # noqa: BLE001 -- test harness records what left hold().
                error = exc
            sent = len(self.sent)
            await anyio.wait_all_tasks_blocked()
            assert len(self.sent) == sent, "a renewal outlived the block"
        return error, handles[0]


async def stay(_held: Live) -> None:
    """Stay until cancelled."""
    await wait_to_be_cancelled()


async def do_nothing(_held: Live) -> None:
    """Return at once."""


async def settle(_held: Live) -> None:
    """Let every scripted renewal finish."""
    await anyio.wait_all_tasks_blocked()


def notes(error: BaseException | None) -> list[str]:
    """Return the class each note starts with."""
    return [note.partition(":")[0] for note in getattr(error, "__notes__", [])]


def _make_unbound(kind: str, *, release_result: ReleaseResult | None = None) -> Live:
    if kind == "batch":
        return Batch(LeaseId(LEASE_ID), "c", "a/b", EXPIRY_300S, (PULLED,), release_result)
    return Lease(LeaseId(LEASE_ID), "c", "a/b", EXPIRY_300S, (HELD,), release_result)


# --------------------------------------------------- live object semantics ---


@pytest.mark.parametrize("kind", ["batch", "lease"])
def test_live_object_fields_equality_repr_and_unhashable(kind: str) -> None:
    """Public fields are read-only, equality is exact-type over six fields, and unhashable."""
    obj = _make_unbound(kind)
    twin = _make_unbound(kind)
    other = _make_unbound("lease" if kind == "batch" else "batch")

    assert obj == twin
    assert obj != _make_unbound(kind, release_result=RELEASED)
    assert obj != other
    non_lease: object = "not a lease"
    assert obj != non_lease

    # Empty records: Batch and Lease still never compare equal.
    empty_batch: object = Batch(LeaseId(LEASE_ID), "c", "a/b", 10, ())
    empty_lease: object = Lease(LeaseId(LEASE_ID), "c", "a/b", 10, ())
    assert empty_batch != empty_lease

    class SubBatch(Batch):
        pass

    assert Batch(LeaseId(LEASE_ID), "c", "a/b", 10, ()) != SubBatch(
        LeaseId(LEASE_ID), "c", "a/b", 10, ()
    )

    with pytest.raises(TypeError):
        hash(obj)

    text = repr(obj)
    for token in ("lease_id=", "consumer_id=", "pocket_key=", "expires_at=", "records="):
        assert token in text
    assert "release_result=None" in text
    assert "_client" not in text
    assert "_link" not in text

    fields = ("lease_id", "consumer_id", "pocket_key", "expires_at", "records", "release_result")
    assert [f.name for f in dataclasses.fields(obj)] == list(fields)
    assert tuple(dataclasses.asdict(obj)) == fields
    for name in fields:
        with pytest.raises(AttributeError):
            setattr(obj, name, None)


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_bound_live_object_dataclass_fields_and_asdict_show_only_public_fields(
    kind: str, router: respx2.MockRouter
) -> None:
    """`dataclasses.fields` and `asdict` expose only the six public fields on bound objects."""
    service = Service([]).mount(router)
    expected = ("lease_id", "consumer_id", "pocket_key", "expires_at", "records", "release_result")

    async with PachinkoClient(BASE_URL) as client:
        live = await service.acquire(client, kind=kind)
        assert [f.name for f in dataclasses.fields(live)] == list(expected)
        as_dict = dataclasses.asdict(live)
        assert tuple(as_dict) == expected
        assert as_dict["lease_id"] == {"value": LEASE_ID}
        assert as_dict["consumer_id"] == "c"
        assert as_dict["pocket_key"] == "a/b"
        assert as_dict["expires_at"] == EXPIRY_300S
        assert as_dict["release_result"] is None


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_unbound_object_refuses_every_method_and_hold_call_is_lazy(
    kind: str, router: respx2.MockRouter
) -> None:
    """Unbound objects raise InvalidArgumentError on every method; hold() checks on entry."""
    obj = _make_unbound(kind)
    rec = obj.records[0]

    cm = obj.hold()  # Calling hold() raises nothing by itself.
    for call in (
        lambda: obj.ack(rec),  # type: ignore[arg-type]
        lambda: obj.nack(rec),  # type: ignore[arg-type]
        lambda: obj.pull(1),
        obj.renew,
        obj.release,
        cm.__aenter__,
    ):
        with pytest.raises(InvalidArgumentError):
            await call()

    assert router.calls.call_count == 0


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_check_order_closed_client_beats_bad_args_and_ended_state(
    kind: str, router: respx2.MockRouter
) -> None:
    """Checks run in order: bound -> open client -> arguments and lease state."""
    service = Service([]).mount(router)
    async with PachinkoClient(BASE_URL) as client:
        live = await service.acquire(client, kind=kind)
        await live.release()

    # Client is closed and lease is ended; ClientClosedError must win over bad args or ended state.
    for call in (
        lambda: live.ack("bad"),  # type: ignore[arg-type]
        lambda: live.nack("bad"),  # type: ignore[arg-type]
        lambda: live.pull(-1),
        live.renew,
        live.release,
        lambda: live.hold().__aenter__(),
    ):
        with pytest.raises(ClientClosedError):
            await call()


# -------------------------------------------- live ack/nack/renew/release ---


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_live_ack_nack_renew_release_and_monotonic_expiry(
    kind: str, router: respx2.MockRouter
) -> None:
    """`expires_at` only rises; `HeldRecord.mark` stays as read; bad records are refused."""
    service = Service(
        renews=[EXPIRY_300S + 20_000, EXPIRY_300S + 1_000],
        marks=[EXPIRY_300S + 10_000, EXPIRY_300S + 5_000],
    ).mount(router)

    async with PachinkoClient(BASE_URL) as client:
        live = await service.acquire(client, kind=kind)
        rec = live.records[0]

        with pytest.raises(InvalidArgumentError):
            await live.ack(PulledRecord("other", 7, b""))  # type: ignore[arg-type]
        with pytest.raises(InvalidArgumentError):
            await live.nack(HELD if kind == "batch" else PULLED)  # type: ignore[arg-type]
        with pytest.raises(InvalidArgumentError):
            await live.ack("k")  # type: ignore[arg-type]

        assert await live.ack(rec) == MarkResult(EXPIRY_300S + 10_000)  # type: ignore[arg-type]
        assert live.expires_at == EXPIRY_300S + 10_000
        # Lower reply does not move expires_at backward.
        assert await live.nack(rec) == MarkResult(EXPIRY_300S + 5_000)  # type: ignore[arg-type]
        assert live.expires_at == EXPIRY_300S + 10_000
        if isinstance(live, Lease):
            assert live.records[0].mark is Mark.UNSETTLED

        assert await live.renew() == RenewResult(EXPIRY_300S + 20_000)
        assert live.expires_at == EXPIRY_300S + 20_000
        assert await live.renew() == RenewResult(EXPIRY_300S + 1_000)
        assert live.expires_at == EXPIRY_300S + 20_000

        released = await live.release()
        assert released == RELEASED
        assert live.release_result == RELEASED

        # Over after release: hold, pull, release raise InvalidArgumentError; ack/nack/renew ask.
        for blocked in (
            lambda: live.hold().__aenter__(),
            lambda: live.pull(1),
            live.release,
        ):
            with pytest.raises(InvalidArgumentError):
                await blocked()

        service.marks.append("lease_not_active")
        with pytest.raises(LeaseNotActiveError):
            await live.ack(rec)  # type: ignore[arg-type]
        service.renews.append("lease_not_active")
        with pytest.raises(LeaseNotActiveError):
            await live.renew()


@pytest.mark.parametrize("code", ["lease_not_active", "lease_not_yours"])
@pytest.mark.parametrize("action", ["ack", "nack", "renew", "release", "pull"])
async def test_ended_refusal_on_any_live_method_marks_lease_over(
    code: str, action: str, router: respx2.MockRouter
) -> None:
    """Any live request seeing lease_not_active or lease_not_yours marks the lease over."""
    service = Service(
        renews=[code] if action == "renew" else [],
        release=code if action == "release" else 0,
        marks=[code] if action in {"ack", "nack"} else [],
    ).mount(router)
    expected_exc = LeaseNotActiveError if code == "lease_not_active" else LeaseNotYoursError

    async with PachinkoClient(BASE_URL) as client:
        live = await service.acquire(client)
        assert isinstance(live, Batch)
        if action == "pull":
            service.pulls = [code]
        calls: dict[str, Callable[[], Awaitable[object]]] = {
            "ack": lambda: live.ack(live.records[0]),
            "nack": lambda: live.nack(live.records[0]),
            "renew": live.renew,
            "release": live.release,
            "pull": lambda: live.pull(1),
        }
        with pytest.raises(expected_exc):
            await calls[action]()

        assert live.release_result is None
        with pytest.raises(InvalidArgumentError):
            await live.hold().__aenter__()
        with pytest.raises(InvalidArgumentError):
            await live.pull(1)
        with pytest.raises(InvalidArgumentError):
            await live.release()


async def test_lock_serialises_control_calls_and_not_ack(router: respx2.MockRouter) -> None:
    """`ack` runs while `release` holds the lock; a waiting `pull` re-checks ended state."""
    release_started = anyio.Event()
    finish_release = anyio.Event()
    ack_finished = False
    pull_error: Exception | None = None

    async def answer(request: httpx2.Request) -> httpx2.Response:
        path = request.url.raw_path.decode()
        await anyio.lowlevel.checkpoint()
        if path.endswith("/pull"):
            return httpx2.Response(
                200,
                json={
                    "outcome": "batch",
                    "lease_id": LEASE_ID,
                    "pocket_key": "a/b",
                    "expires_at": EXPIRY_300S,
                    "records": [RECORD_JSON],
                },
            )
        if path.endswith("/release"):
            release_started.set()
            await finish_release.wait()
            return httpx2.Response(200, json={"pocket": "idle", "lease_id": LEASE_ID})
        if path.endswith("/ack"):
            return httpx2.Response(200, json={"expires_at": EXPIRY_300S + 1})
        pytest.fail(f"unexpected request {path}")

    router.route().side_effect = answer

    async with PachinkoClient(BASE_URL) as client:
        batch = await client.acquire_lease("c", 10)
        assert isinstance(batch, Batch)

        async def do_release() -> None:
            await batch.release()

        async def do_pull() -> None:
            nonlocal pull_error
            await release_started.wait()
            try:
                await batch.pull(1)
            except InvalidArgumentError as exc:
                pull_error = exc

        async def do_ack() -> None:
            nonlocal ack_finished
            await release_started.wait()
            await batch.ack(batch.records[0])
            ack_finished = True
            finish_release.set()

        async with anyio.create_task_group() as tg:
            tg.start_soon(do_release)
            tg.start_soon(do_pull)
            tg.start_soon(do_ack)

    assert ack_finished
    assert isinstance(pull_error, InvalidArgumentError)


# ------------------------------------------------------- live pull() table ---


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_live_pull_same_lease_appends_records_and_updates_expiry(
    kind: str, router: respx2.MockRouter
) -> None:
    """Same lease and same pocket appends records (UNSETTLED on Lease) and rises expires_at."""
    second = {"record_key": "k2", "rank": 9, "payload": "YQ=="}
    pulls: list[Step] = [
        {
            "outcome": "batch",
            "lease_id": LEASE_ID,
            "pocket_key": "a/b",
            "expires_at": EXPIRY_300S + 50_000,
            "records": [second],
        },
        {
            "outcome": "batch",
            "lease_id": LEASE_ID,
            "pocket_key": "a/b",
            "expires_at": EXPIRY_300S + 10_000,
            "records": [],
        },
    ]
    service = Service([], pulls=pulls if kind == "lease" else []).mount(router)
    if kind == "batch":
        # First pull is acquire_lease; prepend its reply.
        service.pulls = [
            {
                "outcome": "batch",
                "lease_id": LEASE_ID,
                "pocket_key": "a/b",
                "expires_at": EXPIRY_300S,
                "records": [RECORD_JSON],
            },
            *pulls,
        ]

    async with PachinkoClient(BASE_URL) as client:
        live = await service.acquire(client, kind=kind)
        added = await live.pull(5)
        expected_added = (
            (PulledRecord("k2", 9, b"a"),)
            if kind == "batch"
            else (HeldRecord("k2", 9, b"a", Mark.UNSETTLED),)
        )
        assert added == expected_added
        assert live.records == (live.records[0], *expected_added)
        assert live.expires_at == EXPIRY_300S + 50_000
        # Newly pulled record can be acked.
        await live.ack(added[0])  # type: ignore[arg-type]
        # limit=0 returns empty tuple and lower expiry does not shrink expires_at.
        assert await live.pull(0) == ()
        assert live.expires_at == EXPIRY_300S + 50_000


async def test_live_pull_same_lease_different_pocket_raises_protocol_error(
    router: respx2.MockRouter,
) -> None:
    """Same lease_id with another pocket_key is a ProtocolError and does not end the lease."""
    service = Service([]).mount(router)
    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client)
        service.pulls = [
            {
                "outcome": "batch",
                "lease_id": LEASE_ID,
                "pocket_key": "other-pocket",
                "expires_at": EXPIRY_300S + 10_000,
                "records": [],
            }
        ]
        with pytest.raises(ProtocolError) as caught:
            await batch.pull(1)
        assert caught.value.status_code == 200  # noqa: PLR2004 -- HTTP 200 malformed reply.
        assert batch.expires_at == EXPIRY_300S
        assert len(batch.records) == 1
        # Lease was not marked ended: release still works.
        assert await batch.release() == RELEASED


@pytest.mark.parametrize("outcome", ["no_pocket", "nothing_claimed"])
async def test_live_pull_no_pocket_or_nothing_claimed_loses_lease_without_release(
    outcome: str, router: respx2.MockRouter
) -> None:
    """`NoPocket` and `NothingClaimed` prove the lease ended and send no release."""
    service = Service([]).mount(router)
    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client)
        service.pulls = [{"outcome": outcome}]
        with pytest.raises(LeaseLostError) as caught:
            await batch.pull(0 if outcome == "nothing_claimed" else 1)

        err = caught.value
        assert isinstance(err.cause, LeaseNotActiveError)
        assert err.__cause__ is err.cause
        assert outcome.replace("_", " ") in err.cause.message or outcome in err.cause.message
        assert notes(err) == []
        assert service.actions == ["pull", "pull"]
        with pytest.raises(InvalidArgumentError):
            await batch.pull(1)


@pytest.mark.parametrize("limit", [10, 0])
@pytest.mark.parametrize(
    ("release_step", "expected_notes"),
    [(0, []), ("not_ready", ["LeaseReleaseError"]), (HANG, ["LeaseReleaseError"])],
    ids=["released", "release-failed", "release-timed-out"],
)
async def test_live_pull_other_lease_releases_it_shielded_and_raises_lease_lost(
    limit: int, release_step: Step, expected_notes: list[str], router: respx2.MockRouter
) -> None:
    """Pull returning another lease releases the unwanted lease shielded within 5 s."""
    service = Service([], release=release_step).mount(router)
    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client)
        service.pulls = [
            {
                "outcome": "batch",
                "lease_id": OTHER_LEASE_ID,
                "pocket_key": "other",
                "expires_at": EXPIRY_300S + 99,
                "records": [],
            }
        ]
        with anyio.CancelScope() as outer:
            if release_step == 0:
                service.on_release = outer.cancel
            with pytest.raises(LeaseLostError) as caught:
                await batch.pull(limit)

        err = caught.value
        assert isinstance(err.cause, LeaseNotActiveError)
        assert err.__cause__ is err.cause
        assert OTHER_LEASE_ID in err.cause.message
        assert notes(err) == expected_notes
        assert service.sent[-1] == ("release", f"/leases/{OTHER_LEASE_ID}/release")
        assert batch.expires_at == EXPIRY_300S
        with pytest.raises(InvalidArgumentError):
            await batch.release()


async def test_live_pull_does_not_release_other_lease_held_on_same_client(
    router: respx2.MockRouter,
) -> None:
    """A lease another task holds on this client is never released by `pull()` (break check)."""
    service = Service([]).mount(router)
    other_ready = anyio.Event()
    done = anyio.Event()

    async with PachinkoClient(BASE_URL) as client:
        client._hold_timing = service.timing()  # noqa: SLF001 -- private test seam.
        first = await client.acquire_lease("c", 10)
        assert isinstance(first, Batch)
        service.pulls = [
            {
                "outcome": "batch",
                "lease_id": OTHER_LEASE_ID,
                "pocket_key": "other",
                "expires_at": EXPIRY_300S,
                "records": [],
            },
            {
                "outcome": "batch",
                "lease_id": OTHER_LEASE_ID,
                "pocket_key": "other",
                "expires_at": EXPIRY_300S,
                "records": [],
            },
        ]
        second = await client.acquire_lease("c", 10)
        assert isinstance(second, Batch)
        assert second.lease_id == LeaseId(OTHER_LEASE_ID)

        async def hold_second() -> None:
            async with second.hold():
                other_ready.set()
                await done.wait()

        async def pull_first() -> None:
            await other_ready.wait()
            try:
                with pytest.raises(LeaseLostError) as caught:
                    await first.pull(1)
                assert isinstance(caught.value.cause, LeaseNotActiveError)
                assert any(OTHER_LEASE_ID in note for note in caught.value.__notes__)
                assert all(action != "release" for action in service.actions)
            finally:
                done.set()

        async with anyio.create_task_group() as tg:
            tg.start_soon(hold_second)
            tg.start_soon(pull_first)

    # Only second's normal exit release ever ran.
    assert [p for a, p in service.sent if a == "release"] == [f"/leases/{OTHER_LEASE_ID}/release"]


async def test_live_pull_propagates_request_failures_and_checks_limit(
    router: respx2.MockRouter,
) -> None:
    """`pull()` maps 408 to `PullTimeoutError` and validates `limit` before sending."""
    service = Service([]).mount(router)
    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client)
        for bad_limit in (-1, True, 1.0, 10**5000):
            with pytest.raises(InvalidArgumentError):
                await batch.pull(bad_limit)  # type: ignore[arg-type]

        service.pulls = ["request_timeout", "bad_request"]
        with pytest.raises(PullTimeoutError) as caught:
            await batch.pull(1)
        assert caught.value.consumer_id == "c"
        with pytest.raises(BadRequestError):
            await batch.pull(1)


# ---------------------------------------------- hold() cadence and retries ---


@pytest.mark.parametrize("kind", ["batch", "lease"])
async def test_hold_renews_at_half_time_then_releases(
    kind: str, router: respx2.MockRouter
) -> None:
    """Half-remaining cadence with 30 s sleep steps: 300 s -> 150 s wait, then 150 s wait."""
    # Start now=1000.0, initial expires_at=1_300_000 (300 s left -> 5x30 s = 150 s).
    # Renew 1 at now=1150.0 replies 1_450_000 (300 s left -> 5x30 s = 150 s).
    # Renew 2 at now=1300.0 replies 1_600_000 (300 s left -> next 30 s step parks).
    renew_times: list[float] = []
    service = Service(renews=[1_450_000, 1_600_000]).mount(router)
    service.on_renew = lambda: renew_times.append(service.clock.now())

    error, held = await service.hold(settle, kind=kind)

    assert error is None
    assert renew_times == [1_150.0, 1_300.0]
    assert service.clock.delays == [30.0] * 11
    assert service.actions[1:] == ["renew", "renew", "release"]
    assert held.expires_at == 1_600_000  # noqa: PLR2004 -- last renewal's reply.
    assert held.release_result == RELEASED


async def test_hold_renews_at_once_when_one_second_or_less_left_and_enforces_floor(
    router: respx2.MockRouter,
) -> None:
    """<= 1 s left renews immediately on entry, then waits at least 1 s after each attempt."""
    # Start now=1000.0, initial expires_at=1_001_000 (1.0 s left -> immediate renew).
    # Renew 1 at t=1000.0 returns 1_001_500 (1.5 s left, half=0.75 -> floored to 1.0 s).
    # Renew 2 at t=1001.0 returns 1_000_500 (behind clock -> floored to 1.0 s).
    # Renew 3 at t=1002.0 returns 1_006_000 (4.0 s left -> half=2.0 s, parked).
    service = Service(
        renews=[1_001_500, 1_000_500, 1_006_000],
        initial_expires_at=1_001_000,
    ).mount(router)
    service.clock.turns = 2  # Two sleeps between 3 renews; 3rd sleep parks.

    error, held = await service.hold(settle, kind="lease")

    assert error is None
    assert service.clock.delays == [1.0, 1.0, 2.0]
    assert service.actions == ["get_lease", "renew", "renew", "renew", "release"]
    assert held.expires_at == 1_006_000  # noqa: PLR2004 -- highest renewal reply.


async def test_hold_first_wait_under_one_second_then_floored_after_attempt(
    router: respx2.MockRouter,
) -> None:
    """Before any attempt 1.6 s left waits 0.8 s; after an attempt 1.6 s waits 1.0 s."""
    service = Service(
        renews=[1_002_400, 1_003_400],
        initial_expires_at=1_001_600,
    ).mount(router)
    service.clock.turns = 2

    error, _ = await service.hold(settle)

    assert error is None
    assert service.clock.delays == [pytest.approx(0.8), 1.0, 1.0]
    assert service.actions == ["pull", "renew", "renew", "release"]


async def test_hold_rewaits_when_expires_at_moves_during_wait(
    router: respx2.MockRouter,
) -> None:
    """When `expires_at` rises during a wait, no renew fires and it waits again (break check)."""
    # Initial: now=1000.0, expires_at=1_010_000 (10 s -> wait 5.0 s -> now=1005.0).
    # Body acks during sleep 1, moving expires_at to 1_020_000 (at now=1005.0, 15 s left -> 7.5 s).
    # Wait 7.5 s -> now=1012.5 -> no change -> renew replies 1_032_500 (20 s -> 10.0 s, parked).
    slept, acked = anyio.Event(), anyio.Event()

    async def wait_for_ack(turn: int) -> None:
        if turn == 1:
            slept.set()
            await acked.wait()

    service = Service(
        renews=[1_032_500],
        marks=[1_020_000],
        initial_expires_at=1_010_000,
    ).mount(router)
    service.clock.turns = 2
    service.clock.before_wake = wait_for_ack

    async def body(held: Live) -> None:
        assert isinstance(held, Batch)
        await slept.wait()
        await held.ack(held.records[0])
        acked.set()
        await settle(held)

    error, held = await service.hold(body)

    assert error is None
    assert service.clock.delays == [5.0, 7.5, 10.0]
    assert service.actions == ["pull", "ack", "renew", "release"]
    assert held.expires_at == 1_032_500  # noqa: PLR2004 -- single renew after re-wait.


async def test_hold_backoff_doubles_caps_at_16s_and_stops_at_expiry(
    router: respx2.MockRouter,
) -> None:
    """Retries follow 1, 2, 4, 8, 16, 16 s while next attempt starts before `expires_at`."""
    # now=1000.0, expires_at=1_100_000 (100 s -> wait 50.0 -> now=1050.0, 50 s left).
    # Attempts at 1050 (+1->1051), 1051 (+2->1053), 1053 (+4->1057), 1057 (+8->1065),
    # 1065 (+16->1081), 1081 (+16->1097); at 1097 next +16=1113 >= 1100 -> stop! (7 attempts)
    service = Service(
        renews=[
            httpx2.ConnectError,
            "request_timeout",
            httpx2.ConnectError,
            "request_timeout",
            httpx2.ConnectError,
            "request_timeout",
            httpx2.ConnectError,
        ],
        initial_expires_at=1_100_000,
    ).mount(router)
    service.clock.turns = 20

    error, held = await service.hold(stay)

    assert type(error) is LeaseLostError
    assert type(error.cause) is TransportError
    assert error.__cause__ is error.cause
    assert service.clock.delays == [30.0, 20.0, 1.0, 2.0, 4.0, 8.0, 16.0, 16.0]
    assert service.actions == ["pull"] + ["renew"] * 7 + ["release"]
    assert held.release_result == RELEASED


async def test_hold_retry_stops_when_next_delay_hits_expiry_and_resets_on_success(
    router: respx2.MockRouter,
) -> None:
    """A successful retry resets backoff to 1 s on the next cycle; exact expiry stops retries."""
    # Cycle 1: now=1000, exp=1_010_000 -> wait 5.0 -> t=1005 -> fail(+1->1006), fail(+2->1008),
    # succeed -> exp=1_018_000 (10 s left -> wait 5.0 -> t=1013, 5 s left).
    # Cycle 2: t=1013 -> fail(+1->1014), fail(+2->1016), fail(next +4=1020 >= 1018 -> stop!).
    service = Service(
        renews=[
            httpx2.ConnectError,
            "request_timeout",
            1_018_000,
            httpx2.ConnectError,
            "request_timeout",
            httpx2.ConnectError,
        ],
        initial_expires_at=1_010_000,
    ).mount(router)
    service.clock.turns = 20

    error, _ = await service.hold(stay)

    assert type(error) is LeaseLostError
    assert type(error.cause) is TransportError
    assert service.clock.delays == [5.0, 1.0, 2.0, 5.0, 1.0, 2.0]


async def test_hold_past_expiry_makes_first_attempt_with_no_retries(
    router: respx2.MockRouter,
) -> None:
    """Behind the service clock, the first attempt runs once with full timeout and no retries."""
    service = Service(renews=[httpx2.ConnectError], initial_expires_at=990_000).mount(router)
    service.clock.turns = 5

    error, _ = await service.hold(stay)

    assert type(error) is LeaseLostError
    assert type(error.cause) is TransportError
    assert service.clock.delays == []
    assert service.actions == ["pull", "renew", "release"]


async def test_hold_retry_attempt_timeout_is_capped_by_time_left_and_excludes_lock_wait(
    router: respx2.MockRouter,
) -> None:
    """Retry timeout is `min(attempt_timeout, time_left)` and excludes lock wait."""
    # now=1000.0, initial_expires_at=1_002_060 -> wait 1.03 s -> t=1001.03, left=1.03 s.
    # Attempt 0 fails immediately under the 10 s limit -> sleeps 1.0 -> t=1002.03, left=0.03 s.
    # Retry attempt 1 is scripted to hang and times out in 0.03 s (not attempt_timeout=10.0 s);
    # exit release uses the production 5 s limit.
    service = Service(
        renews=[httpx2.ConnectError, HANG],
        initial_expires_at=1_002_060,
    ).mount(router)
    service.clock.turns = 5
    timing = service.timing(attempt_timeout=10.0)

    with anyio.fail_after(3.0):
        error, held = await service.hold(stay, timing=timing)

    assert type(error) is LeaseLostError
    assert type(error.cause) is TransportTimeoutError
    assert error.cause.__cause__ is None
    assert held.release_result == RELEASED


async def test_hold_lock_wait_does_not_eat_attempt_timeout(router: respx2.MockRouter) -> None:
    """Waiting for the per-object lock does not count against `attempt_timeout`."""
    pull_started = anyio.Event()
    finish_pull = anyio.Event()
    renew_done = anyio.Event()
    calls = 0

    async def answer(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        path = request.url.raw_path.decode()
        await anyio.lowlevel.checkpoint()
        if path.endswith("/pull"):
            calls += 1
            if calls == 1:
                return httpx2.Response(
                    200,
                    json={
                        "outcome": "batch",
                        "lease_id": LEASE_ID,
                        "pocket_key": "a/b",
                        "expires_at": 1_000_500,
                        "records": [RECORD_JSON],
                    },
                )
            pull_started.set()
            await finish_pull.wait()
            return httpx2.Response(
                200,
                json={
                    "outcome": "batch",
                    "lease_id": LEASE_ID,
                    "pocket_key": "a/b",
                    "expires_at": 1_000_500,
                    "records": [],
                },
            )
        if path.endswith("/renew"):
            renew_done.set()
            return httpx2.Response(200, json={"expires_at": 1_300_000})
        return httpx2.Response(200, json={"pocket": "idle", "lease_id": LEASE_ID})

    router.route().side_effect = answer
    clock = FakeClock(NOW, turns=0)

    async with PachinkoClient(BASE_URL) as client:
        # Both a lock wait longer than attempt_timeout and a succeeding renew share this limit.
        client._hold_timing = HoldTiming(  # noqa: SLF001 -- private test seam.
            now=clock.now, sleep=clock.sleep, attempt_timeout=0.5
        )
        batch = await client.acquire_lease("c", 10)
        assert isinstance(batch, Batch)

        async def hold_lock() -> None:
            await batch.pull(0)

        async def release_lock_later() -> None:
            await anyio.wait_all_tasks_blocked()
            # Hold the lock longer than attempt_timeout (0.5 s) before letting renew acquire it.
            await anyio.sleep(0.6)
            finish_pull.set()

        async with anyio.create_task_group() as tg:
            tg.start_soon(hold_lock)
            await pull_started.wait()
            async with batch.hold():
                tg.start_soon(release_lock_later)
                await renew_done.wait()
        assert batch.expires_at == 1_300_000  # noqa: PLR2004 -- renew succeeded after lock wait.


async def test_hold_handles_very_large_expires_at_without_overflow(
    router: respx2.MockRouter,
) -> None:
    """Any integer `expires_at` the decoder accepts never overflows and never renews early."""
    huge = 10**400
    service = Service([], initial_expires_at=huge).mount(router)
    service.clock.turns = 1

    error, held = await service.hold(settle)

    assert error is None
    assert held.expires_at == huge
    assert service.clock.delays == [30.0, 30.0]
    assert service.actions == ["pull", "release"]

    # Also prove real anyio.sleep accepts the bounded wait without OverflowError.
    service2 = Service([], initial_expires_at=huge).mount(router)
    error2, _ = await service2.hold(do_nothing, timing=service2.timing(use_real_sleep=True))
    assert error2 is None


async def test_hold_caps_min_gap_when_wall_clock_steps_back_two_hours(
    router: respx2.MockRouter,
) -> None:
    """A 2 h wall-clock step back during the 1 s gap never adds more than `min_gap` to a wait."""
    start = 10_000.0
    step_back = 7_200.0
    renew_times: list[float] = []
    service = Service(
        renews=[2_802_000, 2_810_000],
        marks=[2_802_500],
        initial_expires_at=2_802_000,
        clock_start=start,
    ).mount(router)
    ack_sent = anyio.Event()
    in_first_sleep = anyio.Event()

    async def before_wake(turn: int) -> None:
        if turn == 1:
            in_first_sleep.set()
            await ack_sent.wait()
            service.clock.current -= step_back

    service.clock.before_wake = before_wake
    service.on_renew = lambda: renew_times.append(service.clock.now())

    async def body(held: Live) -> None:
        assert isinstance(held, Batch)
        await in_first_sleep.wait()
        await held.ack(held.records[0])
        ack_sent.set()
        await anyio.wait_all_tasks_blocked()

    error, held = await service.hold(body)

    assert error is None
    assert service.actions == ["pull", "renew", "ack", "renew", "release"]
    assert service.clock.delays == [1.0, 1.0, 4.0]
    assert renew_times == [start, start - step_back + 2.0]
    assert held.expires_at == 2_810_000  # noqa: PLR2004 -- second renew succeeded after step back.


async def test_hold_renews_immediately_after_wall_clock_jumps_forward_during_step(
    router: respx2.MockRouter,
) -> None:
    """A wall-clock jump (such as host suspend) wakes renewal right after the current 30 s step."""
    jump = 3_600.0
    renew_times: list[float] = []
    service = Service(renews=[5_000_000]).mount(router)

    def on_wake(turn: int, _delay: float) -> None:
        if turn == 1:
            service.clock.current += jump

    service.clock.on_wake = on_wake
    service.on_renew = lambda: renew_times.append(service.clock.now())

    error, held = await service.hold(settle)

    assert error is None
    assert service.clock.delays == [30.0, 30.0]
    assert service.actions == ["pull", "renew", "release"]
    assert renew_times == [NOW + 30.0 + jump]
    assert held.expires_at == 5_000_000  # noqa: PLR2004 -- renewed right after suspend jump.


async def test_hold_skips_retry_when_lock_wait_pushes_past_expiry(
    router: respx2.MockRouter,
) -> None:
    """If waiting on the per-object lock passes `expires_at`, the retry is not sent."""
    retry_sleeping, pull_in_lock = anyio.Event(), anyio.Event()
    pull_calls = 0
    renew_calls = 0
    retry_turn = 2

    async def before_wake(turn: int) -> None:
        if turn == retry_turn:
            retry_sleeping.set()
            await pull_in_lock.wait()

    clock = FakeClock(NOW, turns=retry_turn, before_wake=before_wake)

    async def answer(request: httpx2.Request) -> httpx2.Response:
        nonlocal pull_calls, renew_calls
        path = request.url.raw_path.decode()
        await anyio.lowlevel.checkpoint()
        if path.endswith("/pull"):
            pull_calls += 1
            if pull_calls == 1:
                return httpx2.Response(
                    200,
                    json={
                        "outcome": "batch",
                        "lease_id": LEASE_ID,
                        "pocket_key": "a/b",
                        "expires_at": 1_003_000,
                        "records": [RECORD_JSON],
                    },
                )
            pull_in_lock.set()
            await anyio.wait_all_tasks_blocked()
            clock.current = 1_003.5
            err_msg = "pull"
            raise httpx2.ConnectError(err_msg)
        if path.endswith("/renew"):
            renew_calls += 1
            err_msg = "renew"
            raise httpx2.ConnectError(err_msg)
        return httpx2.Response(200, json={"pocket": "idle", "lease_id": LEASE_ID})

    router.route().side_effect = answer

    async def run(batch: Batch) -> None:
        async with batch.hold():
            await retry_sleeping.wait()
            with pytest.raises(TransportError):
                await batch.pull(0)
            await stay(batch)

    async with PachinkoClient(BASE_URL) as client:
        client._hold_timing = HoldTiming(  # noqa: SLF001 -- private test seam.
            now=clock.now, sleep=clock.sleep
        )
        batch = await client.acquire_lease("c", 10)
        assert isinstance(batch, Batch)
        with pytest.raises(LeaseLostError) as caught:
            await run(batch)

    assert type(caught.value.cause) is TransportError
    assert renew_calls == 1
    assert clock.delays == [1.5, 1.0]


async def test_hold_stops_retrying_when_ack_extends_expiry_during_failed_attempt(
    router: respx2.MockRouter,
) -> None:
    """An `ack` raising `expires_at` during a failed renew attempt skips retry backoff."""
    renew_started, ack_done = anyio.Event(), anyio.Event()
    actions: list[str] = []
    clock = FakeClock(NOW, turns=1)

    async def answer(request: httpx2.Request) -> httpx2.Response:
        path = request.url.raw_path.decode()
        await anyio.lowlevel.checkpoint()
        if path.endswith("/pull"):
            actions.append("pull")
            return httpx2.Response(
                200,
                json={
                    "outcome": "batch",
                    "lease_id": LEASE_ID,
                    "pocket_key": "a/b",
                    "expires_at": 1_010_000,
                    "records": [RECORD_JSON],
                },
            )
        if path.endswith("/renew"):
            actions.append("renew")
            renew_started.set()
            await ack_done.wait()
            err_msg = "renew"
            raise httpx2.ConnectError(err_msg)
        if path.endswith("/ack"):
            actions.append("ack")
            return httpx2.Response(200, json={"expires_at": 1_030_000})
        actions.append("release")
        return httpx2.Response(200, json={"pocket": "idle", "lease_id": LEASE_ID})

    router.route().side_effect = answer

    async with PachinkoClient(BASE_URL) as client:
        client._hold_timing = HoldTiming(  # noqa: SLF001 -- private test seam.
            now=clock.now, sleep=clock.sleep
        )
        batch = await client.acquire_lease("c", 10)
        assert isinstance(batch, Batch)
        async with batch.hold():
            await renew_started.wait()
            await batch.ack(batch.records[0])
            ack_done.set()
            await anyio.wait_all_tasks_blocked()

    assert batch.expires_at == 1_030_000  # noqa: PLR2004 -- ack moved expiry.
    assert clock.delays == [5.0, 12.5]
    assert actions == ["pull", "renew", "ack", "release"]


async def test_exit_release_skips_second_release_when_concurrent_release_finishes_on_lock(
    router: respx2.MockRouter,
) -> None:
    """If another task releases while exit release waits on the lock, no second release is sent."""
    release_started = anyio.Event()
    release_calls = 0

    async def answer(request: httpx2.Request) -> httpx2.Response:
        nonlocal release_calls
        path = request.url.raw_path.decode()
        await anyio.lowlevel.checkpoint()
        if path.endswith("/pull"):
            return httpx2.Response(
                200,
                json={
                    "outcome": "batch",
                    "lease_id": LEASE_ID,
                    "pocket_key": "a/b",
                    "expires_at": EXPIRY_300S,
                    "records": [RECORD_JSON],
                },
            )
        release_calls += 1
        release_started.set()
        await anyio.wait_all_tasks_blocked()
        return httpx2.Response(200, json={"pocket": "idle", "lease_id": LEASE_ID})

    router.route().side_effect = answer
    clock = FakeClock(NOW, turns=0)

    async with PachinkoClient(BASE_URL) as client:
        client._hold_timing = HoldTiming(  # noqa: SLF001 -- private test seam.
            now=clock.now, sleep=clock.sleep
        )
        batch = await client.acquire_lease("c", 10)
        assert isinstance(batch, Batch)

        async def release_concurrently() -> None:
            await batch.release()

        async with anyio.create_task_group() as tg:
            tg.start_soon(release_concurrently)
            async with batch.hold():
                await release_started.wait()

    assert release_calls == 1
    assert batch.release_result == RELEASED


async def test_body_seeing_end_first_suppresses_concurrent_renewal_failure(
    router: respx2.MockRouter,
) -> None:
    """A renewal error finishing after a live call marked the lease over adds no LeaseLostError."""
    renew_started, ack_done = anyio.Event(), anyio.Event()
    actions: list[str] = []
    clock = FakeClock(NOW, turns=1)

    async def answer(request: httpx2.Request) -> httpx2.Response:
        path = request.url.raw_path.decode()
        await anyio.lowlevel.checkpoint()
        if path.endswith("/pull"):
            actions.append("pull")
            return httpx2.Response(
                200,
                json={
                    "outcome": "batch",
                    "lease_id": LEASE_ID,
                    "pocket_key": "a/b",
                    "expires_at": 1_010_000,
                    "records": [RECORD_JSON],
                },
            )
        if path.endswith("/renew"):
            actions.append("renew")
            renew_started.set()
            # Simulate a reply already arriving just as ack marks the lease over.
            with anyio.CancelScope(shield=True):
                await ack_done.wait()
            return httpx2.Response(503, json={"error": "not_ready", "message": "why"})
        if path.endswith("/ack"):
            actions.append("ack")
            return httpx2.Response(409, json={"error": "lease_not_active", "message": "gone"})
        actions.append("release")
        return httpx2.Response(200, json={"pocket": "idle", "lease_id": LEASE_ID})

    router.route().side_effect = answer

    async with PachinkoClient(BASE_URL) as client:
        client._hold_timing = HoldTiming(  # noqa: SLF001 -- private test seam.
            now=clock.now, sleep=clock.sleep
        )
        batch = await client.acquire_lease("c", 10)
        assert isinstance(batch, Batch)
        async with batch.hold():
            await renew_started.wait()
            with pytest.raises(LeaseNotActiveError):
                await batch.ack(batch.records[0])
            ack_done.set()
            await anyio.wait_all_tasks_blocked()

    assert batch.release_result is None
    assert actions == ["pull", "renew", "ack"]


# ----------------------------------------- fatal renewals and body ends ---


@pytest.mark.parametrize(
    ("renews", "cause"),
    [
        ([HANG], TransportTimeoutError),
        (["not_ready"], NotReadyError),
        ([KeyError], KeyError),
    ],
    ids=["attempt-timeout", "refusal", "foreign"],
)
async def test_failed_renewal_cancels_body_names_cause_type_and_still_releases(
    renews: list[Step], cause: type[Exception], router: respx2.MockRouter
) -> None:
    """Fatal renewal cancels the body, names `type(cause).__name__` (not repr), and releases."""
    # Behind expiry so attempt-timeout stops after 1 attempt without retrying.
    service = Service(renews=renews, initial_expires_at=990_000).mount(router)

    error, held = await service.hold(stay)

    assert type(error) is LeaseLostError
    assert type(error.cause) is cause
    assert error.__cause__ is error.cause
    assert (error.lease_id, error.consumer_id) == (LeaseId(LEASE_ID), "c")
    assert cause.__name__ in str(error)
    assert repr(error.cause) not in str(error)
    if cause is TransportTimeoutError:
        assert error.cause.__cause__ is None
    assert service.actions == ["pull", "renew", "release"]
    assert held.release_result == RELEASED
    assert notes(error) == []


@pytest.mark.parametrize(
    ("code", "cause"),
    [("lease_not_active", LeaseNotActiveError), ("lease_not_yours", LeaseNotYoursError)],
)
async def test_ended_lease_during_renewal_skips_exit_release(
    code: str, cause: type[Exception], router: respx2.MockRouter
) -> None:
    """`lease_not_active` and `lease_not_yours` prove nothing is left to release."""
    service = Service(renews=[code]).mount(router)

    error, held = await service.hold(stay)

    assert isinstance(error, LeaseLostError)
    assert type(error.cause) is cause
    assert service.actions == ["pull", "renew"]
    assert held.release_result is None
    assert cause.__name__ in str(error)


async def test_failing_sleep_loses_the_lease(router: respx2.MockRouter) -> None:
    """An exception from the injected sleep loses the lease and still releases."""
    service = Service([]).mount(router)
    failure = ZeroDivisionError("secret-detail")

    async def fail(_delay: float) -> None:
        raise failure

    timing = HoldTiming(now=service.clock.now, sleep=fail)
    error, held = await service.hold(stay, timing=timing)

    assert isinstance(error, LeaseLostError)
    assert error.cause is failure
    assert "ZeroDivisionError" in str(error)
    assert "secret-detail" not in str(error)
    assert held.release_result == RELEASED


async def test_body_release_stops_renewals_quietly_and_skips_exit_release(
    router: respx2.MockRouter,
) -> None:
    """If the body releases the lease, renewals stop quietly and exit sends no second release."""
    service = Service(renews=[EXPIRY_300S + 10_000]).mount(router)
    service.clock.turns = 0

    async def body(held: Live) -> None:
        result = await held.release()
        assert result == RELEASED
        await anyio.wait_all_tasks_blocked()

    error, held = await service.hold(body)

    assert error is None
    assert held.release_result == RELEASED
    assert service.actions == ["pull", "release"]


async def test_body_seeing_lease_end_first_adds_no_lease_lost_and_skips_exit_release(
    router: respx2.MockRouter,
) -> None:
    """When a body call observes the lease ended, its error reaches the body with no extra note."""
    service = Service(renews=["lease_not_active"], marks=["lease_not_active"]).mount(router)
    service.clock.turns = 0

    async def body_propagates(held: Live) -> None:
        assert isinstance(held, Batch)
        await held.ack(held.records[0])

    error, held = await service.hold(body_propagates)

    assert type(error) is LeaseNotActiveError
    assert notes(error) == []
    assert held.release_result is None
    assert service.actions == ["pull", "ack"]

    # If the body catches its own error and returns normally, hold() exits cleanly with no release.
    service2 = Service(renews=["lease_not_active"], marks=["lease_not_active"]).mount(router)
    service2.clock.turns = 0

    async def body_catches(held: Live) -> None:
        assert isinstance(held, Batch)
        with pytest.raises(LeaseNotActiveError):
            await held.ack(held.records[0])
        await anyio.wait_all_tasks_blocked()

    error2, held2 = await service2.hold(body_catches)

    assert error2 is None
    assert held2.release_result is None
    assert service2.actions == ["pull", "ack"]


# --------------------------------------------------------- which error wins ---


@pytest.mark.parametrize(
    ("release", "cause"),
    [("lease_not_active", LeaseNotActiveError), (KeyError, KeyError), (HANG, None)],
    ids=["refused", "foreign", "timeout"],
)
async def test_failed_release_is_raised_after_normal_body(
    release: Step, cause: type[Exception] | None, router: respx2.MockRouter
) -> None:
    """Exit release failure is raised with `type(cause).__name__` (or timed_out=True)."""
    service = Service([], release=release).mount(router)

    error, held = await service.hold(do_nothing)

    assert type(error) is LeaseReleaseError
    assert (error.lease_id, error.consumer_id) == (LeaseId(LEASE_ID), "c")
    assert error.timed_out is (cause is None)
    assert error.__cause__ is error.cause
    if cause is not None:
        assert type(error.cause) is cause
        assert cause.__name__ in str(error)
        assert repr(error.cause) not in str(error)
    assert held.release_result is None


async def test_exit_release_timeout_includes_wait_for_lock(router: respx2.MockRouter) -> None:
    """The 5 s exit release bound includes any wait to acquire the object's lock."""
    pull_started = anyio.Event()
    finish_pull = anyio.Event()
    calls = 0

    async def answer(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        path = request.url.raw_path.decode()
        await anyio.lowlevel.checkpoint()
        if path.endswith("/pull"):
            calls += 1
            if calls == 1:
                return httpx2.Response(
                    200,
                    json={
                        "outcome": "batch",
                        "lease_id": LEASE_ID,
                        "pocket_key": "a/b",
                        "expires_at": EXPIRY_300S,
                        "records": [RECORD_JSON],
                    },
                )
            pull_started.set()
            await finish_pull.wait()
            return httpx2.Response(
                200,
                json={
                    "outcome": "batch",
                    "lease_id": LEASE_ID,
                    "pocket_key": "a/b",
                    "expires_at": EXPIRY_300S,
                    "records": [],
                },
            )
        return httpx2.Response(200, json={"pocket": "idle", "lease_id": LEASE_ID})

    router.route().side_effect = answer
    clock = FakeClock(NOW, turns=0)

    async with PachinkoClient(BASE_URL) as client:
        # Exit release is scripted to hang on the lock and time out; keep production attempt limit.
        client._hold_timing = HoldTiming(  # noqa: SLF001 -- private test seam.
            now=clock.now, sleep=clock.sleep, release_timeout=0.05
        )
        batch = await client.acquire_lease("c", 10)
        assert isinstance(batch, Batch)

        async def block_lock() -> None:
            await batch.pull(0)

        async with anyio.create_task_group() as tg:
            tg.start_soon(block_lock)
            await pull_started.wait()
            try:
                with pytest.raises(LeaseReleaseError) as caught:
                    async with batch.hold():
                        pass
                assert caught.value.timed_out is True
                assert caught.value.cause is None
            finally:
                finish_pull.set()


async def test_lost_lease_notes_a_failed_release(router: respx2.MockRouter) -> None:
    """The loss is raised and a failed exit release is attached as a note."""
    service = Service(renews=["not_ready"], release=HANG).mount(router)

    error, _ = await service.hold(stay)

    assert type(error) is LeaseLostError
    assert notes(error) == ["LeaseReleaseError"]


@pytest.mark.parametrize(
    ("renews", "release", "expected"),
    [
        ([], 0, []),
        ([], "not_ready", ["LeaseReleaseError"]),
        (["lease_not_active"], 0, ["LeaseLostError"]),
        (["not_ready"], "not_ready", ["LeaseLostError", "LeaseReleaseError"]),
    ],
    ids=["row-5", "row-6", "row-7", "row-7-release"],
)
@pytest.mark.parametrize(
    "raised",
    [
        KeyError("body"),
        ExceptionGroup("body", [ValueError()]),
        StopAsyncIteration(),
        SystemExit(2),
        KeyboardInterrupt("ctrl-c"),
    ],
    ids=["KeyError", "ExceptionGroup", "StopAsyncIteration", "SystemExit", "KeyboardInterrupt"],
)
async def test_body_error_always_wins_and_leaves_ungrouped(
    renews: list[Step],
    release: Step,
    expected: list[str],
    raised: BaseException,
    router: respx2.MockRouter,
) -> None:
    """Every body exception, including SystemExit and KeyboardInterrupt, leaves ungrouped."""
    service = Service(renews=renews, release=release).mount(router)
    raised.__notes__ = []

    async def fail(_held: Live) -> None:
        with anyio.CancelScope(shield=True):
            await anyio.wait_all_tasks_blocked()
        raise raised

    error, held = await service.hold(fail)

    assert error is raised
    assert notes(error) == expected
    assert (held.release_result == RELEASED) is (not expected)


async def test_error_from_cancelled_inner_group_notes_lost_lease(
    router: respx2.MockRouter,
) -> None:
    """On trio the error arrives mixed with our cancellation of the body scope."""
    service = Service(renews=["not_ready"]).mount(router)
    raised = KeyError("cleanup")

    async def fail_on_cancel() -> None:
        try:
            await wait_to_be_cancelled()
        finally:
            raise raised

    async def body(held: Live) -> None:
        async with anyio.create_task_group() as inner:
            inner.start_soon(fail_on_cancel)
            await stay(held)

    error, _ = await service.hold(body)

    assert isinstance(error, ExceptionGroup)
    assert error.exceptions == (raised,)
    assert notes(error) == ["LeaseLostError"]


async def test_error_from_outer_cancelled_inner_group_is_not_double_wrapped(
    router: respx2.MockRouter,
) -> None:
    """An inner task group failing during outer cancellation is not wrapped by hold()'s group."""
    service = Service([]).mount(router)
    raised = KeyError("cleanup")
    started = anyio.Event()

    async def fail_on_cancel() -> None:
        try:
            started.set()
            await wait_to_be_cancelled()
        finally:
            raise raised

    async def run_held_with_inner_group(batch: Batch) -> None:
        with anyio.CancelScope() as outer:
            async with batch.hold(), anyio.create_task_group() as inner:
                inner.start_soon(fail_on_cancel)
                await started.wait()
                outer.cancel()
                await wait_to_be_cancelled()

    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client)
        assert isinstance(batch, Batch)
        with pytest.raises(ExceptionGroup) as caught:
            await run_held_with_inner_group(batch)

    assert caught.value.exceptions == (raised,)
    assert service.actions[-1] == "release"


@pytest.mark.parametrize("renews", [[], ["not_ready"]], ids=["held", "lost"])
@pytest.mark.parametrize("release", [0, "not_ready"], ids=["released", "refused"])
@pytest.mark.parametrize("during", ["body", "release"])
async def test_outer_cancellation_wins_over_our_errors_after_shielded_release(
    renews: list[Step], release: Step, during: str, router: respx2.MockRouter
) -> None:
    """Outer cancellation gets through once shielded release finishes (break check)."""
    service = Service(renews=renews, release=release).mount(router)

    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client)
        with anyio.CancelScope() as outer:
            if during == "release":
                service.on_release = outer.cancel
            async with batch.hold():
                if during == "body":
                    outer.cancel()
                    await stay(batch)
                await settle(batch)
            pytest.fail("the cancellation was lost")

    assert outer.cancelled_caught
    assert service.actions[-1] == "release"


@pytest.mark.parametrize(
    "raised", [KeyError("body"), SystemExit(3)], ids=["KeyError", "SystemExit"]
)
@pytest.mark.parametrize("already_ended", [False, True], ids=["with-release", "skip-release"])
async def test_body_error_wins_over_late_outer_cancellation_during_release_and_group_close(
    raised: BaseException, *, already_ended: bool, router: respx2.MockRouter
) -> None:
    """Late outer cancellation during release or group close never replaces the body's error."""
    service = Service([]).mount(router)

    async def run(batch: Live, outer: anyio.CancelScope) -> None:
        async with batch.hold():
            if already_ended:
                await batch.release()
                outer.cancel()
            raise raised

    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client)
        with anyio.CancelScope() as outer:
            if not already_ended:
                service.on_release = outer.cancel
            with pytest.raises(type(raised)) as caught:
                await run(batch, outer)
            assert caught.value is raised
            assert outer.cancel_called
            assert not outer.cancelled_caught
            await anyio.lowlevel.checkpoint()
            pytest.fail("outer cancellation should still fire at the next checkpoint")

    assert outer.cancelled_caught
    assert service.actions == ["pull", "release"]


@pytest.mark.parametrize("interrupt_cls", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("mode", ["waiting", "body_error", "outer_cancel"])
async def test_renewal_interrupt_cancels_body_still_releases_and_leaves_bare(
    interrupt_cls: type[BaseException], mode: str, router: respx2.MockRouter
) -> None:
    """`KeyboardInterrupt`/`SystemExit` in renewal beats body error and cancellation, bare."""
    service = Service(renews=[interrupt_cls], initial_expires_at=990_000).mount(router)

    async def run(batch: Live, outer: anyio.CancelScope) -> None:
        async with batch.hold():
            if mode == "body_error":
                try:
                    await stay(batch)
                finally:
                    err_msg = "body"
                    raise KeyError(err_msg)
            if mode == "outer_cancel":
                try:
                    await stay(batch)
                finally:
                    outer.cancel()
                    await anyio.lowlevel.checkpoint()
            await stay(batch)

    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client)
        with anyio.CancelScope() as outer:
            with pytest.raises(interrupt_cls) as caught:
                await run(batch, outer)
            assert not outer.cancelled_caught
            assert outer.cancel_called is (mode == "outer_cancel")

    assert type(caught.value) is interrupt_cls
    assert not isinstance(caught.value, BaseExceptionGroup)
    assert batch.release_result == RELEASED
    assert service.actions == ["pull", "renew", "release"]


async def test_async_generator_aclose_inside_hold_releases_and_closes_cleanly(
    router: respx2.MockRouter,
) -> None:
    """Closing an async generator yielded from inside `hold()` releases without a wrapper group."""
    service = Service([]).mount(router)

    async def stream(batch: Live) -> AsyncGenerator[Live, None]:
        async with batch.hold() as held:
            yield held

    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client)
        gen = stream(batch)
        got = await anext(gen)
        assert got is batch
        await gen.aclose()

    assert batch.release_result == RELEASED
    assert service.actions == ["pull", "release"]


@pytest.mark.parametrize("interrupt_cls", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("mode", ["clean", "body_error", "lost_and_body_error", "outer_cancel"])
async def test_exit_release_interrupt_leaves_bare_with_interrupt_precedence(
    interrupt_cls: type[BaseException], mode: str, router: respx2.MockRouter
) -> None:
    """`KeyboardInterrupt`/`SystemExit` during exit release leaves bare, beating body/cancel."""
    renews: list[Step] = ["not_ready"] if mode == "lost_and_body_error" else []
    service = Service(renews=renews, release=interrupt_cls).mount(router)

    async def run(batch: Live, outer: anyio.CancelScope) -> None:
        async with batch.hold():
            if mode == "body_error":
                err_msg = "body"
                raise KeyError(err_msg)
            if mode == "lost_and_body_error":
                try:
                    await stay(batch)
                finally:
                    err_msg = "body"
                    raise KeyError(err_msg)
            if mode == "outer_cancel":
                outer.cancel()
                await stay(batch)

    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client)
        with anyio.CancelScope() as outer:
            with pytest.raises(interrupt_cls) as caught:
                await run(batch, outer)
            assert not outer.cancelled_caught
            assert outer.cancel_called is (mode == "outer_cancel")

    assert type(caught.value) is interrupt_cls
    assert not isinstance(caught.value, BaseExceptionGroup)
    assert batch.release_result is None
    assert service.actions[-1] == "release"


# -------------------------------------------- startup shielding & double hold ---


async def test_renewals_go_on_while_a_cancelled_body_drains(
    router: respx2.MockRouter,
) -> None:
    """Outer cancellation must not halt renewals while the body finishes shielded work."""
    service = Service(renews=[1_400_000, 1_500_000, 1_600_000]).mount(router)

    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client)
        with anyio.CancelScope() as outer:
            async with batch.hold():
                outer.cancel()
                with anyio.CancelScope(shield=True):
                    await anyio.wait_all_tasks_blocked()
                assert service.actions == ["pull", "renew", "renew", "renew"]

    assert service.actions == ["pull", "renew", "renew", "renew", "release"]


async def drain(service: Service) -> list[str]:
    """Wait until a renewal is sent, whatever is cancelled; return actions sent."""
    with anyio.move_on_after(2, shield=True):
        await service.renewing.wait()
    return list(service.actions)


@pytest.mark.parametrize("yields", range(4))
async def test_cancellation_while_renewals_start_never_leaves_block_unrenewed(
    yields: int, router: respx2.MockRouter
) -> None:
    """Whenever a sibling cancels the group, entry fails or renewals run shielded (break check)."""
    service = Service(renews=list(range(1_000, 2_000)), initial_expires_at=0).mount(router)
    real_timing = service.timing(use_real_sleep=True, min_gap=0.01)
    sent_in_block: list[str] | None = None

    async def cancel(scope: anyio.CancelScope) -> None:
        for _ in range(yields):
            await anyio.lowlevel.cancel_shielded_checkpoint()
        scope.cancel()

    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client, timing=real_timing)
        async with anyio.create_task_group() as outer:
            outer.start_soon(cancel, outer.cancel_scope)
            async with batch.hold():
                sent_in_block = await drain(service)

    assert outer.cancel_scope.cancel_called
    if sent_in_block is None:
        assert service.actions == ["pull"]
    else:
        assert "renew" in sent_in_block
        assert service.actions[-1] == "release"


async def test_shielded_block_is_renewed_in_a_group_already_cancelled(
    router: respx2.MockRouter,
) -> None:
    """Shielded work may hold a lease while everything around it winds down."""
    service = Service(renews=list(range(1_000, 2_000)), initial_expires_at=0).mount(router)
    real_timing = service.timing(use_real_sleep=True, min_gap=0.01)

    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client, timing=real_timing)
        async with anyio.create_task_group() as outer:
            outer.cancel_scope.cancel()
            with anyio.CancelScope(shield=True):
                async with batch.hold():
                    assert "renew" in await drain(service)

    assert service.actions[-1] == "release"


async def test_startup_cancellation_sends_no_release_and_undoes_held_mark(
    router: respx2.MockRouter,
) -> None:
    """Pre-cancelled entry runs no body, sends no release, and clears the held mark."""
    service = Service([]).mount(router)

    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client)
        with anyio.CancelScope() as outer:
            outer.cancel()
            async with batch.hold():
                pytest.fail("the body must not run")
        assert outer.cancelled_caught
        assert service.actions == ["pull"]

        # Held mark was undone, so holding the same lease afterwards succeeds.
        async with batch.hold():
            pass

    assert service.actions == ["pull", "release"]


async def test_double_hold_same_lease_on_same_client_is_refused(
    router: respx2.MockRouter,
) -> None:
    """Holding the same lease twice on one client (same object or Batch+Lease) is refused."""
    service = Service([]).mount(router)

    async with PachinkoClient(BASE_URL) as client:
        batch = await service.acquire(client, kind="batch")
        lease = await service.acquire(client, kind="lease")
        assert batch.lease_id == lease.lease_id

        async with batch.hold():
            with pytest.raises(InvalidArgumentError):
                async with batch.hold():
                    pytest.fail("must not re-enter same object")
            with pytest.raises(InvalidArgumentError):
                async with lease.hold():
                    pytest.fail("must not hold same lease through another object")

        assert batch.release_result == RELEASED

    # Two distinct clients are independent.
    service2 = Service([]).mount(router)
    async with PachinkoClient(BASE_URL) as client_a, PachinkoClient(BASE_URL) as client_b:
        a = await service2.acquire(client_a)
        b = await service2.acquire(client_b)
        async with a.hold(), b.hold():
            pass
    assert service2.actions.count("release") == 2  # noqa: PLR2004 -- both clients released.
