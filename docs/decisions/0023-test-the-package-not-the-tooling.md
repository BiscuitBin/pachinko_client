# 0023: Test the package, not the tooling

## Status

Accepted

Supersedes the statements in earlier records that rest on deleted tooling tests: [0012](0012-structured-concurrency.md) (the AST test for `anyio.run`), [0014](0014-ci-workflow-and-check-gate.md) (`tests/test_ci_workflow.py` verifying `EXPECTED_LEGS`), [0015](0015-allium-specs-and-spec-gate.md) (the in-process check in `scripts/spec_gate.py` and `tests/test_specs.py`), [0016](0016-vulnerability-audit-and-renovate.md) (`tests/test_audit_workflow.py`, `tests/test_renovate_config.py`, and `tests/test_hooks.py`), and [0019](0019-client-spec-layout-and-wire-imports.md) (`tests/test_specs.py` and its reference to 0015's in-process check). The rest of those records stands.

## Context

The pytest suite had grown to nearly five minutes on a developer laptop. Most of that time was spent spawning `prek`, `tach`, `ruff`, `coverage`, `alliumpy`, `git`, and wheel builds inside pytest to test our tooling configuration and third-party tools that `just check` already runs directly.

## Decision

- Tests cover the package (`src/pachinko_client`), the committed Pact contract, the README examples, and the test helpers they use (`tests/snapshot_views.py`).
- A tool's configuration is checked by running the tool in `just check`, not by writing a pytest test of it.
- The pytest suite stays under a minute.
- The rule that only `src/pachinko_client/cli.py` may call `anyio.run` is enforced by a separate narrow `ruff` pass (`--isolated --select TID251`) in `just py-lint`, rather than an AST test. Keeping it out of `ruff.toml` avoids a `per-file-ignores` entry on `cli.py` that would also lift the `asyncio` and `unittest` bans there.
- The positive controls inside `scripts/check_boundaries.py`, `scripts/check_py_lint.py`, and `scripts/check_py_typecheck.py` stay; the dead in-process spec check in `scripts/spec_gate.py` is removed.

## Consequences

- **Our own tooling scripts and test harness are untested by pytest:** `scripts/check.py`, `scripts/install_hooks.py`, `scripts/secret_scan.py`, `scripts/check_links.py`, `scripts/wheel_smoke.py`, the other scripts in `scripts/`, and the backend audit in `tests/conftest.py` have no tests of their own; regressions there are caught only when `just check` or a hook runs them.
- **Configuration, workflow, and documentation drift is no longer caught automatically:** nothing checks that `EXPECTED_LEGS` in `.github/workflows/ci.yml` matches the `gate` matrix, that GitHub Actions stay pinned to commit SHAs, that `renovate.json` still matches the repository's pins, that `docs/specs/wire.allium` and `docs/terminology.md` name the same upstream commit, that the `tach.toml` copy in `docs/boundaries.md` matches `tach.toml`, or that `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py` list every module in `src/pachinko_client`.
- **Narrower static check on `anyio.run`:** the `ruff` pass matches `anyio.run` directly and does not see `anyio.run` imported from `anyio`'s private modules (or dynamic imports, which remain a review item).
- The remaining test suite finishes well under a minute while keeping full coverage of `src/pachinko_client`.
