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

**Status:** ready-for-agent

## Upstream pin and terminology

- [ ] The record names the upstream pin. It must be a full 40-character SHA on `BiscuitBin/pachinko` branch `quint-spec`, with the date it was fetched.
  - Keep `6778e9b` (`6778e9bb353af899382b127a4c20b6610dac58eb`) by default. Tickets 03–10 quote its wire in their checkboxes. Re-pin to a newer commit only with the maintainer's agreement, recorded in the hand-back, and then the README's rule applies: the change table wins over every ticket's text.
  - If the pin is not `6778e9b`, diff the whole of upstream `docs/reference/http-api.md` between `6778e9b` and the new pin, not only the facts the README quotes. The record has a table of every wire change in that diff. Each row gives the fact before, the fact after, and the `http-api.md` section. The table may be empty, and the hand-back shows the diff command used. Also re-read the T60 ticket and the decision records at the new pin, and record which rows of the README's "Ruled, not landed" table have landed and what was newly ruled.
- [ ] `docs/terminology.md` is refreshed from upstream `docs/project/terminology.md` at the pin. Upstream rewrote that page in `fc568f4` and `b715254`, after our recorded `cccf280`, and changed it again before the pin: **Lease** now says each lease has a unique id that batches and the lease read carry, and **Queue** records the last lease id granted.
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

- [ ] The record follows the format in `docs/decisions/README.md`, and is added to the index there
- [ ] `just check` passes
- [ ] Commit the draft record and the refreshed `docs/terminology.md`. Then, before asking for sign-off, run the `design` review in `.scratch/mvp-client/README.md`. Fix or rebut each finding.
- [ ] Before hand-back, rebase onto the current `main` and re-run `just check`. Then run the `handback` review and fix or rebut each finding.
- [ ] Fail-then-pass evidence in the hand-back: the record is added to the index in `docs/decisions/README.md` last. `just check` (its link check) fails on a draft index row that points at a misspelled record file name, then passes once the name is fixed. No other check applies, because the ticket changes no behaviour.
- [ ] The hand-back has the review table, the terminology changes and the pin. It asks the maintainer to sign off the record.
- [ ] The maintainer has signed off the record. Until then the status is `awaiting sign-off`, and ticket 02 does not start.
