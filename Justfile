set positional-arguments := true
set shell := ["sh", "-eu", "-c"]

# Do not let an activated virtualenv or environment override from another worktree leak into uv.
unexport VIRTUAL_ENV
# Do not let a developer's own default make a plain test run write snapshots.
unexport INLINE_SNAPSHOT_DEFAULT_FLAGS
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

# Install the shared pre-commit hook and warm hook caches for offline checks.
install-hooks:
    uv run --frozen python scripts/install_hooks.py

# ----------------------------------------------------------------- format ---

# Apply automatic Python lint fixes and formatting (also run by fix).
format:
    uv run --frozen ruff check --fix-only .
    uv run --frozen ruff format .

# Apply all automatic repairs (Python, TOML, whitespace, line endings, and Markdown).
fix: format
    uv run --frozen taplo format
    -uv run --frozen prek run --all-files --config .pre-commit-fix.yaml
    uv run --frozen prek run --all-files --config .pre-commit-fix.yaml

# ------------------------------------------------------------------ check ---

# Scan tracked, staged, and non-ignored untracked files for secrets with redacted output.
secret-scan:
    uv run --frozen python scripts/secret_scan.py

# Separate pass for anyio.run: a per-file-ignore for cli.py in ruff.toml would
# also lift the asyncio and unittest TID251 bans there.

# Run ruff lint, format checks, noqa bans, and positive controls without modifying files.
py-lint:
    uv run --frozen ruff check .
    uv run --frozen ruff check --isolated --select TID251 --config 'lint.flake8-tidy-imports.banned-api = {"anyio.run" = {msg = "Only src/pachinko_client/cli.py may call anyio.run."}}' --exclude src/pachinko_client/cli.py .
    uv run --frozen ruff format --check .
    uv run --frozen python scripts/check_py_lint.py

# Run mypy in strict mode and verify root discovery and positive control.
py-typecheck:
    uv run --frozen mypy
    uv run --frozen python scripts/check_py_typecheck.py

# Verify module boundaries, declared external dependencies, and positive controls with tach, offline.
boundaries:
    uv run --frozen --offline tach check
    uv run --frozen --offline tach check-external
    uv run --frozen --offline python scripts/check_boundaries.py

# Check TOML formatting and lint rules offline without honoring document schemas.
toml-check:
    uv run --frozen python scripts/check_toml.py

# Run all pre-commit hooks across the repository without modifying files.
lint:
    uv run --frozen python scripts/install_hooks.py --verify-lychee
    uv run --frozen prek run --all-files

# Run the test suite (uncovered, for quick local iteration).
py-test *args:
    uv run --frozen pytest ${1+"$@"}

# Rewrite inline snapshots to match the current output (every file that has them, or the test files given).
snapshots *args:
    #!/bin/sh
    set -eu
    if [ "$#" -eq 0 ]; then
        set -- $(grep -rlE --include="*.py" "^(from|import) inline_snapshot" tests)
    fi
    # pytest exits 1 for every snapshot this rewrites, so the second run gives the verdict.
    uv run --frozen pytest --inline-snapshot=create,fix "$@" || [ "$?" -eq 1 ]
    uv run --frozen pytest --inline-snapshot=disable "$@"

# Rewrite pacts/pachinko-client-pachinko.json from tests/contract.py.
pact:
    uv run --frozen python tests/contract.py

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
    uv run --frozen coverage run --rcfile="$rcfile" -m pytest --inline-snapshot=disable
    uv run --frozen coverage combine --rcfile="$rcfile" --quiet
    uv run --frozen coverage report --rcfile="$rcfile"

# Build wheel and sdist into a fresh temp dir and smoke-test them offline,
# or pass `--dist-dir DIR` / `--wheel PATH [--sdist PATH]` for pre-built files.
wheel-smoke *args:
    uv run --frozen python scripts/wheel_smoke.py ${1+"$@"}

# Verify Allium specifications offline (defaults to docs/specs; honours GITHUB_ACTIONS).
spec-gate *paths:
    UV_OFFLINE=1 uv run --frozen python scripts/spec_gate.py ${1+"$@"}

# Run every check offline, contract tests included, stopping at the first failure or worktree change.
check:
    UV_OFFLINE=1 uv run --frozen python scripts/check.py --just "{{just_executable()}}" \
        secret-scan \
        lock-check \
        py-lint \
        py-typecheck \
        boundaries \
        lint \
        spec-gate \
        coverage \
        wheel-smoke

# ------------------------------------------------------------------ audit ---

# Check locked dependencies for known vulnerabilities (requires network; excluded from check).
audit:
    uv audit --locked
