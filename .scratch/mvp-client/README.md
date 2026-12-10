# MVP client

These tickets take `pachinko-client` from the bootstrap skeleton to an MVP client. The library and the CLI cover every route the `pachinko` service exposes:

- single and batch publish;
- pull and the lease read;
- ack, nack, renew and release;
- `healthz` and `readyz`.

The library also gets a held-lease helper. The work is done as tracer bullets: ticket 03 drives the thinnest route through every layer and owns every shared seam, and each later slice adds one route family end to end.

## Upstream pin

The wire facts quoted in these tickets come from `BiscuitBin/pachinko` branch `quint-spec` at commit `1fe682d` (`1fe682d44bc4aa9cb1235b91c4b1e312e8132231`, fetched 2026-12-09). The sources are:

- [`docs/reference/http-api.md`](https://github.com/BiscuitBin/pachinko/blob/1fe682d44bc4aa9cb1235b91c4b1e312e8132231/docs/reference/http-api.md), which owns the wire;
- [`docs/decisions/0025-caller-contract.md`](https://github.com/BiscuitBin/pachinko/blob/1fe682d44bc4aa9cb1235b91c4b1e312e8132231/docs/decisions/0025-caller-contract.md), which is decided but has not landed. Its section "The wire" lists the coming changes.

Ticket 01 records the authoritative pin in a decision record. If that pin differs from `1fe682d`, the record lists every wire fact that changed. **That list wins over the text of tickets 03–10**, including the text of their checkboxes and their fail-then-pass evidence. Where a fact in a checkbox changed, the implementing agent reads the checkbox with the new fact, ticks it on that reading, and names each such checkbox in its hand-back.

### Known wire drift

Upstream decision 0025 was decided on 2026-12-07. It lands through upstream tickets T50 (the lease id), T51 (the answers) and T52 (the refusals), together with T46 (the pull that claims nothing) and T48 (the rank range). At `1fe682d` none of it is on the wire. Once it lands, these things change (0025, "The wire", "The lease's id, its sources and its text form" and "Consequences"):

| Today, at `1fe682d` | After 0025 |
| --- | --- |
| `lease_id` is 32 lower-case hex digits | a 36-character hyphenated lower-case UUIDv7. Any other shape is 400 `bad_request`, and a well-formed non-v7 UUID is 409 `lease_not_active` |
| ack and nack answer `{"outcome": "acked"}` or `{"outcome": "nacked"}` | `{"expires_at": ...}`, the same for a first mark and a repeat |
| a pull with `limit` of zero or less and no lease claims a queued pocket and answers an empty batch, or answers `no_pocket` when none is queued | 200 `{"outcome": "nothing_claimed"}` whatever is queued, and nothing is claimed |
| the lease read carries no `lease_id` | it gains a `lease_id` field |
| release answers `{"pocket": "queued"}` or `{"pocket": "idle"}` | `{"pocket": ..., "lease_id": ...}` |

The error body `{"error": code, "message": text}` and the code-to-status map do not change. Ticket 01 decides how the client absorbs this drift.

## Tickets

| # | Ticket | Blocked by |
| --- | --- | --- |
| 01 | [Refine and record the MVP scope](issues/01-refine-and-record-the-mvp-scope.md) | — |
| 02 | [Draft the client's Allium spec](issues/02-draft-the-client-allium-spec.md) | 01 |
| 03 | [Tracer: health and readiness end to end](issues/03-tracer-health-and-readiness-end-to-end.md) | 02 |
| 04 | [Publish one record](issues/04-publish-one-record.md) | 03 |
| 05 | [Pull and read the lease](issues/05-pull-and-read-the-lease.md) | 03 |
| 06 | [Ack and nack](issues/06-ack-and-nack.md) | 05 |
| 07 | [Renew and release](issues/07-renew-and-release.md) | 05 |
| 08 | [Batch publish](issues/08-batch-publish.md) | 04 |
| 09 | [Held-lease helper](issues/09-held-lease-helper.md) | 07 |
| 10 | [MVP close-out](issues/10-mvp-close-out.md) | 06, 08, 09 |

Some tickets can run in parallel: 04 with 05; 06, 07 and 08 with each other; and 09 with 06 and 08. They all add to the same shared files, so each one rebases onto the current `main` before hand-back and keeps every gate already there. The shared files are:

- `docs/specs/`;
- `tach.toml` `[[interfaces]]`, and the stated-exactly configuration block that `tests/test_boundaries.py` compares it with (ticket 03 moves that block out of bootstrap ticket 13);
- `src/pachinko_client/__init__.py` `__all__`;
- `src/pachinko_client/cli.py`;
- the `__all__` assertion and the `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` lists in `scripts/wheel_smoke.py`;
- the interface controls in `tests/test_boundaries.py` and `scripts/check_boundaries.py`, and the `__all__` assertion in `tests/test_api.py`;
- the client module or modules that ticket 03 creates;
- `tests/test_cli.py`, `tests/test_pact.py`, `tests/test_respx2.py` and the Pact and respx2 fixtures;
- `uv.lock`.

To keep conflicts small, each slice puts its own tests in new files named after its route family, such as `tests/test_publish.py`. It touches the shared test files only to extend fixtures, and to update the exact surface assertions and controls its ticket requires.

Decision record numbers: ticket 01 takes `0018`. Any later ticket that adds a record takes the next free number at rebase time and renumbers if it collides.

An accepted decision record is never edited to change what it decided. As `docs/decisions/README.md` says, a ticket that changes a decision adds a new record and marks the old one superseded, with a link to the new one. It also updates, in the same change, any line in `AGENTS.md` or `README.md` that states the old decision.

## Review protocol

Every ticket asks for an adversarial review from two reviewers at two moments:

- **Astra:** Codex CLI, model `gpt-6-astra`.
- **Neon:** `agy`, model `gemini-4-neon-high`.

The two moments are:

1. **`design`:** after the spec slice and the test plan are committed on the ticket's branch, and before any implementation.
2. **`handback`:** after `just check` passes on the rebased branch, and before hand-back. Commit every change first, so `git status --short` prints nothing. The review reads `git diff main...HEAD`, and uncommitted work would escape it.

Both reviewers run read-only. Run these commands from the root of the ticket's worktree. `<name>` is `mvp-<NN>-<moment>`, for example `mvp-03-design`.

1. Fetch the pinned upstream sources into the worktree, so that both reviewers can read them offline. When ticket 01 re-pins, also fetch `http-api.md` at `1fe682d` under another name, so reviewers can check its change table. `<sha>` is the full pin from decision 0018, or `1fe682d44bc4aa9cb1235b91c4b1e312e8132231` until that record exists.

   ```sh
   mkdir -p ai_tmp/upstream
   for f in reference/http-api.md decisions/0025-caller-contract.md project/terminology.md; do
     gh api "repos/BiscuitBin/pachinko/contents/docs/$f?ref=<sha>" --jq .content \
       | base64 -d >| "ai_tmp/upstream/${f##*/}"
   done
   ```

2. Write the prompt: copy the template below to `ai_tmp/reviews/<name>-prompt.md` and fill in the placeholders.
3. Run both reviewers in parallel, and wait for both to finish. Each can take ten minutes or more, so give the shell call a timeout of at least 20 minutes, or run it as a background job.

   ```sh
   n=<name>; r=ai_tmp/reviews
   mkdir -p "$r" && rm -f "$r/$n-astra.md" "$r/$n-astra.log" "$r/$n-neon.md" "$r/$n-neon.err" "$r/$n-before.status"
   snap() { git rev-parse HEAD; git ls-files -s; git diff; git ls-files -z -o --exclude-standard | xargs -0 shasum; }
   neon_preamble="This is a review, not a task to plan: do not write an implementation plan, do not write or edit any file, and do not ask for approval. Your final response is the review itself. Only these shell commands are allowed: git diff, git log, git show, git status, rg, grep, cat, ls, wc, head and tail. Any other command is denied and aborts the review with no output, so prefer your file-viewing and search tools."
   snap > "$r/$n-before.status"
   codex exec -m gpt-6-astra -s read-only -C "$PWD" -o "$PWD/$r/$n-astra.md" - \
     < "$r/$n-prompt.md" > "$r/$n-astra.log" 2>&1 &
   astra=$!
   agy --model gemini-4-neon-high --mode plan \
     --settings '{"permissions":{"allow":["command(git diff)","command(git log)","command(git show)","command(git status)","command(rg)","command(grep)","command(cat)","command(ls)","command(wc)","command(head)","command(tail)"]}}' \
     -p "$(printf '%s\n\n' "$neon_preamble"; cat "$r/$n-prompt.md")" > "$r/$n-neon.md" 2> "$r/$n-neon.err" &
   neon=$!
   astra_rc=0; wait "$astra" || astra_rc=$?
   neon_rc=0; wait "$neon" || neon_rc=$?
   echo "astra exit $astra_rc, neon exit $neon_rc"
   test -s "$r/$n-astra.md" && test -s "$r/$n-neon.md" && echo "both reviews written"
   snap | diff "$r/$n-before.status" - && echo "worktree unchanged"
   ```

   Notes on the commands:
   - **`agy` read-only:** `--mode plan` blocks file writes. The allowlist lets through only read-only commands, so headless `agy` can inspect the branch. Without the allowlist, every shell command is denied and `agy` exits 0 having written nothing. Do not add `sed`, `find` or a bare `git` to the allowlist, because each of them can write.
   - **Neon preamble:** Neon gets an extra paragraph before the shared prompt. It stops `--mode plan` from writing a plan, and it names the allowed commands. Astra does not get it, because with it Astra has stopped after one tool call with an empty review.
   - **`agy` arguments:** put `-p` last. `agy` has no option to set its working folder, so run the block from the worktree root.
   - **Old output files:** the block deletes them first, so a stale review is never mistaken for a new one, and a shell with `noclobber` set does not refuse the redirect.
   - **Exit statuses:** the `|| rc=$?` form records each status without stopping the block under `set -e`, so a failed Astra run never leaves Neon running unattended.
4. Both exit statuses must be 0, and the block must print `both reviews written` and `worktree unchanged`. `snap` compares `HEAD`, the index entries, the unstaged changes and the content of untracked files, not only their status.

   A reviewer can exit 0 and still write an empty review. Neon does this when it is denied a command; Astra has done it after one tool call. In that case:
   - Read the tail of its `.log` or `.err` file.
   - Re-run that one reviewer's command once. First move its old log aside and delete its empty output file, so a `noclobber` shell does not refuse the redirect.
   - If the output is empty again, record both attempts in the hand-back, leave the review box unticked and ask the maintainer how to proceed.
5. Work through every finding from both reviewers. Fix it in a commit, or rebut it with a reason. A finding that would add, drop or re-edge a ticket, or change a decision record the maintainer signed off, goes to the maintainer instead.

The review boxes are ticked only when both output files exist and every finding has a disposition.

### Prompt template

```markdown
You are an adversarial reviewer for `pachinko-client`, a pure-Python anyio client and Typer CLI
for the `pachinko` work queue. Do not edit any file. Read `AGENTS.md`, the ticket
`.scratch/mvp-client/issues/<ticket file>`, `.scratch/mvp-client/README.md`, and the decision
records under `docs/decisions/`.

Moment: <design | handback>.
Review: the branch diff `git diff main...HEAD`<, and these design artefacts: ...>.
Upstream wire, pinned at <SHA from decision 0018>: `ai_tmp/upstream/http-api.md`, with the
coming changes in `ai_tmp/upstream/0025-caller-contract.md`.

Find what is wrong; do not summarise what is right. Focus on:
1. Correctness: behaviour that does not do what the ticket and spec say.
2. Structured concurrency: detached tasks, custom loops, `anyio.run` outside the CLI, cancel
   scopes that leak or swallow cancellation, and missing shielding on cleanup.
3. Wire fidelity: methods, paths, percent-encoding, bodies, statuses, codes and outcomes that
   differ from the pinned `http-api.md`.
4. Spec drift: behaviour in code or tests that `docs/specs/` does not state, or the reverse.
5. Weakened gates: any check, positive control, ban, threshold or config made less strict,
   and any `noqa`, `type: ignore` or `tach-ignore` added without need.
6. Criteria in the ticket that the branch does not meet, or that it meets in name only.

For each finding give: severity (blocker, major, minor), `file:line`, what is wrong, and a
concrete failing scenario. End with the list of ticket criteria you could not verify.
```

## Hand-back

Each hand-back includes these items:

- **Review table:** every finding from both reviews at both moments, each with its reviewer and moment, and marked either *fixed* (with the commit) or *rebutted* (with the reason).
- **Fail-then-pass evidence:** the evidence the ticket asks for, showing the new test or control failing before the change and passing after it.
- **Wire facts:** the upstream wire facts the ticket relied on, each with an `http-api.md` section reference at the pin, and any difference from this README's pin.
- **Spec divergence:** any place where the implementation diverged from `docs/specs/`. The spec is amended first, on the same branch (ticket 02's rule).
