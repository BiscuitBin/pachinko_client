# pachinko-client

`pachinko-client` is an MVP pure-Python `anyio` client (`pachinko_client`) and Typer CLI (`pachinko-client`) for the `pachinko` work queue ([BiscuitBin/pachinko](https://github.com/BiscuitBin/pachinko)).

## What it does

A publisher puts records into pockets, and a consumer works through one pocket at a time under a lease. The library and the CLI cover every route of the service: `healthz`, `readyz`, single and batch publish, pull, the lease read, ack, nack, renew, and release. In the library, `Batch` and `Lease` are live objects whose `hold()` renews the lease in the background and releases it at the end.

Early development: nothing is published to a package index yet, and names may still change.

## Install

The client needs Python 3.11 or later:

```sh
pip install "pachinko-client @ git+https://github.com/BiscuitBin/pachinko_client"
```

It talks to a running service, which needs [Rust](https://rustup.rs/) to build:

```sh
cargo install --git https://github.com/BiscuitBin/pachinko --rev 896f3351e3d120f485a869c604dccabedc15d270 --locked pachinko
pachinko serve
```

What the client expects of the service is recorded in the Pact contract ([pacts/README.md](pacts/README.md)).

## Use the library

Everything is `async` and runs on `asyncio` or `trio` through `anyio`. Publishers and consumers run independently against the same service.

### Publish records

This publishes two records in a batch, then tries to publish the first key again at the same rank:

```python
import anyio

from pachinko_client import EqualRankError, PachinkoClient, PublishRecord


async def main() -> None:
    async with PachinkoClient("http://127.0.0.1:8080") as client:
        await client.publish_batch(
            [
                PublishRecord("invoices/eu", "7", rank=1, payload=b"send"),
                PublishRecord("invoices/eu", "8", rank=1, payload=b"\xff"),
            ]
        )
        try:
            await client.publish("invoices/eu", "7", rank=1, payload=b"send again")
        except EqualRankError as refusal:
            print(refusal.code)


anyio.run(main)
```

A higher rank replaces the stored record, a lower one is `stale`, and an equal one is refused.

### Consume a batch

This pulls records from one pocket and settles each one while the lease is held:

```python
import anyio

from pachinko_client import Batch, PachinkoClient


async def main() -> None:
    async with PachinkoClient("http://127.0.0.1:8080") as client:
        batch = await client.acquire_lease("consumer-1", limit=10)
        if not isinstance(batch, Batch):
            return  # NoPocket: nothing is queued.
        async with batch.hold():
            for record in batch.records:
                settle = batch.ack if record.payload == b"send" else batch.nack
                await settle(record)
        print(batch.release_result.pocket)


anyio.run(main)
```

- **Marks:** an ack or a nack is only a mark until the lease ends. Then an acked record is gone, a nacked one is a dead letter, and an unsettled one is queued again.
- **A lost lease:** if renewal fails for good, `hold()` cancels its block and raises `LeaseLostError`; if the release fails, it raises `LeaseReleaseError`.

### Recover a lost batch

A pull that fails with a timeout, a transport error, or a protocol error may still have granted a lease, and its records are not handed out again. Read the lease before you pull again and hold it like a batch:

```python
import anyio

from pachinko_client import Mark, PachinkoClient


async def main() -> None:
    async with PachinkoClient("http://127.0.0.1:8080") as client:
        lease = await client.get_lease("consumer-1")
        if lease is None:
            return  # The pull granted nothing: pull again.
        async with lease.hold():
            for record in lease.records:
                print(record.record_key, record.mark)
                if record.mark is Mark.UNSETTLED:
                    await lease.ack(record)


anyio.run(main)
```

### Errors and retries

- **Errors:** every error is a `PachinkoError`. Each refusal by the service has its own class with `code`, `status_code`, and `message`. `hold()` raises `LeaseLostError`, `LeaseReleaseError`, or your own exception directly, never wrapped in a task group it made.
- **Retries:** nothing but the renewals inside `hold()` is ever retried for you.

## Use the CLI

Each command makes one request and prints one line of JSON: an answer on standard output, an error on standard error.

### Publish a record

```sh
export PACHINKO_BASE_URL=http://127.0.0.1:8080

printf 'send' | pachinko-client publish invoices/eu 7 --rank 1
```

### Consume a record

```sh
export PACHINKO_BASE_URL=http://127.0.0.1:8080

batch=$(pachinko-client pull consumer-1 --limit 10)
lease_id=$(printf '%s' "$batch" | python -c 'import json, sys; print(json.load(sys.stdin)["lease_id"])')
pachinko-client ack "$lease_id" consumer-1 invoices/eu 7
pachinko-client release "$lease_id" consumer-1
```

### Commands and exit codes

| Command | What it does |
| --- | --- |
| `healthz` | Checks that the service process is alive. |
| `readyz` | Asks whether the service takes requests. |
| `publish POCKET_KEY RECORD_KEY --rank INT [--payload-file PATH]` | Publishes one record. The payload comes from standard input unless a file is named. |
| `publish-batch [--input PATH]` | Publishes JSON Lines, each an object with exactly `pocket_key`, `record_key`, `rank`, and `payload` (base64). |
| `pull CONSUMER_ID [--limit INT]` | Takes records, one by default, under the consumer's lease. |
| `lease CONSUMER_ID` | Reads the consumer's lease without extending it. |
| `ack LEASE_ID CONSUMER_ID POCKET_KEY RECORD_KEY` | Marks a held record as done. |
| `nack LEASE_ID CONSUMER_ID POCKET_KEY RECORD_KEY` | Marks a held record as not done. |
| `renew LEASE_ID CONSUMER_ID` | Extends a lease. |
| `release LEASE_ID CONSUMER_ID` | Ends a lease and settles what it held. |
| `version` | Prints the version, as `--version` does. |

Shared options go before the command: `--base-url URL` (or `PACHINKO_BASE_URL`), `--timeout SECONDS`, and `--trust-env`, which honours proxy and certificate environment variables. `pachinko-client COMMAND --help` explains one command.

| Exit code | Meaning |
| --- | --- |
| `0` | The request succeeded. |
| `1` | `internal_error`: a fault in the client. |
| `2` | `invalid_argument`, or a usage error. |
| `3` | `readyz`: the service is not ready. |
| `4` | `pull`: no pocket is queued. |
| `5` | `lease`: the consumer has no lease. |
| `6` | `publish-batch`: at least one row was refused as `equal_rank`. |
| `7` | `pull`: a limit of 0 found no lease to extend. |
| `10` | `transport_error` |
| `11` | `transport_timeout` |
| `12` | `protocol_error` |
| `20` | `bad_request` |
| `21` | `equal_rank` |
| `22` | `lease_not_active` |
| `23` | `lease_not_yours` |
| `24` | `record_not_held` |
| `25` | `mark_conflict` |
| `26` | `too_many_rows` |
| `27` | `payload_too_large` |
| `28` | `body_too_large` |
| `29` | `not_ready` |
| `30` | `request_timeout` |
| `31` | `request_timeout` on `pull`, which may have granted a lease. |

## Known limits

- The service no longer sends `too_many_rows`, `payload_too_large`, `not_ready`, or `request_timeout`. The client still understands them.
- A body far over the service's `--max-body-bytes` can end in a transport error instead of `body_too_large`: the service closes the connection on an upload it stops reading, and the refusal can be lost with it.
- No route shows superseded records or dead letters, so the client cannot either.
- `expires_at` comes from the service's clock, and `hold()` compares it with the local wall clock. A service clock more than one lease lifetime ahead of the client's loses the lease; one that far behind renews every second, without retries.
- `pull()` on a live `Batch` or `Lease` knows only the leases that this client is holding via `hold()`. One held by another client or process, or one that is not inside `hold()`, can be released by mistake after a lapse.
- `hold()` is built for leases much longer than its own timeouts, such as the service's 300 s default. A renewal waits for a `pull()` in flight on the same object, and its first attempt may take 10 s. So a lease can lapse before `hold()` notices if it is under about 70 s and a pull stalls, if it is under about 20 s and a renewal stalls, or if there is no read timeout.
- If a call on a live `Batch` or `Lease` shows that the lease has ended, its renewals stop, whichever task made the call. If you catch that error, `hold()` raises nothing more and `release_result` stays `None`.

## Development

From a clone, with `git`, [uv](https://docs.astral.sh/uv/), and [just](https://just.systems/):

```sh
just initialize
just check
```

`just initialize` prepares this worktree's `.venv` and caches (it needs the network and leaves tracked files untouched). `just check` runs offline, contract tests included. `.venv/bin/pachinko-client` then runs the CLI from source.

Run `just --list` to see all available recipes.

- [CONTRIBUTING.md](CONTRIBUTING.md) — setup, running the check, and working with secondary worktrees
- [pacts/README.md](pacts/README.md) — the committed Pact V4 contract and its provider states
- [docs/boundaries.md](docs/boundaries.md) — module-layer boundaries and `tach.toml` configuration
- [docs/terminology.md](docs/terminology.md) — domain vocabulary shared with the `pachinko` service
- [docs/decisions/README.md](docs/decisions/README.md) — architecture and tooling decision records
- [AGENTS.md](AGENTS.md) — instructions for coding agents

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).
