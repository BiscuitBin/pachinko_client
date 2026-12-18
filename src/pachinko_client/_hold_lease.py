# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Structured-concurrency held-lease helper, policy, handle, and error types."""

import math
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from http import HTTPStatus
from types import TracebackType

import anyio
import anyio.lowlevel
from anyio.abc import TaskGroup, TaskStatus

from pachinko_client._codecs import LeaseId, coerce_lease_id, validate_identifier
from pachinko_client._errors import (
    InvalidArgumentError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    PachinkoError,
    RequestTimeoutError,
    TransportError,
    TransportTimeoutError,
)
from pachinko_client._types import ReleaseResult, RenewResult

_MIN_RENEW_GAP_SECONDS: float = 1.0
_RENEW_ATTEMPT_TIMEOUT_SECONDS: float = 10.0
_RENEW_RETRY_BASE_DELAY_SECONDS: float = 1.0
_RENEW_RETRY_MAX_DELAY_SECONDS: float = 16.0
_RELEASE_TIMEOUT_SECONDS: float = 5.0


@dataclass(frozen=True, slots=True)
class HoldTiming:
    """Private timing constants and clock/sleep hooks for held-lease operations and tests."""

    min_renew_gap: float = _MIN_RENEW_GAP_SECONDS
    renew_attempt_timeout: float = _RENEW_ATTEMPT_TIMEOUT_SECONDS
    renew_retry_base_delay: float = _RENEW_RETRY_BASE_DELAY_SECONDS
    renew_retry_max_delay: float = _RENEW_RETRY_MAX_DELAY_SECONDS
    release_timeout: float = _RELEASE_TIMEOUT_SECONDS
    wall_time: Callable[[], float] = time.time
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep


DEFAULT_HOLD_TIMING: HoldTiming = HoldTiming()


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
    """Raised when background renewal inside `hold_lease` fails fatally or exhausts retries."""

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
        detail = (
            f"Lease {raw_lease_id.value} for consumer {validated_consumer_id!r} was lost; "
            "see the cause attribute."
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
    """Raised when `hold_lease`'s exit release fails or exceeds `policy.release_timeout`."""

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
            detail = (
                f"Exit release for lease {raw_lease_id.value} "
                f"(consumer {validated_consumer_id!r}) failed; see the cause attribute."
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


def _validate_finite_number(value: object, *, field: str, allow_zero: bool) -> None:
    """Validate one finite numeric timing field, rejecting `bool` and overflowing `int`."""
    qualifier = "non-negative" if allow_zero else "positive"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        msg = f"LeaseHoldPolicy.{field} must be a {qualifier} finite number."
        raise InvalidArgumentError(msg)
    try:
        is_finite = math.isfinite(value)
    except OverflowError as exc:
        msg = f"LeaseHoldPolicy.{field} must be a {qualifier} finite number."
        raise InvalidArgumentError(msg) from exc
    if not is_finite or (value < 0 if allow_zero else value <= 0):
        msg = f"LeaseHoldPolicy.{field} must be a {qualifier} finite number."
        raise InvalidArgumentError(msg)


def _validate_initial_expires_at(value: int | None) -> int | None:
    """Validate `initial_expires_at` is `None` or a non-negative `int` (rejecting `bool`)."""
    if value is None:
        return None
    raw: object = value
    if isinstance(raw, bool) or not isinstance(raw, int):
        msg = "initial_expires_at must be a non-negative int or None."
        raise InvalidArgumentError(msg)
    if raw < 0:
        msg = "initial_expires_at must be >= 0."
        raise InvalidArgumentError(msg)
    return raw


@dataclass(frozen=True, slots=True)
class LeaseHoldPolicy:
    """Renew/release timing, retry backoff, and injectable sleep for `hold_lease`."""

    renew_interval: float = 30.0
    renew_attempt_timeout: float = 10.0
    renew_retry_delays: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 16.0)
    release_timeout: float = 5.0
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep

    def __post_init__(self) -> None:
        """Validate every policy field on construction."""
        _validate_finite_number(self.renew_interval, field="renew_interval", allow_zero=False)
        _validate_finite_number(
            self.renew_attempt_timeout,
            field="renew_attempt_timeout",
            allow_zero=False,
        )
        _validate_finite_number(self.release_timeout, field="release_timeout", allow_zero=False)
        raw_delays: object = self.renew_retry_delays
        if not isinstance(raw_delays, tuple):
            msg = (
                "LeaseHoldPolicy.renew_retry_delays must be a tuple of non-negative "
                "finite numbers."
            )
            raise InvalidArgumentError(msg)
        for index, delay in enumerate(raw_delays):
            _validate_finite_number(
                delay,
                field=f"renew_retry_delays[{index}]",
                allow_zero=True,
            )
        raw_sleep: object = self.sleep
        if not callable(raw_sleep):
            msg = "LeaseHoldPolicy.sleep must be callable."
            raise InvalidArgumentError(msg)


DEFAULT_LEASE_HOLD_POLICY: LeaseHoldPolicy = LeaseHoldPolicy()


@dataclass(slots=True)
class _HeldLeaseState:
    """Internal mutable backing store read by the read-only `HeldLease` handle."""

    lease_id: LeaseId
    consumer_id: str
    expires_at: int | None
    release_result: ReleaseResult | None = None


class HeldLease:
    """Read-only handle yielded by `async with client.hold_lease(...)`.

    Exposes strictly four read-only properties (`lease_id`, `consumer_id`, `expires_at`, and
    `release_result`) and no methods; callers call `client.ack(...)` and `client.nack(...)`
    directly and must not call `client.release(...)` on the held lease inside the block.
    `expires_at` is milliseconds since the Unix epoch on the service's anchored monotonic
    clock; it is not comparable with the local wall clock and falls behind wall time across
    a host suspend.
    """

    __slots__ = ("_state",)

    def __init__(self, state: _HeldLeaseState) -> None:
        """Wrap internal mutable state behind read-only properties."""
        self._state = state

    @property
    def lease_id(self) -> LeaseId:
        """Validated lease identifier for the held lease."""
        return self._state.lease_id

    @property
    def consumer_id(self) -> str:
        """Consumer identifier that owns the held lease."""
        return self._state.consumer_id

    @property
    def expires_at(self) -> int | None:
        """Latest known expiry in milliseconds since the Unix epoch, or `None`.

        Comes from the service's anchored monotonic clock; it is not comparable with the
        local wall clock and falls behind wall time across a host suspend.
        """
        return self._state.expires_at

    @property
    def release_result(self) -> ReleaseResult | None:
        """Exit `ReleaseResult` after a successful exit release, otherwise `None`."""
        return self._state.release_result

    def __repr__(self) -> str:
        """Render a concise diagnostic representation of the held lease."""
        return (
            f"HeldLease(lease_id={self._state.lease_id!r}, "
            f"consumer_id={self._state.consumer_id!r}, "
            f"expires_at={self._state.expires_at!r}, "
            f"release_result={self._state.release_result!r})"
        )


@dataclass(frozen=True, slots=True)
class HoldLeaseBindings:
    """Client operations injected by `PachinkoClient.hold_lease` to avoid an import cycle."""

    ensure_open: Callable[[], None]
    renew: Callable[[LeaseId | str, str], Awaitable[RenewResult]]
    release: Callable[[LeaseId | str, str], Awaitable[ReleaseResult]]


@dataclass(frozen=True, slots=True)
class HoldLeaseRequest:
    """Unvalidated caller arguments deferred until `_HoldLeaseContextManager.__aenter__`."""

    lease_id: LeaseId | str
    consumer_id: str
    task_group: TaskGroup
    initial_expires_at: int | None
    policy: LeaseHoldPolicy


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


class _HoldLeaseContextManager(AbstractAsyncContextManager[HeldLease]):
    """Async context manager backing `PachinkoClient.hold_lease`."""

    __slots__ = (
        "_bindings",
        "_body_scope",
        "_held",
        "_policy",
        "_renew_done",
        "_renew_error",
        "_renew_scope",
        "_request",
        "_state",
    )

    def __init__(self, bindings: HoldLeaseBindings, request: HoldLeaseRequest) -> None:
        """Defer all validation and client state checks until `__aenter__`."""
        self._bindings = bindings
        self._request = request
        self._state: _HeldLeaseState
        self._held: HeldLease
        self._policy: LeaseHoldPolicy
        self._renew_scope: anyio.CancelScope
        self._renew_done: anyio.Event
        self._body_scope: anyio.CancelScope
        self._renew_error: LeaseLostError | None = None

    def _record_renew_loss(self, cause: Exception) -> None:
        """Record a fatal renewal failure and cancel only the body's cancel scope."""
        self._renew_error = LeaseLostError(
            self._state.lease_id,
            self._state.consumer_id,
            cause,
        )
        self._body_scope.cancel()

    async def _attempt_single_renew(self) -> Exception | None:
        """Run one bounded `renew` attempt; return `None` on success or a retryable error."""
        caught: Exception | None = None
        with anyio.move_on_after(self._policy.renew_attempt_timeout):
            try:
                renewed = await self._bindings.renew(
                    self._state.lease_id,
                    self._state.consumer_id,
                )
            except (TransportError, RequestTimeoutError) as exc:
                caught = exc
            else:
                self._state.expires_at = renewed.expires_at
                return None

        if caught is not None:
            return caught
        msg = f"Lease renew attempt exceeded {self._policy.renew_attempt_timeout}s deadline."
        return TransportTimeoutError(msg)

    async def _run_renew_cycle(self) -> bool:
        """Run one renew attempt plus configured retries; return True to keep renewing."""
        retry_delays = self._policy.renew_retry_delays
        attempt = 0
        while True:
            error = await self._attempt_single_renew()
            if error is None:
                return True
            if attempt >= len(retry_delays):
                self._record_renew_loss(error)
                return False
            if self._renew_scope.cancel_called:
                return False
            delay = retry_delays[attempt]
            attempt += 1
            await self._policy.sleep(delay)

    async def _renew_loop(
        self,
        *,
        task_status: TaskStatus[None] = anyio.TASK_STATUS_IGNORED,
    ) -> None:
        """Periodically renew the lease inside `renew_scope` until cancelled or lost."""
        try:
            with self._renew_scope:
                task_status.started()
                while not self._renew_scope.cancel_called:
                    await self._policy.sleep(self._policy.renew_interval)
                    if not await self._run_renew_cycle():
                        return
        except Exception as exc:  # noqa: BLE001 -- renew loop never raises an Exception into task_group (decision 0018).
            self._record_renew_loss(exc)
        finally:
            self._renew_done.set()

    async def _run_bounded_release(self) -> LeaseReleaseError | None:
        """Run exit `release` under `policy.release_timeout`, returning an error on failure."""
        caught: Exception | None = None
        with anyio.move_on_after(self._policy.release_timeout):
            try:
                result = await self._bindings.release(
                    self._state.lease_id,
                    self._state.consumer_id,
                )
            except Exception as exc:  # noqa: BLE001 -- exit release wraps every Exception into LeaseReleaseError (decision 0018).
                caught = exc
            else:
                self._state.release_result = result
                return None

        if caught is not None:
            return LeaseReleaseError(
                self._state.lease_id,
                self._state.consumer_id,
                caught,
                timed_out=False,
            )
        return LeaseReleaseError(
            self._state.lease_id,
            self._state.consumer_id,
            None,
            timed_out=True,
        )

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

    async def __aenter__(self) -> HeldLease:
        """Validate open state and arguments, start `_renew_loop`, and arm delayed shielding."""
        self._bindings.ensure_open()
        validated_lease_id = coerce_lease_id(self._request.lease_id)
        validated_consumer_id = validate_identifier(
            self._request.consumer_id,
            field="consumer_id",
            allow_empty=False,
        )
        validated_expires_at = _validate_initial_expires_at(self._request.initial_expires_at)
        raw_policy: object = self._request.policy
        if not isinstance(raw_policy, LeaseHoldPolicy):
            msg = "policy must be a LeaseHoldPolicy instance."
            raise InvalidArgumentError(msg)

        self._state = _HeldLeaseState(
            lease_id=validated_lease_id,
            consumer_id=validated_consumer_id,
            expires_at=validated_expires_at,
        )
        self._held = HeldLease(self._state)
        self._policy = raw_policy
        self._renew_scope = anyio.CancelScope()
        self._renew_done = anyio.Event()
        self._body_scope = anyio.CancelScope()
        self._renew_error = None

        await anyio.lowlevel.checkpoint_if_cancelled()
        try:
            await self._request.task_group.start(self._renew_loop)
        except BaseException:
            self._renew_scope.cancel()
            raise

        # Synchronously shield renewal and enter `body_scope` with zero intervening checkpoint.
        self._renew_scope.shield = True
        self._body_scope.__enter__()
        return self._held

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool:
        """Stop background renewal, run shielded bounded release, and resolve precedence."""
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

            # Shielded block 1: stop the renew task and wait for it before reading `_renew_error`.
            with anyio.CancelScope(shield=True):
                self._renew_scope.cancel()
                await self._renew_done.wait()

            renew_error = self._renew_error
            skip_release = renew_error is not None and isinstance(
                renew_error.cause,
                (LeaseNotActiveError, LeaseNotYoursError),
            )

            # Shielded block 2: bounded exit release (zero checkpoint between blocks 1 and 2).
            if not skip_release:
                with anyio.CancelScope(shield=True):
                    release_error = await self._run_bounded_release()

            if exit_info.body_exc is not None:
                _attach_secondary_notes(
                    exit_info.body_exc,
                    renew_error=renew_error,
                    release_error=release_error,
                )

        return await self._resolve_exit_outcome(
            exit_info,
            renew_error=renew_error,
            release_error=release_error,
        )


def create_hold_lease_context(
    bindings: HoldLeaseBindings,
    request: HoldLeaseRequest,
) -> AbstractAsyncContextManager[HeldLease]:
    """Build the async context manager returned by `PachinkoClient.hold_lease`."""
    return _HoldLeaseContextManager(bindings, request)


async def _run_bounded_release_call(
    *,
    release: Callable[[LeaseId | str, str], Awaitable[ReleaseResult]],
    lease_id: LeaseId,
    consumer_id: str,
    deadline_seconds: float,
) -> tuple[ReleaseResult | None, LeaseReleaseError | None]:
    """Run one bounded `release`, returning `(result, None)` or `(None, error)`."""
    caught: Exception | None = None
    with anyio.move_on_after(deadline_seconds):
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
    release: Callable[[LeaseId | str, str], Awaitable[ReleaseResult]],
    release_deadline_seconds: float,
    lease_id: LeaseId,
    consumer_id: str,
    unwanted_lease_id: LeaseId | None,
) -> tuple[LeaseLostError, LeaseNotActiveError]:
    """Release an unwanted lease from unfenced pull best effort and build `LeaseLostError`."""
    unwanted_release_error: LeaseReleaseError | None = None
    if unwanted_lease_id is not None:
        with anyio.CancelScope(shield=True):
            _, unwanted_release_error = await _run_bounded_release_call(
                release=release,
                lease_id=unwanted_lease_id,
                consumer_id=consumer_id,
                deadline_seconds=release_deadline_seconds,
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
    if unwanted_release_error is not None and unwanted_lease_id is not None:
        lost.add_note(
            f"Releasing unwanted lease {unwanted_lease_id.value} also failed "
            f"({type(unwanted_release_error).__name__}: {unwanted_release_error})",
        )
    return lost, cause
