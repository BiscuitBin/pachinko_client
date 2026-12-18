# Agent instructions

`pachinko-client` is an MVP pure-Python `anyio` client (`pachinko_client`) and Typer CLI (`pachinko-client`) for the `pachinko` work queue (`BiscuitBin/pachinko`). The shared client core (`PachinkoClient`, codecs, refusal decoder, error taxonomy), the `healthz`, `readyz`, `publish`, `publish-batch`, `acquire_lease` (CLI `pull`), `lease`, `ack`, `nack`, `renew`, and `release` routes (library and CLI), and live `Batch`/`Lease` objects (`ack`, `nack`, `pull`, `renew`, `release`, `hold()`, `LeaseLostError`, `LeaseReleaseError`) are implemented alongside `--help`, `--version`, `version`, and developer tooling.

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
- **Structured concurrency on `anyio` only:** Async code uses `anyio` under structured concurrency — never import `asyncio` or `trio` directly, and never bypass import bans with dynamic imports (`importlib.import_module`, `__import__`) ([decision 0012](docs/decisions/0012-structured-concurrency.md), amended by [decision 0021](docs/decisions/0021-live-leases-and-hold.md)). Every task lives in an `anyio` task group owned by the caller — except the single library-owned task group scoped strictly to `Batch.hold()` / `Lease.hold()` in `src/pachinko_client/_hold_lease.py` ([decision 0021](docs/decisions/0021-live-leases-and-hold.md)) — cancellation and timeouts use `anyio` cancel scopes, only `src/pachinko_client/cli.py` may call `anyio.run`, and every async test runs on both `asyncio` and `trio` through the `anyio` plugin's single shared `anyio_backend` fixture without overrides or local parametrization.
- **`pytest` only — no `unittest` and no mock libraries:** Never use `unittest`, `unittest.mock`, `mock`, or `pytest-mock` ([decision 0011](docs/decisions/0011-banned-imports-and-no-mocks.md)). The only allowed HTTP test boundaries are Pact and `respx2` (ticket 07, against `httpx2`, never `httpx` or `respx`); fake all other collaborators with small hand-written fakes.
- **Snapshots show, assertions prove:** Put an inline `snapshot(...)` beside ordinary assertions, never in place of one. Update with `just snapshots` and read the diff; never edit a snapshot by hand ([decision 0020](docs/decisions/0020-inline-snapshots.md)).
- **No suppression workarounds:** Never add `# noqa` comments targeting `TID251` or `CPY001`, and never weaken positive controls or `ruff.toml` / `mypy.ini` / `pytest.ini`.
- **Library boundary:** `import pachinko_client` must never import `typer`, `click`, or `rich`; only `pachinko_client.cli` imports Typer.
- **Self-contained tooling:** Do not depend on or copy from `biscuit-games-tooling`.
- **Terminology, headers, dependencies, and decisions:** Use the domain words in [docs/terminology.md](docs/terminology.md). Open every Python file with the Apache-2.0 copyright header ([decision 0001](docs/decisions/0001-copyright-headers.md)). Never hand-edit `uv.lock`; runtime dependencies are compatible ranges and dev tools are exact pins in [pyproject.toml](pyproject.toml). Record consequential choices in [docs/decisions/](docs/decisions/README.md).

## Codex review focus

Reviewers and automated reviews against `main` must inspect diffs for:

- **Dynamic imports of banned modules:** `importlib.import_module(...)` or `__import__(...)` loading `asyncio`, `trio`, `unittest`, `unittest.mock`, `mock`, `pytest_mock`, `httpx`, or `respx`, which static `TID251` rules do not catch.
- **HTTP test boundary violations:** any HTTP test double or patch outside Pact and `respx2` (ticket 07).
- **Structured concurrency violations:** detached background tasks, custom event loops, `anyio.create_task_group()` outside the single `hold()` site in `src/pachinko_client/_hold_lease.py`, `anyio.run` calls outside `src/pachinko_client/cli.py`, or local overrides/parametrization of `anyio_backend`.

## Authorization

Stop and ask for explicit maintainer authorization before any of these actions:

- Pushing to a remote
- Opening or merging a pull request
- Changing GitHub repository or organization settings
- Publishing a package or release

Authorization for one action does not authorize the next. Never read, print, or commit credentials.
