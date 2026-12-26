# 12: Turn on Renovate

**What to build:** Renovate proposes dependency updates for pachinko-client.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. Each step here changes GitHub settings and needs the maintainer.

**Blocked by:** 11 (Vulnerability audit and Renovate config)

**Status:** done

- [x] The Renovate app has access to this repository
- [x] The dependency dashboard issue appears, with no config errors
- [x] ~~One approved update produces a pull request that runs CI~~ moved to ticket 14 (deferred until Renovate's Monday schedule)

**Evidence (2026-12-09):** Renovate is installed org-wide for BiscuitBin (all repositories). After ticket 11 merged it closed its onboarding PR #2 and opened the Dependency Dashboard (issue #11) with no config errors and every pin detected. Lock file maintenance was approved on the dashboard, but per ticket 11's policy (`schedule:earlyMondays`, `updateNotScheduled: false`) Renovate only opens it in the early-Monday window, so the last criterion moved to ticket 14.
