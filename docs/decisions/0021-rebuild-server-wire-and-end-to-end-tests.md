# 0021: Rebuild, server wire, and end-to-end tests

## Status

Accepted. Section 4, the service pin file, and the consequences that rest on them are superseded by [0022: A committed Pact contract instead of the service binary](0022-committed-pact-contract.md)

Supersedes [0008](0008-pact-contract-testing.md). Amends [0009](0009-respx2-for-client-http-faking.md), [0011](0011-banned-imports-and-no-mocks.md), [0014](0014-ci-workflow-and-check-gate.md), [0018](0018-mvp-client-scope.md), [0019](0019-client-spec-layout-and-wire-imports.md), and [0020](0020-inline-snapshots.md), which keep their text; where they disagree with this record, this record holds.

## Context

The maintainer asked for both `pachinko` and `pachinko-client` to be rebuilt from scratch as a simple MVP that still obeys its Allium specifications. The client's specifications were pinned to `BiscuitBin/pachinko` at `2df967e4149c31a71b515d55093835d84905494e`. The service has moved since: its record-name and `PUT` route change, `pocket_key` on ack and nack, and `nothing_claimed` landed, and its rebuild dropped the request timeout and two of its size limits. A client built to the old pin cannot publish one record, ack, or nack against it.

Nothing had shown this. Pact tests checked the client against the client's own expectation of the service, and provider verification, which would have failed, was never wired.

## Decision

### 1. One small implementation of the same specifications

The library and CLI are rebuilt as one small implementation. `docs/specs/` still decides behaviour: public names, types, errors, commands, options, output, and exit codes are the specifications', changed only as listed below. The held-lease helper (`helper.allium`) is part of the rebuild.

| File in `src/pachinko_client/` | Holds |
| --- | --- |
| `__init__.py` | The public names, and nothing else. |
| `_client.py` | `PachinkoClient`: its lifecycle, one method for each route, and the one place that sends a request and turns every failure into an error. |
| `_wire.py` | The public values, and how each is checked, written to the wire, and read from it. |
| `_errors.py` | The errors, and the table of refusals. |
| `_hold.py` | `hold_lease`: its policy, its handle, the renewals, and the release. |
| `cli.py`, `__main__.py` | The CLI: one command for each route. |

Nothing in the specifications is ahead of the code any more, so the notes that said so are removed from all eight modules.

### 2. The pin moves to the rebuilt service

The authoritative wire is `BiscuitBin/pachinko`, branch `claude/bold-curie-w724zk`, commit `896f3351e3d120f485a869c604dccabedc15d270`. `.service-commit` holds that commit, and a test compares it with the header of `wire.allium`. The rest of 0018 section 10 (one pin, moved only by a new record, specifications first) stands.

Every amended clause:

| Module | Clause | Now states |
| --- | --- | --- |
| `wire` | header | The new pin. |
| `wire` | `PathSegmentEncoding` | `/` separators inside `pocket_key` travel literally on the publish route; each segment is still encoded once. |
| `wire` | `IdentifierEmptyRules` | `""` is accepted for `pocket_key`, as for `record_key`, in ack and nack bodies. |
| `wire` | `WireRefusalCode`, `RefusalError` comments | The 11-row map is the client's; the service sends seven of its codes. |
| `client` | `ClientTimeout` comment | The service has no request timeout; the 35 s read timeout is the only bound. |
| `client` | `CliExitClass`, `NothingClaimedDataExitsSeven`, `NothingClaimedDataOnlyOnPull` | New data class `nothing_claimed_data`: exit `7`, on `pull` only. |
| `client` | `UnexposedOperatorLimits` | The rebuilt service's flags. |
| `client` | `FailClosedProtocolAndTransportMapping` | A bare `httpx2.HTTPError` and `httpx2.CookieConflict` map to `TransportError`, or to `ClientClosedError` once the HTTP client is closed. |
| `client` | `CliJsonStreamsAndErrorShapes` | `7` joins the data exits. |
| `probes` | `HealthzWireContract`, `ReadyzWireContract` | No request-timeout flag; the service no longer sends `503 not_ready`, which the client still returns as data. |
| `publish` | header, `PublishCall` comment | `PUT /records/{*name}`. |
| `publish` | `PublishWireContract` | The new route and its encoding, the three refusals sent, the record-name rules, and no request-timeout comparison. |
| `publish` | `PublishBatchWireContract` | Four ordered whole-batch refusals, the record-name rules, and no request-timeout comparison. |
| `lease` | `NothingClaimed`, `empty_nothing_claimed`, `PullResult` and its invariants | `PullResult = Batch \| NoPocket \| NothingClaimed`. |
| `lease` | `PullCall`, `PullWireSurface`, `DeliverPullBatch`, `DeliverPullNoPocket`, `DeliverPullNothingClaimed` | The new reply and its terminal state `nothing_claimed_returned`. |
| `lease` | `PullWireContract` | `nothing_claimed` is data; `limit == 0` with no lease claims nothing; the two refusals sent. |
| `lease` | `GetLeaseWireContract` | The service refuses no request the client can send here. |
| `lease` | `LeaseCliSurface`, `PullCliCommand`, `RunCliPullNothingClaimed` | `pull` prints `{"outcome": "nothing_claimed"}` and exits `7`. |
| `settle` | header | Cites this record instead of the old pin. |
| `settle` | `AckCall`, `NackCall`, `SettleLibrarySurface`, `CallAck`, `CallNack` | Take `pocket_key` between `consumer_id` and `record_key`. |
| `settle` | `AckAndNackWireContract` | The body is `{"consumer_id", "pocket_key", "record_key"}`; both keys are sent as given. |
| `settle` | `SettleRefusalCheckOrder` | The body is checked before the lease id's shape; `record_not_held` covers another pocket's key; `413 body_too_large` is the one cross-cutting refusal. |
| `settle` | `SettleCliCommands` | `ack` and `nack` take `LEASE_ID CONSUMER_ID POCKET_KEY RECORD_KEY`. |
| `renew_release` | header, `ReleaseResult` comment | Cites this record; no ticket language. |
| `renew_release` | `RenewWireContract`, `ReleaseWireContract` | No ticket language; behaviour unchanged. |
| `renew_release` | `LeaseControlRefusalCheckOrder` | As `SettleRefusalCheckOrder`: body before lease id shape, and one cross-cutting refusal. |

`helper` is unchanged.

Four choices within that table:

- **The service owns the record-name rules.** The client checks only what it needs to form a request. A name the service refuses comes back as `BadRequestError` (exit `20`), so the grammar lives in one place.
- **`NothingClaimed` has its own exit code.** Exit `7` is the next free data code. Sharing `4` with `NoPocket` would hide the difference between an empty queue and a pull that asked for nothing.
- **All 11 refusal codes stay.** The service no longer sends `too_many_rows`, `payload_too_large`, `not_ready`, or `request_timeout`. The client keeps decoding them, with their classes and exit codes, because removing them would change the public surface for no wire reason.
- **`ack` and `nack` change shape.** Adding a required third argument breaks callers. The package is still in early development, and the service refuses the old body anyway.

[0018](0018-mvp-client-scope.md) reserves changes to its own decisions for the maintainer. The rebuild and obedience to the specifications are what the maintainer asked for; the four choices above are the rebuild's own and have not been ruled on one by one.

### 3. Renewals are shielded from their first step

0018 section 8 starts the renewal task with `task_group.start` and shields it once `start` returns. That leaves a gap: a cancellation of the task group that lands after the task reports itself started, and before the shield is up, ends the renewals silently. The block still runs, and its lease lapses under it.

`hold_lease` instead calls `checkpoint_if_cancelled()`, so an entry that is already cancelled fails there with nothing sent, and then `task_group.start_soon` with a scope that is shielded from the beginning. The renewal task has no unshielded checkpoint left, and `start_soon` has none for the caller. This replaces items 1, 2, and 4 of the startup sequence in 0018 section 8 and the use of `start` in item 3. The clauses of `helper.allium` are unchanged; the code now keeps them.

### 4. End-to-end tests replace Pact

- What the service must honour is tested by running the library and the CLI against the real `pachinko` binary, started on a free loopback port. Each test starts its own service, because a pull takes the front pocket of the whole queue and would see another test's records. Without a binary these tests fail; they are never skipped.
- They cover every route, every refusal the service sends and the order of its checks, marks until the lease ends, `nothing_claimed`, `/` in a pocket key, a lapse, and `hold_lease` on a real lease. The README's examples run against the service too.
- `just install-service`, part of `just initialize`, builds the service with `cargo install --git` at the commit in `.service-commit` into the gitignored `.tools/`. `PACHINKO_BIN` names another binary instead. `just check` stays offline and includes these tests.
- In CI, the setup action installs the Rust release that the service's `rust-toolchain.toml` pins, and caches `.tools/` for each operating system by that release and the commit. Every leg of the matrix runs these tests.
- `pact-python`, the Pact fixtures, and `/pacts/` are removed.
- `respx2` stays for client-side behaviour and for replies the real service does not give on demand: transport failures, malformed replies, and the refusals it no longer sends. In 0009 and 0011, read "Pact" as "end-to-end tests against the real binary".
- 0020 leaves Pact tests out of snapshots; that item has no subject any more.

## Consequences

- Drift between the two repositories fails a test instead of waiting for someone to notice it.
- Running the full test suite needs a built `pachinko`, so contributors and CI need a Rust toolchain or a prebuilt binary. This is the cost 0008 avoided. A cold build took about 30 seconds in the container the rebuild was made in.
- With `PACHINKO_BIN` set, the suite tests against whichever binary it is given. Keeping that binary at the pinned commit is up to whoever builds it.
- Moving the pin means changing `.service-commit`, `wire.allium`, `docs/terminology.md`, and the Rust version in the setup action together. Renovate leaves all four alone.
- The end-to-end tests showed that a refusal can be lost: the service closes the connection on an upload it stops reading, so a body far over `--max-body-bytes` can end in `TransportError` instead of `BodyTooLargeError`. The client cannot tell the two apart. Nothing is stored either way.
- `alliumpy` does not check prose, field names, or enum literals (0019), so the comment amendments above rest on review and on the end-to-end tests.
- The errors are plain exceptions. Each copies and pickles as it stands, through one `__reduce__` on `PachinkoError`; the three per-class helpers that once did it are not carried over.
- Revisit the four unsent refusal codes if a later service version settles that they will not return.
