# 02: Draft the client's Allium spec

**What to build:** `docs/specs/` describes every MVP library and CLI surface before any of them is implemented. Decision 0015 says specs come first, and the route slices that follow confirm or amend their part of this spec rather than writing it from nothing. The spec covers:

- the library: the client's lifecycle, one action per route with its outcomes and refusals, the result types and the error model that decision 0018 chose;
- the refusal mapping: each wire code and status to its library error or outcome, and each unknown code, outcome or status to its fail-closed error;
- the CLI: one command per route, its input and output, and its exit code for each outcome class;
- the held-lease helper's guarantees: renew cadence, what a failed renew does, a shielded and bounded release on exit, and its structured-concurrency guarantees.

**Constraints:**

- Spec and documentation only. No source, test or tooling change, except a test change that the spec gate needs to keep its strength.
- Do not copy the service's spec (`docs/specs/pachinko.allium` upstream) into this repository. Bootstrap ticket 06 forbade it.
- Do not add empty `external entity` stubs. Decision 0015 records that they fail the gate.
- Do not depend on or copy from biscuit-games-tooling.
- Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 01 (Refine and record the MVP scope), which must be signed off

**Status:** ready-for-agent

## How the spec names service concepts

- [x] Prove whether `alliumpy` 3.6.1.post1 resolves a cross-file `use` or import, and do not assume it does.
  - Build a throwaway pair of `.allium` files under `ai_tmp/`, one importing an entity from the other, and run `alliumpy gate --fail-on warning` on them.
  - Record the command and its output in the hand-back.
- [x] Decide how the client spec names the service's concepts (pocket, record, rank, lease, batch, mark, and the outcomes and refusals). The options depend on the proof:
  - with a working import, a minimal local spec of what the client sees on the wire, imported by `client.allium`;
  - without one, plain client-side entities named after the terminology page.

  Record the choice and the proof in a new decision record that follows `docs/decisions/README.md`. Mark 0015 superseded only if the new record changes what 0015 decided.
  - `tests/test_specs.py` (about line 248) requires exactly one decision record whose file name matches `*-allium*.md`. Keep `allium` out of the new record's file name. Otherwise, update that test so that it stays exactly as strict.

## The spec

- [x] `VersionOnlyLibrarySurface` is replaced by the library surface decision 0018 lists.
  - Each public operation, result and error in 0018's list is modelled in the spec, and the spec models no library operation that 0018 does not list. The hand-back has a table that maps each 0018 name to its spec element.
  - Keep the guarantee that importing the library never loads the CLI's runtime dependencies (decision 0007). It may move to a guarantee of its own.
- [x] Every route has its outcomes and its refusals. For the lease routes, the refusals are in the order `http-api.md` gives them ("Routes", the paragraph on the order of checks): lease id shape, `lease_not_active`, `lease_not_yours`, then for ack and nack `record_not_held` and `mark_conflict`.
- [x] The CLI surface has one command per route, with the exit codes decision 0018 chose. The existing version and help guarantees are kept unchanged.
- [x] The helper's guarantees are stated so that ticket 09 can test each one: cancellation, an exception in the body, a failed renew, the lease ending under the helper, and the bound on release.
- [x] Spec-first amendment rule: add a short rule to the new record. A slice that diverges from the spec amends the spec first on its own branch, and says so in its hand-back. Each slice ticket repeats this rule.
- [x] Ticket 03 lands after this one, so for a while `main`'s spec states surfaces that are not implemented yet. A comment near the top of each spec file says which surfaces are specified ahead of implementation, and ticket 10 removes that note.
  - `tests/test_specs.py` (about line 238) requires `client.allium` to start with `-- allium: 3`. Put the note after that line.
  - Confirm that no gate couples the spec to the code today. At the time of writing, `rg VersionOnlyLibrarySurface` finds only `docs/specs/client.allium`.
  - If a gate does couple them, keep it passing without weakening it.
- [x] `tests/test_specs.py`'s `test_prek_spec_gate_hook_fires_on_allium_commit` copies `docs/specs/` and replaces only `client.allium` with a standalone valid spec. If the spec has more than one file, or `client.allium` imports another, that commit fails the gate. Update the test so that it still proves the hook fails a broken spec and passes a valid one, with the same strength.
- [x] If the spec is split across files, give each its own surface and keep shared entities in one file. Several later slices edit the spec in parallel, and this keeps their conflicts small.

## Done

- [ ] `just spec-gate` and `just check` pass
- [ ] Commit the draft spec and the new decision record with the import proof. Before asking for sign-off, run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding.
- [ ] Before hand-back, rebase onto the current `main` and re-run `just check`. Then run the `handback` review and fix or rebut each finding.
- [ ] The hand-back has:
  - the review table;
  - the cross-file import proof;
  - a surface-by-surface list that maps each spec item to the ticket that implements it (03–09).
- [ ] The maintainer has signed off the spec. Until then the status is `awaiting sign-off`, and ticket 03 does not start.
- [ ] Fail-then-pass evidence: show the spec gate failing on a deliberate error in the new spec, such as an unreferenced entity, and then passing.

## Hand-back (draft)

### Deliverables

- **Specifications (`docs/specs/`):**
  - [`docs/specs/wire.allium`](../../../docs/specs/wire.allium) — minimal local wire specification (shared `PayloadBytes`, `LeaseId`, `PayloadCodec`, `WireCodecs`, 11-row `WireRefusalCode` / `RefusalError` with invariants, `PachinkoError` direct variants including `ProtocolError`, modelling-only `ForeignException` and `ExceptionCause`, `Service` actor).
  - [`docs/specs/client.allium`](../../../docs/specs/client.allium) — root specification preserving `PackageRelease`, `CliInvocation`, `VersionBannerOutput`, `HelpContent`, `UnknownCommandErrorContent`, `ColourOptOut`, and their four rules verbatim; replacing `VersionOnlyLibrarySurface` with `LibraryImportIsolation` (decision 0007), `ExactPublicLibrarySurface`, and `StructuredConcurrencyOnAnyio`; adding `PachinkoClient` lifecycle (`ClientTimeout`, `default_timeout`, `new -> open -> closed`, supplied transport closing), shared `WireRefusalMappingSurface` (uniform refusal decoder, protocol, transport, invalid-URL, and foreign-exception mapping once for all routes), `CliRootOptions`, `CliCommand`, `CliExitClass`, `CliRouteInvocation` (22 exit-code invariants plus 7 route-specific invariants), and `CliRuntimeSurface`.
  - [`docs/specs/probes.allium`](../../../docs/specs/probes.allium) — `GET /healthz` and `GET /readyz` (`HealthStatus`, `ReadinessStatus`, library and CLI surfaces).
  - [`docs/specs/publish.allium`](../../../docs/specs/publish.allium) — single and batch publish (`PublishOutcome`, `PublishRecord`, `BatchPublishOutcome`, `BatchPublishResult`, library and CLI surfaces).
  - [`docs/specs/lease.allium`](../../../docs/specs/lease.allium) — pull and lease read (`PullResult`, `Batch`, `NoPocket`, `PulledRecord`, `Lease`, `HeldRecord`, `Mark`, library and CLI surfaces).
  - [`docs/specs/settle.allium`](../../../docs/specs/settle.allium) — ack and nack (`MarkResult`, post-T51 `expires_at`, 5-step lease refusal check order, library and CLI surfaces).
  - [`docs/specs/renew_release.allium`](../../../docs/specs/renew_release.allium) — renew and release (`RenewResult`, `PocketFate`, `ReleaseResult`, post-T51 `lease_id` check, 3-step lease refusal check order, library and CLI surfaces).
  - [`docs/specs/helper.allium`](../../../docs/specs/helper.allium) — held-lease helper (`LeaseHoldPolicy`, `default_lease_hold_policy`, `HeldLease` exposing strictly its 4 read-only properties, `LeaseLostError`, `LeaseReleaseError` with typed exception `cause` and `from cause` chaining, all 8 exit-precedence rows, startup cancellation, retryable vs. fatal split with per-attempt bound, skipped release on `lease_not_active`/`lease_not_yours`, shielded bounded exit release, no task outliving block, siblings undisturbed, caller-owned lost-batch recovery; library only).
- **Decision record:** [`docs/decisions/0019-client-spec-layout-and-wire-imports.md`](../../../docs/decisions/0019-client-spec-layout-and-wire-imports.md) (no `"allium"` in filename; indexed in [`docs/decisions/README.md`](../../../docs/decisions/README.md); decision 0015 untouched).
- **Test update (only non-docs change):** [`tests/test_specs.py`](../../../tests/test_specs.py) (`test_prek_spec_gate_hook_fires_on_allium_commit` appends `WARNING_SPEC`'s `Placeholder` warning to `client.allium` without breaking sibling imports and asserts `"Placeholder"` and `"allium.entity.unused"`, then restores `client.allium` with a valid edit so `spec-gate` passes over the entire multi-file `docs/specs/` tree). Confirmed via `rg VersionOnlyLibrarySurface` before editing that no code or gate coupled to `VersionOnlyLibrarySurface` outside `docs/specs/client.allium`.

### Cross-file import proof (`alliumpy 3.6.1.post1`)

Run by the ticket 02 manager from the worktree root using `.venv/bin/alliumpy` (`alliumpy 3.6.1.post1`) on throwaway pairs where `client.allium` declares `use "./wire.allium" as wire` and references `wire/Batch` (`ai_tmp/probe/a`) or `wire/Nonexistent` (`ai_tmp/probe/b`):

- **Both files in the check set (`alliumpy gate --fail-on warning ai_tmp/probe/a`, exit `0`):**

```text
alliumpy gate: 2 files, 0 errors, 0 warnings, 0 info, 0 findings, 0 unreadable: passed
```

- **Unknown imported name `wire/Nonexistent` (`alliumpy gate --fail-on warning ai_tmp/probe/b`, 2 warnings, exit `1`):**

```text
warning: Reference 'wire/Nonexistent' names 'Nonexistent', which imported module 'wire' does not define. [allium.reference.unknownName]
```

- **`client.allium` checked alone (`alliumpy gate --fail-on warning ai_tmp/probe/a/client.allium`, exit `1`):**

```text
warning: Use path "./wire.allium" does not resolve to a file in the current check set. [allium.use.unresolvedPath]
```

- **Observed checker limitation:** Unknown fields in `exposes` or `.created(...)` and misspelled enum literals pass silently both within one file and across files, so all fields and literals were cross-checked against [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md).

### Decision 0018 name-to-spec mapping

#### Public library exports (`pachinko_client.__all__`, decision 0018 Section 7)

| Decision 0018 public name | Spec file | Spec element | Ticket |
| --- | --- | --- | --- |
| `__version__` | `docs/specs/client.allium` | `PackageRelease.version` (exposed on `LibrarySurface`) | existing |
| `PachinkoClient` | `docs/specs/client.allium` | `entity PachinkoClient`, `ClientLifecycleSurface` | 03 |
| `ClientTimeout` | `docs/specs/client.allium` | `value ClientTimeout` (`connect`, `read`, `write`, `pool`) | 03 |
| `DEFAULT_TIMEOUT` | `docs/specs/client.allium` | `default ClientTimeout default_timeout` | 03 |
| `LeaseId` | `docs/specs/wire.allium` | `value LeaseId` (`value`) | 03 |
| `encode_payload` | `docs/specs/wire.allium` | `contract PayloadCodec.encode_payload` (fulfilled by `client/LibrarySurface`) | 03 |
| `decode_payload` | `docs/specs/wire.allium` | `contract PayloadCodec.decode_payload` (fulfilled by `client/LibrarySurface`) | 03 |
| `HealthStatus` | `docs/specs/probes.allium` | `entity HealthStatus` (`ok`) | 03 |
| `ReadinessStatus` | `docs/specs/probes.allium` | `entity ReadinessStatus` (`ready`, `message`) | 03 |
| `PachinkoError` | `docs/specs/wire.allium` | `entity PachinkoError` (`detail`, `kind`) | 03 |
| `ClientClosedError` | `docs/specs/wire.allium` | `variant ClientClosedError : PachinkoError` | 03 |
| `InvalidArgumentError` | `docs/specs/wire.allium` | `variant InvalidArgumentError : PachinkoError` | 03 |
| `TransportError` | `docs/specs/wire.allium` | `variant TransportError : PachinkoError` | 03 |
| `TransportTimeoutError` | `docs/specs/wire.allium` | `variant TransportTimeoutError : PachinkoError` | 03 |
| `ProtocolError` | `docs/specs/wire.allium` | `variant ProtocolError : PachinkoError` (`status_code`, `detail`, `body_excerpt`) | 03 |
| `RefusalError` | `docs/specs/wire.allium` | `entity RefusalError` (`code`, `status_code`, `message`, `kind`, 11 status invariants) | 03 |
| `BadRequestError` | `docs/specs/wire.allium` | `variant BadRequestError : RefusalError` (`400 bad_request`) | 03 |
| `EqualRankError` | `docs/specs/wire.allium` | `variant EqualRankError : RefusalError` (`409 equal_rank`) | 03 |
| `LeaseNotActiveError` | `docs/specs/wire.allium` | `variant LeaseNotActiveError : RefusalError` (`409 lease_not_active`) | 03 |
| `LeaseNotYoursError` | `docs/specs/wire.allium` | `variant LeaseNotYoursError : RefusalError` (`403 lease_not_yours`) | 03 |
| `RecordNotHeldError` | `docs/specs/wire.allium` | `variant RecordNotHeldError : RefusalError` (`404 record_not_held`) | 03 |
| `MarkConflictError` | `docs/specs/wire.allium` | `variant MarkConflictError : RefusalError` (`409 mark_conflict`) | 03 |
| `TooManyRowsError` | `docs/specs/wire.allium` | `variant TooManyRowsError : RefusalError` (`413 too_many_rows`) | 03 |
| `PayloadTooLargeError` | `docs/specs/wire.allium` | `variant PayloadTooLargeError : RefusalError` (`413 payload_too_large`) | 03 |
| `BodyTooLargeError` | `docs/specs/wire.allium` | `variant BodyTooLargeError : RefusalError` (`413 body_too_large`) | 03 |
| `NotReadyError` | `docs/specs/wire.allium` | `variant NotReadyError : RefusalError` (`503 not_ready`) | 03 |
| `RequestTimeoutError` | `docs/specs/wire.allium` | `variant RequestTimeoutError : RefusalError` (`408 request_timeout`) | 03 |
| `PullTimeoutError` | `docs/specs/wire.allium` | `variant PullTimeoutError : RefusalError` (`408 request_timeout`, `consumer_id`) | 03 |
| `PublishOutcome` | `docs/specs/publish.allium` | `enum PublishOutcome` (`created`, `new_key`, `superseded`, `stale`) | 04 |
| `PulledRecord` | `docs/specs/lease.allium` | `value PulledRecord` (`record_key`, `rank`, `payload`) | 05 |
| `Batch` | `docs/specs/lease.allium` | `entity Batch` (`lease_id`, `pocket_key`, `expires_at`, `records`) | 05 |
| `NoPocket` | `docs/specs/lease.allium` | `value NoPocket` (no fields) | 05 |
| `PullResult` | `docs/specs/lease.allium` | `entity PullResult` (`has_batch \| has_no_pocket`) | 05 |
| `Mark` | `docs/specs/lease.allium` | `enum Mark` (`unsettled`, `acked`, `nacked`) | 05 |
| `HeldRecord` | `docs/specs/lease.allium` | `value HeldRecord` (`record_key`, `rank`, `payload`, `mark`) | 05 |
| `Lease` | `docs/specs/lease.allium` | `entity Lease` (`lease_id`, `pocket_key`, `expires_at`, `records`) | 05 |
| `MarkResult` | `docs/specs/settle.allium` | `entity MarkResult` (`expires_at`) | 06 |
| `RenewResult` | `docs/specs/renew_release.allium` | `entity RenewResult` (`expires_at`) | 07 |
| `PocketFate` | `docs/specs/renew_release.allium` | `enum PocketFate` (`queued`, `idle`) | 07 |
| `ReleaseResult` | `docs/specs/renew_release.allium` | `entity ReleaseResult` (`pocket`, `lease_id`) | 07 |
| `PublishRecord` | `docs/specs/publish.allium` | `value PublishRecord` (`pocket_key`, `record_key`, `rank`, `payload`) | 08 |
| `BatchPublishOutcome` | `docs/specs/publish.allium` | `enum BatchPublishOutcome` (`created`, `new_key`, `superseded`, `stale`, `equal_rank`) | 08 |
| `BatchPublishResult` | `docs/specs/publish.allium` | `entity BatchPublishResult` (`outcomes`) | 08 |
| `LeaseHoldPolicy` | `docs/specs/helper.allium` | `value LeaseHoldPolicy` (`renew_interval`, `renew_attempt_timeout`, `renew_retry_delays`, `release_timeout`, `sleep`) | 09 |
| `DEFAULT_LEASE_HOLD_POLICY` | `docs/specs/helper.allium` | `default LeaseHoldPolicy default_lease_hold_policy` | 09 |
| `HeldLease` | `docs/specs/helper.allium` | `entity HeldLease` (`lease_id`, `consumer_id`, `expires_at`, `release_result`) | 09 |
| `LeaseLostError` | `docs/specs/helper.allium` | `entity LeaseLostError` (`lease_id`, `consumer_id`, `cause`) | 09 |
| `LeaseReleaseError` | `docs/specs/helper.allium` | `entity LeaseReleaseError` (`lease_id`, `consumer_id`, `cause`, `timed_out`) | 09 |

#### `PachinkoClient` methods, CLI commands, and exit codes (decision 0018 Sections 6–9)

| Decision 0018 operation / CLI item | Spec file | Spec element | Ticket |
| --- | --- | --- | --- |
| `PachinkoClient.__init__` / `base_url` / `__aenter__` / `__aexit__` | `docs/specs/client.allium` | `ClientLifecycleSurface` (`ConstructClient`, `ConstructClientWithDefaults`, `CloseSuppliedHttpClient`, `EnterClient`, `ExitClient`) | 03 |
| `PachinkoClient.healthz()` | `docs/specs/probes.allium` | `ProbeLibrarySurface` (`CallHealthz`), `HealthzWireSurface` | 03 |
| `PachinkoClient.readyz()` | `docs/specs/probes.allium` | `ProbeLibrarySurface` (`CallReadyz`), `ReadyzWireSurface` | 03 |
| `PachinkoClient.publish(...)` | `docs/specs/publish.allium` | `PublishLibrarySurface` (`CallPublish`), `PublishWireSurface` | 04 |
| `PachinkoClient.publish_batch(...)` | `docs/specs/publish.allium` | `PublishLibrarySurface` (`CallPublishBatch`), `BatchPublishWireSurface` | 08 |
| `PachinkoClient.pull(...)` | `docs/specs/lease.allium` | `LeaseLibrarySurface` (`CallPull`), `PullWireSurface` | 05 |
| `PachinkoClient.get_lease(...)` | `docs/specs/lease.allium` | `LeaseLibrarySurface` (`CallGetLease`), `LeaseReadWireSurface` | 05 |
| `PachinkoClient.ack(...)` | `docs/specs/settle.allium` | `SettleLibrarySurface` (`CallAck`), `AckWireSurface` | 06 |
| `PachinkoClient.nack(...)` | `docs/specs/settle.allium` | `SettleLibrarySurface` (`CallNack`), `NackWireSurface` | 06 |
| `PachinkoClient.renew(...)` | `docs/specs/renew_release.allium` | `RenewReleaseLibrarySurface` (`CallRenew`), `RenewWireSurface` | 07 |
| `PachinkoClient.release(...)` | `docs/specs/renew_release.allium` | `RenewReleaseLibrarySurface` (`CallRelease`), `ReleaseWireSurface` | 07 |
| `PachinkoClient.hold_lease(...)` | `docs/specs/helper.allium` | `HeldLeaseLibrarySurface` (`EnterHoldLease`, `EnterHoldLeaseWithDefaults`), `HeldLeaseServiceSurface` | 09 |
| CLI `--version`, `version`, `--help`, bare invocation, unknown command | `docs/specs/client.allium` | `CliSurface`, `CliInvocation` (existing guarantees and rules preserved verbatim) | existing |
| CLI root options (`--base-url`/`PACHINKO_BASE_URL`, `--timeout`, `--trust-env`/`--no-trust-env`) and 22 exit-code rows (`0`, `1`, `2`, `3`–`6`, `10`–`12`, `20`–`31`) | `docs/specs/client.allium` | `CliRootOptions`, `CliCommand`, `CliExitClass`, `CliRouteInvocation`, `CliRuntimeSurface` | 03 (extended by 04–08) |
| CLI `healthz`, `readyz` | `docs/specs/probes.allium` | `ProbeCliSurface` (`RunCliHealthzOk`, `RunCliReadyzReady`, `RunCliReadyzNotReady`) | 03 |
| CLI `publish`, `publish-batch` | `docs/specs/publish.allium` | `PublishCliSurface` (`RunCliPublishOk`, `RunCliPublishBatchAllApplied`, `RunCliPublishBatchWithEqualRank`) | 04 (`publish`), 08 (`publish-batch`) |
| CLI `pull`, `lease` | `docs/specs/lease.allium` | `LeaseCliSurface` (`RunCliPullBatch`, `RunCliPullNoPocket`, `RunCliLeasePresent`, `RunCliLeaseNone`) | 05 |
| CLI `ack`, `nack` | `docs/specs/settle.allium` | `SettleCliSurface` (`RunCliAckOk`, `RunCliNackOk`) | 06 |
| CLI `renew`, `release` | `docs/specs/renew_release.allium` | `RenewReleaseCliSurface` (`RunCliRenewOk`, `RunCliReleaseOk`) | 07 |

### Surface-by-surface mapping to implementing tickets (03–09)

| Spec file | Surface / module | Implementing ticket(s) |
| --- | --- | --- |
| `docs/specs/wire.allium` | Shared wire codecs (`PayloadCodec`, `WireCodecs`), `LeaseId`, `WireRefusalCode`, `RefusalError`, `PachinkoError`, modelling-only `ForeignException` / `ExceptionCause` | **03** (consumed by 03–09) |
| `docs/specs/client.allium` | `LibrarySurface` (version + `LibraryImportIsolation` existing; `PayloadCodec`/`WireCodecs` + exact `__all__` in 03–09) | existing, **03**–**09** |
| `docs/specs/client.allium` | `ClientLifecycleSurface` (`PachinkoClient`, `ClientTimeout`, `default_timeout`) | **03** |
| `docs/specs/client.allium` | `WireRefusalMappingSurface` (shared 11-row refusal decoder, `PullTimeoutError`, `ProtocolError`, `TransportError`, `TransportTimeoutError`, `InvalidArgumentError` on `InvalidURL`, foreign-exception propagation) | **03** |
| `docs/specs/client.allium` | `CliSurface` (version/help/usage existing; route help and single `anyio.run` helper in 03, route commands in 03–08) | existing, **03**–**08** |
| `docs/specs/client.allium` | `CliRuntimeSurface` (shared root options, `ERROR_EXIT_CODES`, JSON streams) | **03** (data-result rows added in **05**, **08**) |
| `docs/specs/probes.allium` | `ProbeLibrarySurface`, `HealthzWireSurface`, `ReadyzWireSurface`, `ProbeCliSurface` | **03** |
| `docs/specs/publish.allium` | `PublishLibrarySurface` (`CallPublish`), `PublishWireSurface`, `PublishCliSurface` (`RunCliPublishOk`) | **04** |
| `docs/specs/publish.allium` | `PublishLibrarySurface` (`CallPublishBatch`), `BatchPublishWireSurface`, `PublishCliSurface` (`RunCliPublishBatchAllApplied`, `RunCliPublishBatchWithEqualRank`) | **08** |
| `docs/specs/lease.allium` | `LeaseLibrarySurface`, `PullWireSurface`, `LeaseReadWireSurface`, `LeaseCliSurface` | **05** |
| `docs/specs/settle.allium` | `SettleLibrarySurface`, `AckWireSurface`, `NackWireSurface`, `SettleCliSurface` | **06** |
| `docs/specs/renew_release.allium` | `RenewReleaseLibrarySurface`, `RenewWireSurface`, `ReleaseWireSurface`, `RenewReleaseCliSurface` | **07** |
| `docs/specs/helper.allium` | `HeldLeaseLibrarySurface`, `HeldLeaseServiceSurface` | **09** |
| All 8 spec files | Removal of ahead-of-implementation notes | **10** |

### Wire facts relied on

All wire facts come from `BiscuitBin/pachinko` branch `quint-spec` at commit `2df967e4149c31a71b515d55093835d84905494e` (per [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md), superseding `.scratch/mvp-client/README.md`'s earlier `6778e9b` pin where T51 had not yet landed):

- **Routes, methods, paths, request/response JSON shapes, `lease_id` 36-char lower-case UUID shape and check order, T54 unknown-field refusal, post-T51 `ack`/`nack` `{"expires_at": <ms>}` and `release` `{"pocket": ..., "lease_id": ...}`, lost-batch recovery:** `docs/reference/http-api.md`, "Routes".
- **Batch publish independent row order, per-row `equal_rank`, 5-step whole-batch refusal order, `records[n]` vs. `row N` error messages:** `docs/reference/http-api.md`, "Batch publish".
- **Health and readiness probe replies (`200 ok`, `204` serving, `503 not_ready` `starting`/`stopping`) and exemption from request timeout:** `docs/reference/http-api.md`, "`GET /readyz`".
- **Request timeout (`408 request_timeout` on every route except `/healthz` and `/readyz`, command-not-withdrawn semantics, publish retry safety):** `docs/reference/http-api.md`, "Request timeout".
- **Shutdown (`503 not_ready` once owner stops, `--shutdown-grace-ms`):** `docs/reference/http-api.md`, "Shutdown".
- **11-row `(code, status)` refusal map and `{"error", "message"}` shape:** `docs/reference/http-api.md`, "Errors".
- **Unexposed superseded records / dead letters and capacity non-refusal:** `docs/reference/http-api.md`, "Not exposed".
- **Facts outside `http-api.md` (recorded as risks):**
  - Service `expires_at` clock semantics (anchored monotonic clock, falls behind wall clock across host suspend, not comparable with local wall clock): upstream `docs/decisions/0026-clock-model.md`, "Open point 7: the source".
  - Router URL-length cap (`414 URI Too Long` over 65,534 encoded bytes) and path-segment `%2F` decoding: upstream `tickets/T60-record-names-and-put-route.md`, "Context" and "What exists today" (unlanded T60 rules are not enforced at pin `2df967e`).

### Review table

#### Design review (`design` moment, reviewed at `ed38039`)

| ID | Reviewer | Moment | Finding | Disposition |
| --- | --- | --- | --- | --- |
| A1 | Astra | design | `LeaseLostError.cause` and `LeaseReleaseError.cause` were typed as `String` (`refusal.message`), losing typed causes (`LeaseNotActiveError`, `LeaseNotYoursError`) and unexpected foreign `Exception` causes (F2) | Fixed in `b77e19b` (added modelling-only `wire/ForeignException` and `wire/ExceptionCause`, typed `LeaseLostError.cause` and `LeaseReleaseError.cause` with `wire/ExceptionCause`, and added `@guarantee TypedCauseAndChaining` specifying `isinstance` inspection and `from cause` chaining) |
| A2 | Astra | design | In `lease.allium`, `let batch` and `let no_pocket` shadowed enum literals and fields of the same names so `result_kind` could resolve to an entity (F3) | Fixed in `b77e19b` (renamed `PullResult.result_kind` literals to `has_batch \| has_no_pocket` and renamed all `let` bindings across all 8 spec files so none shadows any enum literal or field name) |
| A3 | Astra | design | Nothing ever set `PachinkoClient.supplied_client_closed` to `true`, leaving closed-supplied-transport rules dead (F4) | Fixed in `b77e19b` (`ConstructClient` takes `supplied_client_closed` for supplied clients with `OwnedClientNotExternallyClosed` invariant, and `CloseSuppliedHttpClient` models closing later) |
| A4 | Astra | design | Per-route refusal rules admitted only documented codes and `readyz` lacked a `refused` state, conflicting with the uniform 11-row decoder (F1) | Fixed in `b77e19b` (every route's refusal rule admits any decoded refusal while enforcing `pull` `request_timeout -> PullTimeoutError`, non-`pull` `!= PullTimeoutError`, and `readyz` `not_ready` as data plus `refused` for other codes; documented codes and check order kept in guarantees) |
| A5 | Astra | design | Whether exit release / attempt bounds hold if a custom `policy.sleep` or caller-supplied transport shields itself from cancellation | Rebutted by maintainer ruling (2026-12-12): keep the exit bound unconditional as decision 0018 states; an injected `policy.sleep` or caller-supplied transport that shields itself from cancellation is caller misuse |
| A6 | Astra | design | `HeldLeaseLibrarySurface` exposed `held.hold_state` as a fifth property where decision 0018 allows strictly four (F7) | Fixed in `b77e19b` (removed `held.hold_state` from `HeldLeaseLibrarySurface.exposes` and marked non-public `HeldLease` fields as internal modelling fields) |
| N1 | Neon | design | `supplied_client_closed` was never set to `true`, making closed-supplied-transport rules unreachable (F4) | Fixed in `b77e19b` together with A3 |
| N2 | Neon | design | Route refusal rules restricted codes to documented subsets instead of matching the uniform 11-row refusal decoder (F1) | Fixed in `b77e19b` together with A4 |
| N3 | Neon | design | `readyz` lacked a `refused` state for non-`not_ready` refusals and non-`pull` routes did not reject `PullTimeoutError` (F1) | Fixed in `b77e19b` together with A4 |
| N4 | Neon | design | `EmitCliErrorExit` accepted any `exit_code` with any `exit_class` and did not enforce `pull_timeout` only on `pull`, `request_timeout` not on `pull`, and `not_ready` not on `readyz` (F6) | Fixed in `b77e19b` (removed free `exit_code`, split into deterministic rules per `exit_class`, and added route-specific invariants on `CliRouteInvocation` and preconditions on `EmitCliNotReady`, `EmitCliRequestTimeout`, `EmitCliPullTimeout`) |
| N5 | Neon | design | `LeaseLostError.cause` and `LeaseReleaseError.cause` used `String`/`refusal.message` rather than preserving the original typed exception and chaining (F2) | Fixed in `b77e19b` together with A1 |
| N6 | Neon | design | `NoPocket` carried a synthetic field instead of having no fields, and `ProtocolError.reason` was not marked modelling-only (F8) | Fixed in `b77e19b` (changed to `value NoPocket {}` with `default NoPocket empty_no_pocket = {}`, marked `ProtocolError.reason` modelling-only in `wire.allium`, and listed `ProtocolError` public attributes as `status_code`, `detail`, `body_excerpt` in hand-back) |
| N7 | Neon | design | Missing signed 64-bit rank guard on `CallPublish`, missing non-negative `initial_expires_at` guard and `HeldLease.expires_at` invariant, and owned `PachinkoClient` with omitted `trust_env` did not default to `false` (F9) | Fixed in `b77e19b` (added signed 64-bit rank preconditions and invariants in `publish.allium`, non-negative `initial_expires_at`/`HeldLease.expires_at` and `ValidHoldPolicy` in `helper.allium`, and `trust_env ?? false` plus `OwnedClientHasBooleanTrustEnv` and `ValidClientTimeout` in `client.allium`) |
| N8 | Neon | design | Decision 0019 attributed the import proof to the maintainer instead of the ticket 02 manager and omitted the literal probe commands (F10) | Fixed in `b77e19b` (attributed proof to the ticket 02 manager and recorded the three literal `alliumpy gate --fail-on warning ...` commands run from the worktree root with `.venv/bin/alliumpy`) |
| M1 | Manager | design | Per-route refusal rules restricted to documented codes and `readyz` lacked `refused` state (F1) | Fixed in `b77e19b` together with A4, N2, and N3 |
| M2 | Manager | design | `HeldLeaseLibrarySurface` exposed `held.hold_state` beyond decision 0018's four properties (F7) | Fixed in `b77e19b` together with A6 |
| M3 | Manager | design | Decision 0019 attributed import proof to maintainer and omitted literal commands (F10) | Fixed in `b77e19b` together with N8 |
| M4 | Manager | design | `Fail<Route>Call` admitted only transport/protocol errors, omitting `ClientClosedError`, `InvalidArgumentError` (`httpx2.InvalidURL`), and unexpected foreign exceptions (F5) | Fixed in `b77e19b` (added `MapInvalidUrlError` and `PropagateForeignException` to `client.allium` and updated `Fail<Route>Call` across all route files to admit `ClientClosedError`, `InvalidArgumentError`, `TransportError`, `TransportTimeoutError`, `ProtocolError`, and `ForeignException`) |
| M5 | Manager | design | `NoPocket` had a synthetic field and `ProtocolError.reason` was listed among public attributes (F8) | Fixed in `b77e19b` together with N6 |

#### Hand-back review (`handback` moment)

MANAGER TO RUN

### Fail-then-pass evidence

MANAGER TO RUN

### Gate verification

- Sandbox check (`uv run alliumpy gate --fail-on warning --fail-on-findings -- docs/specs`): passed on all 8 files (`8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`).
- Full `just spec-gate` and `just check`: MANAGER TO RUN
