# 06: Allium spec gate

**What to build:** The client's behaviour is specified in Allium before it is built, and `just check` verifies the specs. The checker is alliumpy (`BiscuitBin/alliumpy`, PyPI `alliumpy`) at its latest release, `3.6.1.post1`. Use every feature that release added:

- the `alliumpy gate` command, which runs check and analyse together;
- its `--fail-on`, `--fail-on-findings` and `--format github` options;
- the in-process Python API, `alliumpy.check` and `alliumpy.analyse`.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. No pachinko wire behaviour yet. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 01 (Installable client and CLI behind one green check), 05 (Commit hooks and text hygiene)

**Status:** ready-for-agent

- [ ] alliumpy is an exact-pinned development dependency at `3.6.1.post1` or newer, not a runtime one
  - The pin includes any `.postN` suffix: `==3.6.1` does not select `3.6.1.post1`.
  - alliumpy depends on `typer>=0.29.2,<0.30`, so the client's Typer range has to overlap it while both are installed.
- [ ] One root spec under `docs/specs/` describes only the existing version and help behaviour. It has no wire behaviour, and it doesn't copy the service's spec
- [ ] `just spec-gate` runs `alliumpy gate` offline over `docs/specs/`
  - It passes `--fail-on warning` explicitly, so the policy is visible rather than left to the default.
  - It also passes `--fail-on-findings`.
  - It accepts optional paths, and it runs on its own and as part of `just check`.
- [ ] The gate fails when it finds no spec files. alliumpy exits 2 when it finds no `.allium` file; the recipe keeps that failure rather than masking it
- [ ] When `GITHUB_ACTIONS` is set, the recipe passes `--format github`, so CI gets inline annotations without check logic of its own; otherwise it uses `--format text`
- [ ] A pytest test calls `alliumpy.check` and `alliumpy.analyse` on the specs, in process. alliumpy reports an empty input or an unreadable file through the report's status and stderr, not as a `FileReport`, so the test checks those first:
  - the set of files in each report equals the expected, non-empty set of spec files found on disk;
  - each report's status is 0 and its stderr is empty.
  - It applies the same policy as the gate: no diagnostic of warning or error severity in any `FileReport`, and no `Finding`s. Info-level diagnostics pass both. The severity threshold is written once and shared, so the gate and the test can't drift apart.
  - An `AlliumError` (a checker panic or unexpected output) fails the test.
  - Controls prove the test fails on an empty spec folder and on an unreadable spec, just as the CLI gate does.
- [ ] A local prek hook runs `just spec-gate` when a `.allium` file changes, with `pass_filenames: false`, and the hand-back shows it firing on a commit
- [ ] A decision record says what specs decide, and that a user-visible change updates the spec first. It also records:
  - alliumpy's Typer range limits ours during development;
  - an empty `external entity X {}` placeholder raises a warning, so it fails this gate;
  - if one spec crashes the checker, the gate exits 3 and hides the other files' results.
- [ ] If the decisions folder doesn't exist yet (ticket 03 owns its index), create it with the short Status, Context, Decision, Consequences format, and add this ticket's record so 03 can index it
- [ ] No Allium agent skills are vendored
- [ ] Before hand-back, rebase onto the current `main`, resolve conflicts in shared files (`uv.lock`, `Justfile`, `ruff.toml`, the hook config, the check sequence) by keeping every gate already on `main`, and re-run `just check`
- [ ] Before hand-back, request an adversarial Codex review of the branch against `main` (the Codex plugin's adversarial-review), then fix or rebut each finding in the hand-back
- [ ] The hand-back shows the gate failing on a spec with a warning, then on an analyse finding, then passing. It also shows annotation output with `GITHUB_ACTIONS=true`
