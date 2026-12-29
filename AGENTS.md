# Agent instructions

`pachinko-client` is an MVP pure-Python `anyio` client (`pachinko_client`) and Typer CLI (`pachinko-client`) for the `pachinko` work queue (`BiscuitBin/pachinko`). The library and the CLI cover every route of the service (`healthz`, `readyz`, `publish`, `publish-batch`, `pull`, `lease`, `ack`, `nack`, `renew`, and `release`). In the library, `acquire_lease` and `get_lease` return live `Batch` and `Lease` objects with `ack`, `nack`, `pull`, `renew`, `release`, and `hold()`, which has no CLI command ([decision 0024](docs/decisions/0024-live-leases-and-hold.md)). The specifications in [docs/specs/](docs/specs/) decide behaviour: change them first, then the code. The code stays small on purpose; prefer a dependency to code we own, and add no concept the specifications do not have ([decision 0021](docs/decisions/0021-rebuild-server-wire-and-end-to-end-tests.md)).

## Setup and definition of done

Run `just initialize` once in a fresh clone or worktree to prepare everything `just check` needs in that worktree (it needs the network and leaves tracked files alone).

`Justfile` is the single interface for project tasks. Run `just --list` (or read [Justfile](Justfile)) for the current recipes instead of relying on a copy here.

A change is done when `just check` passes. `just check` runs offline, stops at the first failure, and fails if any step modifies the worktree or git index. Checks never modify files; use the formatting or repair recipe in [Justfile](Justfile) for automatic fixes. Never weaken, skip, or disable a check to make a run pass.

## Worktrees, tickets, and scratch space

- **One worktree per ticket:** Create a separate git worktree and branch from `main` for each ticket, and run `just initialize` inside it so it gets its own `.venv`. See [CONTRIBUTING.md](CONTRIBUTING.md) for commands.
- **Tickets:** Tickets live in `.scratch/<feature>/issues/NN-slug.md` and are tracked in git. Edit only the ticket you are working on.
- **Scratch space:** Put disposable notes, scripts, and intermediate output in `ai_tmp/` (gitignored). Never put agent scratch in `.scratch/` and never commit `ai_tmp/`.

## Code and testing rules

- **Test-first:** Work test-first when adding or changing behaviour. Land behaviour, tests, and docs together.
- **Test the package, not the tooling:** Tests cover `src/pachinko_client`, the contract, the README examples, and their test helpers; check tooling configuration by running the tool in `just check`, not in pytest, and keep the suite under a minute ([decision 0023](docs/decisions/0023-test-the-package-not-the-tooling.md)).
- **Structured concurrency on `anyio` only:** Async code uses `anyio` under structured concurrency — never import `asyncio` or `trio` directly, and never bypass import bans with dynamic imports (`importlib.import_module`, `__import__`) ([decision 0012](docs/decisions/0012-structured-concurrency.md)). Every task lives in an `anyio` task group (`hold()` in `src/pachinko_client/_lease.py` owns the single `anyio.create_task_group()` allowed in `src/`, [decision 0024](docs/decisions/0024-live-leases-and-hold.md)), cancellation and timeouts use `anyio` cancel scopes, only `src/pachinko_client/cli.py` may call `anyio.run` (enforced by `just py-lint`), and every async test runs on both `asyncio` and `trio` through the `anyio` plugin's single shared `anyio_backend` fixture without overrides or local parametrization.
- **`pytest` only — no `unittest` and no mock libraries:** Never use `unittest`, `unittest.mock`, `mock`, or `pytest-mock` ([decision 0011](docs/decisions/0011-banned-imports-and-no-mocks.md)). The only allowed HTTP test boundaries are Pact's mock server (`pact-python`) and `respx2` (against `httpx2`, never `httpx` or `respx`); fake all other collaborators with small hand-written fakes.
- **Committed Pact contract:** The contract owns what the service must honour: it is defined once in `tests/contract.py`, run through the library (on both `anyio` backends) and the CLI in `tests/test_contract.py` against Pact's mock server, and written by `just pact` to the tracked [pacts/pachinko-client-pachinko.json](pacts/pachinko-client-pachinko.json) (never edited by hand; [decision 0022](docs/decisions/0022-committed-pact-contract.md)). The README examples in `tests/test_readme.py` run against rows of the same table. `respx2` covers what the client does with any reply; never fake a queue. The commit whose wire the specifications describe is recorded in `docs/specs/wire.allium` (and matched by `docs/terminology.md`), and only a new decision record moves it.
- **Snapshots show, assertions prove:** Put an inline `snapshot(...)` beside ordinary assertions, never in place of one. Update with `just snapshots` and read the diff; never edit a snapshot by hand ([decision 0020](docs/decisions/0020-inline-snapshots.md)).
- **No suppression workarounds:** Never add `# noqa` comments targeting `TID251` or `CPY001`, and never weaken positive controls or `ruff.toml` / `mypy.ini` / `pytest.ini`.
- **Library boundary:** `import pachinko_client` must never import `typer`, `click`, or `rich`; only `pachinko_client.cli` imports Typer.
- **Self-contained tooling:** Do not depend on or copy from `biscuit-games-tooling`.
- **Terminology, headers, dependencies, and decisions:** Use the domain words in [docs/terminology.md](docs/terminology.md). Open every Python file with the Apache-2.0 copyright header ([decision 0001](docs/decisions/0001-copyright-headers.md)). Never hand-edit `uv.lock`; runtime dependencies are compatible ranges and dev tools are exact pins in [pyproject.toml](pyproject.toml). Record consequential choices in [docs/decisions/](docs/decisions/README.md).

## Codex review focus

Reviewers and automated reviews against `main` must inspect diffs for:

- **Dynamic imports of banned modules:** `importlib.import_module(...)` or `__import__(...)` loading `asyncio`, `trio`, `unittest`, `unittest.mock`, `mock`, `pytest_mock`, `httpx`, or `respx`, which static `TID251` rules do not catch.
- **HTTP test boundary violations:** any HTTP test double or patch other than Pact's mock server (`pact-python`) and `respx2`, any fake queue, and any contract test that can be skipped.
- **Structured concurrency violations:** detached background tasks, custom event loops, `anyio.create_task_group` calls outside the single site in `src/pachinko_client/_lease.py` (including aliased imports), `anyio.run` calls outside `src/pachinko_client/cli.py`, or local overrides/parametrization of `anyio_backend`.

## Authorization

Stop and ask for explicit maintainer authorization before any of these actions:

- Pushing to a remote
- Opening or merging a pull request
- Changing GitHub repository or organization settings
- Publishing a package or release

Authorization for one action does not authorize the next. Never read, print, or commit credentials.
