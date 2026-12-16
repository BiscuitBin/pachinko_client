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

**Status:** done

## Library

- [x] The publish method exists with the name and result type 0018 gives. It sends the request above and decodes every outcome and refusal.
- [x] Keys are percent-encoded with ticket 03's shared path-segment encoder. Tests cover a plain key, and keys with `/`, `%`, a space and non-ASCII text, in each of the pocket key and the record key. A key that 0018's key checks allow is sent, and the test asserts its exact path on the wire: a `/` is sent as `%2F`, which the pinned service decodes. A key that 0018's checks refuse is refused before sending, and the respx2 router records no call.
- [x] An empty pocket key, an empty record key and a URL too long for `httpx2` are handled as 0018 says, with a test for each: refused on the client, or sent and mapped from the answer (the router's 404 for an empty record key), or for the long URL, mapped from `httpx2.InvalidURL`.
- [x] The request body holds exactly `rank` and `payload`. A test asserts the decoded body equals that two-key object, so that no extra field, which the pin refuses, is ever sent.
- [x] A rank at each end of the signed 64-bit range round-trips. A rank outside the range is handled as 0018 says, and is never sent silently truncated.
- [x] Payloads round-trip as bytes, including empty and non-UTF-8 bytes.
- [x] `equal_rank` reaches the caller as 0018's error model says.

## Contract and client tests

- [x] A Pact interaction for each outcome (`created`, `new_key`, `superseded`, `stale`) and for each refusal that a provider state can provoke from a well-formed request at a reasonable size: `equal_rank` and `payload_too_large`. Each is driven through the real client.
  - Test these through respx2 instead of Pact, and name each one with its reason in the hand-back:
    - `body_too_large`: provoking it needs a body over the service's 16 MiB default, which would bloat every pact file. Ticket 08 does the same.
    - `bad_request`: the real client never sends a malformed body.
    - 408: it depends on timing that no provider state fixes.
    - 503 `not_ready`: it depends on the service shutting down.
- [x] respx2 tests cover client-side behaviour:
  - each unknown outcome;
  - a refusal at an unexpected status;
  - a 408 that is not retried;
  - a transport error.

## CLI

- [x] The publish command reads its payload from an argument, a file or `-` for stdin, as 0018 says, and is binary-safe: a non-UTF-8 payload from stdin is published byte for byte.
- [x] Output and exit codes follow 0018 for each outcome and each refusal class. Tests cover each.
- [x] The interface controls are updated in the same change, and each stays an exact list:
  - `__all__`, and the exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`;
  - for each new name the CLI imports, `tach.toml` `expose`, its stated-exactly block (ticket 03), and the exact-imports assertion in `tests/test_boundaries.py`. A name only library callers use stays out of `expose`.
  - every new module in `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`.

## Done

- [x] `just check` passes
- [x] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [x] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Re-run `just check`, then run the `handback` review, and fix or rebut each finding.
- [x] Fail-then-pass evidence in the hand-back:
  - the Pact `created` interaction failing when the client sends an unencoded key or an unpadded payload, then passing;
  - the binary-stdin CLI test failing on a text-mode read, then passing.
- [x] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections. The router edges above are listed as risks, with their T60 sections, because `http-api.md` does not state them.

## Test plan

### Spec confirmation and proposed amendments

Checked the single-publish portion of [`docs/specs/publish.allium`](../../../docs/specs/publish.allium) (`PublishOutcome`, `PublishCall`, `PublishLibrarySurface` / `@guarantee PublishWireContract`, `PublishWireSurface`, `PublishCliSurface` / `@guarantee PublishCliCommand`, and rules `CallPublish`, `RejectInvalidPublishInput`, `DeliverPublishOutcome`, `DeliverPublishRefusal`, `FailPublishCall`, `RunCliPublishOk`) by eye against [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) (sections 3, 4, 5, 7, and 9), [decision 0019](../../../docs/decisions/0019-client-spec-layout-and-wire-imports.md), and [docs/terminology.md](../../../docs/terminology.md):

- **Authoritative pin:** `BiscuitBin/pachinko` branch `quint-spec` commit `2df967e4149c31a71b515d55093835d84905494e` (T51 landed; T60 unlanded), matching decision 0018 Section 1 and `PublishWireContract` (overriding `.scratch/mvp-client/README.md`'s `6778e9b`).
- **Enum, entity, and method names:** `PublishOutcome` (`created | new_key | superseded | stale`, excluding `equal_rank`), `PublishCall` (`session`, `pocket_key`, `record_key`, `rank`, `payload`, `result`, `publish_state`, `wire/config.min_rank` = `-9223372036854775808`, `wire/config.max_rank` = `9223372036854775807`), and `PachinkoClient.publish(pocket_key, record_key, rank, payload) -> PublishOutcome` all match decision 0018 sections 3, 4, 5, and 7.
- **Wire contract and lifecycle precedence:** `PUT /pockets/{pocket_key}/records/{record_key}` with exact two-key body `{"rank": <int>, "payload": "<base64>"}`, path-segment encoding (`/` as `%2F`, `.` as `%2E`, `..` as `%2E%2E`), strict `bytes` payload with canonical padded base64, signed 64-bit `rank`, open-client guard (`session.state = open and (session.owns_http_client or not session.supplied_client_closed)`) ahead of argument checks (`ClientClosedError` on unentered/closed client regardless of arguments), `409 equal_rank -> EqualRankError`, 11-row refusal map (never `PullTimeoutError`), fail-closed `ProtocolError` on `414`, empty `404`, `201`, unknown/malformed `outcome`, or status mismatch, and no automatic retries all match decision 0018 sections 3, 4, 5, and 6.
- **Batch publish scope:** `BatchPublishOutcome`, `PublishRecord`, `BatchPublishResult`, `BatchPublishCall`, `PublishBatchWireContract`, `BatchPublishWireSurface`, `PublishBatchCliCommand`, and batch rules belong to ticket 08 and are left untouched.
- **PROPOSED spec amendments accepted in design review (committed in `da61367` and clarified for closed-buffer `ValueError` in the plan-update commit; `alliumpy gate`: passed, 0 errors, 0 warnings, 0 findings):** Neither Astra nor Neon found that (a) or (b) contradicts decision 0018, so both stay and will be listed under **Spec divergence** in the hand-back:
  - **(a) Base URL required before payload read:** `publish` checks `--base-url` / `PACHINKO_BASE_URL` via `_require_cli_options(ctx)` before reading `--payload-file` / stdin, so a missing base URL exits `2` with `{"error": "invalid_argument", "message": ...}` on stderr (empty stdout, zero requests) and never waits on stdin.
  - **(b) Closed or unreadable stdin treated as unreadable `PATH`:** When `--payload-file` is `"-"` (default or explicit) and stdin is closed (`sys.stdin is None`) or unreadable (`OSError` or closed-buffer `ValueError`), `publish` writes `{"error": "invalid_argument", "message": "<detail>"}` naming `"-"` and the reason (OS reason on `OSError`, closed-buffer `ValueError`, or closed stdin) to stderr (empty stdout), sends zero requests, and exits `2`.

### Decision 0018 precedence over ticket wording and line 23 correction

- **CLI payload option (ticket lines 6 and 64):** Decision 0018 Section 9 specifies one binary-safe option, `--payload-file PATH` (default `"-"` for binary stdin, typed `str` so paths are preserved verbatim per DN4), with no positional payload argument and no inline-text flag. CLI checkbox 1 is implemented and verified on 0018's reading.
- **Interface controls (ticket lines 68–69):** Per decision 0018 Section 7, `PublishOutcome` (`StrEnum` in `_types.py`) goes into `pachinko_client.__all__` only (29 names) and stays out of `tach.toml` `expose` because `cli.py` reads `.value` inline without importing `PublishOutcome`. `tach.toml`, `docs/boundaries.md`, `tests/test_boundaries.py`, and `scripts/check_boundaries.py` therefore do not change, and no new module is added so `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py` do not change. CLI checkbox 3 is verified on 0018's reading.
- **URL length boundary (ticket line 23):** Measured on `httpx2 2.18.1` (matching decision 0018 Section 4), `httpx2` limits each URL string it parses to 65,536 characters — the relative route path on an owned client and the absolute URL on a caller-supplied client. Because `respx2` itself re-parses the absolute URL, an owned-client request under `respx2` whose route path is `<= 65,536` characters while the full absolute URL is `> 65,536` characters also raises `httpx2.InvalidURL` even though the real wire carries it. Tests therefore do not assert an owned-client boundary in that band: owned-client overflow uses a route path of `>= 65,537` characters, and caller-supplied client tests verify the exact absolute-URL boundary at `65,536` (sent) and `65,537` (refused with `InvalidArgumentError`, `__cause__` is `httpx2.InvalidURL`, 0 recorded calls).

### Design review updates (DA1–DA3, DN1–DN6)

- **DA1 & DN1 (accepted; one DN1 sub-point rebutted):** `_read_payload_bytes(payload_file: str) -> bytes` wraps both stdin (`sys.stdin is None` -> `InvalidArgumentError("Cannot read payload from '-': stdin is closed.")`; else `sys.stdin.buffer.read()`) and file (`Path(payload_file).read_bytes()`) in one `try ... except (OSError, ValueError) as exc` block raising `InvalidArgumentError(f"Cannot read payload from {payload_file!r}: {reason}") from exc` (handling closed-buffer `ValueError` from DA1/DN1, write-only stdin `OSError` from DA1/DN1, and NUL-byte path `ValueError` from DN1). `publish_command` catches `InvalidArgumentError` around `_read_payload_bytes`, writes `_write_json_stderr(_format_error_payload(exc))`, and raises `typer.Exit(code=ERROR_EXIT_CODES[InvalidArgumentError])`. Rebutted sub-point of DN1: no handling is added for a `sys.stdin` lacking `.buffer`, because in the console script `sys.stdin` is either a `TextIOWrapper` with `.buffer` or `None` for every fd 0 state (open, closed, write-only, `/dev/null`).
- **DA2 (accepted):** `tests/test_publish.py` and `tests/test_cli_publish.py` add the five missing refusal rows (`409 lease_not_active`, `403 lease_not_yours`, `404 record_not_held`, `409 mark_conflict`, `413 too_many_rows`) through real `publish` (asserting `.status_code`, `.code`, and verbatim `.message` on library, and full JSON with exit codes `22`–`26` on CLI).
- **DA3 (accepted):** `tests/test_cli_publish.py` adds CLI tests for an empty payload (`b""`) from an empty file, default stdin, and explicit `"-"` (wire `"payload": ""`).
- **DN2 (accepted):** Base-URL-before-payload-read ordering is proved in a subprocess with stdin closed (`<&-`), asserting the missing-base-URL message (not the stdin message) across no `--base-url`, `--base-url ""`, and `PACHINKO_BASE_URL=""`, each with default and explicit `"-"`.
- **DN3 (accepted):** `tests/test_publish.py` adds owned-client and supplied `httpx2.AsyncClient(follow_redirects=True)` tests for `200` invalid UTF-8 (`charset=latin-1`), `200` with `NaN`/`Infinity`/`-Infinity`, `204`, and `307` with `Location` (`ProtocolError`, 1 call, redirect target never called).
- **DN4 (accepted):** `payload_file` is typed `str` (not `Path`), naming the exact path as given in errors, tested with `"./missing//file.bin"`, `""`, a missing file, and a directory.
- **DN5 (accepted):** `tests/test_cli_publish.py` adds missing `--rank`, unknown `--payload`, and extra third positional argument (each exit `2`, Typer usage text, zero requests); empty and non-UTF-8 argv keys in both `pocket_key` and `record_key`; and rank `2**63 - 1`.
- **DN6 (accepted):** `tests/test_publish.py` proves unlanded T60 key rules are not enforced: keys containing NUL (`\x00`), CR (`\r`), and LF (`\n`) travel as `%00`, `%0D`, `%0A`, and a 1,025-byte key is sent, in both `pocket_key` and `record_key` positions.

### Shared files that change (and files left untouched)

Ticket 05 runs in parallel on another branch and edits overlapping shared files; edits stay minimal and alphabetical.

| File | Phase 2 change |
| --- | --- |
| `docs/specs/publish.allium` | Amended in `da61367` and plan-update commit with single-publish CLI guarantees (a) and (b) including closed-buffer `ValueError` (batch text untouched). |
| `src/pachinko_client/_types.py` | Add `PublishOutcome(StrEnum)` (`CREATED`, `NEW_KEY`, `SUPERSEDED`, `STALE`). |
| `src/pachinko_client/_client.py` | Add `PachinkoClient.publish(pocket_key, record_key, rank, payload) -> PublishOutcome`, reusing `_active_http_client`, `validate_identifier`, `encode_path_segment`, `validate_rank`, `encode_payload`, `_request`, `parse_json_object` / `require_enum`, and `_decode_refusal`. |
| `src/pachinko_client/__init__.py` | Import and export `"PublishOutcome"` alphabetically in `__all__` (29 names). |
| `src/pachinko_client/cli.py` | Add `_read_payload_bytes(payload_file: str) -> bytes` (sync read before `anyio.run`, handling `sys.stdin is None`, `OSError`, and closed-buffer `ValueError`) and `publish_command` (`_require_cli_options` -> `_read_payload_bytes` catching `InvalidArgumentError` -> `_run_client_command`), reusing `ERROR_EXIT_CODES` and `_DataOutcome.OK` with zero literal exit codes and no new `pachinko_client` imports. |
| `tests/test_api.py` | Add `"PublishOutcome"` alphabetically to `EXPECTED_PUBLIC_ALL`. |
| `scripts/wheel_smoke.py` | Add `"PublishOutcome"` alphabetically to `EXPECTED_PUBLIC_ALL` and `"publish"` alphabetically to `required_help_tokens`. |
| `tests/test_wheel_smoke.py` | Add `publish` alphabetically to the two `help_line` fakes in `test_smoke_strips_hostile_proxy_env_vars_for_probe` and `test_smoke_fails_when_probe_exits_zero_or_writes_stdout`. |
| `tests/test_cli.py` | Add `"publish"` alphabetically to both help token lists (`test_help_lists_version_option_and_command` and `test_no_arguments_prints_help_and_exits_2`). |
| `README.md` | Update the Status paragraph to name `publish` alongside `healthz` and `readyz` and drop `publish` from the remaining routes list. |
| `AGENTS.md` | Update line 3 to name `publish` alongside `healthz` and `readyz`. |

Shared files explicitly left untouched: `tach.toml`, `docs/boundaries.md`, `tests/test_boundaries.py`, `scripts/check_boundaries.py`, `REQUIRED_PACKAGE_FILES` / `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`, `tests/conftest.py` (both-backends audit untouched; no empty-argname parametrization), `docs/decisions/0018-mvp-client-scope.md`, `docs/decisions/0019-client-spec-layout-and-wire-imports.md`, `tests/test_pact.py`, and `tests/test_respx2.py`. (`pyproject.toml` and `uv.lock` were on this list until item 5 of the test files below added `inline-snapshot`.)

### New test files and cases mapped to ticket checkboxes

HTTP test doubles are Pact and `respx2` only (no monkeypatched `httpx2.AsyncClient`, no custom transport, no TCP listener). All async tests run on both `asyncio` and `trio` through the shared `anyio_backend` fixture with no overrides or empty-argname parametrization.

1. **`tests/test_publish.py`** (Library checkboxes 1–7; Contract and client tests checkboxes 1 [respx2-only refusals] and 2):
   - **All four outcomes & exact two-key body (Library #1, #4):** parametrized across `created`, `new_key`, `superseded`, `stale`; asserts `PublishOutcome` return value, `PUT` method, exact `request.url.raw_path`, decoded request JSON equals exact two-key dict `{"rank": <int>, "payload": "<base64>"}` (no extra field), and extra unknown fields on HTTP `200` are ignored.
   - **Path-segment encoding & key validation (Library #2, DN6):** parametrized across plain, `"a/b"` (`a%2Fb`), `"%"` (`%25`), `"a b"` (`a%20b`), `"é"` (`%C3%A9`), `"."` (`%2E`), and `".."` (`%2E%2E`) in each of `pocket_key` and `record_key`, asserting exact `request.url.raw_path` (with and without base-URL path prefix). Also proves unlanded T60 key rules are not enforced: NUL (`\x00` -> `%00`), CR (`\r` -> `%0D`), LF (`\n` -> `%0A`), and a 1,025-byte key are sent in both `pocket_key` and `record_key` positions. Invalid keys (empty `""`, non-`str`, lone UTF-16 surrogate) in each of `pocket_key` and `record_key` raise `InvalidArgumentError` naming the argument with zero recorded calls.
   - **Empty keys, URL length boundaries, and router edge statuses (Library #3):**
     - empty `pocket_key` and empty `record_key` refused on the client with `InvalidArgumentError` and zero calls;
     - owned client route path `>= 65,537` chars raises `InvalidArgumentError` with `__cause__` of `httpx2.InvalidURL` and zero calls;
     - caller-supplied client exact absolute URL boundary: `65,536` chars sent (`call_count == 1`), `65,537` chars refused with `InvalidArgumentError`, `__cause__` of `httpx2.InvalidURL`, and zero calls;
     - HTTP `414` with empty body and router's empty HTTP `404` (both via `respx2` with short keys) raise `ProtocolError` with matching `status_code` and `body_excerpt is None`.
   - **Signed 64-bit rank bounds and types (Library #5):** `-2**63`, `0`, and `2**63 - 1` round-trip in the request JSON; `-2**63 - 1`, `2**63`, `bool` (`True`, `False`), and non-`int` raise `InvalidArgumentError` with zero calls.
   - **Payloads (Library #6):** empty `b""` (`""`), padded payload (`b"hello"` -> `"aGVsbG8="`), and non-UTF-8 bytes (`b"\x00\xff\xfe\r\n"`) round-trip as canonical padded base64; non-`bytes` (`str`, `bytearray`, `memoryview`, `None`, `int`) raise `InvalidArgumentError` with zero calls.
   - **Owned vs. supplied client and closed-client precedence (Library #1):** both owned and caller-supplied `httpx2.AsyncClient` work (including base-URL path prefix); unentered (`NEW`), exited (`CLOSED`), and closed caller-supplied clients raise `ClientClosedError` even when given invalid arguments (`""`, out-of-range rank, non-`bytes` payload) with zero calls.
   - **All 11 refusal rows, no retries, fail-closed protocol checks, and transport errors (Library #7, Contract #1 respx2 subset, Contract #2, DN3 + DA2):**
     - all 11 refusal rows through real `publish` (`400 bad_request`, `403 lease_not_yours`, `404 record_not_held`, `408 request_timeout` [not `PullTimeoutError`, `call_count == 1`], `409 equal_rank`, `409 lease_not_active`, `409 mark_conflict`, `413 too_many_rows`, `413 payload_too_large`, `413 body_too_large`, `503 not_ready` [`call_count == 1`]), asserting `.status_code`, `.code`, and verbatim `.message` on every refusal;
     - unknown `outcome` (`"equal_rank"`, `"unknown"`, `""`), missing `outcome`, wrongly typed `outcome` (`123`, `None`, `True`, `[]`), non-object/invalid JSON `200`, refusal code at an unexpected status (e.g. `400 equal_rank`, `409 bad_request`), unknown refusal code, and HTTP `201` -> `ProtocolError`;
     - for both owned clients and a caller-supplied `httpx2.AsyncClient(follow_redirects=True)`: `200` with invalid UTF-8 under `charset=latin-1`, `200` with `NaN`, `Infinity`, and `-Infinity`, `204`, and `307` with a `Location` header (`ProtocolError`, `call_count == 1`, redirect target never called);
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

3. **`tests/test_cli_publish.py`** (CLI checkboxes 1 and 2; DA1, DA2, DA3, DN1, DN2, DN3, DN4, DN5):
   - **All four outcomes (`CliRunner` + `respx2`):** `created`, `new_key`, `superseded`, `stale` -> stdout single-line JSON `{"outcome": "<value>"}`, empty stderr, exit `0`.
   - **All 11 refusal classes (`CliRunner` + `respx2`, DN3 + DA2):** `bad_request` (20), `equal_rank` (21), `lease_not_active` (22), `lease_not_yours` (23), `record_not_held` (24), `mark_conflict` (25), `too_many_rows` (26), `payload_too_large` (27), `body_too_large` (28), `not_ready` (29), `request_timeout` (30) -> empty stdout, full stderr JSON `{"error", "status_code", "message"}`, exact exit code.
   - **Transport and protocol errors (`CliRunner` + `respx2`):** `ConnectError` (exit `10`, `transport_error`), `ReadTimeout` (exit `11`, `transport_timeout`), unknown outcome / HTTP `414` (exit `12`, `protocol_error` with `status_code`).
   - **Payload inputs and binary safety (DA3, DN5):**
     - `--payload-file <path>` reading binary bytes (including `\xff`, `\x00`, `\r\n`) from a file;
     - default stdin (omitted `--payload-file`) and explicit `--payload-file -` reading binary bytes including `\xff`, `\x00`, `\r\n` via `CliRunner`;
     - empty payload (`b""`) from an empty file, default stdin, and explicit `"-"` -> wire `"payload": ""`;
     - installed console script subprocess binary-stdin test against Pact (`managed_pact_harness(..., should_publish=lambda: False)`, matching `tests/test_pact.py`'s subprocess pattern), piping `b"\xff\x00\xfe\r\nabc"` directly into `pachinko-client --base-url <url> publish ...` and asserting exact wire base64, stdout `{"outcome": "created"}`, empty stderr, exit `0`.
   - **Unreadable paths, closed stdin, write-only stdin, and closed-buffer `ValueError` (DA1, DN1, DN4):**
     - missing file path, `"./missing//file.bin"`, `""`, and a directory path -> exit `2`, empty stdout, stderr `invalid_argument` JSON naming the exact path as given and OS reason, zero requests;
     - installed console script subprocess with stdin closed (`<&-`) and stdin write-only (`0>/dev/null`, giving `"Bad file descriptor"`), each with default and explicit `"-"`, targeting a closed loopback port -> exit `2` (never `10`), empty stdout, stderr `invalid_argument` JSON naming `"-"`;
     - closed-buffer `ValueError` case: monkeypatch `sys.stdin` to a `TextIOWrapper` whose underlying buffer is closed and call `_read_payload_bytes("-")` directly -> raises `InvalidArgumentError` naming `"-"`.
   - **Base-URL-before-read ordering in subprocess with stdin closed (DN2):** no `--base-url`, `--base-url ""`, and `PACHINKO_BASE_URL=""`, each with default and explicit `"-"` under `<&-` -> exit `2`, empty stdout, stderr `invalid_argument` JSON carrying the missing-base-URL message (never the stdin message).
   - **CLI syntax errors, rank limits, and key edge cases (DA3, DN5):**
     - missing `--rank`, unknown `--payload` option, and third positional argument -> exit `2`, empty stdout, Typer usage text on stderr, zero requests;
     - negative rank (`-42`, `-2**63`) and max rank (`2**63 - 1`) succeed with exact integer in JSON body; out-of-range ranks (`2**63`, `-2**63 - 1`) exit `2` with `invalid_argument` JSON and zero requests;
     - empty and non-UTF-8 argv keys for **both** `pocket_key` and `record_key` -> exit `2` with `invalid_argument` JSON and zero requests.

4. **Updated existing test and script files (CLI checkbox 3):** `tests/test_api.py`, `scripts/wheel_smoke.py`, `tests/test_wheel_smoke.py`, and `tests/test_cli.py` (as listed in the shared-file table above).

5. **Inline snapshots (added 2026-12-15 by the maintainer, after the hand-back reviews; [decision 0020](../../../docs/decisions/0020-inline-snapshots.md)):**
   - Every existing assertion stays. Snapshots sit beside them in `tests/test_cli_publish.py`, `tests/test_cli.py`, `tests/test_cli_probes.py` and `tests/test_publish.py`, as whole CLI transcripts, requests sent and errors raised.
   - `tests/snapshot_views.py` renders them, and `tests/test_snapshot_views.py` tests its wrapping, placeholders and escapes.
   - No snapshots: Pact tests, colour tests, the 65,536-character URLs, the 1,025-byte keys, `UNIFIED_EXIT_CODE_CASES`, and text that differs by operating system or Python version.

### Order of red-green steps (Phase 2)

1. **Plan & spec update (commit & push):**
   - Update `docs/specs/publish.allium` (closed-buffer `ValueError` clarification) and `## Test plan` for DA1–DA3 and DN1–DN6; run `spec-gate`; commit and push.
2. **Library `PublishOutcome`, `PachinkoClient.publish`, Pact tests, and `__all__` controls (red -> green, commit & push):**
   - Commit red tests (`tests/test_publish.py`, `tests/test_publish_pact.py`, `tests/test_api.py` `__all__`, `scripts/wheel_smoke.py` `__all__`) first so history shows red.
   - Implement `PublishOutcome` in `src/pachinko_client/_types.py`, export it in `src/pachinko_client/__init__.py`, and implement `PachinkoClient.publish` in `src/pachinko_client/_client.py` reusing ticket 03's shared seams; run `pytest tests/test_publish.py tests/test_publish_pact.py tests/test_api.py`, `mypy`, and `ruff`; capture Pact `created` fail-then-pass evidence; commit and push.
3. **CLI `publish` command, tests, command lists, and docs (red -> green, commit & push):**
   - Commit red tests (`tests/test_cli_publish.py`, updated command lists in `tests/test_cli.py`, `scripts/wheel_smoke.py`, and `tests/test_wheel_smoke.py`) first so history shows red.
   - Implement `_read_payload_bytes` and `publish_command` in `src/pachinko_client/cli.py` and update implemented-routes sentences in `README.md` and `AGENTS.md` (line 3); run `pytest tests/test_cli_publish.py tests/test_cli.py`, `mypy`, and `ruff`; capture binary-stdin fail-then-pass evidence; commit and push.
4. **Full suite verification and hand-back draft (commit & push):**
   - Run full `pytest`, `mypy`, `ruff`, `tach`, `spec-gate`, and `wheel_smoke.py`; tick completed ticket checkboxes; append `## Hand-back` with the DA1–DA3 / DN1–DN6 review table, fail-then-pass evidence, wire facts with `http-api.md` sections at `2df967e4149c31a71b515d55093835d84905494e`, router-edge risks with T60 sections, the four `respx2`-only refusals with reasons, checkboxes read through 0018, the line 23 correction, and spec divergence for (a) and (b); commit and push.

## Hand-back

### Review table

| ID | Reviewer | Moment | Finding | Disposition and commit |
| --- | --- | --- | --- | --- |
| DA1 | Astra | `design` | Reading a closed stdin buffer raises `ValueError` outside the handler; add tests for a closed buffer and a read that raises `OSError`, for default and explicit `"-"`. | Fixed (`9d0a7b5`, `1e19445`, `e02dd77`): `_read_payload_bytes` catches `(OSError, ValueError)` and `publish_command` catches `InvalidArgumentError` to emit stderr JSON and exit `2`; covered by closed-buffer `ValueError` unit test and closed (`<&-`) / write-only (`0>/dev/null`, `OSError`) stdin subprocess tests for default and explicit `"-"`. |
| DA2 | Astra | `design` | Add the five missing refusal rows (`409 lease_not_active`, `403 lease_not_yours`, `404 record_not_held`, `409 mark_conflict`, `413 too_many_rows`) through real `publish` on library and CLI. | Fixed (`9d0a7b5`, `1131c7a`, `1e19445`): added all 11 refusal rows to `tests/test_publish.py` (asserting `.status_code`, `.code`, and verbatim `.message`) and `tests/test_cli_publish.py` (full stderr JSON and exit codes `20`–`30`, including `22`–`26` for the five added rows). |
| DA3 | Astra | `design` | Add CLI tests for an empty payload (`b""`) from an empty file, default stdin, and explicit `"-"` (wire `"payload": ""`). | Fixed (`9d0a7b5`, `1e19445`): added `test_cli_publish_empty_payload_sources` covering empty file, default stdin, and explicit `"-"` in `tests/test_cli_publish.py`. |
| DN1 | Neon | `design` | Closed stdin buffer (`ValueError`), write-only stdin (`OSError`), and a path containing a NUL byte (`ValueError`) escape outside `_run_client_command`; also flagged a `sys.stdin` object lacking `.buffer`. | Partially fixed (`9d0a7b5`, `1e19445`, `e02dd77`): `_read_payload_bytes` catches `(OSError, ValueError)` — covering closed stdin buffers, write-only stdin `OSError`, and NUL-byte paths (`ValueError`) — and `publish_command` catches `InvalidArgumentError` to emit stderr JSON and exit `2`. Rebutted `sys.stdin` lacking `.buffer`: in the console script `sys.stdin` is either a `TextIOWrapper` with `.buffer` or `None` across every fd 0 state (open, closed, write-only, `/dev/null`), so no handling is added for it. |
| DN2 | Neon | `design` | Missing-base-URL ordering test is vacuous under `CliRunner`, whose stdin is empty and never blocks; prove in a subprocess with stdin closed across omitted `--base-url`, `--base-url ""`, and `PACHINKO_BASE_URL=""` with default and explicit `"-"`. | Fixed (`9d0a7b5`, `1e19445`, `e02dd77`): added 6-case closed-stdin subprocess test asserting the missing-base-URL message (not the stdin message) in `tests/test_cli_publish.py`. |
| DN3 | Neon | `design` | Add strict-wire tests on both owned clients and a caller-supplied `httpx2.AsyncClient(follow_redirects=True)` for `200` with invalid UTF-8 under `charset=latin-1`, `200` with `NaN`/`Infinity`/`-Infinity`, `204`, and `307` with a `Location` header (`ProtocolError`, 1 call, redirect target never called). | Fixed (`9d0a7b5`, `1131c7a`, `af09be2`): added `test_publish_strict_utf8_json_constants_and_204_fail_closed` and `test_publish_does_not_follow_307_redirect` for both owned and supplied `follow_redirects=True` clients in `tests/test_publish.py`. |
| DN4 | Neon | `design` | Type `payload_file` as `str` (not `Path`) and preserve the exact path as given in error messages; test `"./missing//file.bin"` and `""` alongside missing file and directory. | Fixed (`9d0a7b5`, `1e19445`, `e02dd77`): `payload_file: str` preserves input verbatim, tested with missing file, `"./missing//file.bin"`, `""`, and directory. |
| DN5 | Neon | `design` | Add CLI tests for Typer usage errors (missing `--rank`, unknown `--payload` option, third positional argument — each exit `2` with zero requests), empty and non-UTF-8 argv keys in both `pocket_key` and `record_key`, and rank `2**63 - 1`. | Fixed (`9d0a7b5`, `1e19445`): added Typer usage-error tests, both-position empty and non-UTF-8 argv key tests, and `2**63 - 1` rank test in `tests/test_cli_publish.py`. |
| DN6 | Neon | `design` | Prove unlanded T60 key rules are not enforced: NUL (`%00`), CR (`%0D`), LF (`%0A`), and a 1,025-byte key sent in both `pocket_key` and `record_key` positions. | Fixed (`9d0a7b5`, `1131c7a`): added both-position NUL/CR/LF and 1,025-byte key tests in `tests/test_publish.py`. |
| M1 | Manager | `implementation` | `invalid-utf8-latin1` placed `\xff` inside `"outcome"`, so a decoder trusting `charset=latin-1` (`response.text.encode()`) still failed as an unknown outcome. | Fixed (`af09be2`): changed content to `b'{"outcome": "created", "extra": "\xe9"}'` under `charset=latin-1` so a charset-trusting decoder wrongly succeeds while strict UTF-8 raw-byte decoding raises `ProtocolError`. |
| M2 | Manager | `implementation` | `PachinkoClient.publish` docstring omitted retry safety, no-automatic-retry, `STALE`/`EqualRankError` ambiguity on retry, and `409 equal_rank -> EqualRankError` whatever the payload. | Fixed (`af09be2`): documented all four points on `PachinkoClient.publish` per decision 0018 Section 4 and upstream `http-api.md` ("Request timeout"). |
| M3 | Manager | `implementation` | `publish --help` showed `{pocket_key} {record_key}` and `<int>`/`<str>` instead of the spec/0018 metavars `POCKET_KEY`, `RECORD_KEY`, `INT`, `PATH`. | Fixed (`af09be2`): set explicit `metavar` values on `publish_command` and added `test_cli_publish_help_matches_spec_metavars` in `tests/test_cli_publish.py`. |
| M4 | Manager | `implementation` | Under `GITHUB_ACTIONS=true`, 3 cases of `test_cli_publish_typer_syntax_errors_exit_2_with_zero_requests` fail because Typer injects ANSI colour codes into usage text. | Fixed (`9b8c066`): added autouse `plain_help_output` fixture disabling `typer.rich_utils.FORCE_TERMINAL` in `tests/test_cli_publish.py`, removed the one-off `setattr` from `test_cli_publish_help_matches_spec_metavars`, and verified 277 tests pass under `GITHUB_ACTIONS=true`. |
| M5 | Manager | `implementation` | Hand-back review table misattributed Neon-only design findings to Astra (DA1/DA2/DA3 vs. DN1/DN3/DN5), omitted DN1's NUL-byte path `ValueError` note, used "Same as" for DN3/DN5, and cited T60 `"What exists today"` instead of `"Context"` for empty keys. | Fixed (`d3f35db`): separated DA1–DA3 and DN1/DN3/DN5 accurately, wrote DN3 and DN5 in full, noted DN1's NUL-byte path `ValueError`, and corrected the empty-key risk citation to T60 `"Context"`. |
| — | Astra | `handback` | Reviewed `d3f35db`: no findings. | Verified (`d3f35db`). |
| — | Neon | `handback` | Two empty runs at `d3f35db` (denied shell command); third run, without shell, delivered at `8b5687b`. | Delivered at `8b5687b` (findings `2N1`–`2N4` below). |
| CR1 | Code review | `handback` | `_read_payload_bytes` truncates a payload when stdin is a non-blocking pipe (`stdin.buffer.read()` returns only arrived bytes or `None`, so `"part1part2"` stores `"part1"` and exits `0`). | Fixed (`d1d36fe`, `fd187cc`, `441e64a`), by maintainer ruling of 2026-12-15 after review round 4: `publish` refuses a non-blocking stdin with `invalid_argument` and exit `2` before reading it. Three earlier fixes were each replaced after a review found a fault in them: `1d42dfd` (2A1/2N1), `555cb77` (3A1/3N2) and `8a37aed` (4A1/4N1). |
| CR2 | Code review | `handback` | `ClientTimeout.write` covers the whole JSON upload (not an idle stall) because `httpx2` sends a JSON body as one write; large payloads on slow links raise `TransportTimeoutError` repeatedly on retry. Maintainer ruling (2026-12-15): document only; do not change `_request` or any default. | Fixed (`bd85705`, `1d42dfd`, `8b5687b`, expanded for `2N2` in `dbf577d`, `555cb77`, and this commit): documented the limit and `ClientTimeout(write=...)` / root `--timeout` workaround in `docs/specs/publish.allium` (`PublishWireContract`), `ClientTimeout`, `PachinkoClient.publish`, `publish_command`, and `### Known limits`. |
| M6 | Manager | `handback` | DN1's NUL-byte path (`"bad\x00path"`) had no test in `tests/test_cli_publish.py`. | Fixed (`9b38b5e`): added `"bad\x00path"` case to `test_cli_publish_unreadable_payload_file_names_path_as_given_and_sends_nothing` asserting exit `2`, `invalid_argument` JSON naming the path, and zero requests. |
| 2A1 | Astra | `handback round 2` | `os.set_blocking` on stdin changes the blocking flag for every process sharing the pipe or terminal, and nothing restores it. | Fixed (`2a6b397`, `555cb77`): removed `os.set_blocking` and `contextlib`, added `_STDIN_CHUNK_BYTES`, `_wait_until_readable`, and `select`-based `_read_stdin_bytes`, and asserted `os.get_blocking(read_fd) is False`. |
| 2A2 | Astra | `handback round 2` | Subprocess pipe test kept open pipe streams and polling constants/loops. | Fixed (`2a6b397`): deleted subprocess pipe test and its polling constants, replacing them with an in-process test closing both descriptors on every path. |
| 2A3 | Astra | `handback round 2` | Subprocess pipe test had a pass-on-deadline path. | Fixed (`2a6b397`): replaced with deterministic in-process `test_read_payload_bytes_nonblocking_pipe_waits_without_changing_flag` (parametrized over `b"part1"` and `b""`, monkeypatching `_wait_until_readable` and forbidding `os.set_blocking`). |
| 2N1 | Neon | `handback round 2` | `os.set_blocking` on stdin mutates the shared non-blocking flag across processes sharing the pipe or terminal without restoring it. | Fixed (`2a6b397`, `555cb77`): replaced with `select`-based `_read_stdin_bytes` that waits on readiness and never calls `os.set_blocking`. |
| 2N2 | Neon | `handback round 2` | `--timeout` advice can mislead: state that `--timeout` is a root option given before the command (`pachinko-client --timeout 60 publish ...`), sets every phase, and a value below 35 s also lowers the 35 s read timeout sitting above the service's default 30 s request timeout. | Fixed (`dbf577d`, `555cb77`, this commit): updated `PublishWireContract` in `docs/specs/publish.allium`, `--payload-file` help, `publish_command` docstring, and `### Known limits`. |
| 2N3 | Neon | `handback round 2` | (a) List the `PublishWireContract` write-timeout sentence (`bd85705`) under `Spec divergence` as the third amendment; (b) `PublishCliCommand`'s reasons also cover a `PATH` containing a NUL byte (`ValueError`); (c) in `Wire facts`, "the single `PUT` counts as row 1" comes from `"Routes"`, not `"Errors"`. | Fixed (`dbf577d`, this commit): added `PublishWireContract` write-timeout amendment to `### Spec divergence`, added NUL-byte `PATH` `ValueError` to `PublishCliCommand`, and moved "single `PUT` counts as row 1" to `"Routes"` in `### Wire facts relied on`. |
| 2N4 | Neon | `handback round 2` | `Path(path).read_bytes()` (named by decision 0018 Section 9) normalizes paths: `--payload-file "payload.bin/"` reads `payload.bin`, and `--payload-file ""` reports `"Is a directory"`. | Not changed, recorded in `### Known limits` (this commit) as a point for the maintainer: switching to `open()` would change signed-off decision 0018 wording. |
| 3A1 | Astra | `handback round 3` | `_read_stdin_bytes` reads the descriptor with `os.read` and skips bytes already held in `stdin.buffer`, so an in-process caller that peeked at stdin publishes an empty or cut payload. | Fixed (`bed734a`, `8a37aed`): it calls `buffer.read()` first, as decision 0018 Section 9 names, and reads on from the descriptor only when stdin is non-blocking. |
| 3A2 | Astra | `handback round 3` | The round 2 pipe test never ends if the reader skips the patched helper. | Fixed (`bed734a`): the test patches `select.select` instead of an internal helper, and a watchdog closes the writer after 5 s, so a faulty reader fails. |
| 3A3 | Astra | `handback round 3` | No test shows that the reader waits; a no-op wait passes. | Fixed (`bed734a`): the test asserts exactly one `select.select([fd], [], [])` call without a timeout. |
| 3N1 | Neon | `handback round 3` | Same fault as 3A2 and 3A3: a no-op or zero-timeout wait passes, and a wrong `select` list hangs. | Fixed (`bed734a`): all three mutations failed at `8a37aed`. |
| 3N2 | Neon | `handback round 3` | Same fault as 3A1: bytes buffered in `buffer` are dropped. | Fixed (`bed734a`, `8a37aed`). |
| 3N3 | Neon | `handback round 3` | `select.select` raises `ValueError` for a descriptor of 1024 or above. | No longer applies: `441e64a` removed the `select` call. |
| 3N4 | Neon | `handback round 3` | Evidence item 6 names `9b38b5e` in its heading but not in its text. | Fixed (this commit). |
| 3N5 | Neon | `handback round 3` | The `--payload-file` help calls 30 s "the service's request timeout" without saying it is the default. | Fixed (`8a37aed`). |
| 4A1 | Astra | `handback round 4` | On a non-blocking terminal, the first `buffer.read()` can consume Ctrl-D, so the reader waits for a second one or takes in later input. | Fixed (`d1d36fe`, `fd187cc`, `441e64a`): the read loop is gone; a non-blocking stdin is refused (maintainer ruling, 2026-12-15). Reproduced at `9d36837`: an empty payload hung, and `payload`, Ctrl-D, `later`, Ctrl-D gave both lines. |
| 4A2 | Astra | `handback round 4` | The pipe test's cleanup writes to a pipe with no reader, which hides the real failure and leaks the write end. | Fixed (`fd187cc`): the test and its helper class are removed; the new tests close the write end before they read. |
| 4N1 | Neon | `handback round 4` | Same fault as 4A1; the evidence claim about non-blocking terminals was too broad. | Fixed (`d1d36fe`, `fd187cc`, `441e64a`), and the claim is removed from evidence item 5. |
| 4N2 | Neon | `handback round 4` | Same fault as 4A2. | Fixed (`fd187cc`). |
| 5A1 | Astra | `handback round 5` | The refusal of a non-blocking stdin is skipped on Windows, but the spec and the hand-back state it without that exception. | Fixed in the records (`9be31a2` and this commit): the spec, Spec divergence (d) and Known limits now say so. No code change: CI runs on Linux and macOS only, so a Windows check would ship untested. |
| — | Neon | `handback round 5` | Reviewed `44d9749`: no findings. | — |
| 6A1 | Astra | `handback round 6` | A tab and a literal `\t` render the same. | Fixed (`9e1c6c1`): unprintable characters show as code points in brackets that output cannot hold. |
| 6A2 | Astra | `handback round 6` | A binary request body renders the same as its text representation. | Fixed (`9e1c6c1`): undecodable bytes get their own `sent bytes` label. |
| 6A3 | Astra | `handback round 6` | `INLINE_SNAPSHOT_DEFAULT_FLAGS` overrides the `report` defaults, so a plain run can write. | Fixed (`9e1c6c1`): the `Justfile` unexports it. Tried with the variable set to `create,fix`: `just py-test` fails and rewrites nothing. |
| 6A4 | Astra | `handback round 6` | A temporary path that needs shell quoting changes the transcript. | Fixed (`9e1c6c1`): placeholders apply before quoting. `tests/test_cli_publish.py` passes under a `--basetemp` with a space. |
| 6A5 | Astra | `handback round 6` | The missing-final-newline marker looks like output. | Fixed (`9e1c6c1`): it has no stream label. |
| 6A6 | Astra | `handback round 6` | A gap of about 90 spaces is lost when a line wraps. | Fixed (`9e1c6c1`): such a gap shows as `⟨90 spaces⟩`. |
| 6N1 | Neon | `handback round 6` | Same fault as 6A6. | Fixed (`9e1c6c1`). |
| 6N2 | Neon | `handback round 6` | Same fault as 6A1, also for raw lone surrogates in JSON output. | Fixed (`9e1c6c1`). |
| 6N3 | Neon | `handback round 6` | Same fault as 6A4. | Fixed (`9e1c6c1`). |
| 6N4 | Neon | `handback round 6` | `format-command` does not quote the file name, so a worktree path with a space gets unformatted snapshots. | Fixed (`9e1c6c1`). Reproduced first; after the fix the rewritten file is identical to the committed one. |
| 6N5 | Neon | `handback round 6` | A `Content-Type` on a request with no body is not shown. | Fixed (`9e1c6c1`). |
| 6N6 | Neon | `handback round 6` | Three faults in recipes: same as 6A3; `just snapshots` finds only `from` imports at the top level of `tests/`; `just snapshots -- -k name` fails. | First two fixed (`9e1c6c1`). The third was rebutted with a claim nobody had run, that `just snapshots -k name` works; see 7N1. |
| 6N7 | Neon | `handback round 6` | Operating-system messages are translated on a Linux host with another locale. | Rebutted: Python does not load the message locale unless a program calls `setlocale`. With `LC_ALL=fr_FR.UTF-8` in a Debian container where `ls` answers in French, all 301 tests pass on Python 3.15. |
| 6N8 | Neon | `handback round 6` | `case_name` fails if another parametrized autouse fixture comes before the backend, or if an async test has no cases. | No change: no such fixture exists, a test without cases has no case name, and both stop the test with a clear assertion. |
| 6N9 | Neon | `handback round 6` | `"""` in output is escaped and can pass 99 columns; a very long label loops forever. | The loop is fixed (`9e1c6c1`). The first part is rebutted: `inline-snapshot` switches to `'''`, and Ruff accepts the line from the example. |
| 6N10 | Neon | `handback round 6` | Output that is not UTF-8 raises an error in the view; same fault as 6A5. | Fixed (`9e1c6c1`). |
| 6N11 | Neon | `handback round 6` | This ticket still lists `pyproject.toml` and `uv.lock` as untouched, and the `runner()` docstring is out of date. | Fixed (`bd3e7ac` and this commit). |
| 6M1 | Ticket 05's manager | `handback round 6` | The usage-error test proves the reason for the error only through its snapshot. | Fixed (`bd3e7ac`): each case asserts its reason. |
| 7A1 | Astra | `handback round 7` | An empty `Content-Type` looks the same as none. | Fixed (`2c68105`). |
| 7A2 | Astra | `handback round 7` | A temporary path holding `'` or `"` still changes the message in stderr, because the product prints the path with `repr`. | No change, known limit: the transcript shows what the product printed. The test fails with a visible diff, and only under such a path. |
| 7A3 | Astra | `handback round 7` | A worktree path holding `"` still breaks `format-command`. | No change, known limit: the library offers no escaping, and `just check` reports the unformatted file. |
| 7N1 | Neon | `handback round 7` | `just snapshots -k name` fails when it leaves out async tests; `just snapshots -- FILE` fails too. | Reproduced; the claim in 6N6 was wrong. The both-backends audit refuses a run that leaves out async tests, as it does for `just py-test`. `CONTRIBUTING.md` now says to pass whole files, and `-- FILE` works (`2c68105`). |
| 7N2 | Neon | `handback round 7` | A request body that starts with 88 spaces and a backslash loses the spaces. | Fixed (`2c68105`): gaps of 87 and more are named, and a test covers every size from 80 to 94. |
| 7N3 | Neon | `handback round 7` | Placeholders are not applied to output that is not UTF-8. | Fixed (`2c68105`). |
| 8A1 | Astra | `handback round 8` | The 7N3 fix misses a path that `repr` escapes, such as one with `é` or an apostrophe. | Fixed (`fc0c178`): the bytes are replaced before `repr`. |
| 8N1 | Neon | `handback round 8` | Same fault as 8A1. | Fixed (`fc0c178`). |
| 8N2 | Neon | `handback round 8` | The hand-back's gate line and its count of review rounds are out of date. | Fixed (this commit). |

Rows 2A1 to 2A3, 2N1, 3A1 to 3A3 and 3N1 to 3N3 concern readers and tests that `fd187cc` and `441e64a` later removed. Their dispositions name the commits that answered them at the time.

### Fail-then-pass evidence

Run by the manager in a scratch clone with its own environment (plus builder red/green runs), quoted verbatim per commit:

1. **Pact `created` — unencoded key (at `6c40538`, manager run):**
   With `publish`'s `encode_path_segment` calls replaced by `str`, `pytest tests/test_publish_pact.py -k created`:
   `2 failed, 2 errors`, `"Request not found: PUT /pockets/orders/2026/records/item/1"` and `"Missing request: PUT /pockets/orders%2F2026/records/item%2F1"`.
   Restored: `2 passed`.
2. **Pact `created` — unpadded base64 payload (at `6c40538`, manager run):**
   With the payload sent as `encode_payload(payload).rstrip("=")`, `pytest tests/test_publish_pact.py -k created`:
   `2 failed, 2 errors`, `"Body mismatch: Expected 'aGVsbG8' (String) to be equal to 'aGVsbG8=' (String)"`.
   Restored: `2 passed`.
3. **Binary-stdin CLI test — text-mode read (at `e02dd77`, manager run):**
   With `stdin.buffer.read()` replaced by `stdin.read().encode("utf-8")`, `pytest tests/test_cli_publish.py -k binary`:
   `3 failed, 1 passed, 2 errors`, `"'utf-8' codec can't decode byte 0xff in position 0: invalid start byte"`.
   Restored: `4 passed`.
4. **Base-URL-before-read ordering (at `e02dd77`, manager run):**
   With the payload read before `_require_cli_options`:
   `6 failed, 44 passed` in `tests/test_cli_publish.py`.
5. **Non-blocking stdin refused — CR1, 4A1 and 4N1 (manager runs):**
   At `fd187cc`, before the fix, `pytest tests/test_cli_publish.py -k non_blocking_stdin` gives `3 failed`: `"DID NOT RAISE InvalidArgumentError"` twice, and the console script exits `10` instead of `2`. At `441e64a` the same tests pass, on Python 3.11.15 and 3.15.0. On a blocking terminal the payload ends at the first Ctrl-D.
   Stdin was blocking in all nine ways of starting the command that the manager tried: a shell pipe, a file, `/dev/null`, Python `subprocess`, `anyio` on `asyncio` and on `trio`, Node, Ruby and Perl.
6. **Red-first commit history (at `1131c7a`, `1e19445`, `9b38b5e`, `2a6b397`, `bed734a`, and `fd187cc`, manager and builder runs):**
   At `1131c7a`, `tests/test_publish.py` fails at collection (`ImportError: cannot import name 'PublishOutcome' from 'pachinko_client'`) and `test_public_api_exports_expected_surface` fails (`PublishOutcome` absent from `__all__`). At `1e19445`, `tests/test_cli_publish.py` fails at collection (`ImportError: cannot import name '_read_payload_bytes' from 'pachinko_client.cli'`). At `9b38b5e`, the first non-blocking pipe test fails with `"Body mismatch: Expected 'cGFydDE=' (String) to be equal to 'cGFydDFwYXJ0Mg==' (String)"`. At `2a6b397`, `tests/test_cli_publish.py` fails at collection (`ImportError: cannot import name '_wait_until_readable' from 'pachinko_client.cli'`). At `bed734a`, the already-buffered case fails. At `fd187cc`, the three refusal tests fail as item 5 says; they replace the tests of `9b38b5e`, `2a6b397` and `bed734a`.
7. **Full gate (`just check`):**
   Manager confirmed `just check` passed at `6c40538` (895 tests), `e02dd77` (945 tests), `6c670d3` (946 tests), `d3f35db` (946 tests), `8b5687b` (948 tests), `d13c692` (950 tests), and `9d36837` (951 tests). Builder verified `GITHUB_ACTIONS=true` across `tests/test_cli_publish.py`, `tests/test_cli.py`, `tests/test_publish.py`, and `tests/test_publish_pact.py` (281 passed), plus `mypy`, `ruff check`, `ruff format --check`, `tach check`, `tach check-external`, `scripts/check_boundaries.py`, `scripts/spec_gate.py`, and `scripts/wheel_smoke.py` at `555cb77`. `just check` also passed at `cba7925` (950 tests). After it, only `docs/specs/publish.allium` (`9be31a2`) and this ticket changed, and the manager runs the gate again on the last commit before opening the pull request.

8. **Inline snapshots (manager runs):**
   - **Changed text is caught (at `cb83b94`):** with "must not be empty" changed to "cannot be empty" in `_codecs.py`, and "within the pocket" to "inside the pocket" in the `--help` text, the four files with snapshots fail under `--inline-snapshot=disable`, for example `"- ocket_key must not be empty."` and `"+ ocket_key cannot be empty."`. `just snapshots` exits `0` and changes only the five lines with that text. With the code and the snapshots restored: `282 passed`.
   - **Assertions still decide (at `cb83b94`):** with `EqualRankError: 21` changed to `61` in `cli.py`, `just snapshots` exits `1`: `2 failed, 280 passed`, both on ordinary assertions.
   - **No stray writes (with the setup of `0284aff`):** with a wrong snapshot, `just py-test` in a terminal exits `1`, does not prompt, and leaves the file as it was.
   - **No assertion lost:** comparing every `assert` statement of the four files at `da320e2` and `cb83b94` by syntax tree finds none missing. Six `pytest.raises(...)` lines gained `as <name>`. `bd3e7ac` only adds an assertion.
   - **Same output everywhere tried:** the four files and `tests/test_snapshot_views.py` pass on Python 3.11, 3.14 and 3.15 on macOS (301 tests), both plainly and with `GITHUB_ACTIONS=true FORCE_COLOR=1 COLUMNS=40 TERMINAL_WIDTH=61`. They also pass at `51b7682` in a Linux container on 3.11 and 3.15 (310 tests).
   - **Full gate:** `just check` passes at `cb83b94` (969 tests) `51b7682` (978 tests) and `2c41753` (981 tests). After it, only the view of undecodable output (`fc0c178`) and this ticket changed, and the manager runs the gate again on the last commit before pushing it.

### Wire facts relied on

Authoritative pin: `BiscuitBin/pachinko`, branch `quint-spec`, commit `2df967e4149c31a71b515d55093835d84905494e` (decision 0018 Section 1; T51 landed, overriding `.scratch/mvp-client/README.md`'s `6778e9b`). Single publish (`PUT /pockets/{pocket_key}/records/{record_key}`) did not change between `6778e9b` and `2df967e4149c31a71b515d55093835d84905494e`, and T60 remains unlanded at the pin.

| Wire fact | Upstream `docs/reference/http-api.md` section at `2df967e4149c31a71b515d55093835d84905494e` |
| --- | --- |
| Method and path `PUT /pockets/{pocket_key}/records/{record_key}` with keys percent-encoded in path segments | "Routes" |
| Exact JSON request body `{"rank": <int>, "payload": "<base64>"}`, signed 64-bit integer `rank`, canonical padded standard base64 `payload` | "Routes" |
| Unknown request JSON fields refused with `400 bad_request` naming the field and nothing applied (T54) | "Routes" and "Errors" |
| Success `200 {"outcome": "created" \| "new_key" \| "superseded" \| "stale"}` | "Routes" |
| For `413 payload_too_large`, single `PUT` counts as row 1 | "Routes" |
| Refusal body `{"error": "<code>", "message": "<text>"}` and fixed 11-row status map (`409 equal_rank` regardless of payload, `400 bad_request`, `413 payload_too_large`, `413 body_too_large`, `408 request_timeout`, `503 not_ready`, plus the five lease/batch codes handled uniformly by the shared decoder) | "Errors" |
| Retrying single publish after `408 request_timeout` (or a disconnect during shutdown) is safe; a timed-out publish may still have applied, and a retry answering `stale` or `409 equal_rank` shows that rank or higher is stored rather than proving the first attempt landed | "Request timeout" and "Shutdown" |

### Router-edge risks (not stated in `http-api.md`)

Because only `http-api.md` owns the wire, the following facts from upstream `tickets/T60-record-names-and-put-route.md` (read at upstream `504de39`) are tracked as risks:

- **Encoded `/` in path segments (`T60`, "What exists today"):** `/` travels as `%2F` and the pinned service decodes each segment after routing. If a proxy or future router normalizes or rejects `%2F`, single-publish keys containing `/` will fail until T60's route change lands.
- **Empty keys (`T60`, "Context"):** On the pinned router, an empty `record_key` produces an empty HTTP `404` with no JSON body while an empty `pocket_key` is accepted. Per decision 0018 Section 4, this client refuses both empty `pocket_key` and empty `record_key` before sending (`InvalidArgumentError`), and maps any empty `404` from the wire to `ProtocolError`.
- **Encoded request target length (`T60`, "Context"):** The pinned router rejects encoded HTTP/1.1 request targets over 65,534 bytes with `414 URI Too Long` (empty body). The client does not hard-code 65,534; any `414` received fails closed with `ProtocolError(status_code=414)`.
- **Unlanded T60 (`T60`, "The ruling this ticket lands"):** Moving single publish to `PUT /records/{*name}`, enforcing T60 key rules (no `/` in `record_key`, 1,024-byte full-name limit, no NUL/CR/LF or `.`/`..` segments), and handling `InvalidRecordName` are intentionally deferred to a future re-pin ticket; tests verify those unlanded rules are not enforced at `2df967e4149c31a71b515d55093835d84905494e`.

### Refusals tested through `respx2` instead of Pact

1. **`413 body_too_large` (`BodyTooLargeError`):** Provoking it against the service requires a request body larger than the 16 MiB default, which would bloat every generated pact file (ticket 08 does the same).
2. **`400 bad_request` (`BadRequestError`):** The real client validates inputs and serializes exact two-key JSON, so it never sends a malformed body.
3. **`408 request_timeout` (`RequestTimeoutError`):** Depends on owner-queue timing that no provider state fixes deterministically.
4. **`503 not_ready` (`NotReadyError`):** Depends on the service starting up or shutting down (already covered in Pact on `GET /readyz`, not on single `PUT`).

### Checkboxes read through decision 0018 and ticket line 23 correction

- **CLI checkbox 1 (ticket lines 6 and 64):** Ticked under decision 0018 Section 9 — one binary-safe option `--payload-file PATH` (default `"-"` for binary stdin), with no positional payload argument and no inline-text flag.
- **CLI checkbox 3 (ticket lines 68–69):** Ticked under decision 0018 Section 7 — `PublishOutcome` (`StrEnum` in existing `src/pachinko_client/_types.py`) is added only to `pachinko_client.__all__` (and its exact assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`). `cli.py` adds no new `pachinko_client` import, so `tach.toml` `expose`, `docs/boundaries.md`, and `tests/test_boundaries.py` are unchanged; no new module is added, so `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py` are unchanged.
- **Ticket line 23 correction (`httpx2.InvalidURL` boundary):** Line 23 states `httpx2` raises `InvalidURL` "for a full URL over 65,536 characters". Measured on `httpx2 2.18.1` (matching decision 0018 Section 4), `httpx2` limits each URL string it parses to 65,536 characters — the relative `route_path` on an owned `httpx2.AsyncClient(base_url=...)`, and the absolute URL `f"{self._base_url}{route_path}"` on a caller-supplied `http_client`. Because `respx2` itself re-parses the absolute URL, an owned-client request under `respx2` whose `route_path <= 65,536` while the absolute URL `> 65,536` also raises `httpx2.InvalidURL` even though the real wire carries it. `tests/test_publish.py` therefore tests owned-client overflow at a 65,537-character route path and tests the exact 65,536 (sent) / 65,537 (refused) absolute-URL boundary on a caller-supplied client.

### Spec divergence

Four single-publish amendments were committed first in [`docs/specs/publish.allium`](../../../docs/specs/publish.allium) before or alongside implementation (`da61367`, `9d0a7b5`, `bd85705`, `dbf577d`, `d1d36fe`, `9be31a2`):

- **(a) Base URL checked before payload read (`@guarantee PublishCliCommand`, `da61367`):** Decision 0018 is silent on validation order; evaluated in `design` review by Astra and Neon as non-contradictory to 0018. `publish` runs `_require_cli_options(ctx)` before reading `--payload-file` / stdin so a missing or empty `--base-url` / `PACHINKO_BASE_URL` exits `2` with `invalid_argument` JSON on stderr without waiting on stdin.
- **(b) Closed or unreadable stdin and NUL-byte `PATH` treated as unreadable `PATH` (`@guarantee PublishCliCommand`, `da61367`, `9d0a7b5`, `dbf577d`):** Decision 0018 is silent on closed/unreadable stdin (`-`), and read literally would route `sys.stdin is None` or closed-buffer `ValueError` to the exit `1` `internal_error` fallback; evaluated in `design` review by Astra and Neon as non-contradictory to 0018. When `--payload-file` is `"-"` (default or explicit) and stdin is closed (`sys.stdin is None`) or unreadable (`OSError` or closed-buffer `ValueError`), or when `PATH` contains a NUL byte (`ValueError`), `publish` writes `{"error": "invalid_argument", "message": "<detail>"}` naming the path as given and the reason to stderr (empty stdout), sends zero requests, and exits `2`.
- **(c) Whole-upload write timeout and root `--timeout` warning (`@guarantee PublishWireContract`, `bd85705`, `dbf577d`):** Maintainer ruled on 2026-12-15 (CR2) to document without changing `_request` or timeout defaults that `ClientTimeout.write` bounds the whole JSON upload (not just an idle stall) because `httpx2` sends JSON as one write, and that raising CLI `--timeout` requires passing it as a root option before `publish` (`pachinko-client --timeout 60 publish ...`), setting every phase and lowering the 35 s read timeout if set below 35 s.
- **(d) Non-blocking stdin refused (`@guarantee PublishCliCommand`, `d1d36fe`):** Maintainer ruled on 2026-12-15 that `publish` refuses a non-blocking stdin with `invalid_argument` JSON, zero requests and exit `2`. Decision 0018 Section 9 names `sys.stdin.buffer.read()`, which stops at the first gap on such a stream and would publish a cut payload as whole. Every other stdin is read exactly as 0018 says. The check does not run on Windows (see Known limits). Ticket 08's `publish-batch` reads stdin the same way and needs the same check.

### Known limits

- **Whole-upload write timeout (`CR2` / `2N2`, maintainer ruling 2026-12-15: document only):** Because `httpx2` sends a JSON request body as a single write, `ClientTimeout.write` bounds the entire upload duration rather than an idle stall. Under the default `write=10.0`, a large payload on a slow link (roughly 1.9 MB and up at 2 Mbit/s) raises `TransportTimeoutError` every time even while bytes transfer steadily, and retrying fails the same way. Workaround: pass a larger `ClientTimeout(write=...)` in the library, or pass the root `--timeout` option before the command on the CLI (e.g. `pachinko-client --timeout 60 publish ...`); `--timeout` sets every HTTP phase, so a value below 35 s also lowers the 35 s read timeout that sits above the service's default 30 s request timeout.
  - **Measurement (manager run in scratch on both `asyncio` and `trio`):** With a 12 MB body, a server reading steadily, and `write=1.0`, the client raised `TransportTimeoutError` after about 1 s with 3.2 MB received; the same upload completed in 3.9 s when not cut off.
  - **Ruling:** Maintainer ruled on 2026-12-15 to document the limit and workaround without changing `_request` or any timeout default (`bd85705`, `1d42dfd`, `dbf577d`, `555cb77`).
  - **Ticket 08 note:** Batch publish (`POST /records`, ticket 08) sends larger JSON bodies through the same `_request` seam and meets the exact same whole-upload write timeout limit.
- **`Path(path).read_bytes()` path normalization (`2N4`, point for maintainer, no code change):** Decision 0018 Section 9 explicitly names `Path(path).read_bytes()`, which normalizes trailing slashes and empty strings (reproduced by manager: `--payload-file "payload.bin/"` reads `payload.bin`, and `--payload-file ""` resolves to `.` and reports `"Is a directory"`). Switching to `open()` would behave differently, which would alter signed-off decision 0018 wording; kept unchanged and recorded here for the maintainer.
- **Non-blocking stdin on Windows (`5A1`):** `publish` does not check for a non-blocking stdin on Windows, so a cut payload is still possible there. `os.get_blocking` exists on Windows only from Python 3.12 and only for pipes, and CI does not run on Windows.

### Process notes

- **Reviews:** `design` at `e252a15`; `handback` at `d3f35db` by Astra, Neon and the `code-review` skill; then four more rounds by Astra and Neon at `8b5687b`, `d13c692`, `9d36837` and `44d9749`. The inline snapshots had rounds 6 to 8 at `f3b8558`, `51b7682` and `2c41753`, and the last fix had its own round at `9322a7f`, with no findings from either. In the round at `8b5687b` Neon read the full branch; every other late round was scoped to the commits since the round before it. The worktree was unchanged after every run.
- **Neon's empty runs:** both runs at `d3f35db` stopped on a denied shell command. The maintainer ruled on 2026-12-15 that it run again with the same permissions and no shell commands. Every later Neon run used that form and delivered.
- **Why the stdin fix took four rounds:** the first three designs were the manager's, and each had a fault that its own checks did not cover: a flag shared with other processes, buffered bytes, and Ctrl-D on a terminal. The manager then asked the maintainer, who chose to refuse such a stdin.
- **Commits by the manager:** `bed734a` and every later commit are the manager's, made while the builder was idle. Every earlier commit on the branch is the builder's.
- **`main`:** it stayed at `c2d5923` throughout, so there was nothing to bring in. The manager's brief replaces the rebase with a merge, because a live remote builder rules out a force-push.
- **For ticket 08:** batch publish reads stdin and sends larger bodies, so it needs the same stdin check and meets the same write-timeout limit.
- **Builder:** remote Antigravity agent, model `gemini-4-neon-high`, one session, no relaunch. The manager accepted its workspace trust prompt once, as the brief allows. The Rex session lost its required name more than twice: two times by the manager's mistake, and otherwise when a review or `/change-viz` run renamed it. It was restored each time.
- **Inline snapshots:** the maintainer asked for them in this pull request on 2026-12-15. The manager wrote them, because a snapshot has to come from a local run. `0284aff` holds the shared setup on its own, so that ticket 05 can take the same files. The tests left without snapshots are in [ticket 11](11-inline-snapshots-for-remaining-tests.md).
- **Awkward help text, not changed here:** Typer keeps the line breaks of the `publish` docstring, so at 88 columns its paragraph breaks mid-sentence ("For / large / payloads"). The `publish --help` snapshot shows it.
- **Authorization:** the maintainer authorized pushing this branch and opening its pull request on 2026-12-11.
