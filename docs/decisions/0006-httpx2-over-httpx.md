# 0006: Use `httpx2` instead of `httpx`

## Status

Accepted

## Context

`pachinko-client` talks to the `pachinko` service over HTTP/1.1 with JSON and runs on `anyio` across both the `asyncio` and `trio` backends. Upstream `httpx` is unmaintained.

## Decision

Use `httpx2` (backed by `httpcore2`) as the project's direct HTTP client runtime dependency instead of `httpx`. Do not install or import `httpx` (enforced by Ruff banned imports and the lockfile deny list in ticket 02). Pair `httpx2` with `respx2` rather than upstream `respx` for HTTP transport faking (ticket 07).

## Consequences

- The client builds on an actively maintained HTTP/1.1 stack with native `anyio`/`trio` transport support via `httpcore2` (which requires `trio>=0.34` in development).
- Third-party test helpers or integrations that monkey-patch `httpx` directly (such as upstream `respx` before its `httpx2` support ships) cannot be used directly.
- Revisit only if upstream `httpx` resumes maintenance or the ecosystems converge cleanly.
