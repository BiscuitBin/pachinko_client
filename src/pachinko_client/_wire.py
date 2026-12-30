# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""What travels on the wire: its values, and how they are checked, encoded and decoded.

Everything here answers bad input with `InvalidArgumentError` or `ValueError`; the client turns
either into `ProtocolError` when the input was a reply.
"""

import base64
import json
import re
import sys
from dataclasses import dataclass
from enum import StrEnum
from typing import Generic, Literal, NoReturn, TypeVar
from urllib.parse import quote

from pachinko_client._errors import InvalidArgumentError

_T = TypeVar("_T")
_LEASE_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_DOT_SEGMENTS = {".": "%2E", "..": "%2E%2E"}  # `quote` leaves these, and URLs collapse them.
_MIN_RANK, _MAX_RANK = -(2**63), 2**63 - 1

# ------------------------------------------------------------------ checks ---


def checked(value: object, kind: type[_T], name: str) -> _T:
    """Return `value` as a `kind`; a `bool` is never taken for a number."""
    if not isinstance(value, kind) or isinstance(value, bool):
        msg = f"{name} must be {kind.__name__}, not {type(value).__name__}."
        raise InvalidArgumentError(msg)
    return value


def validate_identifier(value: object, name: str, *, allow_empty: bool = False) -> str:
    """Return a string that can be sent as strict UTF-8."""
    text = checked(value, str, name)
    if not text and not allow_empty:
        msg = f"{name} must not be empty."
        raise InvalidArgumentError(msg)
    try:
        text.encode()
    except UnicodeEncodeError as exc:
        msg = f"{name} must be valid UTF-8 without lone surrogates."
        raise InvalidArgumentError(msg) from exc
    return text


def validate_rank(value: object) -> int:
    """Return a signed 64-bit rank."""
    rank = checked(value, int, "rank")
    if not _MIN_RANK <= rank <= _MAX_RANK:
        msg = "rank must fit a signed 64-bit integer."
        raise InvalidArgumentError(msg)
    return rank


def validate_expiry(value: object, name: str = "expires_at") -> int:
    """Return a time in milliseconds since the Unix epoch."""
    expires_at = checked(value, int, name)
    if expires_at < 0:
        msg = f"{name} must not be negative."
        raise InvalidArgumentError(msg)
    return expires_at


def validate_limit(value: object) -> int:
    """Return a non-negative pull limit that JSON can serialize."""
    limit = checked(value, int, "limit")
    if limit < 0:
        msg = "limit must not be negative."
        raise InvalidArgumentError(msg)
    try:
        str(limit)
    except ValueError as exc:
        msg = "limit has too many digits to send."
        raise InvalidArgumentError(msg) from exc
    return limit


def validate_seconds(value: object, name: str, *, allow_zero: bool = False) -> None:
    """Refuse a duration that is not a finite, positive number."""
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and (0 < value <= sys.float_info.max or (allow_zero and value == 0))
    ):
        return
    msg = f"{name} must be a finite number of seconds {'>=' if allow_zero else '>'} 0."
    raise InvalidArgumentError(msg)


# ------------------------------------------------------------------ codecs ---


def encode_path_segment(segment: str) -> str:
    """Percent-encode one non-empty path segment, once."""
    validate_identifier(segment, "path segment")
    return _DOT_SEGMENTS.get(segment) or quote(segment, safe="")


def record_path(pocket_key: str, record_key: str) -> str:
    """Return the path of a record, whose pocket key keeps its own `/` separators."""
    segments = [segment and encode_path_segment(segment) for segment in pocket_key.split("/")]
    return "/".join(["/records", *segments, encode_path_segment(record_key)])


def encode_payload(payload: bytes) -> str:
    """Encode payload bytes as padded standard base64."""
    return base64.b64encode(checked(payload, bytes, "payload")).decode()


def decode_payload(encoded: str) -> bytes:
    """Decode padded standard base64, refusing every spelling but the canonical one."""
    text = checked(encoded, str, "payload")
    try:
        payload = base64.b64decode(text, validate=True)
    except ValueError as exc:
        msg = "payload is not standard base64."
        raise InvalidArgumentError(msg) from exc
    if encode_payload(payload) != text:
        msg = "payload is not canonical base64."
        raise InvalidArgumentError(msg)
    return payload


# ------------------------------------------------------------------ values ---


@dataclass(frozen=True, slots=True)
class LeaseId:
    """A lease's id: a hyphenated lower-case UUID of any version."""

    value: str

    def __post_init__(self) -> None:
        """Check the shape."""
        if not _LEASE_ID.fullmatch(checked(self.value, str, "lease_id")):
            msg = "lease_id must be a hyphenated lower-case UUID."
            raise InvalidArgumentError(msg)

    def __str__(self) -> str:
        """Return the id as it travels."""
        return self.value


def coerce_lease_id(lease_id: LeaseId | str) -> LeaseId:
    """Return a `LeaseId`, checking a plain string's shape."""
    return lease_id if isinstance(lease_id, LeaseId) else LeaseId(lease_id)


@dataclass(frozen=True, slots=True)
class ClientTimeout:
    """How long each phase of a request may take, in seconds; `None` waits for ever.

    A request body is sent as one write, so `write` bounds the whole upload.
    """

    connect: float | None = 5.0
    read: float | None = 35.0
    write: float | None = 10.0
    pool: float | None = 5.0

    def __post_init__(self) -> None:
        """Check every phase."""
        for phase in ("connect", "read", "write", "pool"):
            seconds = getattr(self, phase)
            if seconds is not None:
                validate_seconds(seconds, phase)


DEFAULT_TIMEOUT = ClientTimeout()


@dataclass(frozen=True, slots=True)
class HealthStatus:
    """The service process is alive."""

    ok: Literal[True] = True


@dataclass(frozen=True, slots=True)
class ReadinessStatus:
    """Whether the service takes requests, and its `message` when it does not."""

    ready: bool
    message: str | None = None


class PublishOutcome(StrEnum):
    """What publishing one record did."""

    CREATED = "created"
    NEW_KEY = "new_key"
    SUPERSEDED = "superseded"
    STALE = "stale"


class BatchPublishOutcome(StrEnum):
    """What one row of a batch did."""

    CREATED = "created"
    NEW_KEY = "new_key"
    SUPERSEDED = "superseded"
    STALE = "stale"
    EQUAL_RANK = "equal_rank"


@dataclass(frozen=True, slots=True)
class PublishRecord:
    """One row to publish in a batch."""

    pocket_key: str
    record_key: str
    rank: int
    payload: bytes

    def __post_init__(self) -> None:
        """Check every field."""
        validate_identifier(self.pocket_key, "pocket_key")
        validate_identifier(self.record_key, "record_key")
        validate_rank(self.rank)
        checked(self.payload, bytes, "payload")


@dataclass(frozen=True, slots=True)
class BatchPublishResult:
    """One outcome for each published row, in row order."""

    outcomes: tuple[BatchPublishOutcome, ...]


@dataclass(frozen=True, slots=True)
class PulledRecord:
    """A record handed out by a pull."""

    record_key: str
    rank: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class NoPocket:
    """A pull found no queued pocket."""


@dataclass(frozen=True, slots=True)
class NothingClaimed:
    """A pull with `limit=0` found no active lease, and claimed none."""


class Mark(StrEnum):
    """What the consumer has said of a held record."""

    UNSETTLED = "unsettled"
    ACKED = "acked"
    NACKED = "nacked"


@dataclass(frozen=True, slots=True)
class HeldRecord:
    """A record held under a lease, as it was handed out, and its mark."""

    record_key: str
    rank: int
    payload: bytes
    mark: Mark


_RecordT = TypeVar("_RecordT", PulledRecord, HeldRecord)


@dataclass(frozen=True, slots=True)
class DecodedLease(Generic[_RecordT]):
    """Checked lease fields decoded from a pull or lease-read reply."""

    lease_id: LeaseId
    pocket_key: str
    expires_at: int
    records: tuple[_RecordT, ...]


@dataclass(frozen=True, slots=True)
class MarkResult:
    """When the lease now expires, after an ack or a nack.

    `expires_at` is in milliseconds since the Unix epoch on the service's clock; `hold()` compares
    it with the local wall clock within its documented clock-skew limits.
    """

    expires_at: int


@dataclass(frozen=True, slots=True)
class RenewResult:
    """When the lease now expires, after a renewal.

    `expires_at` is in milliseconds since the Unix epoch on the service's clock; `hold()` compares
    it with the local wall clock within its documented clock-skew limits.
    """

    expires_at: int


class PocketFate(StrEnum):
    """Whether a released pocket still has records to hand out."""

    QUEUED = "queued"
    IDLE = "idle"


@dataclass(frozen=True, slots=True)
class ReleaseResult:
    """The lease that ended, and what became of its pocket."""

    pocket: PocketFate
    lease_id: LeaseId


# ----------------------------------------------------------------- replies ---


def _refuse_constant(constant: str) -> NoReturn:
    msg = f"{constant} is not JSON."
    raise ValueError(msg)


def decode_object(body: object) -> dict[str, object]:
    """Decode one JSON object, from its raw bytes or already parsed."""
    if isinstance(body, bytes):
        try:
            body = json.loads(body.decode(), parse_constant=_refuse_constant)
        except ValueError as exc:
            msg = "the body is not UTF-8 JSON"
            raise ValueError(msg) from exc
    return checked(body, dict, "reply")


def decode_expiry(reply: dict[str, object]) -> int:
    """Decode the `expires_at` every lease reply carries."""
    return validate_expiry(reply.get("expires_at"))


def decode_publish(reply: dict[str, object]) -> PublishOutcome:
    """Decode the reply to a publish."""
    return PublishOutcome(checked(reply.get("outcome"), str, "outcome"))


def decode_publish_batch(reply: dict[str, object]) -> tuple[BatchPublishOutcome, ...]:
    """Decode the reply to a batch publish."""
    return tuple(map(BatchPublishOutcome, checked(reply.get("outcomes"), list, "outcomes")))


def decode_pull(
    reply: dict[str, object],
) -> DecodedLease[PulledRecord] | NoPocket | NothingClaimed:
    """Decode the reply to a pull."""
    match reply.get("outcome"):
        case "batch":
            return DecodedLease(
                *_lease_fields(reply),
                records=tuple(PulledRecord(*_record_fields(row)) for row in _rows(reply)),
            )
        case "no_pocket":
            return NoPocket()
        case "nothing_claimed":
            return NothingClaimed()
        case outcome:
            msg = f"{outcome!r} is not a pull outcome"
            raise ValueError(msg)


def decode_lease(reply: dict[str, object]) -> DecodedLease[HeldRecord]:
    """Decode the reply to a lease read."""
    return DecodedLease(
        *_lease_fields(reply),
        records=tuple(
            HeldRecord(*_record_fields(row), mark=Mark(checked(row.get("mark"), str, "mark")))
            for row in _rows(reply)
        ),
    )


def decode_release(reply: dict[str, object]) -> ReleaseResult:
    """Decode the reply to a release."""
    return ReleaseResult(PocketFate(checked(reply.get("pocket"), str, "pocket")), _lease_id(reply))


def _lease_id(reply: dict[str, object]) -> LeaseId:
    return LeaseId(checked(reply.get("lease_id"), str, "lease_id"))


def _lease_fields(reply: dict[str, object]) -> tuple[LeaseId, str, int]:
    pocket_key = checked(reply.get("pocket_key"), str, "pocket_key")
    return _lease_id(reply), pocket_key, decode_expiry(reply)


def _rows(reply: dict[str, object]) -> list[dict[str, object]]:
    return [decode_object(row) for row in checked(reply.get("records"), list, "records")]


def _record_fields(row: dict[str, object]) -> tuple[str, int, bytes]:
    payload = decode_payload(checked(row.get("payload"), str, "payload"))
    return (
        checked(row.get("record_key"), str, "record_key"),
        validate_rank(row.get("rank")),
        payload,
    )
