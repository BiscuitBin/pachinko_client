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

**Status:** done

## Library

- [x] The batch publish method returns per-row outcomes in the type 0018 gives, in row order. A response whose outcome count differs from the row count is handled as 0018 says, with a test.
- [x] An empty row list, and a rank out of range on any row, are handled as 0018 decided: refused on the client, or sent and refused by the server.
- [x] The key checks 0018 chose, including any for empty keys or T60's key rules, apply to every row through ticket 03's shared codecs, with a test that a refused key in any row stops the whole batch before sending.
- [x] The row named by a `bad_request` or `payload_too_large` message reaches the caller as 0018's error model says. The message text is not parsed unless 0018 decided to parse it. If it is parsed, both namings are handled: `records[n]` from 0 and `row N` from 1, with a test for each.
- [x] The request body is exactly `{"records": [...]}`, and each row is exactly `pocket_key`, `record_key`, `rank` and `payload`. A test asserts the decoded body, so that no extra field, which the pin refuses for the whole batch, is ever sent.
- [x] An unknown per-row outcome is handled as 0018 says, with a test.
- [x] A cross-route test publishes the same unusual keys (with `/`, `%`, a space and non-ASCII text) through the single and the batch methods. For each key that 0018's key checks allow, it asserts that the path segment is encoded and the JSON body value is not. A key that 0018's checks refuse is refused before sending on both routes, and the respx2 router records no call.

## Contract and client tests

- [x] Pact interactions through the real client:
  - a mixed batch answering `created`, `new_key`, `superseded`, `stale` and `equal_rank` in row order;
  - `too_many_rows`;
  - `payload_too_large` naming a row.
- [x] respx2 tests cover:
  - `body_too_large`: provoking it on the provider needs a body over 16 MiB, as in ticket 04;
  - 503 `not_ready`;
  - a 408 that is not retried;
  - an outcome count that does not match the rows;
  - transport errors.

## CLI

- [x] The batch publish command reads rows from a file or `-` for stdin in 0018's format. Payloads are binary-safe, and the input is streamed or buffered as 0018 decided.
- [x] Output and exit codes follow 0018, including how a batch with some `equal_rank` rows exits. There is a test for each class.
- [x] The interface controls are updated in the same change, and each stays an exact list:
  - `__all__`, and the exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`;
  - for each new name the CLI imports, `tach.toml` `expose`, its stated-exactly block (ticket 03), and the exact-imports assertion in `tests/test_boundaries.py`. A name only library callers use stays out of `expose`.
  - every new module in `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`.

## Done

- [x] `just check` passes *(last full run before the hand-back edits: `b428b6a`, 2,576 tests; see "Fail-then-pass evidence", item 6)*
- [x] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [x] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Tickets 06 and 07 may land first. Re-run `just check`, then run the `handback` review, and fix or rebut each finding. *(`main` was merged at `9e80256`, `1166776` and `b428b6a` rather than rebased because a live remote builder rules out a force-push; every finding of `handback` rounds 1 to 4 has a disposition below.)*
- [x] Fail-then-pass evidence in the hand-back: the mixed-batch Pact interaction failing when the client reorders or drops an outcome, then passing.
- [x] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections.

## Test plan

### Spec confirmation and proposed amendments

Checked the batch-publish portion of [`docs/specs/publish.allium`](../../../docs/specs/publish.allium) (`BatchPublishOutcome`, `PublishRecord`, `BatchPublishResult`, `BatchPublishCall`, `PublishLibrarySurface` / `@guarantee PublishBatchWireContract`, `BatchPublishWireSurface`, `PublishCliSurface` / `@guarantee PublishBatchCliCommand`, and rules `CallPublishBatch`, `RejectInvalidPublishBatchInput`, `DeliverBatchPublishResult`, `DeliverBatchPublishRefusal`, `FailBatchPublishCall`, `RunCliPublishBatchAllApplied`, `RunCliPublishBatchWithEqualRank`) by eye against [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) (sections 1, 2, 3, 4, 5, 6, 7, and 9), [decision 0019](../../../docs/decisions/0019-client-spec-layout-and-wire-imports.md), [decision 0020](../../../docs/decisions/0020-inline-snapshots.md), [docs/terminology.md](../../../docs/terminology.md), and upstream `docs/reference/http-api.md` at pin `2df967e4149c31a71b515d55093835d84905494e`:

- **Authoritative pin:** `BiscuitBin/pachinko` branch `quint-spec` commit `2df967e4149c31a71b515d55093835d84905494e` (T51 landed; T60 unlanded), matching decision 0018 Section 1 and overriding `.scratch/mvp-client/README.md`'s `6778e9b`. `POST /records` did not change between `6778e9b` and `2df967e4149c31a71b515d55093835d84905494e`.
- **Enum, value, entity, and method names:** `BatchPublishOutcome` (`created | new_key | superseded | stale | equal_rank`), `PublishRecord(pocket_key, record_key, rank, payload)`, `BatchPublishResult(outcomes: tuple[BatchPublishOutcome, ...])`, `BatchPublishCall`, and `PachinkoClient.publish_batch(records: Sequence[PublishRecord]) -> BatchPublishResult` all match decision 0018 sections 2, 5, and 7.
- **Wire contract and lifecycle precedence:** `POST /records` with exact JSON body `{"records": [{"pocket_key", "record_key", "rank", "payload"}, ...]}` and no extra fields; JSON keys validated without percent-encoding (`"a/b"` travels as `"a/b"`); open-client guard (`_active_http_client()`) runs ahead of argument checks (`ClientClosedError` wins on an unentered/closed client or closed supplied client regardless of `records`); pre-request snapshot tuple taken from `records` before `POST /records` so outcome-count comparison cannot be skewed if the caller mutates a list while the request is in flight; HTTP `200 {"outcomes": [...]}` decoded via `parse_json_object` + `JsonObjectReader.require_enum_list` (ignoring extra unknown top-level JSON fields, failing closed with `ProtocolError` via `reader.protocol_error` on count mismatch, missing/non-list `outcomes`, or non-string/unknown entries); per-row `equal_rank` returned as data; all 11 refusal rows mapped uniformly via `_decode_refusal` (never `PullTimeoutError`) with verbatim `message` text (`records[n]` 0-based and `row N` 1-based passed through unparsed); no automatic retries; retry safety and ambiguity (`stale` / `equal_rank` on retry does not prove the first attempt landed) documented on `publish_batch`.
- **Single-publish scope:** `PublishOutcome`, `PublishCall`, `@guarantee PublishWireContract`, `PublishWireSurface`, and single-publish rules belong to ticket 04 and stayed untouched. `@guarantee PublishCliCommand` was later amended in `296e038` by maintainer ruling of 2026-12-16 (CR1) so both `publish` and `publish-batch` apply the non-blocking descriptor check to opened paths too.
- **Ticket 04 rulings carried over to batch publish (and extended by CR1 in `296e038`, `2f219af`):**
  - **(a) Base URL checked before `--input` / stdin is read:** `publish-batch` runs `_require_cli_options(ctx)` before reading `--input` / stdin, so a missing or empty `--base-url` / `PACHINKO_BASE_URL` exits `2` with `{"error": "invalid_argument", "message": ...}` on stderr (empty stdout, zero requests) without waiting on stdin.
  - **(b) Unreadable `PATH`, closed/unreadable stdin, and NUL-byte `PATH`:** `_read_payload_bytes` and `_read_binary_stream` (renamed from `_read_stdin_bytes` for CR1) are shared with a `label: str = "payload"` keyword parameter so `publish`'s `"-"` messages stay byte-for-byte identical. Missing, directory, or unreadable `PATH` — including closed stdin (`sys.stdin is None`), write-only stdin (`OSError`), closed-buffer `ValueError`, and a NUL byte in `PATH` (`ValueError`) — writes `{"error": "invalid_argument", "message": "<detail>"}` naming `PATH` verbatim and the reason to stderr (empty stdout), sends zero requests, and exits `2`.
  - **(c) Non-blocking streams refused before reading (not checked on Windows):** `_read_payload_bytes` opens `Path(payload_file).open("rb")` and routes both stdin (`"-"`) and opened paths through `_read_binary_stream`, checking `os.get_blocking` before reading (skipped on Windows). `"-"` messages stay byte for byte unchanged; non-`"-"` paths (such as `/dev/stdin` or `/dev/fd/0` on macOS) emit `Cannot read {label} from {source!r}: input is non-blocking.` with exit `2` and zero requests. Blocking named pipes are read whole.
  - **(d) Whole-upload write timeout documented (no timeout changed):** Because `httpx2` sends the JSON body as one write — and batch bodies are the largest requests the client sends — `ClientTimeout.write` (default 10 s) bounds the whole upload rather than an idle stall. Documented in ticket 04's words in `@guarantee PublishBatchWireContract`, `PachinkoClient.publish_batch` docstring, `publish_batch_command` docstring, and `--input` help (noting `ClientTimeout(write=...)` in the library and root `pachinko-client --timeout 60 publish-batch ...` before the command on the CLI, which sets every phase and lowers the 35 s read timeout sitting above the service's default 30 s request timeout if set below 35 s).
- **LF-split NDJSON and stable error detail rules (committed in `@guarantee PublishBatchCliCommand`):**
  - Raw input bytes are split on `b"\n"` (never `str.splitlines()`, which cuts a valid row at `U+2028`, and never `bytes.splitlines()`, which cuts a row at a bare CR), preserving CRLF trailing `\r` as JSON whitespace accepted by `json.loads`.
  - 1-based line numbers count blank lines too (tested with a bad row after blank lines).
  - `json.loads` uses `parse_constant` to reject `NaN`, `Infinity`, and `-Infinity`; integers exceeding Python's 4,300-digit string-conversion limit (`ValueError`) and over-deep JSON nesting (`RecursionError`, whose message differs across Python 3.13 and 3.14) are caught and reported with stable client-authored detail text naming the 1-based line (never quoting Python's exception text), exiting `2` with zero requests.
- **PROPOSED spec amendments accepted in design review (both Astra and Neon confirmed P1–P3 do not contradict decision 0018, so all three stay and are listed under Spec divergence in the hand-back):**
  - **(P1 — PROPOSED) Repeated key in one NDJSON row:** `json.loads` silently keeps the last value by default. Pass `object_pairs_hook` to refuse any duplicate key in a JSON object on a row with `invalid_argument` (exit `2`, empty stdout, zero requests), naming the 1-based line and duplicate key.
  - **(P2 — PROPOSED) Definition of "blank line":** A line containing only RFC 8259 JSON whitespace — space (`U+0020`), horizontal tab (`U+0009`), and carriage return (`U+000D`), including an empty line `""` (after splitting raw bytes on `b"\n"`). Non-JSON whitespace lines (such as `\v`, `\f`, `\u00a0`, `\u2028`, or a UTF-8 BOM `\ufeff`, alone or directly before a row) are not blank and fail JSON parsing on their 1-based line.
  - **(P3 — PROPOSED) Non-`Sequence` `records` (plus `str`/`bytes`/`bytearray`/`memoryview`):** `PachinkoClient.publish_batch(records)` rejects any `records` value that is not a `collections.abc.Sequence` (such as a generator, `set`, `dict`, or `None`) or is a `str`/`bytes`/`bytearray`/`memoryview` (HN1, `296e038`, `2f219af`) with `InvalidArgumentError` before sending, without consuming a generator or leaking `TypeError`/`ValueError`.
- **Spec gate (`alliumpy gate` / `just spec-gate`):** manager ran `just check` (spec gate included), exit `0`, at `9e80256`, `9aff4b3`, `f64b68c`, `2f219af`, and `1166776`.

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
- **Client-side validation (Library checkboxes 2 and 3):** Per decision 0018 sections 4 and 5, empty `records`, non-`Sequence` / `str`/`bytes`/`bytearray`/`memoryview` `records` (P3, HN1), non-`PublishRecord` elements, empty or non-strict-UTF-8 `pocket_key` / `record_key`, out-of-range or `bool`/non-`int` `rank`, and non-`bytes` `payload` are all refused on the client with `InvalidArgumentError` before sending (zero `respx2` calls). Keys that only unlanded T60 forbids (NUL `\x00`, CR `\r`, LF `\n`, `/` in `record_key`, `.`, `..`, and 1,025-byte keys) are allowed and sent unencoded in JSON.
- **Refusal message handling (Library checkbox 4):** Per decision 0018 Section 5, refusal `message` text is never parsed; both serde 0-based `records[n]` and route 1-based `row N` messages reach the caller verbatim on `RefusalError.message` (and CLI stderr JSON `"message"`).
- **CLI format and exit codes (CLI checkboxes 1 and 2):** Per decision 0018 Section 9, `publish-batch` takes `--input PATH` (`str`, `metavar="PATH"`, default `"-"` for binary stdin), reads JSON Lines (NDJSON), decodes payloads via `pachinko_client.decode_payload`, buffers all rows in memory with no client-side row count cap, prints single-line UTF-8 JSON `{"outcomes": [...]}` on stdout, and exits `0` (`_DataOutcome.OK`) when no row is `equal_rank` or `6` (`_DataOutcome.BATCH_EQUAL_RANK`, added alongside existing `_DataOutcome.OK` `0`, `NOT_READY` `3`, `NO_POCKET` `4`, and `NO_LEASE` `5` in `ERROR_EXIT_CODES`, zero literal exit codes in branches) when at least one row is `BatchPublishOutcome.EQUAL_RANK`.
- **Interface controls (CLI checkbox 3):** Per decision 0018 Section 7:
  - `BatchPublishOutcome`, `BatchPublishResult`, and `PublishRecord` are added alphabetically to `pachinko_client.__all__` (40 names on `main` after tickets 06 and 07, merged at `1166776` and `b428b6a`, including `MarkResult`, `PocketFate`, `ReleaseResult` and `RenewResult` -> 43 names total) and its exact assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`.
  - Only `BatchPublishOutcome`, `PublishRecord`, and `decode_payload` are added alphabetically to `tach.toml` `[[interfaces]] expose`, `docs/boundaries.md`, and `EXPECTED_CLI_EXPORTS` in `tests/test_boundaries.py` (22 names on `main` -> 25 names total; tickets 06 and 07 left `expose` unchanged); `BatchPublishResult` stays out of `expose` because `cli.py` reads `.outcomes` inline without importing `BatchPublishResult`.
  - No new module is added under `src/pachinko_client/`, so `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py` stay unchanged.

### Shared files that change (and files left untouched)

Ticket 05 (pull and lease) merged into this branch at `9e80256`, ticket 06 (ack and nack) at `1166776`, and ticket 07 (renew and release) at `b428b6a`. Edits to the shared files stay minimal and alphabetical.

| File | Phase 2 change |
| --- | --- |
| `docs/specs/publish.allium` | Amended in Phase 1 (`db207b5`), design-review update (`d4f93bb`), and hand-back round 1 (`296e038` for HN1 `memoryview` and CR1 non-blocking opened paths in both `PublishCliCommand` and `PublishBatchCliCommand`). |
| `src/pachinko_client/_types.py` | Add `BatchPublishOutcome(StrEnum)` (`CREATED`, `NEW_KEY`, `SUPERSEDED`, `STALE`, `EQUAL_RANK`), `PublishRecord` (`@dataclass(frozen=True, slots=True)` validating via `validate_identifier`, `validate_rank`, and strict `bytes` check in `__post_init__`), and `BatchPublishResult` (`@dataclass(frozen=True, slots=True)` with `outcomes: tuple[BatchPublishOutcome, ...]`). |
| `src/pachinko_client/_client.py` | Add `PachinkoClient.publish_batch(records: Sequence[PublishRecord]) -> BatchPublishResult`, calling `_active_http_client()` before argument validation, rejecting non-`Sequence`/`str`/`bytes`/`bytearray`/`memoryview`/empty/non-`PublishRecord` inputs, snapshotting to a `tuple` before `_request("POST", "/records", json_body=...)`, decoding via `parse_json_object`, `JsonObjectReader.require_enum_list`, `JsonObjectReader.protocol_error` on count mismatch against the snapshot tuple, and `_decode_refusal`. |
| `src/pachinko_client/__init__.py` | Import and export `"BatchPublishOutcome"`, `"BatchPublishResult"`, and `"PublishRecord"` alphabetically in `__all__` (40 -> 43 names after tickets 06 and 07). |
| `src/pachinko_client/cli.py` | Import `BatchPublishOutcome`, `PublishRecord`, and `decode_payload` alphabetically from `pachinko_client` (alongside existing `NoPocket` and `encode_payload`); add `_DataOutcome.BATCH_EQUAL_RANK = "batch_equal_rank"` and `_DataOutcome.BATCH_EQUAL_RANK: 6` in `ERROR_EXIT_CODES` (alongside existing `OK` `0`, `NOT_READY` `3`, `NO_POCKET` `4`, and `NO_LEASE` `5`); rename `_read_stdin_bytes` to `_read_binary_stream(stream, *, source, label="payload")` and route both stdin (`"-"`) and `Path(payload_file).open("rb")` through it (CR1, `2f219af`, keeping `publish`'s `"-"` messages byte for byte unchanged); add LF-split strict NDJSON parser helper (ordered line-by-line decode/parse, `parse_constant`, duplicate-key `object_pairs_hook`, JSON-whitespace blank lines, and stable client-authored detail text for every UTF-8 and JSON error) and `publish_batch_command` (`@app.command("publish-batch")`, `--input PATH` default `"-"`, write-timeout docstring and help). |
| `tach.toml` | Add `"BatchPublishOutcome"`, `"PublishRecord"`, and `"decode_payload"` alphabetically to `[[interfaces]] expose` (22 -> 25 names, keeping existing `NoPocket` and `encode_payload`; `BatchPublishResult` stays out). |
| `docs/boundaries.md` | Mirror the exact `tach.toml` `expose` additions in the stated-exactly configuration block (22 -> 25 names). |
| `tests/test_boundaries.py` | Add `"BatchPublishOutcome"`, `"PublishRecord"`, and `"decode_payload"` alphabetically to `EXPECTED_CLI_EXPORTS` (22 -> 25 names). |
| `tests/test_api.py` | Add `"BatchPublishOutcome"`, `"BatchPublishResult"`, and `"PublishRecord"` alphabetically to `EXPECTED_PUBLIC_ALL` (40 -> 43 names). |
| `scripts/wheel_smoke.py` | Add `"BatchPublishOutcome"`, `"BatchPublishResult"`, and `"PublishRecord"` alphabetically to `EXPECTED_PUBLIC_ALL` (40 -> 43 names), and `"publish-batch"` to `required_help_tokens` (alongside `healthz`, `publish`, `readyz`, `pull`, `lease`, `ack`, `nack`, `renew`, and `release`). |
| `tests/test_wheel_smoke.py` | Add `publish-batch` to all three `help_line` fakes (`test_smoke_strips_hostile_proxy_env_vars_for_probe`, `test_smoke_fails_when_probe_exits_zero_or_writes_stdout`, and ticket 06's `test_smoke_fails_when_help_lists_nack_without_ack`, M3 in `1166776`). |
| `tests/test_cli.py` | Add `"publish-batch"` to command-row checks (`_has_command_row`) alongside `healthz`, `publish`, `readyz`, `pull`, `lease`, `ack`, `nack`, `renew`, and `release`, plus the dropped-command control test (`1166776`, `b428b6a`); root help snapshots refreshed by the manager via `just snapshots`. |
| `tests/test_cli_probes.py` | Add the `_DataOutcome.BATCH_EQUAL_RANK` (exit `6`) row and its trigger helper to `UNIFIED_EXIT_CODE_CASES` alongside existing `NO_POCKET` (`4`) and `NO_LEASE` (`5`) rows (add row only). |
| `tests/test_cli_publish.py` | Add CR1 tests (`f1e6bab`, refined in `1a8d52a` for H2N1/H2N2): `_read_binary_stream` non-blocking path unit test, macOS-only `/dev/stdin` console-script tests, and POSIX named-pipe test across a writer pause. |
| `README.md` | Update the Status paragraph to name `healthz`, `readyz`, `publish`, `publish-batch`, `pull`, `lease`, `ack`, `nack`, `renew`, and `release`, leaving only the `hold_lease` library helper to follow. |
| `AGENTS.md` | Update line 3 to name the `healthz`, `readyz`, `publish`, `publish-batch`, `pull`, `lease`, `ack`, `nack`, `renew`, and `release` routes, and to say that only the `hold_lease` library helper is still to come. |

Shared files explicitly left untouched: `scripts/check_boundaries.py`, `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`, `tests/conftest.py` (both-backends audit untouched; no empty-argname parametrization), `docs/decisions/0018-mvp-client-scope.md`, `docs/decisions/0019-client-spec-layout-and-wire-imports.md`, `docs/decisions/0020-inline-snapshots.md`, `tests/test_pact.py`, `tests/test_respx2.py`, `tests/test_publish.py`, `tests/test_publish_pact.py`, `tests/test_pull.py`, `tests/test_lease.py`, `tests/test_pact_lease.py`, `tests/test_cli_pull.py`, `tests/test_ack_nack.py`, `tests/test_pact_ack_nack.py`, `tests/test_cli_ack_nack.py`, `pyproject.toml`, and `uv.lock`.

### New test files and cases mapped to ticket checkboxes

HTTP test doubles are Pact and `respx2` only (no monkeypatched `httpx2.AsyncClient`, no custom transport, no raw TCP listener, no mock library). All async tests run on both `asyncio` and `trio` through the shared `anyio_backend` fixture with no overrides or empty-argname parametrization.

1. **`tests/test_batch_publish.py`** (Library checkboxes 1–7; Contract and client tests checkbox 2; DA3/DN1, DN5, DN8, HN1, HN3):
   - **`PublishRecord` construction validation (Library #2, #3):** valid records (plain, empty `b""`, binary non-UTF-8 `b"\x00\xff\xfe\r\n"`, signed 64-bit rank endpoints `-2**63`, `0`, `2**63 - 1`, and T60-only-forbidden keys) succeed and are frozen; invalid `pocket_key` / `record_key` (empty `""`, non-`str`, lone UTF-16 surrogate `\ud800`), invalid `rank` (`-2**63 - 1`, `2**63`, `True`, `False`, `1.5`, `"1"`, `None`), and non-`bytes` `payload` (`"hi"`, `bytearray(b"hi")`, `memoryview(b"hi")`, `None`, `123`) raise `InvalidArgumentError`.
   - **Mixed-batch outcomes, exact request JSON body, and unencoded keys (Library #1, #5):** sends `POST /records` with exact body `{"records": [{"pocket_key", "record_key", "rank", "payload"}, ...]}` (exact 1-key outer object, exact 4-key per-row objects, no extra field), returns `BatchPublishResult(outcomes=(...))` matching row order across all five `BatchPublishOutcome` values (`CREATED`, `NEW_KEY`, `SUPERSEDED`, `STALE`, `EQUAL_RANK`), accepts tuple or list `Sequence` inputs, works on both owned and caller-supplied `httpx2.AsyncClient` (including base-URL path prefix), and ignores extra unknown top-level JSON fields on HTTP `200`.
   - **No client-side row cap (DA3, DN1, HN3):** sends a 1,001-row batch in one `POST /records` request comparing every row in order (`decoded == {"records": expected_wire_records}`) and returns the full 1,001-outcome `BatchPublishResult` (kept out of inline snapshots).
   - **Pre-send validation on `publish_batch` (Library #2, #3; PROPOSED P3; HN1):** empty list `[]` and empty tuple `()`, non-`Sequence` values (`None`, generator `(r for r in [valid])`, `set`, `dict`, `123`), `str` / `bytes` / `bytearray`, live and released `memoryview`, and a sequence containing a non-`PublishRecord` element (at index 0 or a later index, e.g. a dict or `None`) all raise `InvalidArgumentError` before sending with zero recorded `respx2` calls (and a generator is not consumed).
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
   - **Cross-route key handling test (Library #7; DN5; M1):** varies each unusual key (`"a/b"`, `"%"`, `"a b"`, `"é"`, `"."`, `".."`) in **both** the `pocket_key` and the `record_key` position through both `client.publish(...)` and `client.publish_batch(...)`, asserting `publish` percent-encodes path segments (`a%2Fb`, `%25`, `a%20b`, `%C3%A9`, `%2E`, `%2E%2E`) while `publish_batch` sends them unencoded in the JSON body; and for keys refused by 0018 (`""`, lone surrogate `\ud800`, non-`str`) in **both** `pocket_key` and `record_key` positions, asserts both routes refuse before sending (`InvalidArgumentError`) with zero recorded `respx2` calls.

2. **`tests/test_batch_publish_pact.py`** (Contract and client tests checkbox 1; Done checkbox 4):
   - Uses the shared `pact_server` fixture, driving every interaction through real `PachinkoClient.publish_batch(...)`:
     - **Mixed batch of all 5 outcomes:** 5 rows covering `created`, `new_key`, `superseded`, `stale`, and `equal_rank` (one each, including a key with `/` sent unencoded as `"orders/2026"` in JSON and a padded base64 payload `"aGVsbG8="`) -> `200 {"outcomes": ["created", "new_key", "superseded", "stale", "equal_rank"]}` -> asserts exact `result == BatchPublishResult(outcomes=(BatchPublishOutcome.CREATED, BatchPublishOutcome.NEW_KEY, BatchPublishOutcome.SUPERSEDED, BatchPublishOutcome.STALE, BatchPublishOutcome.EQUAL_RANK))` so reordering or dropping any outcome fails.
     - **`too_many_rows` (`413`):** provider state sets a small max-batch-rows limit (e.g. 2 rows) and client sends 3 rows -> `413 {"error": "too_many_rows", "message": match.type(...)}` -> raises `TooManyRowsError` with matching `.status_code`, `.code`, and verbatim `.message`.
     - **`payload_too_large` naming a row (`413`):** provider state sets a small max-payload limit (4 bytes) and client sends 2 rows where row 2 has `b"hello"` (5 bytes, `"aGVsbG8="`) -> `413 {"error": "payload_too_large", "message": match.type("row 2 payload exceeds limit")}` -> raises `PayloadTooLargeError` with matching `.status_code`, `.code`, and verbatim `.message`.

3. **`tests/test_cli_batch_publish.py`** (CLI checkboxes 1 and 2; PROPOSED P1, P2; DA2, DA3/DN1, DN2, DN6, DN7, CR1, HN2, HN3, H2N1, H2N2):
   - **`publish-batch --help` and Typer usage errors:**
     - `publish-batch --help` asserts `--input`, metavar `PATH`, default `-`, write-timeout guidance (`--timeout` before the command, 35 s read / 30 s default request timeout), and absence of `<str>`;
     - Typer usage errors: unexpected positional argument, unknown `--file` option, and `--input` missing its value -> exit `2`, empty stdout, Typer usage text on stderr (each asserting its reason), zero requests.
   - **Success, `equal_rank` data exits, and 1,001-row batch (`CliRunner` + `respx2`; DA3, DN1, HN3):**
     - all-applied batch (`["created", "new_key", "superseded", "stale"]`) -> stdout single-line UTF-8 JSON `{"outcomes": [...]}`, empty stderr, exit `0`;
     - batch with one `equal_rank` row alongside other outcomes, and batch where every row is `equal_rank` -> stdout single-line UTF-8 JSON `{"outcomes": [...]}`, empty stderr, exit `6`;
     - 1,001-row NDJSON batch -> one `POST /records` request comparing every row in order (`decoded == {"records": expected_wire_records}`), stdout JSON with all 1,001 outcomes, empty stderr, exit `0` (kept out of inline snapshots).
   - **All 11 refusal rows, transport errors, and protocol errors (`CliRunner` + `respx2`):**
     - all 11 refusal rows (`bad_request` 20 through `request_timeout` 30, including both `records[n]` and `row N` verbatim messages) -> empty stdout, full stderr JSON `{"error", "status_code", "message"}`, exact exit code;
     - `ConnectError` (exit `10`, `transport_error`), `ReadTimeout` (exit `11`, `transport_timeout`), outcome count mismatch / unknown outcome (exit `12`, `protocol_error` with `status_code`).
   - **Input sources, binary safety, and LF-split NDJSON edge cases (PROPOSED P1, P2; DA2, DN2, DN6, DN7, M1, M2):**
     - `--input <path>`, default stdin (omitted `--input`), and explicit `--input -` reading multi-row NDJSON with empty `b""`, padded base64, binary non-UTF-8 payload (`b"\xff\x00\xfe\r\nabc"`), negative/extreme signed 64-bit ranks (`-2**63`, `2**63 - 1`), and unencoded keys with `/`, `%`, space, non-ASCII, and T60-only-forbidden keys;
     - installed console script subprocess binary-stdin test against Pact (`managed_pact_harness(..., should_publish=lambda: False)`) with `PYTHONIOENCODING=ascii` piping UTF-8 NDJSON containing a non-ASCII key (`"orders/é"`) and binary-derived base64 payload directly into `pachinko-client --base-url <url> publish-batch` (proving binary stdin reading works where text-mode reading raises `UnicodeDecodeError`, DN6a; `LC_ALL=C` is not used);
     - valid row containing `U+2028` inside a JSON string (not split by LF splitting -> sent intact);
     - CRLF (`\r\n`) rows, blank lines containing only space, tab, and CR (skipped), and a bare CR (`\r`) between JSON tokens inside one row (valid JSON whitespace -> accepted, DA2);
     - two whole JSON objects separated only by a bare CR (`{...}\r{...}`) -> not split into two rows, fails JSON parsing on that 1-based line with exit `2` and zero requests (DA2);
     - bad row following blank lines reports the exact 1-based line number counting the blank lines (e.g. blank lines 1–2, bad row on line 3 -> message names `Line 3`);
     - non-JSON whitespace lines (`\v`, `\f`, `\u00a0`, `\u2028`), a UTF-8 BOM (`\xef\xbb\xbf`) alone on line 1, AND a UTF-8 BOM directly preceding a valid JSON row on line 1 (DN6b) -> not skipped/stripped, exit `2` naming `Line 1` with zero requests (P2, DN6b);
     - repeated key in a row (`{"pocket_key": "p", "record_key": "k", "rank": 1, "rank": 2, "payload": ""}`) exits `2`, empty stdout, `invalid_argument` stderr JSON naming the 1-based line and duplicate key, zero requests (P1, DN3);
     - `NaN`, `Infinity`, `-Infinity`, >4,300-digit integer (`ValueError`), and deeply nested JSON (200,000 levels, `RecursionError`, M2) each exit `2` with `invalid_argument` stderr JSON naming the 1-based line and stable client-authored detail text, zero requests (DN7);
     - invalid UTF-8 bytes, invalid JSON, non-object JSON (`[]`, `"x"`, `1`, `null`), missing required key, unknown extra key, wrong field type (`bool` rank, `float` rank, non-`str` key/payload), invalid `PublishRecord` fields (empty keys, out-of-range rank, `\ud800` lone surrogate in JSON string), invalid canonical base64 (unpadded, whitespace, non-canonical trailing bits, URL-safe), repeated key, non-standard JSON constant, >4,300-digit int, deep nesting, two objects separated by bare CR, and non-JSON whitespace — **tested on line 2 after a valid line 1** for every kind of row error (DN2), plus line-1 cases and zero non-blank lines (empty input and blank-lines-only input), each asserting exit `2`, empty stdout, `invalid_argument` stderr JSON naming the 1-based line (with stable client-authored detail text for every UTF-8 and JSON error, DN7), and zero requests.
   - **Unreadable paths, stdin edge cases, non-blocking streams, named pipes, and base-URL ordering (CR1, HN2, H2N1, H2N2):**
     - missing file path, `"./missing//file.jsonl"`, `""`, directory path, and `"bad\x00path"` -> exit `2`, empty stdout, `invalid_argument` stderr JSON starting with `"Cannot read batch input from {raw_path!r}: "` followed by a non-empty reason matching `os.strerror(errno.ENOENT)` / `os.strerror(errno.EISDIR)` (on POSIX) where OS-sourced, zero requests (HN2);
     - installed console script subprocess with stdin closed (`<&-`) and write-only stdin (`0>/dev/null`), each with default and explicit `"-"`, targeting a closed loopback port -> exit `2` (never `10`), empty stdout, `invalid_argument` JSON naming `"-"`;
     - closed-buffer `ValueError` via `_read_payload_bytes("-", label="batch input")` -> raises `InvalidArgumentError` naming `"-"`;
     - non-blocking stdin and non-blocking opened path refused before reading (in-process `_read_payload_bytes` and `_read_binary_stream` tests on POSIX, console script subprocess tests for `"-"` on POSIX and `/dev/stdin` on macOS with partial input and empty input, skipped on Windows) -> exit `2`, `invalid_argument` JSON naming the path as given, zero requests (CR1; mirrored for `publish` in `tests/test_cli_publish.py`);
     - blocking named pipe (FIFO) whose writer pauses between two parts is read whole on POSIX (`publish-batch` here and `publish` in `tests/test_cli_publish.py`; H2N1, H2N2);
     - base-URL-before-read ordering in subprocess with stdin closed (`<&-`) across omitted `--base-url`, `--base-url ""`, and `PACHINKO_BASE_URL=""`, each with default and explicit `"-"` -> exit `2`, stderr carries missing-base-URL message (never stdin message).

4. **Updated existing test and script files (CLI checkbox 3 and CR1):** `tests/test_api.py`, `tests/test_boundaries.py`, `tests/test_cli.py`, `tests/test_cli_probes.py`, `tests/test_cli_publish.py`, `scripts/wheel_smoke.py`, and `tests/test_wheel_smoke.py` (as listed in the shared-file table above).

5. **Inline snapshots ([decision 0020](../../../docs/decisions/0020-inline-snapshots.md)):**
   - Empty `snapshot()` calls placed beside ordinary assertions (never in place of them) in `tests/test_batch_publish.py` and `tests/test_cli_batch_publish.py` using `tests/snapshot_views.py` (`cli_transcript`, `request_view`, `error_view`, `case_name`). The builder never writes or edits snapshot contents; after the builder pushes and says `IDLE`, the manager runs `just snapshots`, reviews the diff, commits it, and tells the builder to pull.
   - Left out of snapshots: `tests/test_batch_publish_pact.py`, colour tests, 1,001-row library and CLI cases (DA3/DN1), 1,025-byte keys, giant >4,300-digit / deeply nested stdin payloads (only short error views or assertions), `UNIFIED_EXIT_CODE_CASES`, macOS-only `/dev/stdin` and named-pipe tests, and any text that varies by operating system or Python version.

### Order of red-green steps (Phase 2)

1. **Design review updates (commit & push):**
   - Apply DA1–DA3 and DN1–DN8 to `docs/specs/publish.allium` and this `## Test plan`; commit (`d4f93bb`) and push.
2. **Library `BatchPublishOutcome`, `PublishRecord`, `BatchPublishResult`, `PachinkoClient.publish_batch`, Pact tests, and `__all__` controls (red -> green, commit & push, then `IDLE`):**
   - Commit red tests (`45a3d97`), then implementation (`6f6d7b6`); manager gated and filled snapshots (`9aff4b3`).
3. **CLI `publish-batch` command, boundaries, tests, command lists, and docs (red -> green, commit & push):**
   - Commit red tests (`c6a8bcb`), then implementation (`7bbf8d0`); manager gated and filled snapshots (`f64b68c`).
4. **Hand-back review fixes and hand-back draft:**
   - Apply CR1, HN1, HN2, and HN3 in spec (`296e038`), red tests (`f1e6bab`), and code (`2f219af`); merge `main` (ticket 06, `1166776`); apply round-2 fixes H2N1 and H2N2 (`1a8d52a`); update `## Test plan`, tick completed checkboxes, and add `## Hand-back` (this commit).

## Hand-back

### Review table

| ID | Reviewer | Moment | Finding | Disposition and commit |
| --- | --- | --- | --- | --- |
| DA1 | Astra | `design` (`4fd1829`) | `PublishBatchWireContract` (line 193) stated that refusals apply before any row takes effect in a sentence that also covered `408`; `http-api.md` ("Request timeout") says a command already sent to the owner is not withdrawn. | Fixed (`d4f93bb`): limited the "before any row takes effect" sentence strictly to the route's five ordered checks, and stated separately that a batch answered `408 request_timeout` may still have been applied. |
| DA2 | Astra | `design` (`4fd1829`) | A bare CR (`\r`) between JSON tokens is valid JSON whitespace and should not be refused. | Fixed (`d4f93bb`, `c6a8bcb`, `7bbf8d0`): tested that bare CR between JSON tokens inside one row is accepted, and used two whole JSON objects separated only by bare CR for the refusal. |
| DA3 | Astra | `design` (`4fd1829`) | Nothing tests that there is no client-side row cap. | Fixed (`d4f93bb`, `45a3d97`, `c6a8bcb`): added 1,001-row library and CLI tests (one `POST /records` holding all rows in order, full 1,001-outcome result, kept out of snapshots). |
| DN1 | Neon | `design` (`4fd1829`) | Nothing tests that there is no client-side row cap (same gap as DA3). | Fixed (`d4f93bb`, `45a3d97`, `c6a8bcb`). |
| DN2 | Neon | `design` (`4fd1829`) | Test every kind of row error on line 2 after a valid line 1, with zero requests and `Line 2` named. | Fixed (`d4f93bb`, `c6a8bcb`): added `test_cli_publish_batch_rejects_every_row_error_on_line_2_after_valid_line_1` covering every row-error kind in `BAD_ROW_CASES`. |
| DN3 | Neon | `design` (`4fd1829`) | Spec must also state that a repeated-key error names the repeated key. | Fixed (`d4f93bb`, `c6a8bcb`, `7bbf8d0`). |
| DN4 | Neon | `design` (`4fd1829`) | `PublishBatchWireContract` must state that `payload` is canonical padded base64 keeping empty and non-UTF-8 bytes, matching `PublishWireContract`. | Fixed (`d4f93bb`). |
| DN5 | Neon | `design` (`4fd1829`) | Cross-route key test must vary each key in both the `pocket_key` and the `record_key` position. | Fixed (`d4f93bb`, `45a3d97`). |
| DN6 | Neon | `design` (`4fd1829`) | (a) Base64 is ASCII so the planned stdin subprocess test also passes on a text-mode read; send a non-ASCII key with `PYTHONIOENCODING=ascii` (not `LC_ALL=C`). (b) Add a UTF-8 BOM directly before a valid row on line 1 (must exit `2`, catching `utf-8-sig`). | Fixed (`d4f93bb`, `c6a8bcb`, `7bbf8d0`): console-script binary-stdin test pipes a non-ASCII key under `PYTHONIOENCODING=ascii`, and `BAD_ROW_CASES` includes a BOM directly before a valid row on line 1. |
| DN7 | Neon | `design` (`4fd1829`) | Spec must state that each line is decoded and parsed in order so the first bad line is reported (including invalid UTF-8), and stable client-authored detail text covers every UTF-8 and JSON error. | Fixed (`d4f93bb`, `c6a8bcb`, `7bbf8d0`). |
| DN8 | Neon | `design` (`4fd1829`) | `docs/terminology.md` uses `service` (not `server`) and `record` (not `item`). | Fixed (`d4f93bb`). |
| M1 | Manager | `implementation` | Percent-encoding the key `"café"` split its 3-letter ASCII prefix before `%C3%A9` and tripped the spell checker. | Fixed (`9aff4b3`): switched to plain `"é"`. |
| M2 | Manager | `implementation` | The deep-nesting test used 10,000 levels, but Python 3.15 accepts about 65,000 levels. | Fixed (`f64b68c`): raised `DEEP_NESTING_DEPTH` to 200,000 (alongside long-line and snapshot-word-wrap fixes). |
| — | Astra | `handback` (`f64b68c`) | Reviewed `f64b68c`: no findings. | Verified (`f64b68c`). |
| CR1 | Code review | `handback` (`f64b68c`) | Non-blocking stdin refusal covered only `"-"`. On macOS, `/dev/stdin` and `/dev/fd/0` share fd 0 and its flag, so `Path.read_bytes()` stopped at the first gap (`publish-batch --input /dev/stdin` sent 2 of 5 rows and exited `0`, or crashed with `AttributeError` and exit `1` when nothing had arrived yet; `publish --payload-file /dev/stdin` sent a cut payload). | Fixed (`296e038` spec, `f1e6bab` red tests, `2f219af` code) by maintainer ruling of 2026-12-16: both commands open `Path(payload_file).open("rb")` and check `os.get_blocking` in shared `_read_binary_stream`; `"-"` messages stay byte for byte unchanged; other paths name the path as given and state input is non-blocking; blocking named pipes are read whole; Windows stays unchecked. |
| HN1 | Neon | `handback` (`f64b68c`) | `memoryview` counts as a `Sequence`, so a released `memoryview` raised plain `ValueError` in `_snapshot_batch_records`. | Fixed (`296e038` spec, `f1e6bab` red tests, `2f219af` code): refuse `memoryview` together with `str`, `bytes`, and `bytearray` with `InvalidArgumentError`. |
| HN2 | Neon | `handback` (`f64b68c`) | Unreadable-input-file test in `tests/test_cli_batch_publish.py` checked only that the path appeared in the message, so dropping the reason still passed. | Fixed (`f1e6bab`): asserts `"Cannot read batch input from {raw_path!r}: "`, a non-empty reason, and `os.strerror` where OS-sourced. |
| HN3 | Neon | `handback` (`f64b68c`) | Both 1,001-row tests checked only the first and last row. | Fixed (`f1e6bab`): both compare every row in order (`decoded == {"records": expected_wire_records}`). |
| M3 | Manager | `merge` (`1166776`) | After merging ticket 06, its missing-`ack` wheel smoke test (`test_smoke_fails_when_help_lists_nack_without_ack`) needed `publish-batch` in its fake help line. | Fixed (`1166776`). |
| — | Astra | `handback round 2` (`2f219af`, scoped to `f64b68c..2f219af`) | No findings. | Verified (`2f219af`). |
| H2N1 | Neon | `handback round 2` (`2f219af`, scoped to `f64b68c..2f219af`) | Both named-pipe tests (`tests/test_cli_publish.py` and `tests/test_cli_batch_publish.py`) asserted `writer.returncode == 0` before `result.exit_code == EXIT_OK`, hiding a CLI failure behind the terminated writer's exit code. | Fixed (`1a8d52a`): assert `result.exit_code == EXIT_OK` before `writer.returncode == 0` in both tests. |
| H2N2 | Neon | `handback round 2` (`2f219af`, scoped to `f64b68c..2f219af`) | Both named-pipe tests did not use the writer `Popen` as a context manager, so pipes could leak on error paths. | Fixed (`1a8d52a`): use `subprocess.Popen` as a context manager and kill the writer on `BaseException` so leaving the block cannot hang. |
| — | Astra | `handback round 3` (`a2a339f`, scoped to the conflict resolution in `1166776`, the test fixes in `1a8d52a` and the hand-back text) | No findings. | Verified (`a2a339f`). |
| H3N1 | Neon | `handback round 3` (`a2a339f`, same scope) | "Wire facts relied on" credits `http-api.md` with facts it does not state: the 400 for an out-of-range rank, and "canonical" base64. The key rules that the tests rely on are not listed as risks. | Fixed (this commit): corrected those rows and added "Risks (not stated in `http-api.md`)". |
| H3N2 | Neon | `handback round 3` (`a2a339f`, same scope) | Done boxes 1 and 3 were ticked before the final gate and round 3 had run. | Fixed (this commit): `just check` passed at `a2a339f` and round 3 is complete, so both boxes now hold. |
| H3N3 | Neon | `handback round 3` (`a2a339f`, same scope) | "Spec divergence" leaves out four amendments: LF-only splitting, line-by-line decoding, the client's own error text, and the base64 sentence. | Fixed (this commit): added. |
| — | Astra | `handback round 4` (`e6a17aa`, scoped to the conflict resolution in `b428b6a` and the hand-back text that records it) | No findings. | Verified (`e6a17aa`). |
| H4N1 | Neon | `handback round 4` (`e6a17aa`, same scope) | Done boxes 1 and 3 cited `b428b6a` before the gate had run on the later ticket text and before round 4 had finished, and the note to run the gate again was gone. | Fixed (this commit): round 4 is complete, box 3 names it, and the note on the final gate run is back. |
| H4N2 | Neon | `handback round 4` (`e6a17aa`, same scope) | The evidence still said that `a2a339f` holds the last test changes, but `b428b6a` changed tests after it. | Fixed (this commit): limited the claim to the time before the pull request. |

### Fail-then-pass evidence

All probes below were run by the manager in a scratch clone on whole test files with `--inline-snapshot=disable`:

1. **Pact mixed batch (at `9aff4b3`):**
   - With the client returning `outcomes[::-1]`, `tests/test_batch_publish_pact.py` gives `2 failed, 4 passed` (`test_pact_batch_publish_mixed_outcomes_contract` on both backends).
   - With `outcomes[:-1]`, `tests/test_batch_publish_pact.py` gives `2 failed, 4 passed`, `"Right contains one more item: <BatchPublishOutcome.EQUAL_RANK: 'equal_rank'>"`.
   - Restored: `6 passed`.
2. **Other library mutations (at `9aff4b3`, `tests/test_batch_publish.py`):**
   - Extra request field: `62 failed`.
   - Percent-encoded `record_key`: `24 failed`.
   - Row cap of 1,000: `2 failed`.
   - Count taken from the caller's list: `2 failed`.
   - Arguments checked before client state: `18 failed`.
   - Restored: `243 passed`.
3. **CLI mutations (at `f64b68c`, `tests/test_cli_batch_publish.py`):**
   - Text-mode stdin: `7 failed`.
   - `utf-8-sig`: `4 failed`.
   - `bytes.splitlines`: `3 failed`.
   - Any whitespace counted as blank: `8 failed`.
   - Repeated keys kept: `2 failed`.
   - `RecursionError` not caught: `2 failed`.
   - Base URL checked after the read: `6 failed`.
   - `equal_rank` exits 0: `2 failed`.
   - Row cap: `1 failed`.
   - Restored: `117 passed`.
4. **CR1 — real console script on macOS, non-blocking pipe whose writer pauses:**
   - At `f64b68c`: `publish-batch --input /dev/stdin` and `--input /dev/fd/0` each sent 2 of 5 rows and exited `0`; with nothing written yet, `AttributeError` and exit `1`; `publish --payload-file /dev/stdin` sent `part1` of `part1part2` and exited `0`.
   - At `2f219af`: all of them exit `2` and send nothing, and a blocking stdin still sends 5 of 5 rows.
   - With the old `Path(...).read_bytes()` put back at `2f219af`: `4 failed, 425 passed`.
   - On Linux (container, Python 3.13), opening `/dev/stdin`, `/dev/fd/0`, or `/proc/self/fd/0` on a non-blocking pipe gives a blocking descriptor and the whole input, so the fault is on macOS only.
5. **Red-first commit history:**
   - At `45a3d97`, both library test files fail at collection (`cannot import name 'BatchPublishOutcome'`).
   - At `f1e6bab`, the two CLI test files fail at collection (`ImportError`, `_read_binary_stream`).
6. **Full gate (`just check`) and Python versions:**
   - `just check` exited `0` at `9e80256`, `9aff4b3` (1,666 tests), `f64b68c` (1,783 tests), `2f219af` (1,797 tests), and `1166776` (2,228 tests).
   - The new test files also pass on Python 3.11 and 3.14 at `9aff4b3`, `f64b68c`, and `2f219af`.
   - At `a2a339f`, which held the last test changes before the pull request, `just check` exited `0` (2,228 tests). Only this ticket changed between that and the pull request, which opened at `ed7307c`.
   - At `b428b6a`, after ticket 07 was merged in, `just check` exited `0` (2,576 tests). Only this ticket changed after that. The manager runs the gate again on the final text before pushing it.

### Wire facts relied on

Authoritative pin: `BiscuitBin/pachinko`, branch `quint-spec`, commit `2df967e4149c31a71b515d55093835d84905494e` (decision 0018 Section 1; T51 landed, overriding `.scratch/mvp-client/README.md`'s `6778e9b`). `POST /records` did not change between `6778e9b` and `2df967e4149c31a71b515d55093835d84905494e`; T48 already refuses out-of-range ranks on any row at the pin; T60 key rules and `InvalidRecordName` remain unlanded.

| Wire fact | Upstream `docs/reference/http-api.md` section at `2df967e4149c31a71b515d55093835d84905494e` |
| --- | --- |
| Method and path `POST /records`, JSON request body `{"records": [{"pocket_key", "record_key", "rank", "payload"}, ...]}`, keys unencoded in JSON body, signed 64-bit integer `rank` | "Routes" and "Batch publish" |
| `payload` is base64 in the standard alphabet, with padding. Refusing non-canonical base64 is decision 0018 Section 4's client rule, not a wire fact | Page introduction |
| Exact fields only: unknown fields on the body or any row are refused with `400 bad_request` (serde 0-based `records[n]` path on rows) and no row in the batch is applied (T54) | "Routes", "Batch publish", and "Errors" |
| HTTP `200 {"outcomes": [...]}` with one outcome per row in row order (`created`, `new_key`, `superseded`, `stale`, or `equal_rank`); per-row `equal_rank` is data (not 409); rows apply in order and independently as one command to the owner without undoing earlier rows or the batch | "Routes" and "Batch publish" |
| Five ordered whole-batch refusals before any row applies: (1) `413 body_too_large`, (2) `400 bad_request` (invalid JSON, unknown/missing/wrongly typed field, empty `records`; for an out-of-range rank, see Risks), (3) `413 too_many_rows`, (4) `400 bad_request` naming the first bad base64 row (`row N:`), (5) `413 payload_too_large` naming the first oversized row (`row N`); all rows checked for base64 before size; two row namings (`records[n]` 0-based vs `row N` 1-based) | "Batch publish" and "Errors" |
| Refusal body `{"error": "<code>", "message": "<text>"}` and fixed 11-row status map (`400 bad_request`, `409 equal_rank`, `409 lease_not_active`, `403 lease_not_yours`, `404 record_not_held`, `409 mark_conflict`, `413 too_many_rows`, `413 payload_too_large`, `413 body_too_large`, `503 not_ready`, `408 request_timeout`) | "Errors" |
| A batch answered `408 request_timeout` may still have been applied (a command already sent to the owner is not withdrawn); `503 not_ready` is returned once the owner stops; retrying after `408` or shutdown disconnect is safe, and `stale` / `equal_rank` on retry shows that rank or higher is stored rather than proving the first attempt landed | "Request timeout", "Shutdown", and "Errors" |

### Risks (not stated in `http-api.md`)

Only `http-api.md` owns the wire, so these facts are listed as risks, with their upstream source:

- **Out-of-range rank (`tickets/T48-bound-rank-to-signed-64-bit.md`, "Context", as quoted in this ticket; `docs/decisions/0025-caller-contract.md`, "Today's refusals"):** a rank outside the signed 64-bit range on any row is a `400 bad_request` for the whole batch. `http-api.md` says only that `rank` is read as a signed 64-bit number, and 0025 says the refusal was read from the code, with no test. The client refuses such a rank before sending, so it does not depend on this.
- **Keys the pinned service accepts (`tickets/T60-record-names-and-put-route.md`, "Context"):** `POST /records` accepts NUL bytes, `/` inside `record_key`, very long keys and empty keys. The client sends all of these except empty keys, which decision 0018 refuses. Tests pin this for NUL, CR, LF, `/`, `.`, `..` and 1,025-byte keys.
- **Unlanded T60 (`tickets/T60-record-names-and-put-route.md`, "The ruling this ticket lands"):** once T60 lands, keys that break its rules answer `400 bad_request` for a bad row, checked across all rows before any row applies, and `equal_rank` stays a per-row outcome. Its place among the other checks is still open. A re-pin ticket absorbs it.

### Refusals tested through `respx2` instead of Pact

1. **`413 body_too_large` (`BodyTooLargeError`):** Provoking it against the service requires a request body larger than the 16 MiB default, which would bloat every generated pact file (same as ticket 04).
2. **`400 bad_request` (`BadRequestError`):** The real client validates inputs, emits exact 4-key row objects, and encodes canonical base64, so it never sends a malformed body.
3. **`408 request_timeout` (`RequestTimeoutError`):** Depends on owner-queue timing that no provider state fixes deterministically.
4. **`503 not_ready` (`NotReadyError`):** Depends on startup/shutdown lifecycle (already covered in Pact on `GET /readyz`).

### Checkboxes read through decision 0018

- **Library checkboxes 2 and 3:** Empty `records`, non-`Sequence` / `str`/`bytes`/`bytearray`/`memoryview` `records`, non-`PublishRecord` elements, empty or non-strict-UTF-8 keys, out-of-range or `bool`/non-`int` ranks, and non-`bytes` payloads are refused on the client (`InvalidArgumentError`) before sending. Keys that only unlanded T60 forbids are sent unencoded at pin `2df967e4149c31a71b515d55093835d84905494e`.
- **Library checkbox 4:** Refusal `message` text is never parsed; both 0-based `records[n]` and 1-based `row N` messages pass through verbatim on `RefusalError.message` and CLI stderr JSON `"message"`.
- **CLI checkboxes 1 and 2:** `publish-batch` takes `--input PATH` (default `"-"` for binary stdin), reads LF-split JSON Lines with `decode_payload`, buffers all rows in memory with no client row cap, prints `{"outcomes": [...]}` on stdout, and exits `0` (`_DataOutcome.OK`) or `6` (`_DataOutcome.BATCH_EQUAL_RANK`) when any row is `equal_rank`.
- **CLI checkbox 3:** `BatchPublishOutcome`, `BatchPublishResult`, and `PublishRecord` are added to `pachinko_client.__all__`, `tests/test_api.py`, and `scripts/wheel_smoke.py` (40 -> 43 names after tickets 06 and 07). Only `BatchPublishOutcome`, `PublishRecord`, and `decode_payload` are added to `tach.toml` `expose`, `docs/boundaries.md`, and `tests/test_boundaries.py` (22 -> 25 names; `BatchPublishResult` stays out). No new module is added, so `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` stay unchanged.
- **Done checkbox 3:** `main` was merged (`9e80256`, `1166776`, `b428b6a`), not rebased; see Process notes.

### Spec divergence

All amendments below were committed in [`docs/specs/publish.allium`](../../../docs/specs/publish.allium) before the code that implements them (`db207b5`, `d4f93bb`, `296e038`). Accepted decision 0018 is not edited:

- **(P1) Repeated key in one NDJSON row (`@guarantee PublishBatchCliCommand`, `db207b5`, `d4f93bb`):** Decision 0018 is silent; both Astra and Neon confirmed in `design` review that this does not contradict 0018. Duplicate keys in a JSON object on a row are refused via `object_pairs_hook` with `invalid_argument` JSON (naming the 1-based line and duplicate key), zero requests, and exit `2`.
- **(P2) Definition of "blank line" (`@guarantee PublishBatchCliCommand`, `db207b5`, `d4f93bb`):** Decision 0018 is silent; both Astra and Neon confirmed in `design` review that this does not contradict 0018. A blank line contains only RFC 8259 JSON whitespace (space `U+0020`, tab `U+0009`, CR `U+000D`, including an empty line); other whitespace (`\v`, `\f`, `\u00a0`, `\u2028`, UTF-8 BOM `\ufeff`) is not blank and fails JSON parsing on its 1-based line.
- **(P3) Non-`Sequence` `records` plus `str`/`bytes`/`bytearray`/`memoryview` (`@guarantee PublishBatchWireContract`, `db207b5`, `d4f93bb`, `296e038`):** Decision 0018 is silent; both Astra and Neon confirmed in `design` review that this does not contradict 0018. Non-`Sequence` values (such as generators, `set`, `dict`, or `None`) and `str`/`bytes`/`bytearray`/`memoryview` (extended with `memoryview` for HN1 in `296e038`) raise `InvalidArgumentError` before sending without consuming generators or leaking `TypeError`/`ValueError`.
- **LF-only line splitting (`@guarantee PublishBatchCliCommand`, `db207b5`, `d4f93bb`):** Decision 0018 says one JSON object per non-blank line and does not define a line ending. Input is split on LF only, so `U+2028` inside a string and a bare CR between JSON tokens do not cut a row, a CRLF ending is accepted, and two objects separated only by a bare CR are refused (DA2).
- **Lines decoded and parsed in order (`@guarantee PublishBatchCliCommand`, `d4f93bb`):** the first bad line is the one reported, including for invalid UTF-8 (DN7).
- **The client's own error text (`@guarantee PublishBatchCliCommand`, `db207b5`, `d4f93bb`):** every UTF-8 and JSON error, including `NaN`, `Infinity`, over-long integers and over-deep nesting, has fixed text instead of Python's, which differs between versions (DN7).
- **Payload encoding stated (`@guarantee PublishBatchWireContract`, `d4f93bb`):** the batch contract now says, as the single one does, that `payload` is canonical padded base64 and that empty and non-UTF-8 bytes are kept (DN4). This repeats decision 0018 Section 4 and changes nothing.
- **Ticket 04 CLI rulings carried over to `publish-batch` (`@guarantee PublishBatchCliCommand`, `db207b5`, `d4f93bb`):** Base URL is checked before reading `--input`/stdin; closed or unreadable stdin (`-`) and NUL-byte `PATH` emit `invalid_argument` JSON naming the path and reason (exit `2`, zero requests); non-blocking stdin is refused before reading (not checked on Windows).
- **Whole-upload write timeout note (`@guarantee PublishBatchWireContract`, `db207b5`, `d4f93bb`):** Same documentation-only note as ticket 04's CR2 ruling (2026-12-15), noting batch bodies are the largest requests sent, with no change to `_request` or timeout defaults.
- **Correction on `408 request_timeout` (`@guarantee PublishBatchWireContract`, `DA1`, `d4f93bb`):** Limited the "before any row takes effect" statement strictly to the five ordered checks and stated separately that a batch answered `408` may still have been applied (`http-api.md`, "Request timeout").
- **CR1 — non-blocking descriptor check on opened paths (`@guarantee PublishCliCommand` and `@guarantee PublishBatchCliCommand`, `296e038`, `2f219af`):** By maintainer ruling of 2026-12-16, both `publish` and `publish-batch` open `Path(payload_file).open("rb")` and check `os.get_blocking` in shared `_read_binary_stream` (leaving `"-"` messages byte for byte unchanged, naming other paths as given, reading blocking named pipes whole, and leaving Windows unchecked). `publish` therefore no longer uses the `Path(path).read_bytes()` call that decision 0018 Section 9 names; decision 0018 is not edited.

### Known limits

- **Whole-upload write timeout (ticket 04):** Because `httpx2` sends a JSON request body as one write — and batch bodies are the largest requests the client sends — `ClientTimeout.write` (default 10 s) bounds the whole upload rather than an idle stall. Workaround: pass a larger `ClientTimeout(write=...)` in the library or pass the root `--timeout` option before the command (`pachinko-client --timeout 60 publish-batch ...`; values below 35 s also lower the 35 s read timeout sitting above the service's default 30 s request timeout).
- **Non-blocking streams on Windows:** Neither `publish` nor `publish-batch` checks `os.get_blocking` on Windows, so a non-blocking stream is not refused there (CI runs on Linux and macOS only).

### Process notes

- **Merges from `main`:** `main` was merged, not rebased, at `9e80256` (ticket 05, pull and lease), `1166776` (ticket 06, ack and nack) and `b428b6a` (ticket 07, renew and release), because a live remote builder rules out a force-push.
- **Authorization:** The maintainer authorized pushing this branch and opening its pull request on 2026-12-11.
- **Reviews:** `design` at `4fd1829` (Astra and Neon); `handback` at `f64b68c` (Astra, Neon, and `code-review` skill); `handback round 2` at `2f219af`, scoped to `f64b68c..2f219af` (Astra and Neon); `handback round 3` at `a2a339f`, scoped to the conflict resolution in `1166776`, the fixes in `1a8d52a` and the hand-back text (Astra and Neon). `handback round 4` at `e6a17aa`, scoped to the conflict resolution in `b428b6a` and the hand-back text that records it (Astra and Neon). Rounds 3 and 4 led to changes in this ticket only, so no further round followed. Neon ran in the no-shell form from the start and delivered every time.
- **Builder:** Remote Antigravity agent, model `gemini-4-neon-high`, in one session with no relaunch.
- **Commits by the manager:** The manager made `9aff4b3`, `f64b68c`, and the three merge commits (`9e80256`, `1166776`, `b428b6a`) while the builder was idle.
- **For ticket 04:** CR1 (`296e038`, `f1e6bab`, `2f219af`, `1a8d52a`) also changes `publish` (`src/pachinko_client/cli.py`, `docs/specs/publish.allium`, and `tests/test_cli_publish.py`).
