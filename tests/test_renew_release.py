# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for renew/release result types and `PachinkoClient.renew` / `release`."""

from dataclasses import FrozenInstanceError
from enum import StrEnum

import pytest

from pachinko_client import (
    LeaseId,
    PocketFate,
    ReleaseResult,
    RenewResult,
)

VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"
EXPIRES_AT = 1_700_000_000_000


def test_renew_and_release_types_are_frozen_slotted_and_comparable() -> None:
    """`PocketFate`, `RenewResult`, and `ReleaseResult` obey decision 0018 Section 5."""
    assert issubclass(PocketFate, StrEnum)
    assert [(member.name, member.value) for member in PocketFate] == [
        ("QUEUED", "queued"),
        ("IDLE", "idle"),
    ]
    assert str(PocketFate.QUEUED) == "queued"
    assert str(PocketFate.IDLE) == "idle"

    renew_result = RenewResult(expires_at=EXPIRES_AT)
    release_queued = ReleaseResult(pocket=PocketFate.QUEUED, lease_id=LeaseId(VALID_UUIDV7))
    release_idle = ReleaseResult(pocket=PocketFate.IDLE, lease_id=LeaseId(VALID_UUIDV7))

    assert renew_result == RenewResult(expires_at=EXPIRES_AT)
    assert renew_result.expires_at == EXPIRES_AT
    assert release_queued == ReleaseResult(
        pocket=PocketFate.QUEUED,
        lease_id=LeaseId(VALID_UUIDV7),
    )
    assert release_idle == ReleaseResult(
        pocket=PocketFate.IDLE,
        lease_id=LeaseId(VALID_UUIDV7),
    )
    assert release_queued != release_idle
    assert not hasattr(renew_result, "__dict__")
    assert not hasattr(release_queued, "__dict__")

    def _mutate(obj: object, field: str, value: object) -> None:
        setattr(obj, field, value)

    with pytest.raises(FrozenInstanceError):
        _mutate(renew_result, "expires_at", 0)
    with pytest.raises(FrozenInstanceError):
        _mutate(release_queued, "pocket", PocketFate.IDLE)
    with pytest.raises(FrozenInstanceError):
        _mutate(release_queued, "lease_id", LeaseId(VALID_UUIDV7))


def test_renew_result_docstring_documents_service_clock_and_host_suspend() -> None:
    """`RenewResult` docstring documents Unix-epoch ms on service clock and host-suspend caveat."""
    doc = RenewResult.__doc__
    assert doc is not None
    for phrase in (
        "expires_at",
        "milliseconds",
        "Unix epoch",
        "not comparable",
        "local",
        "host suspend",
    ):
        assert phrase in doc, f"missing {phrase!r} in RenewResult docstring"
