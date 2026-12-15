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

## Test plan

### Spec confirmation and proposed amendments

Checked the single-publish portion of [`docs/specs/publish.allium`](../../../docs/specs/publish.allium) (`PublishOutcome`, `PublishCall`, `PublishLibrarySurface` / `@guarantee PublishWireContract`, `PublishWireSurface`, `PublishCliSurface` / `@guarantee PublishCliCommand`, and rules `CallPublish`, `RejectInvalidPublishInput`, `DeliverPublishOutcome`, `DeliverPublishRefusal`, `FailPublishCall`, `RunCliPublishOk`) by eye against [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) (sections 3, 4, 5, 7, and 9), [decision 0019](../../../docs/decisions/0019-client-spec-layout-and-wire-imports.md), and [docs/terminology.md](../../../docs/terminology.md):

- **Authoritative pin:** `BiscuitBin/pachinko` branch `quint-spec` commit `2df967e4149c31a71b515d55093835d84905494e` (T51 landed; T60 unlanded), matching decision 0018 Section 1 and `PublishWireContract` (overriding `.scratch/mvp-client/README.md`'s `6778e9b`).
- **Enum, entity, and method names:** `PublishOutcome` (`created | new_key | superseded | stale`, excluding `equal_rank`), `PublishCall` (`session`, `pocket_key`, `record_key`, `rank`, `payload`, `result`, `publish_state`, `wire/config.min_rank` = `-9223372036854775808`, `wire/config.max_rank` = `9223372036854775807`), and `PachinkoClient.publish(pocket_key, record_key, rank, payload) -> PublishOutcome` all match decision 0018 sections 3, 4, 5, and 7.
- **Wire contract and lifecycle precedence:** `PUT /pockets/{pocket_key}/records/{record_key}` with exact two-key body `{"rank": <int>, "payload": "<base64>"}`, path-segment encoding (`/` as `%2F`, `.` as `%2E`, `..` as `%2E%2E`), strict `bytes` payload with canonical padded base64, signed 64-bit `rank`, open-client guard (`session.state = open and (session.owns_http_client or not session.supplied_client_closed)`) ahead of argument checks (`ClientClosedError` on unentered/closed client regardless of arguments), `409 equal_rank -> EqualRankError`, 11-row refusal map (never `PullTimeoutError`), fail-closed `ProtocolError` on `414`, empty `404`, `201`, unknown/malformed `outcome`, or status mismatch, and no automatic retries all match decision 0018 sections 3, 4, 5, and 6.
- **Batch publish scope:** `BatchPublishOutcome`, `PublishRecord`, `BatchPublishResult`, `BatchPublishCall`, `PublishBatchWireContract`, `BatchPublishWireSurface`, `PublishBatchCliCommand`, and batch rules belong to ticket 08 and are left untouched.
- **PROPOSED spec amendments for design review (committed first in `da61367`; `just spec-gate`: `MANAGER TO RUN`):** Decision 0018 is silent on the two CLI points below, and read literally 0018 would send a closed stdin (`sys.stdin is None`, raising `AttributeError` on `sys.stdin.buffer`) to the exit `1` `internal_error` fallback. Both are proposed amendments from the manager, committed to `@guarantee PublishCliCommand` in `docs/specs/publish.allium` (`da61367`) for the `design` review to evaluate, and will be listed under **Spec divergence** in the hand-back:
  - **(a) Base URL required before payload read:** `publish` checks `--base-url` / `PACHINKO_BASE_URL` via `_require_cli_options(ctx)` before reading `--payload-file` / stdin, so a missing base URL exits `2` with `{"error": "invalid_argument", "message": ...}` on stderr (empty stdout, zero requests) and never waits on stdin.
  - **(b) Closed or unreadable stdin treated as unreadable `PATH`:** When `--payload-file` is `"-"` (default or explicit) and stdin is closed (`sys.stdin is None`) or unreadable (`OSError` / closed buffer), `publish` writes `{"error": "invalid_argument", "message": "<detail>"}` naming `"-"` and the reason (OS reason on `OSError`, or closed/unavailable stdin) to stderr (empty stdout), sends zero requests, and exits `2`.

### Decision 0018 precedence over ticket wording and line 23 correction

- **CLI payload option (ticket lines 6 and 64):** Decision 0018 Section 9 specifies one binary-safe option, `--payload-file PATH` (default `"-"` for binary stdin), with no positional payload argument and no inline-text flag. CLI checkbox 1 is implemented and verified on 0018's reading.
- **Interface controls (ticket lines 68–69):** Per decision 0018 Section 7, `PublishOutcome` (`StrEnum` in `_types.py`) goes into `pachinko_client.__all__` only (29 names) and stays out of `tach.toml` `expose` because `cli.py` reads `.value` inline without importing `PublishOutcome`. `tach.toml`, `docs/boundaries.md`, `tests/test_boundaries.py`, and `scripts/check_boundaries.py` therefore do not change, and no new module is added so `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py` do not change. CLI checkbox 3 is verified on 0018's reading.
- **URL length boundary (ticket line 23):** Measured on `httpx2 2.18.1` (matching decision 0018 Section 4), `httpx2` limits each URL string it parses to 65,536 characters — the relative route path on an owned client and the absolute URL on a caller-supplied client. Because `respx2` itself re-parses the absolute URL, an owned-client request under `respx2` whose route path is `<= 65,536` characters while the full absolute URL is `> 65,536` characters also raises `httpx2.InvalidURL` even though the real wire carries it. Tests therefore do not assert an owned-client boundary in that band: owned-client overflow uses a route path of `>= 65,537` characters, and caller-supplied client tests verify the exact absolute-URL boundary at `65,536` (sent) and `65,537` (refused with `InvalidArgumentError`, `__cause__` is `httpx2.InvalidURL`, 0 recorded calls).

### Shared files that change (and files left untouched)

Ticket 05 runs in parallel on another branch and edits overlapping shared files; edits stay minimal and alphabetical.

| File | Phase 2 change |
| --- | --- |
| `docs/specs/publish.allium` | Already amended in `da61367` with proposed single-publish CLI guarantees (a) and (b) (batch text untouched). |
| `src/pachinko_client/_types.py` | Add `PublishOutcome(StrEnum)` (`CREATED`, `NEW_KEY`, `SUPERSEDED`, `STALE`). |
| `src/pachinko_client/_client.py` | Add `PachinkoClient.publish(pocket_key, record_key, rank, payload) -> PublishOutcome`, reusing `_active_http_client`, `validate_identifier`, `encode_path_segment`, `validate_rank`, `encode_payload`, `_request`, `parse_json_object` / `require_enum`, and `_decode_refusal`. |
| `src/pachinko_client/__init__.py` | Import and export `"PublishOutcome"` alphabetically in `__all__` (29 names). |
| `src/pachinko_client/cli.py` | Add `_read_payload_bytes` (sync read before `anyio.run`, handling `sys.stdin is None` and `OSError`) and `publish_command` (`_require_cli_options` -> `_read_payload_bytes` -> `_run_client_command`), reusing `ERROR_EXIT_CODES` and `_DataOutcome.OK` with zero literal exit codes and no new `pachinko_client` imports. |
| `tests/test_api.py` | Add `"PublishOutcome"` alphabetically to `EXPECTED_PUBLIC_ALL`. |
| `scripts/wheel_smoke.py` | Add `"PublishOutcome"` alphabetically to `EXPECTED_PUBLIC_ALL` and `"publish"` alphabetically to `required_help_tokens`. |
| `tests/test_wheel_smoke.py` | Add `publish` alphabetically to the two `help_line` fakes in `test_smoke_strips_hostile_proxy_env_vars_for_probe` and `test_smoke_fails_when_probe_exits_zero_or_writes_stdout`. |
| `tests/test_cli.py` | Add `"publish"` alphabetically to both help token lists (`test_help_lists_version_option_and_command` and `test_no_arguments_prints_help_and_exits_2`). |
| `README.md` | Update the Status paragraph to name `publish` alongside `healthz` and `readyz` and drop `publish` from the remaining routes list. |
| `AGENTS.md` | Update line 3 to name `publish` alongside `healthz` and `readyz`. |

Shared files explicitly left untouched: `tach.toml`, `docs/boundaries.md`, `tests/test_boundaries.py`, `scripts/check_boundaries.py`, `REQUIRED_PACKAGE_FILES` / `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`, `tests/conftest.py` (both-backends audit untouched; no empty-argname parametrization), `docs/decisions/0018-mvp-client-scope.md`, `docs/decisions/0019-client-spec-layout-and-wire-imports.md`, `tests/test_pact.py`, `tests/test_respx2.py`, `pyproject.toml`, and `uv.lock`.

### New test files and cases mapped to ticket checkboxes

HTTP test doubles are Pact and `respx2` only (no monkeypatched `httpx2.AsyncClient`, no custom transport, no TCP listener). All async tests run on both `asyncio` and `trio` through the shared `anyio_backend` fixture with no overrides or empty-argname parametrization.

1. **`tests/test_publish.py`** (Library checkboxes 1–7; Contract and client tests checkboxes 1 [respx2-only refusals] and 2):
   - **All four outcomes & exact two-key body (Library #1, #4):** parametrized across `created`, `new_key`, `superseded`, `stale`; asserts `PublishOutcome` return value, `PUT` method, exact `request.url.raw_path`, decoded request JSON equals exact two-key dict `{"rank": <int>, "payload": "<base64>"}` (no extra field), and extra unknown fields on HTTP `200` are ignored.
   - **Path-segment encoding & key validation (Library #2):** parametrized across plain, `"a/b"` (`a%2Fb`), `"%"` (`%25`), `"a b"` (`a%20b`), `"é"` (`%C3%A9`), `"."` (`%2E`), and `".."` (`%2E%2E`) in each of `pocket_key` and `record_key`, asserting exact `request.url.raw_path` (with and without base-URL path prefix). Invalid keys (empty `""`, non-`str`, lone UTF-16 surrogate) in each of `pocket_key` and `record_key` raise `InvalidArgumentError` naming the argument with zero recorded calls.
   - **Empty keys, URL length boundaries, and router edge statuses (Library #3):**
     - empty `pocket_key` and empty `record_key` refused on the client with `InvalidArgumentError` and zero calls;
     - owned client route path `>= 65,537` chars raises `InvalidArgumentError` with `__cause__` of `httpx2.InvalidURL` and zero calls;
     - caller-supplied client exact absolute URL boundary: `65,536` chars sent (`call_count == 1`), `65,537` chars refused with `InvalidArgumentError`, `__cause__` of `httpx2.InvalidURL`, and zero calls;
     - HTTP `414` with empty body and router's empty HTTP `404` (both via `respx2` with short keys) raise `ProtocolError` with matching `status_code` and `body_excerpt is None`.
   - **Signed 64-bit rank bounds and types (Library #5):** `-2**63`, `0`, and `2**63 - 1` round-trip in the request JSON; `-2**63 - 1`, `2**63`, `bool` (`True`, `False`), and non-`int` raise `InvalidArgumentError` with zero calls.
   - **Payloads (Library #6):** empty `b""` (`""`), padded payload (`b"hello"` -> `"aGVsbG8="`), and non-UTF-8 bytes (`b"\x00\xff\xfe\r\n"`) round-trip as canonical padded base64; non-`bytes` (`str`, `bytearray`, `memoryview`, `None`, `int`) raise `InvalidArgumentError` with zero calls.
   - **Owned vs. supplied client and closed-client precedence (Library #1):** both owned and caller-supplied `httpx2.AsyncClient` work (including base-URL path prefix); unentered (`NEW`), exited (`CLOSED`), and closed caller-supplied clients raise `ClientClosedError` even when given invalid arguments (`""`, out-of-range rank, non-`bytes` payload) with zero calls.
   - **Refusals, no retries, fail-closed protocol checks, and transport errors (Library #7, Contract #1 respx2 subset, Contract #2):**
     - `409 equal_rank` -> `EqualRankError`;
     - `413 body_too_large` -> `BodyTooLargeError`;
     - `400 bad_request` -> `BadRequestError`;
     - `408 request_timeout` -> `RequestTimeoutError` (not `PullTimeoutError`), asserting `call_count == 1` (not retried);
     - `503 not_ready` -> `NotReadyError`, asserting `call_count == 1`;
     - unknown `outcome` (`"equal_rank"`, `"unknown"`, `""`), missing `outcome`, wrongly typed `outcome` (`123`, `None`, `True`, `[]`), non-object/invalid JSON `200`, refusal code at an unexpected status (e.g. `400 equal_rank`, `409 bad_request`), unknown refusal code, and HTTP `201` -> `ProtocolError`;
     - `httpx2.ConnectError` -> `TransportError` (`__cause__` preserved, `call_count == 1`);
     - `httpx2.ReadTimeout` -> `TransportTimeoutError` (`__cause__` preserved, `call_count == 1`).

2. **`tests/test_publish_pact.py`** (Contract and client tests checkbox 1; Library checkboxes 1, 2, 4, 6, 7):
   - Uses the shared `pact_server` fixture (all interactions write into one `/pacts/` file with unique description + provider state), each driven through real `PachinkoClient.publish(...)`:
     - **`created`:** `PUT /pockets/orders%2F2026/records/item%2F1` (keys containing `/` encoded as `%2F`) with exact two-key body `{"rank": 1, "payload": "aGVsbG8="}` (`b"hello"`, base64 ending in `=`) -> `200 {"outcome": "created"}` -> `PublishOutcome.CREATED`.
     - **`new_key`:** `PUT /pockets/orders/records/rec-2` with `{"rank": 10, "payload": "aGVsbG8="}` -> `200 {"outcome": "new_key"}` -> `PublishOutcome.NEW_KEY`.
     - **`superseded`:** `PUT /pockets/orders/records/rec-1` with `{"rank": 10, "payload": "bmV3"}` -> `200 {"outcome": "superseded"}` -> `PublishOutcome.SUPERSEDED`.
     - **`stale`:** `PUT /pockets/orders/records/rec-1` with `{"rank": 5, "payload": "b2xk"}` -> `200 {"outcome": "stale"}` -> `PublishOutcome.STALE`.
     - **`equal_rank` (`409`):** `PUT /pockets/orders/records/rec-1` with `{"rank": 10, "payload": "ZHVw"}` -> `409 {"error": "equal_rank", "message": pact.match.type(...)}` -> raises `EqualRankError`.
     - **`payload_too_large` (`413`):** provider state sets a small payload limit (4 bytes) so the pact file stays tiny; `PUT /pockets/orders/records/rec-big` with `{"rank": 1, "payload": "aGVsbG8="}` (5 bytes) -> `413 {"error": "payload_too_large", "message": pact.match.type(...)}` -> raises `PayloadTooLargeError`.

3. **`tests/test_cli_publish.py`** (CLI checkboxes 1 and 2):
   - **All four outcomes (`CliRunner` + `respx2`):** `created`, `new_key`, `superseded`, `stale` -> stdout single-line JSON `{"outcome": "<value>"}`, empty stderr, exit `0`.
   - **All refusal classes `publish` can meet (`CliRunner` + `respx2`):** `bad_request` (20), `equal_rank` (21), `payload_too_large` (27), `body_too_large` (28), `not_ready` (29), `request_timeout` (30) -> empty stdout, full stderr JSON `{"error", "status_code", "message"}`, exact exit code.
   - **Transport and protocol errors (`CliRunner` + `respx2`):** `ConnectError` (exit `10`, `transport_error`), `ReadTimeout` (exit `11`, `transport_timeout`), unknown outcome / HTTP `414` (exit `12`, `protocol_error` with `status_code`).
   - **Payload inputs and binary safety:**
     - `--payload-file <path>` reading binary bytes (including `\xff`, `\x00`, `\r\n`) from a file;
     - default stdin (omitted `--payload-file`) and explicit `--payload-file -` reading binary bytes including `\xff`, `\x00`, `\r\n` via `CliRunner`;
     - installed console script subprocess binary-stdin test against Pact (`managed_pact_harness(..., should_publish=lambda: False)`, matching `tests/test_pact.py`'s subprocess pattern), piping `b"\xff\x00\xfe\r\nabc"` directly into `pachinko-client --base-url <url> publish ...` and asserting exact wire base64, stdout `{"outcome": "created"}`, empty stderr, exit `0`.
   - **Unreadable paths and closed stdin:**
     - missing file path and directory path -> exit `2`, empty stdout, stderr `invalid_argument` JSON naming the path as given and OS reason, zero requests;
     - closed stdin via installed console script subprocess `subprocess.run(["/bin/sh", "-c", 'exec "$0" "$@" <&-', script, ...])` targeting a closed loopback port -> exit `2` (never `10`), empty stdout, stderr `invalid_argument` JSON naming `"-"`.
   - **Base-URL-before-read ordering:** missing `--base-url` / `PACHINKO_BASE_URL` with a missing `--payload-file` or default `"-"` exits `2` with missing-base-url `invalid_argument` JSON before reading any payload, zero requests.
   - **Rank and key CLI edge cases:** negative rank (`-42`, `-2**63`) succeeds; out-of-range rank (`2**63`, `-2**63 - 1`) exits `2` with `invalid_argument` JSON and zero requests; empty key exits `2` with zero requests; non-UTF-8 argv key (surrogate-escaped bytes via installed subprocess / `os.fsdecode`) exits `2` with `invalid_argument` JSON and zero requests.

4. **Updated existing test and script files (CLI checkbox 3):** `tests/test_api.py`, `scripts/wheel_smoke.py`, `tests/test_wheel_smoke.py`, and `tests/test_cli.py` (as listed in the shared-file table above).

### Order of red-green steps (Phase 2)

1. **Library `PublishOutcome` and `PachinkoClient.publish` (red -> green):**
   - Write `tests/test_publish.py` and `tests/test_publish_pact.py`; confirm red.
   - Add `PublishOutcome` to `src/pachinko_client/_types.py`, export it in `src/pachinko_client/__init__.py`, and implement `PachinkoClient.publish` in `src/pachinko_client/_client.py` reusing ticket 03's shared seams; run `pytest tests/test_publish.py tests/test_publish_pact.py` and `mypy` until green.
   - Record Pact `created` fail-then-pass evidence (unencoded key / unpadded payload failing, then passing; `MANAGER TO RUN` if unavailable in sandbox).
2. **CLI `publish` command (red -> green):**
   - Write `tests/test_cli_publish.py` and add `"publish"` to both token lists in `tests/test_cli.py`; confirm red.
   - Add `_read_payload_bytes` and `publish_command` to `src/pachinko_client/cli.py` reusing `_require_cli_options`, `_run_client_command`, `ERROR_EXIT_CODES`, and `_DataOutcome.OK`; run `pytest tests/test_cli_publish.py tests/test_cli.py` and `mypy` until green.
   - Record binary-stdin fail-then-pass evidence (text-mode read failing, then passing; `MANAGER TO RUN` if unavailable in sandbox).
3. **Surface controls and docs (red -> green):**
   - Update `tests/test_api.py`, `scripts/wheel_smoke.py`, and `tests/test_wheel_smoke.py` for `PublishOutcome` and `publish`; update implemented-routes sentences in `README.md` and `AGENTS.md` (line 3).
   - Run `mypy` and full `pytest` suite once at the end.
4. **Hand-back draft:**
   - Append `## Hand-back` to this ticket with review table placeholder, fail-then-pass evidence (`MANAGER TO RUN` where sandbox cannot run), wire facts with `http-api.md` sections at `2df967e4149c31a71b515d55093835d84905494e`, router-edge risks with T60 sections, the four `respx2`-only refusals with reasons, checkboxes read through 0018, the line 23 correction, and spec divergence for proposed amendments (a) and (b).
