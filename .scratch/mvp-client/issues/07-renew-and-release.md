# 07: Renew and release

**What to build:** A consumer can renew its lease and release it, from the library and from the CLI.

- **Library:** the renew and release methods that decision 0018 names take a lease id and a consumer id.
- **CLI:** the renew and release commands.

The wire at the pin (`http-api.md`, "Routes" and the paragraphs on a lease's end):

- **Request bodies:** an unknown field in the body is refused with 400 `bad_request` naming it (T54), so each body holds exactly `consumer_id`.
- **Renew:** `POST /leases/{lease_id}/renew` with the body `{"consumer_id": "..."}` answers 200 `{"expires_at": <ms>}`. It moves `expires_at` to now plus the lease TTL, on the server's clock.
- **Release:** `POST /leases/{lease_id}/release` with the body `{"consumer_id": "..."}` answers 200 `{"pocket": "queued"}` or `{"pocket": "idle"}`. Release ends the lease and reconciles the held set by each record's mark.
- **Refusals for both,** in check order:
  1. 400 `bad_request`, when the lease id is not a 36-character hyphenated lower-case UUID (`8-4-4-4-12`; checked first) or the body is not the JSON the route takes;
  2. 409 `lease_not_active`, which includes an id of the right shape that is not a valid UUIDv7, such as a lower-case hyphenated UUIDv4;
  3. 403 `lease_not_yours`.
- **Other statuses:** like every route, these can also answer 413 `body_too_large`, 408 `request_timeout` and 503 `not_ready`.
- **Retrying a release:** upstream promises safe retry only for publish. A release retried after the first one was applied answers `lease_not_active`, and the `queued` or `idle` answer is lost. A renew retried after a 408 extends the lease again, which is harmless.
- **Timing:** no action checks `expires_at` against the clock. A late renew or release that the server applies before the lapse succeeds. Once the lapse is applied, every lease route answers `lease_not_active`.

One ruled change has not landed (`.scratch/mvp-client/README.md`, "Ruled, not landed"): T51 adds `lease_id` to the release answer, `{"pocket": ..., "lease_id": ...}`. Renew's answer does not change.

**Constraints:**

- Follow decision 0018 and the spec. Confirm or amend the renew and release parts of `docs/specs/` first on this branch, and say so in the hand-back if they changed.
- The same structured-concurrency, no-mocks, library-boundary and positive-control rules as ticket 03 apply. Add to ticket 03's seams and do not fork them.
- Do not depend on or copy from biscuit-games-tooling. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 05 (Pull and read the lease)

**Status:** ready-for-agent

## Library

- [ ] The renew method returns the new `expires_at` in the type 0018 gives. The type carries milliseconds since the Unix epoch on the server's clock, and its docstring says it is not comparable with the local clock.
- [ ] The release method returns the pocket's state, `queued` or `idle`. An unknown value, and an extra `lease_id` field (the T51 shape), are handled as 0018's drift policy says, with a test.
- [ ] Both methods map each refusal as 0018 says, and send the lease id as 0018 decided, percent-encoded in the path by ticket 03's shared path-segment encoder.
- [ ] Ticket 09's helper builds on these methods. Their errors are typed so that the helper can tell a refusal from a transport error and from a 408.

## Contract and client tests

- [ ] Pact interactions through the real client:
  - renew answering `expires_at`;
  - release answering `queued`;
  - release answering `idle`;
  - `lease_not_active` and `lease_not_yours` on each route.
- [ ] Malformed lease ids are handled as 0018 decided, with the same tests as ticket 06: refused before sending if shape-checked, or mapped from a respx2 400 if opaque. An id of the right shape that is not a valid UUIDv7 is tested as in ticket 06: sent and mapped from a respx2 409 `lease_not_active`, or refused before sending if 0018 checks the version too.
- [ ] Each request body is exactly `{"consumer_id": "..."}`. A test asserts the decoded body on each route, so that no extra field, which the pin refuses, is ever sent.
- [ ] respx2 tests cover a 408 on release, which is not retried. The release docstring says what a retry after a 408 can answer, as above. They also cover transport errors.

## CLI

- [ ] The renew and release commands print JSON and exit with the codes 0018 gives for each outcome and refusal class, with a test for each.
- [ ] The interface controls are updated in the same change, and each stays an exact list:
  - `__all__`, and the exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`;
  - for each new name the CLI imports, `tach.toml` `expose`, its stated-exactly block (ticket 03), and the exact-imports assertion in `tests/test_boundaries.py`. A name only library callers use stays out of `expose`.
  - every new module in `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`.

## Done

- [ ] `just check` passes
- [ ] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [ ] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Tickets 06 and 08 may land first. Re-run `just check`, then run the `handback` review, and fix or rebut each finding.
- [ ] Fail-then-pass evidence in the hand-back: the release Pact interaction failing when the client omits `consumer_id` from the body, then passing.
- [ ] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections.
