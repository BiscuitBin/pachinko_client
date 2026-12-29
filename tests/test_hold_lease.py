# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""`hold_lease`: renewal cadence and retries, the release, and which error wins."""

import json
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager

import anyio
import anyio.lowlevel
import httpx2
import pytest
import respx2

from pachinko_client import (
    ClientClosedError,
    HeldLease,
    InvalidArgumentError,
    LeaseHoldPolicy,
    LeaseId,
    LeaseLostError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    LeaseReleaseError,
    NotReadyError,
    PachinkoClient,
    PachinkoError,
    PocketFate,
    ReleaseResult,
    RequestTimeoutError,
    TransportError,
    TransportTimeoutError,
)
from routes import BASE_URL, LEASE_ID, OTHER_LEASE_ID, REFUSALS

RELEASED = ReleaseResult(PocketFate.IDLE, LeaseId(LEASE_ID))
STATUS_OF = {code: status for code, status, *_ in REFUSALS}
HANG = "hang"
Step = int | str | type[Exception]
Body = Callable[[HeldLease], Awaitable[None]]


@pytest.fixture
def router() -> Iterator[respx2.MockRouter]:
    """Fake the service, allowing for requests that are never sent or never answered."""
    with respx2.mock(assert_all_called=False) as fake:
        yield fake


async def wait_to_be_cancelled() -> None:
    """Fail by name, instead of hanging the run, if no cancellation comes."""
    await anyio.sleep(5)
    pytest.fail("nothing cancelled this wait")


class FakeSleep:
    """A sleep that returns at once `turns` times, then waits to be cancelled."""

    def __init__(self, turns: int) -> None:
        """Count down `turns`."""
        self.turns = turns
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        """Record `delay` without waiting for it."""
        self.delays.append(delay)
        await anyio.lowlevel.checkpoint()
        if len(self.delays) > self.turns:
            await wait_to_be_cancelled()


class Service:
    """The lease routes, answering each request with the next of the steps it was given.

    A step is an `expires_at`, a refusal code, `HANG`, or a kind of error to raise.
    """

    def __init__(
        self,
        router: respx2.MockRouter,
        renews: list[Step] | None = None,
        release: Step = 0,
        *,
        lease_id: str = LEASE_ID,
        consumer_id: str = "c",
    ) -> None:
        """Answer renewals with `renews` in turn, and the release with `release`."""
        self.renews = list(renews or ())
        self.release = release
        self.lease_id = lease_id
        self.consumer_id = consumer_id
        self.on_release: Callable[[], None] = lambda: None
        self.renewing = anyio.Event()
        self.sent: list[str] = []
        self.sleep = FakeSleep(len(self.renews))
        router.route().side_effect = self._answer

    async def _answer(self, request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        action = request.url.path.rpartition("/")[2]
        assert action in {"renew", "release"}
        assert request.url.raw_path.decode() == f"/leases/{self.lease_id}/{action}"
        assert json.loads(request.content) == {"consumer_id": self.consumer_id}
        self.sent.append(action)
        step = self.release
        if action == "renew":
            self.renewing.set()
            step = self.renews.pop(0)
        else:
            self.on_release()
        await anyio.lowlevel.checkpoint()
        if step == HANG:
            await wait_to_be_cancelled()
        if isinstance(step, type):
            raise step(action)
        if isinstance(step, str):
            return httpx2.Response(STATUS_OF[step], json={"error": step, "message": "why"})
        if action == "renew":
            return httpx2.Response(200, json={"expires_at": step})
        return httpx2.Response(200, json={"pocket": "idle", "lease_id": self.lease_id})

    def policy(self, delays: tuple[float, ...] = (1.0, 2.0)) -> LeaseHoldPolicy:
        """Return a policy with the fake sleep and short real limits."""
        return LeaseHoldPolicy(
            renew_attempt_timeout=0.05,
            renew_retry_delays=delays,
            release_timeout=0.05,
            sleep=self.sleep,
        )

    async def hold(self, body: Body) -> tuple[Exception | None, HeldLease]:
        """Hold the lease around `body`; return what left the block, and the handle."""
        handles: list[HeldLease] = []
        error = None
        async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as task_group:
            try:
                async with client.hold_lease(
                    self.lease_id, self.consumer_id, task_group=task_group, policy=self.policy()
                ) as held:
                    handles.append(held)
                    await body(held)
            except Exception as exc:  # noqa: BLE001 -- the tests look at whatever comes out.
                error = exc
            sent = len(self.sent)
            await anyio.wait_all_tasks_blocked()
            assert len(self.sent) == sent, "a renewal outlived the block"
        return error, handles[0]


async def stay(_held: HeldLease) -> None:
    """Stay until cancelled."""
    await wait_to_be_cancelled()


async def do_nothing(_held: HeldLease) -> None:
    """Return at once."""


async def settle(_held: HeldLease) -> None:
    """Let every scripted renewal happen."""
    await anyio.wait_all_tasks_blocked()


def notes(error: BaseException | None) -> list[str]:
    """Return the class each note starts with."""
    return [note.partition(":")[0] for note in getattr(error, "__notes__", [])]


# ---------------------------------------------------------------- renewing ---


@pytest.mark.parametrize(
    ("lease_id", "consumer_id"),
    [(LEASE_ID, "c"), (OTHER_LEASE_ID, "c/1")],
)
async def test_renews_at_every_interval_then_releases(
    lease_id: str, consumer_id: str, router: respx2.MockRouter
) -> None:
    """Each renewal follows a sleep and moves `expires_at`; the exit releases (row 1)."""
    service = Service(router, renews=[11, 12], lease_id=lease_id, consumer_id=consumer_id)

    error, held = await service.hold(settle)

    assert error is None
    assert service.sleep.delays == [30.0, 30.0, 30.0]
    assert service.sent == ["renew", "renew", "release"]
    assert (held.lease_id, held.consumer_id) == (LeaseId(lease_id), consumer_id)
    assert (held.expires_at, held.release_result) == (
        12,
        ReleaseResult(PocketFate.IDLE, LeaseId(lease_id)),
    )


async def test_retryable_failures_are_retried_after_each_delay(
    router: respx2.MockRouter,
) -> None:
    """A lost request and a 408 are tried again, and success starts a new cycle."""
    service = Service(
        router,
        renews=[httpx2.ConnectError, "request_timeout", 5, "request_timeout", 6],
    )

    error, held = await service.hold(settle)

    assert error is None
    assert service.sleep.delays == [30.0, 1.0, 2.0, 30.0, 1.0, 30.0]
    assert held.expires_at == 6  # noqa: PLR2004 -- the last renewal's answer.


@pytest.mark.parametrize(
    ("renews", "cause"),
    [
        ([httpx2.ConnectError] * 3, TransportError),
        (["request_timeout"] * 3, RequestTimeoutError),
        ([HANG] * 3, TransportTimeoutError),
        (["not_ready"], NotReadyError),
        ([KeyError], KeyError),
    ],
    ids=["transport", "408", "attempt-timeout", "refusal", "foreign"],
)
async def test_failed_renewal_cancels_the_body_and_still_releases(
    renews: list[Step], cause: type[Exception], router: respx2.MockRouter
) -> None:
    """Exhausted retries or any other error lose the lease, which may yet be ours (row 3)."""
    service = Service(router, renews=renews)

    error, held = await service.hold(stay)

    assert type(error) is LeaseLostError
    assert type(error.cause) is cause
    assert error.__cause__ is error.cause
    assert (error.lease_id, error.consumer_id) == (LeaseId(LEASE_ID), "c")
    if cause is TransportTimeoutError:
        assert error.cause.__cause__ is None
    assert service.sent == ["renew"] * len(renews) + ["release"]
    assert held.release_result == RELEASED
    assert notes(error) == []


@pytest.mark.parametrize(
    ("code", "cause"),
    [("lease_not_active", LeaseNotActiveError), ("lease_not_yours", LeaseNotYoursError)],
)
async def test_ended_lease_is_not_released(
    code: str, cause: type[Exception], router: respx2.MockRouter
) -> None:
    """These two refusals prove that there is nothing left to release (row 3)."""
    service = Service(router, renews=[code])

    error, held = await service.hold(stay)

    assert isinstance(error, LeaseLostError)
    assert type(error.cause) is cause
    assert service.sent == ["renew"]
    assert held.release_result is None


async def test_failing_sleep_loses_the_lease(router: respx2.MockRouter) -> None:
    """The injected sleep is foreign code like any other."""
    service = Service(router)
    failure = ZeroDivisionError()

    async def fail(_delay: float) -> None:
        raise failure

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as task_group:
        with pytest.raises(LeaseLostError) as caught:
            async with client.hold_lease(
                LEASE_ID, "c", task_group=task_group, policy=LeaseHoldPolicy(sleep=fail)
            ):
                await wait_to_be_cancelled()

    assert caught.value.cause is failure
    assert service.sent == ["release"]


# --------------------------------------------------------- which error wins ---


@pytest.mark.parametrize(
    ("release", "cause"),
    [("lease_not_active", LeaseNotActiveError), (KeyError, KeyError), (HANG, None)],
    ids=["refused", "foreign", "timeout"],
)
async def test_failed_release_is_raised_after_a_normal_body(
    release: Step, cause: type[Exception] | None, router: respx2.MockRouter
) -> None:
    """The release is bounded, and its failure is not swallowed (row 2)."""
    service = Service(router, release=release)

    error, held = await service.hold(do_nothing)

    assert type(error) is LeaseReleaseError
    assert (error.lease_id, error.consumer_id) == (LeaseId(LEASE_ID), "c")
    assert error.timed_out is (cause is None)
    assert error.__cause__ is error.cause
    assert cause is None or type(error.cause) is cause
    assert held.release_result is None


async def test_lost_lease_notes_a_failed_release(router: respx2.MockRouter) -> None:
    """The loss is raised and the release is a note on it (row 4)."""
    service = Service(router, renews=["not_ready"], release=HANG)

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
    "raised", [KeyError("body"), ExceptionGroup("body", [ValueError()]), StopAsyncIteration()]
)
async def test_body_error_always_wins(
    renews: list[Step],
    release: Step,
    expected: list[str],
    raised: Exception,
    router: respx2.MockRouter,
) -> None:
    """The body's own error leaves unchanged, with our failures as notes on it."""
    service = Service(router, renews=renews, release=release)
    raised.__notes__ = []

    async def fail(_held: HeldLease) -> None:
        with anyio.CancelScope(shield=True):
            await anyio.wait_all_tasks_blocked()
        raise raised

    error, held = await service.hold(fail)

    assert error is raised
    assert notes(error) == expected
    assert (held.release_result == RELEASED) is (not expected)


async def test_error_from_a_cancelled_inner_group_notes_the_lost_lease(
    router: respx2.MockRouter,
) -> None:
    """On trio the error comes mixed with our own cancellation of the block (row 7)."""
    service = Service(router, renews=["not_ready"])
    raised = KeyError("cleanup")

    async def fail_on_cancel() -> None:
        try:
            await wait_to_be_cancelled()
        finally:
            raise raised

    async def body(held: HeldLease) -> None:
        async with anyio.create_task_group() as inner:
            inner.start_soon(fail_on_cancel)
            await stay(held)

    error, _ = await service.hold(body)

    assert isinstance(error, ExceptionGroup)
    assert error.exceptions == (raised,)
    assert notes(error) == ["LeaseLostError"]


@pytest.mark.parametrize("renews", [[], ["not_ready"]], ids=["held", "lost"])
@pytest.mark.parametrize("release", [0, "not_ready"], ids=["released", "refused"])
@pytest.mark.parametrize("during", ["body", "release"])
async def test_outer_cancellation_wins_over_our_errors(
    renews: list[Step], release: Step, during: str, router: respx2.MockRouter
) -> None:
    """The caller's cancellation gets through once the release is done (row 8)."""
    service = Service(router, renews=renews, release=release)

    with anyio.CancelScope() as outer:
        if during == "release":
            service.on_release = outer.cancel

        async def body(held: HeldLease) -> None:
            if during == "body":
                outer.cancel()
                await stay(held)
            await settle(held)

        await service.hold(body)
        pytest.fail("the cancellation was lost")

    assert outer.cancelled_caught
    assert service.sent[-1] == "release"


async def test_body_error_wins_over_cancellation_during_release(
    router: respx2.MockRouter,
) -> None:
    """A late cancellation does not replace the body's error."""
    service = Service(router)
    raised = KeyError("body")

    async def fail(_held: HeldLease) -> None:
        raise raised

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as task_group:
        with anyio.CancelScope() as outer:
            service.on_release = outer.cancel
            with pytest.raises(KeyError) as caught:
                async with client.hold_lease(
                    LEASE_ID, "c", task_group=task_group, policy=service.policy()
                ) as held:
                    await fail(held)

    assert caught.value is raised


# ------------------------------------------------------- the caller's group ---


async def test_renewals_go_on_while_a_cancelled_body_drains(
    router: respx2.MockRouter,
) -> None:
    """Outer cancellation must not let the lease lapse under work still being finished."""
    service = Service(router, renews=[1, 2, 3])

    async with PachinkoClient(BASE_URL) as client:
        with anyio.CancelScope() as outer:
            async with (
                anyio.create_task_group() as task_group,
                client.hold_lease(LEASE_ID, "c", task_group=task_group, policy=service.policy()),
            ):
                outer.cancel()
                with anyio.CancelScope(shield=True):
                    await anyio.wait_all_tasks_blocked()
                assert service.sent == ["renew"] * 3

    assert service.sent == ["renew"] * 3 + ["release"]


# A real sleep notices a pending cancellation at once, which the fake one does not.
REAL_SLEEP = LeaseHoldPolicy(renew_interval=0.01)


async def drain(service: Service) -> list[str]:
    """Work on until a renewal is sent, whatever is cancelled; return what was sent."""
    with anyio.move_on_after(2, shield=True):
        await service.renewing.wait()
    return list(service.sent)


@pytest.mark.parametrize("yields", range(4))
async def test_cancellation_while_renewals_start_never_leaves_a_block_unrenewed(
    yields: int, router: respx2.MockRouter
) -> None:
    """Whenever a sibling cancels the group, the entry fails or the block is renewed."""
    service = Service(router, renews=list(range(1000)))
    sent_in_block: list[str] | None = None

    async def cancel() -> None:
        for _ in range(yields):
            await anyio.lowlevel.cancel_shielded_checkpoint()
        task_group.cancel_scope.cancel()

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as task_group:
        task_group.start_soon(cancel)
        async with client.hold_lease(LEASE_ID, "c", task_group=task_group, policy=REAL_SLEEP):
            sent_in_block = await drain(service)

    assert task_group.cancel_scope.cancel_called
    if sent_in_block is None:
        assert service.sent == []
    else:
        assert "renew" in sent_in_block
        assert service.sent[-1] == "release"


async def test_shielded_block_is_renewed_in_a_group_already_cancelled(
    router: respx2.MockRouter,
) -> None:
    """Shielded work may take up a lease while everything around it winds down."""
    service = Service(router, renews=list(range(1000)))

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as task_group:
        task_group.cancel_scope.cancel()
        with anyio.CancelScope(shield=True):
            async with client.hold_lease(LEASE_ID, "c", task_group=task_group, policy=REAL_SLEEP):
                assert "renew" in await drain(service)

    assert service.sent[-1] == "release"


async def test_siblings_never_notice_a_lost_lease(router: respx2.MockRouter) -> None:
    """Only the body is cancelled, not the caller's task group."""
    service = Service(router, renews=["not_ready"])
    lost = anyio.Event()
    finished = []

    async def sibling() -> None:
        await lost.wait()
        await anyio.lowlevel.checkpoint()
        finished.append("sibling")

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as task_group:
        task_group.start_soon(sibling)
        with pytest.raises(LeaseLostError):
            async with client.hold_lease(
                LEASE_ID, "c", task_group=task_group, policy=service.policy()
            ):
                await wait_to_be_cancelled()
        assert not task_group.cancel_scope.cancel_called
        lost.set()

    assert finished == ["sibling"]


async def test_no_release_if_renewals_never_started(router: respx2.MockRouter) -> None:
    """A cancelled scope or a closed task group stops the entry, and nothing is sent."""
    service = Service(router)

    async with PachinkoClient(BASE_URL) as client:

        def hold() -> AbstractAsyncContextManager[HeldLease]:
            return client.hold_lease(LEASE_ID, "c", task_group=task_group, policy=service.policy())

        with anyio.CancelScope() as outer:
            async with anyio.create_task_group() as task_group:
                outer.cancel()
                async with hold():
                    pytest.fail("the body must not run")
        assert outer.cancelled_caught
        with pytest.raises(Exception) as caught:  # noqa: PT011 -- each backend has its own.
            await hold().__aenter__()

    assert not isinstance(caught.value, PachinkoError)
    assert service.sent == []


# ---------------------------------------------------------------- arguments ---


@pytest.mark.parametrize(
    "bad",
    [
        {"lease_id": "odd"},
        {"consumer_id": ""},
        {"consumer_id": "\ud800"},
        {"initial_expires_at": -1},
        {"initial_expires_at": True},
        {"initial_expires_at": 1.0},
        {"policy": None},
        {"policy": {"renew_interval": 1}},
    ],
)
async def test_bad_argument_starts_nothing(
    bad: dict[str, object], router: respx2.MockRouter
) -> None:
    """Arguments are checked on entry, after the client's state and before any task."""
    arguments = {"lease_id": LEASE_ID, "consumer_id": "c", **bad}

    async with anyio.create_task_group() as task_group:
        client = PachinkoClient(BASE_URL)
        with pytest.raises(ClientClosedError):
            await client.hold_lease(**arguments, task_group=task_group).__aenter__()  # type: ignore[arg-type]
        async with client:
            with pytest.raises(InvalidArgumentError):
                await client.hold_lease(**arguments, task_group=task_group).__aenter__()  # type: ignore[arg-type]

    assert router.calls.call_count == 0


async def test_handle_is_a_read_only_view(router: respx2.MockRouter) -> None:
    """The handle shows four values, seeded from the caller, and offers no actions."""
    service = Service(router)

    async with (
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as task_group,
        client.hold_lease(
            LeaseId(LEASE_ID),
            "c",
            task_group=task_group,
            initial_expires_at=3,
            policy=service.policy(),
        ) as held,
    ):
        assert (held.expires_at, held.release_result) == (3, None)
        public = [name for name in dir(held) if not name.startswith("_")]
        assert public == ["consumer_id", "expires_at", "lease_id", "release_result"]
        for name in public:
            with pytest.raises(AttributeError):
                setattr(held, name, None)
