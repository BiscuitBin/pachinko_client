# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Shared wire codecs and strict JSON response helpers for pachinko_client."""

import base64
import binascii
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import NoReturn, TypeVar
from urllib.parse import quote

from pachinko_client._errors import (
    InvalidArgumentError,
    ProtocolError,
    truncate_body_excerpt,
)

MIN_RANK: int = -(2**63)
MAX_RANK: int = (2**63) - 1
_BASE64_QUANTUM: int = 4
_LEASE_ID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
)

_EnumT = TypeVar("_EnumT", bound=StrEnum)


def validate_identifier(value: str, *, field: str, allow_empty: bool = False) -> str:
    """Validate that `value` is a strict-UTF-8 string (and non-empty unless allowed)."""
    raw: object = value
    if not isinstance(raw, str):
        msg = f"{field} must be a str."
        raise InvalidArgumentError(msg)
    if not allow_empty and raw == "":
        msg = f"{field} must not be empty."
        raise InvalidArgumentError(msg)
    try:
        raw.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        msg = f"{field} must be valid UTF-8 without lone surrogates."
        raise InvalidArgumentError(msg) from exc
    return raw


def encode_path_segment(value: str) -> str:
    """Percent-encode a non-empty strict-UTF-8 path segment, protecting `.` and `..`."""
    validated = validate_identifier(value, field="path segment", allow_empty=False)
    if validated == ".":
        return "%2E"
    if validated == "..":
        return "%2E%2E"
    return quote(validated, safe="", encoding="utf-8", errors="strict")


def encode_payload(payload: bytes) -> str:
    """Encode raw payload `bytes` as canonical padded RFC 4648 standard base64."""
    raw: object = payload
    if not isinstance(raw, bytes):
        msg = "payload must be bytes."
        raise InvalidArgumentError(msg)
    return base64.b64encode(raw).decode("ascii")


def decode_payload(encoded: str) -> bytes:
    """Decode canonical padded RFC 4648 standard base64 into `bytes`, version-independently."""
    raw: object = encoded
    if not isinstance(raw, str) or not raw.isascii():
        msg = "encoded payload must be an ASCII str."
        raise InvalidArgumentError(msg)
    if len(raw) % _BASE64_QUANTUM != 0:
        msg = "encoded payload length must be a multiple of 4."
        raise InvalidArgumentError(msg)
    try:
        decoded = base64.b64decode(raw.encode("ascii"), validate=True)
    except (binascii.Error, ValueError) as exc:
        msg = "encoded payload is not valid standard base64."
        raise InvalidArgumentError(msg) from exc
    if base64.b64encode(decoded).decode("ascii") != raw:
        msg = "encoded payload is not canonical padded RFC 4648 standard base64."
        raise InvalidArgumentError(msg)
    return decoded


def validate_rank(rank: int) -> int:
    """Validate that `rank` is a signed 64-bit integer (explicitly rejecting `bool`)."""
    raw: object = rank
    if isinstance(raw, bool) or not isinstance(raw, int):
        msg = "rank must be an int, not bool or another type."
        raise InvalidArgumentError(msg)
    if raw < MIN_RANK or raw > MAX_RANK:
        msg = f"rank is outside signed 64-bit range [{MIN_RANK}, {MAX_RANK}]."
        raise InvalidArgumentError(msg)
    return raw


def validate_pull_limit(limit: int) -> int:
    """Validate that `limit` is a JSON-serializable non-negative integer (rejecting `bool`)."""
    raw: object = limit
    if isinstance(raw, bool) or not isinstance(raw, int):
        msg = "limit must be a non-negative int, not bool or another type."
        raise InvalidArgumentError(msg)
    if raw < 0:
        msg = "limit must be >= 0."
        raise InvalidArgumentError(msg)
    try:
        json.dumps({"limit": raw})
    except ValueError as exc:
        msg = f"limit cannot be serialized to JSON: {exc}"
        raise InvalidArgumentError(msg) from exc
    return raw


@dataclass(frozen=True, slots=True)
class LeaseId:
    """Validated 36-character hyphenated lower-case UUID lease identifier."""

    value: str

    def __post_init__(self) -> None:
        """Enforce the exact 8-4-4-4-12 lower-case hex UUID shape without version/variant check."""
        raw: object = self.value
        if not isinstance(raw, str) or _LEASE_ID_RE.fullmatch(raw) is None:
            msg = "lease_id must be a 36-character hyphenated lower-case UUID."
            raise InvalidArgumentError(msg)

    def __str__(self) -> str:
        """Return the underlying 36-character UUID string."""
        return self.value


def coerce_lease_id(lease_id: LeaseId | str) -> LeaseId:
    """Accept an existing `LeaseId` or validate and wrap a UUID `str`."""
    if isinstance(lease_id, LeaseId):
        return lease_id
    return LeaseId(lease_id)


def _reject_json_constant(constant: str) -> NoReturn:
    """Reject non-standard JSON constants (`NaN`, `Infinity`, `-Infinity`)."""
    msg = f"Non-standard JSON constant {constant!r} is not allowed."
    raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class JsonObjectReader:
    """Frozen fail-closed reader for a decoded JSON object carrying status and excerpt."""

    _data: Mapping[str, object]
    status_code: int
    body_excerpt: str | None

    def protocol_error(self, detail: str) -> ProtocolError:
        """Build a `ProtocolError` carrying this reader's status code and body excerpt."""
        return ProtocolError(
            detail,
            status_code=self.status_code,
            body_excerpt=self.body_excerpt,
        )

    def require_str(self, key: str) -> str:
        """Extract a required `str` field or fail closed with `ProtocolError`."""
        value = self._data.get(key)
        if not isinstance(value, str):
            msg = f"Expected string field {key!r} in HTTP {self.status_code} response."
            raise self.protocol_error(msg)
        return value

    def require_int(self, key: str) -> int:
        """Extract a required `int` field (rejecting `bool`) or fail closed."""
        if key not in self._data:
            msg = f"Missing integer field {key!r} in HTTP {self.status_code} response."
            raise self.protocol_error(msg)
        value = self._data[key]
        if isinstance(value, bool) or not isinstance(value, int):
            msg = f"Expected integer field {key!r} in HTTP {self.status_code} response."
            raise self.protocol_error(msg)
        return value

    def require_non_negative_int(self, key: str) -> int:
        """Extract a required non-negative `int` field (such as `expires_at`) or fail closed."""
        value = self.require_int(key)
        if value < 0:
            msg = (
                f"Expected non-negative integer field {key!r} in HTTP {self.status_code} response."
            )
            raise self.protocol_error(msg)
        return value

    def require_enum(self, key: str, enum_cls: type[_EnumT]) -> _EnumT:
        """Extract a required `StrEnum` field or fail closed with `ProtocolError`."""
        raw = self.require_str(key)
        try:
            return enum_cls(raw)
        except ValueError as exc:
            msg = (
                f"Unknown value {raw!r} for enum field {key!r} "
                f"in HTTP {self.status_code} response."
            )
            raise self.protocol_error(msg) from exc

    def require_enum_list(self, key: str, enum_cls: type[_EnumT]) -> tuple[_EnumT, ...]:
        """Extract a required JSON array of `StrEnum` strings or fail closed."""
        raw_list = self._data.get(key)
        if not isinstance(raw_list, list):
            msg = f"Expected array field {key!r} in HTTP {self.status_code} response."
            raise self.protocol_error(msg)
        result: list[_EnumT] = []
        for idx, item in enumerate(raw_list):
            if not isinstance(item, str):
                msg = f"Expected string at {key}[{idx}] in HTTP {self.status_code} response."
                raise self.protocol_error(msg)
            try:
                result.append(enum_cls(item))
            except ValueError as exc:
                msg = (
                    f"Unknown value {item!r} at {key}[{idx}] in HTTP {self.status_code} response."
                )
                raise self.protocol_error(msg) from exc
        return tuple(result)

    def require_rank(self, key: str) -> int:
        """Extract a required signed 64-bit integer rank field or fail closed."""
        raw = self.require_int(key)
        try:
            return validate_rank(raw)
        except InvalidArgumentError as exc:
            raise self.protocol_error(str(exc)) from exc

    def require_payload(self, key: str) -> bytes:
        """Extract and decode a required canonical base64 payload field or fail closed."""
        raw = self.require_str(key)
        try:
            return decode_payload(raw)
        except InvalidArgumentError as exc:
            raise self.protocol_error(str(exc)) from exc

    def require_lease_id(self, key: str) -> LeaseId:
        """Extract and validate a required `LeaseId` field or fail closed."""
        raw = self.require_str(key)
        try:
            return LeaseId(raw)
        except InvalidArgumentError as exc:
            raise self.protocol_error(str(exc)) from exc

    def require_object_list(self, key: str) -> tuple["JsonObjectReader", ...]:
        """Extract a required JSON array of JSON objects as nested readers or fail closed."""
        raw_list = self._data.get(key)
        if not isinstance(raw_list, list):
            msg = f"Expected array field {key!r} in HTTP {self.status_code} response."
            raise self.protocol_error(msg)
        readers: list[JsonObjectReader] = []
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                msg = f"Expected JSON object at {key}[{idx}] in HTTP {self.status_code} response."
                raise self.protocol_error(msg)
            readers.append(
                JsonObjectReader(
                    _data=item,
                    status_code=self.status_code,
                    body_excerpt=self.body_excerpt,
                )
            )
        return tuple(readers)


def parse_json_object(body_bytes: bytes, *, status_code: int) -> JsonObjectReader:
    """Decode raw UTF-8 `body_bytes` as a strict JSON object reader or fail closed."""
    excerpt = truncate_body_excerpt(body_bytes.decode("utf-8", errors="replace"))
    try:
        body_text = body_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        msg = f"Expected valid UTF-8 JSON object in HTTP {status_code} response body."
        raise ProtocolError(msg, status_code=status_code, body_excerpt=excerpt) from exc
    try:
        parsed: object = json.loads(body_text, parse_constant=_reject_json_constant)
    except (ValueError, RecursionError) as exc:
        # json.JSONDecodeError subclasses ValueError; ValueError also covers int-digit limits
        # and rejected non-standard NaN/Infinity/-Infinity constants.
        msg = f"Expected JSON object in HTTP {status_code} response body."
        raise ProtocolError(msg, status_code=status_code, body_excerpt=excerpt) from exc
    if not isinstance(parsed, dict):
        msg = f"Expected JSON object in HTTP {status_code} response body."
        raise ProtocolError(msg, status_code=status_code, body_excerpt=excerpt)
    return JsonObjectReader(
        _data=parsed,
        status_code=status_code,
        body_excerpt=excerpt,
    )
