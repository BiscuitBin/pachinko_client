# 0019: Client specification layout, wire imports, and amendment rule

## Status

Accepted

## Context

[Decision 0015](0015-allium-specs-and-spec-gate.md) established `docs/specs/` and the offline `alliumpy` (`3.6.1.post1`) spec gate when `docs/specs/client.allium` held only the skeleton version and help surfaces. [Decision 0018](0018-mvp-client-scope.md) fixed the MVP library surface, error model, held-lease helper, CLI commands, exit codes, and authoritative upstream wire pin (`BiscuitBin/pachinko`, branch `quint-spec`, commit `2df967e4149c31a71b515d55093835d84905494e`, where upstream `docs/reference/http-api.md` owns the wire).

Ticket 02 drafts the full MVP behavioural specification before implementation tickets 03–09 start. Three questions had to be settled before writing the multi-file specification:

1. Whether `alliumpy 3.6.1.post1` resolves cross-file `use` imports and fails on broken references and missing imports.
2. How the client specification names service concepts seen on the wire without copying upstream `docs/specs/pachinko.allium` or adding empty `external entity` stubs (which fail `--fail-on warning` per [decision 0015](0015-allium-specs-and-spec-gate.md)).
3. How the specification is split across files so parallel tickets (04 with 05; 06, 07, and 08 with each other; 09 with 06 and 08) do not collide, and how later slices amend the specification when implementation discovers a necessary change.

## Decision

### 1. Cross-file import proof (`alliumpy 3.6.1.post1`)

The ticket 02 manager verified cross-file `use` resolution with `.venv/bin/alliumpy` (`alliumpy 3.6.1.post1`) from the worktree root against throwaway pairs (`wire.allium` defining `Batch`, and `client.allium` declaring `use "./wire.allium" as wire` and referencing `wire/Batch` in `ai_tmp/probe/a`, or `wire/Nonexistent` in `ai_tmp/probe/b`):

- **Both files in the check set (`alliumpy gate --fail-on warning ai_tmp/probe/a`):**

  ```text
  alliumpy gate: 2 files, 0 errors, 0 warnings, 0 info, 0 findings, 0 unreadable: passed
  ```

  Exit status: `0`.

- **Unknown imported name `wire/Nonexistent` (`alliumpy gate --fail-on warning ai_tmp/probe/b`):**

  ```text
  warning: Reference 'wire/Nonexistent' names 'Nonexistent', which imported module 'wire' does not define. [allium.reference.unknownName]
  ```

  Total: `2 warnings`, exit status: `1`.

- **Importing file checked alone (`alliumpy gate --fail-on warning ai_tmp/probe/a/client.allium`):**

  ```text
  warning: Use path "./wire.allium" does not resolve to a file in the current check set. [allium.use.unresolvedPath]
  ```

  Exit status: `1`.

- **Checker limitation:** `alliumpy 3.6.1.post1` resolves top-level names across and within files, but unknown fields in `exposes` or `.created(...)`, misspelled enum literals, and free-standing black-box function names or argument counts pass silently both in one file and across files. Authors and reviewers must verify every field name, enum literal, and function call by eye against [decision 0018](0018-mvp-client-scope.md) and [docs/terminology.md](../terminology.md).

### 2. Naming service concepts via a minimal local wire specification

Because cross-file `use` imports resolve and fail cleanly on missing names and paths, the client specification adopts a **minimal local wire specification**, [`docs/specs/wire.allium`](../specs/wire.allium), imported via `use "./wire.allium" as wire` by `client.allium` and every route and helper file:

- **HTTP/JSON wire concepts** come from upstream `docs/reference/http-api.md` at `2df967e4149c31a71b515d55093835d84905494e`: shared payload bytes (`PayloadBytes`), `LeaseId`, the public payload codec (`PayloadCodec`) and internal shared wire codecs (`WireCodecs`), the exhaustive 11-code refusal map (`WireRefusalCode`, `RefusalError` with all 11 `(code, status_code)` and 12 `kind -> code` invariants and 12 refusal variants), and the remote `Service` actor.
- **Shared client-side error and local Python modelling types** come from [decision 0018](0018-mvp-client-scope.md): the root error hierarchy (`PachinkoError` and its direct variants including `ProtocolError`) and modelling-only `ForeignException` and `ExceptionCause` (for arbitrary non-`httpx2` Python exceptions and typed exception causes shared across routes and `hold_lease`).
- Upstream `docs/specs/pachinko.allium` is never copied, pasted, or paraphrased into this repository, and no empty `external entity` stubs are added.
- Every specification name follows [docs/terminology.md](../terminology.md) (including its "Words to avoid" table) and [decision 0018](0018-mvp-client-scope.md).

### 3. Multi-file specification layout

`docs/specs/` is organized into eight files with a strict acyclic import graph and every shared entity declared in one file only:

| File | Imports | Owns | Implementing ticket(s) |
| --- | --- | --- | --- |
| [`docs/specs/wire.allium`](../specs/wire.allium) | none | Shared HTTP/JSON wire concepts (`PayloadBytes`, `LeaseId`, public `PayloadCodec`, internal `WireCodecs`, 11-row refusal map, `Service` actor) and shared client-side error/modelling types from decision 0018 (`PachinkoError` / `RefusalError` hierarchy, modelling-only `ForeignException` and `ExceptionCause`) | 03 (consumed by 03–09) |
| [`docs/specs/client.allium`](../specs/client.allium) | `wire` | Root spec: preserved version/help/usage surfaces and rules, `LibraryImportIsolation`, public `PayloadCodec` (`LibrarySurface`), internal `WireCodecs` boundary (`InternalWireCodecSurface` facing `InternalLibrary`), `PachinkoClient` lifecycle (`ClientTimeout`, `DEFAULT_TIMEOUT`), shared transport/protocol/refusal mapping (`WireRefusalMappingSurface`), shared CLI root options and 22-row exit-code table (`CliRouteInvocation`) | 03 (shared seams) |
| [`docs/specs/probes.allium`](../specs/probes.allium) | `wire`, `client` | `GET /healthz` and `GET /readyz` (`HealthStatus`, `ReadinessStatus`, library and CLI surfaces) | 03 |
| [`docs/specs/publish.allium`](../specs/publish.allium) | `wire`, `client` | `PUT /pockets/{pocket_key}/records/{record_key}` and `POST /records` (`PublishOutcome`, `PublishRecord`, `BatchPublishOutcome`, `BatchPublishResult`, library and CLI surfaces) | 04 (single), 08 (batch; blocked by 04) |
| [`docs/specs/lease.allium`](../specs/lease.allium) | `wire`, `client` | `POST /consumers/{consumer_id}/pull` and `GET /consumers/{consumer_id}/lease` (`PullResult`, `Batch`, `NoPocket`, `PulledRecord`, `Lease`, `HeldRecord`, `Mark`, library and CLI surfaces) | 05 |
| [`docs/specs/settle.allium`](../specs/settle.allium) | `wire`, `client` | `POST /leases/{lease_id}/ack` and `POST /leases/{lease_id}/nack` (`MarkResult`, library and CLI surfaces) | 06 |
| [`docs/specs/renew_release.allium`](../specs/renew_release.allium) | `wire`, `client` | `POST /leases/{lease_id}/renew` and `POST /leases/{lease_id}/release` (`RenewResult`, `PocketFate`, `ReleaseResult`, library and CLI surfaces) | 07 |
| [`docs/specs/helper.allium`](../specs/helper.allium) | `wire`, `client`, `renew_release` | `PachinkoClient.hold_lease` (`LeaseHoldPolicy`, `DEFAULT_LEASE_HOLD_POLICY`, `HeldLease`, `LeaseLostError`, `LeaseReleaseError`, all eight exit-precedence rows, library only) | 09 (blocked by 07) |

This split isolates every pair of parallel slices (`04` with `05`; `06`, `07`, and `08` with each other; `09` with `06` and `08`) into distinct files, while keeping shared transport, protocol, and uniform refusal-decoding rules in `client.allium` once instead of repeating them per route.

Each file starts with `-- allium: 3` followed by an ahead-of-implementation note stating which surfaces are specified ahead of implementation and that ticket 10 removes the note once all slices land.

### 4. Spec-first amendment rule

When an implementation slice (tickets 03–09 or any later change) discovers that code or tests must diverge from `docs/specs/`, the slice amends the relevant `.allium` file(s) **first on its own branch** (keeping `just spec-gate` passing with zero warnings and zero findings) before changing implementation or tests, and records every spec amendment in its hand-back. If the divergence would alter a maintainer-signed decision in [decision 0018](0018-mvp-client-scope.md), the slice stops and escalates to the maintainer rather than silently amending 0018.

### 5. Relation to decision 0015

[Decision 0015](0015-allium-specs-and-spec-gate.md) is **not** edited or superseded. Its parenthetical note that `docs/specs/client.allium` captured only the existing version and help behaviour and contained no pachinko wire behaviour described the specification at the time 0015 was accepted; every other part of 0015 (specs decide observable behaviour, spec updates come first, exact-pinned `alliumpy==3.6.1.post1`, offline `spec-gate` policy threshold, and in-process pytest verification) stands unchanged.

## Consequences

- Parallel implementation tickets edit separate route/helper specification files when confirming or amending their slice, minimizing merge conflicts on `docs/specs/`.
- `just spec-gate` and `prek` always pass the full `docs/specs/` directory (`pass_filenames: false`), so cross-file `use` imports resolve cleanly and broken references or unreferenced definitions fail the gate.
- `tests/test_specs.py`'s `test_prek_spec_gate_hook_fires_on_allium_commit` injects a warning into `client.allium` without breaking sibling imports and then validates a clean edit over the full multi-file `docs/specs/` tree, keeping the hook control at full strength.
- Because `alliumpy 3.6.1.post1` does not validate field names inside `exposes` or `.created(...)`, enum literals, or free-standing black-box function names and argument counts, adversarial design and hand-back reviews must continue checking those against [decision 0018](0018-mvp-client-scope.md).
- Keeping `"allium"` out of this record's filename preserves `tests/test_specs.py`'s assertion that `docs/decisions/*-allium*.md` matches only [decision 0015](0015-allium-specs-and-spec-gate.md).
