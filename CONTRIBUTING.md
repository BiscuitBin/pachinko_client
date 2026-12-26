# Contributing to pachinko-client

## Prerequisites

Install these tools once on your machine:

- `git`
- [uv](https://docs.astral.sh/uv/) — manages Python interpreters, `.venv`, and `uv.lock`
- [just](https://just.systems/) — runs recipes defined in [Justfile](Justfile)
- [Rust](https://rustup.rs/) 1.99 or later — builds the `pachinko` service that the end-to-end tests run (not needed if you have a `pachinko` binary, see [The service under test](#the-service-under-test))

You do not need to pre-install Python; `uv` downloads the version specified in [.python-version](.python-version) automatically.

## Setup

Clone the repository and initialize the worktree environment:

```sh
git clone https://github.com/BiscuitBin/pachinko_client.git
cd pachinko_client
just initialize
```

`just initialize` prepares this worktree's `.venv` synced to `uv.lock` and builds the pinned service into `.tools/` (it needs the network and leaves tracked files untouched).

Run `just --list` to view all available recipes.

## Running the check

```sh
just check
```

`just check` runs every check recipe listed in [Justfile](Justfile) in order, offline (`UV_OFFLINE=1`), and stops at the first failure. Before starting, it snapshots `HEAD`, the git index, and all tracked and non-ignored untracked files; if any step modifies the worktree or index, `just check` fails. Pre-existing uncommitted changes are allowed as long as checks leave them untouched.

Checks never modify files. To apply automatic Python formatting and lint fixes, run:

```sh
just format
```

Then rerun `just check`. You can also run individual recipes from `just --list` while iterating.

### The service under test

`tests/test_end_to_end.py` and `tests/test_readme.py` run the library and the CLI against the real [`pachinko`](https://github.com/BiscuitBin/pachinko) service, which each test starts on a free loopback port. Without a binary they fail; they are never skipped.

`just install-service` (part of `just initialize`) builds the service with `cargo` at the commit in [.service-commit](.service-commit) and puts it in the gitignored `.tools/`. To test against another build, such as one from a neighbouring checkout, name it:

```sh
export PACHINKO_BIN=/path/to/pachinko/target/release/pachinko
just check
```

With `PACHINKO_BIN` set, `just initialize` builds nothing.

[.service-commit](.service-commit) is the one pin of the service. It moves only with a new decision record that amends the specifications first ([decision 0021](docs/decisions/0021-rebuild-server-wire-and-end-to-end-tests.md)). In the same change, update the commit in [docs/specs/wire.allium](docs/specs/wire.allium), which a test compares with it, and the Rust version in [.github/actions/setup/action.yml](.github/actions/setup/action.yml), which follows the service's own `rust-toolchain.toml`. Renovate tracks neither.

### Updating snapshots

Some tests hold a command's whole output in an inline `snapshot(...)`. When you change that output on purpose, run:

```sh
just snapshots
```

Then read the diff: it is the output change you are asking a reviewer to approve. Pass a test file to update only that file. Pass whole files rather than `-k`: leaving out async tests fails the check that every one of them runs on both backends. Never edit a snapshot by hand, and never use one in place of an assertion. `just check` only compares snapshots and never writes them. See [decision 0020](docs/decisions/0020-inline-snapshots.md).

### Testing on Python 3.11

`pachinko-client` supports Python 3.11 and later (`.python-version` defaults local development to 3.15). To run the check against Python 3.11 in the current worktree:

```sh
UV_PYTHON=3.11 just initialize
UV_PYTHON=3.11 just check
```

Run `just initialize` again afterward to return `.venv` to the default Python version.

### Updating dependencies

Automated dependency updates (including security remediation suggestions via `vulnerabilityAlerts`) arrive through [Renovate](renovate.json) on an early-Monday UTC schedule (`schedule:earlyMondays` with `updateNotScheduled: false`), waiting on Dependency Dashboard approval with automerge disabled (`automerge: false`). Renovate tracks:

- runtime dependencies, dev dependencies, and the `hatchling` build-backend pin in [pyproject.toml](pyproject.toml), plus weekly [uv.lock](uv.lock) lockfile maintenance;
- third-party `prek` hook commit SHAs (keeping `# vX.Y.Z` version annotations) in [.pre-commit-config.yaml](.pre-commit-config.yaml) and [.pre-commit-fix.yaml](.pre-commit-fix.yaml);
- `LYCHEE_VERSION` in [.pre-commit-config.yaml](.pre-commit-config.yaml) (grouped with the `lycheeverse/lychee` hook commit);
- GitHub Actions commit digests and the `uv` version in workflow and action definitions;
- the pinned `rust-just` version in [.github/actions/setup/action.yml](.github/actions/setup/action.yml).

Both `requires-python` in [pyproject.toml](pyproject.toml) and [.python-version](.python-version) are updated manually only. When Renovate updates `lycheeverse/lychee` (`LYCHEE_VERSION`), update the pinned archive and binary SHA-256 digests in [scripts/install_hooks.py](scripts/install_hooks.py) on that PR before merging so `just initialize` and CI verification succeed.

To update Python dependencies manually, edit [pyproject.toml](pyproject.toml), then run `just lock` (requires network) followed by `just sync` and `just check`. Never edit `uv.lock` by hand. See [decision 0004](docs/decisions/0004-dependency-pinning-policy.md) and [decision 0016](docs/decisions/0016-vulnerability-audit-and-renovate.md) for the pinning and update policy.

### Vulnerability audits

Run `just audit` (`uv audit --locked`, requires network) to check locked dependencies in [uv.lock](uv.lock) against known security advisories. Because `just check` is offline-only, `just audit` runs outside `just check` and executes in [.github/workflows/audit.yml](.github/workflows/audit.yml) on pull requests, weekly on Mondays, and via `workflow_dispatch` as a non-required check (`check` in [.github/workflows/ci.yml](.github/workflows/ci.yml) remains the single required status check).

## Secondary worktrees

Work on one ticket per git worktree so branches and environments stay isolated (replace `example` and `ticket/example` with your ticket slug and branch name):

```sh
git worktree add ../pachinko_client-example -b ticket/example main \
  && cd ../pachinko_client-example \
  && just initialize \
  && just check
```

Each worktree gets its own `.venv` and `.tools` when you run `just initialize` ([Justfile](Justfile) pins `UV_PROJECT_ENVIRONMENT` to the worktree's `.venv` and unexports `VIRTUAL_ENV`), so two worktrees never share an environment. When a branch is done, remove the worktree from the primary checkout:

```sh
git worktree remove ../pachinko_client-example
```

## Layout and conventions

- **Source and tests:** Package code lives in `src/pachinko_client/` and tests in `tests/`. The specifications in `docs/specs/` decide behaviour. Keep Typer out of `import pachinko_client` ([decision 0007](docs/decisions/0007-typer-out-of-library-import.md)).
- **Copyright headers:** Every Python file (source, tests, scripts, and fixtures) opens with the Apache-2.0 copyright header ([decision 0001](docs/decisions/0001-copyright-headers.md)).
- **Tickets:** Work tickets live in `.scratch/<feature>/issues/NN-slug.md` and are committed.
- **Scratch space:** Keep disposable notes and temporary files in `ai_tmp/` (gitignored).
- **Terminology:** Public API names, CLI commands, and docs follow [docs/terminology.md](docs/terminology.md).
- **Decisions:** Architectural and tooling choices live in [docs/decisions/](docs/decisions/README.md).
- **Agent instructions:** Coding-agent rules live in [AGENTS.md](AGENTS.md).

## License

Contributions are licensed under the Apache License, Version 2.0 ([LICENSE](LICENSE)).
