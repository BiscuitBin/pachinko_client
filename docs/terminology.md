# Terminology

`pachinko-client` adopts the `pachinko` service's domain vocabulary for all public Python API names, CLI commands and options, specifications, tests, and documentation.

Upstream source of truth: [BiscuitBin/pachinko `docs/project/terminology.md`](https://github.com/BiscuitBin/pachinko/blob/2df967e4149c31a71b515d55093835d84905494e/docs/project/terminology.md) and [`docs/reference/http-api.md`](https://github.com/BiscuitBin/pachinko/blob/2df967e4149c31a71b515d55093835d84905494e/docs/reference/http-api.md) on branch `quint-spec` at commit `2df967e` (`2df967e4149c31a71b515d55093835d84905494e`, fetched 2026-12-11). When this page and the upstream service terminology disagree, the upstream terminology wins and this page is updated together with its recorded commit.

The wire has since moved to the rebuilt service, recorded in [docs/specs/wire.allium](specs/wire.allium): branch `claude/bold-curie-w724zk` at commit `896f3351e3d120f485a869c604dccabedc15d270` ([decision 0021](decisions/0021-rebuild-server-wire-and-end-to-end-tests.md)). The **Batch** row and the wire and client terms below follow it; the other domain terms are still as fetched at `2df967e`.

## Domain terms

All domain terms below come from the `The domain` table of upstream `docs/project/terminology.md` (module `pachinko`) at `2df967e`.

| Term | Meaning |
| --- | --- |
| **Pocket** | One entry of the queue, named by a pocket key; it owns its records. Queued pockets are ordered by position, smallest first, and that order is the pocket order. |
| **Record** | The one slot a record key has in a pocket, carrying the latest rank and payload; a supersede changes those two and keeps the record's position. |
| **Rank** | The publisher-supplied order between the versions of one key; higher wins, and `pachinko` only compares. A version is one publish of a key and its rank orders it; the rank itself is never called a version. |
| **Payload** | The opaque bytes a record carries; `pachinko` never reads them. |
| **Supersede** | A higher rank replaces a record's rank and payload in place; the record keeps its slot. |
| **Superseded record** | A version that lost a supersede while no consumer held it; a held version no consumer acked or nacked, replaced at its lease's end by the newer version deferred behind it; or an arrival with a lower rank than stored, marked stale. Kept visible until it decays. Nothing is dropped silently. |
| **Dead letter** | A nacked version, made when the lease it was nacked under ends, never at the nack, and kept visible until it decays. |
| **Lease** | A consumer's exclusive, renewable claim on one pocket: one per consumer and one per pocket at a time. Each lease has a unique id, never reused, which batches, the lease read, and release's answer carry; ack, nack, renew, and release carry that lease and are rejected once it has ended. Pull, ack, nack, and renew extend it; release ends it. |
| **Consumer** | The party that pulls, acks, nacks, renews, and releases, named by the consumer id it sends with each operation. Nothing registers a consumer id. Distinct from the library's caller. |
| **Publisher** | The party that publishes records into pockets. It sends no id. |
| **Batch** | What a pull that claims or holds a lease hands back: the lease, the pocket key, `expires_at`, and zero or more records, smallest position first. An empty batch is not an error. |
| **Queued, leased, idle, parked** | A pocket's states. `queued` waits in the pocket order; `leased` is held by one consumer; `idle` has no records; `parked` was set aside after `max_consecutive_expiries` lease expiries with no ack, nack, release, or revive between them, until a publish that adds or raises a record revives it. |
| **Queued, held** | A record's states. `queued` waits in its pocket; `held` has been handed to the pocket's consumer and stays in the lease's held set until the lease ends. |
| **Held set** | The records a lease holds: each one handed out under it, at the rank and payload it was handed out with, with its mark, until the lease ends, whether acked, nacked, or neither. The lease read shows it, and the lease's end, by release or lapse, reconciles it. |
| **Mark** | What the consumer has said of a held record under its lease: `unsettled`, `acked`, or `nacked`. The first ack or nack stands; the lease's end acts on it. Never a record state, which is `queued` or `held`. |
| **Deferred** | A newer version that arrived while its key was held, waiting behind the held version until the lease ends; a still newer one replaces it and sheds it. Not a record state: the record is `held`. |
| **Queue** | The deployment's one queue: it owns the pocket order, hands out positions, and records the last lease id granted. One deployment is one queue. |
| **Position** | Where a pocket stands in the pocket order and a record in its pocket: the queue's counter when it entered or re-entered, smallest first. A pocket carries one only while `queued` or `leased`; an `idle` or `parked` pocket has none. A supersede and an expiry requeue keep it. A deferred version takes a fresh one when it arrives, its arrival position, which the record takes at the lease's end when the held version was acked or nacked; behind an unsettled held version it takes the held version's position instead. A release with records left or a revival gives the pocket a fresh one. |
| **Pocket order, the pocket's records** | Say **pocket order** for the queue of pockets and **the pocket's records** for what one pocket holds. |
| **Latest time** | `queue.latest`: the latest effective timestamp committed by any clock-reading rule (`at = max(now, queue.latest)`). Rules hold readings behind it at it; rejected actions and rules that read no clock leave it alone. |
| **Due** | An active lease or shed entry whose `expires_at <= at`, where `at` is the tick's one effective timestamp (`max(now, queue.latest)`). Exact equality `expires_at = at` is due. |
| **Tick** | The upstream `Timekeeping` trigger `Tick()` and the pass it drives: hold one `at = max(now, queue.latest)`, commit `TickMovesTimeOn`, apply all due lapses earliest `expires_at` first then grant order, then decay due superseded records then dead letters earliest `expires_at` first then creation order, and report the lapsed leases and two decay counts. |
| **Outcome** | Upstream specification term: one trigger firing together with every event rule its chain emits (`Handed`, `PocketTouched`, `LeaseLapsed`, `Freed`), seen through one `at` and committed or rejected as one checked unit. Do not use bare "outcome" in the client API for a wire reply field; see the qualified client terms below. |
| **Publish outcome** | What a single publish answers (`PublishOutcome` upstream): `created` (new pocket), `new_key` (new key in an existing pocket), `superseded` (replaced an unheld version or deferred behind a held one), or `stale` (older rank than stored or deferred). Does not include `equal_rank`. |
| **Pocket fate** | Whether a released pocket still has queued or deferred records (`queued`) or goes idle (`idle`) (`PocketFate` upstream). |

## Wire and client terms

Upstream reserves bare **Outcome** for a specification trigger-chain unit while defining **Publish outcome** and **Pocket fate** for two wire reply enums. To avoid clashing with upstream's **Outcome**, `pachinko-client` adopts upstream's qualified names where they exist (**Publish outcome**, **Pocket fate**) and qualifies the remaining wire results as **Batch publish outcome** (for per-row `POST /records` answers, which extend publish outcome with `equal_rank`) and **Pull result** (for the discriminated `Batch`, `NoPocket`, or `NothingClaimed` answer of `POST /consumers/{consumer_id}/pull`, rather than bare "outcome").

| Term | Meaning |
| --- | --- |
| **Service** | The `pachinko` HTTP/JSON work-queue service (`BiscuitBin/pachinko`, from upstream's `The repository` table). |
| **Caller** | Code that calls the `pachinko_client` Python library (adapted from upstream's `The repository` table). Distinct from **Consumer**, the domain party identified by a consumer id. |
| **Refusal** | A structured non-2xx HTTP reply from the service with JSON body `{"error": "<code>", "message": "<text>"}` and a fixed status in upstream `http-api.md`, "Errors". Distinct from transport failures and protocol/malformed-response errors. |
| **Lease id** | A lease's unique identifier: a 36-character hyphenated lower-case RFC 9562 version 7 UUID (`8-4-4-4-12`), strictly rising across claims and never reused, carried on batches, lease reads, and release answers, and named in the path of `ack`, `nack`, `renew`, and `release` (`http-api.md`, "Routes"). |
| **Consumer id** | The caller-supplied string naming a consumer in pull and lease-read paths and in lease-action request bodies. Nothing registers it; two callers sending the same consumer id share one lease (`http-api.md`, "Routes"). |
| **Pocket key** | The string naming a pocket (on single `PUT`, every path segment but the last, split on literal `/` and each percent-encoded; JSON field `pocket_key` on batch publish, pull batches, lease reads, ack, and nack). |
| **Record key** | The string naming a record within a pocket (the last, percent-encoded path segment on single `PUT`; JSON field `record_key` on batch publish, pull batches, lease reads, ack, and nack). |
| **Batch publish outcome** | One per-row entry returned by `POST /records` (`BatchPublishOutcome` in Python): `created`, `new_key`, `superseded`, `stale`, or `equal_rank`. Extends upstream's four-value **Publish outcome** with `equal_rank`, which single `PUT` refuses with 409 `equal_rank`. |
| **Pull result** | The discriminated data reply of `POST /consumers/{consumer_id}/pull` (`PullResult` from `PachinkoClient.acquire_lease`): a live `Batch` (wire `"outcome": "batch"`), `NoPocket` (wire `"outcome": "no_pocket"`), or `NothingClaimed` (wire `"outcome": "nothing_claimed"`, a pull at `limit` 0 with no active lease). Like `Lease` from `PachinkoClient.get_lease`, a returned `Batch` is bound to the client and provides `ack`, `nack`, `pull`, `renew`, `release`, and `hold()` ([decision 0024](decisions/0024-live-leases-and-hold.md)). Avoids bare **Outcome**. |

## Words to avoid

Use the service's and client's canonical terms rather than generic queue synonyms in code, CLI help, specs, tickets, and docs:

| Avoid | Use instead |
| --- | --- |
| "partition", "group", "primary-queue entry" | **Pocket** |
| "message", "item", "event" | **Record** |
| "version" (for the rank itself) | **Rank** (a version is one publish of a key; its rank orders it) |
| "body" (for record data), "value" | **Payload** |
| "duel", "dedupe", "upsert" | **Supersede** |
| "dropped" | **Superseded record** (nothing is dropped silently) |
| "poison message" | **Dead letter** |
| "lock" | **Lease** |
| "holder", "subscriber", "worker", "caller" (for the domain party) | **Consumer** (use **Caller** for Python code calling the library) |
| "producer" | **Publisher** |
| "transaction" | **Held set** |
| "record state" (for `unsettled`/`acked`/`nacked`) | **Mark** (a record's state is `queued` or `held`) |
| "topic" | **Queue** |
| "timestamp" (for queue ordering) | **Position** |
| "primary queue", "secondary queue" | **Pocket order**, **the pocket's records** |
| "overdue" (alone) | **Due** (`expires_at <= at`) |
| "server", "daemon", "app" (for `pachinko`) | **Service** |
| bare "outcome" (for a wire reply or Python type) | **Publish outcome**, **Batch publish outcome**, **Pull result**, or **Pocket fate** |
