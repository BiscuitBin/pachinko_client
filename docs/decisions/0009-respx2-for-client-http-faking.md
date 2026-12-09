# 0009: respx2 for client-side HTTP transport faking

## Status

Accepted

## Context

`pachinko-client` uses `httpx2` (`httpcore2`) rather than upstream `httpx`. Upstream `respx` (`lundberg/respx`, `0.23.1`) only patches `httpx`, so it cannot intercept `httpx2` clients, and installing `httpx` or `respx` would reintroduce the unmaintained client. At the same time, client-side behaviours that provider contracts do not capture — timeouts, retries, transport exceptions, and client error mapping — still require deterministic in-process HTTP faking without mocking libraries or network access.

## Decision

Use `respx2` (`ods/respx2`, exact-pinned in dev dependencies) to fake HTTP transport beneath `httpx2`:

- A shared pytest fixture (`respx2_router`) provides an isolated `respx2.MockRouter` with `assert_all_called=True` and `assert_all_mocked=True`, so unused routes and unmatched requests both fail immediately without reaching the network.
- `httpx` and `respx` remain completely absent from dependencies and `uv.lock`.
- Move back to upstream `respx` once its `httpx2` support ships (`lundberg/respx` PR #334).
- Harness boundary rule: use **Pact** (see [0008: Pact consumer contracts instead of a live server](0008-pact-contract-testing.md)) for anything the provider must honour, and **respx2** for client-side behaviour.

## Consequences

- Client tests exercise real `httpx2` request/response pipelines offline without `unittest.mock` or network calls.
- Unmatched requests raise `AllMockedAssertionError` rather than silently leaking to the network.
- A future dependency swap back to upstream `respx` is localized to dev dependencies and the router fixture import once `lundberg/respx` PR #334 lands in a release.
