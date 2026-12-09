# 10: Protect `main`

**What to build:** Changes reach `main` only through a pull request with a green check.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. Each step here changes GitHub settings and needs the maintainer.

**Blocked by:** 09 (CI on Linux and macOS)

**Status:** ready-for-human

- [ ] `main` requires a pull request, and requires the `check` job and only that job
- [ ] Force pushes to `main` and deleting it are blocked
- [ ] Merged branches are deleted automatically
- [ ] A direct push to `main` is refused, and a pull request with a red check can't merge
