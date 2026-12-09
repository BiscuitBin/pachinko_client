# 0015: Allium specifications and the `alliumpy` spec gate

## Status

Accepted

## Context

Code alone captures both intentional behaviour and accidental implementation detail, leaving agents and contributors to guess whether an existing edge case or boundary rule is deliberate. For `pachinko-client`, user-visible CLI and library behaviour must be captured in a durable, reviewable specification before implementation changes land, and verified offline in the same check sequence as lint, types, and tests.

`alliumpy` (`3.6.1.post1`) packages the upstream Allium (`3.6.1`) parser, structural checker, and process analyser natively for Python alongside its `alliumpy gate` CLI and in-process `alliumpy.check` / `alliumpy.analyse` API, without external CLI downloads or vendored agent skills. `alliumpy==3.6.1.post1` declares `typer>=0.29.2,<0.30`.

## Decision

- **Specs decide observable behaviour; spec updates come first:** Behavioural specifications live under `docs/specs/` (starting with `docs/specs/client.allium`, which captures only the existing version and help behaviour and contains no pachinko wire behaviour). Specs define observable entities, preconditions, transitions, outcomes, and surfaces rather than implementation details. Any user-visible change updates the relevant `.allium` specification first before implementation and tests change. No Allium agent skills are vendored in the repository.
- **Exact-pinned dev tool with overlapping `typer` range:** `alliumpy==3.6.1.post1` (preserving the `.post1` suffix, since `==3.6.1` does not select it) is an exact-pinned development dependency in `[dependency-groups] dev`, never a runtime dependency. `pachinko-client` keeps its runtime `typer` range overlapping `alliumpy`'s `typer>=0.29.2,<0.30` while both are installed together in development.
- **Offline gate and shared policy threshold:** `just spec-gate` runs `alliumpy gate` offline over `docs/specs/` (or optional passed paths) through `scripts/spec_gate.py`, explicitly passing `--fail-on warning` (`SPEC_FAIL_ON = "warning"`), `--fail-on-findings`, and `--format github` whenever `GITHUB_ACTIONS` is present in the environment (`--format text` when unset). Non-zero exit statuses (including exit `2` when no `.allium` files are found) propagate untouched. `just check` includes `spec-gate`, and a local `prek` hook runs `just spec-gate` (`pass_filenames: false`) whenever a `.allium` file changes.
- **In-process pytest verification:** `tests/test_specs.py` calls `alliumpy.check` and `alliumpy.analyse` in process via the same shared policy in `scripts/spec_gate.py`, verifying non-empty spec file coverage on disk, `status == 0`, empty `stderr`, no diagnostics at or above `SPEC_FAIL_ON` (while allowing `info` diagnostics), no `Finding`s, and failing on `AlliumError`.

## Consequences

- **Typer range coupling during development:** `alliumpy`'s `typer>=0.29.2,<0.30` requirement limits `pachinko-client`'s `typer` range to overlap `<0.30` while both share the development environment; adopting `typer 0.30+` will require upgrading or isolating `alliumpy`.
- **Empty external placeholders fail the gate:** Declaring an unreferenced placeholder such as `external entity X {}` triggers structural warnings (`allium.entity.unused` and `allium.externalEntity.missingSourceHint`), so it fails `--fail-on warning`. External entities must be referenced and paired with a governing specification import rather than left as empty stubs.
- **Checker crash opacity (`exit 3`):** Because `alliumpy.check` and `alliumpy.analyse` check all passed paths in one invocation and raise `AlliumError` if upstream panics or emits non-JSON output, a checker crash in one `.allium` file makes `alliumpy gate` exit `3` and hides the results of all other files in that run.
- **Empty spec directories fail cleanly:** Missing or empty `docs/specs/` cannot pass silently (`alliumpy gate` exits `2`, and the in-process check raises `SpecGateError`).
