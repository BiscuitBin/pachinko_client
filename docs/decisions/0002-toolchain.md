# 0002: Toolchain (`uv`, `hatchling`, `just`, and `prek`)

## Status

Accepted

## Context

`pachinko-client` is a pure-Python distribution shipping both a library (`pachinko_client`) and a CLI (`pachinko-client`) with no native extensions. Contributors need reproducible, isolated per-worktree environments across Linux and macOS, one offline entry point for checks that cannot silently mutate the worktree, and fast commit-time hygiene hooks that match the repository-wide check.

## Decision

- **Environment and packaging:** `uv` manages Python interpreters, per-worktree `.venv` directories, and `uv.lock`. `hatchling` (exact-pinned in `[build-system]`) builds the `src/pachinko_client/` package.
- **Task runner and gate:** `just` (`Justfile`) is the single task interface. `just initialize` prepares a worktree through POSIX `scripts/initialize.sh`, and `just check` runs gate recipes offline (`UV_OFFLINE=1` and `uv run --frozen`) via `scripts/check.py`, failing if any step exits non-zero or changes the worktree or git index.
- **Commit hooks:** `prek` is the commit-hook runner (configured in [decision 0013](0013-commit-hooks-and-text-hygiene.md)), running report-only hooks on commits and across the whole repository during `just check`.
- **TOML formatting and linting:** `taplo` is exact-pinned to the PyPI wheel (`0.9.3`) in `[dependency-groups] dev` rather than downloading the GitHub-only `0.10.0` CLI release, so `uv sync --locked` provisions it offline across Linux, macOS, and Windows alongside the rest of the Python dev tools.
- **Python quality tools:** `ruff` handles linting and formatting, `mypy` runs in strict mode, and `pytest` (with the `anyio` plugin) runs the test suite.

## Consequences

- Contributors only install `git`, `uv`, and `just` globally; `just initialize` prepares everything else inside the worktree.
- Pinning `taplo==0.9.3` from PyPI trades away `0.10.0` (which does not change `--no-schema` document-directive fetching either; see [decision 0013](0013-commit-hooks-and-text-hygiene.md)) in exchange for zero-script cross-platform offline installation via `uv` (revisit if `0.10.0+` is published to PyPI or needed).
- Pure-Python tooling avoids heavier cross-ecosystem managers (such as conda or pixi) and keeps setup fast on Linux and macOS.
- Each git worktree gets its own `.venv`, preventing cross-branch state leaks.
- Adding native extensions later would require revisiting `hatchling` as the build backend.
