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

## Test plan

### Spec confirmation and proposed amendments

Checked the batch-publish portion of [`docs/specs/publish.allium`](../../../docs/specs/publish.allium) (`BatchPublishOutcome`, `PublishRecord`, `BatchPublishResult`, `BatchPublishCall`, `PublishLibrarySurface` / `@guarantee PublishBatchWireContract`, `BatchPublishWireSurface`, `PublishCliSurface` / `@guarantee PublishBatchCliCommand`, and rules `CallPublishBatch`, `RejectInvalidPublishBatchInput`, `DeliverBatchPublishResult`, `DeliverBatchPublishRefusal`, `FailBatchPublishCall`, `RunCliPublishBatchAllApplied`, `RunCliPublishBatchWithEqualRank`) by eye against [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) (sections 1, 2, 3, 4, 5, 6, 7, and 9), [decision 0019](../../../docs/decisions/0019-client-spec-layout-and-wire-imports.md), [decision 0020](../../../docs/decisions/0020-inline-snapshots.md), [docs/terminology.md](../../../docs/terminology.md), and upstream `docs/reference/http-api.md` at pin `2df967e4149c31a71b515d55093835d84905494e`:

- **Authoritative pin:** `BiscuitBin/pachinko` branch `quint-spec` commit `2df967e4149c31a71b515d55093835d84905494e` (T51 landed; T60 unlanded), matching decision 0018 Section 1 and overriding `.scratch/mvp-client/README.md`'s `6778e9b`. `POST /records` did not change between `6778e9b` and `2df967e4149c31a71b515d55093835d84905494e`.
- **Enum, value, entity, and method names:** `BatchPublishOutcome` (`created | new_key | superseded | stale | equal_rank`), `PublishRecord(pocket_key, record_key, rank, payload)`, `BatchPublishResult(outcomes: tuple[BatchPublishOutcome, ...])`, `BatchPublishCall`, and `PachinkoClient.publish_batch(records: Sequence[PublishRecord]) -> BatchPublishResult` all match decision 0018 sections 2, 5, and 7.
- **Wire contract and lifecycle precedence:** `POST /records` with exact JSON body `{"records": [{"pocket_key", "record_key", "rank", "payload"}, ...]}` and no extra fields; JSON keys validated without percent-encoding (`"a/b"` travels as `"a/b"`); open-client guard (`_active_http_client()`) runs ahead of argument checks (`ClientClosedError` wins on an unentered/closed client or closed supplied client regardless of `records`); pre-request snapshot tuple taken from `records` before `POST /records` so outcome-count comparison cannot be skewed if the caller mutates a list while the request is in flight; HTTP `200 {"outcomes": [...]}` decoded via `parse_json_object` + `JsonObjectReader.require_enum_list` (ignoring extra unknown top-level JSON fields, failing closed with `ProtocolError` via `reader.protocol_error` on count mismatch, missing/non-list `outcomes`, or non-string/unknown entries); per-row `equal_rank` returned as data; all 11 refusal rows mapped uniformly via `_decode_refusal` (never `PullTimeoutError`) with verbatim `message` text (`records[n]` 0-based and `row N` 1-based passed through unparsed); no automatic retries; retry safety and ambiguity (`stale` / `equal_rank` on retry does not prove the first attempt landed) documented on `publish_batch`.
- **Single-publish scope untouched:** `PublishOutcome`, `PublishCall`, `@guarantee PublishWireContract`, `PublishWireSurface`, `@guarantee PublishCliCommand`, and single-publish rules belong to ticket 04 and were left untouched.
- **Ticket 04 rulings carried over to batch publish (committed in `docs/specs/publish.allium` on this branch):**
  - **(a) Base URL checked before `--input` / stdin is read:** `publish-batch` runs `_require_cli_options(ctx)` before reading `--input` / stdin, so a missing or empty `--base-url` / `PACHINKO_BASE_URL` exits `2` with `{"error": "invalid_argument", "message": ...}` on stderr (empty stdout, zero requests) without waiting on stdin.
  - **(b) Unreadable `PATH`, closed/unreadable stdin, and NUL-byte `PATH`:** `_read_payload_bytes` and `_read_stdin_bytes` are extended (with a `label: str = "payload"` keyword parameter so `publish`'s messages stay byte-for-byte identical) rather than copied. Missing, directory, or unreadable `PATH` — including closed stdin (`sys.stdin is None`), write-only stdin (`OSError`), closed-buffer `ValueError`, and a NUL byte in `PATH` (`ValueError`) — writes `{"error": "invalid_argument", "message": "<detail>"}` naming `PATH` verbatim and the reason to stderr (empty stdout), sends zero requests, and exits `2`.
  - **(c) Non-blocking stdin refused before reading (not checked on Windows):** `_read_stdin_bytes` refuses a non-blocking stdin with `invalid_argument` JSON, zero requests, and exit `2` before reading it (skipped on Windows, matching ticket 04).
  - **(d) Whole-upload write timeout documented (no timeout changed):** Because `httpx2` sends the JSON body as one write — and batch bodies are the largest requests the client sends — `ClientTimeout.write` (default 10 s) bounds the whole upload rather than an idle stall. Documented in ticket 04's words in `@guarantee PublishBatchWireContract`, `PachinkoClient.publish_batch` docstring, `publish_batch_command` docstring, and `--input` help (noting `ClientTimeout(write=...)` in the library and root `pachinko-client --timeout 60 publish-batch ...` before the command on the CLI, which sets every phase and lowers the 35 s read timeout sitting above the service's default 30 s request timeout if set below 35 s).
- **LF-split NDJSON and stable error detail rules (committed in `@guarantee PublishBatchCliCommand`):**
  - Raw input bytes are split on `b"\n"` (never `str.splitlines()`, which cuts a valid row at `U+2028`, and never `bytes.splitlines()`, which cuts a row at a bare CR), preserving CRLF trailing `\r` as JSON whitespace accepted by `json.loads`.
  - 1-based line numbers count blank lines too (tested with a bad row after blank lines).
  - `json.loads` uses `parse_constant` to reject `NaN`, `Infinity`, and `-Infinity`; integers exceeding Python's 4,300-digit string-conversion limit (`ValueError`) and over-deep JSON nesting (`RecursionError`, whose message differs across Python 3.13 and 3.14) are caught and reported with stable client-authored detail text naming the 1-based line (never quoting Python's exception text), exiting `2` with zero requests.
- **PROPOSED spec amendments accepted in design review (both Astra and Neon confirmed P1–P3 do not contradict decision 0018, so all three stay and will be listed under Spec divergence in the hand-back):**
  - **(P1 — PROPOSED) Repeated key in one NDJSON row:** `json.loads` silently keeps the last value by default. Pass `object_pairs_hook` to refuse any duplicate key in a JSON object on a row with `invalid_argument` (exit `2`, empty stdout, zero requests), naming the 1-based line and duplicate key.
  - **(P2 — PROPOSED) Definition of "blank line":** A line containing only RFC 8259 JSON whitespace — space (`U+0020`), horizontal tab (`U+0009`), and carriage return (`U+000D`), including an empty line `""` (after splitting raw bytes on `b"\n"`). Non-JSON whitespace lines (such as `\v`, `\f`, `\u00a0`, `\u2028`, or a UTF-8 BOM `\ufeff`, alone or directly before a row) are not blank and fail JSON parsing on their 1-based line.
  - **(P3 — PROPOSED) Non-`Sequence` `records` (plus `str`/`bytes`/`bytearray`):** `PachinkoClient.publish_batch(records)` rejects any `records` value that is not a `collections.abc.Sequence` (such as a generator, `set`, `dict`, or `None`) or is a `str`/`bytes`/`bytearray` with `InvalidArgumentError` before sending, without consuming a generator or leaking `TypeError`.
- **Spec gate (`alliumpy gate` / `just spec-gate`):** manager ran `just check` at `9e80256`, exit 0 (to be re-run by manager after design-review spec edits).

### Design review updates (DA1–DA3, DN1–DN8)

Reviewed at `4fd1829` by Astra and Neon; all findings accepted and applied to `docs/specs/publish.allium` and this test plan before implementation:

- **DA1 (major, accepted):** Limited `PublishBatchWireContract`'s "before any row takes effect" statement strictly to the route's five ordered checks (`body_too_large`, `bad_request`, `too_many_rows`, bad-base64 `bad_request`, `payload_too_large`), and stated separately that a batch answered `408 request_timeout` may still have been applied (`http-api.md`, "Request timeout": a command already sent to the owner is not withdrawn) and `503 not_ready` is returned once the owner stops.
- **DA2 (minor, accepted):** Updated `PublishBatchCliCommand` and `tests/test_cli_batch_publish.py` plan: a bare CR (`\r`) between JSON tokens inside one row is valid JSON whitespace and is **accepted**, while **two whole JSON objects separated only by bare CR** (`{...}\r{...}`) are refused on that 1-based line (proving lines are split on LF `\n` and not on bare CR).
- **DA3 & DN1 (major, accepted):** Added a 1,001-row case to `tests/test_batch_publish.py` and a 1,001-row case to `tests/test_cli_batch_publish.py` proving there is no client-side row cap (one `POST /records` request holding all 1,001 rows in order, full 1,001-outcome result returned); both kept out of inline snapshots.
- **DN2 (major, accepted):** Added line-2 row-error cases following a valid line 1 for **every kind of row error** in `tests/test_cli_batch_publish.py`, asserting exit `2`, zero requests, and `Line 2` named in stderr JSON.
- **DN3 (minor, accepted):** Amended `PublishBatchCliCommand` in `docs/specs/publish.allium` to state that a repeated-key error names the repeated key alongside the 1-based line.
- **DN4 (minor, accepted):** Amended `PublishBatchWireContract` in `docs/specs/publish.allium` to state that `payload` is strict `bytes` encoded as canonical padded base64 so empty and non-UTF-8 bytes round-trip, matching `PublishWireContract`.
- **DN5 (minor, accepted):** Updated the cross-route key test in `tests/test_batch_publish.py` to vary each unusual/refused key in **both** the `pocket_key` and the `record_key` position.
- **DN6 (minor, accepted):** (a) Updated the installed console-script stdin subprocess test in `tests/test_cli_batch_publish.py` to send a non-ASCII key with `PYTHONIOENCODING=ascii` (measured by manager: a text-mode read raises `UnicodeDecodeError`, whereas a binary read succeeds; `LC_ALL=C` is not used); (b) added a UTF-8 BOM (`\xef\xbb\xbf`) directly before a valid row on line 1, asserting exit `2` and zero requests (catching any `utf-8-sig` decoder).
- **DN7 (minor, accepted):** Amended `PublishBatchCliCommand` in `docs/specs/publish.allium` to state that each line is decoded and parsed in order so the first bad line is reported (including for invalid UTF-8), and that stable client-authored detail text (never quoting Python-version-varying exception text) covers **every** UTF-8 and JSON error, not only non-standard constants, over-long integers, and deep nesting.
- **DN8 (minor, accepted):** Fixed terminology to match `docs/terminology.md`: `service` (not `server`) in this plan and `records` (not `items`) in `PublishBatchWireContract`.

### Decision 0018 precedence over ticket wording

- **Authoritative pin (`2df967e4149c31a71b515d55093835d84905494e`):** Overrides `.scratch/mvp-client/README.md`'s `6778e9b`. `POST /records` did not change between the two pins; T60 key rules and `InvalidRecordName` remain unlanded and are intentionally not enforced.
- **Client-side validation (Library checkboxes 2 and 3):** Per decision 0018 sections 4 and 5, empty `records`, non-`Sequence` `records` (P3), non-`PublishRecord` elements, empty or non-strict-UTF-8 `pocket_key` / `record_key`, out-of-range or `bool`/non-`int` `rank`, and non-`bytes` `payload` are all refused on the client with `InvalidArgumentError` before sending (zero `respx2` calls). Keys that only unlanded T60 forbids (NUL `\x00`, CR `\r`, LF `\n`, `/` in `record_key`, `.`, `..`, and 1,025-byte keys) are allowed and sent unencoded in JSON.
- **Refusal message handling (Library checkbox 4):** Per decision 0018 Section 5, refusal `message` text is never parsed; both serde 0-based `records[n]` and route 1-based `row N` messages reach the caller verbatim on `RefusalError.message` (and CLI stderr JSON `"message"`).
- **CLI format and exit codes (CLI checkboxes 1 and 2):** Per decision 0018 Section 9, `publish-batch` takes `--input PATH` (`str`, `metavar="PATH"`, default `"-"` for binary stdin), reads JSON Lines (NDJSON), decodes payloads via `pachinko_client.decode_payload`, buffers all rows in memory with no client-side row count cap, prints single-line UTF-8 JSON `{"outcomes": [...]}` on stdout, and exits `0` (`_DataOutcome.OK`) when no row is `equal_rank` or `6` (`_DataOutcome.BATCH_EQUAL_RANK`, added alongside existing `_DataOutcome.OK` `0`, `NOT_READY` `3`, `NO_POCKET` `4`, and `NO_LEASE` `5` in `ERROR_EXIT_CODES`, zero literal exit codes in branches) when at least one row is `BatchPublishOutcome.EQUAL_RANK`.
- **Interface controls (CLI checkbox 3):** Per decision 0018 Section 7:
  - `BatchPublishOutcome`, `BatchPublishResult`, and `PublishRecord` are added alphabetically to `pachinko_client.__all__` (36 names at `9e80256` -> 39 names total) and its exact assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`.
  - Only `BatchPublishOutcome`, `PublishRecord`, and `decode_payload` are added alphabetically to `tach.toml` `[[interfaces]] expose`, `docs/boundaries.md`, and `EXPECTED_CLI_EXPORTS` in `tests/test_boundaries.py` (22 names at `9e80256`, which already include `NoPocket` and `encode_payload` -> 25 names total); `BatchPublishResult` stays out of `expose` because `cli.py` reads `.outcomes` inline without importing `BatchPublishResult`.
  - No new module is added under `src/pachinko_client/`, so `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py` stay unchanged.

### Shared files that change (and files left untouched)

Ticket 05 (pull and lease) is merged into this branch at `9e80256`. Tickets 06 and 07 edit overlapping shared files in parallel; edits stay minimal and alphabetical.

| File | Phase 2 change |
| --- | --- |
| `docs/specs/publish.allium` | Amended in Phase 1 and design-review update with `@guarantee PublishBatchWireContract` and `@guarantee PublishBatchCliCommand` updates (single-publish guarantees and rules untouched). |
| `src/pachinko_client/_types.py` | Add `BatchPublishOutcome(StrEnum)` (`CREATED`, `NEW_KEY`, `SUPERSEDED`, `STALE`, `EQUAL_RANK`), `PublishRecord` (`@dataclass(frozen=True, slots=True)` validating via `validate_identifier`, `validate_rank`, and strict `bytes` check in `__post_init__`), and `BatchPublishResult` (`@dataclass(frozen=True, slots=True)` with `outcomes: tuple[BatchPublishOutcome, ...]`). |
| `src/pachinko_client/_client.py` | Add `PachinkoClient.publish_batch(records: Sequence[PublishRecord]) -> BatchPublishResult`, calling `_active_http_client()` before argument validation, rejecting non-`Sequence`/string/bytes/empty/non-`PublishRecord` inputs, snapshotting to a `tuple` before `_request("POST", "/records", json_body=...)`, decoding via `parse_json_object`, `JsonObjectReader.require_enum_list`, `JsonObjectReader.protocol_error` on count mismatch against the snapshot tuple, and `_decode_refusal`. |
| `src/pachinko_client/__init__.py` | Import and export `"BatchPublishOutcome"`, `"BatchPublishResult"`, and `"PublishRecord"` alphabetically in `__all__` (36 -> 39 names). |
| `src/pachinko_client/cli.py` | Import `BatchPublishOutcome`, `PublishRecord`, and `decode_payload` alphabetically from `pachinko_client` (alongside existing `NoPocket` and `encode_payload`); add `_DataOutcome.BATCH_EQUAL_RANK = "batch_equal_rank"` and `_DataOutcome.BATCH_EQUAL_RANK: 6` in `ERROR_EXIT_CODES` (alongside existing `OK` `0`, `NOT_READY` `3`, `NO_POCKET` `4`, and `NO_LEASE` `5`); extend `_read_stdin_bytes` and `_read_payload_bytes` with `*, label: str = "payload"` (keeping `publish` messages byte for byte unchanged); add LF-split strict NDJSON parser helper (ordered line-by-line decode/parse, `parse_constant`, duplicate-key `object_pairs_hook`, JSON-whitespace blank lines, and stable client-authored detail text for every UTF-8 and JSON error) and `publish_batch_command` (`@app.command("publish-batch")`, `--input PATH` default `"-"`, write-timeout docstring and help). |
| `tach.toml` | Add `"BatchPublishOutcome"`, `"PublishRecord"`, and `"decode_payload"` alphabetically to `[[interfaces]] expose` (22 -> 25 names, keeping existing `NoPocket` and `encode_payload`; `BatchPublishResult` stays out). |
| `docs/boundaries.md` | Mirror the exact `tach.toml` `expose` additions in the stated-exactly configuration block (22 -> 25 names). |
| `tests/test_boundaries.py` | Add `"BatchPublishOutcome"`, `"PublishRecord"`, and `"decode_payload"` alphabetically to `EXPECTED_CLI_EXPORTS` (22 -> 25 names). |
| `tests/test_api.py` | Add `"BatchPublishOutcome"`, `"BatchPublishResult"`, and `"PublishRecord"` alphabetically to `EXPECTED_PUBLIC_ALL` (36 -> 39 names). |
| `scripts/wheel_smoke.py` | Add `"BatchPublishOutcome"`, `"BatchPublishResult"`, and `"PublishRecord"` alphabetically to `EXPECTED_PUBLIC_ALL` (36 -> 39 names), and `"publish-batch"` to `required_help_tokens` (alongside existing `healthz`, `publish`, `readyz`, `pull`, and `lease`). |
| `tests/test_wheel_smoke.py` | Add `publish-batch` to the two `help_line` fakes (which currently contain `healthz publish readyz pull lease`) in `test_smoke_strips_hostile_proxy_env_vars_for_probe` and `test_smoke_fails_when_probe_exits_zero_or_writes_stdout`. |
| `tests/test_cli.py` | Add `"publish-batch"` to both help token lists (which currently include `healthz`, `publish`, `readyz`, `pull`, and `lease`) in `test_help_lists_version_option_and_command` and `test_no_arguments_prints_help_and_exits_2`; root help snapshots are refreshed by the manager via `just snapshots`. |
| `tests/test_cli_probes.py` | Add the `_DataOutcome.BATCH_EQUAL_RANK` (exit `6`) row and its trigger helper to `UNIFIED_EXIT_CODE_CASES` alongside existing `NO_POCKET` (`4`) and `NO_LEASE` (`5`) rows (add row only). |
| `README.md` | Update the Status paragraph (`healthz`, `readyz`, `publish`, `pull`, and `lease`) to also name `publish-batch` and drop `publish-batch` from the remaining queue routes list (`ack`, `nack`, `renew`, `release`, and `hold_lease`). |
| `AGENTS.md` | Update line 3 (`healthz`, `readyz`, `publish`, `pull`, and `lease` routes) to also name `publish-batch`. |

Shared files explicitly left untouched: `scripts/check_boundaries.py`, `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`, `tests/conftest.py` (both-backends audit untouched; no empty-argname parametrization), `docs/decisions/0018-mvp-client-scope.md`, `docs/decisions/0019-client-spec-layout-and-wire-imports.md`, `docs/decisions/0020-inline-snapshots.md`, `tests/test_pact.py`, `tests/test_respx2.py`, `tests/test_publish.py`, `tests/test_publish_pact.py`, `tests/test_cli_publish.py`, `tests/test_pull.py`, `tests/test_lease.py`, `tests/test_pact_lease.py`, `tests/test_cli_pull.py`, `pyproject.toml`, and `uv.lock`.

### New test files and cases mapped to ticket checkboxes

HTTP test doubles are Pact and `respx2` only (no monkeypatched `httpx2.AsyncClient`, no custom transport, no raw TCP listener, no mock library). All async tests run on both `asyncio` and `trio` through the shared `anyio_backend` fixture with no overrides or empty-argname parametrization.

1. **`tests/test_batch_publish.py`** (Library checkboxes 1–7; Contract and client tests checkbox 2; DA3/DN1, DN5, DN8):
   - **`PublishRecord` construction validation (Library #2, #3):** valid records (plain, empty `b""`, binary non-UTF-8 `b"\x00\xff\xfe\r\n"`, signed 64-bit rank endpoints `-2**63`, `0`, `2**63 - 1`, and T60-only-forbidden keys) succeed and are frozen; invalid `pocket_key` / `record_key` (empty `""`, non-`str`, lone UTF-16 surrogate `\ud800`), invalid `rank` (`-2**63 - 1`, `2**63`, `True`, `False`, `1.5`, `"1"`, `None`), and non-`bytes` `payload` (`"hi"`, `bytearray(b"hi")`, `memoryview(b"hi")`, `None`, `123`) raise `InvalidArgumentError`.
   - **Mixed-batch outcomes, exact request JSON body, and unencoded keys (Library #1, #5):** sends `POST /records` with exact body `{"records": [{"pocket_key", "record_key", "rank", "payload"}, ...]}` (exact 1-key outer object, exact 4-key per-row objects, no extra field), returns `BatchPublishResult(outcomes=(...))` matching row order across all five `BatchPublishOutcome` values (`CREATED`, `NEW_KEY`, `SUPERSEDED`, `STALE`, `EQUAL_RANK`), accepts tuple or list `Sequence` inputs, works on both owned and caller-supplied `httpx2.AsyncClient` (including base-URL path prefix), and ignores extra unknown top-level JSON fields on HTTP `200`.
   - **No client-side row cap (DA3, DN1):** sends a 1,001-row batch in one `POST /records` request holding all 1,001 rows in order and returns the full 1,001-outcome `BatchPublishResult` (kept out of inline snapshots).
   - **Pre-send validation on `publish_batch` (Library #2, #3; PROPOSED P3):** empty list `[]` and empty tuple `()`, non-`Sequence` values (`None`, generator `(r for r in [valid])`, `set`, `dict`, `123`), `str` / `bytes` / `bytearray`, and a sequence containing a non-`PublishRecord` element (at index 0 or a later index, e.g. a dict or `None`) all raise `InvalidArgumentError` before sending with zero recorded `respx2` calls (and a generator is not consumed).
   - **Closed-client precedence (Library #1):** unentered (`NEW`), exited (`CLOSED`), and closed caller-supplied clients raise `ClientClosedError` even when given invalid `records` (`[]`, `None`, non-`PublishRecord` element) with zero recorded calls.
   - **Outcome-count mismatch and in-flight list mutation (Library #1; Contract #2; DN8):**
     - `200 {"outcomes": []}`, too few outcomes (1 for 2 rows), and too many outcomes (3 for 2 rows) raise `ProtocolError` with `status_code == 200`;
     - caller passes a mutable `list[PublishRecord]` and a `respx2` side effect mutates that list while `POST /records` is in flight: when the service returns the original sent count, `publish_batch` succeeds; when the service returns the mutated list's new length, `publish_batch` raises `ProtocolError`.
   - **Unknown / malformed outcomes and strict-wire fail-closed checks (Library #6; Contract #2):**
     - unknown outcome string (`"acked"`, `"unknown"`, `""`), non-string outcome element (`123`, `None`, `True`, `{}`), missing `"outcomes"`, non-list `"outcomes"` (`"created"`, `{}`, `None`), non-object/invalid JSON `200`, refusal code at unexpected status (`400 too_many_rows`, `413 bad_request`, `409 bad_request`), unknown refusal code, and HTTP `201` -> `ProtocolError`;
     - for **both** owned clients and a caller-supplied `httpx2.AsyncClient(follow_redirects=True)`: `200` with invalid UTF-8 under `charset=latin-1` (using `b'{"outcomes": ["created"], "extra": "\xe9"}'` so a charset-trusting decoder would wrongly succeed), `200` with `NaN`, `Infinity`, and `-Infinity`, `204`, and `307` with a `Location` header (`ProtocolError`, `call_count == 1`, redirect target never called).
   - **All 11 refusal rows, verbatim row-naming messages, no retries, and transport errors (Library #4; Contract #2):**
     - all 11 refusal rows through real `publish_batch` (`400 bad_request`, `403 lease_not_yours`, `404 record_not_held`, `408 request_timeout` [not `PullTimeoutError`, `call_count == 1`], `409 equal_rank`, `409 lease_not_active`, `409 mark_conflict`, `413 too_many_rows`, `413 payload_too_large`, `413 body_too_large`, `503 not_ready` [`call_count == 1`]), asserting `.status_code`, `.code`, and verbatim `.message` on every refusal;
     - explicit verbatim pass-through tests for both upstream row-naming formats: `400 bad_request` with serde 0-based `records[1].publisher_id` and `400 bad_request` / `413 payload_too_large` with 1-based `row 2: invalid base64` / `row 2 payload exceeds limit` (never parsed or rewritten);
     - `httpx2.ConnectError` -> `TransportError` (`__cause__` preserved, `call_count == 1`);
     - `httpx2.ReadTimeout` -> `TransportTimeoutError` (`__cause__` preserved, `call_count == 1`).
   - **Unlanded T60 keys sent unencoded (Library #3):** keys containing NUL (`\x00`), CR (`\r`), LF (`\n`), `/` in `record_key`, `.`, `..`, and 1,025-byte keys are accepted and sent unencoded in JSON in both `pocket_key` and `record_key` positions.
   - **Cross-route key handling test (Library #7; DN5):** varies each unusual key (`"a/b"`, `"%"`, `"a b"`, `"é"`, `"."`, `".."`) in **both** the `pocket_key` and the `record_key` position through both `client.publish(...)` and `client.publish_batch(...)`, asserting `publish` percent-encodes path segments (`a%2Fb`, `%25`, `a%20b`, `%C3%A9`, `%2E`, `%2E%2E`) while `publish_batch` sends them unencoded in the JSON body; and for keys refused by 0018 (`""`, lone surrogate `\ud800`, non-`str`) in **both** `pocket_key` and `record_key` positions, asserts both routes refuse before sending (`InvalidArgumentError`) with zero recorded `respx2` calls.

2. **`tests/test_batch_publish_pact.py`** (Contract and client tests checkbox 1; Done checkbox 4):
   - Uses the shared `pact_server` fixture, driving every interaction through real `PachinkoClient.publish_batch(...)`:
     - **Mixed batch of all 5 outcomes:** 5 rows covering `created`, `new_key`, `superseded`, `stale`, and `equal_rank` (one each, including a key with `/` sent unencoded as `"orders/2026"` in JSON and a padded base64 payload `"aGVsbG8="`) -> `200 {"outcomes": ["created", "new_key", "superseded", "stale", "equal_rank"]}` -> asserts exact `result == BatchPublishResult(outcomes=(BatchPublishOutcome.CREATED, BatchPublishOutcome.NEW_KEY, BatchPublishOutcome.SUPERSEDED, BatchPublishOutcome.STALE, BatchPublishOutcome.EQUAL_RANK))` so reordering or dropping any outcome fails.
     - **`too_many_rows` (`413`):** provider state sets a small max-batch-rows limit (e.g. 2 rows) and client sends 3 rows -> `413 {"error": "too_many_rows", "message": match.type(...)}` -> raises `TooManyRowsError` with matching `.status_code`, `.code`, and verbatim `.message`.
     - **`payload_too_large` naming a row (`413`):** provider state sets a small max-payload limit (4 bytes) and client sends 2 rows where row 2 has `b"hello"` (5 bytes, `"aGVsbG8="`) -> `413 {"error": "payload_too_large", "message": match.type("row 2 payload exceeds limit")}` -> raises `PayloadTooLargeError` with matching `.status_code`, `.code`, and verbatim `.message`.

3. **`tests/test_cli_batch_publish.py`** (CLI checkboxes 1 and 2; PROPOSED P1, P2; DA2, DA3/DN1, DN2, DN6, DN7):
   - **`publish-batch --help` and Typer usage errors:**
     - `publish-batch --help` asserts `--input`, metavar `PATH`, default `-`, write-timeout guidance (`--timeout` before the command, 35 s read / 30 s default request timeout), and absence of `<str>`;
     - Typer usage errors: unexpected positional argument, unknown `--file` option, and `--input` missing its value -> exit `2`, empty stdout, Typer usage text on stderr (each asserting its reason), zero requests.
   - **Success, `equal_rank` data exits, and 1,001-row batch (`CliRunner` + `respx2`; DA3, DN1):**
     - all-applied batch (`["created", "new_key", "superseded", "stale"]`) -> stdout single-line UTF-8 JSON `{"outcomes": [...]}`, empty stderr, exit `0`;
     - batch with one `equal_rank` row alongside other outcomes, and batch where every row is `equal_rank` -> stdout single-line UTF-8 JSON `{"outcomes": [...]}`, empty stderr, exit `6`;
     - 1,001-row NDJSON batch -> one `POST /records` request holding all 1,001 rows in order, stdout JSON with all 1,001 outcomes, empty stderr, exit `0` (kept out of inline snapshots).
   - **All 11 refusal rows, transport errors, and protocol errors (`CliRunner` + `respx2`):**
     - all 11 refusal rows (`bad_request` 20 through `request_timeout` 30, including both `records[n]` and `row N` verbatim messages) -> empty stdout, full stderr JSON `{"error", "status_code", "message"}`, exact exit code;
     - `ConnectError` (exit `10`, `transport_error`), `ReadTimeout` (exit `11`, `transport_timeout`), outcome count mismatch / unknown outcome (exit `12`, `protocol_error` with `status_code`).
   - **Input sources, binary safety, and LF-split NDJSON edge cases (PROPOSED P1, P2; DA2, DN2, DN6, DN7):**
     - `--input <path>`, default stdin (omitted `--input`), and explicit `--input -` reading multi-row NDJSON with empty `b""`, padded base64, binary non-UTF-8 payload (`b"\xff\x00\xfe\r\nabc"`), negative/extreme signed 64-bit ranks (`-2**63`, `2**63 - 1`), and unencoded keys with `/`, `%`, space, non-ASCII, and T60-only-forbidden keys;
     - installed console script subprocess binary-stdin test against Pact (`managed_pact_harness(..., should_publish=lambda: False)`) with `PYTHONIOENCODING=ascii` piping UTF-8 NDJSON containing a non-ASCII key (e.g. `"café"`) and binary-derived base64 payload directly into `pachinko-client --base-url <url> publish-batch` (proving binary stdin reading works where text-mode reading raises `UnicodeDecodeError`, DN6a; `LC_ALL=C` is not used);
     - valid row containing `U+2028` inside a JSON string (not split by LF splitting -> sent intact);
     - CRLF (`\r\n`) rows, blank lines containing only space, tab, and CR (skipped), and a bare CR (`\r`) between JSON tokens inside one row (valid JSON whitespace -> accepted, DA2);
     - two whole JSON objects separated only by a bare CR (`{...}\r{...}`) -> not split into two rows, fails JSON parsing on that 1-based line with exit `2` and zero requests (DA2);
     - bad row following blank lines reports the exact 1-based line number counting the blank lines (e.g. blank lines 1–2, bad row on line 3 -> message names `Line 3`);
     - non-JSON whitespace lines (`\v`, `\f`, `\u00a0`, `\u2028`), a UTF-8 BOM (`\xef\xbb\xbf`) alone on line 1, AND a UTF-8 BOM directly preceding a valid JSON row on line 1 (DN6b) -> not skipped/stripped, exit `2` naming `Line 1` with zero requests (P2, DN6b);
     - repeated key in a row (`{"pocket_key": "p", "record_key": "k", "rank": 1, "rank": 2, "payload": ""}`) exits `2`, empty stdout, `invalid_argument` stderr JSON naming the 1-based line and duplicate key, zero requests (P1, DN3);
     - `NaN`, `Infinity`, `-Infinity`, >4,300-digit integer (`ValueError`), and deeply nested JSON (`RecursionError`) each exit `2` with `invalid_argument` stderr JSON naming the 1-based line and stable client-authored detail text, zero requests (DN7);
     - invalid UTF-8 bytes, invalid JSON, non-object JSON (`[]`, `"x"`, `1`, `null`), missing required key, unknown extra key, wrong field type (`bool` rank, `float` rank, non-`str` key/payload), invalid `PublishRecord` fields (empty keys, out-of-range rank, `\ud800` lone surrogate in JSON string), invalid canonical base64 (unpadded, whitespace, non-canonical trailing bits, URL-safe), repeated key, non-standard JSON constant, >4,300-digit int, deep nesting, two objects separated by bare CR, and non-JSON whitespace — **tested on line 2 after a valid line 1** for every kind of row error (DN2), plus line-1 cases and zero non-blank lines (empty input and blank-lines-only input), each asserting exit `2`, empty stdout, `invalid_argument` stderr JSON naming the 1-based line (with stable client-authored detail text for every UTF-8 and JSON error, DN7), and zero requests.
   - **Unreadable paths, stdin edge cases, non-blocking stdin, and base-URL ordering:**
     - missing file path, `"./missing//file.jsonl"`, `""`, directory path, and `"bad\x00path"` -> exit `2`, empty stdout, `invalid_argument` stderr JSON naming the exact path as given, zero requests;
     - installed console script subprocess with stdin closed (`<&-`) and write-only stdin (`0>/dev/null`), each with default and explicit `"-"`, targeting a closed loopback port -> exit `2` (never `10`), empty stdout, `invalid_argument` JSON naming `"-"`;
     - closed-buffer `ValueError` via `_read_payload_bytes("-", label="batch input")` -> raises `InvalidArgumentError` naming `"-"`;
     - non-blocking stdin refused before reading (in-process unit test and console script subprocess, skipped on Windows) -> exit `2`, `invalid_argument` JSON naming `"-"`, zero requests;
     - base-URL-before-read ordering in subprocess with stdin closed (`<&-`) across omitted `--base-url`, `--base-url ""`, and `PACHINKO_BASE_URL=""`, each with default and explicit `"-"` -> exit `2`, stderr carries missing-base-URL message (never stdin message).

4. **Updated existing test and script files (CLI checkbox 3):** `tests/test_api.py`, `tests/test_boundaries.py`, `tests/test_cli.py`, `tests/test_cli_probes.py`, `scripts/wheel_smoke.py`, and `tests/test_wheel_smoke.py` (as listed in the shared-file table above).

5. **Inline snapshots ([decision 0020](../../../docs/decisions/0020-inline-snapshots.md)):**
   - Empty `snapshot()` calls placed beside ordinary assertions (never in place of them) in `tests/test_batch_publish.py` and `tests/test_cli_batch_publish.py` using `tests/snapshot_views.py` (`cli_transcript`, `request_view`, `error_view`, `case_name`). The builder never writes or edits snapshot contents; after the builder pushes and says `IDLE`, the manager runs `just snapshots`, reviews the diff, commits it, and tells the builder to pull.
   - Left out of snapshots: `tests/test_batch_publish_pact.py`, colour tests, 1,001-row library and CLI cases (DA3/DN1), 1,025-byte keys, giant >4,300-digit / deeply nested stdin payloads (only short error views or assertions), `UNIFIED_EXIT_CODE_CASES`, and any text that varies by operating system or Python version.

### Order of red-green steps (Phase 2)

1. **Design review updates (commit & push):**
   - Apply DA1–DA3 and DN1–DN8 to `docs/specs/publish.allium` and this `## Test plan`; commit and push.
2. **Library `BatchPublishOutcome`, `PublishRecord`, `BatchPublishResult`, `PachinkoClient.publish_batch`, Pact tests, and `__all__` controls (red -> green, commit & push, then `IDLE`):**
   - Commit red tests (`tests/test_batch_publish.py`, `tests/test_batch_publish_pact.py`, updated `EXPECTED_PUBLIC_ALL` in `tests/test_api.py` and `scripts/wheel_smoke.py`) first so history shows red.
   - Implement `BatchPublishOutcome`, `PublishRecord`, and `BatchPublishResult` in `src/pachinko_client/_types.py`, export them in `src/pachinko_client/__init__.py`, and implement `PachinkoClient.publish_batch` in `src/pachinko_client/_client.py`; run targeted `pytest` and `mypy`; commit, push, and signal `IDLE` so the manager can run the gate, the Pact fail-then-pass probes, and `just snapshots`.
3. **CLI `publish-batch` command, boundaries, tests, command lists, and docs (red -> green, commit & push):**
   - Pull the manager's snapshot commit; commit red tests (`tests/test_cli_batch_publish.py`, updated `EXPECTED_CLI_EXPORTS` in `tests/test_boundaries.py`, updated `UNIFIED_EXIT_CODE_CASES` in `tests/test_cli_probes.py`, updated command lists in `tests/test_cli.py`, `scripts/wheel_smoke.py`, and `tests/test_wheel_smoke.py`) first so history shows red.
   - Update `tach.toml` and `docs/boundaries.md`, extend `_read_stdin_bytes` / `_read_payload_bytes` and add NDJSON parsing + `publish_batch_command` + `_DataOutcome.BATCH_EQUAL_RANK` in `src/pachinko_client/cli.py`, and update implemented-routes sentences in `README.md` and `AGENTS.md`; run targeted `pytest` and `mypy`; commit and push, then pause (`IDLE`) for the manager to run `just snapshots` and commit snapshot text.
4. **Full suite verification, fail-then-pass evidence, and hand-back draft (commit & push):**
   - Pull the manager's snapshot commit; run the full test suite and type checking (marking `MANAGER TO RUN` where sandbox tools are unavailable); tick completed checkboxes; append `## Hand-back` with review table, fail-then-pass evidence (mixed-batch Pact failing on reordered/dropped outcome then passing), wire facts with `http-api.md` sections at `2df967e4149c31a71b515d55093835d84905494e`, `respx2`-only refusal reasons (`body_too_large`, `bad_request`, `408`, `503`), checkboxes read through 0018, spec divergence (including P1–P3 and ticket 04 rulings carried over), and known limits; commit, push, and signal `READY FOR REVIEW <sha>`.
