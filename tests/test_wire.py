# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Values and codecs that need no service."""

import copy
import dataclasses
import math
import pickle
from collections.abc import Callable

import pytest

from pachinko_client import (
    DEFAULT_LEASE_HOLD_POLICY,
    DEFAULT_TIMEOUT,
    BadRequestError,
    ClientTimeout,
    InvalidArgumentError,
    LeaseHoldPolicy,
    LeaseId,
    LeaseLostError,
    LeaseReleaseError,
    PachinkoError,
    ProtocolError,
    PublishRecord,
    PullTimeoutError,
    TransportError,
    decode_payload,
    encode_payload,
)
from pachinko_client._wire import encode_path_segment, validate_rank
from routes import LEASE_ID

MIN_RANK, MAX_RANK = -(2**63), 2**63 - 1
NOT_SECONDS = [True, "1", math.nan, math.inf, -1.0, 10**400]


@pytest.mark.parametrize(
    ("payload", "encoded"),
    [(b"", ""), (b"\xff\x00", "/wA="), (b"\xfb\xff\xfe", "+//+"), (b"a\r\n", "YQ0K")],
)
def test_payload_round_trips_as_canonical_base64(payload: bytes, encoded: str) -> None:
    """Payload bytes travel as padded standard base64."""
    assert encode_payload(payload) == encoded
    assert decode_payload(encoded) == payload


@pytest.mark.parametrize(
    "encoded",
    [
        "/w",
        "/wA",
        "/wB=",
        "/wA==",
        "/wA=\n",
        " /wA=",
        "_wA=",
        "====",
        "é===",
        "\ud800",
        "YQ=A",
        b"",
        None,
    ],
)
def test_decode_payload_refuses_every_other_spelling(encoded: str) -> None:
    """Missing or extra padding, stray bits, whitespace and other alphabets are refused."""
    with pytest.raises(InvalidArgumentError):
        decode_payload(encoded)


@pytest.mark.parametrize("payload", ["text", bytearray(b"x"), None])
def test_encode_payload_takes_only_bytes(payload: bytes) -> None:
    """Text is not guessed an encoding for."""
    with pytest.raises(InvalidArgumentError):
        encode_payload(payload)


@pytest.mark.parametrize(
    ("segment", "encoded"),
    [
        (".", "%2E"),
        ("..", "%2E%2E"),
        ("...", "..."),
        ("a/b%2F?#+ é~", "a%2Fb%252F%3F%23%2B%20%C3%A9~"),
    ],
)
def test_path_segment_is_encoded_once(segment: str, encoded: str) -> None:
    """Only unreserved characters stay, and dot segments cannot be collapsed."""
    assert encode_path_segment(segment) == encoded


@pytest.mark.parametrize("segment", ["", "\ud800"])
def test_path_segment_refuses_what_cannot_travel(segment: str) -> None:
    """An empty segment or a lone surrogate has no encoding."""
    with pytest.raises(InvalidArgumentError):
        encode_path_segment(segment)


@pytest.mark.parametrize("rank", [MIN_RANK, 0, MAX_RANK])
def test_rank_takes_signed_64_bits(rank: int) -> None:
    """Both ends of the range are ranks."""
    assert validate_rank(rank) == rank


@pytest.mark.parametrize(
    "fields",
    [
        {"pocket_key": ""},
        {"record_key": ""},
        {"pocket_key": "\ud800"},
        {"record_key": 1},
        {"rank": MIN_RANK - 1},
        {"rank": MAX_RANK + 1},
        {"rank": True},
        {"rank": 1.0},
        {"payload": "text"},
    ],
)
def test_publish_record_checks_every_field(fields: dict[str, object]) -> None:
    """A bad row is refused when it is made."""
    good = PublishRecord("a", "k", 1, b"")

    with pytest.raises(InvalidArgumentError):
        dataclasses.replace(good, **fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "value",
    ["", LEASE_ID.upper(), LEASE_ID + "\n", LEASE_ID.replace("-", ""), LEASE_ID[:-1] + "g", None],
)
def test_lease_id_checks_shape(value: str) -> None:
    """Only a hyphenated lower-case UUID is a lease id."""
    with pytest.raises(InvalidArgumentError):
        LeaseId(value)


def test_lease_id_takes_any_uuid_version_and_reads_as_its_value() -> None:
    """The version is the service's business."""
    assert (
        str(LeaseId("00000000-0000-0000-0000-000000000000"))
        == "0" * 8 + "-0000" * 3 + "-" + "0" * 12
    )


def test_client_timeout_defaults_and_none() -> None:
    """The defaults are fixed, and `None` disables one phase."""
    assert ClientTimeout(connect=5.0, read=35.0, write=10.0, pool=5.0) == DEFAULT_TIMEOUT
    assert ClientTimeout(read=None).read is None


@pytest.mark.parametrize("seconds", [*NOT_SECONDS, 0])
@pytest.mark.parametrize("phase", ["connect", "read", "write", "pool"])
def test_client_timeout_checks_every_phase(phase: str, seconds: float) -> None:
    """A phase is a finite, positive number."""
    with pytest.raises(InvalidArgumentError, match=phase):
        ClientTimeout(**{phase: seconds})


def test_hold_policy_defaults() -> None:
    """The defaults of decision 0018, and the two edge values that are allowed."""
    policy = dataclasses.asdict(DEFAULT_LEASE_HOLD_POLICY)
    policy.pop("sleep")

    assert policy == {
        "renew_interval": 30.0,
        "renew_attempt_timeout": 10.0,
        "renew_retry_delays": (1.0, 2.0, 4.0, 8.0, 16.0),
        "release_timeout": 5.0,
    }
    assert LeaseHoldPolicy(renew_retry_delays=()).renew_retry_delays == ()
    assert LeaseHoldPolicy(renew_retry_delays=(0,)).renew_retry_delays == (0,)


@pytest.mark.parametrize(
    "fields",
    [
        *(
            {name: bad}
            for name in ("renew_interval", "renew_attempt_timeout", "release_timeout")
            for bad in (*NOT_SECONDS, 0, None)
        ),
        *({"renew_retry_delays": (1.0, bad)} for bad in NOT_SECONDS),
        {"renew_retry_delays": [1.0]},
        {"sleep": None},
    ],
)
def test_hold_policy_checks_every_field(fields: dict[str, object]) -> None:
    """A policy that could hang or spin is refused when it is made."""
    with pytest.raises(InvalidArgumentError):
        LeaseHoldPolicy(**fields)  # type: ignore[arg-type]


def _pickled(error: PachinkoError) -> PachinkoError:
    twin: PachinkoError = pickle.loads(pickle.dumps(error))  # noqa: S301 -- the test's own bytes.
    return twin


@pytest.mark.parametrize(
    "error",
    [
        TransportError("lost"),
        BadRequestError("no"),
        PullTimeoutError("slow", "consumer"),
        ProtocolError("odd", status_code=200, body_excerpt="{"),
        LeaseLostError(LeaseId(LEASE_ID), "consumer", TransportError("lost")),
        LeaseReleaseError(LeaseId(LEASE_ID), "consumer", None, timed_out=True),
    ],
    ids=lambda error: type(error).__name__,
)
@pytest.mark.parametrize("duplicate", [copy.copy, _pickled], ids=["copy", "pickle"])
def test_error_survives_a_copy_and_a_pickle(
    duplicate: Callable[[PachinkoError], PachinkoError], error: PachinkoError
) -> None:
    """An error crosses a process boundary, or is copied, as it stands."""
    twin = duplicate(error)

    assert type(twin) is type(error)
    assert str(twin) == str(error)
    assert {**vars(twin), "cause": None} == {**vars(error), "cause": None}
    assert repr(vars(twin).get("cause")) == repr(vars(error).get("cause"))
