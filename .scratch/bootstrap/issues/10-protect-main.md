# 10: Protect `main`

**What to build:** Changes reach `main` only through a pull request with a green check.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. Each step here changes GitHub settings and needs the maintainer.

**Blocked by:** 09 (CI on Linux and macOS)

**Status:** done

- [x] `main` requires a pull request, and requires the `check` job and only that job, run against the current `main`: a branch must be up to date before it merges
- [x] The rules apply to administrators and maintainers too, with an empty bypass list
- [x] Force pushes to `main` and deleting it are blocked
- [x] Merged branches are deleted automatically
- [x] A direct push to `main` is refused, including the maintainer's own; a pull request with a red check can't merge; and a previously green pull request is blocked once `main` moves ahead of it

**Evidence (2026-12-09):** Repository ruleset `protect-main` (id 29086311) on `~DEFAULT_BRANCH`, enforcement active, empty `bypass_actors`, rules: `deletion`, `non_fast_forward`, `pull_request`, `required_status_checks` (`check` only, GitHub Actions, `strict_required_status_checks_policy: true`). `delete_branch_on_merge: true`.

- Direct push of a commit to `main` from the maintainer's account: `! [remote rejected] ... -> main (push declined due to repository rule violations)`.
- Red check: throwaway PR #13 with a deliberate F401 had `check` fail; `gh pr merge 13` refused with "the base branch policy prohibits the merge". Closed unmerged.
- Stale PR: PR #10 was refused while behind `main` until it was rebased and its `check` re-ran.
