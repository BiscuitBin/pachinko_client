# 06: Ack and nack

**What to build:** A consumer can ack or nack a held record under its lease, from the library and from the CLI.

- **Library:** the ack and nack methods that decision 0018 names take a lease id, a consumer id and a record key.
- **CLI:** the ack and nack commands.

The wire at the pin (`http-api.md`, "Routes" and the paragraphs on marks and on the order of checks):

- **Requests:** `POST /leases/{lease_id}/ack` and `POST /leases/{lease_id}/nack`, each with the body `{"consumer_id": "...", "record_key": "..."}`.
- **Answers:** 200 `{"outcome": "acked"}` or `{"outcome": "nacked"}`.
- **Repeats:** the first mark stands. A repeat answers as the first did and changes nothing but `expires_at`. The other mark is refused.
- **Refusals,** in check order:
  1. 400 `bad_request`, when the path's lease id is not 32 lower-case hex digits (checked first), or when the body is not the JSON the route takes;
  2. 409 `lease_not_active`, for a lease that ended or never existed;
  3. 403 `lease_not_yours`;
  4. 404 `record_not_held`;
  5. 409 `mark_conflict`.

  Two of these are 409s, so the client decodes by code, never by status alone. Like every route, these can also answer 413 `body_too_large`, 408 `request_timeout` and 503 `not_ready`.
- **Lease extension:** an ack or a nack moves `expires_at` to now plus the lease TTL. A refused action moves nothing.

Upstream decision 0025 will change the answer to `{"expires_at": ...}` and drop `outcome`, and will change the lease id to a UUIDv7 (`.scratch/mvp-client/README.md`, "Known wire drift").

**Constraints:**

- Follow decision 0018 and the spec. Confirm or amend the ack and nack parts of `docs/specs/` first on this branch, and say so in the hand-back if they changed.
- The same structured-concurrency, no-mocks, library-boundary and positive-control rules as ticket 03 apply. Add to ticket 03's seams and do not fork them.
- Do not depend on or copy from biscuit-games-tooling. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 05 (Pull and read the lease)

**Status:** ready-for-agent

## Library

- [ ] The ack and nack methods exist with the names and result types 0018 gives. They send the request above and decode both answers.
- [ ] Each refusal reaches the caller as its own type or value (0018). The two 409 codes are told apart by code, with a test for each.
- [ ] The lease id is sent as 0018 decided, opaque or shape-checked, and percent-encoded in the path by ticket 03's shared path-segment encoder. If it is shape-checked, a test shows that the check accepts every id ticket 05's batch type can hold.
- [ ] An answer with an unknown `outcome`, or with `expires_at` in place of `outcome` (the 0025 shape), is handled as 0018's drift policy says, with a test.

## Contract and client tests

- [ ] Pact interactions through the real client, each with the provider state it needs:
  - ack answering `acked`;
  - nack answering `nacked`;
  - a repeat ack answering `acked`;
  - `lease_not_active`;
  - `lease_not_yours`;
  - `record_not_held`;
  - `mark_conflict`.
- [ ] Malformed lease ids are handled as 0018 decided, with a test:
  - if the client checks the shape, a malformed id is refused before any request is sent, and the respx2 router records no call;
  - if the id is opaque, a respx2 route answers 400 `bad_request` and the client maps it.
- [ ] respx2 tests cover a 408 that is not retried, and transport errors.

## CLI

- [ ] The ack and nack commands print JSON and exit with the codes 0018 gives for each outcome and refusal class, with a test for each.
- [ ] The interface controls are updated in the same change, and each stays an exact list:
  - `__all__`, and the exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`;
  - for each new name the CLI imports, `tach.toml` `expose`, its stated-exactly block (ticket 03), and the exact-imports assertion in `tests/test_boundaries.py`. A name only library callers use stays out of `expose`.
  - every new module in `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`.

## Done

- [ ] `just check` passes
- [ ] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [ ] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Tickets 07 and 08 may land first. Re-run `just check`, then run the `handback` review, and fix or rebut each finding.
- [ ] Fail-then-pass evidence in the hand-back: the Pact `mark_conflict` and `record_not_held` interactions written first and failing before the nack and ack methods exist, then passing. The repeat-ack test fails if the client treats a repeat as an error.
- [ ] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections.
