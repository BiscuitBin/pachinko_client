# MVP client

These tickets take `pachinko-client` from the bootstrap skeleton to an MVP client. The library and the CLI cover every route the `pachinko` service exposes:

- single and batch publish;
- pull and the lease read;
- ack, nack, renew and release;
- `healthz` and `readyz`.

The library also gets a held-lease helper. The work is done as tracer bullets: ticket 03 drives the thinnest route through every layer and owns every shared seam, and each later slice adds one route family end to end.

## Upstream pin

The wire facts quoted in these tickets come from `BiscuitBin/pachinko` branch `quint-spec` at commit `6778e9b` (`6778e9bb353af899382b127a4c20b6610dac58eb`, fetched 2026-12-11). The sources are:

- [`docs/reference/http-api.md`](https://github.com/BiscuitBin/pachinko/blob/6778e9bb353af899382b127a4c20b6610dac58eb/docs/reference/http-api.md), which owns the wire;
- [`docs/decisions/0025-caller-contract.md`](https://github.com/BiscuitBin/pachinko/blob/6778e9bb353af899382b127a4c20b6610dac58eb/docs/decisions/0025-caller-contract.md), decided on 2026-12-07. Its section "The wire" lists its changes. Its lease id has landed (T50); its answers and the pull that claims nothing have not;
- [`docs/decisions/0026-clock-model.md`](https://github.com/BiscuitBin/pachinko/blob/6778e9bb353af899382b127a4c20b6610dac58eb/docs/decisions/0026-clock-model.md), the service's clock, which has landed (T55);
- [`tickets/T60-record-names-and-put-route.md`](https://github.com/BiscuitBin/pachinko/blob/6778e9bb353af899382b127a4c20b6610dac58eb/tickets/T60-record-names-and-put-route.md), the source for the maintainer's T60 ruling of 2026-12-10. That ruling will become decision 0030, which is not written yet. These tickets treat as ruled only what T60's section "The ruling this ticket lands" fixes, and take nothing from the details it leaves open for its step 2. A few router facts come from its sections "Context" and "What exists today", which describe the service as read at upstream `504de39`, not `http-api.md`; the tickets that use them say so.

Ticket 01 records the authoritative pin in a decision record. If that pin differs from `6778e9b`, the record lists every wire fact that changed. **That list wins over the text of tickets 03–10**, including the text of their checkboxes and their fail-then-pass evidence. Where a fact in a checkbox changed, the implementing agent reads the checkbox with the new fact, ticks it on that reading, and names each such checkbox in its hand-back.

### Changed since `1fe682d`, at the pin

These tickets were first written against `1fe682d` (`1fe682d44bc4aa9cb1235b91c4b1e312e8132231`, fetched 2026-12-09). Between it and the pin, upstream landed T50 (0025's lease id), T54 (unknown fields are refused) and T55 (the clock, decision 0026). In `http-api.md`, these facts changed:

| At `1fe682d` | At the pin | Source and `http-api.md` section |
| --- | --- | --- |
| `lease_id` is 32 lower-case hex digits | a 36-character hyphenated lower-case UUIDv7 (`8-4-4-4-12`). Any other shape is 400 `bad_request`, checked first. A 36-character hyphenated lower-case UUID that is not a valid UUIDv7, such as a UUIDv4, passes the shape check and is 409 `lease_not_active` | T50; "Routes" (the check order of a lease route) and "Errors" |
| the lease read carries no `lease_id` | it carries `lease_id` | T50; "Routes" |
| a lost batch is recovered by a pull with `{"limit": 0}`, which returns the lease id | read `lease_id` and the held set from the lease read, or pull with `{"limit": 0}`, which also extends the lease | T50; "Routes" (the paragraph on a lost batch) |
| the server ignores JSON fields a route does not read | every JSON request body refuses an unknown field with 400 `bad_request` naming it, and nothing is applied. On a batch row the message uses serde's 0-based path, such as `records[1].publisher_id`, and no row applies | T54; "Routes", "Batch publish" and "Errors" |
| a batch refusal names its row counted from 1 | a deserialization error (an unknown, missing or wrongly typed field in a row) names `records[n]`, counted from 0. The route's own base64 and size checks still name `row N`, counted from 1 | T54; "Batch publish" |

T55 changes no route shape. Its stamps carry the wall clock's error at the service's start, and they fall behind true time across a host suspend that the monotonic clock does not count (0026, "Open point 7: the source", the ruling on calendar time). This is a fact about the server's clock, not a route.

### Ruled, not landed

These are ruled upstream but are not on the wire at the pin. A later re-pin ticket absorbs them, and ticket 01 decides how the client prepares for them.

| Upstream | Today, at the pin | Once it lands |
| --- | --- | --- |
| T51 (0025, "The wire") | ack and nack answer `{"outcome": "acked"}` or `{"outcome": "nacked"}`; release answers `{"pocket": "queued"}` or `{"pocket": "idle"}` | ack and nack answer `{"expires_at": ...}`, the same for a first mark and a repeat; release answers `{"pocket": ..., "lease_id": ...}` |
| T46 (0025, "The wire") | a pull with a `limit` below 1 and no lease claims a queued pocket and answers an empty batch, or answers `no_pocket` when none is queued | 200 `{"outcome": "nothing_claimed"}` whatever is queued, and nothing is claimed |
| T48 | a rank outside the signed 64-bit range is refused with 400 `bad_request` (T48, "Context"), and on batch publish it refuses the whole batch, because every check precedes any row | no wire change |
| T52 ("Goal": "The wire's statuses, codes and error shape are unchanged") | the error body `{"error": code, "message": text}` and the code-to-status map in `http-api.md`, "Errors" | no wire change |
| T60 (ruled 2026-12-10, decision 0030 to come) | single publish is `PUT /pockets/{pocket_key}/records/{record_key}`, and keys have no rules beyond what the router imposes; the ack and nack body is exactly `consumer_id` and `record_key`, so `pocket_key` is refused (T54) | see below |

T60's ruling, quoted from its section "The ruling this ticket lands":

- **Route:** single publish moves to `PUT /records/{*name}`, and the name is split at its last `/` into `pocket_key` and `record_key`.
- **Key rules:**
  - a `pocket_key` is one or more non-empty `/` segments, and a `record_key` is one non-empty segment, so it has no `/`;
  - the decoded full name, `pocket_key + "/" + record_key`, is at most 1,024 UTF-8 bytes;
  - NUL, CR, LF, and any segment equal to `.` or `..` are refused, and nothing is normalized;
  - on `PUT /records/{*name}`, an encoded slash (`%2F` or `%2f`) in the raw request path is refused.
- **`InvalidRecordName`:** a new named refusal, checked after `RankOutOfRange` and before `EqualRank`. On `POST /records` it answers 400 `bad_request` for a bad row, checked across all rows before any row applies. Its 400 on the new `PUT` is T60's own inference, still to be confirmed.
- **Ack and nack:** the body gains `pocket_key` beside `consumer_id` and `record_key`. Whether it is required, and what a missing, wrong or malformed one answers, are still open.
- **Still open upstream:** the wire check order, what `PUT /records/` answers, whether a key may hold a literal `%2F` after decoding, and how malformed percent escapes are handled.

Decision 0025 and T52 keep the error body `{"error": code, "message": text}` and the code-to-status map. T60 may not: a wrong `pocket_key` on ack or nack could get a new named refusal, and `InvalidRecordName`'s status on the new `PUT` is not confirmed. Ticket 01's "Wire edges" item decides how the client meets a code it does not know.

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
| 11 | [Inline snapshots for the remaining tests](issues/11-inline-snapshots-for-remaining-tests.md) | 04 |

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

1. Fetch the pinned upstream sources into the worktree, so that both reviewers can read them offline. `<sha>` is the full pin from decision 0018, or `6778e9bb353af899382b127a4c20b6610dac58eb` until that record exists. If T60's decision record `docs/decisions/0030-record-names-and-put-route.md` exists at the pin, add it to the loop.

   ```sh
   mkdir -p ai_tmp/upstream
   for p in docs/reference/http-api.md docs/decisions/0025-caller-contract.md \
       docs/decisions/0026-clock-model.md docs/project/terminology.md \
       tickets/T60-record-names-and-put-route.md; do
     gh api "repos/BiscuitBin/pachinko/contents/$p?ref=<sha>" --jq .content \
       | base64 -d >| "ai_tmp/upstream/${p##*/}"
   done
   ```

   When ticket 01 re-pins, also fetch `http-api.md` at the previous pin, this README's `6778e9b`, so reviewers can check the record's change table:

   ```sh
   gh api "repos/BiscuitBin/pachinko/contents/docs/reference/http-api.md?ref=6778e9bb353af899382b127a4c20b6610dac58eb" \
     --jq .content | base64 -d >| ai_tmp/upstream/http-api-previous.md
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
Upstream wire, pinned at <SHA from decision 0018>: `ai_tmp/upstream/http-api.md`. Also read
`ai_tmp/upstream/0025-caller-contract.md` (its lease id has landed in `http-api.md`; its answers
and the pull that claims nothing have not), `ai_tmp/upstream/T60-record-names-and-put-route.md`
(only its section "The ruling this ticket lands" is settled; its "Open details" and "Open points"
are not), `ai_tmp/upstream/0026-clock-model.md`, `ai_tmp/upstream/terminology.md`<, and for a
re-pin `ai_tmp/upstream/http-api-previous.md`>.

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
- **Wire facts:** the upstream wire facts the ticket relied on, each with an `http-api.md` section reference at the pin, and any difference from this README's pin. A fact that `http-api.md` does not state, such as a router edge from T60's "What exists today" or the clock from decision 0026, names the upstream file and section it came from instead, and is listed as a risk, because only `http-api.md` owns the wire.
- **Spec divergence:** any place where the implementation diverged from `docs/specs/`. The spec is amended first, on the same branch (ticket 02's rule).
