# 07: Pact consumer contract harness

**What to build:** Wire behaviour is tested with Pact consumer contracts (<https://pact.io>), not against a running pachinko server. A contributor writes an async test that records what the client sends and expects. The test runs against Pact's mock server, and the run produces a pact file that the pachinko provider can later verify. This ticket proves the harness end to end with one placeholder interaction. Real interactions come with each feature.

The service's wire is plain HTTP/1.1 with JSON. It has no schema files, auth or streaming. The routes are documented in `docs/reference/http-api.md` on `BiscuitBin/pachinko` branch `quint-spec`. `GET /healthz` answers 200 with the body `ok`.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. No real pachinko wire features yet. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 01 (Installable client and CLI behind one green check)

**Status:** ready-for-agent

- [ ] pact-python (4.x; 4.2.0 is current and supports Python 3.11+) is an exact-pinned development dependency, not a runtime one
- [ ] A pytest fixture sets up a Pact with consumer `pachinko-client` and provider `pachinko`, and starts and stops the mock server for each test
- [ ] One async test, on both the asyncio and trio backends, sends `GET /healthz` to the mock server through an httpx2 `AsyncClient` and expects 200 with the body `ok`. httpx2's transport (httpcore2) has a native trio backend that needs `trio>=0.34`, so the dev trio pin must satisfy that. If the Pact mock server or httpx2 misbehaves under trio, record what failed in the hand-back rather than dropping the backend
- [ ] Each run writes the pact file to one gitignored folder, so `just check` stays green under its worktree-change guard and needs no network
- [ ] Pact tests run as part of the normal suite in `just check`, and count toward coverage
- [ ] A decision record covers:
  - why Pact and not a real server: the service has no published image or binary, and building it needs Rust or Docker;
  - the consumer and provider names;
  - that how pact files reach the provider (committed files or a Pact Broker) is still open, and will be decided when provider verification starts.
- [ ] If the decisions folder doesn't exist yet (ticket 03 owns its index), create it with the short Status, Context, Decision, Consequences format, and add this ticket's record so 03 can index it
- [ ] The hand-back shows the test failing when the request doesn't match the interaction (for example a different path), then passing
