# 07: HTTP test harnesses: Pact contracts and respx2

**What to build:** Wire behaviour is tested two ways, and never against a running pachinko server and never with a mock library.

- **Pact consumer contracts** (<https://pact.io>) record what the client sends and expects. The test runs against Pact's mock server, and each run produces a pact file that the pachinko provider can verify later.
- **respx2 routes** fake the HTTP transport underneath an httpx2 client. They cover client behaviour that a contract doesn't capture, such as timeouts, retries and error mapping.

This ticket proves both harnesses end to end with one placeholder interaction each. Real interactions come with each feature.

The service's wire is plain HTTP/1.1 with JSON. It has no schema files, auth or streaming. The routes are documented in `docs/reference/http-api.md` on `BiscuitBin/pachinko` branch `quint-spec`. `GET /healthz` answers 200 with the body `ok`.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. No real pachinko wire features yet. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 01 (Installable client and CLI behind one green check)

**Status:** in-review

## Pact

- [x] pact-python (4.x; 4.2.0 is current and supports Python 3.11+) is an exact-pinned development dependency, not a runtime one
- [x] A pytest fixture sets up a Pact with consumer `pachinko-client` and provider `pachinko`, and starts and stops the mock server for each test
- [x] One async test, on both the asyncio and trio backends, sends `GET /healthz` to the mock server through an httpx2 `AsyncClient` and expects 200 with the body `ok`
  - httpx2's transport (httpcore2) has a native trio backend that needs `trio>=0.34`, so the dev trio pin must satisfy that.
  - If the Pact mock server or httpx2 misbehaves under trio, record what failed in the hand-back rather than dropping the backend.
- [x] Each run writes the pact file to one gitignored folder, so `just check` stays green under its worktree-change guard and needs no network

## respx2

- [x] Upstream respx (`lundberg/respx`, 0.23.1) only patches httpx, so the project uses **respx2** (`ods/respx2` on GitHub, PyPI `respx2`, import name `respx2`; 2.0.0 is current, needs Python 3.11+, and depends only on httpx2 and httpcore2). respx2 is an exact-pinned development dependency, and httpx is not installed at all
- [x] One async test, on both backends, routes `GET /healthz` through a respx2 router under an httpx2 `AsyncClient` and asserts the route was called. A second test shows an unmatched request fails rather than reaching the network
- [x] A shared fixture provides the router, so tests don't each build their own

## Both

- [ ] Both harnesses run in the normal suite in `just check`, offline, and count toward coverage
  - Both harnesses run offline in `just check`'s normal pytest suite (`just py-test`). Coverage measurement and the 95% floor depend on ticket 04 (`04-coverage-floor-and-wheel-smoke-test.md`), which has not merged yet.
- [x] Decision records cover:
  - Pact instead of a real server, because the service has no published image or binary, and building it needs Rust or Docker;
  - the Pact consumer and provider names;
  - that how pact files reach the provider (committed files or a Pact Broker) is still open, and will be decided when provider verification starts;
  - respx2 instead of respx, and moving back to upstream respx once its httpx2 support ships (`lundberg/respx` PR #334);
  - which harness to use when: Pact for anything the provider must honour, respx2 for client-side behaviour.
- [x] If the decisions folder doesn't exist yet (ticket 03 owns its index), create it with the short Status, Context, Decision, Consequences format, and add this ticket's records so 03 can index them
- [x] Before hand-back, rebase onto the current `main`, resolve conflicts in shared files (`uv.lock`, `Justfile`, `ruff.toml`, the hook config, the check sequence) by keeping every gate already on `main`, and re-run `just check`
- [ ] Before hand-back, request an adversarial Codex review of the branch against `main` (the Codex plugin's adversarial-review), then fix or rebut each finding in the hand-back
- [x] The hand-back shows the Pact test failing when the request doesn't match the interaction (for example a different path), then passing, and the respx2 unmatched-request test doing its job
