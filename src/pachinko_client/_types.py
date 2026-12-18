# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Public timeout, probe, publish, pull, and lease result types for pachinko_client."""

import math
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from http import HTTPStatus
from types import TracebackType
from typing import ClassVar, Generic, Literal, NoReturn, Protocol, Self, TypeAlias, TypeVar

import anyio

from pachinko_client._codecs import (
    LeaseId,
    validate_identifier,
    validate_pull_limit,
    validate_rank,
)
from pachinko_client._errors import (
    InvalidArgumentError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    PachinkoError,
    ProtocolError,
)


def _validate_timeout_phase(value: float | None, *, phase: str) -> None:
    """Validate one optional timeout phase in seconds."""
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        msg = f"ClientTimeout.{phase} must be a positive finite number or None."
        raise InvalidArgumentError(msg)
    try:
        is_finite = math.isfinite(value)
    except OverflowError as exc:
        msg = f"ClientTimeout.{phase} must be a positive finite number."
        raise InvalidArgumentError(msg) from exc
    if not is_finite or value <= 0:
        msg = f"ClientTimeout.{phase} must be a positive finite number."
        raise InvalidArgumentError(msg)


@dataclass(frozen=True, slots=True)
class ClientTimeout:
    """Per-phase HTTP timeout settings in seconds (`None` disables a phase).

    Because `httpx2` sends a JSON request body as one write, `write` bounds the whole upload
    rather than an idle stall: a large payload on a slow link (roughly 1.9 MB and up at 2 Mbit/s
    with the default `write=10.0`) raises `TransportTimeoutError` even while bytes transfer
    steadily, and retrying fails the same way until the caller raises `ClientTimeout(write=...)`.
    """

    connect: float | None = 5.0
    read: float | None = 35.0
    write: float | None = 10.0
    pool: float | None = 5.0

    def __post_init__(self) -> None:
        """Validate every timeout phase on construction."""
        _validate_timeout_phase(self.connect, phase="connect")
        _validate_timeout_phase(self.read, phase="read")
        _validate_timeout_phase(self.write, phase="write")
        _validate_timeout_phase(self.pool, phase="pool")


DEFAULT_TIMEOUT: ClientTimeout = ClientTimeout()


@dataclass(frozen=True, slots=True)
class HealthStatus:
    """Result returned by `PachinkoClient.healthz()` when the service answers 200 `ok`."""

    ok: Literal[True] = True


@dataclass(frozen=True, slots=True)
class ReadinessStatus:
    """Result returned by `PachinkoClient.readyz()` (`204` ready or `503 not_ready`)."""

    ready: bool
    message: str | None = None


class PublishOutcome(StrEnum):
    """Result returned by `PachinkoClient.publish()` (`200 {"outcome": ...}`)."""

    CREATED = "created"
    NEW_KEY = "new_key"
    SUPERSEDED = "superseded"
    STALE = "stale"


class BatchPublishOutcome(StrEnum):
    """Per-row outcome returned by `PachinkoClient.publish_batch()` (`200 {"outcomes": [...]}`)."""

    CREATED = "created"
    NEW_KEY = "new_key"
    SUPERSEDED = "superseded"
    STALE = "stale"
    EQUAL_RANK = "equal_rank"


@dataclass(frozen=True, slots=True)
class PublishRecord:
    """One validated input record for `PachinkoClient.publish_batch()`."""

    pocket_key: str
    record_key: str
    rank: int
    payload: bytes

    def __post_init__(self) -> None:
        """Validate keys, signed 64-bit rank, and strict bytes payload via shared codecs."""
        validate_identifier(self.pocket_key, field="pocket_key", allow_empty=False)
        validate_identifier(self.record_key, field="record_key", allow_empty=False)
        validate_rank(self.rank)
        raw_payload: object = self.payload
        if not isinstance(raw_payload, bytes):
            msg = "payload must be bytes."
            raise InvalidArgumentError(msg)


@dataclass(frozen=True, slots=True)
class BatchPublishResult:
    """Result returned by `PachinkoClient.publish_batch()`, one outcome per row in row order."""

    outcomes: tuple[BatchPublishOutcome, ...]


class Mark(StrEnum):
    """What a consumer has said of a held record under its lease."""

    UNSETTLED = "unsettled"
    ACKED = "acked"
    NACKED = "nacked"


@dataclass(frozen=True, slots=True)
class PulledRecord:
    """One record handed out by `PachinkoClient.acquire_lease()` or `Batch.pull()`."""

    record_key: str
    rank: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class NoPocket:
    """Data reply returned by `PachinkoClient.acquire_lease()` when no queued pocket exists."""


@dataclass(frozen=True, slots=True)
class HeldRecord:
    """One record in a lease's held set returned by `PachinkoClient.get_lease()` or `Lease.pull()`.

    Existing `HeldRecord` snapshots in `Lease.records` are never mutated in place by `ack`/`nack`.
    """

    record_key: str
    rank: int
    payload: bytes
    mark: Mark


@dataclass(frozen=True, slots=True)
class MarkResult:
    """Result returned by `PachinkoClient.ack()` and `PachinkoClient.nack()`.

    Kept distinct from `RenewResult`. `expires_at` is milliseconds since the Unix epoch on
    the service's anchored monotonic clock; it is not comparable with the local wall clock as
    an exact timestamp (it carries startup wall-clock error and falls behind wall time across
    a host suspend; `hold()` estimates remaining time from it within documented skew limits).
    """

    expires_at: int


class PocketFate(StrEnum):
    """Whether a released pocket still has queued or deferred records (`queued`) or goes `idle`."""

    QUEUED = "queued"
    IDLE = "idle"


@dataclass(frozen=True, slots=True)
class RenewResult:
    """Result returned by `PachinkoClient.renew()`.

    `expires_at` is milliseconds since the Unix epoch on the service's anchored monotonic
    clock; it is not comparable with the local wall clock as an exact timestamp (it carries
    startup wall-clock error and falls behind wall time across a host suspend; `hold()`
    estimates remaining time from it within documented skew limits).
    """

    expires_at: int


@dataclass(frozen=True, slots=True)
class ReleaseResult:
    """Result returned by `PachinkoClient.release()` carrying pocket fate and ended lease id."""

    pocket: PocketFate
    lease_id: LeaseId


@dataclass(slots=True)
class LeaseLiveState:
    """Private mutable live state owned by each `Batch` or `Lease` instance."""

    lock: anyio.Lock = field(default_factory=anyio.Lock)
    is_held: bool = False
    ended_on_service: bool = False
    wait_scope: anyio.CancelScope | None = None


@dataclass(frozen=True, slots=True)
class RawPullReply:
    """Decoded continuation pull reply paired with its optional body excerpt."""

    result: "PullResult"
    body_excerpt: str | None


@dataclass(frozen=True, slots=True)
class LeaseHoldTarget:
    """Internal bridge passed by `_LiveLeaseBase.hold()` to `_hold_lease.py`."""

    lease_id: LeaseId
    consumer_id: str
    live: LeaseLiveState
    get_expires_at: Callable[[], int]
    update_expires_at: Callable[[int], None]
    get_release_result: Callable[[], ReleaseResult | None]
    store_release_result: Callable[[ReleaseResult], None]
    mark_ended_on_service: Callable[[], None]


_LiveLeaseT = TypeVar("_LiveLeaseT")


class _UnboundHoldContextManager(AbstractAsyncContextManager[_LiveLeaseT]):
    """Context manager returned by `hold()` on an unbound `Batch` or `Lease`."""

    __slots__ = ("_type_name",)

    def __init__(self, type_name: str) -> None:
        self._type_name = type_name

    async def __aenter__(self) -> NoReturn:
        msg = (
            f"{self._type_name} is not bound to a PachinkoClient; obtain one from "
            "PachinkoClient.acquire_lease() or PachinkoClient.get_lease()."
        )
        raise InvalidArgumentError(msg)

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        del exc_type, exc_val, exc_tb


class LeaseOperations(Protocol):
    """Private client operations bound to live `Batch` and `Lease` instances."""

    def ensure_open(self) -> None:
        """Raise `ClientClosedError` if the client or supplied transport is not open."""

    async def ack(
        self,
        lease_id: LeaseId,
        consumer_id: str,
        record_key: str,
    ) -> MarkResult:
        """Delegate `ack` to the bound `PachinkoClient`."""

    async def nack(
        self,
        lease_id: LeaseId,
        consumer_id: str,
        record_key: str,
    ) -> MarkResult:
        """Delegate `nack` to the bound `PachinkoClient`."""

    async def renew(
        self,
        lease_id: LeaseId,
        consumer_id: str,
    ) -> RenewResult:
        """Delegate `renew` to the bound `PachinkoClient`."""

    async def release(
        self,
        lease_id: LeaseId,
        consumer_id: str,
    ) -> ReleaseResult:
        """Delegate `release` to the bound `PachinkoClient`."""

    async def pull_raw(
        self,
        consumer_id: str,
        limit: int,
    ) -> RawPullReply:
        """Send one continuation `POST /consumers/{consumer_id}/pull` request."""

    async def build_pull_lease_lost(
        self,
        lease_id: LeaseId,
        consumer_id: str,
        *,
        unwanted_lease_id: LeaseId | None,
    ) -> tuple[PachinkoError, Exception]:
        """Release any unheld unwanted lease (shielded, bounded) and build `LeaseLostError`."""

    def hold(
        self,
        lease: _LiveLeaseT,
        target: LeaseHoldTarget,
    ) -> AbstractAsyncContextManager[_LiveLeaseT]:
        """Return an async context manager holding `lease`."""


_RecordT = TypeVar("_RecordT", PulledRecord, HeldRecord)


@dataclass(frozen=True, slots=True, eq=False)
class _LiveLeaseBase(Generic[_RecordT]):
    """Shared private base for live `Batch` and `Lease` objects (decision 0021)."""

    lease_id: LeaseId
    consumer_id: str
    pocket_key: str
    expires_at: int
    records: tuple[_RecordT, ...]
    release_result: ReleaseResult | None = None
    _ops: LeaseOperations | None = field(
        default=None,
        repr=False,
        compare=False,
        kw_only=True,
    )
    _live: LeaseLiveState = field(
        default_factory=LeaseLiveState,
        repr=False,
        compare=False,
        kw_only=True,
    )
    # Live leases update expires_at, records, and release_result in place (decision 0021).
    __hash__: ClassVar[None] = None  # type: ignore[assignment]

    def __eq__(self, other: object) -> bool:
        """Compare strictly by exact type and the six public data attributes."""
        if not isinstance(other, _LiveLeaseBase) or type(other) is not type(self):
            return NotImplemented
        return (
            self.lease_id == other.lease_id
            and self.consumer_id == other.consumer_id
            and self.pocket_key == other.pocket_key
            and self.expires_at == other.expires_at
            and self.records == other.records
            and self.release_result == other.release_result
        )

    def _record_class(self) -> type[_RecordT]:
        """Return the concrete record dataclass type for this live object."""
        msg = "_LiveLeaseBase subclasses must implement _record_class."
        raise NotImplementedError(msg)

    def _convert_pulled_records(
        self,
        pulled: tuple[PulledRecord, ...],
    ) -> tuple[_RecordT, ...]:
        """Convert newly pulled records into this live object's record tuple element type."""
        msg = "_LiveLeaseBase subclasses must implement _convert_pulled_records."
        raise NotImplementedError(msg)

    def _require_open_ops(self) -> LeaseOperations:
        """Enforce uniform check order: unbound (`InvalidArgumentError`) then open client."""
        ops = self._ops
        if ops is None:
            msg = (
                f"{type(self).__name__} is not bound to a PachinkoClient; obtain one from "
                "PachinkoClient.acquire_lease() or PachinkoClient.get_lease()."
            )
            raise InvalidArgumentError(msg)
        ops.ensure_open()
        return ops

    def _cancel_active_wait(self) -> None:
        """Wake any active `hold()` pacing or backoff sleep immediately."""
        wait_scope = self._live.wait_scope
        if wait_scope is not None:
            wait_scope.cancel()

    def _update_expires_at(self, new_expires_at: int) -> None:
        """Update `expires_at` monotonically (rising only) and restart active `hold()` wait."""
        if new_expires_at > self.expires_at:
            object.__setattr__(self, "expires_at", new_expires_at)
            self._cancel_active_wait()

    def _mark_ended_on_service(self) -> None:
        """Record confirmed lease end and wake any active `hold()` wait cleanly."""
        self._live.ended_on_service = True
        self._cancel_active_wait()

    def _store_release_result(self, result: ReleaseResult) -> None:
        """Store successful `release_result` and wake any active `hold()` wait cleanly."""
        object.__setattr__(self, "release_result", result)
        self._cancel_active_wait()

    def _validate_record(self, record: _RecordT) -> _RecordT:
        """Check exact record type BEFORE membership in `self.records`."""
        record_cls = self._record_class()
        raw_record: object = record
        if not isinstance(raw_record, record_cls):
            msg = f"record must be a {record_cls.__name__} from this lease's records."
            raise InvalidArgumentError(msg)
        if raw_record not in self.records:
            msg = "record does not belong to this lease's records."
            raise InvalidArgumentError(msg)
        return raw_record

    def _require_active_for_action(self, action: str) -> None:
        """Reject `release()` or `pull()` before sending if already released or proven ended."""
        if self.release_result is not None:
            msg = f"Cannot call {action}() on a lease that has already been released."
            raise InvalidArgumentError(msg)
        if self._live.ended_on_service:
            msg = f"Cannot call {action}() on a lease that has already ended on the service."
            raise InvalidArgumentError(msg)

    async def ack(self, record: _RecordT) -> MarkResult:
        """Ack a record belonging to this lease and update `expires_at` monotonically."""
        ops = self._require_open_ops()
        validated = self._validate_record(record)
        try:
            result = await ops.ack(self.lease_id, self.consumer_id, validated.record_key)
        except (LeaseNotActiveError, LeaseNotYoursError):
            self._mark_ended_on_service()
            raise
        self._update_expires_at(result.expires_at)
        return result

    async def nack(self, record: _RecordT) -> MarkResult:
        """Nack a record belonging to this lease and update `expires_at` monotonically."""
        ops = self._require_open_ops()
        validated = self._validate_record(record)
        try:
            result = await ops.nack(self.lease_id, self.consumer_id, validated.record_key)
        except (LeaseNotActiveError, LeaseNotYoursError):
            self._mark_ended_on_service()
            raise
        self._update_expires_at(result.expires_at)
        return result

    async def renew(self) -> RenewResult:
        """Renew this lease under its per-object lock and update `expires_at` monotonically."""
        ops = self._require_open_ops()
        async with self._live.lock:
            ops.ensure_open()
            try:
                result = await ops.renew(self.lease_id, self.consumer_id)
            except (LeaseNotActiveError, LeaseNotYoursError):
                self._mark_ended_on_service()
                raise
            self._update_expires_at(result.expires_at)
            return result

    async def release(self) -> ReleaseResult:
        """Release this lease under its per-object lock and store `release_result` on success."""
        ops = self._require_open_ops()
        self._require_active_for_action("release")
        async with self._live.lock:
            ops.ensure_open()
            self._require_active_for_action("release")
            try:
                result = await ops.release(self.lease_id, self.consumer_id)
            except (LeaseNotActiveError, LeaseNotYoursError):
                self._mark_ended_on_service()
                raise
            self._store_release_result(result)
            return result

    async def pull(self, limit: int) -> tuple[_RecordT, ...]:
        """Pull more records under this same lease, appending them and refreshing `expires_at`.

        Because `POST /consumers/{consumer_id}/pull` is unfenced on the service, if the reply
        carries a different `lease_id` this object is marked ended and `LeaseLostError` is
        raised. The returned lease is released best effort only when this client does not
        already hold it via `hold()`; if this client already holds it, release is skipped and
        an explanatory note is attached. A lease shared across separate clients or processes
        (or an unheld live object on this client) cannot be detected here.
        """
        ops = self._require_open_ops()
        validated_limit = validate_pull_limit(limit)
        self._require_active_for_action("pull")
        unwanted_lease_id: LeaseId | None = None
        async with self._live.lock:
            ops.ensure_open()
            self._require_active_for_action("pull")
            try:
                reply = await ops.pull_raw(self.consumer_id, validated_limit)
            except (LeaseNotActiveError, LeaseNotYoursError):
                self._mark_ended_on_service()
                raise
            if isinstance(reply.result, NoPocket):
                self._mark_ended_on_service()
            elif reply.result.lease_id != self.lease_id:
                self._mark_ended_on_service()
                unwanted_lease_id = reply.result.lease_id
            else:
                if reply.result.pocket_key != self.pocket_key:
                    msg = (
                        "Mismatched pocket_key in HTTP 200 continuation pull response: "
                        f"expected {self.pocket_key!r}, got {reply.result.pocket_key!r}."
                    )
                    raise ProtocolError(
                        msg,
                        status_code=HTTPStatus.OK,
                        body_excerpt=reply.body_excerpt,
                    )
                new_records = self._convert_pulled_records(reply.result.records)
                object.__setattr__(self, "records", self.records + new_records)
                self._update_expires_at(reply.result.expires_at)
                return new_records

        lost_error, cause = await ops.build_pull_lease_lost(
            self.lease_id,
            self.consumer_id,
            unwanted_lease_id=unwanted_lease_id,
        )
        raise lost_error from cause

    def _get_expires_at(self) -> int:
        return self.expires_at

    def _get_release_result(self) -> ReleaseResult | None:
        return self.release_result

    def hold(self) -> AbstractAsyncContextManager[Self]:
        """Hold this lease with background renewal and shielded bounded exit release.

        Calling `hold()` itself performs no I/O and raises nothing; all entry checks run in
        `__aenter__`. Yields `self`.

        `hold()` owns a scoped `anyio` task group so no helper task outlives the `async with`
        block. It derives renewal timing from `expires_at` against the local wall clock
        (renewing immediately when near or past expiry, so a recovered `Lease` from
        `get_lease()` needs no manual `renew()` first). Two clock-skew limits apply: a service
        clock more than one TTL ahead loses the lease, and one more than one TTL behind renews
        once per second with zero retries.
        """
        ops = self._ops
        if ops is None:
            return _UnboundHoldContextManager(type(self).__name__)
        target = LeaseHoldTarget(
            lease_id=self.lease_id,
            consumer_id=self.consumer_id,
            live=self._live,
            get_expires_at=self._get_expires_at,
            update_expires_at=self._update_expires_at,
            get_release_result=self._get_release_result,
            store_release_result=self._store_release_result,
            mark_ended_on_service=self._mark_ended_on_service,
        )
        return ops.hold(self, target)


@dataclass(frozen=True, slots=True, eq=False)
class Batch(_LiveLeaseBase[PulledRecord]):
    """Live batch reply returned by `PachinkoClient.acquire_lease()`.

    `expires_at` is milliseconds since the Unix epoch on the service's anchored monotonic
    clock; it carries startup wall-clock error and falls behind wall time across a host
    suspend. `hold()` estimates remaining time from `expires_at` against the local wall clock
    (a service clock more than one TTL ahead loses the lease; more than one TTL behind renews
    once per second with zero retries).
    """

    def _record_class(self) -> type[PulledRecord]:
        return PulledRecord

    def _convert_pulled_records(
        self,
        pulled: tuple[PulledRecord, ...],
    ) -> tuple[PulledRecord, ...]:
        return pulled


PullResult: TypeAlias = Batch | NoPocket


@dataclass(frozen=True, slots=True, eq=False)
class Lease(_LiveLeaseBase[HeldRecord]):
    """Live active lease returned by `PachinkoClient.get_lease()`.

    `expires_at` is milliseconds since the Unix epoch on the service's anchored monotonic
    clock; it carries startup wall-clock error and falls behind wall time across a host
    suspend. `hold()` estimates remaining time from `expires_at` against the local wall clock
    (a service clock more than one TTL ahead loses the lease; more than one TTL behind renews
    once per second with zero retries).
    """

    def _record_class(self) -> type[HeldRecord]:
        return HeldRecord

    def _convert_pulled_records(
        self,
        pulled: tuple[PulledRecord, ...],
    ) -> tuple[HeldRecord, ...]:
        return tuple(
            HeldRecord(
                record_key=item.record_key,
                rank=item.rank,
                payload=item.payload,
                mark=Mark.UNSETTLED,
            )
            for item in pulled
        )
