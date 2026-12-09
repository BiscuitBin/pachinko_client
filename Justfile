set positional-arguments := true
set shell := ["sh", "-eu", "-c"]

# Do not let an activated virtualenv or environment override from another worktree leak into uv.
unexport VIRTUAL_ENV
export UV_PROJECT_ENVIRONMENT := justfile_directory() / ".venv"

# uv manages Python and the per-worktree .venv; uv.lock is the pin and
# pyproject.toml is the manifest. Every check runs offline through
# `uv run --frozen`, which never resolves or rewrites uv.lock.

default:
    @just --list

# ------------------------------------------------------------------ setup ---

# Prepare this worktree's environment. Never stages, commits, or pushes.
initialize:
    sh scripts/initialize.sh

# Sync this worktree's environment to uv.lock.
sync:
    uv sync --locked

# Re-resolve uv.lock from pyproject.toml.
lock:
    uv lock

# Verify uv.lock matches pyproject.toml and contains no denied packages, offline.
lock-check:
    uv lock --check --offline
    uv run --frozen python scripts/check_lockfile.py

# ----------------------------------------------------------------- format ---

# Apply automatic Python lint fixes and formatting.
format:
    uv run --frozen ruff check --fix-only .
    uv run --frozen ruff format .

# ------------------------------------------------------------------ check ---

# Run ruff lint, format checks, noqa bans, and positive controls without modifying files.
py-lint:
    uv run --frozen ruff check .
    uv run --frozen ruff format --check .
    uv run --frozen python scripts/check_py_lint.py

# Run mypy in strict mode and verify root discovery and positive control.
py-typecheck:
    uv run --frozen mypy
    uv run --frozen python scripts/check_py_typecheck.py

# Run the test suite (uncovered, for quick local iteration).
py-test *args:
    uv run --frozen pytest ${1+"$@"}

# Run the test suite under coverage and enforce the floor in .coveragerc.
coverage:
    #!/bin/sh
    set -eu
    rcfile={{quote(justfile_directory() / ".coveragerc")}}
    tmp_base=${TMPDIR:-/tmp}
    tmpdir=$(mktemp -d "${tmp_base%/}/pachinko-client-coverage.XXXXXX")
    trap 'rm -rf "$tmpdir"' EXIT
    unset COVERAGE_RCFILE COVERAGE_PROCESS_START COVERAGE_PROCESS_CONFIG
    export COVERAGE_FILE="$tmpdir/.coverage"
    uv run --frozen coverage erase --rcfile="$rcfile"
    uv run --frozen coverage run --rcfile="$rcfile" -m pytest
    uv run --frozen coverage combine --rcfile="$rcfile" --quiet
    uv run --frozen coverage report --rcfile="$rcfile"

# Build wheel and sdist into a fresh temp dir and smoke-test them offline,
# or pass `--dist-dir DIR` / `--wheel PATH [--sdist PATH]` for pre-built files.
wheel-smoke *args:
    uv run --frozen python scripts/wheel_smoke.py ${1+"$@"}

# Run every check offline, stopping at the first failure or worktree change.
check:
    UV_OFFLINE=1 uv run --frozen python scripts/check.py --just "{{just_executable()}}" \
        lock-check \
        py-lint \
        py-typecheck \
        coverage \
        wheel-smoke
