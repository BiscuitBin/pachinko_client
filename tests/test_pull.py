# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for pull result types and `PachinkoClient.pull`."""

from dataclasses import FrozenInstanceError

import pytest

from pachinko_client import (
    Batch,
    LeaseId,
    NoPocket,
    PulledRecord,
    PullResult,
)

VALID_UUIDV7 = "01960c90-7c4e-7b2a-9a1b-1234567890ab"


def test_pull_types_are_frozen_slotted_and_comparable() -> None:
    """`PulledRecord`, `Batch`, `NoPocket`, and `PullResult` obey decision 0018 Section 5."""
    record = PulledRecord(record_key="rec-1", rank=42, payload=b"\x00\xff")
    batch = Batch(
        lease_id=LeaseId(VALID_UUIDV7),
        pocket_key="orders",
        expires_at=1_700_000_000_000,
        records=(record,),
    )
    no_pocket = NoPocket()

    result_batch: PullResult = batch
    result_none: PullResult = no_pocket

    assert result_batch == Batch(
        lease_id=LeaseId(VALID_UUIDV7),
        pocket_key="orders",
        expires_at=1_700_000_000_000,
        records=(PulledRecord(record_key="rec-1", rank=42, payload=b"\x00\xff"),),
    )
    assert result_none == NoPocket()
    assert not hasattr(record, "__dict__")
    assert not hasattr(batch, "__dict__")
    assert not hasattr(no_pocket, "__dict__")

    def _mutate(obj: object, field: str, value: object) -> None:
        setattr(obj, field, value)

    with pytest.raises(FrozenInstanceError):
        _mutate(batch, "pocket_key", "other")
    with pytest.raises(FrozenInstanceError):
        _mutate(record, "rank", 1)
