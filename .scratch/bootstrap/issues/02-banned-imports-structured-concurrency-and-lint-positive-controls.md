# 02: Banned imports, structured concurrency and lint positive controls

**What to build:** The checks prove two things. They still fire, so an over-broad exclude or a broken config can't silently empty a gate. And they hold the project to its house rules:

- **anyio only.** Async code uses anyio under structured concurrency, never asyncio (or trio) directly.
- **pytest only.** Tests use pytest, never unittest.
- **No mock libraries.** HTTP is faked with respx2 or Pact (ticket 07); anything else uses a small hand-written fake.
- **httpx2 only.** The HTTP client is httpx2, never httpx.

Neither smolquint nor rove has async code or import bans, so these rules are new here. The positive-control pattern comes from rove (`BiscuitBin/rove` at `615d093`).

**Constraints:** Do not depend on or copy from biscuit-games-tooling. No pachinko wire behaviour yet. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 01 (Installable client and CLI behind one green check)

**Status:** ready-for-agent

## Banned imports (state these exactly)

Add to `ruff.toml`, over `src`, `tests` and `scripts` with no per-file exceptions:

```toml
[lint.flake8-tidy-imports.banned-api]
"asyncio".msg = "Use anyio; the client obeys structured concurrency (decision record)."
"trio".msg = "Use anyio; tests pick a backend through the anyio pytest plugin."
"unittest".msg = "Use pytest; unittest is not used in this project."
"unittest.mock".msg = "Do not mock; fake HTTP with respx2 or Pact, and other collaborators with a small hand-written fake."
"mock".msg = "Do not mock; fake HTTP with respx2 or Pact, and other collaborators with a small hand-written fake."
"pytest_mock".msg = "Do not mock; fake HTTP with respx2 or Pact, and other collaborators with a small hand-written fake."
"httpx".msg = "Use httpx2; httpx is unmaintained."
"respx".msg = "Use respx2; upstream respx only patches httpx."
```

These were checked against ruff 0.17.6. A banned module also bans its submodules and `from` imports: `import asyncio.subprocess`, `from asyncio import sleep` and `from unittest.mock import MagicMock` are all reported as `TID251`.

- [ ] The bans above are in place, each with its message
- [ ] No mock library (`mock`, `pytest-mock` or any other) is a dependency, direct or development
- [ ] A check reads `uv.lock` and fails if any resolved distribution, direct or transitive, is on a deny list: `mock`, `pytest-mock`, `asynctest`, `httpx`, `respx`, `biscuit-games-tooling`. Names are compared after normalisation, and a control proves it
- [ ] No inline suppression may silence `TID251` or `CPY001`. A check rejects `noqa` comments naming them (blanket `noqa` is already reported through `ALL`), and a control proves it
- [ ] Dynamic imports (`importlib.import_module`, `__import__`) of a banned module are a review item: `AGENTS.md` names them, and the Codex review focus includes them
- [ ] The only allowed HTTP test boundaries are Pact and respx2 (ticket 07); `AGENTS.md` says so
- [ ] Ruff's `PT` (flake8-pytest-style) rules stay on through `ALL`, so unittest-style assertions such as `self.assertEqual` are reported (`PT009`, `PT027`)
- [ ] Ruff's `ASYNC` rules stay on through `select = ["ALL"]`, with none ignored. Don't list specific ASYNC codes in docs unless they've been checked against the pinned ruff
- [ ] A decision record covers the bans:
  - why mocks are banned: tests exercise real code against fakes at the boundary;
  - what to use instead.

## Structured concurrency

- [ ] The anyio pytest plugin runs every async test on both asyncio and trio, through one shared backend fixture. trio is a dev dependency only, and imported by nothing
- [ ] A suite-level check proves it: the session fails if any async test didn't run on both backends, or if any test or conftest overrides `anyio_backend` or parametrizes it locally
- [ ] A first-party check (an AST scan run as a test) fails if `anyio.run` is called anywhere outside the CLI module, including in tests, so no test runs a coroutine outside the plugin
- [ ] An un-awaited coroutine in a test fails the suite. pytest's `filterwarnings = error` should make this so; a control proves it, or the hand-back says what's needed instead
- [ ] A decision record covers structured concurrency:
  - Every task lives in an anyio task group owned by the caller.
  - Nothing spawns detached tasks or runs its own event loop; only the CLI entry point calls `anyio.run`.
  - Cancellation and timeouts use anyio cancel scopes.
- [ ] If the decisions folder doesn't exist yet (ticket 03 owns its index), create it with the short Status, Context, Decision, Consequences format, and add this ticket's records so 03 can index them

## Positive controls

- [ ] Deliberately broken fixtures live in one folder, excluded from normal ruff and mypy discovery but checked explicitly by name. Leave ruff's `force-exclude` at its default so the named fixtures still run. The fixtures themselves carry the copyright header, so they only fail where intended
- [ ] `just py-lint` fails unless ruff exits 1 on the ruff fixture and reports all of these:
  - `F401`: an unused import;
  - `E501`: a line over 99 characters;
  - `CPY001`: files with no notice, a wrong holder, a missing SPDX line, and the notice inside a docstring, in separate fixtures;
  - `PT009`: a unittest-style assertion;
  - `TID251`: one import for each banned module above, each named in the output.
- [ ] `just py-lint` also fails unless `ruff check --show-files` lists a known real file from each root: the package `__init__.py`, the CLI module, a test file and a script. `just py-typecheck` proves the same for mypy's file list. An over-broad exclude then can't silently drop a root
- [ ] `just py-typecheck` fails unless mypy exits 1 (type errors), not 2 (usage or I/O error), on its fixture, and reports a diagnostic that only strict mode produces (for example `no-untyped-def`) at the expected line. An unrelated error doesn't count
- [ ] The copyright controls cover a missing notice, a missing SPDX line, the wrong holder, and the notice inside a docstring
- [ ] `just check` stays offline and green
- [ ] Before hand-back, rebase onto the current `main`, resolve conflicts in shared files (`uv.lock`, `Justfile`, `ruff.toml`, the hook config, the check sequence) by keeping every gate already on `main`, and re-run `just check`
- [ ] Before hand-back, request an adversarial Codex review of the branch against `main` (the Codex plugin's adversarial-review), then fix or rebut each finding in the hand-back
- [ ] The hand-back shows each control failing when its fixture is "fixed", and passing again once it is restored
