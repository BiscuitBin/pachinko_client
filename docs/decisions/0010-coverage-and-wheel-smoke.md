# 0010: Coverage floor and offline wheel smoke test

## Status

Accepted

## Context

`just check` must prove both that tests cover the package (including subprocess invocations of `pachinko-client`) and that the built wheel and source distribution install and run cleanly outside the source tree. Both checks must run offline after `just initialize`, keep the worktree clean under `scripts/check.py`, and leave no escape hatches to hide untested branches or leak scratch/ticket/fixture files into distributions.

## Decision

- **Coverage (`coverage.py`, pinned in `[dependency-groups].dev`):** Configured in `.coveragerc` with `branch = True`, `parallel = True`, `patch = subprocess`, `source_pkgs = pachinko_client`, `precision = 2`, and `fail_under = 95` as the single definition of the combined line-and-branch floor. `exclude_lines` replaces defaults (no `exclude_also`) and `partial_branches` is cleared so only `if TYPE_CHECKING:`, the `__main__` guard, `raise NotImplementedError`, and `@overload` are excluded — `# pragma: no cover`, `# pragma: no branch`, and bare `...` cannot hide uncovered lines or branches. `just coverage` points `COVERAGE_FILE` at a fresh temporary directory outside the worktree, unsets `COVERAGE_RCFILE`/`COVERAGE_PROCESS_START`/`COVERAGE_PROCESS_CONFIG`, passes the absolute path to the repository `.coveragerc` via `--rcfile` on every `coverage` command (`erase`, `run`, `combine`, `report`), and reports; `.gitignore` also ignores `.coverage` and `.coverage.*`. `just check` runs `coverage` in place of uncovered `py-test`, keeping `just py-test` for fast local iteration.
- **Sdist allowlist (`pyproject.toml`):** `[tool.hatch.build.targets.sdist]` uses `only-include` (`LICENSE`, `README.md`, `pyproject.toml`, `src/pachinko_client`, `tests`) plus `exclude = ["fixtures/"]` so tickets, CI config, fixtures at any depth, and scratch files never enter the sdist.
- **Offline wheel smoke test (`scripts/wheel_smoke.py`):** By default builds wheel and sdist offline into a fresh temporary directory so stale wheels in `dist/` cannot be picked up and nothing is written to the worktree (also supports `--dist-dir DIR` and `--wheel PATH [--sdist PATH]`). Validates sdist contents, creates a clean temporary venv, syncs locked runtime dependencies (`uv sync --frozen --offline --no-default-groups --no-install-project`), installs the built wheel (`--offline --no-index --no-deps`), and runs isolated probes from an empty working directory outside the repo to verify:
  - the API: `import pachinko_client` resolves from the clean venv, reports `__version__`, leaves `typer`, `click`, and `rich` unloaded in `sys.modules`, and has valid metadata and installed files;
  - the CLI: `python -I -m pachinko_client --version`, `pachinko-client --version`, `pachinko-client version`, and `pachinko-client --help` work cleanly.
- **Cold-cache warming (`scripts/initialize.sh`):** Warms `UV_CACHE_DIR` with a temporary `uv build` and runtime-only `uv sync` (trying `--offline` first) so `just check` stays offline even from a cold cache.

## Consequences

- `just check` catches untested branches, `# pragma: no cover` suppressions, broken wheels, eager CLI-stack imports, leaked sdist files, and accidental source-tree imports without mutating the worktree or using network access.
- `scripts/wheel_smoke.py` builds distributions and populates a clean runtime venv on each `just check`, adding a few seconds to the full check.
