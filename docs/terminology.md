# Terminology

`pachinko-client` adopts the `pachinko` service's domain vocabulary for all public Python API names, CLI commands and options, tests, and documentation.

Upstream source of truth: [BiscuitBin/pachinko `docs/project/terminology.md`](https://github.com/BiscuitBin/pachinko/blob/cccf28028a193290284eab8f81bb12a5d219044d/docs/project/terminology.md) on branch `quint-spec` at commit `cccf280` (`cccf28028a193290284eab8f81bb12a5d219044d`). When this page and the upstream service terminology disagree, the upstream terminology wins and this page is updated together with its recorded commit.

## Domain terms

| Term | Meaning |
| --- | --- |
| **Pocket** | One entry of the queue, named by a pocket key; it owns its records. Queued pockets are ordered by position, smallest first (the pocket order). |
| **Record** | The single slot a record key has in a pocket, carrying the latest rank and payload; a supersede changes those two and keeps the record's position. |
| **Rank** | The publisher-supplied order between versions of one record key; higher wins, and `pachinko` only compares ranks. A version is one publish of a key and its rank orders it; the rank itself is never called a version. |
| **Payload** | The opaque bytes a record carries; `pachinko` never inspects them. |
| **Supersede** | A higher rank replaces a record's rank and payload in place; the record keeps its slot. |
| **Lease** | A consumer's exclusive, renewable claim on one pocket: at most one per consumer and one per pocket at a time. A batch names the lease it was pulled under; ack, nack, renew, and release carry that lease and are rejected once it has ended. Pull, ack, nack, and renew extend it; release ends it. |
| **Consumer** | The party that pulls, acks, nacks, renews, and releases, named by the consumer id it sends with each operation. Nothing registers a consumer id. |
| **Publisher** | The party that publishes records into pockets. It sends no id. |
| **Batch** | What a pull returns: the lease, the pocket key, and zero or more records ordered smallest position first. An empty batch is not an error. |
| **Held set** | The records a lease holds: each record handed out under that lease, at the rank and payload it was handed out with and with its mark, until the lease ends (whether acked, nacked, or unsettled). Ending the lease by release or expiry reconciles the held set. |
| **Mark** | What the consumer has said of a held record under its lease: `unsettled`, `acked`, or `nacked`. The first ack or nack stands; the lease's end acts on it. Distinct from a record's state (`queued` or `held`). |
| **Dead letter** | A nacked version, created when the lease it was nacked under ends (never at the nack itself), and kept visible until it decays. |

## Words to avoid

Use the service's term rather than generic queue synonyms in code, CLI help, tickets, and docs:

| Avoid | Use instead |
| --- | --- |
| "partition", "group" | **Pocket** |
| "message", "item" | **Record** |
| "body" | **Payload** |
| "upsert" | **Supersede** |
| "worker", "subscriber" | **Consumer** |
| "producer" | **Publisher** |
| "lock" | **Lease** |
| "transaction" | **Held set** |
| "poison message" | **Dead letter** |
