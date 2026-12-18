# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for `PachinkoClient.hold_lease`, `LeaseHoldPolicy`, `HeldLease`, and helper errors."""

import copy
import inspect
import io
import json
import pickle
import time
import tomllib
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError, dataclass, replace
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
    BadRequestError,
    BodyTooLargeError,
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
    ProtocolError,
    RefusalError,
    ReleaseResult,
    RequestTimeoutError,
    TransportError,
    TransportTimeoutError,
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
# Tiny real deadline used ONLY where `anyio.move_on_after` must actually expire.
TINY_TIMEOUT_SECONDS = 0.03
MAX_BOUNDED_ELAPSED_SECONDS = 1.0
DEFAULT_RENEW_INTERVAL = 30.0
DEFAULT_RENEW_ATTEMPT_TIMEOUT = 10.0
DEFAULT_RENEW_RETRY_DELAYS = (1.0, 2.0, 4.0, 8.0, 16.0)
DEFAULT_RELEASE_TIMEOUT = 5.0
TWO_CALLS = 2
THREE_CALLS = 3
FOUR_CALLS = 4
SIX_CALLS = 6
TWO_NOTES = 2
_ALLOWED_PICKLE_MODULES = frozenset(
    {
        "pachinko_client._codecs",
        "pachinko_client._errors",
        "pachinko_client._hold_lease",
    },
)


class _HoldLeaseErrorUnpickler(pickle.Unpickler):
    """Restricted unpickler allowing only pachinko_client codec/error/helper globals (HN4)."""

    def find_class(self, module: str, name: str) -> object:
        """Reject any pickle global outside pachinko_client's codec, error, and helper modules."""
        if module not in _ALLOWED_PICKLE_MODULES:
            msg = f"Unexpected pickle global: {module}.{name}"
            raise pickle.UnpicklingError(msg)
        return super().find_class(module, name)


def _unpickle_error(payload: bytes) -> object:
    """Unpickle an error using `_HoldLeaseErrorUnpickler` without `pickle.loads`."""
    return _HoldLeaseErrorUnpickler(io.BytesIO(payload)).load()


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
        """Wait until sleep call `index` starts, or return immediately on pass-through."""
        if self._pass_through:
            await anyio.lowlevel.checkpoint()
            return
        await self._started_event(index).wait()

    def release(self, index: int) -> None:
        """Unblock the 0-based sleep call `index`."""
        self._gate_event(index).set()

    def open_pass_through(self) -> None:
        """Unblock all current and future sleeps and `wait_started` waiters (used by watchdogs)."""
        self._pass_through = True
        for started in self._started.values():
            started.set()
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


@pytest.fixture
def respx2_cancel_router() -> Iterator[respx2.MockRouter]:
    """Isolated `respx2` router for stubs cancelled mid-await (unrecorded by respx2)."""
    with respx2.MockRouter(assert_all_called=False, assert_all_mocked=True) as router:
        yield router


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
        assert "HeldLease(" in repr(held)
        assert VALID_UUIDV7 in repr(held)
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
    assert "ReleaseResult(" in repr(held)


def _collect_error_invariant_views(
    lease_id: LeaseId,
    cause: LeaseNotActiveError,
) -> dict[str, str]:
    """Assert `LeaseLostError`/`LeaseReleaseError` constructor invariants and return views."""
    bad_lost_cases: tuple[tuple[str, object, object, object], ...] = (
        ("lost-bad-lease-id", VALID_UUIDV7, "consumer-1", cause),
        ("lost-empty-consumer", lease_id, "", cause),
        ("lost-surrogate-consumer", lease_id, "bad\ud800", cause),
        ("lost-none-cause", lease_id, "consumer-1", None),
        ("lost-str-cause", lease_id, "consumer-1", "not an exception"),
        ("lost-base-exc-cause", lease_id, "consumer-1", KeyboardInterrupt("base")),
    )
    invariant_views: dict[str, str] = {}
    for label, bad_lid, bad_cid, bad_cause in bad_lost_cases:
        with pytest.raises(InvalidArgumentError) as inv_err:
            LeaseLostError(
                cast("LeaseId", bad_lid),
                cast("str", bad_cid),
                cast("Exception", bad_cause),
            )
        assert inv_err.value.detail
        if label in {"lost-bad-lease-id", "lost-none-cause"}:
            invariant_views[label] = error_view(inv_err.value)

    bad_release_cases: tuple[tuple[str, object, object, object, object], ...] = (
        ("rel-bad-lease-id", VALID_UUIDV7, "consumer-1", None, True),
        ("rel-empty-consumer", lease_id, "", None, True),
        ("rel-surrogate-consumer", lease_id, "bad\ud800", None, True),
        ("rel-int-timed-out-1", lease_id, "consumer-1", None, 1),
        ("rel-int-timed-out-0", lease_id, "consumer-1", cause, 0),
        ("rel-none-timed-out", lease_id, "consumer-1", None, None),
        ("rel-timeout-with-cause", lease_id, "consumer-1", cause, True),
        ("rel-non-timeout-none-cause", lease_id, "consumer-1", None, False),
        ("rel-non-timeout-str-cause", lease_id, "consumer-1", "not an exception", False),
        ("rel-non-timeout-base-exc", lease_id, "consumer-1", KeyboardInterrupt("base"), False),
    )
    for label, bad_lid, bad_cid, bad_cause, bad_timed_out in bad_release_cases:
        with pytest.raises(InvalidArgumentError) as inv_err:
            LeaseReleaseError(
                cast("LeaseId", bad_lid),
                cast("str", bad_cid),
                cast("Exception | None", bad_cause),
                timed_out=cast("bool", bad_timed_out),
            )
        assert inv_err.value.detail
        if label in {
            "rel-int-timed-out-1",
            "rel-timeout-with-cause",
            "rel-non-timeout-none-cause",
        }:
            invariant_views[label] = error_view(inv_err.value)
    return invariant_views


def test_lease_lost_and_release_error_hierarchy_invariants_and_pickle() -> None:
    """`LeaseLostError` and `LeaseReleaseError` obey hierarchy, invariants, and pickle."""
    assert issubclass(LeaseLostError, PachinkoError)
    assert not issubclass(LeaseLostError, (RefusalError, TransportError))
    assert issubclass(LeaseReleaseError, PachinkoError)
    assert not issubclass(LeaseReleaseError, (RefusalError, TransportError))

    lease_id = LeaseId(VALID_UUIDV7)
    cause = LeaseNotActiveError(
        status_code=int(HTTPStatus.CONFLICT),
        code="lease_not_active",
        message="lease expired",
    )
    lost = LeaseLostError(lease_id, "consumer-1", cause)
    lost.add_note("secondary note")
    assert lost.lease_id == lease_id
    assert lost.consumer_id == "consumer-1"
    assert lost.cause is cause

    for round_tripped in (copy.copy(lost), _unpickle_error(pickle.dumps(lost))):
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
        for round_tripped in (copy.copy(original), _unpickle_error(pickle.dumps(original))):
            assert isinstance(round_tripped, LeaseReleaseError)
            assert round_tripped.lease_id == original.lease_id
            assert round_tripped.consumer_id == original.consumer_id
            assert round_tripped.timed_out is original.timed_out
            assert type(round_tripped.cause) is type(original.cause)
            assert getattr(round_tripped, "__notes__", []) == getattr(original, "__notes__", [])

    assert _collect_error_invariant_views(lease_id, cause) == snapshot(
        {
            "lost-bad-lease-id": """\
raised| InvalidArgumentError: lease_id must be a LeaseId instance.
cause| None
""",
            "lost-none-cause": """\
raised| InvalidArgumentError: cause must be an Exception instance.
cause| None
""",
            "rel-int-timed-out-1": """\
raised| InvalidArgumentError: timed_out must be a bool.
cause| None
""",
            "rel-timeout-with-cause": """\
raised| InvalidArgumentError: cause must be None when timed_out is True.
cause| None
""",
            "rel-non-timeout-none-cause": """\
raised| InvalidArgumentError: cause must be an Exception instance when timed_out is False.
cause| None
""",
        }
    )

    assert error_view(lost) == snapshot("""\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| LeaseNotActiveError('409 lease_not_active: lease expired')
cause| None
""")
    assert error_view(rel_failed) == snapshot("""\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') failed; see the cause attribute.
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


class _UnformattableMessage(str):
    """`str` subclass whose `__format__` raises (HB2-A1 / HB3 repro)."""

    __slots__ = ()

    def __format__(self, format_spec: str) -> str:
        """Always fail when formatted."""
        del format_spec
        msg = "format failed"
        raise ValueError(msg)


class _HookError(Exception):
    """Exception whose `__str__` returns a `str` subclass with a raising `__format__`."""

    def __str__(self) -> str:
        return _UnformattableMessage("hook failed")


_BadNameError: type[Exception] = type(_UnformattableMessage("BadNameError"), (Exception,), {})


def _raise_metaclass_name(_cls: type) -> str:
    msg = "metaclass __name__ failed"
    raise RuntimeError(msg)


def _reject_metaclass_name(_cls: type, _value: str) -> None:
    msg = "metaclass __name__ failed"
    raise RuntimeError(msg)


class _RaisingNameMeta(type):
    """Metaclass whose `__name__` property raises on access (HB3 repro)."""

    __name__ = property(_raise_metaclass_name, _reject_metaclass_name)


class _MetaNameError(Exception, metaclass=_RaisingNameMeta):
    """Exception whose class `__name__` property raises."""


class _HostileBaseError(BaseException):
    """`BaseException` subclass raised from a hostile `__format__` (HB3 repro)."""


class _BaseExcFormatError(Exception):
    """Exception whose `__format__` raises a `BaseException` subclass."""

    def __format__(self, format_spec: str) -> str:
        """Always raise a non-`Exception` `BaseException` when formatted."""
        del format_spec
        msg = "base format boom"
        raise _HostileBaseError(msg)


_HOSTILE_CAUSE_CASES: tuple[str, ...] = (
    "huge-int-value-error",
    "hook-str-subclass-format-error",
    "bad-name-str-subclass",
    "raising-metaclass-name",
    "format-raises-base-exception",
)


def _make_hostile_cause(case: str) -> Exception:
    """Construct one hostile `Exception` instance for HA1 / HB2-A1 / HB3 tests."""
    factories: dict[str, Callable[[], Exception]] = {
        "huge-int-value-error": lambda: ValueError(10**5000),
        "hook-str-subclass-format-error": _HookError,
        "bad-name-str-subclass": lambda: _BadNameError("bad name"),
        "raising-metaclass-name": lambda: _MetaNameError("meta name"),
        "format-raises-base-exception": lambda: _BaseExcFormatError("base format"),
    }
    return factories[case]()


@pytest.mark.parametrize("case", _HOSTILE_CAUSE_CASES)
def test_lease_lost_and_release_error_format_unprintable_causes_defensively(case: str) -> None:
    """HA1c / HB2-A1 / HB3: constructors never call `str`/`repr`/`format`/`__name__` on `cause`."""
    lease_id = LeaseId(VALID_UUIDV7)
    cause = _make_hostile_cause(case)

    lost = LeaseLostError(lease_id, "consumer-1", cause)
    assert lost.cause is cause
    assert type(lost.detail) is str
    assert str(lost) == (
        f"Lease {VALID_UUIDV7} for consumer 'consumer-1' was lost; see the cause attribute."
    )

    rel = LeaseReleaseError(lease_id, "consumer-1", cause, timed_out=False)
    assert rel.cause is cause
    assert rel.timed_out is False
    assert type(rel.detail) is str
    assert str(rel) == (
        f"Exit release for lease {VALID_UUIDV7} (consumer 'consumer-1') failed; "
        "see the cause attribute."
    )


@pytest.mark.parametrize("case", _HOSTILE_CAUSE_CASES)
async def test_unprintable_cause_in_renew_sleep_never_escapes_into_task_group(
    respx2_router: respx2.MockRouter,
    case: str,
) -> None:
    """HA1a / HB2-A1 / HB3: hostile `policy.sleep` errors stay in helper; siblings keep running."""
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "queued", "lease_id": VALID_UUIDV7},
    )
    sleep_exc = _make_hostile_cause(case)
    fake_sleep = _FakeSleep()
    fake_sleep.fail_on(0, sleep_exc, sync=False)
    body_gate = anyio.Event()
    sibling_stop = anyio.Event()
    sibling_ticks = 0

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[body_gate, sibling_stop]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _sibling() -> None:
            nonlocal sibling_ticks
            while not sibling_stop.is_set():
                sibling_ticks += 1
                await anyio.lowlevel.checkpoint()

        async def _run() -> None:
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep),
            ):
                await fake_sleep.wait_started(0)
                fake_sleep.release(0)
                await body_gate.wait()

        tg.start_soon(_sibling)
        await anyio.lowlevel.checkpoint()
        tasks_before = {task.id for task in anyio.get_running_tasks()}

        with pytest.raises(LeaseLostError) as lost_info:
            await _run()

        tasks_after = {task.id for task in anyio.get_running_tasks()}
        ticks_at_exit = sibling_ticks
        await anyio.lowlevel.checkpoint()
        await anyio.lowlevel.checkpoint()
        ticks_after_exit = sibling_ticks
        sibling_stop.set()

    assert not wd.fired
    assert lost_info.value.cause is sleep_exc
    assert lost_info.value.__cause__ is sleep_exc
    assert type(lost_info.value.detail) is str
    assert str(lost_info.value) == (
        f"Lease {VALID_UUIDV7} for consumer 'consumer-1' was lost; see the cause attribute."
    )
    assert tasks_after == tasks_before
    assert ticks_after_exit > ticks_at_exit


@pytest.mark.parametrize("case", _HOSTILE_CAUSE_CASES)
async def test_unprintable_cause_in_exit_release_never_replaces_body_exc(
    respx2_router: respx2.MockRouter,
    case: str,
) -> None:
    """HA1b / HB2-A1 / HB3: hostile exit-release errors leave `body_exc` intact with a note."""
    release_exc = _make_hostile_cause(case)

    def _release_raises_hostile(_request: httpx2.Request) -> httpx2.Response:
        raise release_exc

    respx2_router.post(f"{BASE_URL}/leases/{OTHER_UUIDV7}/release").mock(
        side_effect=_release_raises_hostile,
    )
    fake_sleep = _FakeSleep()
    body_sentinel = RuntimeError("body error must survive")

    async with (
        _watchdog(fake_sleep=fake_sleep) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            async with client.hold_lease(
                OTHER_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep),
            ):
                await fake_sleep.wait_started(0)
                raise body_sentinel

        with pytest.raises(RuntimeError, match="body error must survive") as body_info:
            await _run()

    assert not wd.fired
    assert body_info.value is body_sentinel
    notes = getattr(body_sentinel, "__notes__", [])
    assert len(notes) == 1
    assert "LeaseReleaseError" in notes[0]
    assert (
        f"Exit release for lease {OTHER_UUIDV7} (consumer 'consumer-1') failed; "
        "see the cause attribute."
    ) in notes[0]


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
    aenter_invalid_views: dict[str, str] = {}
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
                with pytest.raises(InvalidArgumentError) as exc_info:
                    async with client.hold_lease(
                        cast("str", bad_lease_id),
                        "consumer-1",
                        task_group=tg,
                    ):
                        pytest.fail("body must not run")
                assert "lease_id" in exc_info.value.detail
                if bad_lease_id == VALID_UUIDV7.upper():
                    aenter_invalid_views["bad-lease-id"] = error_view(exc_info.value)

            for bad_consumer_id in ("", "bad\ud800", 123, None):
                with pytest.raises(InvalidArgumentError) as exc_info:
                    async with client.hold_lease(
                        VALID_UUIDV7,
                        cast("str", bad_consumer_id),
                        task_group=tg,
                    ):
                        pytest.fail("body must not run")
                assert "consumer_id" in exc_info.value.detail
                if bad_consumer_id == "":
                    aenter_invalid_views["empty-consumer-id"] = error_view(exc_info.value)

            for bad_expires_at in (-1, True, False, 1.5, "100"):
                with pytest.raises(InvalidArgumentError) as exc_info:
                    async with client.hold_lease(
                        VALID_UUIDV7,
                        "consumer-1",
                        task_group=tg,
                        initial_expires_at=cast("int", bad_expires_at),
                    ):
                        pytest.fail("body must not run")
                assert "initial_expires_at" in exc_info.value.detail
                if bad_expires_at == -1:
                    aenter_invalid_views["negative-expires-at"] = error_view(exc_info.value)
                elif bad_expires_at is True:
                    aenter_invalid_views["bool-expires-at"] = error_view(exc_info.value)

            for bad_policy in (None, {}, object()):
                with pytest.raises(InvalidArgumentError) as exc_info:
                    async with client.hold_lease(
                        VALID_UUIDV7,
                        "consumer-1",
                        task_group=tg,
                        policy=cast("LeaseHoldPolicy", bad_policy),
                    ):
                        pytest.fail("body must not run")
                assert "policy" in exc_info.value.detail
                if bad_policy is None:
                    aenter_invalid_views["none-policy"] = error_view(exc_info.value)

    assert aenter_invalid_views == snapshot(
        {
            "bad-lease-id": """\
raised| InvalidArgumentError: lease_id must be a 36-character hyphenated lower-case UUID.
cause| None
""",
            "empty-consumer-id": """\
raised| InvalidArgumentError: consumer_id must not be empty.
cause| None
""",
            "negative-expires-at": """\
raised| InvalidArgumentError: initial_expires_at must be >= 0.
cause| None
""",
            "bool-expires-at": """\
raised| InvalidArgumentError: initial_expires_at must be a non-negative int or None.
cause| None
""",
            "none-policy": """\
raised| InvalidArgumentError: policy must be a LeaseHoldPolicy instance.
cause| None
""",
        }
    )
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
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| LeaseNotActiveError('409 lease_not_active: lease expired')
cause| LeaseNotActiveError
""")


async def test_startup_abort_already_cancelled_caller_runs_no_body_and_sends_no_release(
    respx2_router: respx2.MockRouter,
) -> None:
    """Already-cancelled caller aborts startup before body runs and sends no release."""
    fake_sleep = _FakeSleep()
    policy = LeaseHoldPolicy(sleep=fake_sleep)
    body_ran = False

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as tg:
        tasks_before = {task.id for task in anyio.get_running_tasks()}
        with anyio.CancelScope() as outer:
            outer.cancel()
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=policy,
            ):
                body_ran = True
        tasks_after = {task.id for task in anyio.get_running_tasks()}

    assert outer.cancelled_caught is True
    assert body_ran is False
    assert respx2_router.calls.call_count == 0
    assert fake_sleep.delays == []
    assert fake_sleep.active == 0
    assert tasks_after == tasks_before


async def test_startup_abort_closed_task_group_propagates_runtime_error_and_sends_no_release(
    respx2_router: respx2.MockRouter,
) -> None:
    """Closed `task_group` fails startup with `RuntimeError`, skipping body and release."""
    fake_sleep = _FakeSleep()
    policy = LeaseHoldPolicy(sleep=fake_sleep)
    async with anyio.create_task_group() as closed_tg:
        pass

    async with PachinkoClient(BASE_URL) as client:

        async def _enter() -> None:
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=closed_tg,
                policy=policy,
            ):
                pytest.fail("body must not run")

        with pytest.raises(RuntimeError):
            await _enter()

    assert respx2_router.calls.call_count == 0
    assert fake_sleep.delays == []


async def test_delayed_shield_keeps_renewing_while_body_drains_under_cancelled_task_group(
    respx2_router: respx2.MockRouter,
) -> None:
    """Delayed shielding keeps renewals alive while body drains inside a cancelled task group."""
    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
        HTTPStatus.OK,
        json={"expires_at": EXPIRES_AT + 10_000},
    )
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "queued", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    policy = LeaseHoldPolicy(sleep=fake_sleep)
    held_ref: HeldLease | None = None
    observed_expiry_during_drain: int | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):
        wd.watch_scope(tg.cancel_scope)
        async with client.hold_lease(
            VALID_UUIDV7,
            "consumer-1",
            task_group=tg,
            initial_expires_at=EXPIRES_AT,
            policy=policy,
        ) as held:
            held_ref = held
            await fake_sleep.wait_started(0)
            with anyio.CancelScope(shield=True):
                tg.cancel_scope.cancel()
                # Background renewal stays shielded and completes while tg is cancelled.
                fake_sleep.release(0)
                await fake_sleep.wait_started(1)
                observed_expiry_during_drain = held.expires_at
            await anyio.lowlevel.checkpoint()
            pytest.fail("outer task_group cancellation must propagate after shielded drain")

    assert not wd.fired
    assert tg.cancel_scope.cancelled_caught is True
    assert observed_expiry_during_drain == EXPIRES_AT + 10_000
    assert renew_route.call_count == 1
    assert release_route.call_count == 1
    assert fake_sleep.delays == [DEFAULT_RENEW_INTERVAL, DEFAULT_RENEW_INTERVAL]
    assert fake_sleep.active == 0
    assert held_ref is not None
    assert held_ref.expires_at == EXPIRES_AT + 10_000
    assert held_ref.release_result == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(VALID_UUIDV7),
    )


@dataclass(frozen=True, slots=True)
class _NormalHoldCase:
    lease_arg: LeaseId | str
    use_supplied: bool
    base_url: str
    pocket_wire: str
    expected_fate: PocketFate
    initial_expires_at: int | None
    consumer_id: str


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _NormalHoldCase(
                lease_arg=VALID_UUIDV7,
                use_supplied=False,
                base_url=BASE_URL,
                pocket_wire="queued",
                expected_fate=PocketFate.QUEUED,
                initial_expires_at=None,
                consumer_id="consumer-1",
            ),
            id="str-owned-queued-none",
        ),
        pytest.param(
            _NormalHoldCase(
                lease_arg=LeaseId(VALID_UUIDV7),
                use_supplied=True,
                base_url=f"{BASE_URL}/api/v1/",
                pocket_wire="idle",
                expected_fate=PocketFate.IDLE,
                initial_expires_at=0,
                consumer_id="consumer/é ü",
            ),
            id="leaseid-supplied-prefix-idle-zero",
        ),
        pytest.param(
            _NormalHoldCase(
                lease_arg=LeaseId(OTHER_UUIDV7),
                use_supplied=False,
                base_url=f"{BASE_URL}/nested",
                pocket_wire="queued",
                expected_fate=PocketFate.QUEUED,
                initial_expires_at=EXPIRES_AT,
                consumer_id="consumer-2",
            ),
            id="leaseid-owned-prefix-queued-positive",
        ),
    ],
)
async def test_normal_return_renews_multiple_times_and_releases_once_on_exit(
    respx2_router: respx2.MockRouter,
    case: _NormalHoldCase,
) -> None:
    """Normal return sleeps `renew_interval` first, renews repeatedly, and releases once."""
    lease_str = case.lease_arg.value if isinstance(case.lease_arg, LeaseId) else case.lease_arg
    canonical_base = case.base_url.rstrip("/")
    renew_route = respx2_router.post(f"{canonical_base}/leases/{lease_str}/renew").mock(
        side_effect=[
            _renew_response(EXPIRES_AT + 1_000),
            _renew_response(EXPIRES_AT + 2_000),
        ],
    )
    release_route = respx2_router.post(f"{canonical_base}/leases/{lease_str}/release").respond(
        HTTPStatus.OK,
        json={"pocket": case.pocket_wire, "lease_id": lease_str},
    )
    fake_sleep = _FakeSleep()
    custom_interval = 7.5
    policy = LeaseHoldPolicy(renew_interval=custom_interval, sleep=fake_sleep)

    supplied = httpx2.AsyncClient() if case.use_supplied else None
    try:
        async with (
            PachinkoClient(case.base_url, http_client=supplied) as client,
            anyio.create_task_group() as tg,
            client.hold_lease(
                case.lease_arg,
                case.consumer_id,
                task_group=tg,
                initial_expires_at=case.initial_expires_at,
                policy=policy,
            ) as held,
        ):
            assert held.lease_id == LeaseId(lease_str)
            assert held.consumer_id == case.consumer_id
            assert held.expires_at == case.initial_expires_at
            assert held.release_result is None
            # Must sleep `renew_interval` before the first renew (never derived from expiry).
            await fake_sleep.wait_started(0)
            assert renew_route.call_count == 0
            fake_sleep.release(0)
            await fake_sleep.wait_started(1)
            assert held.expires_at == EXPIRES_AT + 1_000
            fake_sleep.release(1)
            await fake_sleep.wait_started(TWO_CALLS)
            assert held.expires_at == EXPIRES_AT + 2_000
            assert held.release_result is None
    finally:
        if supplied is not None:
            await supplied.aclose()

    assert renew_route.call_count == TWO_CALLS
    assert release_route.call_count == 1
    assert fake_sleep.delays == [custom_interval, custom_interval, custom_interval]
    assert fake_sleep.active == 0
    assert held.release_result == ReleaseResult(
        pocket=case.expected_fate,
        lease_id=LeaseId(lease_str),
    )
    for call in (*renew_route.calls, *release_route.calls):
        assert json.loads(call.request.content.decode("utf-8")) == {
            "consumer_id": case.consumer_id,
        }


async def test_normal_return_before_first_interval_skips_renew_and_releases_once(
    respx2_router: respx2.MockRouter,
) -> None:
    """Returning before the first `renew_interval` sends zero renews and one release."""
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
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
            policy=policy,
        ) as held,
    ):
        await fake_sleep.wait_started(0)

    assert release_route.call_count == 1
    assert respx2_router.calls.call_count == 1
    assert fake_sleep.delays == [DEFAULT_RENEW_INTERVAL]
    assert fake_sleep.active == 0
    assert held.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(VALID_UUIDV7),
    )


async def test_uuidv4_lease_id_reaches_service_and_maps_409_lease_not_active(
    respx2_router: respx2.MockRouter,
) -> None:
    """UUIDv4 passes client shape checks and receives `409 lease_not_active` on renew/release."""
    # Subcase (a): renew answers 409 lease_not_active -> LeaseLostError, release skipped.
    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV4}/renew").respond(
        HTTPStatus.CONFLICT,
        json={"error": "lease_not_active", "message": "lease not active"},
    )
    fake_sleep_a = _FakeSleep()
    body_gate = anyio.Event()

    async with (
        _watchdog(fake_sleep=fake_sleep_a, events=[body_gate]) as wd_a,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run_renew() -> None:
            async with client.hold_lease(
                VALID_UUIDV4,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep_a),
            ):
                await fake_sleep_a.wait_started(0)
                fake_sleep_a.release(0)
                await body_gate.wait()

        with pytest.raises(LeaseLostError) as lost_info:
            await _run_renew()

    assert not wd_a.fired
    assert renew_route.call_count == 1
    assert respx2_router.calls.call_count == 1
    assert lost_info.value.lease_id == LeaseId(VALID_UUIDV4)
    assert isinstance(lost_info.value.cause, LeaseNotActiveError)

    # Subcase (b): normal exit release answers 409 lease_not_active -> LeaseReleaseError.
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV4}/release").respond(
        HTTPStatus.CONFLICT,
        json={"error": "lease_not_active", "message": "lease not active"},
    )
    fake_sleep_b = _FakeSleep()

    async with (
        _watchdog(fake_sleep=fake_sleep_b) as wd_b,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run_release() -> None:
            async with client.hold_lease(
                VALID_UUIDV4,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep_b),
            ):
                await fake_sleep_b.wait_started(0)

        with pytest.raises(LeaseReleaseError) as release_info:
            await _run_release()

    assert not wd_b.fired
    assert release_route.call_count == 1
    assert release_info.value.lease_id == LeaseId(VALID_UUIDV4)
    assert release_info.value.timed_out is False
    assert isinstance(release_info.value.cause, LeaseNotActiveError)


async def test_body_exception_runs_release_and_propagates_unchanged(
    respx2_router: respx2.MockRouter,
) -> None:
    """Precedence row 5: body exception runs release and propagates exact instance unwrapped."""
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "queued", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    sentinel = ValueError("body boom")
    held_ref: HeldLease | None = None

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as tg:

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep),
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                raise sentinel

        with pytest.raises(ValueError, match="body boom") as exc_info:
            await _run()

    assert exc_info.value is sentinel
    assert getattr(sentinel, "__notes__", []) == []
    assert release_route.call_count == 1
    assert held_ref is not None
    assert held_ref.release_result == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(VALID_UUIDV7),
    )
    assert fake_sleep.active == 0


async def test_caller_raised_exception_group_propagates_unchanged(
    respx2_router: respx2.MockRouter,
) -> None:
    """A caller-raised `ExceptionGroup` propagates unchanged with no extra wrapping."""
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "idle", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    caller_group = ExceptionGroup("caller-group", [ValueError("a"), KeyError("b")])

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as tg:

        async def _run() -> None:
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep),
            ):
                await fake_sleep.wait_started(0)
                raise caller_group

        with pytest.raises(ExceptionGroup) as exc_info:
            await _run()

    assert exc_info.value is caller_group
    assert release_route.call_count == 1
    assert fake_sleep.active == 0


def _setup_mixed_group_routes(
    router: respx2.MockRouter,
    mode: str,
) -> tuple[respx2.Route, respx2.Route | None]:
    """Configure renew and release routes for one mixed `BaseExceptionGroup` mode."""
    if mode in {"explicit-409-skip", "inner-task-group-409"}:
        renew_route = router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
            HTTPStatus.CONFLICT,
            json={"error": "lease_not_active", "message": "lease expired"},
        )
        return renew_route, None
    renew_route = router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
        HTTPStatus.SERVICE_UNAVAILABLE,
        json={"error": "not_ready", "message": "draining"},
    )
    release_ok = mode == "explicit-503-release-ok"
    release_route = router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK if release_ok else HTTPStatus.SERVICE_UNAVAILABLE,
        json=(
            {"pocket": "queued", "lease_id": VALID_UUIDV7}
            if release_ok
            else {"error": "not_ready", "message": "still draining"}
        ),
    )
    return renew_route, release_route


@dataclass(frozen=True, slots=True)
class _MixedGroupRun:
    mode: str
    client: PachinkoClient
    tg: anyio.abc.TaskGroup
    fake_sleep: _FakeSleep
    body_gate: anyio.Event
    child_ready: anyio.Event


async def _run_mixed_group_body(run: _MixedGroupRun, held_box: list[HeldLease]) -> None:
    """Trigger `body_scope` cancellation and exit with a mixed `BaseExceptionGroup`."""
    cancelled_cls = anyio.get_cancelled_exc_class()
    async with run.client.hold_lease(
        VALID_UUIDV7,
        "consumer-1",
        task_group=run.tg,
        policy=LeaseHoldPolicy(sleep=run.fake_sleep),
    ) as held:
        held_box.append(held)
        if run.mode == "inner-task-group-409":
            async with anyio.create_task_group() as inner_tg:

                async def _child() -> None:
                    run.child_ready.set()
                    try:
                        await run.body_gate.wait()
                    except cancelled_cls:
                        msg = "body boom"
                        raise ValueError(msg) from None

                inner_tg.start_soon(_child)
                await run.child_ready.wait()
                await run.fake_sleep.wait_started(0)
                run.fake_sleep.release(0)
                await run.body_gate.wait()
            return
        await run.fake_sleep.wait_started(0)
        run.fake_sleep.release(0)
        try:
            await run.body_gate.wait()
        except cancelled_cls as cancelled:
            group_msg = "mixed"
            raise BaseExceptionGroup(group_msg, [cancelled, ValueError("body boom")]) from None


def _assert_mixed_group_release_outcome(
    mode: str,
    *,
    router: respx2.MockRouter,
    release_route: respx2.Route | None,
    held: HeldLease,
    notes: Sequence[str],
) -> None:
    """Verify release calls, `held.release_result`, and attached notes for one mixed-group mode."""
    assert any("LeaseLostError" in note for note in notes)
    if mode == "explicit-503-release-ok":
        assert release_route is not None
        assert release_route.call_count == 1
        assert len(notes) == 1
        assert held.release_result == ReleaseResult(
            pocket=PocketFate.QUEUED,
            lease_id=LeaseId(VALID_UUIDV7),
        )
    elif mode == "explicit-503-release-fail":
        assert release_route is not None
        assert release_route.call_count == 1
        assert len(notes) == TWO_NOTES
        assert any("LeaseReleaseError" in note for note in notes)
        assert held.release_result is None
    else:
        assert router.calls.call_count == 1
        assert len(notes) == 1
        assert held.release_result is None


@pytest.mark.parametrize(
    "mode",
    [
        pytest.param("explicit-409-skip", id="explicit-409-skip"),
        pytest.param("explicit-503-release-ok", id="explicit-503-release-ok"),
        pytest.param("explicit-503-release-fail", id="explicit-503-release-fail"),
        pytest.param("inner-task-group-409", id="inner-task-group-409"),
    ],
)
async def test_mixed_base_exception_group_runs_cleanup_and_propagates_stripped_remainder(
    respx2_router: respx2.MockRouter,
    mode: str,
) -> None:
    """N1/A2-1/N2-1.1/1.2: mixed `BaseExceptionGroup` strips `Cancelled`, runs cleanup, notes."""
    renew_route, release_route = _setup_mixed_group_routes(respx2_router, mode)
    fake_sleep = _FakeSleep()
    body_gate = anyio.Event()
    child_ready = anyio.Event()
    sibling_stop = anyio.Event()
    sibling_ticks = 0
    cancelled_cls = anyio.get_cancelled_exc_class()
    held_box: list[HeldLease] = []

    async with (
        _watchdog(
            fake_sleep=fake_sleep,
            events=[body_gate, child_ready, sibling_stop],
        ) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _sibling() -> None:
            nonlocal sibling_ticks
            while not sibling_stop.is_set():
                sibling_ticks += 1
                await anyio.lowlevel.checkpoint()

        tg.start_soon(_sibling)
        await anyio.lowlevel.checkpoint()
        tasks_before = {task.id for task in anyio.get_running_tasks()}

        run = _MixedGroupRun(mode, client, tg, fake_sleep, body_gate, child_ready)
        with pytest.raises(ExceptionGroup) as exc_info:
            await _run_mixed_group_body(run, held_box)

        tasks_after = {task.id for task in anyio.get_running_tasks()}
        ticks_at_exit = sibling_ticks
        await anyio.lowlevel.checkpoint()
        await anyio.lowlevel.checkpoint()
        ticks_after_exit = sibling_ticks
        sibling_stop.set()

    assert not wd.fired
    caught: BaseExceptionGroup[BaseException] = exc_info.value
    assert caught.subgroup(cancelled_cls) is None
    matched, unmatched = caught.split(ValueError)
    assert matched is not None
    assert unmatched is None
    assert renew_route.call_count == 1
    assert tasks_after == tasks_before
    assert ticks_after_exit > ticks_at_exit
    assert fake_sleep.active == 0
    _assert_mixed_group_release_outcome(
        mode,
        router=respx2_router,
        release_route=release_route,
        held=held_box[0],
        notes=getattr(caught, "__notes__", []),
    )


async def test_cancellation_only_base_exception_group_treated_as_outer_cancellation(
    respx2_router: respx2.MockRouter,
) -> None:
    """N2-1.3: cancellation-only `BaseExceptionGroup` is row 8 outer cancel with no notes."""
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.SERVICE_UNAVAILABLE,
        json={"error": "not_ready", "message": "draining"},
    )
    fake_sleep = _FakeSleep()
    cancelled_cls = anyio.get_cancelled_exc_class()
    observed: BaseException | None = None

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as tg:
        with anyio.CancelScope() as outer:
            try:
                async with client.hold_lease(
                    VALID_UUIDV7,
                    "consumer-1",
                    task_group=tg,
                    policy=LeaseHoldPolicy(sleep=fake_sleep),
                ):
                    await fake_sleep.wait_started(0)
                    outer.cancel()
                    try:
                        await anyio.lowlevel.checkpoint()
                    except cancelled_cls as exc:
                        group_msg = "cancel-only"
                        raise BaseExceptionGroup(group_msg, [exc]) from None
            except BaseException as exc:
                observed = exc
                raise

    assert outer.cancelled_caught is True
    assert observed is not None
    assert isinstance(observed, BaseExceptionGroup)
    assert observed.split(cancelled_cls)[1] is None
    assert getattr(observed, "__notes__", []) == []
    assert release_route.call_count == 1
    assert fake_sleep.active == 0


def _raise_escape_value_error() -> None:
    msg = "escape tg"
    raise ValueError(msg)


async def test_exceptions_escaping_task_group_wrap_in_exception_group(
    respx2_router: respx2.MockRouter,
) -> None:
    """Exceptions escaping the caller's `task_group` wrap in `ExceptionGroup` (`except*`)."""
    # 1. LeaseLostError escaping tg -> caught via except* LeaseLostError.
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
        HTTPStatus.CONFLICT,
        json={"error": "lease_not_active", "message": "expired"},
    )
    fake_sleep_1 = _FakeSleep()
    body_gate_1 = anyio.Event()
    caught_lost: list[BaseException] = []

    async with (
        _watchdog(fake_sleep=fake_sleep_1, events=[body_gate_1]) as wd_1,
        PachinkoClient(BASE_URL) as client,
    ):
        try:
            async with (
                anyio.create_task_group() as tg,
                client.hold_lease(
                    VALID_UUIDV7,
                    "consumer-1",
                    task_group=tg,
                    policy=LeaseHoldPolicy(sleep=fake_sleep_1),
                ),
            ):
                await fake_sleep_1.wait_started(0)
                fake_sleep_1.release(0)
                await body_gate_1.wait()
        except* LeaseLostError as eg:
            caught_lost.extend(eg.exceptions)
    assert not wd_1.fired
    assert len(caught_lost) == 1
    assert isinstance(caught_lost[0], LeaseLostError)

    # 2. LeaseReleaseError escaping tg -> caught via except* LeaseReleaseError.
    respx2_router.post(f"{BASE_URL}/leases/{OTHER_UUIDV7}/release").respond(
        HTTPStatus.SERVICE_UNAVAILABLE,
        json={"error": "not_ready", "message": "draining"},
    )
    fake_sleep_2 = _FakeSleep()
    caught_release: list[BaseException] = []

    async with PachinkoClient(BASE_URL) as client:
        try:
            async with (
                anyio.create_task_group() as tg,
                client.hold_lease(
                    OTHER_UUIDV7,
                    "consumer-1",
                    task_group=tg,
                    policy=LeaseHoldPolicy(sleep=fake_sleep_2),
                ),
            ):
                await fake_sleep_2.wait_started(0)
        except* LeaseReleaseError as eg:
            caught_release.extend(eg.exceptions)
    assert len(caught_release) == 1
    assert isinstance(caught_release[0], LeaseReleaseError)

    # 3. Body ValueError escaping tg -> caught via except* ValueError.
    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "idle", "lease_id": VALID_UUIDV7},
    )
    fake_sleep_3 = _FakeSleep()
    caught_body: list[BaseException] = []

    async with PachinkoClient(BASE_URL) as client:
        try:
            async with (
                anyio.create_task_group() as tg,
                client.hold_lease(
                    VALID_UUIDV7,
                    "consumer-1",
                    task_group=tg,
                    policy=LeaseHoldPolicy(sleep=fake_sleep_3),
                ),
            ):
                await fake_sleep_3.wait_started(0)
                _raise_escape_value_error()
        except* ValueError as eg:
            caught_body.extend(eg.exceptions)
    assert len(caught_body) == 1
    assert isinstance(caught_body[0], ValueError)


async def test_renew_lease_not_yours_cancels_body_skips_release_and_raises_lease_lost(
    respx2_router: respx2.MockRouter,
) -> None:
    """`403 lease_not_yours` on renew cancels body, skips exit release, raises `LeaseLostError`."""
    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
        HTTPStatus.FORBIDDEN,
        json={"error": "lease_not_yours", "message": "owned by another consumer"},
    )
    fake_sleep = _FakeSleep()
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
                policy=LeaseHoldPolicy(sleep=fake_sleep),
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
    assert isinstance(err.cause, LeaseNotYoursError)
    assert err.__cause__ is err.cause
    assert error_view(err) == snapshot("""\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| LeaseNotYoursError('403 lease_not_yours: owned by another consumer')
cause| LeaseNotYoursError
""")


async def test_renew_lease_not_active_body_returns_normally_without_checkpoint_raises_lease_lost(
    respx2_router: respx2.MockRouter,
) -> None:
    """Row 3 (normal return after fatal renew): skips release and raises `LeaseLostError`."""
    renew_done_signal = anyio.Event()

    async def _renew_409(_request: httpx2.Request) -> httpx2.Response:
        renew_done_signal.set()
        return httpx2.Response(
            HTTPStatus.CONFLICT,
            json={"error": "lease_not_active", "message": "lease expired"},
        )

    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=_renew_409,
    )
    fake_sleep = _FakeSleep()
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[renew_done_signal]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep),
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                with anyio.CancelScope(shield=True):
                    fake_sleep.release(0)
                    await renew_done_signal.wait()
                    await anyio.lowlevel.checkpoint()
                # Return immediately with zero checkpoints outside the shielded block.

        with pytest.raises(LeaseLostError) as exc_info:
            await _run()

    assert not wd.fired
    assert renew_route.call_count == 1
    assert respx2_router.calls.call_count == 1
    assert held_ref is not None
    assert held_ref.release_result is None
    assert isinstance(exc_info.value.cause, LeaseNotActiveError)
    assert exc_info.value.__cause__ is exc_info.value.cause


async def test_inflight_renew_failing_during_exit_shutdown_still_raises_lease_lost(
    respx2_router: respx2.MockRouter,
) -> None:
    """A1 & N2-2: foreign error raised on cancel during `renew_done.wait()` still becomes lost."""
    renew_entered = anyio.Event()
    renew_gate = anyio.Event()
    hook_error = RuntimeError("hook failed on cancel")
    cancelled_cls = anyio.get_cancelled_exc_class()

    async def _renew_fails_on_cancel(_request: httpx2.Request) -> httpx2.Response:
        renew_entered.set()
        try:
            await renew_gate.wait()
        except cancelled_cls:
            raise hook_error from None
        return _renew_response()

    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=_renew_fails_on_cancel,
    )
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "queued", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[renew_entered, renew_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep),
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                fake_sleep.release(0)
                await renew_entered.wait()
                # Return while renew is in flight; hook_error arises only after renew_scope.cancel.

        with pytest.raises(LeaseLostError) as exc_info:
            await _run()

    assert not wd.fired
    assert renew_route.call_count == 1
    assert release_route.call_count == 1
    assert held_ref is not None
    assert held_ref.release_result == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(VALID_UUIDV7),
    )
    assert exc_info.value.cause is hook_error
    assert exc_info.value.__cause__ is hook_error


async def test_body_calling_client_release_then_renew_raises_lease_lost_skips_exit(
    respx2_router: respx2.MockRouter,
) -> None:
    """Body calling `client.release` then renew hitting 409 -> `LeaseLostError`, skips exit."""
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "idle", "lease_id": VALID_UUIDV7},
    )
    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
        HTTPStatus.CONFLICT,
        json={"error": "lease_not_active", "message": "already released"},
    )
    fake_sleep = _FakeSleep()
    body_gate = anyio.Event()
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[body_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep),
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                manual = await client.release(VALID_UUIDV7, "consumer-1")
                assert manual.pocket is PocketFate.IDLE
                fake_sleep.release(0)
                await body_gate.wait()

        with pytest.raises(LeaseLostError) as exc_info:
            await _run()

    assert not wd.fired
    assert release_route.call_count == 1
    assert renew_route.call_count == 1
    assert held_ref is not None
    assert held_ref.release_result is None
    assert isinstance(exc_info.value.cause, LeaseNotActiveError)


async def test_body_calling_client_release_then_exiting_raises_lease_release_error(
    respx2_router: respx2.MockRouter,
) -> None:
    """Body calling `client.release` then exiting normally -> exit release raises 409 error."""
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").mock(
        side_effect=[
            _release_response(VALID_UUIDV7, "idle"),
            httpx2.Response(
                HTTPStatus.CONFLICT,
                json={"error": "lease_not_active", "message": "already released"},
            ),
        ],
    )
    fake_sleep = _FakeSleep()
    held_ref: HeldLease | None = None

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as tg:

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep),
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                await client.release(VALID_UUIDV7, "consumer-1")

        with pytest.raises(LeaseReleaseError) as exc_info:
            await _run()

    assert release_route.call_count == TWO_CALLS
    assert held_ref is not None
    assert held_ref.release_result is None
    assert exc_info.value.timed_out is False
    assert isinstance(exc_info.value.cause, LeaseNotActiveError)
    assert exc_info.value.__cause__ is exc_info.value.cause


@pytest.mark.parametrize(
    "transient_failure",
    [
        pytest.param(httpx2.ConnectError("connection refused"), id="connect-error"),
        pytest.param(httpx2.ReadError("connection reset"), id="read-error"),
        pytest.param(httpx2.ReadTimeout("timed out reading"), id="read-timeout"),
        pytest.param(
            httpx2.Response(
                HTTPStatus.REQUEST_TIMEOUT,
                json={"error": "request_timeout", "message": "slow"},
            ),
            id="http-408",
        ),
    ],
)
async def test_renew_retries_transport_and_408_and_recovers(
    respx2_router: respx2.MockRouter,
    transient_failure: Exception | httpx2.Response,
) -> None:
    """Retryable transport/408 failures retry along `renew_retry_delays`, recover, and reset."""
    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=[
            transient_failure,
            _renew_response(EXPIRES_AT + 10_000),
            transient_failure,
            _renew_response(EXPIRES_AT + 20_000),
        ],
    )
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "queued", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    policy = LeaseHoldPolicy(
        renew_interval=15.0,
        renew_retry_delays=(1.5, 3.0),
        sleep=fake_sleep,
    )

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
        # Cycle 1: interval sleep -> failure -> retry delay 1.5 -> success.
        await fake_sleep.wait_started(0)
        fake_sleep.release(0)
        await fake_sleep.wait_started(1)
        fake_sleep.release(1)
        await fake_sleep.wait_started(TWO_CALLS)
        assert held.expires_at == EXPIRES_AT + 10_000
        # Cycle 2 proves retry counter reset to delay[0] (1.5), not delay[1] (3.0).
        fake_sleep.release(TWO_CALLS)
        await fake_sleep.wait_started(THREE_CALLS)
        fake_sleep.release(THREE_CALLS)
        await fake_sleep.wait_started(FOUR_CALLS)
        assert held.expires_at == EXPIRES_AT + 20_000

    assert renew_route.call_count == FOUR_CALLS
    assert release_route.call_count == 1
    assert fake_sleep.delays == [15.0, 1.5, 15.0, 1.5, 15.0]
    assert fake_sleep.active == 0


async def test_renew_retries_exhausted_at_default_policy_delays(
    respx2_router: respx2.MockRouter,
) -> None:
    """N6a: default policy retries 5 times (6 attempts) with exact delays [30, 1, 2, 4, 8, 16]."""
    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=httpx2.ConnectError("down"),
    )
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "queued", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    policy = replace(DEFAULT_LEASE_HOLD_POLICY, sleep=fake_sleep)
    body_gate = anyio.Event()

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[body_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=policy,
            ):
                for sleep_index in range(SIX_CALLS):
                    await fake_sleep.wait_started(sleep_index)
                    fake_sleep.release(sleep_index)
                await body_gate.wait()

        with pytest.raises(LeaseLostError) as exc_info:
            await _run()

    assert not wd.fired
    assert renew_route.call_count == SIX_CALLS
    assert release_route.call_count == 1
    assert fake_sleep.delays == [30.0, 1.0, 2.0, 4.0, 8.0, 16.0]
    assert fake_sleep.active == 0
    assert isinstance(exc_info.value.cause, TransportError)


async def test_renew_zero_delay_entry_still_invokes_policy_sleep(
    respx2_router: respx2.MockRouter,
) -> None:
    """N6b: a `0.0` entry in `renew_retry_delays` still invokes `policy.sleep(0.0)`."""
    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=[
            httpx2.ConnectError("blip"),
            _renew_response(EXPIRES_AT + 5_000),
        ],
    )
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "queued", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    policy = LeaseHoldPolicy(renew_retry_delays=(0.0, 1.0), sleep=fake_sleep)

    async with (
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
        client.hold_lease(
            VALID_UUIDV7,
            "consumer-1",
            task_group=tg,
            policy=policy,
        ) as held,
    ):
        await fake_sleep.wait_started(0)
        fake_sleep.release(0)
        await fake_sleep.wait_started(1)
        fake_sleep.release(1)
        await fake_sleep.wait_started(TWO_CALLS)
        assert held.expires_at == EXPIRES_AT + 5_000

    assert renew_route.call_count == TWO_CALLS
    assert release_route.call_count == 1
    assert fake_sleep.delays == [DEFAULT_RENEW_INTERVAL, 0.0, DEFAULT_RENEW_INTERVAL]


@pytest.mark.parametrize(
    "first_failure",
    [
        pytest.param(
            httpx2.Response(
                HTTPStatus.REQUEST_TIMEOUT,
                json={"error": "request_timeout", "message": "timed out"},
            ),
            id="408-then-409",
        ),
        pytest.param(
            httpx2.ConnectError("temporary disconnect"),
            id="connect-error-then-409",
        ),
    ],
)
async def test_renew_retryable_failure_then_lease_not_active_on_retry_skips_release(
    respx2_router: respx2.MockRouter,
    first_failure: Exception | httpx2.Response,
) -> None:
    """N6c: retryable failure then `409 lease_not_active` on retry stops and skips release."""
    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=[
            first_failure,
            httpx2.Response(
                HTTPStatus.CONFLICT,
                json={"error": "lease_not_active", "message": "expired during retry"},
            ),
        ],
    )
    fake_sleep = _FakeSleep()
    body_gate = anyio.Event()
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[body_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(renew_retry_delays=(1.0, 2.0, 4.0), sleep=fake_sleep),
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                fake_sleep.release(0)
                await fake_sleep.wait_started(1)
                fake_sleep.release(1)
                await body_gate.wait()

        with pytest.raises(LeaseLostError) as exc_info:
            await _run()

    assert not wd.fired
    assert renew_route.call_count == TWO_CALLS
    assert respx2_router.calls.call_count == TWO_CALLS
    assert fake_sleep.delays == [DEFAULT_RENEW_INTERVAL, 1.0]
    assert held_ref is not None
    assert held_ref.release_result is None
    assert isinstance(exc_info.value.cause, LeaseNotActiveError)
    assert exc_info.value.__cause__ is exc_info.value.cause


@pytest.mark.parametrize(
    "release_succeeds",
    [
        pytest.param(True, id="release-ok"),
        pytest.param(False, id="release-fails"),
    ],
)
async def test_renew_retries_exhausted_uses_last_cause_matches_delays_and_still_runs_release(
    respx2_router: respx2.MockRouter,
    release_succeeds: bool,  # noqa: FBT001 -- pytest parametrize boolean flag.
) -> None:
    """Mixed retry exhaustion uses the final attempt's exception and still runs exit release."""
    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=[
            httpx2.ConnectError("first blip"),
            httpx2.Response(
                HTTPStatus.REQUEST_TIMEOUT,
                json={"error": "request_timeout", "message": "second slow"},
            ),
            httpx2.ReadTimeout("final timeout"),
        ],
    )
    if release_succeeds:
        release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
            HTTPStatus.OK,
            json={"pocket": "queued", "lease_id": VALID_UUIDV7},
        )
    else:
        release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
            HTTPStatus.SERVICE_UNAVAILABLE,
            json={"error": "not_ready", "message": "draining"},
        )
    fake_sleep = _FakeSleep()
    body_gate = anyio.Event()
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[body_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(renew_retry_delays=(0.5, 1.5), sleep=fake_sleep),
            ) as held:
                held_ref = held
                for sleep_index in range(THREE_CALLS):
                    await fake_sleep.wait_started(sleep_index)
                    fake_sleep.release(sleep_index)
                await body_gate.wait()

        with pytest.raises(LeaseLostError) as exc_info:
            await _run()

    assert not wd.fired
    assert renew_route.call_count == THREE_CALLS
    assert release_route.call_count == 1
    assert fake_sleep.delays == [DEFAULT_RENEW_INTERVAL, 0.5, 1.5]
    err = exc_info.value
    assert isinstance(err.cause, TransportTimeoutError)
    assert err.__cause__ is err.cause
    assert held_ref is not None
    if release_succeeds:
        assert held_ref.release_result == ReleaseResult(
            pocket=PocketFate.QUEUED,
            lease_id=LeaseId(VALID_UUIDV7),
        )
        assert getattr(err, "__notes__", []) == []
        assert error_view(err) == snapshot("""\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| TransportTimeoutError('HTTP transport timeout during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/renew: final timeout')
cause| TransportTimeoutError
""")
    else:
        assert held_ref.release_result is None
        notes = getattr(err, "__notes__", [])
        assert len(notes) == 1
        assert "LeaseReleaseError" in notes[0]
        assert "failed; see the cause attribute." in notes[0]


async def test_renew_zero_retry_delays_fails_after_single_attempt_without_retry_sleep(
    respx2_router: respx2.MockRouter,
) -> None:
    """`renew_retry_delays=()` makes 1 attempt, sleeps no backoff, and still runs release."""
    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
        HTTPStatus.REQUEST_TIMEOUT,
        json={"error": "request_timeout", "message": "timeout"},
    )
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "idle", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    body_gate = anyio.Event()

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[body_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(renew_retry_delays=(), sleep=fake_sleep),
            ):
                await fake_sleep.wait_started(0)
                fake_sleep.release(0)
                await body_gate.wait()

        with pytest.raises(LeaseLostError) as exc_info:
            await _run()

    assert not wd.fired
    assert renew_route.call_count == 1
    assert release_route.call_count == 1
    assert fake_sleep.delays == [DEFAULT_RENEW_INTERVAL]
    assert isinstance(exc_info.value.cause, RequestTimeoutError)


async def test_renew_attempt_timeout_produces_retryable_transport_timeout_and_recovers(
    respx2_router: respx2.MockRouter,
) -> None:
    """Stalled renew exceeding `renew_attempt_timeout` retries and recovers on attempt 2."""
    stall_gate = anyio.Event()
    calls = 0

    async def _renew_stall_then_ok(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            await stall_gate.wait()
        return _renew_response(EXPIRES_AT + 9_000)

    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=_renew_stall_then_ok,
    )
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "queued", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    # Tiny real renew_attempt_timeout so move_on_after actually fires without slowing tests.
    policy = LeaseHoldPolicy(
        renew_attempt_timeout=TINY_TIMEOUT_SECONDS,
        renew_retry_delays=(1.0,),
        sleep=fake_sleep,
    )

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[stall_gate]) as wd,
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
        await fake_sleep.wait_started(0)
        fake_sleep.release(0)
        await fake_sleep.wait_started(1)
        fake_sleep.release(1)
        await fake_sleep.wait_started(TWO_CALLS)
        assert held.expires_at == EXPIRES_AT + 9_000

    assert not wd.fired
    assert calls == TWO_CALLS
    assert renew_route.call_count == 1
    assert release_route.call_count == 1
    assert fake_sleep.delays == [DEFAULT_RENEW_INTERVAL, 1.0, DEFAULT_RENEW_INTERVAL]


async def test_renew_attempt_timeout_exhausted_raises_lease_lost_with_no_inner_cause(
    respx2_cancel_router: respx2.MockRouter,
) -> None:
    """Exhausted attempt timeout yields `TransportTimeoutError` with `__cause__ is None`."""
    stall_gate = anyio.Event()
    renew_calls = 0

    async def _stalled_renew(_request: httpx2.Request) -> httpx2.Response:
        nonlocal renew_calls
        renew_calls += 1
        await stall_gate.wait()
        return _renew_response()

    respx2_cancel_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=_stalled_renew,
    )
    release_route = respx2_cancel_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "queued", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    body_gate = anyio.Event()
    # Tiny real renew_attempt_timeout so move_on_after expires promptly on both backends.
    policy = LeaseHoldPolicy(
        renew_attempt_timeout=TINY_TIMEOUT_SECONDS,
        renew_retry_delays=(),
        sleep=fake_sleep,
    )

    started = time.monotonic()
    async with (
        _watchdog(fake_sleep=fake_sleep, events=[stall_gate, body_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=policy,
            ):
                await fake_sleep.wait_started(0)
                fake_sleep.release(0)
                await body_gate.wait()

        with pytest.raises(LeaseLostError) as exc_info:
            await _run()

    elapsed = time.monotonic() - started
    assert not wd.fired
    assert elapsed < MAX_BOUNDED_ELAPSED_SECONDS
    assert renew_calls == 1
    assert release_route.call_count == 1
    err = exc_info.value
    assert isinstance(err.cause, TransportTimeoutError)
    assert err.cause.__cause__ is None
    assert err.__cause__ is err.cause
    assert error_view(err) == snapshot("""\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| TransportTimeoutError('Lease renew attempt exceeded 0.03s deadline.')
cause| TransportTimeoutError
""")


async def test_renew_scope_cancel_during_inflight_renew_not_treated_as_attempt_timeout(
    respx2_cancel_router: respx2.MockRouter,
) -> None:
    """Cancelling `renew_scope` during an in-flight renew exits cleanly without retrying."""
    renew_entered = anyio.Event()
    renew_gate = anyio.Event()
    renew_calls = 0

    async def _blocked_renew(_request: httpx2.Request) -> httpx2.Response:
        nonlocal renew_calls
        renew_calls += 1
        renew_entered.set()
        await renew_gate.wait()
        return _renew_response()

    respx2_cancel_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=_blocked_renew,
    )
    release_route = respx2_cancel_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "idle", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    policy = LeaseHoldPolicy(
        renew_attempt_timeout=5.0,
        renew_retry_delays=(1.0, 2.0),
        sleep=fake_sleep,
    )

    started = time.monotonic()
    async with (
        _watchdog(fake_sleep=fake_sleep, events=[renew_entered, renew_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
        client.hold_lease(
            VALID_UUIDV7,
            "consumer-1",
            task_group=tg,
            policy=policy,
        ) as held,
    ):
        await fake_sleep.wait_started(0)
        fake_sleep.release(0)
        await renew_entered.wait()
        # Return normally while renew is blocked well before its 5.0 s attempt timeout.

    elapsed = time.monotonic() - started
    assert not wd.fired
    assert elapsed < MAX_BOUNDED_ELAPSED_SECONDS
    assert renew_calls == 1
    assert release_route.call_count == 1
    assert fake_sleep.delays == [DEFAULT_RENEW_INTERVAL]
    assert fake_sleep.active == 0
    assert held.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(VALID_UUIDV7),
    )


@pytest.mark.parametrize(
    ("renew_reply", "expected_cause_type"),
    [
        pytest.param(
            httpx2.Response(
                HTTPStatus.BAD_REQUEST,
                json={"error": "bad_request", "message": "invalid body"},
            ),
            BadRequestError,
            id="400-bad-request",
        ),
        pytest.param(
            httpx2.Response(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                json={"error": "body_too_large", "message": "too large"},
            ),
            BodyTooLargeError,
            id="413-body-too-large",
        ),
        pytest.param(
            httpx2.Response(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json={"error": "not_ready", "message": "draining"},
            ),
            NotReadyError,
            id="503-not-ready",
        ),
        pytest.param(
            httpx2.Response(HTTPStatus.OK, json={"expires_at": "wrong-type"}),
            ProtocolError,
            id="malformed-200",
        ),
        pytest.param(
            httpx2.Response(HTTPStatus.INTERNAL_SERVER_ERROR, text="boom"),
            ProtocolError,
            id="500-protocol-error",
        ),
        pytest.param(
            ValueError("foreign transport error"),
            ValueError,
            id="foreign-value-error",
        ),
    ],
)
async def test_renew_other_fatal_errors_do_not_retry_and_still_run_release(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    renew_reply: httpx2.Response | Exception,
    expected_cause_type: type[Exception],
) -> None:
    """Non-retryable renew failures are immediately fatal and still run exit release."""
    renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=[renew_reply],
    )
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "queued", "lease_id": VALID_UUIDV7},
    )
    fake_sleep = _FakeSleep()
    body_gate = anyio.Event()
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[body_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(renew_retry_delays=(1.0, 2.0), sleep=fake_sleep),
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                fake_sleep.release(0)
                await body_gate.wait()

        with pytest.raises(LeaseLostError) as exc_info:
            await _run()

    assert not wd.fired
    assert renew_route.call_count == 1
    assert release_route.call_count == 1
    assert fake_sleep.delays == [DEFAULT_RENEW_INTERVAL]
    err = exc_info.value
    assert isinstance(err.cause, expected_cause_type)
    assert err.__cause__ is err.cause
    assert held_ref is not None
    assert held_ref.release_result == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(VALID_UUIDV7),
    )
    assert (
        error_view(err)
        == snapshot(
            {
                "400-bad-request": """\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| BadRequestError('400 bad_request: invalid body')
cause| BadRequestError
""",
                "413-body-too-large": """\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| BodyTooLargeError('413 body_too_large: too large')
cause| BodyTooLargeError
""",
                "503-not-ready": """\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| NotReadyError('503 not_ready: draining')
cause| NotReadyError
""",
                "malformed-200": """\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| ProtocolError("Expected integer field 'expires_at' in HTTP 200 response.")
cause| ProtocolError
""",
                "500-protocol-error": """\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| ProtocolError('Expected JSON object in HTTP 500 response body.')
cause| ProtocolError
""",
                "foreign-value-error": """\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| ValueError('foreign transport error')
cause| ValueError
""",
            }
        )[case_name(request)]
    )


@pytest.mark.parametrize(
    "close_timing",
    [
        pytest.param("pre-attempt", id="pre-attempt"),
        pytest.param("in-flight", id="in-flight"),
    ],
)
async def test_renew_client_closed_error_is_fatal_not_retryable(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    close_timing: str,
) -> None:
    """Ruling 2026-12-12 & N6d: `ClientClosedError` (pre-attempt or in-flight) is fatal."""
    supplied = httpx2.AsyncClient()
    fake_sleep = _FakeSleep()
    body_gate = anyio.Event()
    renew_route: respx2.Route | None = None

    if close_timing == "in-flight":

        async def _close_during_renew(_request: httpx2.Request) -> httpx2.Response:
            await supplied.aclose()
            msg = "connection closed while in flight"
            raise httpx2.ReadError(msg)

        renew_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
            side_effect=_close_during_renew,
        )

    try:
        async with (
            _watchdog(fake_sleep=fake_sleep, events=[body_gate]) as wd,
            PachinkoClient(BASE_URL, http_client=supplied) as client,
            anyio.create_task_group() as tg,
        ):

            async def _run() -> None:
                async with client.hold_lease(
                    VALID_UUIDV7,
                    "consumer-1",
                    task_group=tg,
                    policy=LeaseHoldPolicy(renew_retry_delays=(1.0, 2.0), sleep=fake_sleep),
                ):
                    await fake_sleep.wait_started(0)
                    if close_timing == "pre-attempt":
                        await supplied.aclose()
                    fake_sleep.release(0)
                    await body_gate.wait()

            with pytest.raises(LeaseLostError) as exc_info:
                await _run()
    finally:
        if not supplied.is_closed:
            await supplied.aclose()

    assert not wd.fired
    if renew_route is not None:
        assert renew_route.call_count == 1
    assert fake_sleep.delays == [DEFAULT_RENEW_INTERVAL]
    err = exc_info.value
    assert isinstance(err.cause, ClientClosedError)
    assert err.__cause__ is err.cause
    notes = getattr(err, "__notes__", [])
    assert len(notes) == 1
    assert "LeaseReleaseError" in notes[0]
    assert "failed; see the cause attribute." in notes[0]
    assert (
        error_view(err)
        == snapshot(
            {
                "pre-attempt": """\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| ClientClosedError('Supplied httpx2.AsyncClient has been closed.')
cause| ClientClosedError
""",
                "in-flight": """\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| ClientClosedError('Supplied httpx2.AsyncClient has been closed.')
cause| ClientClosedError
""",
            }
        )[case_name(request)]
    )


@pytest.mark.parametrize(
    "sleep_mode",
    [
        pytest.param("interval-sync", id="interval-sync"),
        pytest.param("interval-async", id="interval-async"),
        pytest.param("backoff-async", id="backoff-async"),
    ],
)
async def test_renew_raising_custom_sleep_is_fatal_and_still_runs_release(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    sleep_mode: str,
) -> None:
    """A raising custom `policy.sleep` (sync or async, interval or backoff) is fatal."""
    sleep_exc = RuntimeError(f"sleep failed ({sleep_mode})")
    fake_sleep = _FakeSleep()
    if sleep_mode == "interval-sync":
        fake_sleep.fail_on(0, sleep_exc, sync=True)
    elif sleep_mode == "interval-async":
        fake_sleep.fail_on(0, sleep_exc, sync=False)
    else:
        respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").respond(
            HTTPStatus.REQUEST_TIMEOUT,
            json={"error": "request_timeout", "message": "slow"},
        )
        fake_sleep.fail_on(1, sleep_exc, sync=False)

    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "queued", "lease_id": VALID_UUIDV7},
    )
    body_gate = anyio.Event()
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[body_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(renew_retry_delays=(1.0,), sleep=fake_sleep),
            ) as held:
                held_ref = held
                if sleep_mode == "interval-async":
                    await fake_sleep.wait_started(0)
                    fake_sleep.release(0)
                elif sleep_mode == "backoff-async":
                    await fake_sleep.wait_started(0)
                    fake_sleep.release(0)
                    await fake_sleep.wait_started(1)
                    fake_sleep.release(1)
                await body_gate.wait()

        with pytest.raises(LeaseLostError) as exc_info:
            await _run()

    assert not wd.fired
    assert release_route.call_count == 1
    assert held_ref is not None
    assert held_ref.release_result == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(VALID_UUIDV7),
    )
    err = exc_info.value
    assert err.cause is sleep_exc
    assert err.__cause__ is sleep_exc
    assert (
        error_view(err)
        == snapshot(
            {
                "interval-sync": """\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| RuntimeError('sleep failed (interval-sync)')
cause| RuntimeError
""",
                "interval-async": """\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| RuntimeError('sleep failed (interval-async)')
cause| RuntimeError
""",
                "backoff-async": """\
raised| LeaseLostError: Lease 01960c90-7c4e-7b2a-9a1b-1234567890ab for consumer 'consumer-1'
...|  was lost; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| RuntimeError('sleep failed (backoff-async)')
cause| RuntimeError
""",
            }
        )[case_name(request)]
    )


@pytest.mark.parametrize(
    ("release_reply", "expected_cause_type"),
    [
        pytest.param(
            httpx2.Response(
                HTTPStatus.CONFLICT,
                json={"error": "lease_not_active", "message": "lapsed"},
            ),
            LeaseNotActiveError,
            id="409-lease-not-active",
        ),
        pytest.param(
            httpx2.Response(
                HTTPStatus.FORBIDDEN,
                json={"error": "lease_not_yours", "message": "not yours"},
            ),
            LeaseNotYoursError,
            id="403-lease-not-yours",
        ),
        pytest.param(
            httpx2.Response(
                HTTPStatus.REQUEST_TIMEOUT,
                json={"error": "request_timeout", "message": "timed out"},
            ),
            RequestTimeoutError,
            id="408-request-timeout",
        ),
        pytest.param(
            httpx2.Response(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json={"error": "not_ready", "message": "draining"},
            ),
            NotReadyError,
            id="503-not-ready",
        ),
        pytest.param(httpx2.ConnectError("down"), TransportError, id="connect-error"),
        pytest.param(httpx2.ReadTimeout("read timeout"), TransportTimeoutError, id="read-timeout"),
        pytest.param(
            httpx2.Response(HTTPStatus.OK, json={"pocket": "queued"}),
            ProtocolError,
            id="malformed-200",
        ),
        pytest.param("close-supplied-client", ClientClosedError, id="client-closed"),
        pytest.param(RuntimeError("foreign hook boom"), RuntimeError, id="foreign-runtime-error"),
    ],
)
async def test_exit_release_failure_raises_lease_release_error(
    request: pytest.FixtureRequest,
    respx2_router: respx2.MockRouter,
    release_reply: httpx2.Response | Exception | str,
    expected_cause_type: type[Exception],
) -> None:
    """Precedence row 2 (non-timeout): exit release failures raise `LeaseReleaseError`."""
    close_in_body = release_reply == "close-supplied-client"
    supplied = httpx2.AsyncClient() if close_in_body else None
    if not close_in_body:
        respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").mock(
            side_effect=[cast("httpx2.Response | Exception", release_reply)],
        )
    fake_sleep = _FakeSleep()
    held_ref: HeldLease | None = None

    try:
        async with (
            PachinkoClient(BASE_URL, http_client=supplied) as client,
            anyio.create_task_group() as tg,
        ):

            async def _run() -> None:
                nonlocal held_ref
                async with client.hold_lease(
                    VALID_UUIDV7,
                    "consumer-1",
                    task_group=tg,
                    policy=LeaseHoldPolicy(sleep=fake_sleep),
                ) as held:
                    held_ref = held
                    await fake_sleep.wait_started(0)
                    if supplied is not None:
                        await supplied.aclose()

            with pytest.raises(LeaseReleaseError) as exc_info:
                await _run()
    finally:
        if supplied is not None and not supplied.is_closed:
            await supplied.aclose()

    err = exc_info.value
    assert err.lease_id == LeaseId(VALID_UUIDV7)
    assert err.consumer_id == "consumer-1"
    assert err.timed_out is False
    assert isinstance(err.cause, expected_cause_type)
    assert err.__cause__ is err.cause
    assert held_ref is not None
    assert held_ref.release_result is None
    assert (
        error_view(err)
        == snapshot(
            {
                "409-lease-not-active": """\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') failed; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| LeaseNotActiveError('409 lease_not_active: lapsed')
timed_out| False
cause| LeaseNotActiveError
""",
                "403-lease-not-yours": """\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') failed; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| LeaseNotYoursError('403 lease_not_yours: not yours')
timed_out| False
cause| LeaseNotYoursError
""",
                "408-request-timeout": """\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') failed; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| RequestTimeoutError('408 request_timeout: timed out')
timed_out| False
cause| RequestTimeoutError
""",
                "503-not-ready": """\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') failed; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| NotReadyError('503 not_ready: draining')
timed_out| False
cause| NotReadyError
""",
                "connect-error": """\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') failed; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| TransportError('HTTP transport error during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release: down')
timed_out| False
cause| TransportError
""",
                "read-timeout": """\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') failed; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| TransportTimeoutError('HTTP transport timeout during POST
...|  /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release: read timeout')
timed_out| False
cause| TransportTimeoutError
""",
                "malformed-200": """\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') failed; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| ProtocolError("Expected string field 'lease_id' in HTTP 200 response.")
timed_out| False
cause| ProtocolError
""",
                "client-closed": """\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') failed; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| ClientClosedError('Supplied httpx2.AsyncClient has been closed.')
timed_out| False
cause| ClientClosedError
""",
                "foreign-runtime-error": """\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') failed; see the cause attribute.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| RuntimeError('foreign hook boom')
timed_out| False
cause| RuntimeError
""",
            }
        )[case_name(request)]
    )


async def test_exit_release_timeout_exits_within_bound_and_raises_lease_release_error(
    respx2_cancel_router: respx2.MockRouter,
) -> None:
    """Precedence row 2 (timeout): stalled exit release exits at `release_timeout`."""
    stall_gate = anyio.Event()
    release_calls = 0

    async def _stalled_release(_request: httpx2.Request) -> httpx2.Response:
        nonlocal release_calls
        release_calls += 1
        await stall_gate.wait()
        return _release_response()

    respx2_cancel_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").mock(
        side_effect=_stalled_release,
    )
    fake_sleep = _FakeSleep()
    # Tiny real release_timeout so move_on_after actually fires promptly on both backends.
    policy = LeaseHoldPolicy(release_timeout=TINY_TIMEOUT_SECONDS, sleep=fake_sleep)
    held_ref: HeldLease | None = None

    started = time.monotonic()
    async with (
        _watchdog(fake_sleep=fake_sleep, events=[stall_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=policy,
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)

        with pytest.raises(LeaseReleaseError) as exc_info:
            await _run()

    elapsed = time.monotonic() - started
    assert not wd.fired
    assert elapsed < MAX_BOUNDED_ELAPSED_SECONDS
    assert release_calls == 1
    assert held_ref is not None
    assert held_ref.release_result is None
    err = exc_info.value
    assert err.timed_out is True
    assert err.cause is None
    assert err.__cause__ is None
    assert error_view(err) == snapshot("""\
raised| LeaseReleaseError: Exit release for lease 01960c90-7c4e-7b2a-9a1b-1234567890ab
...|  (consumer 'consumer-1') timed out.
lease_id| LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
consumer_id| 'consumer-1'
cause| None
timed_out| True
cause| None
""")


async def test_outer_cancellation_bounded_when_release_stalls(
    respx2_cancel_router: respx2.MockRouter,
) -> None:
    """Row 8 (during body, stalled release): exits within `release_timeout` and propagates."""
    stall_gate = anyio.Event()
    release_calls = 0

    async def _stalled_release(_request: httpx2.Request) -> httpx2.Response:
        nonlocal release_calls
        release_calls += 1
        await stall_gate.wait()
        return _release_response()

    respx2_cancel_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").mock(
        side_effect=_stalled_release,
    )
    fake_sleep = _FakeSleep()
    # Tiny real release_timeout so move_on_after actually fires promptly on both backends.
    policy = LeaseHoldPolicy(release_timeout=TINY_TIMEOUT_SECONDS, sleep=fake_sleep)
    held_ref: HeldLease | None = None

    started = time.monotonic()
    async with (
        _watchdog(fake_sleep=fake_sleep, events=[stall_gate]) as wd,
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

    elapsed = time.monotonic() - started
    assert not wd.fired
    assert elapsed < MAX_BOUNDED_ELAPSED_SECONDS
    assert outer.cancelled_caught is True
    assert release_calls == 1
    assert held_ref is not None
    assert held_ref.release_result is None


@pytest.mark.parametrize(
    "release_failure",
    [
        pytest.param(httpx2.ConnectError("down"), id="transport-error"),
        pytest.param(
            httpx2.Response(
                HTTPStatus.CONFLICT,
                json={"error": "lease_not_active", "message": "expired"},
            ),
            id="lease-not-active",
        ),
    ],
)
async def test_outer_cancellation_propagates_when_release_fails(
    respx2_router: respx2.MockRouter,
    release_failure: Exception | httpx2.Response,
) -> None:
    """Row 8 (during body, release fails): outer cancellation wins over `LeaseReleaseError`."""
    release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").mock(
        side_effect=[release_failure],
    )
    fake_sleep = _FakeSleep()
    held_ref: HeldLease | None = None

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as tg:
        with anyio.CancelScope() as outer:
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep),
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                outer.cancel()
                await anyio.lowlevel.checkpoint()

    assert outer.cancelled_caught is True
    assert release_route.call_count == 1
    assert held_ref is not None
    assert held_ref.release_result is None


@pytest.mark.parametrize(
    "skip_release",
    [
        pytest.param(True, id="release-skipped"),
        pytest.param(False, id="release-failed"),
    ],
)
async def test_outer_cancellation_propagates_when_renew_also_failed(
    respx2_router: respx2.MockRouter,
    skip_release: bool,  # noqa: FBT001 -- pytest parametrize boolean flag.
) -> None:
    """Row 8 (during body with `renew_error`): outer cancellation wins over `LeaseLostError`."""
    renew_done_signal = anyio.Event()

    async def _renew_fail(_request: httpx2.Request) -> httpx2.Response:
        renew_done_signal.set()
        if skip_release:
            return httpx2.Response(
                HTTPStatus.CONFLICT,
                json={"error": "lease_not_active", "message": "expired"},
            )
        return httpx2.Response(
            HTTPStatus.SERVICE_UNAVAILABLE,
            json={"error": "not_ready", "message": "draining"},
        )

    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(side_effect=_renew_fail)
    release_route: respx2.Route | None = None
    if not skip_release:
        release_route = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
            HTTPStatus.SERVICE_UNAVAILABLE,
            json={"error": "not_ready", "message": "still draining"},
        )
    fake_sleep = _FakeSleep()

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[renew_done_signal]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):
        with anyio.CancelScope() as outer:
            wd.watch_scope(outer)
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep),
            ):
                await fake_sleep.wait_started(0)
                with anyio.CancelScope(shield=True):
                    fake_sleep.release(0)
                    await renew_done_signal.wait()
                    await anyio.lowlevel.checkpoint()
                    outer.cancel()
                await anyio.lowlevel.checkpoint()

    assert not wd.fired
    assert outer.cancelled_caught is True
    if skip_release:
        assert respx2_router.calls.call_count == 1
    else:
        assert release_route is not None
        assert release_route.call_count == 1


def _stub_signalling_renew(
    router: respx2.MockRouter,
    *,
    signal: anyio.Event,
    lease_not_active: bool,
) -> respx2.Route:
    """Stub renew to set `signal` and return 409 `lease_not_active` or 503 `not_ready`."""

    async def _reply(_request: httpx2.Request) -> httpx2.Response:
        signal.set()
        if lease_not_active:
            return httpx2.Response(
                HTTPStatus.CONFLICT,
                json={"error": "lease_not_active", "message": "expired"},
            )
        return httpx2.Response(
            HTTPStatus.SERVICE_UNAVAILABLE,
            json={"error": "not_ready", "message": "draining"},
        )

    return router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(side_effect=_reply)


def _stub_precedence_release(
    router: respx2.MockRouter,
    mode: str,
    *,
    stall_gate: anyio.Event,
    stalled_counter: list[int],
) -> respx2.Route | None:
    """Stub exit release for ok, fail-409, fail-503, timeout, or skip modes."""
    url = f"{BASE_URL}/leases/{VALID_UUIDV7}/release"
    if mode == "skip":
        return None
    if mode == "ok":
        return router.post(url).respond(
            HTTPStatus.OK,
            json={"pocket": "queued", "lease_id": VALID_UUIDV7},
        )
    if mode == "timeout":

        async def _stalled(_request: httpx2.Request) -> httpx2.Response:
            stalled_counter[0] += 1
            await stall_gate.wait()
            return _release_response()

        router.post(url).mock(side_effect=_stalled)
        return None
    if mode == "fail-409":
        return router.post(url).respond(
            HTTPStatus.CONFLICT,
            json={"error": "lease_not_active", "message": "expired"},
        )
    return router.post(url).respond(
        HTTPStatus.SERVICE_UNAVAILABLE,
        json={"error": "not_ready", "message": "still draining"},
    )


@pytest.mark.parametrize(
    ("case", "release_mode"),
    [
        pytest.param("3c-helper-cancel-release-ok", "ok", id="3c-helper-cancel-release-ok"),
        pytest.param("3d-normal-return-release-ok", "ok", id="3d-normal-return-release-ok"),
        pytest.param(
            "4a-helper-cancel-release-fail", "fail-409", id="4a-helper-cancel-release-fail"
        ),
        pytest.param(
            "4b-helper-cancel-release-timeout",
            "timeout",
            id="4b-helper-cancel-release-timeout",
        ),
        pytest.param(
            "4c-normal-return-release-fail", "fail-409", id="4c-normal-return-release-fail"
        ),
    ],
)
async def test_precedence_row_3_and_4_normal_and_helper_cancel_with_release_outcomes(
    respx2_cancel_router: respx2.MockRouter,
    case: str,
    release_mode: str,
) -> None:
    """Precedence rows 3 & 4: `LeaseLostError` wins, attaching `release_error` via `add_note`."""
    renew_done_signal = anyio.Event()
    stall_gate = anyio.Event()
    stalled_counter = [0]
    renew_route = _stub_signalling_renew(
        respx2_cancel_router,
        signal=renew_done_signal,
        lease_not_active=False,
    )
    release_route = _stub_precedence_release(
        respx2_cancel_router,
        release_mode,
        stall_gate=stall_gate,
        stalled_counter=stalled_counter,
    )
    fake_sleep = _FakeSleep()
    body_gate = anyio.Event()
    # Tiny real release_timeout for 4b so move_on_after expires promptly on both backends.
    policy = LeaseHoldPolicy(
        release_timeout=TINY_TIMEOUT_SECONDS if release_mode == "timeout" else 5.0,
        sleep=fake_sleep,
    )
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[renew_done_signal, stall_gate, body_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=policy,
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                if "normal-return" in case:
                    with anyio.CancelScope(shield=True):
                        fake_sleep.release(0)
                        await renew_done_signal.wait()
                        await anyio.lowlevel.checkpoint()
                else:
                    fake_sleep.release(0)
                    await body_gate.wait()

        with pytest.raises(LeaseLostError) as exc_info:
            await _run()

    assert not wd.fired
    assert renew_route.call_count == 1
    err = exc_info.value
    assert isinstance(err.cause, NotReadyError)
    assert err.__cause__ is err.cause
    notes = getattr(err, "__notes__", [])
    assert held_ref is not None
    if release_mode == "ok":
        assert release_route is not None
        assert release_route.call_count == 1
        assert notes == []
        assert held_ref.release_result == ReleaseResult(
            pocket=PocketFate.QUEUED,
            lease_id=LeaseId(VALID_UUIDV7),
        )
    else:
        assert held_ref.release_result is None
        assert len(notes) == 1
        assert "LeaseReleaseError" in notes[0]
        if release_mode == "timeout":
            assert stalled_counter[0] == 1
            assert "timed out" in notes[0]
        else:
            assert release_route is not None
            assert release_route.call_count == 1


@pytest.mark.parametrize(
    "release_timeout_case",
    [
        pytest.param(False, id="release-error"),
        pytest.param(True, id="release-timeout"),
    ],
)
async def test_precedence_row_6_body_exception_attaches_release_error_note(
    respx2_cancel_router: respx2.MockRouter,
    release_timeout_case: bool,  # noqa: FBT001 -- pytest parametrize boolean flag.
) -> None:
    """Precedence row 6: `body_exc` propagates unchanged with `release_error` in `__notes__`."""
    stall_gate = anyio.Event()
    stalled_counter = [0]
    release_route = _stub_precedence_release(
        respx2_cancel_router,
        "timeout" if release_timeout_case else "fail-503",
        stall_gate=stall_gate,
        stalled_counter=stalled_counter,
    )
    fake_sleep = _FakeSleep()
    # Tiny real release_timeout when testing timeout note so move_on_after fires promptly.
    policy = LeaseHoldPolicy(
        release_timeout=TINY_TIMEOUT_SECONDS if release_timeout_case else 5.0,
        sleep=fake_sleep,
    )
    sentinel = ValueError("body failed")
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[stall_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=policy,
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                raise sentinel

        with pytest.raises(ValueError, match="body failed") as exc_info:
            await _run()

    assert not wd.fired
    assert exc_info.value is sentinel
    assert held_ref is not None
    assert held_ref.release_result is None
    notes = getattr(sentinel, "__notes__", [])
    assert len(notes) == 1
    assert "LeaseReleaseError" in notes[0]
    if release_timeout_case:
        assert stalled_counter[0] == 1
        assert "timed out" in notes[0]
    else:
        assert release_route is not None
        assert release_route.call_count == 1


@pytest.mark.parametrize(
    ("case", "release_mode"),
    [
        pytest.param("7a-release-skipped", "skip", id="7a-release-skipped"),
        pytest.param("7b-release-ok", "ok", id="7b-release-ok"),
        pytest.param("7c-release-fail", "fail-503", id="7c-release-fail"),
        pytest.param("7c-release-timeout", "timeout", id="7c-release-timeout"),
    ],
)
async def test_precedence_row_7_body_exception_attaches_renew_and_release_notes(
    respx2_cancel_router: respx2.MockRouter,
    case: str,
    release_mode: str,
) -> None:
    """Precedence row 7: `body_exc` propagates unchanged with `renew_error` (+ `release_error`)."""
    renew_done_signal = anyio.Event()
    stall_gate = anyio.Event()
    stalled_counter = [0]
    renew_route = _stub_signalling_renew(
        respx2_cancel_router,
        signal=renew_done_signal,
        lease_not_active=(release_mode == "skip"),
    )
    release_route = _stub_precedence_release(
        respx2_cancel_router,
        release_mode,
        stall_gate=stall_gate,
        stalled_counter=stalled_counter,
    )
    fake_sleep = _FakeSleep()
    # Tiny real release_timeout for 7c-release-timeout so move_on_after fires promptly.
    policy = LeaseHoldPolicy(
        release_timeout=TINY_TIMEOUT_SECONDS if release_mode == "timeout" else 5.0,
        sleep=fake_sleep,
    )
    sentinel = ValueError(f"body boom on {case}")
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[renew_done_signal, stall_gate]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):

        async def _run() -> None:
            nonlocal held_ref
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=policy,
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                with anyio.CancelScope(shield=True):
                    fake_sleep.release(0)
                    await renew_done_signal.wait()
                    await anyio.lowlevel.checkpoint()
                raise sentinel

        with pytest.raises(ValueError, match="body boom") as exc_info:
            await _run()

    assert not wd.fired
    assert renew_route.call_count == 1
    assert exc_info.value is sentinel
    notes = getattr(sentinel, "__notes__", [])
    assert any("LeaseLostError" in note for note in notes)
    assert held_ref is not None
    if release_mode == "skip":
        assert respx2_cancel_router.calls.call_count == 1
        assert len(notes) == 1
        assert held_ref.release_result is None
    elif release_mode == "ok":
        assert release_route is not None
        assert release_route.call_count == 1
        assert len(notes) == 1
        assert held_ref.release_result == ReleaseResult(
            pocket=PocketFate.QUEUED,
            lease_id=LeaseId(VALID_UUIDV7),
        )
    else:
        assert len(notes) == TWO_NOTES
        assert any("LeaseReleaseError" in note for note in notes)
        assert held_ref.release_result is None
        expected_calls = (
            stalled_counter[0]
            if release_mode == "timeout"
            else (release_route.call_count if release_route is not None else 0)
        )
        assert expected_calls == 1


@pytest.mark.parametrize(
    ("case", "has_renew_error", "skip_release", "release_ok"),
    [
        pytest.param("row-1-normal-release-ok", False, False, True, id="row-1-normal-release-ok"),
        pytest.param(
            "row-2-normal-release-fail",
            False,
            False,
            False,
            id="row-2-normal-release-fail",
        ),
        pytest.param(
            "row-3a-renew-fatal-release-ok",
            True,
            False,
            True,
            id="row-3a-renew-fatal-release-ok",
        ),
        pytest.param(
            "row-3b-renew-409-skip-release-n4",
            True,
            True,
            False,
            id="row-3b-renew-409-skip-release-n4",
        ),
        pytest.param(
            "row-4-renew-fatal-release-fail",
            True,
            False,
            False,
            id="row-4-renew-fatal-release-fail",
        ),
    ],
)
async def test_precedence_checkpoint_if_cancelled_delivers_late_outer_cancel_on_rows_1_to_4(
    respx2_router: respx2.MockRouter,
    case: str,
    has_renew_error: bool,  # noqa: FBT001 -- pytest parametrize boolean flag.
    skip_release: bool,  # noqa: FBT001 -- pytest parametrize boolean flag.
    release_ok: bool,  # noqa: FBT001 -- pytest parametrize boolean flag.
) -> None:
    """`checkpoint_if_cancelled()` delivers late outer cancel on rows 1-4 (including N4 3b)."""
    del case
    renew_done_signal = anyio.Event()
    outer_box: list[anyio.CancelScope] = []
    if has_renew_error:
        _stub_signalling_renew(
            respx2_router,
            signal=renew_done_signal,
            lease_not_active=skip_release,
        )
    if not skip_release:

        async def _release_cancels_outer(_request: httpx2.Request) -> httpx2.Response:
            outer_box[0].cancel()
            await anyio.lowlevel.checkpoint()
            if release_ok:
                return _release_response(VALID_UUIDV7, "queued")
            return httpx2.Response(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json={"error": "not_ready", "message": "draining"},
            )

        respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").mock(
            side_effect=_release_cancels_outer,
        )

    fake_sleep = _FakeSleep()
    held_ref: HeldLease | None = None

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[renew_done_signal]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):
        with anyio.CancelScope() as outer:
            outer_box.append(outer)
            wd.watch_scope(outer)
            async with client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=tg,
                policy=LeaseHoldPolicy(sleep=fake_sleep),
            ) as held:
                held_ref = held
                await fake_sleep.wait_started(0)
                if has_renew_error:
                    with anyio.CancelScope(shield=True):
                        fake_sleep.release(0)
                        await renew_done_signal.wait()
                        await anyio.lowlevel.checkpoint()
                        if skip_release:
                            # N4: cancel outer while shielded, then return with zero checkpoints.
                            outer.cancel()
            pytest.fail("checkpoint_if_cancelled() must deliver late outer cancellation")

    assert not wd.fired
    assert outer.cancelled_caught is True
    assert held_ref is not None
    expected_result = (
        ReleaseResult(pocket=PocketFate.QUEUED, lease_id=LeaseId(VALID_UUIDV7))
        if release_ok
        else None
    )
    assert held_ref.release_result == expected_result
    if skip_release:
        assert respx2_router.calls.call_count == 1


@pytest.mark.parametrize(
    "case",
    [
        pytest.param("row-5", id="row-5"),
        pytest.param("row-6", id="row-6"),
        pytest.param("row-7", id="row-7"),
    ],
)
async def test_precedence_body_exception_skips_checkpoint_if_cancelled_on_rows_5_to_7(
    respx2_router: respx2.MockRouter,
    case: str,
) -> None:
    """Precedence rows 5-7: late outer cancel during cleanup never replaces `body_exc`."""
    renew_done_signal = anyio.Event()
    outer_box: list[anyio.CancelScope] = []
    if case == "row-7":

        async def _renew_503(_request: httpx2.Request) -> httpx2.Response:
            renew_done_signal.set()
            return httpx2.Response(
                HTTPStatus.SERVICE_UNAVAILABLE,
                json={"error": "not_ready", "message": "draining"},
            )

        respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(side_effect=_renew_503)

    async def _release_cancels_outer(_request: httpx2.Request) -> httpx2.Response:
        outer_box[0].cancel()
        await anyio.lowlevel.checkpoint()
        if case == "row-5":
            return _release_response(VALID_UUIDV7, "queued")
        return httpx2.Response(
            HTTPStatus.SERVICE_UNAVAILABLE,
            json={"error": "not_ready", "message": "still draining"},
        )

    respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").mock(
        side_effect=_release_cancels_outer,
    )
    fake_sleep = _FakeSleep()
    sentinel = ValueError(f"must survive {case}")

    async with (
        _watchdog(fake_sleep=fake_sleep, events=[renew_done_signal]) as wd,
        PachinkoClient(BASE_URL) as client,
        anyio.create_task_group() as tg,
    ):
        with anyio.CancelScope() as outer:
            outer_box.append(outer)

            async def _run() -> None:
                async with client.hold_lease(
                    VALID_UUIDV7,
                    "consumer-1",
                    task_group=tg,
                    policy=LeaseHoldPolicy(sleep=fake_sleep),
                ):
                    await fake_sleep.wait_started(0)
                    if case == "row-7":
                        with anyio.CancelScope(shield=True):
                            fake_sleep.release(0)
                            await renew_done_signal.wait()
                            await anyio.lowlevel.checkpoint()
                    raise sentinel

            with pytest.raises(ValueError, match="must survive") as exc_info:
                await _run()

    assert not wd.fired
    assert exc_info.value is sentinel
    assert outer.cancel_called is True
    assert outer.cancelled_caught is False
    notes = getattr(sentinel, "__notes__", [])
    if case == "row-5":
        assert notes == []
    elif case == "row-6":
        assert len(notes) == 1
        assert "LeaseReleaseError" in notes[0]
    else:
        assert len(notes) == TWO_NOTES
        assert any("LeaseLostError" in note for note in notes)
        assert any("LeaseReleaseError" in note for note in notes)


def test_hold_lease_and_pull_docstrings_carry_lost_batch_recovery_and_clock_guidance() -> None:
    """`hold_lease`, `pull`, and `HeldLease` document lost-batch recovery and clock semantics."""
    hold_doc = inspect.getdoc(PachinkoClient.hold_lease) or ""
    pull_doc = inspect.getdoc(PachinkoClient.acquire_lease) or ""
    held_doc = inspect.getdoc(HeldLease) or ""
    expires_doc = inspect.getdoc(HeldLease.expires_at) or ""

    for token in (
        "get_lease",
        "renew",
        "hold_lease",
        "ClientClosedError",
        "LeaseNotActiveError",
        "LeaseLostError",
        "LeaseReleaseError",
        "anchored monotonic",
    ):
        assert token in hold_doc, f"missing {token!r} in PachinkoClient.hold_lease docstring"
        assert token in pull_doc, f"missing {token!r} in PachinkoClient.acquire_lease docstring"

    for name, raw_doc in (
        ("PachinkoClient.hold_lease", hold_doc),
        ("PachinkoClient.acquire_lease", pull_doc),
        ("HeldLease", held_doc),
        ("HeldLease.expires_at", expires_doc),
    ):
        normalized = " ".join(raw_doc.split())
        assert "anchored monotonic" in normalized, (
            f"missing 'anchored monotonic' in {name} docstring"
        )
        assert "not comparable with the local wall clock" in normalized, (
            f"missing local wall clock warning in {name} docstring"
        )
        assert "host suspend" in normalized, f"missing 'host suspend' in {name} docstring"

    assert "limit=0" in pull_doc
    assert "T46" in pull_doc
    assert "client.release" in hold_doc
    assert "client.release" in held_doc


async def test_lost_batch_recovery_workflow_get_lease_renew_hold_lease(
    respx2_router: respx2.MockRouter,
) -> None:
    """Runnable test of Decision 0018 Section 8's `get_lease -> renew -> hold_lease` recovery."""
    # (a) Active lease recovered -> renewed -> held -> renewed in background -> released.
    respx2_router.get(f"{BASE_URL}/consumers/consumer-a/lease").respond(
        HTTPStatus.OK,
        json={
            "lease_id": VALID_UUIDV7,
            "pocket_key": "pocket-1",
            "expires_at": EXPIRES_AT,
            "records": [],
        },
    )
    renew_a = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/renew").mock(
        side_effect=[
            _renew_response(EXPIRES_AT + 30_000),
            _renew_response(EXPIRES_AT + 60_000),
        ],
    )
    release_a = respx2_router.post(f"{BASE_URL}/leases/{VALID_UUIDV7}/release").respond(
        HTTPStatus.OK,
        json={"pocket": "idle", "lease_id": VALID_UUIDV7},
    )
    fake_sleep_a = _FakeSleep()

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as tg:
        lease = await client.get_lease("consumer-a")
        assert lease is not None
        renewed = await client.renew(lease.lease_id, "consumer-a")
        async with client.hold_lease(
            lease.lease_id,
            "consumer-a",
            task_group=tg,
            initial_expires_at=renewed.expires_at,
            policy=LeaseHoldPolicy(sleep=fake_sleep_a),
        ) as held:
            assert held.expires_at == EXPIRES_AT + 30_000
            await fake_sleep_a.wait_started(0)
            fake_sleep_a.release(0)
            await fake_sleep_a.wait_started(1)
            assert held.expires_at == EXPIRES_AT + 60_000

    assert renew_a.call_count == TWO_CALLS
    assert release_a.call_count == 1
    assert held.release_result == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(VALID_UUIDV7),
    )

    # (b) Lease lapses between get_lease and renew -> caught inside tg, sibling unaffected.
    respx2_router.get(f"{BASE_URL}/consumers/consumer-b/lease").respond(
        HTTPStatus.OK,
        json={
            "lease_id": OTHER_UUIDV7,
            "pocket_key": "pocket-2",
            "expires_at": EXPIRES_AT,
            "records": [],
        },
    )
    respx2_router.post(f"{BASE_URL}/leases/{OTHER_UUIDV7}/renew").respond(
        HTTPStatus.CONFLICT,
        json={"error": "lease_not_active", "message": "lapsed"},
    )
    sibling_done = False

    async with PachinkoClient(BASE_URL) as client, anyio.create_task_group() as tg:
        sibling_gate = anyio.Event()

        async def _sibling() -> None:
            nonlocal sibling_done
            await sibling_gate.wait()
            sibling_done = True

        tg.start_soon(_sibling)
        lease_b = await client.get_lease("consumer-b")
        assert lease_b is not None
        with pytest.raises(LeaseNotActiveError):
            await client.renew(lease_b.lease_id, "consumer-b")
        sibling_gate.set()

    assert sibling_done is True

    # (c) get_lease returns None (204) -> hold_lease is not entered.
    respx2_router.get(f"{BASE_URL}/consumers/consumer-c/lease").respond(HTTPStatus.NO_CONTENT)
    async with PachinkoClient(BASE_URL) as client:
        assert await client.get_lease("consumer-c") is None


_RENEW_PATH_STUBS: dict[str, httpx2.Response | Exception] = {
    "renew_lease_not_active": httpx2.Response(
        HTTPStatus.CONFLICT,
        json={"error": "lease_not_active", "message": "expired"},
    ),
    "mixed_base_exception_group": httpx2.Response(
        HTTPStatus.CONFLICT,
        json={"error": "lease_not_active", "message": "expired"},
    ),
    "renew_lease_not_yours": httpx2.Response(
        HTTPStatus.FORBIDDEN,
        json={"error": "lease_not_yours", "message": "not yours"},
    ),
    "renew_retries_exhausted": httpx2.ConnectError("down"),
    "renew_408_exhausted": httpx2.Response(
        HTTPStatus.REQUEST_TIMEOUT,
        json={"error": "request_timeout", "message": "owner busy"},
    ),
    "renew_not_ready_fatal": httpx2.Response(
        HTTPStatus.SERVICE_UNAVAILABLE,
        json={"error": "not_ready", "message": "draining"},
    ),
}
_RELEASE_OK_PATHS = frozenset(
    {
        "normal_return",
        "normal_exit_cancels_inflight_renew",
        "body_raises",
        "outer_cancelled",
        "renew_retries_exhausted",
        "renew_408_exhausted",
        "renew_attempt_timeout_exhausted",
        "renew_not_ready_fatal",
        "renew_sleep_raises_fatal",
    },
)


def _configure_path_routes(
    router: respx2.MockRouter,
    path: str,
    *,
    stall_gate: anyio.Event,
    renew_entered: anyio.Event,
) -> None:
    """Configure `respx2` routes for one path of the all-paths task-cleanup matrix."""
    renew_url = f"{BASE_URL}/leases/{VALID_UUIDV7}/renew"
    release_url = f"{BASE_URL}/leases/{VALID_UUIDV7}/release"
    renew_stub = _RENEW_PATH_STUBS.get(path)
    if isinstance(renew_stub, Exception):
        router.post(renew_url).mock(side_effect=renew_stub)
    elif renew_stub is not None:
        router.post(renew_url).mock(return_value=renew_stub)
    elif path in {"renew_attempt_timeout_exhausted", "normal_exit_cancels_inflight_renew"}:

        async def _stalled_renew(_request: httpx2.Request) -> httpx2.Response:
            renew_entered.set()
            await stall_gate.wait()
            return _renew_response()

        router.post(renew_url).mock(side_effect=_stalled_renew)

    if path in _RELEASE_OK_PATHS:
        router.post(release_url).respond(
            HTTPStatus.OK,
            json={"pocket": "queued", "lease_id": VALID_UUIDV7},
        )
    elif path == "release_fails":
        router.post(release_url).respond(
            HTTPStatus.SERVICE_UNAVAILABLE,
            json={"error": "not_ready", "message": "draining"},
        )
    elif path == "release_timeout":

        async def _stalled_release(_request: httpx2.Request) -> httpx2.Response:
            await stall_gate.wait()
            return _release_response()

        router.post(release_url).mock(side_effect=_stalled_release)


@dataclass(frozen=True, slots=True)
class _CleanupEnv:
    client: PachinkoClient
    supplied: httpx2.AsyncClient | None
    tg: anyio.abc.TaskGroup
    fake_sleep: _FakeSleep
    policy: LeaseHoldPolicy
    body_gate: anyio.Event
    renew_entered: anyio.Event
    on_active: Callable[[], None]


async def _run_cleanup_body(path: str, env: _CleanupEnv) -> None:
    """Run the `hold_lease` body for one non-cancellation matrix path."""
    cancelled_cls = anyio.get_cancelled_exc_class()
    async with env.client.hold_lease(
        VALID_UUIDV7,
        "consumer-1",
        task_group=env.tg,
        policy=env.policy,
    ):
        await env.fake_sleep.wait_started(0)
        env.on_active()
        if path in {"normal_return", "release_fails", "release_timeout"}:
            return
        if path == "normal_exit_cancels_inflight_renew":
            env.fake_sleep.release(0)
            await env.renew_entered.wait()
            return
        if path == "body_raises":
            msg = "boom"
            raise ValueError(msg)
        if path == "mixed_base_exception_group":
            env.fake_sleep.release(0)
            try:
                await env.body_gate.wait()
            except cancelled_cls as cancelled:
                group_msg = "mixed"
                raise BaseExceptionGroup(group_msg, [cancelled, ValueError("boom")]) from None
            return
        if path == "renew_client_closed_fatal":
            assert env.supplied is not None
            await env.supplied.aclose()
        env.fake_sleep.release(0)
        if path in {"renew_retries_exhausted", "renew_408_exhausted"}:
            await env.fake_sleep.wait_started(1)
            env.fake_sleep.release(1)
        await env.body_gate.wait()


async def _drive_cleanup_path(path: str, env: _CleanupEnv) -> None:
    """Execute one path inside `hold_lease`, swallowing its expected terminal outcome."""
    if path in {"startup_aborted", "outer_cancelled"}:
        with anyio.CancelScope() as outer:
            if path == "startup_aborted":
                outer.cancel()
            async with env.client.hold_lease(
                VALID_UUIDV7,
                "consumer-1",
                task_group=env.tg,
                policy=env.policy,
            ):
                if path == "startup_aborted":
                    pytest.fail("body must not run")
                await env.fake_sleep.wait_started(0)
                env.on_active()
                outer.cancel()
                await anyio.lowlevel.checkpoint()
        assert outer.cancelled_caught is True
        return

    expected_exc: type[BaseException] | None = {
        "normal_return": None,
        "normal_exit_cancels_inflight_renew": None,
        "body_raises": ValueError,
        "mixed_base_exception_group": ExceptionGroup,
        "release_fails": LeaseReleaseError,
        "release_timeout": LeaseReleaseError,
    }.get(path, LeaseLostError)

    if expected_exc is None:
        await _run_cleanup_body(path, env)
    else:
        with pytest.raises(expected_exc):
            await _run_cleanup_body(path, env)


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("normal_return", id="normal-return"),
        pytest.param("normal_exit_cancels_inflight_renew", id="normal-exit-cancels-inflight"),
        pytest.param("body_raises", id="body-raises"),
        pytest.param("mixed_base_exception_group", id="mixed-base-exception-group"),
        pytest.param("outer_cancelled", id="outer-cancelled"),
        pytest.param("renew_lease_not_active", id="renew-lease-not-active"),
        pytest.param("renew_lease_not_yours", id="renew-lease-not-yours"),
        pytest.param("renew_retries_exhausted", id="renew-retries-exhausted"),
        pytest.param("renew_408_exhausted", id="renew-408-exhausted"),
        pytest.param("renew_attempt_timeout_exhausted", id="renew-attempt-timeout-exhausted"),
        pytest.param("renew_not_ready_fatal", id="renew-not-ready-fatal"),
        pytest.param("renew_client_closed_fatal", id="renew-client-closed-fatal"),
        pytest.param("renew_sleep_raises_fatal", id="renew-sleep-raises-fatal"),
        pytest.param("release_fails", id="release-fails"),
        pytest.param("release_timeout", id="release-timeout"),
        pytest.param("startup_aborted", id="startup-aborted"),
    ],
)
async def test_no_helper_task_outlives_hold_lease_and_siblings_keep_running_across_all_paths(
    respx2_cancel_router: respx2.MockRouter,
    path: str,
) -> None:
    """Every path cleans up the helper task before exit while sibling tasks keep running."""
    stall_gate = anyio.Event()
    renew_entered = anyio.Event()
    body_gate = anyio.Event()
    sibling_stop = anyio.Event()
    _configure_path_routes(
        respx2_cancel_router,
        path,
        stall_gate=stall_gate,
        renew_entered=renew_entered,
    )

    fake_sleep = _FakeSleep()
    if path == "renew_sleep_raises_fatal":
        fake_sleep.fail_on(0, RuntimeError("sleep boom"), sync=False)

    # Tiny real timeouts only where `move_on_after` must fire promptly in the matrix.
    policy = LeaseHoldPolicy(
        renew_attempt_timeout=(
            TINY_TIMEOUT_SECONDS if path == "renew_attempt_timeout_exhausted" else 10.0
        ),
        renew_retry_delays=(
            (0.0,) if path in {"renew_retries_exhausted", "renew_408_exhausted"} else ()
        ),
        release_timeout=TINY_TIMEOUT_SECONDS if path == "release_timeout" else 5.0,
        sleep=fake_sleep,
    )
    supplied = httpx2.AsyncClient() if path == "renew_client_closed_fatal" else None
    sibling_ticks = 0
    during_extra_tasks = 0

    try:
        async with (
            _watchdog(
                fake_sleep=fake_sleep,
                events=[stall_gate, renew_entered, body_gate, sibling_stop],
            ) as wd,
            PachinkoClient(BASE_URL, http_client=supplied) as client,
            anyio.create_task_group() as tg,
        ):

            async def _sibling() -> None:
                nonlocal sibling_ticks
                while not sibling_stop.is_set():
                    sibling_ticks += 1
                    await anyio.lowlevel.checkpoint()

            tg.start_soon(_sibling)
            await anyio.lowlevel.checkpoint()
            tasks_before = {task.id for task in anyio.get_running_tasks()}

            def _record_during() -> None:
                nonlocal during_extra_tasks
                during_tasks = {task.id for task in anyio.get_running_tasks()}
                during_extra_tasks = len(during_tasks - tasks_before)

            env = _CleanupEnv(
                client=client,
                supplied=supplied,
                tg=tg,
                fake_sleep=fake_sleep,
                policy=policy,
                body_gate=body_gate,
                renew_entered=renew_entered,
                on_active=_record_during,
            )
            await _drive_cleanup_path(path, env)

            # Immediately after hold_lease exits (while tg is still open), helper task is gone.
            tasks_after = {task.id for task in anyio.get_running_tasks()}
            calls_at_exit = respx2_cancel_router.calls.call_count
            ticks_at_exit = sibling_ticks
            await anyio.lowlevel.checkpoint()
            await anyio.lowlevel.checkpoint()
            ticks_after_exit = sibling_ticks
            calls_after_exit = respx2_cancel_router.calls.call_count
            sibling_stop.set()
    finally:
        if supplied is not None and not supplied.is_closed:
            await supplied.aclose()

    assert not wd.fired
    if path != "startup_aborted":
        assert during_extra_tasks == 1
    assert tasks_after == tasks_before
    assert fake_sleep.active == 0
    assert calls_after_exit == calls_at_exit
    assert ticks_after_exit > ticks_at_exit
