# 02: Structured-concurrency guardrails and lint positive controls

**What to build:** The checks prove two things. They still fire, so an over-broad exclude or a broken config can't silently empty a gate. And they keep the client on anyio under structured concurrency: async code can't reach for asyncio, trio or httpx directly, and every async test runs on both anyio backends. Neither smolquint nor rove has async code, so these rules are new here. The positive-control pattern comes from rove (`BiscuitBin/rove` at `615d093`).

**Constraints:** Do not depend on or copy from biscuit-games-tooling. No pachinko wire behaviour yet. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 01 (Installable client and CLI behind one green check)

**Status:** ready-for-agent

## Structured concurrency

- [ ] Ruff's banned-api setting (`[lint.flake8-tidy-imports.banned-api]`) bans `asyncio` and `trio` with a message saying to use anyio, and bans `httpx` with a message saying to use httpx2. The bans cover `src`, `tests` and `scripts`; tests choose a backend through the anyio plugin, never by importing one
- [ ] Ruff's `ASYNC` rules stay on through `select = ["ALL"]`, with none ignored. Don't list specific ASYNC codes in docs unless they've been checked against the pinned ruff
- [ ] The anyio pytest plugin runs every async test on both asyncio and trio, through one shared backend fixture; a test can't quietly opt out of a backend
- [ ] An un-awaited coroutine in a test fails the suite (pytest's `filterwarnings = error` already makes this so). A control proves it
- [ ] A decision record covers structured concurrency:
  - Every task lives in an anyio task group owned by the caller.
  - Nothing spawns detached tasks or runs its own event loop; only the CLI entry point calls `anyio.run`.
  - Cancellation and timeouts use anyio cancel scopes.

- [ ] If the decisions folder doesn't exist yet (ticket 03 owns its index), create it with the short Status, Context, Decision, Consequences format, and add this ticket's record so 03 can index it

## Positive controls

- [ ] Deliberately broken fixtures live in one folder, excluded from normal ruff and mypy discovery, but checked explicitly by name. Leave ruff's `force-exclude` at its default so the named fixtures still run
- [ ] `just py-lint` fails unless ruff exits 1 on the ruff fixture and names all of these:
  - an unused import (`F401`);
  - a line over 99 characters (`E501`);
  - an `asyncio` import that the banned-api rule catches;
  - an `httpx` import that the banned-api rule catches.
- [ ] `just py-lint` also fails unless `ruff check --show-files` lists the package's `__init__.py`, so an over-broad exclude can't silently empty the gate
- [ ] `just py-typecheck` fails unless mypy exits 1 (type errors), not 2 (usage or I/O error), on its fixture
- [ ] `just check` stays offline and green
- [ ] The hand-back shows each control failing when its fixture is "fixed", and passing again once it is restored
