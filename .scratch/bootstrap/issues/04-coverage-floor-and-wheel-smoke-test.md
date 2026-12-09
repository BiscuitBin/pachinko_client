# 04: Coverage floor and wheel smoke test

**What to build:** `just check` proves that tests cover the package, and that the built wheel installs and runs outside the source tree, both as a library and as a command.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. No pachinko wire behaviour yet. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 01 (Installable client and CLI behind one green check)

**Status:** ready-for-agent

- [ ] The check fails when combined line and branch coverage falls below 95%, with the floor set in exactly one place
- [ ] Code run through the installed command in a subprocess counts toward coverage (coverage's subprocess patching, with parallel data files erased before each run)
- [ ] Coverage excludes only these: `if TYPE_CHECKING:`, the `__main__` guard, `raise NotImplementedError` and `@overload`
- [ ] The check builds the wheel and source distribution, then installs the wheel with its locked dependencies into a clean environment, offline. There it checks:
  - the API: `import pachinko_client` works, reports the version, and leaves typer, click and rich unloaded;
  - the CLI: `pachinko-client --version` prints the version.
- [ ] The smoke test can't import the package from the source tree, and can't pick up an old wheel
- [ ] The source distribution uses an allowlist that leaves out tickets, CI config, fixtures and scratch files
- [ ] `just check` still needs no network after `just initialize`
- [ ] Before hand-back, rebase onto the current `main`, resolve conflicts in shared files (`uv.lock`, `Justfile`, `ruff.toml`, the hook config, the check sequence) by keeping every gate already on `main`, and re-run `just check`
- [ ] Before hand-back, request an adversarial Codex review of the branch against `main` (the Codex plugin's adversarial-review), then fix or rebut each finding in the hand-back
- [ ] The hand-back shows the smoke test failing on a deliberately broken wheel, and the floor failing on an untested branch
