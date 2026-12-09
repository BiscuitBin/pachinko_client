# 09: CI on Linux and macOS

**What to build:** Every pull request and every push to `main` runs the same `just check` a contributor runs.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. No pachinko wire behaviour yet. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 01 (Installable client and CLI behind one green check), 08 (Create the GitHub repository)

**Status:** in-review

- [x] The full check runs on Linux with Python 3.11 and 3.14, and on Apple Silicon macOS with 3.14; the logs show the Python version used
- [ ] A composite setup action does all setup:
  - installs uv at a pinned version, with the cache keyed on `uv.lock`;
  - installs `rust-just` at a pinned version;
  - restores and saves the prek hook-environment cache;
  - runs `just initialize`.

  CI has no check logic of its own.
  - `uv` (`0.13.13`), `rust-just` (`1.59.0`), `just initialize`, and `prek` cache wiring are in place with no CI check logic; live `prek` hook-environment cache population awaits ticket 05 (`05-commit-hooks-and-text-hygiene.md`) merging to `main` (PR #5).
- [x] One job named `check` summarises the rest with `if: always()`, and fails if any of them failed, was cancelled or was skipped
- [x] Actions are pinned to commit SHAs, the token is read-only (`permissions: contents: read`), checkout uses `persist-credentials: false`, and no secrets are used
- [x] A newer push cancels the older run on a pull request, but never on `main`
- [ ] When the spec gate exists (ticket 06), its findings show as GitHub annotations through `just check`, with no extra CI step
  - Ticket 06 (`06-allium-spec-gate.md`) has not landed on `main` yet, so live `alliumpy --format github` annotations await ticket 06; `scripts/check.py` forwards `GITHUB_ACTIONS` to child recipes (`tests/test_ci_workflow.py`).
- [x] Before hand-back, rebase onto the current `main`, resolve conflicts in shared files (`uv.lock`, `Justfile`, `ruff.toml`, the hook config, the check sequence) by keeping every gate already on `main`, and re-run `just check`
- [ ] Before hand-back, request an adversarial Codex review of the branch against `main` (the Codex plugin's adversarial-review), then fix or rebut each finding in the hand-back
- [x] The hand-back links a green pull request run and one that a deliberate failure turned red
