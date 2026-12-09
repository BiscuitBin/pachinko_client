# 0014: CI workflow and required check gate

## Status

Accepted

## Context

Every pull request and every push to `main` must run the same offline `just check` gate contributors run locally, with no duplicated check logic in YAML and one stable required check name for branch protection on `main`. The matrix must cover the Python 3.11 floor and 3.14 on Linux plus Apple Silicon macOS (`macos-latest`) on 3.14, while also exercising `.python-version` (`3.15`, per [decision 0003](0003-python-floor.md)). Furthermore, relying solely on `needs.gate.result` in a matrix job leaves a gap: if an individual matrix leg is cancelled before runner assignment, GitHub Actions can still report `needs.gate.result == 'success'`.

## Decision

- **Thin workflow over `just initialize` and `just check`:** [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) delegates environment provisioning to a local composite action ([`.github/actions/setup/action.yml`](../../.github/actions/setup/action.yml)) and runs only `just check`. `scripts/check.py` prints the active Python version and passes `GITHUB_ACTIONS` through to recipes so future gates (such as `alliumpy` annotations) work without CI-specific logic.
- **Matrix coverage:** `gate` runs with `fail-fast: false` across Linux (`ubuntu-latest`) on Python `3.11`, `3.14`, and `3.15`, and Apple Silicon macOS (`macos-latest`) on Python `3.14` and `3.15`, covering both ticket requirements and the local `3.15` default.
- **Pinned setup action and caches:** The composite action pins `astral-sh/setup-uv` (`0.13.13`, cache keyed on `uv.lock`), installs exact-pinned `rust-just==1.59.0` via `uv tool install`, exports `PREK_HOME=$HOME/.cache/prek` outside the repo worktree, restores and saves `~/.cache/prek` around `just initialize` when populated, and leaves `GITHUB_TOKEN` out of `just initialize`.
- **Single `check` summary job with per-leg signals:** After `just check` succeeds, each matrix leg records a marker file in `$RUNNER_TEMP` and uploads a per-leg artifact (`gate-ok-<os>-py<python-version>`) via SHA-pinned `actions/upload-artifact` (`retention-days: 1`, `if-no-files-found: error`). The `check` job (`needs: [gate]`, `if: always()`) downloads all `gate-ok-*` artifacts under `if: always()` via SHA-pinned `actions/download-artifact` and fails if either `needs.*.result` contains `failure`/`cancelled`/`skipped` or any expected leg from the matrix definition lacks its explicit success signal. [`tests/test_ci_workflow.py`](../../tests/test_ci_workflow.py) verifies that `check`'s `EXPECTED_LEGS` matches `gate`'s matrix exactly.
- **Least privilege and concurrency:** The workflow sets `permissions: contents: read`, uses `persist-credentials: false` on checkout, uses no secrets, pins all external actions to 40-character commit SHAs, cancels superseded runs on `pull_request`, and isolates `main` runs with `github.run_id` so queued or running `main` builds are never cancelled.

## Consequences

- Gates added to `just check` and setup steps added to `just initialize` automatically execute in CI across Linux and macOS without workflow edits.
- Branch protection on `main` targets `check` alone; future matrix legs added to `gate` must also join `EXPECTED_LEGS` (enforced by `tests/test_ci_workflow.py`), and future CI jobs join `check`'s `needs` list.
- Renovate (ticket 11) must cover both the SHA-pinned actions (including `upload-artifact` and `download-artifact`) and the `rust-just==` pin in `.github/actions/setup/action.yml` alongside `uv`'s `version` input.
