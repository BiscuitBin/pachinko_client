# 05: Pull and read the lease

**What to build:** A consumer can pull a batch and read its lease, from the library and from the CLI.

- **Library:** the pull method that decision 0018 names takes a consumer id and a limit, and returns a batch or "no pocket". The lease-read method takes a consumer id and returns the lease, or none.
- **CLI:** the pull and lease commands.

The wire at the pin (`http-api.md`, "Routes" and the paragraphs that follow it):

- **Pull request:** `POST /consumers/{consumer_id}/pull` with the body `{"limit": <int>}`. The consumer id is percent-encoded in the path.
- **Pull answers:**
  - 200 `{"outcome": "batch", "lease_id", "pocket_key", "expires_at", "records": [{"record_key", "rank", "payload"}]}`. The records are oldest first and carry no mark.
  - 200 `{"outcome": "no_pocket"}`. This is data, not an error.
  - 400 `bad_request`.
  - On this and every route that reads a body: 413 `body_too_large`, 408 `request_timeout` and 503 `not_ready` (`http-api.md`, "Errors").
- **Limits:**
  - Under a lease, a `limit` of zero or less returns an empty batch and extends the lease.
  - With no lease, it claims a queued pocket and returns an empty batch, or answers `no_pocket` when no pocket is queued.
  - A `limit` above the service's maximum returns at most that many.
- **Lease read:** `GET /consumers/{consumer_id}/lease`.
  - With a lease, it answers 200 `{"lease_id", "pocket_key", "expires_at", "records": [{"record_key", "rank", "payload", "mark"}]}`. The records are smallest position first, and `mark` is `unsettled`, `acked` or `nacked`. The body **carries `lease_id`** (T50). Reading the lease does not extend it: only pull, ack, nack and renew do (upstream `docs/project/terminology.md`, the "Lease" row under "The domain"), and `http-api.md`'s paragraph on a lost batch contrasts the lease read with a `limit: 0` pull, "which also extends the lease".
  - With no lease, it answers 204 with no body, for any consumer id.
- **Field formats:** `expires_at` is milliseconds since the Unix epoch on the server's clock. `lease_id` is a 36-character hyphenated lower-case UUIDv7 (`8-4-4-4-12`).
- **Request bodies:** the pull body is exactly `{"limit": <int>}`. An unknown field is refused with 400 `bad_request` naming it (T54).
- **Shared consumer ids:** two consumers that send the same consumer id share one lease, and nothing detects it.
- **Lost batch:** a pull that is answered 408, or whose client disconnects while it is applied, never sees the batch reply. Its held records and `lease_id` are visible through the lease read, and they are not handed out again. To recover without pulling more records, read `lease_id` and the held set from the lease read, or pull with `{"limit": 0}`, which also extends the lease. Then act on the held records or release the lease.

One ruled change has not landed (`.scratch/mvp-client/README.md`, "Ruled, not landed"): once T46 lands, a `limit` below 1 with no lease answers `{"outcome": "nothing_claimed"}` and claims nothing.

**Constraints:**

- Follow decision 0018 and the spec. Confirm or amend the pull and lease-read parts of `docs/specs/` first on this branch, and say so in the hand-back if they changed.
- The same structured-concurrency, no-mocks, library-boundary and positive-control rules as ticket 03 apply. Add to ticket 03's seams and do not fork them.
- Do not depend on or copy from biscuit-games-tooling. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 03 (Tracer: health and readiness end to end)

**Status:** ready-for-agent

## Library

- [ ] The pull method returns the batch type or the no-pocket type that 0018 names. A batch carries its lease id as 0018 says: opaque, or shape-checked.
- [ ] The lease-read method returns the lease type with its lease id, held as the batch's is, and each record's mark, or none on 204. A 200 with an empty body, and a 204 with a body, are handled as 0018 says.
- [ ] Records decode their payload from base64 to bytes, and rank as a signed 64-bit integer. An unknown `outcome` or `mark` value is handled as 0018 says.
- [ ] The consumer id is percent-encoded with ticket 03's shared path-segment encoder, with a test on the exact path. A consumer id that makes the URL too long for `httpx2` is handled as 0018 says, with a test.
- [ ] A negative `limit` is handled as 0018 decided. `limit: 0` is always sent, never refused on the client, because recovery may depend on it. The test or the docstring names T46's `nothing_claimed` for `limit` below 1 with no lease.
- [ ] The pull request body is exactly `{"limit": <int>}`, with a test that asserts the decoded body, so that no extra field, which the pin refuses, is ever sent.
- [ ] The lost-batch recovery is documented in the pull method's docstring (ticket 10 carries it into the user docs), as 0018 decided, with a test for each path:
  - the lease read returning the `lease_id` and the held records after a pull was lost;
  - the `limit: 0` call returning a batch with no records and a lease id.

## Contract and client tests

- [ ] Pact interactions through the real client:
  - a batch with records;
  - an empty batch (`limit: 0`) under a lease;
  - `limit: 0` with no lease, answering `no_pocket` when nothing is queued;
  - `no_pocket`;
  - a lease read with records under each mark;
  - a lease read answering 204.
- [ ] respx2 tests cover:
  - a lease read missing `lease_id`, an unknown `mark`, a 200 with an empty body and a 204 with a body, each handled as 0018 says;
  - an unknown outcome;
  - a batch whose lease id has the wrong shape (or a test that the id is passed through opaquely, as 0018 decided);
  - a 408 on pull, not retried, with the lost-batch error or outcome 0018 names;
  - transport errors.

## CLI

- [ ] The pull and lease commands print JSON as 0018 says. Payloads are printed as 0018 decided. The exit codes for a batch, no pocket, no lease and each refusal class follow 0018, with a test for each.
- [ ] The interface controls are updated in the same change, and each stays an exact list:
  - `__all__`, and the exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`;
  - for each new name the CLI imports, `tach.toml` `expose`, its stated-exactly block (ticket 03), and the exact-imports assertion in `tests/test_boundaries.py`. A name only library callers use stays out of `expose`.
  - every new module in `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`.

## Done

- [ ] `just check` passes
- [ ] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [ ] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Re-run `just check`, then run the `handback` review, and fix or rebut each finding.
- [ ] Fail-then-pass evidence in the hand-back:
  - the lease-read Pact interaction failing when the client drops or ignores `lease_id`, so that the lease type does not carry it, then passing;
  - the 204 test failing when the client tries to decode a body, then passing.
- [ ] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections. It also names every item in the README's "Ruled, not landed" table that this ticket will have to absorb at the next re-pin.
