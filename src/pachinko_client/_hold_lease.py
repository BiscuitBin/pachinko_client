# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Live lease `hold()` context manager, renewal loop, and Round 5 error types (decision 0021)."""

import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from enum import Enum
from http import HTTPStatus
from types import TracebackType
from typing import TypeVar

import anyio
import anyio.lowlevel
from anyio.abc import TaskGroup, TaskStatus

from pachinko_client._codecs import LeaseId, validate_identifier
from pachinko_client._errors import (
    InvalidArgumentError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    PachinkoError,
    RequestTimeoutError,
    TransportError,
    TransportTimeoutError,
)
from pachinko_client._types import LeaseHoldTarget, ReleaseResult, RenewResult

_MIN_RENEW_GAP_SECONDS: float = 1.0
_RENEW_ATTEMPT_TIMEOUT_SECONDS: float = 10.0
_RENEW_RETRY_BASE_DELAY_SECONDS: float = 1.0
_RENEW_RETRY_MAX_DELAY_SECONDS: float = 16.0
_RELEASE_TIMEOUT_SECONDS: float = 5.0
_MAX_SLEEP_SECONDS: float = 86_400.0  # 1 day; bounds each individual sleep / move_on_after
_MAX_ESTIMATED_REMAINING_MS: int = 3_153_600_000_000  # 100 years in ms; absurd-value guard

_TYPE_NAME_DESCRIPTOR = type.__dict__["__name__"]
_MAX_CAUSE_NAME_LENGTH = 128
_UNNAMED_CAUSE = "<unnamed exception class>"


def _safe_cause_class_name(cause: BaseException) -> str:
    """Return the cause's real class name as an exact, printable `str`, never raising."""
    name = str.__str__(_TYPE_NAME_DESCRIPTOR.__get__(type(cause)))
    if len(name) > _MAX_CAUSE_NAME_LENGTH or not str.isidentifier(name):
        return _UNNAMED_CAUSE
    return name


def _reconstruct_lease_lost_error(
    exc_cls: type["LeaseLostError"],
    lease_id: LeaseId,
    consumer_id: str,
    cause: Exception,
) -> "LeaseLostError":
    return exc_cls(lease_id, consumer_id, cause)


def _reconstruct_lease_release_error(
    exc_cls: type["LeaseReleaseError"],
    lease_id: LeaseId,
    consumer_id: str,
    cause: Exception | None,
) -> "LeaseReleaseError":
    return exc_cls(lease_id, consumer_id, cause, timed_out=cause is None)


class LeaseLostError(PachinkoError):
    """Raised when lease renewal fails, exhausts retries, or continuation pull proves loss."""

    lease_id: LeaseId
    consumer_id: str
    cause: Exception

    def __init__(self, lease_id: LeaseId, consumer_id: str, cause: Exception) -> None:
        """Store validated `lease_id`, `consumer_id`, and the underlying `Exception` cause."""
        raw_lease_id: object = lease_id
        if not isinstance(raw_lease_id, LeaseId):
            msg = "lease_id must be a LeaseId instance."
            raise InvalidArgumentError(msg)
        validated_consumer_id = validate_identifier(
            consumer_id,
            field="consumer_id",
            allow_empty=False,
        )
        raw_cause: object = cause
        if not isinstance(raw_cause, Exception):
            msg = "cause must be an Exception instance."
            raise InvalidArgumentError(msg)
        self.lease_id = raw_lease_id
        self.consumer_id = validated_consumer_id
        self.cause = raw_cause
        cause_name = _safe_cause_class_name(raw_cause)
        detail = (
            f"Lease {raw_lease_id.value} for consumer {validated_consumer_id!r} "
            f"was lost ({cause_name}); see the cause attribute."
        )
        super().__init__(detail)

    def __reduce__(
        self,
    ) -> tuple[Callable[..., "LeaseLostError"], tuple[object, ...], dict[str, object]]:
        """Support `copy` and `pickle` (including `add_note` notes)."""
        return (
            _reconstruct_lease_lost_error,
            (type(self), self.lease_id, self.consumer_id, self.cause),
            self.__dict__,
        )


class LeaseReleaseError(PachinkoError):
    """Raised when `hold()`'s exit release (or unwanted-lease cleanup) fails or times out."""

    lease_id: LeaseId
    consumer_id: str
    cause: Exception | None
    timed_out: bool

    def __init__(
        self,
        lease_id: LeaseId,
        consumer_id: str,
        cause: Exception | None,
        *,
        timed_out: bool,
    ) -> None:
        """Store validated lease metadata, timeout flag, and optional underlying `Exception`."""
        raw_lease_id: object = lease_id
        if not isinstance(raw_lease_id, LeaseId):
            msg = "lease_id must be a LeaseId instance."
            raise InvalidArgumentError(msg)
        validated_consumer_id = validate_identifier(
            consumer_id,
            field="consumer_id",
            allow_empty=False,
        )
        raw_timed_out: object = timed_out
        if not isinstance(raw_timed_out, bool):
            msg = "timed_out must be a bool."
            raise InvalidArgumentError(msg)
        raw_cause: object = cause
        if raw_timed_out:
            if raw_cause is not None:
                msg = "cause must be None when timed_out is True."
                raise InvalidArgumentError(msg)
            validated_cause: Exception | None = None
            detail = (
                f"Exit release for lease {raw_lease_id.value} "
                f"(consumer {validated_consumer_id!r}) timed out."
            )
        else:
            if not isinstance(raw_cause, Exception):
                msg = "cause must be an Exception instance when timed_out is False."
                raise InvalidArgumentError(msg)
            validated_cause = raw_cause
            cause_name = _safe_cause_class_name(raw_cause)
            detail = (
                f"Exit release for lease {raw_lease_id.value} "
                f"(consumer {validated_consumer_id!r}) failed ({cause_name}); "
                "see the cause attribute."
            )
        self.lease_id = raw_lease_id
        self.consumer_id = validated_consumer_id
        self.cause = validated_cause
        self.timed_out = raw_timed_out
        super().__init__(detail)

    def __reduce__(
        self,
    ) -> tuple[Callable[..., "LeaseReleaseError"], tuple[object, ...], dict[str, object]]:
        """Support `copy` and `pickle` (including `add_note` notes)."""
        return (
            _reconstruct_lease_release_error,
            (type(self), self.lease_id, self.consumer_id, self.cause),
            self.__dict__,
        )


@dataclass(frozen=True, slots=True)
class HoldTiming:
    """Private timing constants and clock/sleep hooks for `hold()` and tests (decision 0021)."""

    min_renew_gap: float = _MIN_RENEW_GAP_SECONDS
    renew_attempt_timeout: float = _RENEW_ATTEMPT_TIMEOUT_SECONDS
    renew_retry_base_delay: float = _RENEW_RETRY_BASE_DELAY_SECONDS
    renew_retry_max_delay: float = _RENEW_RETRY_MAX_DELAY_SECONDS
    release_timeout: float = _RELEASE_TIMEOUT_SECONDS
    wall_time: Callable[[], float] = time.time
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep


DEFAULT_HOLD_TIMING: HoldTiming = HoldTiming()


@dataclass(frozen=True, slots=True)
class LiveHoldBindings:
    """Client operations injected by `PachinkoClient` to keep module imports acyclic."""

    ensure_open: Callable[[], None]
    renew: Callable[[LeaseId | str, str], Awaitable[RenewResult]]
    release: Callable[[LeaseId | str, str], Awaitable[ReleaseResult]]
    held_lease_ids: set[LeaseId]
    get_timing: Callable[[], HoldTiming]


class _CycleOutcome(Enum):
    CONTINUE = "continue"
    STOP = "stop"


@dataclass(frozen=True, slots=True)
class _ScheduleAnchor:
    """Monotonic schedule anchored from one `(expires_at, wall_s, mono_s)` observation."""

    expires_at: int
    expiry_mono: float
    desired_mono: float


def _anchor_schedule(
    *,
    expires_at: int,
    wall_s: float,
    mono_s: float,
    min_renew_gap: float,
) -> _ScheduleAnchor:
    """Anchor monotonic expiry and desired renew instant from `expires_at` and clocks."""
    wall_ms = round(wall_s * 1000.0)
    remaining_ms = expires_at - wall_ms
    clamped_ms = max(
        -_MAX_ESTIMATED_REMAINING_MS,
        min(remaining_ms, _MAX_ESTIMATED_REMAINING_MS),
    )
    remaining_s = clamped_ms / 1000.0
    expiry_mono = mono_s + remaining_s
    desired_mono = mono_s if remaining_s <= min_renew_gap else mono_s + (remaining_s / 2.0)
    return _ScheduleAnchor(
        expires_at=expires_at,
        expiry_mono=expiry_mono,
        desired_mono=desired_mono,
    )


@dataclass(frozen=True, slots=True)
class _BodyExitInfo:
    """Classified result of exiting `body_scope` at the start of `__aexit__`."""

    suppressed: bool
    outer_cancelled: bool
    body_exc: BaseException | None


def _is_pure_cancellation(exc: BaseException, cancelled_cls: type[BaseException]) -> bool:
    """Return True iff `exc` is a cancellation or a `BaseExceptionGroup` of cancellations only."""
    if isinstance(exc, cancelled_cls):
        return True
    if isinstance(exc, BaseExceptionGroup):
        _, non_cancelled = exc.split(cancelled_cls)
        return non_cancelled is None
    return False


def _classify_body_exit(
    *,
    exc_val: BaseException | None,
    suppressed: bool,
    raised_remainder: BaseException | None,
    cancelled_cls: type[BaseException],
) -> _BodyExitInfo:
    """Classify the body exit after `body_scope.__exit__`."""
    effective_exc = (
        raised_remainder if raised_remainder is not None else (None if suppressed else exc_val)
    )
    if effective_exc is None:
        return _BodyExitInfo(
            suppressed=suppressed,
            outer_cancelled=False,
            body_exc=None,
        )
    if _is_pure_cancellation(effective_exc, cancelled_cls):
        return _BodyExitInfo(
            suppressed=suppressed,
            outer_cancelled=True,
            body_exc=None,
        )
    return _BodyExitInfo(
        suppressed=suppressed,
        outer_cancelled=False,
        body_exc=effective_exc,
    )


def _flatten_leaf_ids(exc: BaseException) -> list[int]:
    """Return object identities of all non-group leaf exceptions in DFS order."""
    if isinstance(exc, BaseExceptionGroup):
        leaves: list[int] = []
        for child in exc.exceptions:
            leaves.extend(_flatten_leaf_ids(child))
        return leaves
    return [id(exc)]


def _is_rebuilt_body_group(candidate: BaseException, body_exc: BaseException) -> bool:
    """Return True iff `candidate` is `body_exc` itself or trio's rebuilt group of it."""
    if candidate is body_exc:
        return True
    return (
        isinstance(body_exc, BaseExceptionGroup)
        and isinstance(candidate, BaseExceptionGroup)
        and _flatten_leaf_ids(candidate) == _flatten_leaf_ids(body_exc)
    )


def _matches_unwrapped_body_exc(
    tg_exc: BaseException,
    *,
    body_exc: BaseException,
    cancelled_cls: type[BaseException],
) -> bool:
    """Apply the probed M2/M3 top-level unwrap rule for `tg.__aexit__(body_exc)`."""
    if isinstance(tg_exc, cancelled_cls):
        return True
    if not isinstance(tg_exc, BaseExceptionGroup):
        return False
    # Drop ONLY top-level cancellation children (never `split()`, which splits inside
    # the body's own group — decision 0021 M3=A1=N1).
    remaining = [child for child in tg_exc.exceptions if not isinstance(child, cancelled_cls)]
    return len(remaining) == 1 and _is_rebuilt_body_group(remaining[0], body_exc)


def _attach_secondary_notes(
    target: BaseException,
    *,
    renew_error: LeaseLostError | None,
    release_error: LeaseReleaseError | None,
) -> None:
    """Attach secondary `LeaseLostError` and/or `LeaseReleaseError` details via `add_note`."""
    if renew_error is not None:
        target.add_note(
            f"Background lease renewal also failed ({type(renew_error).__name__}: {renew_error})",
        )
    if release_error is not None:
        target.add_note(
            f"Exit lease release also failed ({type(release_error).__name__}: {release_error})",
        )


async def _run_bounded_release_call(
    *,
    release: Callable[[LeaseId | str, str], Awaitable[ReleaseResult]],
    lease_id: LeaseId,
    consumer_id: str,
    deadline_seconds: float,
) -> tuple[ReleaseResult | None, LeaseReleaseError | None]:
    """Run one bounded `release`, returning `(result, None)` or `(None, error)`."""
    caught: Exception | None = None
    with anyio.move_on_after(min(deadline_seconds, _MAX_SLEEP_SECONDS)):
        try:
            result = await release(lease_id, consumer_id)
        except Exception as exc:  # noqa: BLE001 -- bounded release wraps every Exception into LeaseReleaseError (decisions 0018 and 0021).
            caught = exc
        else:
            return result, None

    if caught is not None:
        return None, LeaseReleaseError(
            lease_id,
            consumer_id,
            caught,
            timed_out=False,
        )
    return None, LeaseReleaseError(
        lease_id,
        consumer_id,
        None,
        timed_out=True,
    )


async def build_pull_lease_lost(
    *,
    bindings: LiveHoldBindings,
    lease_id: LeaseId,
    consumer_id: str,
    unwanted_lease_id: LeaseId | None,
) -> tuple[LeaseLostError, LeaseNotActiveError]:
    """Release an unheld unwanted lease from unfenced pull and build `LeaseLostError`."""
    unwanted_release_error: LeaseReleaseError | None = None
    unwanted_held_by_client = False
    if unwanted_lease_id is not None:
        if unwanted_lease_id in bindings.held_lease_ids:
            unwanted_held_by_client = True
        else:
            timing = bindings.get_timing()
            with anyio.CancelScope(shield=True):
                _, unwanted_release_error = await _run_bounded_release_call(
                    release=bindings.release,
                    lease_id=unwanted_lease_id,
                    consumer_id=consumer_id,
                    deadline_seconds=timing.release_timeout,
                )
        cause_msg = (
            f"Lease {lease_id.value} is no longer active "
            f"(pull returned different lease {unwanted_lease_id.value})."
        )
    else:
        cause_msg = f"Lease {lease_id.value} is no longer active (pull returned no_pocket)."

    cause = LeaseNotActiveError(
        status_code=HTTPStatus.CONFLICT,
        code="lease_not_active",
        message=cause_msg,
    )
    lost = LeaseLostError(lease_id, consumer_id, cause)
    if unwanted_lease_id is not None:
        if unwanted_held_by_client:
            lost.add_note(
                f"Lease {unwanted_lease_id.value} was not released because this client holds it.",
            )
        elif unwanted_release_error is not None:
            lost.add_note(
                f"Releasing unwanted lease {unwanted_lease_id.value} also failed "
                f"({type(unwanted_release_error).__name__}: {unwanted_release_error})",
            )
    return lost, cause


_LiveLeaseT = TypeVar("_LiveLeaseT")


class _LeaseHoldContextManager(AbstractAsyncContextManager[_LiveLeaseT]):
    """Async context manager backing `Batch.hold()` and `Lease.hold()` (decision 0021)."""

    __slots__ = (
        "_bindings",
        "_body_scope",
        "_lease",
        "_renew_done",
        "_renew_error",
        "_renew_scope",
        "_target",
        "_tg",
        "_timing",
    )

    def __init__(
        self,
        lease: _LiveLeaseT,
        target: LeaseHoldTarget,
        bindings: LiveHoldBindings,
    ) -> None:
        """Defer all lifecycle and state checks until `__aenter__`."""
        self._lease = lease
        self._target = target
        self._bindings = bindings
        self._timing: HoldTiming = DEFAULT_HOLD_TIMING
        self._tg: TaskGroup
        self._renew_scope: anyio.CancelScope
        self._renew_done: anyio.Event
        self._body_scope: anyio.CancelScope
        self._renew_error: LeaseLostError | None = None

    def _is_lease_stopped(self) -> bool:
        """Return True once the lease is released or confirmed ended on the service."""
        return self._target.get_release_result() is not None or self._target.live.ended_on_service

    def _anchor_now(self, expires_at: int, *, mono_s: float | None = None) -> _ScheduleAnchor:
        """Anchor a fresh schedule from `expires_at` and the current virtual/real clocks."""
        current_mono = self._timing.monotonic() if mono_s is None else mono_s
        return _anchor_schedule(
            expires_at=expires_at,
            wall_s=self._timing.wall_time(),
            mono_s=current_mono,
            min_renew_gap=self._timing.min_renew_gap,
        )

    def _record_renew_loss(self, cause: Exception) -> None:
        """Record a fatal renewal failure, persist confirmed end if 409/403, and cancel body."""
        if self._is_lease_stopped():
            return
        if isinstance(cause, (LeaseNotActiveError, LeaseNotYoursError)):
            self._target.mark_ended_on_service()
        self._renew_error = LeaseLostError(
            self._target.lease_id,
            self._target.consumer_id,
            cause,
        )
        self._body_scope.cancel()

    async def _sleep_interruptible(self, delay_seconds: float) -> None:
        """Sleep `delay_seconds` in `live.wait_scope` so expiry advances or stop events wake it."""
        if delay_seconds <= 0.0:
            return
        wait_scope = anyio.CancelScope()
        self._target.live.wait_scope = wait_scope
        try:
            with wait_scope:
                await self._timing.sleep(min(delay_seconds, _MAX_SLEEP_SECONDS))
        finally:
            if self._target.live.wait_scope is wait_scope:
                self._target.live.wait_scope = None

    async def _attempt_single_renew_locked(self, attempt_bound: float) -> Exception | None:
        """Run one bounded `renew` attempt while holding the per-object lock."""
        caught: Exception | None = None
        with anyio.move_on_after(min(attempt_bound, _MAX_SLEEP_SECONDS)):
            try:
                renewed = await self._bindings.renew(
                    self._target.lease_id,
                    self._target.consumer_id,
                )
            except (TransportError, RequestTimeoutError) as exc:
                caught = exc
            else:
                if not self._is_lease_stopped():
                    self._target.update_expires_at(renewed.expires_at)
                return None

        if caught is not None:
            return caught
        msg = f"Lease renew attempt exceeded {attempt_bound}s deadline."
        return TransportTimeoutError(msg)

    async def _run_locked_renew_attempt(
        self,
        anchor: _ScheduleAnchor,
        *,
        attempt: int,
        last_error: Exception | None,
    ) -> tuple[_CycleOutcome | None, _ScheduleAnchor, Exception | None]:
        """Acquire the per-object lock and run one bounded renew attempt if still due."""
        # Lock acquisition stays outside move_on_after so waiting on explicit
        # release()/pull()/renew() is never counted as an attempt timeout (A1=N4).
        async with self._target.live.lock:
            if self._renew_scope.cancel_called or self._is_lease_stopped():
                return _CycleOutcome.STOP, anchor, None

            # Return to waiting ONLY if expires_at strictly advanced since the wait began;
            # never reschedule a due renew while expires_at is unchanged (Round 3 N2).
            current_expires_at = self._target.get_expires_at()
            if current_expires_at > anchor.expires_at:
                return _CycleOutcome.CONTINUE, self._anchor_now(current_expires_at), None

            if attempt == 0:
                attempt_bound = self._timing.renew_attempt_timeout
            else:
                remaining_to_expiry = anchor.expiry_mono - self._timing.monotonic()
                if remaining_to_expiry <= 0.0:
                    if last_error is not None:
                        self._record_renew_loss(last_error)
                    return _CycleOutcome.STOP, anchor, None
                attempt_bound = min(
                    self._timing.renew_attempt_timeout,
                    remaining_to_expiry,
                )

            attempt_error = await self._attempt_single_renew_locked(attempt_bound)
        return None, anchor, attempt_error

    async def _wait_retry_backoff(
        self,
        anchor: _ScheduleAnchor,
        *,
        backoff: float,
        last_error: Exception,
    ) -> tuple[_CycleOutcome | None, _ScheduleAnchor, float]:
        """Check remaining budget, sleep for bounded backoff, and re-check after waking."""
        current_expires_at = self._target.get_expires_at()
        if current_expires_at > anchor.expires_at:
            return _CycleOutcome.CONTINUE, self._anchor_now(current_expires_at), backoff

        now_mono = self._timing.monotonic()
        delay = min(backoff, self._timing.renew_retry_max_delay)
        exhausted = now_mono >= anchor.expiry_mono or (now_mono + delay) >= anchor.expiry_mono
        if exhausted or self._renew_scope.cancel_called:
            if exhausted:
                self._record_renew_loss(last_error)
            return _CycleOutcome.STOP, anchor, backoff

        next_backoff = min(backoff * 2.0, self._timing.renew_retry_max_delay)
        await self._sleep_interruptible(delay)

        if self._renew_scope.cancel_called or self._is_lease_stopped():
            return _CycleOutcome.STOP, anchor, next_backoff

        current_expires_at = self._target.get_expires_at()
        if current_expires_at > anchor.expires_at:
            return _CycleOutcome.CONTINUE, self._anchor_now(current_expires_at), next_backoff

        if self._timing.monotonic() >= anchor.expiry_mono:
            self._record_renew_loss(last_error)
            return _CycleOutcome.STOP, anchor, next_backoff

        return None, anchor, next_backoff

    async def _run_renew_cycle(
        self,
        anchor: _ScheduleAnchor,
    ) -> tuple[_CycleOutcome, _ScheduleAnchor, float | None]:
        """Run one due renew attempt plus bounded exponential backoff retries until expiry."""
        attempt = 0
        backoff = self._timing.renew_retry_base_delay
        last_error: Exception | None = None
        last_attempt_mono: float | None = None

        while not self._renew_scope.cancel_called and not self._is_lease_stopped():
            step_outcome, next_anchor, attempt_error = await self._run_locked_renew_attempt(
                anchor,
                attempt=attempt,
                last_error=last_error,
            )
            if step_outcome is not None:
                return step_outcome, next_anchor, last_attempt_mono

            last_attempt_mono = self._timing.monotonic()
            if self._is_lease_stopped():
                return _CycleOutcome.STOP, anchor, last_attempt_mono
            if attempt_error is None:
                new_anchor = self._anchor_now(
                    self._target.get_expires_at(),
                    mono_s=last_attempt_mono,
                )
                return _CycleOutcome.CONTINUE, new_anchor, last_attempt_mono

            last_error = attempt_error
            retry_outcome, next_anchor, backoff = await self._wait_retry_backoff(
                anchor,
                backoff=backoff,
                last_error=last_error,
            )
            if retry_outcome is not None:
                return retry_outcome, next_anchor, last_attempt_mono
            attempt += 1

        return _CycleOutcome.STOP, anchor, last_attempt_mono

    async def _renew_loop(
        self,
        *,
        task_status: TaskStatus[None] = anyio.TASK_STATUS_IGNORED,
    ) -> None:
        """Renew the lease at half remaining time inside `renew_scope` until stopped or lost."""
        try:
            with self._renew_scope:
                await anyio.lowlevel.checkpoint_if_cancelled()
                task_status.started()
                anchor = self._anchor_now(self._target.get_expires_at())
                last_attempt_mono: float | None = None
                while not self._renew_scope.cancel_called and not self._is_lease_stopped():
                    target_mono = anchor.desired_mono
                    if last_attempt_mono is not None:
                        target_mono = max(
                            target_mono,
                            last_attempt_mono + self._timing.min_renew_gap,
                        )
                    wait_delay = target_mono - self._timing.monotonic()
                    if wait_delay > 0.0:
                        sleep_chunk = min(wait_delay, _MAX_SLEEP_SECONDS)
                        await self._sleep_interruptible(sleep_chunk)
                        if self._renew_scope.cancel_called or self._is_lease_stopped():
                            return
                        current_expires_at = self._target.get_expires_at()
                        if current_expires_at > anchor.expires_at:
                            anchor = self._anchor_now(current_expires_at)
                            continue
                        if sleep_chunk < wait_delay and self._timing.monotonic() < target_mono:
                            continue

                    outcome, anchor, cycle_attempt_mono = await self._run_renew_cycle(anchor)
                    if cycle_attempt_mono is not None:
                        last_attempt_mono = cycle_attempt_mono
                    if outcome is _CycleOutcome.STOP:
                        return
        except Exception as exc:  # noqa: BLE001 -- renew loop never raises an Exception into the task group (decisions 0018 and 0021).
            self._record_renew_loss(exc)
        finally:
            self._renew_done.set()

    async def _exit_task_group(
        self,
        *,
        body_exc: BaseException | None,
        cancelled_cls: type[BaseException],
    ) -> None:
        """Exit the owned task group, applying the probed M2/M3/N4 unwrap rule."""
        if body_exc is None:
            await self._tg.__aexit__(None, None, None)
            return
        try:
            await self._tg.__aexit__(type(body_exc), body_exc, body_exc.__traceback__)
        except BaseException as tg_exc:
            if _matches_unwrapped_body_exc(
                tg_exc,
                body_exc=body_exc,
                cancelled_cls=cancelled_cls,
            ):
                return
            raise

    async def _resolve_exit_outcome(
        self,
        exit_info: _BodyExitInfo,
        *,
        renew_error: LeaseLostError | None,
        release_error: LeaseReleaseError | None,
    ) -> bool:
        """Apply Decision 0018 Section 8 exception precedence and pending cancellation."""
        if exit_info.outer_cancelled or exit_info.body_exc is not None:
            return False

        await anyio.lowlevel.checkpoint_if_cancelled()

        if renew_error is not None:
            if release_error is not None:
                renew_error.add_note(
                    f"Exit lease release also failed "
                    f"({type(release_error).__name__}: {release_error})",
                )
            raise renew_error from renew_error.cause

        if release_error is not None:
            if release_error.cause is not None:
                raise release_error from release_error.cause
            raise release_error

        return exit_info.suppressed

    def _validate_enter_state(self) -> None:
        """Validate client-open and lease active/unheld invariants before starting hold()."""
        self._bindings.ensure_open()
        if self._target.get_release_result() is not None:
            msg = "Cannot enter hold() on a lease that has already been released."
            raise InvalidArgumentError(msg)
        if self._target.live.ended_on_service:
            msg = "Cannot enter hold() on a lease that has already ended on the service."
            raise InvalidArgumentError(msg)
        if self._target.live.is_held:
            msg = "Cannot re-enter hold() while this lease is already held."
            raise InvalidArgumentError(msg)
        if self._target.lease_id in self._bindings.held_lease_ids:
            msg = f"Lease {self._target.lease_id.value} is already held on this PachinkoClient."
            raise InvalidArgumentError(msg)

    async def _cleanup_failed_enter_tg(
        self,
        tg: TaskGroup,
        *,
        exc: BaseException,
        cancelled_cls: type[BaseException],
    ) -> None:
        """Tear down an entered task group if startup fails before the body begins."""
        if _is_pure_cancellation(exc, cancelled_cls):
            await tg.__aexit__(None, None, None)
            return
        try:
            await tg.__aexit__(type(exc), exc, exc.__traceback__)
        except BaseException as tg_exc:
            if not _matches_unwrapped_body_exc(
                tg_exc,
                body_exc=exc,
                cancelled_cls=cancelled_cls,
            ):
                raise

    async def __aenter__(self) -> _LiveLeaseT:
        """Validate open/active/held state, start scoped task group, and arm delayed shielding."""
        self._validate_enter_state()
        await anyio.lowlevel.checkpoint_if_cancelled()

        self._renew_scope = anyio.CancelScope()
        self._renew_done = anyio.Event()
        self._body_scope = anyio.CancelScope()
        self._renew_error = None

        self._target.live.is_held = True
        self._bindings.held_lease_ids.add(self._target.lease_id)
        entered = False
        tg_entered = False
        cancelled_cls = anyio.get_cancelled_exc_class()
        tg = anyio.create_task_group()
        try:
            await tg.__aenter__()
            tg_entered = True
            self._timing = self._bindings.get_timing()
            await tg.start(self._renew_loop)
            # Synchronously shield renewal and enter body_scope with zero checkpoint.
            self._renew_scope.shield = True
            self._body_scope.__enter__()
            self._tg = tg
            entered = True
        except BaseException as exc:
            self._renew_scope.cancel()
            if tg_entered:
                await self._cleanup_failed_enter_tg(tg, exc=exc, cancelled_cls=cancelled_cls)
            raise
        finally:
            if not entered:
                self._target.live.is_held = False
                self._bindings.held_lease_ids.discard(self._target.lease_id)

        return self._lease

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        """Stop renewal, exit task group, run shielded bounded release, and resolve precedence."""
        cancelled_cls = anyio.get_cancelled_exc_class()
        suppressed = False
        body_exit_returned = False
        raised_remainder: BaseException | None = None
        renew_error: LeaseLostError | None = None
        release_error: LeaseReleaseError | None = None
        exit_info: _BodyExitInfo
        try:
            suppressed = bool(self._body_scope.__exit__(exc_type, exc_val, exc_tb))
            body_exit_returned = True
        finally:
            if not body_exit_returned:
                raised_remainder = sys.exception()
            exit_info = _classify_body_exit(
                exc_val=exc_val,
                suppressed=suppressed,
                raised_remainder=raised_remainder,
                cancelled_cls=cancelled_cls,
            )

            # One tracking-rollback finally wrapping all three cleanup stages (M1, N3, N6).
            try:
                # Shielded block 1: stop the renew task and wait for it (nothing more).
                with anyio.CancelScope(shield=True):
                    self._renew_scope.cancel()
                    await self._renew_done.wait()

                # Unshielded tg.__aexit__ wrapped in try/finally so Shielded block 2
                # and notes STILL run even if tg.__aexit__ raises outer Cancelled.
                try:
                    await self._exit_task_group(
                        body_exc=exit_info.body_exc,
                        cancelled_cls=cancelled_cls,
                    )
                finally:
                    renew_error = self._renew_error
                    skip_release = (
                        self._target.get_release_result() is not None
                        or self._target.live.ended_on_service
                        or (
                            renew_error is not None
                            and isinstance(
                                renew_error.cause,
                                (LeaseNotActiveError, LeaseNotYoursError),
                            )
                        )
                    )

                    # Shielded block 2: bounded exit release outside tg.
                    if not skip_release:
                        with anyio.CancelScope(shield=True):
                            release_result, release_error = await _run_bounded_release_call(
                                release=self._bindings.release,
                                lease_id=self._target.lease_id,
                                consumer_id=self._target.consumer_id,
                                deadline_seconds=self._timing.release_timeout,
                            )
                        if release_result is not None:
                            self._target.store_release_result(release_result)

                    if exit_info.body_exc is not None:
                        _attach_secondary_notes(
                            exit_info.body_exc,
                            renew_error=renew_error,
                            release_error=release_error,
                        )
            finally:
                self._target.live.is_held = False
                self._bindings.held_lease_ids.discard(self._target.lease_id)

        # Step 4 runs AFTER the outer try/finally completes (never inside finally — N2).
        return await self._resolve_exit_outcome(
            exit_info,
            renew_error=renew_error,
            release_error=release_error,
        )


def create_live_hold_context(
    lease: _LiveLeaseT,
    target: LeaseHoldTarget,
    bindings: LiveHoldBindings,
) -> AbstractAsyncContextManager[_LiveLeaseT]:
    """Build the async context manager returned by `Batch.hold()` / `Lease.hold()`."""
    return _LeaseHoldContextManager(lease, target, bindings)
