# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Live `Batch` and `Lease` objects and `hold()`: background renewals and exit release."""

import math
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar, Generic, Self, TypeAlias, TypeVar

import anyio
from anyio import CancelScope, Event, Lock, lowlevel, move_on_after

from pachinko_client import _errors as err
from pachinko_client import _wire as wire
from pachinko_client._errors import LeaseLostError, LeaseReleaseError
from pachinko_client._wire import HeldRecord, LeaseId, Mark

if TYPE_CHECKING:
    from pachinko_client._client import PachinkoClient

_T = TypeVar("_T")
_RecordT = TypeVar("_RecordT", wire.PulledRecord, HeldRecord)
_State: TypeAlias = tuple[CancelScope, CancelScope, list[LeaseLostError], Event]
_MAX_MS, _MAX_SLEEP = 3_153_600_000_000, 86_400.0  # 100 yr clamp; 1 day sleep chunk.
_ENDED = (err.LeaseNotActiveError, err.LeaseNotYoursError)


@dataclass(frozen=True, slots=True)
class HoldTiming:
    """Private clock, sleep, and timing limits for `hold()` and live `pull()`."""

    now: Callable[[], float] = time.time
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep
    min_gap: float = 1.0
    attempt_timeout: float = 10.0
    release_timeout: float = 5.0
    retry_base: float = 1.0
    retry_cap: float = 16.0


def _time_left(expires_at: int, now_s: float) -> float:
    sec = math.floor(now_s)
    return max(-_MAX_MS, min(expires_at - sec * 1000, _MAX_MS)) / 1000.0 - (now_s - sec)


@dataclass(frozen=True)
class _LiveLease(Generic[_RecordT]):
    """Shared live behaviour of `Batch` and `Lease`."""

    lease_id: LeaseId
    consumer_id: str
    pocket_key: str
    expires_at: int
    records: tuple[_RecordT, ...]
    release_result: wire.ReleaseResult | None = None
    _client: "PachinkoClient | None" = field(default=None, init=False, repr=False, compare=False)
    _lock: Lock = field(default_factory=Lock, init=False, repr=False, compare=False)
    _ended: bool = field(default=False, init=False, repr=False, compare=False)
    _renewals: CancelScope | None = field(default=None, init=False, repr=False, compare=False)

    def _set(self, **changes: object) -> None:
        for name, value in changes.items():
            object.__setattr__(self, name, value)

    def _open_client(self, *, active: str | None = None) -> "PachinkoClient":
        if self._client is None:
            msg = f"This {type(self).__name__} is not bound to a PachinkoClient."
            raise err.InvalidArgumentError(msg)
        self._client._open_http_client()  # noqa: SLF001 -- package-internal open check.
        if active is not None and self._ended:
            msg = f"Cannot {active}: lease {self.lease_id} has already ended."
            raise err.InvalidArgumentError(msg)
        return self._client

    def _mark_over(self, **extra: object) -> None:
        self._set(_ended=True, **extra)
        if self._renewals is not None:
            self._renewals.cancel()

    async def _watch(self, call: Awaitable[_T]) -> _T:
        try:
            return await call
        except _ENDED:
            self._mark_over()
            raise

    def _adopt(self, records: tuple[wire.PulledRecord, ...]) -> tuple[_RecordT, ...]:
        return records  # type: ignore[return-value]  # Batch keeps PulledRecord; Lease overrides.

    async def ack(self, record: _RecordT) -> wire.MarkResult:
        """Mark a record of this lease as done."""
        return await self._mark(record, ack=True)

    async def nack(self, record: _RecordT) -> wire.MarkResult:
        """Mark a record of this lease as not done."""
        return await self._mark(record, ack=False)

    async def _mark(self, record: _RecordT, *, ack: bool) -> wire.MarkResult:
        client = self._open_client()
        if not any(type(r) is type(record) and r == record for r in self.records):
            msg = "record must be one of this lease's records."
            raise err.InvalidArgumentError(msg)
        send = client.ack if ack else client.nack
        key = record.record_key
        res = await self._watch(send(self.lease_id, self.consumer_id, self.pocket_key, key))
        self._set(expires_at=max(self.expires_at, res.expires_at))
        return res

    async def renew(self) -> wire.RenewResult:
        """Extend the lease."""
        client = self._open_client()
        async with self._lock:
            res = await self._watch(client.renew(self.lease_id, self.consumer_id))
            self._set(expires_at=max(self.expires_at, res.expires_at))
            return res

    async def release(self) -> wire.ReleaseResult:
        """End the lease and settle what it held."""
        self._open_client(active="release")
        async with self._lock:
            client = self._open_client(active="release")
            res = await self._watch(client.release(self.lease_id, self.consumer_id))
            self._mark_over(release_result=res)
            return res

    async def pull(self, limit: int) -> tuple[_RecordT, ...]:
        """Take up to `limit` more records under this lease; tracks only held leases here."""
        self._open_client()
        lim = wire.validate_limit(limit)
        self._open_client(active="pull")
        async with self._lock:
            client = self._open_client(active="pull")
            pk = (self.lease_id, self.pocket_key)
            reply = await self._watch(client._pull_wire(self.consumer_id, lim, pk))  # noqa: SLF001
            if isinstance(reply, wire.DecodedLease) and reply.lease_id == self.lease_id:
                added: tuple[_RecordT, ...] = self._adopt(reply.records)
                self._set(expires_at=max(self.expires_at, reply.expires_at))
                self._set(records=(*self.records, *added))
                return added
            self._mark_over()
            if not isinstance(reply, wire.DecodedLease):
                what = "no_pocket" if isinstance(reply, wire.NoPocket) else "nothing_claimed"
                cause = err.LeaseNotActiveError(f"Pull answered {what}; lease {self.lease_id}.")
                raise LeaseLostError(self.lease_id, self.consumer_id, cause) from cause
        other = reply.lease_id
        cause = err.LeaseNotActiveError(f"Pull returned lease {other} instead of {self.lease_id}.")
        lost = LeaseLostError(self.lease_id, self.consumer_id, cause)
        if other in client._held_leases:  # noqa: SLF001 -- same-client held check.
            lost.add_note(f"Did not release lease {other}: held on this client.")
        else:
            with CancelScope(shield=True):
                if rel_err := await self._release_one(client, other):
                    lost.add_note(f"LeaseReleaseError: {rel_err}")
        raise lost from cause

    @asynccontextmanager
    async def hold(self) -> AsyncIterator[Self]:
        """Keep the lease renewed while the block runs, then release it (uses local wall clock)."""
        client = self._open_client(active="hold")
        held = client._held_leases  # noqa: SLF001 -- same-client double-hold guard.
        if self.lease_id in held:
            msg = f"Lease {self.lease_id} is already held on this client."
            raise err.InvalidArgumentError(msg)
        held.add(self.lease_id)
        body_error: BaseException | None = None
        failures: list[LeaseLostError | LeaseReleaseError] = []
        try:
            await lowlevel.checkpoint_if_cancelled()
            grp, body, ren, ended = CancelScope(), CancelScope(), CancelScope(shield=True), Event()
            lost: list[LeaseLostError] = []
            self._set(_renewals=ren)
            with grp:
                async with anyio.create_task_group() as tg:
                    tg.start_soon(self._keep_renewing, client, (ren, body, lost, ended))
                    try:
                        with body:
                            try:
                                yield self
                            except (Exception, SystemExit, KeyboardInterrupt) as exc:  # noqa: BLE001 -- re-raised unchanged after group closes.
                                body_error = exc
                    except BaseException as exc:
                        if isinstance(exc, (anyio.get_cancelled_exc_class(), GeneratorExit)):
                            raise
                        body_error = exc
                    finally:
                        grp.shield = body_error is not None
                        with CancelScope(shield=True):
                            ren.cancel()
                            await ended.wait()
                            rel = None if self._ended else await self._release_one(client)
                            failures = [e for e in (*lost, rel) if e is not None]
        finally:
            self._set(_renewals=None)
            held.discard(self.lease_id)
        if body_error is not None:
            for item in failures:
                body_error.add_note(f"{type(item).__name__}: {item}")
            raise body_error
        await lowlevel.checkpoint_if_cancelled()
        if failures:
            for item in failures[1:]:
                failures[0].add_note(f"{type(item).__name__}: {item}")
            raise failures[0] from failures[0].cause

    async def _keep_renewing(self, client: "PachinkoClient", state: _State) -> None:
        ren, body, lost, ended = state
        t, ear = client._hold_timing, None  # noqa: SLF001 -- private timing hook.
        try:
            with ren:
                await lowlevel.checkpoint_if_cancelled()
                while not self._ended:
                    seen, left = self.expires_at, _time_left(self.expires_at, now := t.now())
                    gap = 0.0 if left <= t.min_gap else left / 2.0
                    wait = max(gap, 0.0 if ear is None else ear - now)
                    while wait > 0.0:
                        await t.sleep(step := min(wait, _MAX_SLEEP))
                        wait -= step
                        if self._ended or (wait > 0.0 and self.expires_at > seen):
                            break
                    else:
                        at = await self._renew_cycle(client, seen)
                        ear = ear if at is None else at + t.min_gap
        except Exception as exc:  # noqa: BLE001 -- reported to the block, never escapes group.
            if not self._ended:
                self._set(_ended=isinstance(exc, _ENDED))
                lost.append(LeaseLostError(self.lease_id, self.consumer_id, exc))
                body.cancel()
        finally:
            ended.set()

    async def _renew_cycle(self, client: "PachinkoClient", seen: int) -> float | None:
        t = client._hold_timing  # noqa: SLF001 -- private timing hook for tests.
        delay, last_err, last_at = t.retry_base, None, None
        while True:
            async with self._lock:
                if self._ended or self.expires_at > seen:
                    return last_at
                left = _time_left(self.expires_at, t.now())
                if last_err is not None and left <= 0.0:
                    raise last_err
                limit = t.attempt_timeout if last_err is None else min(t.attempt_timeout, left)
                try:
                    with move_on_after(limit) as scope:
                        res = await client.renew(self.lease_id, self.consumer_id)
                except (err.TransportError, err.RequestTimeoutError) as exc:
                    last_err = exc
                else:
                    if not scope.cancelled_caught:
                        self._set(expires_at=max(self.expires_at, res.expires_at))
                        return t.now()
                    last_err = err.TransportTimeoutError(f"Renewal took longer than {limit} s.")
                last_at = t.now()
                if self._ended or self.expires_at > seen:
                    return last_at
            if _time_left(self.expires_at, t.now()) <= delay:
                raise last_err
            await t.sleep(delay)
            delay = min(delay * 2.0, t.retry_cap)

    async def _release_one(
        self, client: "PachinkoClient", other: LeaseId | None = None
    ) -> LeaseReleaseError | None:
        own, lid = other is None, self.lease_id if other is None else other
        with move_on_after(client._hold_timing.release_timeout):  # noqa: SLF001 -- timing hook.
            async with self._lock if own else nullcontext():
                if own and self._ended:
                    return None
                try:
                    res = await client.release(lid, self.consumer_id)
                except Exception as exc:  # noqa: BLE001 -- reported as LeaseReleaseError or note.
                    if own and isinstance(exc, _ENDED):
                        self._set(_ended=True)
                    return LeaseReleaseError(lid, self.consumer_id, exc, timed_out=False)
                if own:
                    self._set(release_result=res, _ended=True)
                return None
        return LeaseReleaseError(lid, self.consumer_id, None, timed_out=True)


@dataclass(frozen=True)
class Batch(_LiveLease[wire.PulledRecord]):
    """Live batch returned by `PachinkoClient.acquire_lease`."""

    __hash__: ClassVar[None] = None  # type: ignore[assignment]


@dataclass(frozen=True)
class Lease(_LiveLease[HeldRecord]):
    """Live active lease returned by `PachinkoClient.get_lease`."""

    __hash__: ClassVar[None] = None  # type: ignore[assignment]

    def _adopt(self, records: tuple[wire.PulledRecord, ...]) -> tuple[HeldRecord, ...]:
        return tuple(HeldRecord(r.record_key, r.rank, r.payload, Mark.UNSETTLED) for r in records)


PullResult: TypeAlias = Batch | wire.NoPocket | wire.NothingClaimed
