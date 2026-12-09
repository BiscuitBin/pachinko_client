# Agent instructions

`pachinko-client` is an MVP pure-Python `anyio` client (`pachinko_client`) and Typer CLI (`pachinko-client`) for the `pachinko` work queue (`BiscuitBin/pachinko`). Today only the installable package skeleton (`pachinko_client.__version__`, `--help`, `--version`, `version`) and developer tooling exist; do not add pachinko wire behaviour unless a ticket asks for it.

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
- **Structured concurrency on `anyio` only:** Async code uses `anyio` under structured concurrency — never import `asyncio` or `trio` directly, and never bypass import bans with dynamic imports (`importlib.import_module`, `__import__`). Every task lives in an `anyio` task group owned by the caller, cancellation and timeouts use `anyio` cancel scopes, and only the CLI entry point calls `anyio.run`.
- **`pytest` only — no `unittest` and no mock libraries:** Never use `unittest`, `unittest.mock`, `mock`, or `pytest-mock`. The only allowed HTTP test boundaries are `respx2` (against `httpx2`, never `httpx` or `respx`) and Pact; fake all other collaborators with small hand-written fakes.
- **Library boundary:** `import pachinko_client` must never import `typer`, `click`, or `rich`; only `pachinko_client.cli` imports Typer.
- **Self-contained tooling:** Do not depend on or copy from `biscuit-games-tooling`.
- **Terminology, headers, dependencies, and decisions:** Use the domain words in [docs/terminology.md](docs/terminology.md). Open every Python file with the Apache-2.0 copyright header ([decision 0001](docs/decisions/0001-copyright-headers.md)). Never hand-edit `uv.lock`; runtime dependencies are compatible ranges and dev tools are exact pins in [pyproject.toml](pyproject.toml). Record consequential choices in [docs/decisions/](docs/decisions/README.md).

## Authorization

Stop and ask for explicit maintainer authorization before any of these actions:

- Pushing to a remote
- Opening or merging a pull request
- Changing GitHub repository or organization settings
- Publishing a package or release

Authorization for one action does not authorize the next. Never read, print, or commit credentials.
