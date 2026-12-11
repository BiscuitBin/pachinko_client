# 08: Batch publish

**What to build:** A publisher can publish many records in one request, from the library and from the CLI.

- **Library:** the batch publish method that decision 0018 names takes rows of (pocket key, record key, rank, payload bytes). It returns one outcome per row, in row order.
- **CLI:** the batch publish command. It reads rows from a file or stdin in the format 0018 chose.

The wire at the pin (`http-api.md`, "Routes", "Batch publish" and "Request timeout"):

- **Request:** `POST /records` with the body `{"records": [{"pocket_key", "record_key", "rank", "payload"}]}`.
- **Answer:** 200 `{"outcomes": [...]}`, with one value per row in row order. Each value is `created`, `new_key`, `superseded`, `stale` or `equal_rank`. `equal_rank` is a per-row outcome here, where the single `PUT` answers 409.
- **Row order:** rows apply in order and independently. A row's outcome never undoes an earlier row, and a batch is never undone as a set.
- **Refusals of the whole request,** before any row applies, by the first check that fails:
  1. 413 `body_too_large`;
  2. 400 `bad_request`, for a body that is not the JSON the route takes or an empty `records`. This includes an unknown field on the body or on any row (T54), and a rank outside the signed 64-bit range on any row (T48, "Context"). One bad row refuses the whole batch;
  3. 413 `too_many_rows`;
  4. 400 `bad_request` naming the first row whose payload is not base64 (`row N:`);
  5. 413 `payload_too_large` naming the first oversized row (`row N`).

  Rows are named two ways. A deserialization error (an unknown, missing or wrongly typed field in a row) names the row by serde's path, `records[n]`, counted from 0. The route's own base64 and size checks name `row N`, counted from 1. Every row is checked for base64 before any row's size is checked.
- **Retries:** after a 408, the batch may have been applied. Retrying is safe, and rows answered `stale` or `equal_rank` on retry do not prove the first attempt landed.

Ruled changes that have not landed (`.scratch/mvp-client/README.md`, "Ruled, not landed"):

- T48 changes nothing on this route: a rank out of range on any row already refuses the whole batch with 400 at the pin.
- T60 adds key rules and the `InvalidRecordName` refusal. On this route it answers 400 `bad_request` for a bad row, checked across all rows before any row applies, while `equal_rank` stays a per-row outcome. Where it sits among the checks above is still open upstream.

**Constraints:**

- Follow decision 0018 and the spec. Confirm or amend the batch publish part of `docs/specs/` first on this branch, and say so in the hand-back if it changed.
- Reuse ticket 03's shared codecs for rank, payload and key validation. Do not write a second copy.
  - Keys travel in the JSON body here, not in the path, so they are **not** percent-encoded. `a/b` is sent as `"a/b"`.
- The same structured-concurrency, no-mocks, library-boundary and positive-control rules as ticket 03 apply. Add to ticket 03's seams and do not fork them.
- Do not depend on or copy from biscuit-games-tooling. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 04 (Publish one record)

**Status:** ready-for-agent

## Library

- [ ] The batch publish method returns per-row outcomes in the type 0018 gives, in row order. A response whose outcome count differs from the row count is handled as 0018 says, with a test.
- [ ] An empty row list, and a rank out of range on any row, are handled as 0018 decided: refused on the client, or sent and refused by the server.
- [ ] The key checks 0018 chose, including any for empty keys or T60's key rules, apply to every row through ticket 03's shared codecs, with a test that a refused key in any row stops the whole batch before sending.
- [ ] The row named by a `bad_request` or `payload_too_large` message reaches the caller as 0018's error model says. The message text is not parsed unless 0018 decided to parse it. If it is parsed, both namings are handled: `records[n]` from 0 and `row N` from 1, with a test for each.
- [ ] The request body is exactly `{"records": [...]}`, and each row is exactly `pocket_key`, `record_key`, `rank` and `payload`. A test asserts the decoded body, so that no extra field, which the pin refuses for the whole batch, is ever sent.
- [ ] An unknown per-row outcome is handled as 0018 says, with a test.
- [ ] A cross-route test publishes the same unusual keys (with `/`, `%`, a space and non-ASCII text) through the single and the batch methods. For each key that 0018's key checks allow, it asserts that the path segment is encoded and the JSON body value is not. A key that 0018's checks refuse is refused before sending on both routes, and the respx2 router records no call.

## Contract and client tests

- [ ] Pact interactions through the real client:
  - a mixed batch answering `created`, `new_key`, `superseded`, `stale` and `equal_rank` in row order;
  - `too_many_rows`;
  - `payload_too_large` naming a row.
- [ ] respx2 tests cover:
  - `body_too_large`: provoking it on the provider needs a body over 16 MiB, as in ticket 04;
  - 503 `not_ready`;
  - a 408 that is not retried;
  - an outcome count that does not match the rows;
  - transport errors.

## CLI

- [ ] The batch publish command reads rows from a file or `-` for stdin in 0018's format. Payloads are binary-safe, and the input is streamed or buffered as 0018 decided.
- [ ] Output and exit codes follow 0018, including how a batch with some `equal_rank` rows exits. There is a test for each class.
- [ ] The interface controls are updated in the same change, and each stays an exact list:
  - `__all__`, and the exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`;
  - for each new name the CLI imports, `tach.toml` `expose`, its stated-exactly block (ticket 03), and the exact-imports assertion in `tests/test_boundaries.py`. A name only library callers use stays out of `expose`.
  - every new module in `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`.

## Done

- [ ] `just check` passes
- [ ] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [ ] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Tickets 06 and 07 may land first. Re-run `just check`, then run the `handback` review, and fix or rebut each finding.
- [ ] Fail-then-pass evidence in the hand-back: the mixed-batch Pact interaction failing when the client reorders or drops an outcome, then passing.
- [ ] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections.
