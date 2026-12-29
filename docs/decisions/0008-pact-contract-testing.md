# 0008: Pact consumer contracts instead of a live server

## Status

Superseded by [0021: Rebuild, server wire, and end-to-end tests](0021-rebuild-server-wire-and-end-to-end-tests.md)

## Context

`pachinko-client` must verify its HTTP wire expectations against the `pachinko` service (`BiscuitBin/pachinko`, branch `quint-spec`). The service currently has no published container image or prebuilt binary, and building it from source requires a Rust toolchain or Docker. Requiring every contributor, test run, and CI job for the pure-Python client to build or run the real service would slow down tests and introduce non-Python toolchain dependencies.

## Decision

Use Pact consumer contract testing (`pact-python`) instead of a live `pachinko` server for wire verification:

- The Pact consumer name is `pachinko-client` and the provider name is `pachinko`.
- Consumer tests run offline against Pact's local mock server over loopback, managed by a per-test pytest fixture (`pact_server`).
- Successful runs write Pact V4 contract files into the gitignored `/pacts/` directory so `just check` stays clean under its worktree-change guard.
- Use Pact for anything the provider must honour (request methods, paths, query parameters, headers, JSON bodies, status codes, and response shapes). Use `respx2` (see [0009: respx2 for client-side HTTP transport faking](0009-respx2-for-client-http-faking.md)) for client-side behaviour that contracts do not capture.
- How generated pact files reach the `pachinko` provider (committed contract files vs. a Pact Broker) remains open and will be decided when provider verification starts.

## Consequences

- Wire contract tests run quickly, offline, and without Rust or Docker.
- Every passing consumer run updates `pacts/pachinko-client-pachinko.json` outside git tracking.
- Provider verification and the contract exchange mechanism still need to be chosen and wired when provider verification begins.
