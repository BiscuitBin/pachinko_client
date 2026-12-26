# pachinko-client

A small synchronous Python client for [pachinko](https://github.com/BiscuitBin/pachinko), an
in-memory work queue served over HTTP/JSON. Publishers put keyed, ranked records into pockets;
consumers pull them under an exclusive lease on one pocket at a time and ack each one when it is
done.

The [pachinko README](https://github.com/BiscuitBin/pachinko#readme) specifies how the queue
behaves, including its limits. This page covers only the client.

## Install

The client needs Python 3.11 or later and is not on PyPI. Add it to a uv project from source:

```sh
uv add git+https://github.com/BiscuitBin/pachinko_client
```

## Use

Start a pachinko server, then publish a record:

```python
from pachinko_client import Pachinko

with Pachinko("http://127.0.0.1:8080") as queue:
    outcome = queue.publish("tenant-a", "k1", rank=1, payload={"width": 640})
    print(outcome)  # created
```

Consume records in another process. Give each worker its own consumer id:

```python
import time

from pachinko_client import Pachinko


def handle(payload):
    print(payload)  # {'width': 640}


with Pachinko("http://127.0.0.1:8080") as queue:
    while True:
        lease = queue.pull("worker-1", limit=10)
        if lease is None:
            time.sleep(1)  # nothing queued; there is no long poll
            continue
        for record in lease.records:
            handle(record.payload)
            lease.ack(record)  # not acked = handed out again later
```

## Interface

`Pachinko(base_url="http://127.0.0.1:8080", *, transport=None)` is the queue. It is a context
manager that closes itself. `transport` is an `httpx2` transport, for tests.

| Method | Reply |
| --- | --- |
| `publish(pocket_key, record_key, rank, payload)` | `"created"`, `"superseded"` or `"stale"` |
| `pull(consumer_id, limit=1)` | a `Lease`, or `None` when there is nothing to hand out |
| `close()` | `None`; closes the connections but ends no lease |

A `Lease` is a consumer's claim on one pocket. It has an `id`, a `pocket_key`, the `records` this
pull handed out, and `ttl_ms`: it lapses that many milliseconds after the last pull, ack or renew.

| Method | Meaning | Raises |
| --- | --- | --- |
| `ack(record)` | the record is done | `LeaseNotActive`, `RecordNotHeld` |
| `renew()` | keep the lease for another `ttl_ms` | `LeaseNotActive` |
| `release()` | end the lease now; unacked records are handed out again | |

A `Record` is a value with a `key`, a `rank` (a signed 64-bit integer) and a `payload` (any
JSON value).

## Errors

- `LeaseNotActive` and `RecordNotHeld` mean the queue refused the message. Both are
  `PachinkoError`s, and `code` holds the wire's error code. After `LeaseNotActive`, drop the rest of
  the batch and pull again: its unacked records may already be with another consumer.
- `httpx2.HTTPStatusError` means a bug in the caller or the server, such as a `limit` of 0.
- Other `httpx2` errors, such as `httpx2.ReadTimeout`, mean the message may or may not have arrived.
  The client never retries. Publishing again is `stale` if the record is still queued, but if it was
  already acked it is queued a second time.

## Development

The end-to-end tests run against a real server. Build one with `cargo build --release` in the
pachinko repository and name it in `PACHINKO_BIN`; without it those tests are skipped.

```sh
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy
PACHINKO_BIN=/path/to/pachinko uv run pytest
```
