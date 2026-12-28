# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""The library and the CLI against the real `pachinko` service.

Every test starts its own service, because a pull takes the front pocket of the whole queue. Only
what the service must honour is tested here: malformed replies, transport failures and the
refusals the service no longer sends are faked in the other test files.
"""

import json
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

import anyio
import pytest

from conftest import service_binary
from pachinko_client import (
    BadRequestError,
    Batch,
    BatchPublishOutcome,
    BatchPublishResult,
    BodyTooLargeError,
    EqualRankError,
    HealthStatus,
    HeldRecord,
    Lease,
    LeaseHoldPolicy,
    LeaseId,
    LeaseLostError,
    LeaseNotActiveError,
    LeaseNotYoursError,
    Mark,
    MarkConflictError,
    MarkResult,
    NoPocket,
    NothingClaimed,
    PachinkoClient,
    PocketFate,
    PublishOutcome,
    PublishRecord,
    PulledRecord,
    ReadinessStatus,
    RecordNotHeldError,
    ReleaseResult,
    TransportError,
)
from routes import LEASE_ID as NEVER_GRANTED
from routes import REFUSALS

StartService = Callable[..., str]

POCKET = "jobs/é ?/1"
# A lease that lapses soon after it is left alone, in a service that looks often.
BRIEF_TTL_MS = 1000
BRIEF_LEASE = ("--lease-ttl-ms", str(BRIEF_TTL_MS), "--sweep-ms", "20")
SMALL_BODY = ("--max-body-bytes", "1024")
PATIENCE = 30.0
REFUSAL_EXIT_CODES = {code: exit_code for code, _, _, exit_code in REFUSALS}


async def pull_batch(client: PachinkoClient, consumer_id: str, limit: int = 10) -> Batch:
    """Pull, expecting records or at least a lease."""
    batch = await client.pull(consumer_id, limit)
    assert isinstance(batch, Batch)
    return batch


async def lapsed(client: PachinkoClient, consumer_id: str) -> None:
    """Wait until the service has ended the consumer's lease."""
    with anyio.fail_after(PATIENCE):
        while await client.get_lease(consumer_id):  # noqa: ASYNC110 -- the service has no event.
            await anyio.sleep(0.02)


# ----------------------------------------------------------------- library ---


async def test_probes(service_url: str) -> None:
    """A running service is healthy and ready."""
    async with PachinkoClient(service_url) as client:
        assert await client.healthz() == HealthStatus()
        assert await client.readyz() == ReadinessStatus(ready=True)


async def test_publish_answers_what_became_of_the_record(service_url: str) -> None:
    """The single and the batch publish give each outcome of the service."""
    async with PachinkoClient(service_url) as client:
        assert await client.publish(POCKET, "k", 5, b"\xff\x00") is PublishOutcome.CREATED
        assert await client.publish(POCKET, "k%2F?", 5, b"") is PublishOutcome.NEW_KEY
        assert await client.publish(POCKET, "k", 6, b"new") is PublishOutcome.SUPERSEDED
        assert await client.publish(POCKET, "k", -(2**63), b"old") is PublishOutcome.STALE

        rows = [
            PublishRecord("b", "k", 1, b""),
            PublishRecord("b", "k2", 1, b""),
            PublishRecord("b", "k", 2**63 - 1, b""),
            PublishRecord("b", "k", 1, b""),
            PublishRecord("b", "k2", 1, b""),
        ]
        assert await client.publish_batch(rows) == BatchPublishResult(
            (
                BatchPublishOutcome.CREATED,
                BatchPublishOutcome.NEW_KEY,
                BatchPublishOutcome.SUPERSEDED,
                BatchPublishOutcome.STALE,
                BatchPublishOutcome.EQUAL_RANK,
            )
        )


async def test_marks_stay_until_the_lease_ends(service_url: str) -> None:
    """An ack consumes, a nack takes away and silence requeues, all of them at the release."""
    async with PachinkoClient(service_url) as client:
        await client.publish_batch(
            [
                PublishRecord(POCKET, "done", 1, b"\xff\x00"),
                PublishRecord(POCKET, "bad", 2, b""),
                PublishRecord(POCKET, "left", 3, b"later"),
            ]
        )
        batch = await pull_batch(client, "c/1")
        assert batch.pocket_key == POCKET
        assert batch.records == (
            PulledRecord("done", 1, b"\xff\x00"),
            PulledRecord("bad", 2, b""),
            PulledRecord("left", 3, b"later"),
        )

        acked = await client.ack(batch.lease_id, "c/1", POCKET, "done")
        nacked = await client.nack(batch.lease_id, "c/1", POCKET, "bad")
        repeated = await client.ack(batch.lease_id, "c/1", POCKET, "done")
        renewed = await client.renew(batch.lease_id, "c/1")
        assert isinstance(acked, MarkResult)
        assert (
            batch.expires_at
            <= acked.expires_at
            <= nacked.expires_at
            <= repeated.expires_at
            <= renewed.expires_at
        )

        assert await client.get_lease("c/1") == Lease(
            batch.lease_id,
            POCKET,
            renewed.expires_at,
            (
                HeldRecord("done", 1, b"\xff\x00", Mark.ACKED),
                HeldRecord("bad", 2, b"", Mark.NACKED),
                HeldRecord("left", 3, b"later", Mark.UNSETTLED),
            ),
        )
        assert (await pull_batch(client, "c/1")).records == ()

        released = await client.release(batch.lease_id, "c/1")
        assert released == ReleaseResult(PocketFate.QUEUED, batch.lease_id)
        assert await client.get_lease("c/1") is None

        second = await pull_batch(client, "c/1")
        assert second.lease_id != batch.lease_id
        assert second.records == (PulledRecord("left", 3, b"later"),)
        await client.ack(second.lease_id, "c/1", POCKET, "left")
        assert await client.release(second.lease_id, "c/1") == ReleaseResult(
            PocketFate.IDLE, second.lease_id
        )
        assert await client.pull("c/1", 10) == NoPocket()


async def test_pull_of_nothing(service_url: str) -> None:
    """A pull at limit 0 claims nothing, and under a lease it only extends the lease."""
    async with PachinkoClient(service_url) as client:
        assert await client.pull("c", 0) == NothingClaimed()
        await client.publish("a", "k", 1, b"")
        assert await client.pull("c", 0) == NothingClaimed()

        batch = await pull_batch(client, "c")
        extended = await pull_batch(client, "c", limit=0)
        assert (extended.lease_id, extended.records) == (batch.lease_id, ())
        assert extended.expires_at >= batch.expires_at


@pytest.mark.parametrize(
    ("pocket_key", "record_key"),
    [("a", "b/c"), ("a//b", "k"), ("/a", "k"), ("a", ".."), (".", "k"), ("a", "x" * 1023)],
    ids=["slash", "empty-segment", "leading-slash", "dot-dot", "dot", "too-long"],
)
async def test_bad_record_name_is_refused_on_both_publish_routes(
    service_url: str, pocket_key: str, record_key: str
) -> None:
    """The service owns the rules for record names; one bad row keeps the whole batch out."""
    async with PachinkoClient(service_url) as client:
        with pytest.raises(BadRequestError):
            await client.publish(pocket_key, record_key, 1, b"")
        rows = [PublishRecord("good", "k", 1, b""), PublishRecord(pocket_key, record_key, 1, b"")]
        with pytest.raises(BadRequestError, match="row 2"):
            await client.publish_batch(rows)
        assert await client.pull("c", 1) == NoPocket()


async def test_equal_rank_is_refused(service_url: str) -> None:
    """A publish at the stored rank changes nothing."""
    async with PachinkoClient(service_url) as client:
        await client.publish("a", "k", 1, b"first")
        with pytest.raises(EqualRankError):
            await client.publish("a", "k", 1, b"second")
        assert (await pull_batch(client, "c")).records == (PulledRecord("k", 1, b"first"),)


async def test_body_over_the_limit_is_refused(start_service: StartService) -> None:
    """A body over the limit is refused on both publish routes, and nothing is stored."""
    async with PachinkoClient(start_service(*SMALL_BODY)) as client:
        with pytest.raises(BodyTooLargeError):
            await client.publish("a", "k", 1, bytes(2_000))
        with pytest.raises(BodyTooLargeError):
            await client.publish_batch([PublishRecord("a", "k", 1, bytes(2_000))])
        assert await client.pull("c", 1) == NoPocket()


async def test_body_far_over_the_limit_may_lose_its_refusal(start_service: StartService) -> None:
    """The service closes on an upload it stops reading, which can discard the refusal it sent."""
    async with PachinkoClient(start_service(*SMALL_BODY)) as client:
        with pytest.raises((BodyTooLargeError, TransportError)):
            await client.publish("a", "k", 1, bytes(5_000_000))
        assert await client.pull("c", 1) == NoPocket()


async def test_settle_refusals_and_their_order(service_url: str) -> None:
    """Ack and nack check the lease, then its consumer, then the record, then its mark."""
    async with PachinkoClient(service_url) as client:
        await client.publish_batch(
            [PublishRecord("a", "acked", 1, b""), PublishRecord("a", "nacked", 1, b"")]
        )
        lease_id = (await pull_batch(client, "c")).lease_id
        await client.ack(lease_id, "c", "a", "acked")
        await client.nack(lease_id, "c", "a", "nacked")

        for settle, conflicting in ((client.ack, "nacked"), (client.nack, "acked")):
            with pytest.raises(LeaseNotActiveError):
                await settle(NEVER_GRANTED, "other", "a", "unknown")
            with pytest.raises(LeaseNotYoursError):
                await settle(lease_id, "other", "a", "unknown")
            for pocket_key, record_key in (("a", "unknown"), ("b", conflicting), ("", "")):
                with pytest.raises(RecordNotHeldError):
                    await settle(lease_id, "c", pocket_key, record_key)
            with pytest.raises(MarkConflictError):
                await settle(lease_id, "c", "a", conflicting)

        lease = await client.get_lease("c")
        assert lease is not None
        assert [record.mark for record in lease.records] == [Mark.ACKED, Mark.NACKED]


async def test_renew_and_release_refusals_and_their_order(service_url: str) -> None:
    """Renew and release check the lease, then its consumer."""
    async with PachinkoClient(service_url) as client:
        await client.publish("a", "k", 1, b"")
        lease_id = (await pull_batch(client, "c")).lease_id
        controls: list[Callable[[LeaseId | str, str], Awaitable[object]]]
        controls = [client.renew, client.release]
        for control in controls:
            with pytest.raises(LeaseNotActiveError):
                await control(NEVER_GRANTED, "other")
            with pytest.raises(LeaseNotYoursError):
                await control(lease_id, "other")
        await client.release(lease_id, "c")
        for control in controls:
            with pytest.raises(LeaseNotActiveError):
                await control(lease_id, "c")


async def test_lapsed_lease_is_over(start_service: StartService) -> None:
    """A lease nobody extends lapses; its marks take effect and its last record is queued again."""
    async with PachinkoClient(start_service(*BRIEF_LEASE)) as client:
        await client.publish_batch(
            [PublishRecord("a", "done", 1, b""), PublishRecord("a", "left", 1, b"")]
        )
        lease_id = (await pull_batch(client, "c")).lease_id
        await client.ack(lease_id, "c", "a", "done")

        await lapsed(client, "c")

        with pytest.raises(LeaseNotActiveError):
            await client.ack(lease_id, "c", "a", "left")
        assert (await pull_batch(client, "d")).records == (PulledRecord("left", 1, b""),)


async def test_hold_lease_outlives_the_ttl_and_releases(start_service: StartService) -> None:
    """A held lease is renewed for as long as the block runs, and released after it."""
    policy = LeaseHoldPolicy(renew_interval=BRIEF_TTL_MS / 1000 / 10)
    async with (
        PachinkoClient(start_service(*BRIEF_LEASE)) as client,
        anyio.create_task_group() as task_group,
    ):
        await client.publish("a", "k", 1, b"")
        batch = await pull_batch(client, "c")
        async with client.hold_lease(
            batch.lease_id,
            "c",
            task_group=task_group,
            initial_expires_at=batch.expires_at,
            policy=policy,
        ) as held:
            await anyio.sleep(1.5 * BRIEF_TTL_MS / 1000)
            assert held.expires_at is not None
            assert held.expires_at > batch.expires_at
            await client.ack(held.lease_id, held.consumer_id, "a", "k")
        assert held.release_result == ReleaseResult(PocketFate.IDLE, batch.lease_id)
        assert await client.get_lease("c") is None


async def test_hold_lease_reports_a_lapse(start_service: StartService) -> None:
    """A renewal that comes too late cancels the block and raises what the service said."""
    async with PachinkoClient(start_service(*BRIEF_LEASE)) as client:
        await client.publish("a", "k", 1, b"")
        batch = await pull_batch(client, "c")

        async def sleep_past_the_lapse(_: float) -> None:
            await lapsed(client, "c")

        async with anyio.create_task_group() as task_group:
            with anyio.fail_after(PATIENCE), pytest.raises(LeaseLostError) as lost:
                async with client.hold_lease(
                    batch.lease_id,
                    "c",
                    task_group=task_group,
                    policy=LeaseHoldPolicy(sleep=sleep_past_the_lapse),
                ):
                    await anyio.sleep_forever()
        assert isinstance(lost.value.cause, LeaseNotActiveError)


# --------------------------------------------------------------------- CLI ---


def run(url: str, *args: str, stdin: bytes = b"") -> tuple[int, dict[str, object]]:
    """Run the installed command and return its exit code and the one JSON object it printed.

    An error is printed on standard error alone, and an answer on standard output alone.
    """
    script = Path(sys.executable).with_name("pachinko-client")
    done = subprocess.run(
        [script, "--base-url", url, *args], input=stdin, capture_output=True, check=False
    )
    (printed,) = filter(None, (done.stdout, done.stderr))
    answer: dict[str, object] = json.loads(printed)
    assert ("error" in answer) == bool(done.stderr)
    return done.returncode, answer


def test_cli_works_through_a_pocket(service_url: str) -> None:
    """Every command does its part of one consumer's work."""

    def cli(*args: str, stdin: bytes = b"") -> tuple[int, dict[str, object]]:
        return run(service_url, *args, stdin=stdin)

    assert cli("healthz") == (0, {"ok": True})
    assert cli("readyz") == (0, {"ready": True})
    assert cli("pull", "c/1") == (4, {"outcome": "no_pocket"})
    assert cli("pull", "c/1", "--limit", "0") == (7, {"outcome": "nothing_claimed"})
    assert cli("lease", "c/1") == (5, {"lease": None})

    published = cli("publish", POCKET, "done", "--rank", "-1", stdin=b"\xff\x00")
    assert published == (0, {"outcome": "created"})
    row = {"pocket_key": POCKET, "record_key": "bad", "rank": 2, "payload": ""}
    line = json.dumps(row).encode()
    batch_answer = cli("publish-batch", stdin=line + b"\n" + line)
    assert batch_answer == (6, {"outcomes": ["new_key", "equal_rank"]})

    code, batch = cli("pull", "c/1", "--limit", "10")
    lease_id = str(batch["lease_id"])
    done = {"record_key": "done", "rank": -1, "payload": "/wA="}
    bad = {"record_key": "bad", "rank": 2, "payload": ""}
    assert code == 0
    assert batch == {
        "outcome": "batch",
        "lease_id": lease_id,
        "pocket_key": POCKET,
        "expires_at": batch["expires_at"],
        "records": [done, bad],
    }

    for command in (
        ("ack", lease_id, "c/1", POCKET, "done"),
        ("nack", lease_id, "c/1", POCKET, "bad"),
        ("renew", lease_id, "c/1"),
    ):
        code, extended = cli(*command)
        assert code == 0
        assert extended.keys() == {"expires_at"}
    assert cli("lease", "c/1") == (
        0,
        {
            "lease": {
                "lease_id": lease_id,
                "pocket_key": POCKET,
                "expires_at": extended["expires_at"],
                "records": [{**done, "mark": "acked"}, {**bad, "mark": "nacked"}],
            }
        },
    )
    assert cli("release", lease_id, "c/1") == (0, {"pocket": "idle", "lease_id": lease_id})


@pytest.mark.parametrize("unbuffered", ["", "1"], ids=["buffered", "unbuffered"])
@pytest.mark.parametrize("state", ["read-only", "broken-pipe"])
def test_cli_reports_an_answer_it_cannot_print(
    state: str, unbuffered: str, service_url: str
) -> None:
    """The request was made, but losing its answer is an error like any other.

    Buffered, the write fails again when Python exits, which must not change what is reported.
    """
    script = Path(sys.executable).with_name("pachinko-client")
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as read_end, os.fdopen(writer, "wb") as write_end:
        if state == "broken-pipe":
            read_end.close()
        done = subprocess.run(
            [script, "--base-url", service_url, "healthz"],
            stdout=read_end if state == "read-only" else write_end,
            stderr=subprocess.PIPE,
            env={**os.environ, "PYTHONUNBUFFERED": unbuffered},
            check=False,
        )

    assert done.returncode == 1
    assert json.loads(done.stderr)["error"] == "internal_error"


def test_cli_reports_every_refusal_the_service_sends(start_service: StartService) -> None:
    """Each refusal exits with its own code and names itself on standard error."""
    url = start_service(*SMALL_BODY)
    assert run(url, "publish", "a", "k", "--rank", "1") == (0, {"outcome": "created"})
    lease_id = str(run(url, "pull", "c")[1]["lease_id"])
    assert run(url, "ack", lease_id, "c", "a", "k")[0] == 0

    refused = [
        (("publish", "a", "b/c", "--rank", "1"), b"", "bad_request"),
        (("publish", "a", "k", "--rank", "1"), b"", "equal_rank"),
        (("publish", "a", "big", "--rank", "1"), bytes(2_000), "body_too_large"),
        (("renew", NEVER_GRANTED, "c"), b"", "lease_not_active"),
        (("release", lease_id, "other"), b"", "lease_not_yours"),
        (("ack", lease_id, "c", "b", "k"), b"", "record_not_held"),
        (("nack", lease_id, "c", "a", "k"), b"", "mark_conflict"),
    ]
    for command, stdin, name in refused:
        code, error = run(url, *command, stdin=stdin)
        assert (code, error["error"]) == (REFUSAL_EXIT_CODES[name], name)
        assert error["message"]


# ----------------------------------------------------------------- service ---


@pytest.mark.parametrize("name", ["missing", "."])
def test_missing_service_binary_fails_the_test(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    """Without a service to test against, a test fails; it is never skipped."""
    monkeypatch.setenv("PACHINKO_BIN", str(tmp_path / name))
    with pytest.raises(pytest.fail.Exception, match="just install-service"):
        service_binary()
