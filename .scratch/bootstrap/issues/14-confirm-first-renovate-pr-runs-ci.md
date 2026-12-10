# 14: Confirm the first Renovate PR runs CI

**What to build:** An update approved on the Dependency Dashboard becomes a Renovate pull request, and that pull request runs CI.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. Approving updates on the dashboard and merging need the maintainer.

**Blocked by:** 12 (Turn on Renovate). Do not start before Monday 2026-12-14: per ticket 11's policy (`schedule:earlyMondays`, `updateNotScheduled: false`) Renovate only opens approved updates in the early-Monday window.

**Status:** deferred (until 2026-12-14)

- [ ] Lock file maintenance (or another update) is approved on the Dependency Dashboard (issue #11); re-tick the box if Renovate has reset it
- [ ] Renovate opens a pull request for the approved update
- [ ] That pull request's `check` job runs, and its result is recorded here
