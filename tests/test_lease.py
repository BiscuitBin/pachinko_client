# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for lease types and `PachinkoClient.get_lease`."""

from dataclasses import FrozenInstanceError
from enum import StrEnum

import pytest

from pachinko_client import (
    HeldRecord,
    Lease,
    LeaseId,
    Mark,
)

VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"


def test_lease_types_and_mark_enum_are_frozen_slotted_and_exact() -> None:
    """`Mark`, `HeldRecord`, and `Lease` obey decision 0018 Section 5."""
    assert issubclass(Mark, StrEnum)
    assert [(member.name, member.value) for member in Mark] == [
        ("UNSETTLED", "unsettled"),
        ("ACKED", "acked"),
        ("NACKED", "nacked"),
    ]
    held = HeldRecord(
        record_key="rec-1",
        rank=-10,
        payload=b"payload",
        mark=Mark.UNSETTLED,
    )
    lease = Lease(
        lease_id=LeaseId(VALID_UUIDV7),
        pocket_key="orders",
        expires_at=1_700_000_000_000,
        records=(held,),
    )

    assert lease == Lease(
        lease_id=LeaseId(VALID_UUIDV7),
        pocket_key="orders",
        expires_at=1_700_000_000_000,
        records=(
            HeldRecord(
                record_key="rec-1",
                rank=-10,
                payload=b"payload",
                mark=Mark.UNSETTLED,
            ),
        ),
    )
    assert not hasattr(held, "__dict__")
    assert not hasattr(lease, "__dict__")

    def _mutate(obj: object, field: str, value: object) -> None:
        setattr(obj, field, value)

    with pytest.raises(FrozenInstanceError):
        _mutate(lease, "pocket_key", "other")
    with pytest.raises(FrozenInstanceError):
        _mutate(held, "mark", Mark.ACKED)
