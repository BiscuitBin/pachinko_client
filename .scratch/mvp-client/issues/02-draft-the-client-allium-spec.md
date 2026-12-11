# 02: Draft the client's Allium spec

**What to build:** `docs/specs/` describes every MVP library and CLI surface before any of them is implemented. Decision 0015 says specs come first, and the route slices that follow confirm or amend their part of this spec rather than writing it from nothing. The spec covers:

- the library: the client's lifecycle, one action per route with its outcomes and refusals, the result types and the error model that decision 0018 chose;
- the refusal mapping: each wire code and status to its library error or outcome, and each unknown code, outcome or status to its fail-closed error;
- the CLI: one command per route, its input and output, and its exit code for each outcome class;
- the held-lease helper's guarantees: renew cadence, what a failed renew does, a shielded and bounded release on exit, and its structured-concurrency guarantees.

**Constraints:**

- Spec and documentation only. No source, test or tooling change, except a test change that the spec gate needs to keep its strength.
- Do not copy the service's spec (`docs/specs/pachinko.allium` upstream) into this repository. Bootstrap ticket 06 forbade it.
- Do not add empty `external entity` stubs. Decision 0015 records that they fail the gate.
- Do not depend on or copy from biscuit-games-tooling.
- Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 01 (Refine and record the MVP scope), which must be signed off

**Status:** ready-for-agent

## How the spec names service concepts

- [ ] Prove whether `alliumpy` 3.6.1.post1 resolves a cross-file `use` or import, and do not assume it does.
  - Build a throwaway pair of `.allium` files under `ai_tmp/`, one importing an entity from the other, and run `alliumpy gate --fail-on warning` on them.
  - Record the command and its output in the hand-back.
- [ ] Decide how the client spec names the service's concepts (pocket, record, rank, lease, batch, mark, and the outcomes and refusals). The options depend on the proof:
  - with a working import, a minimal local spec of what the client sees on the wire, imported by `client.allium`;
  - without one, plain client-side entities named after the terminology page.

  Record the choice and the proof in a new decision record that follows `docs/decisions/README.md`. Mark 0015 superseded only if the new record changes what 0015 decided.
  - `tests/test_specs.py` (about line 248) requires exactly one decision record whose file name matches `*-allium*.md`. Keep `allium` out of the new record's file name. Otherwise, update that test so that it stays exactly as strict.

## The spec

- [ ] `VersionOnlyLibrarySurface` is replaced by the library surface decision 0018 lists.
  - Each public operation, result and error in 0018's list is modelled in the spec, and the spec models no library operation that 0018 does not list. The hand-back has a table that maps each 0018 name to its spec element.
  - Keep the guarantee that importing the library never loads the CLI's runtime dependencies (decision 0007). It may move to a guarantee of its own.
- [ ] Every route has its outcomes and its refusals. For the lease routes, the refusals are in the order `http-api.md` gives them ("Routes", the paragraph on the order of checks): lease id shape, `lease_not_active`, `lease_not_yours`, then for ack and nack `record_not_held` and `mark_conflict`.
- [ ] The CLI surface has one command per route, with the exit codes decision 0018 chose. The existing version and help guarantees are kept unchanged.
- [ ] The helper's guarantees are stated so that ticket 09 can test each one: cancellation, an exception in the body, a failed renew, the lease ending under the helper, and the bound on release.
- [ ] Spec-first amendment rule: add a short rule to the new record. A slice that diverges from the spec amends the spec first on its own branch, and says so in its hand-back. Each slice ticket repeats this rule.
- [ ] Ticket 03 lands after this one, so for a while `main`'s spec states surfaces that are not implemented yet. A comment near the top of each spec file says which surfaces are specified ahead of implementation, and ticket 10 removes that note.
  - `tests/test_specs.py` (about line 238) requires `client.allium` to start with `-- allium: 3`. Put the note after that line.
  - Confirm that no gate couples the spec to the code today. At the time of writing, `rg VersionOnlyLibrarySurface` finds only `docs/specs/client.allium`.
  - If a gate does couple them, keep it passing without weakening it.
- [ ] `tests/test_specs.py`'s `test_prek_spec_gate_hook_fires_on_allium_commit` copies `docs/specs/` and replaces only `client.allium` with a standalone valid spec. If the spec has more than one file, or `client.allium` imports another, that commit fails the gate. Update the test so that it still proves the hook fails a broken spec and passes a valid one, with the same strength.
- [ ] If the spec is split across files, give each its own surface and keep shared entities in one file. Several later slices edit the spec in parallel, and this keeps their conflicts small.

## Done

- [ ] `just spec-gate` and `just check` pass
- [ ] Commit the draft spec and the new decision record with the import proof. Before asking for sign-off, run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding.
- [ ] Before hand-back, rebase onto the current `main` and re-run `just check`. Then run the `handback` review and fix or rebut each finding.
- [ ] The hand-back has:
  - the review table;
  - the cross-file import proof;
  - a surface-by-surface list that maps each spec item to the ticket that implements it (03–09).
- [ ] The maintainer has signed off the spec. Until then the status is `awaiting sign-off`, and ticket 03 does not start.
- [ ] Fail-then-pass evidence: show the spec gate failing on a deliberate error in the new spec, such as an unreferenced entity, and then passing.
