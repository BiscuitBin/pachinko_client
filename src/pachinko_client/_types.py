# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Public timeout, probe, publish, pull, and lease result types for pachinko_client."""

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, TypeAlias

from pachinko_client._codecs import LeaseId, validate_identifier, validate_rank
from pachinko_client._errors import InvalidArgumentError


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
    """One record handed out by `PachinkoClient.pull()` (carries no mark)."""

    record_key: str
    rank: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class Batch:
    """Batch reply returned by `PachinkoClient.pull()`.

    `expires_at` is milliseconds since the Unix epoch on the service's anchored monotonic
    clock; it is not comparable with the local wall clock and falls behind wall time across
    a host suspend.
    """

    lease_id: LeaseId
    pocket_key: str
    expires_at: int
    records: tuple[PulledRecord, ...]


@dataclass(frozen=True, slots=True)
class NoPocket:
    """Data reply returned by `PachinkoClient.pull()` when no queued pocket is available."""


PullResult: TypeAlias = Batch | NoPocket


@dataclass(frozen=True, slots=True)
class HeldRecord:
    """One record in a lease's held set returned by `PachinkoClient.get_lease()`."""

    record_key: str
    rank: int
    payload: bytes
    mark: Mark


@dataclass(frozen=True, slots=True)
class Lease:
    """Active lease snapshot returned by `PachinkoClient.get_lease()`.

    `expires_at` is milliseconds since the Unix epoch on the service's anchored monotonic
    clock; it is not comparable with the local wall clock and falls behind wall time across
    a host suspend.
    """

    lease_id: LeaseId
    pocket_key: str
    expires_at: int
    records: tuple[HeldRecord, ...]


@dataclass(frozen=True, slots=True)
class MarkResult:
    """Result returned by `PachinkoClient.ack()` and `PachinkoClient.nack()`.

    Kept distinct from `RenewResult`. `expires_at` is milliseconds since the Unix epoch on
    the service's anchored monotonic clock; it is not comparable with the local wall clock
    and falls behind wall time across a host suspend.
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
    clock; it is not comparable with the local wall clock and falls behind wall time across
    a host suspend.
    """

    expires_at: int


@dataclass(frozen=True, slots=True)
class ReleaseResult:
    """Result returned by `PachinkoClient.release()` carrying pocket fate and ended lease id."""

    pocket: PocketFate
    lease_id: LeaseId
