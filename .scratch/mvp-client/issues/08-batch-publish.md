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
  2. 400 `bad_request`, for a malformed body or an empty `records`;
  3. 413 `too_many_rows`;
  4. 400 `bad_request` naming the first row whose payload is not base64;
  5. 413 `payload_too_large` naming the first oversized row.

  Rows are counted from 1. Every row is checked for base64 before any row's size is checked.
- **Retries:** after a 408, the batch may have been applied. Retrying is safe, and rows answered `stale` or `equal_rank` on retry do not prove the first attempt landed.

Upstream decision 0025 keeps this route's shape and states that a rank out of range on any row refuses the whole batch with 400.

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
- [ ] The row named by a `bad_request` or `payload_too_large` message reaches the caller as 0018's error model says. The message text is not parsed unless 0018 decided to parse it.
- [ ] An unknown per-row outcome is handled as 0018 says, with a test.
- [ ] A cross-route test publishes the same unusual keys (with `/`, `%`, a space and non-ASCII text) through the single and the batch methods. It asserts that the path segment is encoded and the JSON body value is not.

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
