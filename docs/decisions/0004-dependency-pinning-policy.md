# 0004: Dependency pinning policy

## Status

Accepted

## Context

`pachinko-client` is distributed as a Python package. Exact pins on runtime dependencies cause version conflicts when downstream users install `pachinko-client` alongside other libraries. Development and build tools are the opposite: unpinned tool versions let lint, type-check, and build behaviour drift between contributors, CI runs, and time.

## Decision

- **Runtime dependencies** (`dependencies` under `[project]` in `pyproject.toml`: `anyio`, `httpx2`, `typer`) are declared as compatible version ranges (with `typer` overlapping `alliumpy`'s `>=0.29.2,<0.30` range during development).
- **Development tools** (`dev` under `[dependency-groups]`) and the **build backend** (`requires` under `[build-system]`, `hatchling`) are exact `==` pins.
- **`uv.lock`** is the real pin for every direct and transitive package in development. It is committed, updated only by `just lock` (`uv lock`), and never hand-edited. Every recipe runs via `uv run --frozen`, and `just lock-check` verifies `uv.lock` matches `pyproject.toml` offline.

## Consequences

- Every contributor and CI run executes the exact same versions of `ruff`, `mypy`, `pytest`, and runtime dependencies from `uv.lock`, keeping `just check` deterministic.
- Downstream installers can resolve compatible runtime dependency versions within the declared ranges.
- `uv.lock` does not lock `[build-system]` transitive dependencies; only `hatchling` itself is exact-pinned there.
- Dependency updates are explicit, reviewable diffs to `pyproject.toml` and `uv.lock`.
