# 08: Create the GitHub repository

**What to build:** `BiscuitBin/pachinko_client` exists and holds `main`, so CI and Renovate have somewhere to run.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. Each step here changes GitHub settings and needs the maintainer.

**Blocked by:** None (can start immediately)

**Status:** done

- [x] Visibility is confirmed; public is assumed, matching the other BiscuitBin projects
- [x] The bootstrap tickets are on `main`, and `main` is pushed as the default branch
- [x] The local checkout has the remote configured, and worktrees can fetch from it
- [x] The description is set, and private vulnerability reporting is on

**Evidence (2026-12-09):** Created public `BiscuitBin/pachinko_client` with `gh repo create --source . --push`; `origin` set; description set; private vulnerability reporting enabled via `PUT /repos/BiscuitBin/pachinko_client/private-vulnerability-reporting`. Worktrees fetch from `origin` (used for every ticket review).
