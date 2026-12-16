# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Public timeout, probe, and publish result types for pachinko_client."""

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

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
