# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Holding a lease: renewals in the background, and a release at the end."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

import anyio
import anyio.lowlevel
from anyio.abc import TaskGroup

from pachinko_client._errors import (
    InvalidArgumentError,
    LeaseLostError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    LeaseReleaseError,
    RequestTimeoutError,
    TransportError,
    TransportTimeoutError,
)
from pachinko_client._wire import LeaseId, ReleaseResult, RenewResult, checked, validate_seconds

if TYPE_CHECKING:
    from pachinko_client._client import PachinkoClient


@dataclass(frozen=True, slots=True)
class LeaseHoldPolicy:
    """When `hold_lease` renews, how it retries, and how long its release may take, in seconds.

    One renewal tries once and then once more after each of `renew_retry_delays`.
    """

    renew_interval: float = 30.0
    renew_attempt_timeout: float = 10.0
    renew_retry_delays: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 16.0)
    release_timeout: float = 5.0
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep

    def __post_init__(self) -> None:
        """Check every field."""
        validate_seconds(self.renew_interval, "renew_interval")
        validate_seconds(self.renew_attempt_timeout, "renew_attempt_timeout")
        validate_seconds(self.release_timeout, "release_timeout")
        for delay in checked(self.renew_retry_delays, tuple, "renew_retry_delays"):
            validate_seconds(delay, "each of renew_retry_delays", allow_zero=True)
        sleep: object = self.sleep
        if not callable(sleep):
            msg = "sleep must be callable."
            raise InvalidArgumentError(msg)


DEFAULT_LEASE_HOLD_POLICY = LeaseHoldPolicy()


class HeldLease:
    """What the caller may see of a lease while it is held, and after."""

    def __init__(self, hold: "LeaseHold") -> None:
        """Look at `hold`."""
        self._hold = hold

    @property
    def lease_id(self) -> LeaseId:
        """The held lease."""
        return self._hold.lease_id

    @property
    def consumer_id(self) -> str:
        """The consumer that holds it."""
        return self._hold.consumer_id

    @property
    def expires_at(self) -> int | None:
        """When the lease expires, as of its last renewal."""
        return self._hold.expires_at

    @property
    def release_result(self) -> ReleaseResult | None:
        """The answer to the release at the end of the block, once it has succeeded."""
        return self._hold.release_result


class LeaseHold:
    """One holding of a lease, from the first renewal to the release."""

    def __init__(
        self,
        client: "PachinkoClient",
        lease_id: LeaseId,
        consumer_id: str,
        policy: LeaseHoldPolicy,
    ) -> None:
        """Prepare to hold the lease; nothing is sent yet."""
        self.lease_id = lease_id
        self.consumer_id = consumer_id
        self.expires_at: int | None = None
        self.release_result: ReleaseResult | None = None
        self._client = client
        self._policy = policy
        self._lost: LeaseLostError | None = None
        self._body = anyio.CancelScope()
        self._renewals = anyio.CancelScope(shield=True)
        self._renewals_ended = anyio.Event()

    @asynccontextmanager
    async def renewed_in(self, task_group: TaskGroup) -> AsyncIterator[HeldLease]:
        """Renew the lease from `task_group` while the block runs, then release it.

        What leaves the block is, in this order: the block's own exception, the caller's
        cancellation, the loss of the lease, the failure of the release.
        """
        failures: list[LeaseLostError | LeaseReleaseError] = []
        body_error: Exception | None = None
        await anyio.lowlevel.checkpoint_if_cancelled()
        # Not `start`: it would let a cancelled group end the renewals while the block still runs.
        task_group.start_soon(self._keep_renewing)
        try:
            with self._body:
                try:
                    yield HeldLease(self)
                except Exception as exc:  # noqa: BLE001 -- a cancelled scope may rebuild a group.
                    body_error = exc
        except Exception as exc:  # noqa: BLE001 -- a group, once the scope took its own part out.
            body_error = exc
        finally:
            with anyio.CancelScope(shield=True):
                self._renewals.cancel()
                await self._renewals_ended.wait()
                failures = [error for error in (self._lost, await self._release()) if error]
        if body_error is not None:
            _add_notes(body_error, failures)
            raise body_error
        await anyio.lowlevel.checkpoint_if_cancelled()
        if failures:
            first, *others = failures
            _add_notes(first, others)
            raise first from first.cause

    async def _keep_renewing(self) -> None:
        """Renew at every interval until cancelled, or until a renewal fails for good."""
        try:
            with self._renewals:
                while True:
                    await self._policy.sleep(self._policy.renew_interval)
                    self.expires_at = (await self._renew()).expires_at
        except Exception as exc:  # noqa: BLE001 -- kept for the block; the task group is not ours.
            self._lost = LeaseLostError(self.lease_id, self.consumer_id, exc)
            self._body.cancel()
        finally:
            self._renewals_ended.set()

    async def _renew(self) -> RenewResult:
        """Renew once, trying again while only the way to the service fails."""
        for delay in self._policy.renew_retry_delays:
            try:
                return await self._try_renew()
            except (TransportError, RequestTimeoutError):
                await self._policy.sleep(delay)
        return await self._try_renew()

    async def _try_renew(self) -> RenewResult:
        with anyio.move_on_after(self._policy.renew_attempt_timeout):
            return await self._client.renew(self.lease_id, self.consumer_id)
        msg = f"Renewal took longer than {self._policy.renew_attempt_timeout} seconds."
        raise TransportTimeoutError(msg)

    async def _release(self) -> LeaseReleaseError | None:
        """Release the lease, unless a renewal showed that it is gone."""
        if self._lost and isinstance(self._lost.cause, (LeaseNotActiveError, LeaseNotYoursError)):
            return None
        with anyio.move_on_after(self._policy.release_timeout):
            try:
                self.release_result = await self._client.release(self.lease_id, self.consumer_id)
            except Exception as exc:  # noqa: BLE001 -- raised after the block's own exception.
                return LeaseReleaseError(self.lease_id, self.consumer_id, exc, timed_out=False)
            return None
        return LeaseReleaseError(self.lease_id, self.consumer_id, None, timed_out=True)


def _add_notes(exc: Exception, failures: list[LeaseLostError | LeaseReleaseError]) -> None:
    for failure in failures:
        exc.add_note(f"{type(failure).__name__}: {failure}")
