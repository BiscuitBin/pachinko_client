# 04: Publish one record

**What to build:** A publisher can publish one record from the library and from the CLI.

- **Library:** the publish method that decision 0018 names takes a pocket key, a record key, a rank and payload bytes, and returns the publish outcome.
- **CLI:** the publish command, with its payload from an argument, a file or stdin, as 0018 says.

The wire at the pin (`http-api.md`, "Routes", "Request timeout" and "Errors"):

- **Request:** `PUT /pockets/{pocket_key}/records/{record_key}` with the body `{"rank": <int>, "payload": "<base64>"}`. Keys travel percent-encoded in the path. `rank` is a signed 64-bit integer, and the payload is standard base64 with padding.
- **Outcomes:** 200 `{"outcome": ...}`, which is one of `created`, `new_key`, `superseded` or `stale`.
- **Refusals:**
  - 409 `equal_rank`, whatever the payload;
  - 400 `bad_request`;
  - 413 `payload_too_large`, which the single `PUT` counts as row 1;
  - 413 `body_too_large`;
  - and on any route, 408 `request_timeout` and 503 `not_ready`.
- **Retries:** a publish that timed out may still have been applied. Retrying is safe, but a later `stale` or `equal_rank` does not prove the first attempt landed.
- **Unknown fields:** the server refuses a JSON body with a field the route does not read, such as the old `publisher_id`, with 400 `bad_request` naming the field, and applies nothing (T54). The client sends exactly `rank` and `payload`.
- **Router edges** (T60, "Context" and "What exists today", read at upstream `504de39`; `http-api.md` does not state them, so the hand-back lists them as risks):
  - a `/` in a key travels as `%2F`, and the service decodes each path segment after the router matches it;
  - an empty `record_key` gets an empty 404 from the router, with no JSON error body, while an empty `pocket_key` is accepted;
  - a request target over 65,534 bytes, encoded, gets 414 URI Too Long. Through `httpx2` it is rarely reached: `httpx2` raises `httpx2.InvalidURL`, not an `httpx2.HTTPError`, for a full URL over 65,536 characters, before sending.

Upstream T60 is ruled but not landed (`.scratch/mvp-client/README.md`, "Ruled, not landed"). It moves single publish to `PUT /records/{*name}`, split at the last `/`, adds key rules, and adds the `InvalidRecordName` refusal; the 400 it answers on the new `PUT` is still T60's inference. This ticket builds on `PUT /pockets/{pocket_key}/records/{record_key}`, which is what the pinned service serves. A later re-pin ticket absorbs T60.

**Constraints:**

- Follow decision 0018 and the spec. Confirm or amend the publish part of `docs/specs/` first on this branch, and say so in the hand-back if it changed.
- The same structured-concurrency, no-mocks, library-boundary and positive-control rules as ticket 03 apply.
- Add to ticket 03's seams (the decoder, errors, CLI entry and options) and do not fork them.
- Do not depend on or copy from biscuit-games-tooling. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 03 (Tracer: health and readiness end to end)

**Status:** ready-for-agent

## Library

- [ ] The publish method exists with the name and result type 0018 gives. It sends the request above and decodes every outcome and refusal.
- [ ] Keys are percent-encoded with ticket 03's shared path-segment encoder. Tests cover a plain key, and keys with `/`, `%`, a space and non-ASCII text, in each of the pocket key and the record key. A key that 0018's key checks allow is sent, and the test asserts its exact path on the wire: a `/` is sent as `%2F`, which the pinned service decodes. A key that 0018's checks refuse is refused before sending, and the respx2 router records no call.
- [ ] An empty pocket key, an empty record key and a URL too long for `httpx2` are handled as 0018 says, with a test for each: refused on the client, or sent and mapped from the answer (the router's 404 for an empty record key), or for the long URL, mapped from `httpx2.InvalidURL`.
- [ ] The request body holds exactly `rank` and `payload`. A test asserts the decoded body equals that two-key object, so that no extra field, which the pin refuses, is ever sent.
- [ ] A rank at each end of the signed 64-bit range round-trips. A rank outside the range is handled as 0018 says, and is never sent silently truncated.
- [ ] Payloads round-trip as bytes, including empty and non-UTF-8 bytes.
- [ ] `equal_rank` reaches the caller as 0018's error model says.

## Contract and client tests

- [ ] A Pact interaction for each outcome (`created`, `new_key`, `superseded`, `stale`) and for each refusal that a provider state can provoke from a well-formed request at a reasonable size: `equal_rank` and `payload_too_large`. Each is driven through the real client.
  - Test these through respx2 instead of Pact, and name each one with its reason in the hand-back:
    - `body_too_large`: provoking it needs a body over the service's 16 MiB default, which would bloat every pact file. Ticket 08 does the same.
    - `bad_request`: the real client never sends a malformed body.
    - 408: it depends on timing that no provider state fixes.
    - 503 `not_ready`: it depends on the service shutting down.
- [ ] respx2 tests cover client-side behaviour:
  - each unknown outcome;
  - a refusal at an unexpected status;
  - a 408 that is not retried;
  - a transport error.

## CLI

- [ ] The publish command reads its payload from an argument, a file or `-` for stdin, as 0018 says, and is binary-safe: a non-UTF-8 payload from stdin is published byte for byte.
- [ ] Output and exit codes follow 0018 for each outcome and each refusal class. Tests cover each.
- [ ] The interface controls are updated in the same change, and each stays an exact list:
  - `__all__`, and the exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`;
  - for each new name the CLI imports, `tach.toml` `expose`, its stated-exactly block (ticket 03), and the exact-imports assertion in `tests/test_boundaries.py`. A name only library callers use stays out of `expose`.
  - every new module in `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`.

## Done

- [ ] `just check` passes
- [ ] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [ ] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Re-run `just check`, then run the `handback` review, and fix or rebut each finding.
- [ ] Fail-then-pass evidence in the hand-back:
  - the Pact `created` interaction failing when the client sends an unencoded key or an unpadded payload, then passing;
  - the binary-stdin CLI test failing on a text-mode read, then passing.
- [ ] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections. The router edges above are listed as risks, with their T60 sections, because `http-api.md` does not state them.
