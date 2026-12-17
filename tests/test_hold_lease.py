# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for `PachinkoClient.hold_lease`, `LeaseHoldPolicy`, `HeldLease`, and helper errors."""

import copy
import inspect
import pickle
import tomllib
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError
from http import HTTPStatus
from pathlib import Path
from typing import cast

import anyio
import anyio.lowlevel
import httpx2
import pytest
import respx2
from inline_snapshot import snapshot

from pachinko_client import (
    DEFAULT_LEASE_HOLD_POLICY,
    ClientClosedError,
    HeldLease,
    InvalidArgumentError,
    LeaseHoldPolicy,
    LeaseId,
    LeaseLostError,
    LeaseNotActiveError,
    LeaseReleaseError,
    PachinkoClient,
    PachinkoError,
    PocketFate,
    RefusalError,
    ReleaseResult,
    TransportError,
)
from pachinko_client.cli import app as cli_app
from snapshot_views import case_name, error_view

REPO_ROOT = Path(__file__).resolve().parent.parent
BASE_URL = "http://pachinko.invalid"
VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"
OTHER_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-ffffffffffff"
VALID_UUIDV4 = "550e8400-e29b-41d4-a716-446655440000"
EXPIRES_AT = 1_700_000_000_000
WATCHDOG_SECONDS = 2.0
DEFAULT_RENEW_INTERVAL = 30.0
DEFAULT_RENEW_ATTEMPT_TIMEOUT = 10.0
DEFAULT_RENEW_RETRY_DELAYS = (1.0, 2.0, 4.0, 8.0, 16.0)
DEFAULT_RELEASE_TIMEOUT = 5.0


class _FakeSleep:
    """Hand-written deterministic async sleep gate for `LeaseHoldPolicy.sleep`."""

    def __init__(self) -> None:
        self.delays: list[float] = []
        self.active: int = 0
        self._pass_through: bool = False
        self._started: dict[int, anyio.Event] = {}
        self._gates: dict[int, anyio.Event] = {}
        self._failures: dict[int, tuple[Exception, bool]] = {}

    def _started_event(self, index: int) -> anyio.Event:
        if index not in self._started:
            self._started[index] = anyio.Event()
        return self._started[index]

    def _gate_event(self, index: int) -> anyio.Event:
        if index not in self._gates:
            self._gates[index] = anyio.Event()
        return self._gates[index]

    def fail_on(self, index: int, exc: Exception, *, sync: bool = False) -> None:
        """Make the 0-based sleep call `index` raise `exc` (optionally before awaiting)."""
        self._failures[index] = (exc, sync)

    async def wait_started(self, index: int) -> None:
        """Wait until the 0-based sleep call `index` has been entered."""
        await self._started_event(index).wait()

    def release(self, index: int) -> None:
        """Unblock the 0-based sleep call `index`."""
        self._gate_event(index).set()

    def open_pass_through(self) -> None:
        """Unblock all current and future sleeps after one checkpoint (used by watchdogs)."""
        self._pass_through = True
        for gate in self._gates.values():
            gate.set()

    async def __call__(self, delay: float) -> None:
        """Record `delay` and wait on this call's gate (or checkpoint in pass-through mode)."""
        index = len(self.delays)
        self.delays.append(delay)
        failure = self._failures.get(index)
        if failure is not None and failure[1]:
            raise failure[0]
        self.active += 1
        try:
            self._started_event(index).set()
            if self._pass_through:
                await anyio.lowlevel.checkpoint()
            else:
                await self._gate_event(index).wait()
            if failure is not None:
                raise failure[0]
        finally:
            self.active -= 1


class _WatchdogState:
    """Mutable state exposed by `_watchdog` so tests can register gates and assert no firing."""

    def __init__(
        self,
        *,
        fake_sleep: _FakeSleep | None = None,
        events: Sequence[anyio.Event] = (),
        scopes: Sequence[anyio.CancelScope] = (),
    ) -> None:
        self.fired: bool = False
        self._fake_sleep = fake_sleep
        self._events: list[anyio.Event] = list(events)
        self._scopes: list[anyio.CancelScope] = list(scopes)

    def watch_event(self, gate: anyio.Event) -> None:
        """Register an `anyio.Event` that the watchdog must set if it fires."""
        self._events.append(gate)

    def watch_scope(self, scope: anyio.CancelScope) -> None:
        """Register a `CancelScope` that the watchdog must cancel if it fires."""
        self._scopes.append(scope)

    def trip(self) -> None:
        """Unblock every registered gate, switch `_FakeSleep` to pass-through, and mark fired."""
        self.fired = True
        if self._fake_sleep is not None:
            self._fake_sleep.open_pass_through()
        for gate in self._events:
            gate.set()
        for scope in self._scopes:
            scope.cancel()


@asynccontextmanager
async def _watchdog(
    *,
    limit_seconds: float = WATCHDOG_SECONDS,
    fake_sleep: _FakeSleep | None = None,
    events: Sequence[anyio.Event] = (),
    scopes: Sequence[anyio.CancelScope] = (),
) -> AsyncIterator[_WatchdogState]:
    """Run an in-test sibling watchdog that unblocks every gate after `limit_seconds`."""
    state = _WatchdogState(fake_sleep=fake_sleep, events=events, scopes=scopes)
    async with anyio.create_task_group() as watchdog_tg:

        async def _timer() -> None:
            await anyio.sleep(limit_seconds)
            state.trip()

        watchdog_tg.start_soon(_timer)
        try:
            yield state
        finally:
            watchdog_tg.cancel_scope.cancel()


def _release_response(
    lease_id: str = VALID_UUIDV7,
    pocket: str = "queued",
) -> httpx2.Response:
    """Build a post-T51 HTTP 200 release response."""
    return httpx2.Response(
        HTTPStatus.OK,
        json={"pocket": pocket, "lease_id": lease_id},
    )


def _renew_response(expires_at: int = EXPIRES_AT) -> httpx2.Response:
    """Build an HTTP 200 renew response."""
    return httpx2.Response(HTTPStatus.OK, json={"expires_at": expires_at})


def test_lease_hold_policy_defaults_immutability_and_validation() -> None:
    """`LeaseHoldPolicy` validates all five fields on construction and is frozen and slotted."""
    assert LeaseHoldPolicy() == DEFAULT_LEASE_HOLD_POLICY
    assert DEFAULT_LEASE_HOLD_POLICY.renew_interval == DEFAULT_RENEW_INTERVAL
    assert DEFAULT_LEASE_HOLD_POLICY.renew_attempt_timeout == DEFAULT_RENEW_ATTEMPT_TIMEOUT
    assert DEFAULT_LEASE_HOLD_POLICY.renew_retry_delays == DEFAULT_RENEW_RETRY_DELAYS
    assert DEFAULT_LEASE_HOLD_POLICY.release_timeout == DEFAULT_RELEASE_TIMEOUT
    assert DEFAULT_LEASE_HOLD_POLICY.sleep is anyio.sleep

    custom = LeaseHoldPolicy(
        renew_interval=1,
        renew_attempt_timeout=2,
        renew_retry_delays=(0, 0.5, 2),
        release_timeout=3,
        sleep=_FakeSleep(),
    )
    assert custom.renew_retry_delays == (0.0, 0.5, 2.0)
    empty_retries = LeaseHoldPolicy(renew_retry_delays=())
    assert empty_retries.renew_retry_delays == ()

    with pytest.raises(FrozenInstanceError):
        custom.renew_interval = 5.0  # type: ignore[misc]
    with pytest.raises((AttributeError, TypeError)):
        custom.extra = 1  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("kwargs", "expected_field"),
    [
        pytest.param({"renew_interval": 0}, "renew_interval", id="renew-interval-zero"),
        pytest.param({"renew_interval": -1.0}, "renew_interval", id="renew-interval-negative"),
        pytest.param({"renew_interval": True}, "renew_interval", id="renew-interval-bool"),
        pytest.param({"renew_interval": float("nan")}, "renew_interval", id="renew-interval-nan"),
        pytest.param({"renew_interval": float("inf")}, "renew_interval", id="renew-interval-inf"),
        pytest.param({"renew_interval": 10**400}, "renew_interval", id="renew-interval-overflow"),
        pytest.param({"renew_interval": "10"}, "renew_interval", id="renew-interval-str"),
        pytest.param(
            {"renew_attempt_timeout": 0},
            "renew_attempt_timeout",
            id="attempt-timeout-zero",
        ),
        pytest.param(
            {"renew_attempt_timeout": False},
            "renew_attempt_timeout",
            id="attempt-timeout-bool",
        ),
        pytest.param(
            {"renew_attempt_timeout": float("-inf")},
            "renew_attempt_timeout",
            id="attempt-timeout-neg-inf",
        ),
        pytest.param(
            {"renew_attempt_timeout": 10**5000},
            "renew_attempt_timeout",
            id="attempt-timeout-overflow",
        ),
        pytest.param({"release_timeout": 0.0}, "release_timeout", id="release-timeout-zero"),
        pytest.param({"release_timeout": -0.1}, "release_timeout", id="release-timeout-negative"),
        pytest.param({"release_timeout": True}, "release_timeout", id="release-timeout-bool"),
        pytest.param(
            {"release_timeout": float("nan")},
            "release_timeout",
            id="release-timeout-nan",
        ),
        pytest.param(
            {"release_timeout": 10**400},
            "release_timeout",
            id="release-timeout-overflow",
        ),
        pytest.param(
            {"renew_retry_delays": [1.0, 2.0]},
            "renew_retry_delays",
            id="retry-delays-list",
        ),
        pytest.param(
            {"renew_retry_delays": "123"},
            "renew_retry_delays",
            id="retry-delays-str",
        ),
        pytest.param(
            {"renew_retry_delays": None},
            "renew_retry_delays",
            id="retry-delays-none",
        ),
        pytest.param(
            {"renew_retry_delays": (1.0, -0.1)},
            "renew_retry_delays",
            id="retry-delays-negative",
        ),
        pytest.param(
            {"renew_retry_delays": (True,)},
            "renew_retry_delays",
            id="retry-delays-bool",
        ),
        pytest.param(
            {"renew_retry_delays": (float("inf"),)},
            "renew_retry_delays",
            id="retry-delays-inf",
        ),
        pytest.param(
            {"renew_retry_delays": (10**400,)},
            "renew_retry_delays",
            id="retry-delays-overflow",
        ),
        pytest.param(
            {"renew_retry_delays": ("1.0",)},
            "renew_retry_delays",
            id="retry-delays-str-elem",
        ),
        pytest.param({"sleep": None}, "sleep", id="sleep-none"),
        pytest.param({"sleep": 123}, "sleep", id="sleep-int"),
    ],
)
def test_lease_hold_policy_rejects_invalid_values(
    request: pytest.FixtureRequest,
    kwargs: dict[str, object],
    expected_field: str,
) -> None:
    """Invalid `LeaseHoldPolicy` arguments fail fast with `InvalidArgumentError`."""
    with pytest.raises(InvalidArgumentError) as exc_info:
        LeaseHoldPolicy(**kwargs)  # type: ignore[arg-type]
    assert expected_field in str(exc_info.value)
    assert (
        error_view(exc_info.value)
        == snapshot(
            {
                "renew-interval-zero": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_interval must be a positive finite number.
cause| None
""",
                "renew-interval-negative": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_interval must be a positive finite number.
cause| None
""",
                "renew-interval-bool": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_interval must be a positive finite number.
cause| None
""",
                "renew-interval-nan": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_interval must be a positive finite number.
cause| None
""",
                "renew-interval-inf": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_interval must be a positive finite number.
cause| None
""",
                "renew-interval-overflow": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_interval must be a positive finite number.
cause| OverflowError
""",
                "renew-interval-str": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_interval must be a positive finite number.
cause| None
""",
                "attempt-timeout-zero": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_attempt_timeout must be a positive finite
...|  number.
cause| None
""",
                "attempt-timeout-bool": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_attempt_timeout must be a positive finite
...|  number.
cause| None
""",
                "attempt-timeout-neg-inf": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_attempt_timeout must be a positive finite
...|  number.
cause| None
""",
                "attempt-timeout-overflow": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_attempt_timeout must be a positive finite
...|  number.
cause| OverflowError
""",
                "release-timeout-zero": """\
raised| InvalidArgumentError: LeaseHoldPolicy.release_timeout must be a positive finite number.
cause| None
""",
                "release-timeout-negative": """\
raised| InvalidArgumentError: LeaseHoldPolicy.release_timeout must be a positive finite number.
cause| None
""",
                "release-timeout-bool": """\
raised| InvalidArgumentError: LeaseHoldPolicy.release_timeout must be a positive finite number.
cause| None
""",
                "release-timeout-nan": """\
raised| InvalidArgumentError: LeaseHoldPolicy.release_timeout must be a positive finite number.
cause| None
""",
                "release-timeout-overflow": """\
raised| InvalidArgumentError: LeaseHoldPolicy.release_timeout must be a positive finite number.
cause| OverflowError
""",
                "retry-delays-list": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_retry_delays must be a tuple of
...|  non-negative finite numbers.
cause| None
""",
                "retry-delays-str": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_retry_delays must be a tuple of
...|  non-negative finite numbers.
cause| None
""",
                "retry-delays-none": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_retry_delays must be a tuple of
...|  non-negative finite numbers.
cause| None
""",
                "retry-delays-negative": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_retry_delays[1] must be a non-negative
...|  finite number.
cause| None
""",
                "retry-delays-bool": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_retry_delays[0] must be a non-negative
...|  finite number.
cause| None
""",
                "retry-delays-inf": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_retry_delays[0] must be a non-negative
...|  finite number.
cause| None
""",
                "retry-delays-overflow": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_retry_delays[0] must be a non-negative
...|  finite number.
cause| OverflowError
""",
                "retry-delays-str-elem": """\
raised| InvalidArgumentError: LeaseHoldPolicy.renew_retry_delays[0] must be a non-negative
...|  finite number.
cause| None
""",
                "sleep-none": """\
raised| InvalidArgumentError: LeaseHoldPolicy.sleep must be callable.
cause| None
""",
                "sleep-int": """\
raised| InvalidArgumentError: LeaseHoldPolicy.sleep must be callable.
cause| None
""",
            }
        )[case_name(request)]
    )


async def test_held_lease_has_strictly_four_readonly_properties_and_no_methods(
    respx2_router: respx2.MockRouter,
) -> None:
    """`HeldLease` exposes strictly four read-only properties and no public methods."""
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "idle", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    policy = LeaseHoldPolicy(sleep=fake_sleep)

    async with (
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
        client.hold_lease(
            VALID_UUIDV7,
            "consumer-1",
            task_group=tg,
            initial_expires_at=EXPIRES_AT,
            policy=policy,
        ) as held,
    ):
        assert isinstance(held, HeldLease)
        public_names = sorted(name for name in dir(held) if not name.startswith("_"))
        assert public_names == ["consumer_id", "expires_at", "lease_id", "release_result"]
        for name in public_names:
            assert not callable(getattr(held, name))
        assert not hasattr(held, "ack")
        assert not hasattr(held, "nack")
        assert not hasattr(held, "release")
        assert held.lease_id == LeaseId(VALID_UUIDV7)
        assert held.consumer_id == "consumer-1"
        assert held.expires_at == EXPIRES_AT
        assert held.release_result is None
        with pytest.raises(AttributeError):
            held.lease_id = LeaseId(OTHER_UUIDV7)  # type: ignore[misc]
        with pytest.raises(AttributeError):
            held.consumer_id = "other"  # type: ignore[misc]
        with pytest.raises(AttributeError):
            held.expires_at = 0  # type: ignore[misc]
        with pytest.raises(AttributeError):
            held.release_result = None  # type: ignore[misc]
        with pytest.raises(AttributeError):
            del held.expires_at
        with pytest.raises(AttributeError):
            held.extra = 1  # type: ignore[attr-defined]

    assert held.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(VALID_UUIDV7),
    )


def test_lease_lost_and_release_error_hierarchy_invariants_and_pickle() -> None:
    """`LeaseLostError` and `LeaseReleaseError` obey hierarchy, invariants, and pickle."""
    assert issubclass(LeaseLostError, PachinkoError)
    assert not issubclass(LeaseLostError, (RefusalError, TransportError))
    assert issubclass(LeaseReleaseError, PachinkoError)
    assert not issubclass(LeaseReleaseError, (RefusalError, TransportError))

    lease_id = LeaseId(VALID_UUIDV7)
    cause = LeaseNotActiveError(
        status_code=HTTPStatus.CONFLICT,
        code="lease_not_active",
        message="lease expired",
    )
    lost = LeaseLostError(lease_id, "consumer-1", cause)
    lost.add_note("secondary note")
    assert lost.lease_id == lease_id
    assert lost.consumer_id == "consumer-1"
    assert lost.cause is cause

    for round_tripped in (copy.copy(lost), pickle.loads(pickle.dumps(lost))):  # noqa: S301 -- local pickle round-trip test.
        assert isinstance(round_tripped, LeaseLostError)
        assert round_tripped.lease_id == lease_id
        assert round_tripped.consumer_id == "consumer-1"
        assert isinstance(round_tripped.cause, LeaseNotActiveError)
        assert round_tripped.__notes__ == ["secondary note"]

    rel_failed = LeaseReleaseError(lease_id, "consumer-1", cause, timed_out=False)
    rel_failed.add_note("release note")
    assert rel_failed.lease_id == lease_id
    assert rel_failed.consumer_id == "consumer-1"
    assert rel_failed.cause is cause
    assert rel_failed.timed_out is False

    rel_timeout = LeaseReleaseError(lease_id, "consumer-1", None, timed_out=True)
    assert rel_timeout.lease_id == lease_id
    assert rel_timeout.consumer_id == "consumer-1"
    assert rel_timeout.cause is None
    assert rel_timeout.timed_out is True

    for original in (rel_failed, rel_timeout):
        for round_tripped in (copy.copy(original), pickle.loads(pickle.dumps(original))):  # noqa: S301 -- local pickle round-trip test.
            assert isinstance(round_tripped, LeaseReleaseError)
            assert round_tripped.lease_id == original.lease_id
            assert round_tripped.consumer_id == original.consumer_id
            assert round_tripped.timed_out is original.timed_out
            assert type(round_tripped.cause) is type(original.cause)
            assert getattr(round_tripped, "__notes__", []) == getattr(original, "__notes__", [])

    # Constructor invariant checks (N7).
    bad_lost_cases: tuple[tuple[object, object, object], ...] = (
        (VALID_UUIDV7, "consumer-1", cause),
        (lease_id, "", cause),
        (lease_id, "bad\ud800", cause),
        (lease_id, "consumer-1", None),
        (lease_id, "consumer-1", "not an exception"),
        (lease_id, "consumer-1", KeyboardInterrupt("base")),
    )
    for bad_lid, bad_cid, bad_cause in bad_lost_cases:
        with pytest.raises(InvalidArgumentError):
            LeaseLostError(
                cast("LeaseId", bad_lid),
                cast("str", bad_cid),
                cast("Exception", bad_cause),
            )

    bad_release_cases: tuple[tuple[object, object, object, object], ...] = (
        (VALID_UUIDV7, "consumer-1", None, True),
        (lease_id, "", None, True),
        (lease_id, "bad\ud800", None, True),
        (lease_id, "consumer-1", None, 1),
        (lease_id, "consumer-1", cause, 0),
        (lease_id, "consumer-1", None, None),
        (lease_id, "consumer-1", cause, True),
        (lease_id, "consumer-1", None, False),
        (lease_id, "consumer-1", "not an exception", False),
        (lease_id, "consumer-1", KeyboardInterrupt("base"), False),
    )
    for bad_lid, bad_cid, bad_cause, bad_timed_out in bad_release_cases:
        with pytest.raises(InvalidArgumentError):
            LeaseReleaseError(
                cast("LeaseId", bad_lid),
                cast("str", bad_cid),
                cast("Exception | None", bad_cause),
                timed_out=cast("bool", bad_timed_out),
            )

    assert error_view(lost) == snapshot("""\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost: LeaseNotActiveError: 409 lease_not_active: lease expired
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| LeaseNotActiveError('409 lease_not_active: lease expired')
cause| None
""")
    assert error_view(rel_failed) == snapshot("""\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') failed: LeaseNotActiveError: 409 lease_not_active: lease expired
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| LeaseNotActiveError('409 lease_not_active: lease expired')
timed_out| False
cause| None
""")
    assert error_view(rel_timeout) == snapshot("""\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') timed out.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| None
timed_out| True
cause| None
""")


async def test_hold_lease_call_is_plain_def_and_raises_nothing_until_aenter() -> None:
    """`hold_lease` is a plain `def`; calling it raises nothing until `__aenter__`."""
    assert not inspect.iscoroutinefunction(PachinkoClient.hold_lease)
    sig = inspect.signature(PachinkoClient.hold_lease)
    params = list(sig.parameters.values())
    assert [p.name for p in params] == [
        "self",
        "lease_id",
        "consumer_id",
        "task_group",
        "initial_expires_at",
        "policy",
    ]
    assert params[1].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert params[2].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert params[3].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[4].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[4].default is None
    assert params[5].kind is inspect.Parameter.KEYWORD_ONLY
    assert params[5].default is DEFAULT_LEASE_HOLD_POLICY

    unentered = PachinkoClient(BASE_URL)
    async with anyio.create_task_group() as tg:
        # Calling hold_lease with a NEW client and invalid arguments raises nothing on call.
        cm_closed = unentered.hold_lease(
            "not-a-uuid",
            "",
            task_group=tg,
            initial_expires_at=-1,
            policy=cast("LeaseHoldPolicy", None),
        )
        with pytest.raises(ClientClosedError):
            await cm_closed.__aenter__()

        async with PachinkoClient(BASE_URL) as client:
            cm_bad = client.hold_lease(
                "not-a-uuid",
                "",
                task_group=tg,
                initial_expires_at=-1,
                policy=cast("LeaseHoldPolicy", None),
            )
            with pytest.raises(InvalidArgumentError):
                await cm_bad.__aenter__()


async def test_aenter_validation_order_and_invalid_arguments(
    respx2_router: respx2.MockRouter,
) -> None:
    """`ClientClosedError` precedes argument checks; bad args fail before starting any task."""
    async with anyio.create_task_group() as tg:
        # NEW client -> ClientClosedError even with bad args.
        new_client = PachinkoClient(BASE_URL)
        with pytest.raises(ClientClosedError) as closed_new:
            async with new_client.hold_lease("bad", "", task_group=tg):
                pytest.fail("body must not run")
        assert error_view(closed_new.value) == snapshot("""\
raised| ClientClosedError: PachinkoClient must be entered as an async context manager and not
...|  closed.
cause| None
""")

        # CLOSED owned client -> ClientClosedError even with bad args.
        exited_client = PachinkoClient(BASE_URL)
        async with exited_client:
            pass
        with pytest.raises(ClientClosedError):
            async with exited_client.hold_lease("bad", "", task_group=tg):
                pytest.fail("body must not run")

        # Closed caller-supplied httpx2.AsyncClient -> ClientClosedError even with bad args.
        supplied = httpx2.AsyncClient()
        async with PachinkoClient(BASE_URL, http_client=supplied) as wrapped:
            await supplied.aclose()
            with pytest.raises(ClientClosedError):
                async with wrapped.hold_lease("bad", "", task_group=tg):
                    pytest.fail("body must not run")

        # Open client validates lease_id, consumer_id, initial_expires_at, and policy before start.
        async with PachinkoClient(BASE_URL) as client:
            for bad_lease_id in (
                "",
                VALID_UUIDV7.upper(),
                "01960C90-7c4e-7b2a-9a1b-1234567890ab",
                VALID_UUIDV7.replace("-", ""),
                "zzzzzzzz-zzzz-zzzz-zzzz-zzzzzzzzzzzz",
                f"{VALID_UUIDV7}\n",
                123,
                None,
            ):
                with pytest.raises(InvalidArgumentError):
                    async with client.hold_lease(
                        cast("str", bad_lease_id),
                        "consumer-1",
                        task_group=tg,
                    ):
                        pytest.fail("body must not run")

            for bad_consumer_id in ("", "bad\ud800", 123, None):
                with pytest.raises(InvalidArgumentError):
                    async with client.hold_lease(
                        VALID_UUIDV7,
                        cast("str", bad_consumer_id),
                        task_group=tg,
                    ):
                        pytest.fail("body must not run")

            for bad_expires_at in (-1, True, False, 1.5, "100"):
                with pytest.raises(InvalidArgumentError):
                    async with client.hold_lease(
                        VALID_UUIDV7,
                        "consumer-1",
                        task_group=tg,
                        initial_expires_at=cast("int", bad_expires_at),
                    ):
                        pytest.fail("body must not run")

            for bad_policy in (None, {}, object()):
                with pytest.raises(InvalidArgumentError):
                    async with client.hold_lease(
                        VALID_UUIDV7,
                        "consumer-1",
                        task_group=tg,
                        policy=cast("LeaseHoldPolicy", bad_policy),
                    ):
                        pytest.fail("body must not run")

    assert respx2_router.calls.call_count == 0


def test_cli_has_no_hold_lease_command() -> None:
    """The CLI registers no held-lease command and `tach.toml` excludes all five helper names."""
    command_names = {cmd.name for cmd in cli_app.registered_commands}
    assert "hold-lease" not in command_names
    assert "hold_lease" not in command_names

    tach_cfg = tomllib.loads((REPO_ROOT / "tach.toml").read_text(encoding="utf-8"))
    exposed = set(tach_cfg["interfaces"][0]["expose"])
    helper_names = {
        "DEFAULT_LEASE_HOLD_POLICY",
        "HeldLease",
        "LeaseHoldPolicy",
        "LeaseLostError",
        "LeaseReleaseError",
    }
    assert exposed.isdisjoint(helper_names)


async def test_outer_cancellation_runs_shielded_release_and_propagates(
    respx2_router: respx2.MockRouter,
) -> None:
    """Fail-then-pass #1 (N2, N2-3, N2-4): outer cancel still completes shielded release."""
    release_entered = False
    release_completed = False

    async def _release_side_effect(_request: httpx2.Request) -> httpx2.Response:
        nonlocal release_entered, release_completed
        release_entered = True
        # Awaits a real checkpoint so unshielding ONLY the exit release block cancels
        # release deterministically on both asyncio and trio while shielded passes instantly.
        await anyio.lowlevel.checkpoint()
        release_completed = True
        return _release_response(VALID_UUIDV7, "queued")

    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").mock(
        side_effect=_release_side_effect,
    )
    fake_sleep = _FakeSleep()
    policy = LeaseHoldPolicy(sleep=fake_sleep)
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):
        with anyio.CancelScope() as outer:
            wd.watch_scope(outer)
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=policy,
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                outer.cancel()
                await anyio.lowlevel.checkpoint()
                pytest.fail("outer cancellation must cancel the body")

    assert not wd.fired
    assert outer.cancelled_caught is True
    assert release_entered is True
    assert release_completed is True
    assert release_route.call_count == 1
    assert held_ref is not None
    assert held_ref.release_result == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(VALID_UUIDV7),
    )
    assert fake_sleep.active == 0


async def test_renew_lease_not_active_cancels_body_skips_release_and_raises_lease_lost(
    respx2_router: respx2.MockRouter,
) -> None:
    """Fail-then-pass #2 (A2, N2-3): 409 `lease_not_active` cancels body, skips release."""
    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
        HTTPStatus.CONFLICT,
        json={"error": "lease_not_active", "message": "lease expired"},
    )
    fake_sleep = _FakeSleep()
    policy = LeaseHoldPolicy(sleep=fake_sleep)
    body_gate = anyio.Event()
    body_cancelled = False
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[body_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            nonlocal body_cancelled, held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=policy,
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                fake_sleep.release(0)
                try:
                    await body_gate.wait()
                except anyio.get_cancelled_exc_class():
                    body_cancelled = True
                    raise

        with pytest.raises(LeaseLostError) as exc_info:
            await _run()

    assert not wd.fired
    assert body_cancelled is True
    assert renew_route.call_count == 1
    assert respx2_router.calls.call_count == 1
    assert fake_sleep.delays == [DEFAULT_RENEW_INTERVAL]
    assert fake_sleep.active == 0
    assert held_ref is not None
    assert held_ref.release_result is None
    err = exc_info.value
    assert err.lease_id == LeaseId(VALID_UUIDV7)
    assert err.consumer_id == "consumer-1"
    assert isinstance(err.cause, LeaseNotActiveError)
    assert err.__cause__ is err.cause
    assert error_view(err) == snapshot("""\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost: LeaseNotActiveError: 409 lease_not_active: lease expired
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| LeaseNotActiveError('409 lease_not_active: lease expired')
cause| LeaseNotActiveError
""")
