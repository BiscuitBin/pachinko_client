# Architecture decisions

Short records of architectural and tooling choices that a future contributor might question.

## Format

Create a file named `NNNN-slug.md` using the next four-digit number. Never renumber existing accepted records; to change a decision, add a new record and mark the old one superseded with a link to its replacement.

Keep each record short and use this structure:

```markdown
# NNNN: Title

## Status

Accepted

## Context

Why this choice came up and what constraints apply.

## Decision

What we chose.

## Consequences

Trade-offs, costs, and what would prompt revisiting the choice.
```

Add each new record to the index below.

## Index

| Record | Decision |
| --- | --- |
| [0001](0001-copyright-headers.md) | Copyright and SPDX headers |
| [0002](0002-toolchain.md) | Toolchain: `uv`, `hatchling`, `just`, and `prek` |
| [0003](0003-python-floor.md) | Python 3.11 floor and 3.15 development default |
| [0004](0004-dependency-pinning-policy.md) | Dependency pinning policy |
| [0005](0005-no-biscuit-games-tooling.md) | Self-contained tooling without `biscuit-games-tooling` |
| [0006](0006-httpx2-over-httpx.md) | Use `httpx2` instead of `httpx` |
| [0007](0007-typer-out-of-library-import.md) | Keep Typer out of the library import |
| [0008](0008-pact-contract-testing.md) | Pact consumer contracts instead of a live server (superseded by [0021](0021-rebuild-server-wire-and-end-to-end-tests.md)) |
| [0009](0009-respx2-for-client-http-faking.md) | `respx2` for client-side HTTP transport faking |
| [0010](0010-coverage-and-wheel-smoke.md) | Coverage floor and offline wheel smoke test |
| [0011](0011-banned-imports-and-no-mocks.md) | Banned imports and no mocks |
| [0012](0012-structured-concurrency.md) | Structured concurrency |
| [0013](0013-commit-hooks-and-text-hygiene.md) | Commit hooks, secret scanning, verified `lychee`, and text hygiene |
| [0014](0014-ci-workflow-and-check-gate.md) | CI workflow and required `check` gate |
| [0015](0015-allium-specs-and-spec-gate.md) | Allium specifications and the `alliumpy` spec gate |
| [0016](0016-vulnerability-audit-and-renovate.md) | Vulnerability audit and Renovate dependency update configuration |
| [0017](0017-module-boundaries-with-tach.md) | Module boundaries with `tach` |
| [0018](0018-mvp-client-scope.md) | MVP client scope and wire contract |
| [0019](0019-client-spec-layout-and-wire-imports.md) | Client specification layout, wire imports, and amendment rule |
| [0020](0020-inline-snapshots.md) | Inline snapshots beside assertions |
| [0021](0021-rebuild-server-wire-and-end-to-end-tests.md) | Rebuild, server wire, and end-to-end tests (section 4 superseded by [0022](0022-committed-pact-contract.md)) |
| [0022](0022-committed-pact-contract.md) | A committed Pact contract instead of the service binary |
| [0023](0023-test-the-package-not-the-tooling.md) | Test the package, not the tooling |
| [0024](0024-live-leases-and-hold.md) | Live leases and `hold()` |
