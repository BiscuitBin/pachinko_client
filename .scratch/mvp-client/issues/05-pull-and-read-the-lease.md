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
  - With a lease, it answers 200 `{"pocket_key", "expires_at", "records": [{"record_key", "rank", "payload", "mark"}]}`. The records are smallest position first, and `mark` is `unsettled`, `acked` or `nacked`. The body has **no `lease_id`**.
  - With no lease, it answers 204 with no body, for any consumer id.
- **Field formats:** `expires_at` is milliseconds since the Unix epoch on the server's clock. `lease_id` is 32 lower-case hex digits at the pin.
- **Shared consumer ids:** two consumers that send the same consumer id share one lease, and nothing detects it.
- **Lost batch:** a pull that is answered 408, or whose client disconnects while it is applied, loses its batch. The records stay held and are not handed out again. To recover, pull with `{"limit": 0}`, which returns the lease id, then release the lease or act on the held records.

The drift from upstream decision 0025 hits this ticket hardest (`.scratch/mvp-client/README.md`, "Known wire drift"):

- `limit` below 1 with no lease will answer `{"outcome": "nothing_claimed"}` and claim nothing;
- the lease read will gain `lease_id`;
- the lease id becomes a hyphenated UUIDv7.

**Constraints:**

- Follow decision 0018 and the spec. Confirm or amend the pull and lease-read parts of `docs/specs/` first on this branch, and say so in the hand-back if they changed.
- The same structured-concurrency, no-mocks, library-boundary and positive-control rules as ticket 03 apply. Add to ticket 03's seams and do not fork them.
- Do not depend on or copy from biscuit-games-tooling. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 03 (Tracer: health and readiness end to end)

**Status:** ready-for-agent

## Library

- [ ] The pull method returns the batch type or the no-pocket type that 0018 names. A batch carries its lease id as 0018 says: opaque, or shape-checked.
- [ ] The lease-read method returns the lease type with each record's mark, or none on 204. A 200 with an empty body, and a 204 with a body, are handled as 0018 says.
- [ ] Records decode their payload from base64 to bytes, and rank as a signed 64-bit integer. An unknown `outcome` or `mark` value is handled as 0018 says.
- [ ] The consumer id is percent-encoded with ticket 03's shared path-segment encoder, with a test on the exact path.
- [ ] A negative `limit` is handled as 0018 decided. `limit: 0` is always sent, never refused on the client, because recovery depends on it. The test or the docstring names the 0025 drift for `limit` below 1 with no lease.
- [ ] The lost-batch recovery is documented in the pull method's docstring (ticket 10 carries it into the user docs), with a test of the `limit: 0` call returning a batch with no records and a lease id.

## Contract and client tests

- [ ] Pact interactions through the real client:
  - a batch with records;
  - an empty batch (`limit: 0`) under a lease;
  - `limit: 0` with no lease, answering `no_pocket` when nothing is queued;
  - `no_pocket`;
  - a lease read with records under each mark;
  - a lease read answering 204.
- [ ] respx2 tests cover:
  - the lease read with an extra `lease_id` field (the 0025 shape), an unknown `mark`, a 200 with an empty body and a 204 with a body, each handled as 0018 says;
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
  - the lease-read Pact interaction failing when the client expects a `lease_id` in the body, then passing;
  - the 204 test failing when the client tries to decode a body, then passing.
- [ ] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections. It also names every 0025 drift item this ticket will have to absorb at the next re-pin.
