# 01: Refine and record the MVP scope

**What to build:** A decision record, `docs/decisions/0018-mvp-client-scope.md`, settles every open design question in the MVP client. Tickets 02–10 build against it, so each question below needs a decision with a reason, not a list of options. The same change re-pins upstream by SHA and refreshes `docs/terminology.md`.

The maintainer has already decided these points, so the record states them rather than reopening them:

- **Routes:** every route the service exposes. That is single and batch publish, pull, lease read, ack, nack, renew, release, `healthz` and `readyz`.
- **Lease helper:** the library gets a structured-concurrency held-lease helper. The CLI stays one command per route.
- **Verification:** Pact and respx2 only, with no live server. Decision 0008 stands.

The wire facts are in `.scratch/mvp-client/README.md` and in upstream `docs/reference/http-api.md` at the pin.

**Constraints:**

- This ticket changes documentation only: no source, test, spec or tooling changes.
- Do not depend on or copy from biscuit-games-tooling.
- Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** none

**Status:** awaiting sign-off

## Upstream pin and terminology

- [x] The record names the upstream pin. It must be a full 40-character SHA on `BiscuitBin/pachinko` branch `quint-spec`, with the date it was fetched.
  - Keep `6778e9b` (`6778e9bb353af899382b127a4c20b6610dac58eb`) by default. Tickets 03–10 quote its wire in their checkboxes. Re-pin to a newer commit only with the maintainer's agreement, recorded in the hand-back, and then the README's rule applies: the change table wins over every ticket's text.
  - If the pin is not `6778e9b`, diff the whole of upstream `docs/reference/http-api.md` between `6778e9b` and the new pin, not only the facts the README quotes. The record has a table of every wire change in that diff. Each row gives the fact before, the fact after, and the `http-api.md` section. The table may be empty, and the hand-back shows the diff command used. Also re-read the T60 ticket and the decision records at the new pin, and record which rows of the README's "Ruled, not landed" table have landed and what was newly ruled.
- [x] `docs/terminology.md` is refreshed from upstream `docs/project/terminology.md` at the pin. Upstream rewrote that page in `fc568f4` and `b715254`, after our recorded `cccf280`, and changed it again before the pin: **Lease** now says each lease has a unique id that batches and the lease read carry, and **Queue** records the last lease id granted.
  - Update the recorded commit, the domain terms and the words to avoid.
  - Add the wire-level terms the client will name in its API, such as refusal, lease id and consumer id, if upstream defines them.
  - At the pin, upstream defines **Outcome** as a specification term: one trigger firing together with every event its chain emits, committed or rejected as one unit. It also adds **Latest time**, **Due** and **Tick**. Choose the client's word for the wire's `outcome` field, such as a publish or pull outcome, so that it does not clash with upstream's Outcome, and record the choice and the reason. Ticket 02's spec, ticket 03's types and exit-code table, and the public names and docs in tickets 04–10 follow it.
  - List in the hand-back every term that changed meaning or was added, because later tickets name public API after them.

## Decisions the record must make

Each item below needs a decision and a reason. Where it gives an example, the example is a prompt, not the answer.

- [x] **Error model.** Decide how a refusal reaches the caller: typed exceptions per refusal code, returned outcome values, or a split.
  - The split must say where `equal_rank` goes, because it is a 409 refusal on `PUT` but a per-row outcome on batch publish.
  - Pull's `no_pocket` and the lease read's 204 are data, not refusals (`http-api.md`, "Routes"); say what type each becomes.
- [x] **Wire edges.** Decide how each of these is handled:
  - an unknown refusal code, a known code at a status the "Errors" table does not give it, an unknown outcome or pocket value, a body that is not the expected JSON, and an unexpected status. Say whether the client fails closed with a typed error.
  - 408 `request_timeout` and 503 `not_ready`. The MVP does not retry automatically. The record says, per route, what a retry after a 408 does and whether it is safe. It links `http-api.md` "Request timeout" and "Shutdown".
    - Upstream promises safe retry only for publish.
    - A pull answered 408 loses its batch. Decide whether the client reports this with a distinct error.
    - A release retried after the first was applied answers `lease_not_active`, and the pocket's fate is lost.
  - transport errors (connect, read, write, pool and timeout) and how they map to the error model.
  - keys and consumer ids that contain `/`, `%`, spaces or non-ASCII text, or that are exactly `.` or `..`. Say how they are percent-encoded in the path. `.` and `..` are unreserved, so URL normalization would remove them unless they are encoded or refused.
    - At the pin, a `/` in a key travels in its path segment as `%2F`: the router matches the encoded path, and the service decodes each segment after the match. The service's own HTTP test sends a `pocket_key` holding `/` as `%2F` (T60, "What exists today", read at upstream `504de39`; `http-api.md` does not say).
    - T60's ruled key rules are an input to the decision on client-side key checks (README, "Ruled, not landed"). A `pocket_key` is one or more non-empty `/` segments, and a `record_key` is one non-empty segment with no `/`. The decoded full name is at most 1,024 UTF-8 bytes. NUL, CR, LF, `.` and `..` segments are refused, and so is a raw `%2F` or `%2f` on the new route. Apart from the router's 404 for an empty `record_key` on the single `PUT`, none of these rules is enforced at the pin. Decide whether the client checks any of them before T60 lands, and say why. A check the server does not make yet would refuse keys the service accepts today.
  - empty values: whether an empty pocket key, record key, consumer id or lease id is refused on the client. In a path it would leave an empty segment, and in a JSON body (batch publish, and the lease actions' `consumer_id`) it would reach the service.
    - At the pin, a single `PUT` with an empty `record_key` gets an empty 404 from the router, while an empty `pocket_key` is accepted. Batch publish accepts both empty keys (T60, "Context", read at upstream `504de39`). T60 rules that neither key may be empty (T60, "The ruling this ticket lands").
  - URL length: the service answers 414 URI Too Long to a request target over 65,534 bytes, encoded (T60, "Context"). The client rarely gets that far: `httpx2` raises `httpx2.InvalidURL`, which is not an `httpx2.HTTPError`, when it builds a request whose full URL is over 65,536 characters, before anything is sent. Decide how that error reaches the caller on every route that puts a key, consumer id or lease id in the path, and whether the client checks the length itself first.
  - exact request bodies: every JSON request body at the pin refuses an unknown field with 400 `bad_request` (T54). The client sends exactly the fields each route reads and nothing else. That includes forward-compatible fields: before T60 lands, sending `pocket_key` on ack or nack is refused.
  - rank range: decide whether the client refuses a rank outside the signed 64-bit range before sending it.
  - payloads: bytes in, standard base64 with padding on the wire, bytes out.
  - the lease id: decide whether the client treats it as an opaque string or checks its shape. At the pin its shape is known: a 36-character hyphenated lower-case UUIDv7 (`8-4-4-4-12`). Any other shape answers 400 `bad_request`, checked before anything else. An id of that shape that is not a valid UUIDv7, such as a lower-case hyphenated UUIDv4, passes the service's shape check and answers 409 `lease_not_active`. If the client checks the shape, say whether it checks the version too. A client that refuses a non-v7 UUID turns the service's 409 into a client-side error.
  - pull `limit`: whether the client refuses a negative limit. `limit: 0` must stay sendable: it is one of the two lost-batch recovery paths below, and it is what a pull under a lease uses to extend the lease without taking records.
  - the shared wire codecs that ticket 03 builds for every later slice: the path-segment encoder, payload base64, the rank range, and the lease-id type.
- [x] **Response validation and result types.** For each route, give the result type's fields, and decide how each of these is handled. Later tickets test them against this record.
  - `healthz`: a 200 whose body is not `ok`. `readyz`: whether 503 `not_ready` is a result value or the shared `not_ready` error, and a 204 that carries a body;
  - an unknown `outcome` value on publish or pull, an unknown `mark` on the lease read, and an unknown `pocket` value on release;
  - a 204 that carries a body, and a 200 with an empty body, on the lease read;
  - an extra field the client does not know, such as `lease_id` on release once T51 lands. At the pin, `lease_id` on the lease read is expected, not extra, and a lease read without it is malformed;
  - ack and nack answering `expires_at` in place of `outcome`, the T51 shape;
  - batch publish: an empty row list, and a response whose outcome count differs from the row count;
  - refusal messages: whether the client ever parses `message`, for example the row a batch refusal names, or only passes it through. At the pin a batch refusal names its row two ways: `records[n]`, counted from 0, for a deserialization error, and `row N`, counted from 1, for the base64 and size checks.
- [x] **Client lifecycle.** Decide the async context manager that owns one `httpx2.AsyncClient`, and record:
  - the base URL, and how it is validated and normalized (scheme, trailing slash, any path prefix);
  - the default timeouts and how to override them;
  - `trust_env` and proxy behaviour. The Pact proxy test in `tests/test_pact.py` must keep passing through the real client, so the client must not route loopback requests through an environment proxy;
  - whether a caller can pass in its own `httpx2.AsyncClient`;
  - what using the client after it is closed does.
- [x] **Public API names.** List each public name: the client class, one method per route, the input types (such as a batch publish row), the result types, the error types, and the held-lease helper with whatever it yields. Use the terminology page, and do not use the words it says to avoid.
- [x] **CLI conventions.** Decide each of these:
  - **Base URL:** from an option, an environment variable, or both, and which wins. Say what happens when it is missing.
  - **Payload input:** `-` for stdin is required and must be binary-safe. Decide whether an argument or a file path is also accepted.
  - **Output:** JSON on stdout for every route command, and how a payload is printed. The existing `--version`, `version` and `--help` output does not change.
  - **Exit codes:** one per refusal class, distinct from Typer's 2 for usage errors and distinct for transport failures. Also give the exit code for each data outcome that is not plain success: not ready, `no_pocket`, no lease, and a batch publish with `equal_rank` rows.
  - **Errors:** what a refusal, a transport failure or a missing base URL prints, and on which stream.
  - **Shared options:** which options every route command shares, such as the base URL, and whether there is an output-format option.
  - **Batch publish rows:** the input format. The route takes one JSON request, so one command sends one request. Say whether rows are read incrementally or all at once, and whether a row cap is checked on the client.
  - **Commands:** the name of each command. This includes how readiness is reached: a `health` command with a flag, or a separate command.
- [x] **Held-lease helper.** Decide each of these:
  - **Task group:** decision 0012 requires every task to live in a task group the caller owns. Decide whether the helper takes the caller's task group or opens its own inside the `async with`. Explain why the choice satisfies 0012. If it does not, this record supersedes 0012 as `docs/decisions/README.md` says, and the same change updates the structured-concurrency line in `AGENTS.md`. Either way, every task the helper starts must have finished when the `async with` exits, and the helper never cancels a task it did not start. Cancelling the body through a cancel scope around it is allowed, because the body is what the helper wraps.
  - **Renew cadence:** the client sees only `expires_at` on the server's clock and does not know the lease TTL or the clock offset. Decide how the interval is chosen and how it is injected (an interval or a clock), so that tests can drive it.
  - **Failed renew:** what happens when a renew fails, distinguishing a refusal (`lease_not_active`, `lease_not_yours`) from a transport error or a 408. The plan proposes that a refusal cancels the body with a typed error; adopt it or give the reason for another choice. Decide:
    - whether the body is cancelled, and what typed error the caller sees;
    - whether a release is still sent after a refusal;
    - how an `ExceptionGroup` from the task group is presented, both for a renew failure and for an exception the body raised;
    - which exception wins when the body and the renew or the release both fail.
    - Renew is idempotent, so the helper may try it again on a transport error or a 408. Decide whether it does. If it does, say how many times and within what bound, and state this as the one exception to the MVP's no-automatic-retry rule.
  - **Release on exit:** the release is shielded from cancellation and bounded by a timeout. Decide the bound, and what happens when the release fails or times out.
  - **Lost-batch recovery:** decide whether the helper or the caller recovers a batch lost to a 408 or a disconnect, and how (`http-api.md`, "Routes", the paragraph on a lost batch). At the pin there are two ways:
    - the lease read returns `lease_id` and the held set, and does not extend the lease;
    - a pull with `{"limit": 0}` returns the lease id and extends the lease. If the lease has already lapsed, it claims a queued pocket under a new lease, where the lease read would answer 204. Once T46 lands, it answers `nothing_claimed` when there is no lease, instead of claiming a pocket.

    Weigh the two, and say which one the client uses or documents.
  - **Pulls and acks:** whether the helper pulls, or only holds a lease that the caller's pull created. Also decide what the `async with` yields, and whether it offers ack and nack on what it yields. Ticket 09 is blocked only by ticket 07. If the helper offers ack or nack, say in the hand-back that ticket 09 also needs ticket 06, so the maintainer can add that edge before ticket 09 starts.
- [x] **Drift policy.** Decide how the client absorbs the changes in the README's "Ruled, not landed" table: T51's answers, T46's `nothing_claimed` and T60's route, key rules, `InvalidRecordName` and `pocket_key` on ack and nack. At minimum, the client builds against one pinned SHA, a re-pin happens only through a ticket, and that ticket updates the record, the spec and the Pact interactions together.
  - Decide whether the ack and nack methods take a pocket key in their signature now, ahead of the wire, or only when T60 lands. Either way, the MVP does not send `pocket_key` until the wire takes it (T54), and T60 has not settled whether it will be required.
- [x] **Out of scope.** The record lists, with a reason for each:
  - authentication and TLS settings beyond what `httpx2` does by default;
  - a sync API;
  - automatic retry, apart from any renew retry inside the helper that the decision above allows;
  - reading superseded records and dead letters, which no route exposes;
  - provider verification of the pact files.

## Done

- [x] The record follows the format in `docs/decisions/README.md`, and is added to the index there
- [x] `just check` passes
- [x] Commit the draft record and the refreshed `docs/terminology.md`. Then, before asking for sign-off, run the `design` review in `.scratch/mvp-client/README.md`. Fix or rebut each finding.
- [x] Before hand-back, rebase onto the current `main` and re-run `just check`. Then run the `handback` review and fix or rebut each finding.
- [x] Fail-then-pass evidence in the hand-back: the record is added to the index in `docs/decisions/README.md` last. `just check` (its link check) fails on a draft index row that points at a misspelled record file name, then passes once the name is fixed. No other check applies, because the ticket changes no behaviour.
- [x] The hand-back has the review table, the terminology changes and the pin. It asks the maintainer to sign off the record.
- [ ] The maintainer has signed off the record. Until then the status is `awaiting sign-off`, and ticket 02 does not start.

## Hand-back

### Upstream pin and wire change table

- **Authoritative pin:** `BiscuitBin/pachinko`, branch `quint-spec`, commit `2df967e4149c31a71b515d55093835d84905494e` (`2df967e`), fetched `2026-12-11`.
- **Maintainer agreement to re-pin:** On `2026-12-11`, the maintainer ruled to re-pin from [`.scratch/mvp-client/README.md`](../README.md)'s `6778e9bb353af899382b127a4c20b6610dac58eb` (`6778e9b`) to `2df967e` because upstream T51 had merged as PR #93 (`2df967e`) after `6778e9b`.
- **Diff command:** With old (`6778e9bb353af899382b127a4c20b6610dac58eb`) and new (`2df967e4149c31a71b515d55093835d84905494e`) `docs/reference/http-api.md` fetched by `gh api "repos/BiscuitBin/pachinko/contents/docs/reference/http-api.md?ref=<sha>"`:

```sh
diff -u ai_tmp/upstream/http-api-previous.md ai_tmp/upstream/http-api.md
```

- **Wire change table:** Recorded in full in [docs/decisions/0018-mvp-client-scope.md](../../../docs/decisions/0018-mvp-client-scope.md) (Section 1, "Wire diff in `http-api.md` (`6778e9b` to `2df967e`)"), covering `ack`/`nack` answering `200 {"expires_at": <ms>}`, the repeat-mark wording ("nothing in the answer tells a repeat from a first mark", and `expires_at` may repeat), and `release` answering `200 {"pocket": "queued" | "idle", "lease_id": "<uuidv7>"}`.
- **Status of README's "Ruled, not landed" items at `2df967e`:**
  - **Landed:** T51 (PR #93). T51's other rulings concern only upstream's library, model, and double; nothing new was ruled about the wire between `6778e9b` and `2df967e`.
  - **Not landed:** T46 (`nothing_claimed`), T48 (rank bound; no wire change), T52 (refusals; no wire change), and T60 (`PUT /records/{*name}`, key rules, `InvalidRecordName`, `pocket_key` on ack/nack). Both `tickets/T60-record-names-and-put-route.md` and `docs/decisions/0025-caller-contract.md` are unchanged between `6778e9b` and `2df967e`, and `docs/decisions/0030-record-names-and-put-route.md` does not exist at `2df967e`.
- **Ticket 01 bullets read under the new pin:**
  - **Response validation:** `lease_id` on `release` is now expected/required (a release reply without it fails closed with `ProtocolError`); `ack` and `nack` answering `{"expires_at": <int>}` is now the pinned shape (the pre-T51 `{"outcome": "acked" | "nacked"}` is now malformed and fails closed with `ProtocolError`).
  - **Drift policy:** T51 is already absorbed at `2df967e`.
  - **Wire edges (release retry):** A release retried after the first applied still answers `409 lease_not_active`, losing the pocket's `PocketFate` (the caller already knows `lease_id`).
- **Branch base:** `main` has not moved since this branch was cut (`39c30b7`), so nothing was merged or rebased.

### Terminology changes

[docs/terminology.md](../../../docs/terminology.md) was refreshed in commit `d155401` from upstream `cccf280` to `2df967e4149c31a71b515d55093835d84905494e`:

- **Domain terms whose meaning changed:**
  - **Lease:** now specifies a unique, never-reused lease id carried on batches, the lease read, and release's answer (previously mentioned batches only).
  - **Batch:** now includes `expires_at` alongside the lease, pocket key, and zero or more records.
  - **Held set:** now explicitly notes the lease read shows it and ending the lease by release or **lapse** (previously "expiry") reconciles it.
  - **Consumer:** explicitly distinguished from the library's **caller**, with "holder" added to words to avoid.
- **Domain terms added from upstream (`docs/project/terminology.md`, "The domain" at `2df967e`):**
  - **Superseded record**
  - **Queued, leased, idle, parked** (pocket states)
  - **Queued, held** (record states)
  - **Deferred**
  - **Queue** (records the last lease id granted; avoid "topic")
  - **Position** (avoid "timestamp" for queue ordering)
  - **Pocket order, the pocket's records** (avoid "primary queue", "secondary queue")
  - **Latest time** (`queue.latest`)
  - **Due** (`expires_at <= at`; avoid "overdue" alone)
  - **Tick**
  - **Outcome** (upstream specification term for one trigger firing plus its event chain; avoid bare "outcome" for wire replies)
  - **Publish outcome** (`PublishOutcome`: `created`, `new_key`, `superseded`, `stale`; excludes `equal_rank`)
  - **Pocket fate** (`PocketFate`: `queued`, `idle`)
- **Wire and client terms added:**
  - From upstream `docs/project/terminology.md` ("The repository"): **Service** (avoid "server", "daemon", "app") and **Caller** (Python code calling `pachinko_client`, distinct from **Consumer**).
  - From upstream `docs/reference/http-api.md` ("Routes" and "Errors"): **Refusal**, **Lease id**, **Consumer id**, **Pocket key**, **Record key**.
  - Coined by `pachinko-client` to avoid clashing with upstream's **Outcome** and cover gaps outside upstream's `PublishOutcome`: **Batch publish outcome** (`BatchPublishOutcome`, extending publish outcome with `equal_rank` for `POST /records` rows) and **Pull result** (`PullResult = Batch | NoPocket`, avoiding bare `Outcome` and leaving room for T46's `NothingClaimed`).
- **Words to avoid expanded:** added "primary-queue entry" (Pocket), "event" (Record), "version" for rank (Rank), "value" (Payload), "duel"/"dedupe" (Supersede), "dropped" (Superseded record), "holder"/"caller" for the domain party (Consumer), "record state" for mark (Mark), "topic" (Queue), "timestamp" for ordering (Position), "primary queue"/"secondary queue" (Pocket order / the pocket's records), "overdue" alone (Due), "server"/"daemon"/"app" (Service), and bare "outcome" (use Publish outcome, Batch publish outcome, Pull result, or Pocket fate).

### Review tables

#### Design review (`design` moment, reviewed at `92accac`)

| ID | Reviewer | Moment | Severity | Finding | Disposition |
| --- | --- | --- | --- | --- | --- |
| A1 | Astra | design | major | Renew retry lacked a guaranteed finite bound (`ClientTimeout(read=None)`, supplied `http_client`, or trickling reads bypass per-read `httpx2` timeouts) | Fixed in `d2a5ca2` (finite `anyio` deadline), refined in `8054f00` (F1) to per-attempt `renew_attempt_timeout = 10.0 s`, and updated in `e1d77e7` (CR2) with growing retry delays |
| A2 | Astra | design | major | Outer cancellation arriving during shielded release after normal body return is not delivered when the shield exits | Fixed in `d2a5ca2` (`await anyio.lowlevel.checkpoint_if_cancelled()` after shield), then refined in `8054f00` per F2 so `body_exc` is not replaced |
| A3 | Astra | design | major | Supplied `httpx2.AsyncClient(follow_redirects=True)` could follow `307` and repeat a `PUT` | Fixed in `d2a5ca2` (`follow_redirects=False` passed on every request for both owned and supplied clients) |
| A4 | Astra | design | major | Fatal-renew enumeration omitted `BodyTooLargeError`, reachable on `renew` | Fixed in `d2a5ca2` (exhaustive rule: every non-retryable `PachinkoError` is fatal immediately), then broadened in `e1d77e7` (HA2/CR4) to every non-retryable `Exception` |
| N1 | Neon | design | blocker (as filed) | Claimed startup cancellation in `__aenter__` could leak `_renew_loop` and unsupported `asyncio` `start_soon` pre-start deadlock claim | Rebutted as filed; guardrail recorded in `d2a5ca2`. Manager probes across cancellation at 7 points, two loop variants, and both backends (`anyio 4.16.0`, `trio 0.35.0`) did not reproduce the leak (whenever `task_group.start` raised `Cancelled`, the task had already finished; `start_soon` also ran `finally` on both backends). Recorded the exact safety rule (no `await`/checkpoint between `start` returning and entering the `try`/`body_scope`; propagate `start` errors without waiting on `renew_done` or releasing) and replaced the unsupported deadlock rationale |
| N2 | Neon | design | major | `tach.toml` `expose` listed `ClientClosedError` and inline-read result types that `cli.py` would not use at runtime, conflicting with Ruff `F401` and exact-import controls | Fixed in `d2a5ca2` (narrowed `expose` to runtime-used symbols and added a `Runtime use in cli.py` column; extended in `e1d77e7` per CR6 with per-ticket `encode_payload`/`decode_payload`) |
| N3 | Neon | design | major | `PublishRecord` field names, order, types, and validation point were missing | Fixed in `d2a5ca2` (`PublishRecord(pocket_key: str, record_key: str, rank: int, payload: bytes)` validating in `__post_init__`, plus non-empty/type check in `publish_batch`) |
| N4a | Neon | design | major | `hold_lease` did not define `initial_expires_at` valid values or reject `bool`/`float` on numeric parameters | Fixed in `d2a5ca2` (added Section 8 parameter validation table rejecting `bool` on all numeric parameters and `float` on `initial_expires_at` and integer fields, requiring `>= 0` for `expires_at`) |
| N4b | Neon | design | major | Pinned service accepts empty keys from other publishers, so rejecting `""` on `Batch`/`Lease` decode or `ack`/`nack` `record_key` would discard held batches or make records impossible to settle | Fixed in `d2a5ca2` (`Batch`/`Lease` decode accepts any `str` including `""`, and `ack`/`nack` allow `""` for JSON `record_key` via `validate_identifier(..., allow_empty=True)`, while publish/consumer/lease ids still refuse `""`) |
| N5 | Neon | design | major | (a) Owned vs. supplied client URL-length limit differed (`route_path` vs. full URL); (b) closed supplied `httpx2.AsyncClient` raises bare `RuntimeError` | Fixed in `d2a5ca2` ((a) documented both limits explicitly in Sections 4 and 6; (b) mapped closed supplied client via `is_closed` at entry and before/during requests to `ClientClosedError`) |
| N6 | Neon | design | minor | Fatal-renew enumeration omitted `BodyTooLargeError` | Fixed in `d2a5ca2` together with A4 (exhaustive non-retryable rule naming `BodyTooLargeError`) |
| N7 | Neon | design | minor | CLI lacked stream, format, and exit code for unreadable files, malformed batch lines, and exit `1` | Fixed in `d2a5ca2` (missing/directory/unreadable files and malformed batch lines print `invalid_argument` JSON on stderr and exit `2`; exit `1` prints `internal_error` JSON on stderr) |
| N8 | Neon | design | minor | Missing links to `http-api.md` "Request timeout" and "Shutdown", and `ack`/`nack` retry ambiguity on `lease_not_active` | Fixed in `d2a5ca2` (added pinned links to both anchors and stated that `409 lease_not_active` on ack/nack retry does not tell whether the first mark applied before the lease ended) |

#### Manager findings and follow-ups (`design` moment)

| ID | Reviewer | Moment | Severity | Finding | Disposition |
| --- | --- | --- | --- | --- | --- |
| M1 | Manager | design | major | "Zero `ExceptionGroup` wrapping" holds only at `async with hold_lease`; any exception escaping the caller's enclosing `task_group` is wrapped in an `ExceptionGroup` on both backends | Fixed in `d2a5ca2` (stated plainly in Section 8 and Consequences with both caller patterns: catch inside `tg` or `except*` outside `tg`) |
| M2 | Manager | design | minor | Behaviour when caller is already cancelled on entry to `hold_lease` was unstated | Fixed in `d2a5ca2` (stated explicitly in Section 8 step 3: `task_group.start` raises `Cancelled`, body and `__aexit__` do not run, no release is sent, lease lapses on its own) |
| M3 | Manager | design | major | First renew runs after `renew_interval` (`30 s`), so a lease recovered via `get_lease` (which does not extend it) could lapse before the first renew | Fixed in `d2a5ca2` (kept first renew after `renew_interval` for fresh pulls and required callers recovering via `get_lease` to call `renew` before entering `hold_lease`, shown in a concrete code example) |
| M4 | Manager | design | minor | `HealthStatus.ok: bool` could only ever be `True` because every other `healthz` reply raises `ProtocolError` | Fixed in `d2a5ca2` (typed as `HealthStatus(ok: Literal[True] = True)` with rationale in Section 5) |
| F1 | Manager | design (follow-up on A1) | major | Single `15 s` cycle timeout was shorter than the `35 s` read timeout and `30 s` service `408`, starving retries on a single stall | Fixed in `8054f00` (replaced `renew_cycle_timeout` with per-attempt `renew_attempt_timeout = 10.0 s` that is retryable on expiry; derived cycle bound and `300 s` TTL arithmetic across Sections 3, 7, and 8) |
| F2 | Manager | design (follow-up on A2) | major | Running `checkpoint_if_cancelled()` before re-raising `body_exc` allowed late outer cancellation during cleanup to discard a real exception from the body | Fixed in `8054f00` (skip `checkpoint_if_cancelled()` when the body raised a non-cancellation exception so `body_exc` reaches the caller unchanged; run `checkpoint_if_cancelled()` after shielded cleanup only on normal return or `body_scope` cancellation; aligned Section 8 step 8 and the precedence table) |

#### Hand-back review (`handback` moment, reviewed at `ee1082a`)

Neon's first `handback` run exited `0` with an empty review because it attempted a command outside the read-only allowlist; its one permitted re-run, with an added line instructing it not to run scripts, completed cleanly.

| ID | Reviewer | Moment | Severity | Finding | Disposition |
| --- | --- | --- | --- | --- | --- |
| HA1 | Astra | handback | major | `PachinkoClient.__aexit__` closed the owned client under a shield with no `checkpoint_if_cancelled()` afterwards, losing late outer cancellation or `fail_after` deadlines | Fixed in `e1d77e7` (same rule as `hold_lease` in Section 6: call `await anyio.lowlevel.checkpoint_if_cancelled()` after shielded close when `exc_type is None`, skip when the body raised) |
| HA2 | Astra | handback | major | A response hook on a supplied `http_client` can raise `httpx2.HTTPStatusError` (not a `RequestError`) or any `Exception`, bypassing mapping and escaping `_renew_loop` into `task_group` | Fixed in `e1d77e7` (mapped `httpx2.HTTPStatusError` to `ProtocolError`, corrected Section 4's `HTTPStatusError` claim, changed `LeaseLostError.cause` to `Exception`, and made `_renew_loop` catch any non-retryable `Exception` as fatal `LeaseLostError` so it never raises into `task_group`) |
| HA3 | Astra | handback | minor | `base64.b64decode("YWJj=", validate=True)` succeeds on Python 3.11.15 and raises on Python 3.14.8 / 3.15.0 | Fixed in `e1d77e7` (specified version-independent canonical check in Section 4: ASCII `str`, `len % 4 == 0`, `b64decode(..., validate=True)`, and re-encode comparison) |
| HN1 | Neon | handback | major | `hold_lease` (10 args), `ack`/`nack` (6 args), and `publish` (8 args) violated `ruff.toml` `PLR0913` / `PLR0917` (limit 5) | Fixed in `e1d77e7` (grouped helper settings into 5-field frozen `LeaseHoldPolicy` so `hold_lease` takes 5 args; moved shared CLI options onto root `@app.callback()` stored in `typer.Context.obj` without importing `click`; narrowed `publish` to one `--payload-file` option; added parameter-count tables for every library method and CLI command proving all are `<= 5`) |
| HN2 | Neon | handback | minor | `re.match` with `^...$` matches a valid `LeaseId` followed by a trailing newline | Fixed in `e1d77e7` (required `re.fullmatch` and explicitly forbade `re.match` with `^...$` in Section 4) |
| HN3 | Neon | handback | minor | Did not state whether `ClientTimeout` and the new policy dataclass validate on construction | Fixed in `e1d77e7` (both `ClientTimeout` and `LeaseHoldPolicy` validate every field in `__post_init__`, raising `InvalidArgumentError`, recorded in Sections 6 and 8) |
| HN4 | Neon | handback | minor | Same as HA1 (`PachinkoClient.__aexit__` shielded close missing `checkpoint_if_cancelled()`) | Fixed in `e1d77e7` together with HA1 |
| HN5 | Neon | handback | minor | Hand-back should state that `main` has not moved (nothing merged or rebased) and remove the README's standing rebase policy from the stale-text list | Fixed in `59f5ba5b76501a29c46ff6c9c843a83b877a03bf` (stated `main` has not moved since `39c30b7` and removed `.scratch/mvp-client/README.md` line 78 from the stale-text list) |
| CR1 | code-review skill | handback | major | Lost-batch recovery example put `client.renew(...)` outside `try:`, so an already-lapsed lease raised `LeaseNotActiveError` out of `task_group` and cancelled siblings; `LeaseReleaseError` was also unhandled | Fixed in `e1d77e7` (moved `client.renew(...)` inside `try:` in Section 8's example, catching `LeaseNotActiveError`, `LeaseLostError`, and `LeaseReleaseError` inside `tg`) |
| CR2 | code-review skill | handback | major | Three attempts 1 s apart exhaust in ~2 s on fast `ConnectError`, abandoning a lease during a brief blip with ~268 s left | Fixed in `e1d77e7` (replaced fixed retries with `LeaseHoldPolicy.renew_retry_delays = (1.0, 2.0, 4.0, 8.0, 16.0)` — 5 retries / 6 attempts, 31 s total backoff, 91 s worst-case cycle bound, 121 s total after 30 s interval against the 300 s default TTL) |
| CR3 | code-review skill | handback | major | Pull transport failures (client read timeout, disconnect) lose the batch identically to `408`, and the retry table omitted transport failures across routes | Fixed in `e1d77e7` (stated the recover-first rule for both `PullTimeoutError` (`408`, exit `31`) and `TransportError`/`TransportTimeoutError` (exits `10`/`11`) on `pull` in Sections 3, 4, 8, and 9, and expanded Section 4's retry table to cover both `408` and transport failures for all 10 routes) |
| CR4 | code-review skill | handback | major | Same as HA2 (`httpx2.HTTPStatusError` and arbitrary hook exceptions in supplied `http_client` and `_renew_loop`) | Fixed in `e1d77e7` together with HA2 |
| CR5 | code-review skill | handback | minor | Same as HN2 (`re.match` trailing newline on `LeaseId`) | Fixed in `e1d77e7` together with HN2 |
| CR6 | code-review skill | handback | major | CLI `publish-batch`, `pull`, and `lease` needed the shared base64 codec without a second copy, and `decode_payload` raised `ProtocolError` where CLI needs `invalid_argument` | Fixed in `e1d77e7` (made `encode_payload` and `decode_payload` public in `__all__` from ticket 03, raising `InvalidArgumentError` on bad input so wire decoders wrap it into `ProtocolError` and CLI uses it directly; exposed in `tach.toml` in ticket 05 for `encode_payload` and ticket 08 for `decode_payload`) |
| CR7 | code-review skill | handback | major | Supplied `http_client` silently kept `httpx2`'s 5 s read timeout, masking service `408`s | Fixed in `e1d77e7` (allowed combining `timeout` with `http_client` and required passing `ClientTimeout` per request on supplied clients too; only `trust_env` stays incompatible with `http_client`) |
| CR8 | code-review skill | handback | major | Cancelling the caller's `task_group` stopped `_renew_loop` silently while a body inside a shielded scope kept draining work | Fixed in `e1d77e7` (set `renew_scope.shield = True` synchronously immediately after `task_group.start` returns with no checkpoint in between — noting that setting `shield=True` before `start` hangs on startup cancellation — so renewals continue through shielded drains and end only via `__aexit__`) |
| CR9 | code-review skill | handback | major | Calling `client.release` inside the body triggered `LeaseReleaseError` on exit while `hold_lease` discarded its own `ReleaseResult`, hiding `PocketFate` | Fixed in `e1d77e7` (added read-only `HeldLease.release_result: ReleaseResult \| None` populated after successful exit release, documented that the body must not call `client.release` on a held lease and exact failure behaviour if it does, without adding any method to `HeldLease`) |

#### Manager findings (`handback` follow-up)

| ID | Reviewer | Moment | Severity | Finding | Disposition |
| --- | --- | --- | --- | --- | --- |
| R1 | Manager | handback | minor | Exit release caught only `PachinkoError`, so an arbitrary `Exception` from a caller-supplied `http_client` hook could replace `body_exc` or escape raw against the precedence table | Fixed in `70978f5` (caught any `Exception` from exit release into `LeaseReleaseError`, typed `LeaseReleaseError.cause` as `Exception \| None`, and aligned Section 4's hook mapping) |
| R2 | Manager | handback | minor | Section 9 stated `--help` stayed unchanged even though shared root options and route commands are added | Fixed in `70978f5` (kept `--version` and `version` output unchanged and stated that `docs/specs/client.allium` guarantees — `HelpContent`, `UnknownCommandErrorContent`, and `ColourOptOut` — still hold while `--help` also lists the new shared root options and route commands) |
| G1 | Manager | handback | minor | Pull recover-first rule named `PullTimeoutError` and `TransportError` only, omitting `ProtocolError` (exit `12`), which can also hide a granted batch (e.g., proxy `502`/`504` after apply or malformed `200` batch body) | Fixed in `5d86051a8331eb44a1de1f76b5dc06033c39323e` (added `ProtocolError` / exit `12` to the pull recover-first rule across Sections 3, 4, 8, 9, and Consequences) |
| G2 | Manager | handback | minor | Section 9 implied the CLI referenced `DEFAULT_TIMEOUT` when `--timeout` is omitted, even though `DEFAULT_TIMEOUT` is not exposed to `cli.py` and `PachinkoClient` no longer accepts `timeout=None` | Fixed in `5d86051a8331eb44a1de1f76b5dc06033c39323e` (specified in Section 9 that when `--timeout` is omitted the CLI omits the `timeout` argument altogether when constructing `PachinkoClient`) |
| G3 | Manager | handback | minor | Section 4's retry table labeled publish retry safety as an "upstream guarantee" for transport failures too, whereas `http-api.md` guarantees publish retry safety for `408` and transport-failure retry safety is inferred from "Request timeout" and "Shutdown" | Fixed in `5d86051a8331eb44a1de1f76b5dc06033c39323e` (distinguished upstream's `408` guarantee from this record's inference for transport failures in both publish rows of Section 4's retry table) |

### Fail-then-pass evidence

- **Fail — commit `cf7e4a3` (deliberately misspelled index target `0018-mvp-client-scpoe.md` in `docs/decisions/README.md`), `just check` exit `1` (worktree path prefix shortened to `...`):**

```text
lychee (offline links)...................................................Failed
[ERROR] file:///.../docs/decisions/0018-mvp-client-scpoe.md (at 54:3) | File not found. Check if file exists and path is correct
check: step 'lint' failed with exit code 1
```

- **Pass — commit `ee1082a` (which contains `74d881d`'s fix to `docs/decisions/README.md`), `just check` exit `0`:**

```text
lychee (offline links)...................................................Passed
258 passed in 179.44s (0:02:59)
```

### Wire facts, risks, and local measurements

#### Wire facts from upstream `docs/reference/http-api.md` at `2df967e`

- **All ten routes, methods, paths, JSON bodies, base64 payloads, signed 64-bit `rank`, `limit` rules, `no_pocket` and `204` lease read as data, unknown-field `400 bad_request` refusals, `lease_id` UUIDv7 shape and lease-route check order, non-v7 UUID answering `409 lease_not_active`, post-T51 `ack`/`nack`/`renew` `{"expires_at": <ms>}` replies and repeat-mark indistinguishability, post-T51 `release` `{"pocket": ..., "lease_id": ...}` reply, sweep timing, and lost-batch recovery paths:** `docs/reference/http-api.md`, "Routes".
- **Batch publish per-row `equal_rank`, ordered independent row application, empty `records` refusal, precheck ordering, and dual row-numbering (`records[n]` vs `row N`):** `docs/reference/http-api.md`, "Batch publish".
- **Liveness (`GET /healthz` -> `200 ok`) and readiness (`GET /readyz` -> `204` serving, `503 not_ready` `starting`/`stopping`), both unbounded by request timeout:** `docs/reference/http-api.md`, "Routes" and "`GET /readyz`".
- **`408 request_timeout` handler-drop behaviour and safe-retry promise for publish only:** `docs/reference/http-api.md`, "Request timeout".
- **Graceful shutdown, `503 not_ready` once owner stops, and empty queue on restart:** `docs/reference/http-api.md`, "Shutdown".
- **Exhaustive 11-code refusal map and `{"error": "<code>", "message": "<text>"}` body; no `500` responses:** `docs/reference/http-api.md`, "Errors".
- **Superseded records and dead letters not exposed on any route:** `docs/reference/http-api.md`, "Not exposed".
- **No authentication, TLS, or rate limiting:** `docs/reference/http-api.md`, introduction.

#### Operational defaults (not wire invariants)

- Upstream `docs/reference/configuration.md`, "Service flags" at `2df967e`: `--lease-ttl-ms` `300000` ms, `--sweep-ms` `1000` ms, `--request-timeout-ms` `30000` ms, `--shutdown-grace-ms` `5000` ms, `--max-batch-rows` `1000`, `--max-payload-bytes` `1 MiB`, `--max-body-bytes` `16 MiB`, `--max-pull-batch` `100`. All are operator-configurable and unexposed, so the client never assumes them as invariants.

#### Risks (upstream facts not stated in `http-api.md`)

Because only `docs/reference/http-api.md` owns the wire, these five relied-on upstream facts are listed as risks:

1. **`%2F` decoding for `/` inside keys in path segments:** upstream `tickets/T60-record-names-and-put-route.md`, "What exists today" (read at `504de39`).
2. **Empty `record_key` on single `PUT` returning an empty `404 Not Found` from the router:** upstream `tickets/T60-record-names-and-put-route.md`, "Context".
3. **Empty `pocket_key` accepted on single `PUT`, and empty `pocket_key`/`record_key` accepted on `POST /records`:** upstream `tickets/T60-record-names-and-put-route.md`, "Context".
4. **65,534-byte encoded HTTP/1.1 request target limit returning `414 URI Too Long`:** upstream `tickets/T60-record-names-and-put-route.md`, "Context".
5. **Anchored monotonic service clock (`expires_at` carries startup wall-clock error and falls behind calendar time across a host suspend):** upstream `docs/decisions/0026-clock-model.md`, "Open point 7: the source".

#### Local empirical measurements

- **Measured locally by the manager on `httpx2 2.18.1`:**
  - `.` and `..` path segments are removed by URL normalization even after `urllib.parse.quote(safe="")`, while `%2E`, `%2E%2E`, and `%2F` survive unchanged on the wire and base-URL path prefixes are preserved.
  - `httpx2`'s 65,536-character limit applies per URL string/component parsed (the relative path for an owned client with `base_url`, allowing 65,535–65,536-byte targets to reach the service and get `414`; the full absolute URL for a caller-supplied `http_client`).
  - `httpx2.InvalidURL` inherits directly from `Exception`, not `httpx2.HTTPError`; lone surrogates raise `UnicodeEncodeError` in `urllib.parse.quote`.
  - Default `httpx2` timeout is `5.0 s` per phase; `httpx2` accepts empty, `ftp:`, schemeless, hostless, query-bearing, and userinfo-bearing base URLs.
  - Calling a closed `httpx2.AsyncClient` raises bare `RuntimeError("Cannot send a request, as the client has been closed.")`.
  - A response hook calling `raise_for_status()` on a supplied `httpx2.AsyncClient` raises `httpx2.HTTPStatusError`, which inherits from `httpx2.HTTPError` rather than `httpx2.RequestError`.
- **Measured locally by the manager on `anyio 4.16.0` and `trio 0.35.0` (both `asyncio` and `trio`):**
  - Startup cancellation across 7 points and two loop variants showed no live task when `task_group.start` raised `Cancelled`, and `start_soon` followed by immediate cancellation still executed `finally` on both backends.
  - Code after `CancelScope(shield=True)` continues executing when outer cancellation arrived during the shield; placing `await anyio.lowlevel.checkpoint_if_cancelled()` right after the shield delivers pending cancellation on both backends.
  - Setting `renew_scope.shield = True` from the start hangs when startup is cancelled; setting `renew_scope.shield = True` immediately after `task_group.start` returns (with no checkpoint in between) keeps renewing through a shielded drain and cleans up at every startup cancellation point tried.
  - A throwaway implementation of Section 8 as written at `59f5ba5b76501a29c46ff6c9c843a83b877a03bf` ran 14 scenarios on both `asyncio` and `trio` (retries riding out a blip, exhausted retries, stalled attempts, refusals, hook exceptions in renew and release, hanging release, late outer cancellation with the body returned and raised, and a cancelled group with a shielded draining body); every scenario matched the record.
- **Measured locally by the manager on Python `3.11.15`, `3.14.8`, `3.15.0`, and `ruff.toml`:**
  - `base64.b64decode("YWJj=", validate=True)` returns `b"abc"` on Python `3.11.15` and raises on Python `3.14.8` and `3.15.0`.
  - `re.match` with `^...$` accepts a valid 36-character UUID plus a trailing newline (`\n`); `re.fullmatch` rejects it.
  - Under the repository's `ruff.toml` (`PLR0913` / `PLR0917`, limit `5`), the previous `hold_lease` (10 args), `ack`/`nack` commands (6 args), and `publish` command (8 args) failed, while the updated signatures at `59f5ba5b76501a29c46ff6c9c843a83b877a03bf` (`hold_lease` taking 5 args with one `LeaseHoldPolicy` object and CLI commands using root-callback options, `<= 5` args each) pass.

### Spec divergence

None. This ticket changes documentation only and makes no behavioural or `.allium` changes.

### Stale text elsewhere (for the maintainer)

Ticket 01 may not edit `.scratch/mvp-client/README.md` or other tickets. Stale passages left in those files:

- **[`.scratch/mvp-client/README.md`](../README.md):**
  - "Upstream pin" (lines 14–19) and "Review protocol" (lines 110, 178–180) still cite older pin `6778e9b` and say T51's answers have not landed.
  - "Ruled, not landed" table (line 43) still lists T51 as unlanded (it landed in PR #93 at `2df967e`).
- **This ticket (`01-refine-and-record-the-mvp-scope.md`):**
  - Line 53 ("Wire edges", URL length) states `httpx2` raises `InvalidURL` for a *full URL* over 65,536 characters, whereas `httpx2 2.18.1` applies the limit per URL string parsed (relative path on an owned client with `base_url`, full URL on a supplied client).
  - Lines 64–65 ("Response validation") still describe `lease_id` on release as an extra field and `expires_at` on ack/nack as an unlanded T51 shape; both are now required pinned shapes at `2df967e`.
  - Line 100 ("Drift policy") lists T51 as unlanded; it is absorbed at `2df967e`.
- **[`04-publish-one-record.md`](04-publish-one-record.md):**
  - Line 23 ("Router edges") repeats the stale full-URL 65,536-character claim for `httpx2.InvalidURL`.
- **[`06-ack-and-nack.md`](06-ack-and-nack.md) (overridden by decision 0018 Section 1's change table):**
  - Wire summary lines 11–12 and 25 still quote `{"outcome": "acked" | "nacked"}` and list T51 as unlanded.
  - Overridden checkboxes: Library bullet 1 ("decode both answers"), Library bullet 4 ("An answer with an unknown `outcome`, or with `expires_at` in place of `outcome` (the T51 shape)..."), and Contract bullets 1–3 ("ack answering `acked`", "nack answering `nacked`", "a repeat ack answering `acked`") — all now expect `200 {"expires_at": <int>}`, and pre-T51 `{"outcome": "acked" | "nacked"}` is now the malformed reply.
- **[`07-renew-and-release.md`](07-renew-and-release.md) (overridden by decision 0018 Section 1's change table):**
  - Wire summary lines 12 and 21 still quote `{"pocket": "queued" | "idle"}` without `lease_id` and list T51 as unlanded.
  - Overridden checkboxes: Library bullet 2 ("The release method returns the pocket's state, `queued` or `idle`. An unknown value, and an extra `lease_id` field (the T51 shape)...") and Contract bullets 2–3 ("release answering `queued`", "release answering `idle`") — `lease_id` is now required and returned on `ReleaseResult(pocket, lease_id)`, and missing `lease_id` is malformed.
- **[`09-held-lease-helper.md`](09-held-lease-helper.md):**
  - No checkbox text is contradicted, but `respx2` stubs for `release` must return `{"pocket": ..., "lease_id": ...}` to match `ReleaseResult`.
- **[`10-mvp-close-out.md`](10-mvp-close-out.md) (overridden by decision 0018 Section 1's change table):**
  - Follow-ups bullet 2 (line 51) still names `(T51, T46, T60)` as unlanded drift; T51 is already absorbed at `2df967e`, leaving only `(T46, T60)`.

### For maintainer sign-off

Please review and sign off [docs/decisions/0018-mvp-client-scope.md](../../../docs/decisions/0018-mvp-client-scope.md). Key choices worth a close look:

1. **Task-group ownership, `LeaseHoldPolicy`, growing retries, and delayed shield in `hold_lease`:** `hold_lease` borrows the caller's `task_group` so [decision 0012](../../../docs/decisions/0012-structured-concurrency.md) stands unchanged (at the cost that exceptions escaping that `task_group` arrive wrapped in an `ExceptionGroup` on both `asyncio` and `trio`), groups its timing and `sleep` settings into a frozen `LeaseHoldPolicy` (default growing delays `(1.0, 2.0, 4.0, 8.0, 16.0)` s with a 10 s per-attempt deadline -> 91 s worst-case cycle bound / 121 s total against the 300 s default TTL), and sets `renew_scope.shield = True` immediately after `task_group.start` returns so shielded body drains keep renewing without hanging on startup cancellation.
2. **Helper scope and `HeldLease.release_result`:** `hold_lease` yields a read-only `HeldLease` exposing `release_result: ReleaseResult | None` after successful exit release, and offers no `ack`, `nack`, or `release` methods, so ticket 09 remains blocked only by ticket 07 and does not need ticket 06.
3. **CLI root-callback options and single payload option:** Shared CLI options (`--base-url`, `--timeout`, `--trust-env`) sit on the root `@app.callback()` (`pachinko-client [OPTIONS] COMMAND [ARGS...]`) passed via `typer.Context.obj` without importing `click`, and `publish` takes its payload through one option (`--payload-file PATH`, default `-` for binary stdin, with no inline text flag) so every command has at most 5 parameters under `ruff.toml` (`PLR0913` / `PLR0917`) with zero suppressions.
4. **Proxy default and per-request timeout on supplied `http_client`:** `trust_env` defaults to `False`, and `PachinkoClient` applies its `ClientTimeout` (35 s read default) and `follow_redirects=False` on every request for caller-supplied `http_client` instances too.
5. **Shared public payload base64 codec:** `encode_payload` and `decode_payload` (version-independent canonical base64 check raising `InvalidArgumentError`) are exported in `__all__` (and added to `tach.toml` `expose` in tickets 05 and 08) so the CLI and library share one copy without duplication.
6. **Pull recover-first rule and batch exit code:** CLI `publish-batch` writes `{"outcomes": [...]}` on stdout and exits **`6`** when any row answers `equal_rank`; on `pull`, `PullTimeoutError` (`408`, exit `31`), `TransportError`/`TransportTimeoutError` (exits `10`/`11`), and `ProtocolError` (exit `12`) all require recovering via `get_lease` before pulling again.
7. **Branch sync:** `main` has not moved since this branch was cut (`39c30b7`), so nothing was merged or rebased (if `main` had moved, merge rather than rebase would have been used because a remote builder is live and force-push is not allowed).

Execution note: the manager accepted the Antigravity trust prompt at first launch; the builder model was `gemini-4-neon-xhigh`.
