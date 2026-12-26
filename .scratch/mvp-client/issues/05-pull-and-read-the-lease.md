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

**Status:** done

## Library

- [x] The pull method returns the batch type or the no-pocket type that 0018 names. A batch carries its lease id as 0018 says: opaque, or shape-checked.
- [x] The lease-read method returns the lease type with its lease id, held as the batch's is, and each record's mark, or none on 204. A 200 with an empty body, and a 204 with a body, are handled as 0018 says.
- [x] Records decode their payload from base64 to bytes, and rank as a signed 64-bit integer. An unknown `outcome` or `mark` value is handled as 0018 says.
- [x] The consumer id is percent-encoded with ticket 03's shared path-segment encoder, with a test on the exact path. A consumer id that makes the URL too long for `httpx2` is handled as 0018 says, with a test.
- [x] A negative `limit` is handled as 0018 decided. `limit: 0` is always sent, never refused on the client, because recovery may depend on it. The test or the docstring names T46's `nothing_claimed` for `limit` below 1 with no lease.
- [x] The pull request body is exactly `{"limit": <int>}`, with a test that asserts the decoded body, so that no extra field, which the pin refuses, is ever sent.
- [x] The lost-batch recovery is documented in the pull method's docstring (ticket 10 carries it into the user docs), as 0018 decided, with a test for each path:
  - the lease read returning the `lease_id` and the held records after a pull was lost;
  - the `limit: 0` call returning a batch with no records and a lease id.

## Contract and client tests

- [x] Pact interactions through the real client:
  - a batch with records;
  - an empty batch (`limit: 0`) under a lease;
  - `limit: 0` with no lease, answering `no_pocket` when nothing is queued;
  - `no_pocket`;
  - a lease read with records under each mark;
  - a lease read answering 204.
- [x] respx2 tests cover:
  - a lease read missing `lease_id`, an unknown `mark`, a 200 with an empty body and a 204 with a body, each handled as 0018 says;
  - an unknown outcome;
  - a batch whose lease id has the wrong shape (or a test that the id is passed through opaquely, as 0018 decided);
  - a 408 on pull, not retried, with the lost-batch error or outcome 0018 names;
  - transport errors.

## CLI

- [x] The pull and lease commands print JSON as 0018 says. Payloads are printed as 0018 decided. The exit codes for a batch, no pocket, no lease and each refusal class follow 0018, with a test for each.
- [x] The interface controls are updated in the same change, and each stays an exact list:
  - `__all__`, and the exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`;
  - for each new name the CLI imports, `tach.toml` `expose`, its stated-exactly block (ticket 03), and the exact-imports assertion in `tests/test_boundaries.py`. A name only library callers use stays out of `expose`.
  - every new module in `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`.

## Done

- [x] `just check` passes
- [x] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [x] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Re-run `just check`, then run the `handback` review, and fix or rebut each finding.
- [x] Fail-then-pass evidence in the hand-back:
  - the lease-read Pact interaction failing when the client drops or ignores `lease_id`, so that the lease type does not carry it, then passing;
  - the 204 test failing when the client tries to decode a body, then passing.
- [x] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections. It also names every item in the README's "Ruled, not landed" table that this ticket will have to absorb at the next re-pin.

## Test plan

### Spec confirmation and amendment

Checked [`docs/specs/lease.allium`](../../../docs/specs/lease.allium) by eye against [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) (sections 1, 2, 3, 4, 5, 6, 7, 8, 9, and 10), [decision 0019](../../../docs/decisions/0019-client-spec-layout-and-wire-imports.md), [docs/terminology.md](../../../docs/terminology.md), [`docs/specs/wire.allium`](../../../docs/specs/wire.allium), [`docs/specs/client.allium`](../../../docs/specs/client.allium), and maintainer ruling R1 of 2026-12-12 (ticket 03 hand-back, "Maintainer rulings"):

- **Upstream pin:** `lease.allium` references pin `2df967e4149c31a71b515d55093835d84905494e` (`2df967e`, T51 landed; T46 and T60 unlanded), matching decision 0018 Section 1. No ticket 05 checkbox is overridden by the `6778e9b` to `2df967e` wire diff (decision 0018 Section 1).
- **By-eye check of field names, enum values, invariants, surfaces, rules, and black-box functions (which `alliumpy 3.6.1.post1` does not check):**
  - `enum Mark`: `unsettled | acked | nacked` matches decision 0018 Section 5 (`Mark.UNSETTLED`, `Mark.ACKED`, `Mark.NACKED`) and `docs/terminology.md`.
  - Value types `PulledRecord` (`record_key`, `rank`, `payload: wire/PayloadBytes`), `HeldRecord` (`record_key`, `rank`, `payload: wire/PayloadBytes`, `mark: Mark`), and `NoPocket {}` match decision 0018 Section 5.
  - Entities `Batch` (`lease_id: wire/LeaseId`, `pocket_key`, `expires_at`, `records: List<PulledRecord>`), `PullResult` (`result_kind: has_batch | has_no_pocket`, `batch?`, `no_pocket?`), `Lease` (`lease_id: wire/LeaseId`, `pocket_key`, `expires_at`, `records: List<HeldRecord>`), `PullCall`, and `LeaseReadCall` match decision 0018 Section 5, `wire/config.min_rank`, and `wire/config.max_rank`.
  - `LeaseLibrarySurface` (`exposes: session.base_url`, `provides` guards `session.state = open and (session.owns_http_client or not session.supplied_client_closed)` on `CallPull`, `RejectInvalidPullInput`, `CallGetLease`, and `RejectInvalidGetLeaseInput`) matches `client/PachinkoClient` fields and requires lifecycle checks before argument validation.
  - `PullWireSurface`, `LeaseReadWireSurface`, `LeaseCliSurface`, and all 16 rules (`CallPull`, `RejectInvalidPullInput`, `DeliverPullBatch`, `DeliverPullNoPocket`, `DeliverPullRefusal`, `FailPullCall`, `CallGetLease`, `RejectInvalidGetLeaseInput`, `DeliverLeasePresent`, `DeliverNoLease`, `DeliverLeaseReadRefusal`, `FailLeaseReadCall`, `RunCliPullBatch`, `RunCliPullNoPocket`, `RunCliLeasePresent`, `RunCliLeaseNone`) reference only valid fields and enum literals on `wire/RefusalError`, `wire/ExceptionCause`, `wire/PachinkoError`, `client/CliRootOptions`, and `client/CliRouteInvocation` (`pull` / `succeeded` exit `0`, `pull` / `no_pocket_data` exit `4`, `lease` / `succeeded` exit `0`, `lease` / `no_lease_data` exit `5`). `FailPullCall` already includes `ClientClosedError`. No free-standing black-box functions appear in `lease.allium`.
- **Amendments landed first (`d97c493`, `4bafc9d`):**
  - `d97c493`: `PullRecoverFirstRule` in `docs/specs/lease.allium` previously named `PullTimeoutError`, `TransportError` / `TransportTimeoutError`, and `ProtocolError`, omitting `ClientClosedError`. Amended `PullRecoverFirstRule` in its own commit to also name `ClientClosedError` (when an owned or caller-supplied HTTP client is closed while `pull` is in flight, per maintainer ruling R1 of 2026-12-12) and to state that callers must call `get_lease(consumer_id)` with a working client before pulling again.
  - `4bafc9d`: Amended `PullWireContract` in its own commit per the maintainer ruling of 2026-12-15 to state that integer `limit` values Python cannot serialize to JSON (exceeding the int-to-str digit limit) raise `InvalidArgumentError` before sending, chained from the `ValueError`, while no numeric upper cap is applied (`2**100` is still sent).
- **Out-of-scope spec files:** `docs/specs/helper.allium` is left untouched (ticket 09 owns it). Accepted decision records `0018` and `0019` are not edited.
- **`just spec-gate`:** passed at `0ce7c3f` and `db0175b` (`8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`, run by the manager).

### Maintainer ruling (2026-12-15)

- **Over-long integer `limit` serialization:** `pull` raises `InvalidArgumentError` before sending anything when `limit` is an `int` Python cannot serialize to JSON (over the int-to-str digit limit), chained from the `ValueError`. No numeric upper cap is added: values such as `2**100` are still sent as is. Decision 0018 is not edited; `docs/specs/lease.allium` (`PullWireContract`) was amended first in `4bafc9d`.

### Inventory of existing exact-surface assertions and shared files that must move

Sibling ticket 04 is being built concurrently and edits the same shared lists; every edit below stays minimal and preserves existing sort order (`RUF022` / isort order in `__all__` and `EXPECTED_PUBLIC_ALL`, exact alphabetical-with-dunder order in `tach.toml` / `EXPECTED_CLI_EXPORTS`, and ascending exit-code order in `UNIFIED_EXIT_CODE_CASES`).

| File and exact lines | Existing assertion or control | How it moves in Phase 2 | Exact failure condition preserved |
| --- | --- | --- | --- |
| `src/pachinko_client/__init__.py:39-68`, `tests/test_api.py:64-99` (`EXPECTED_PUBLIC_ALL`), `scripts/wheel_smoke.py:28-57` (`EXPECTED_PUBLIC_ALL`) | Exact 28-name `list[str]` `__all__` assertion (`test_public_api_exports_expected_surface` and wheel API smoke probe) | Add the 7 new public names from decision 0018 Section 7 (`Batch`, `HeldRecord`, `Lease`, `Mark`, `NoPocket`, `PulledRecord`, `PullResult`) in existing sort order (28 -> 35 names total) | Fails on any extra, missing, or reordered symbol in `pachinko_client.__all__` or non-`list` `__all__` |
| `tach.toml:33-54`, `docs/boundaries.md:44-65`, `tests/test_boundaries.py:37-58, 258-263, 438-444` (`EXPECTED_CLI_EXPORTS`), `src/pachinko_client/cli.py:14-35` | Exact 20-name `[[interfaces]] expose` list, verbatim byte-for-byte `tach.toml` / `docs/boundaries.md` check, and exact `cli.py` `from pachinko_client import ...` order check | Add ONLY `"NoPocket"` (between `"MarkConflictError"` and `"NotReadyError"`) and `"encode_payload"` (after `"__version__"`) in existing sort order (20 -> 22 names total). `Batch`, `HeldRecord`, `Lease`, `Mark`, `PulledRecord`, and `PullResult` stay out of `expose` and are never imported in `cli.py` | Fails if `tach.toml` and `docs/boundaries.md` differ by one byte, if `cli.py` imports any unexposed/unlisted symbol or submodule, or if clearing/weakening `expose` goes undetected |
| `scripts/wheel_smoke.py:58-74, 100-112` (`REQUIRED_SDIST_FILES`, `REQUIRED_PACKAGE_FILES`) | Exact frozensets matching `src/pachinko_client/` (verified by `tests/test_wheel_smoke.py:471-488`) | **Unchanged** — all new public dataclasses and `Mark` live in `src/pachinko_client/_types.py`, so no new module is added | Fails if any new module were added without updating both lists, or if an existing module is missing from sdist/wheel |
| `scripts/wheel_smoke.py:575-582` (`required_help_tokens`) | Checks `("--version", "--base-url", "--timeout", "--trust-env", "healthz", "readyz")` in installed `--help` | Add `"pull"` and `"lease"` to `required_help_tokens` | Fails clean-venv wheel CLI smoke if `pull` or `lease` disappears from installed `--help` |
| `tests/test_wheel_smoke.py:594, 659` (`help_line` in stub wheels) | Both stub wheels emit `"--version --base-url --timeout --trust-env healthz readyz"` for `--help` | Append `pull lease` to `help_line` in both stub wheels so the wheel smoke probe tests continue isolating proxy-stripping and probe exit/stdout failures | Preserves exact failure controls for hostile proxy env stripping and bad `healthz` probe exit/stdout |
| `tests/test_cli.py:58-67, 78` (`test_help_lists_version_option_and_command`, `test_no_arguments_prints_help_and_exits_2`) | Asserts shared root options plus `"healthz"`, `"readyz"` in `--help` and bare no-args output | Add `"pull"` and `"lease"` to both token checks | Fails if `pull` or `lease` is missing from `--help` or bare no-argument usage text |
| `tests/test_cli_probes.py:459-619` (`UNIFIED_EXIT_CODE_CASES`) | Covers all 18 current keys of `ERROR_EXIT_CODES` plus 2 internal-error fallbacks; line 639 asserts `set(ERROR_EXIT_CODES.keys()) == {case.key for case in table_cases}` | **Add rows only** (do not modify or remove any existing row): add `_DataOutcome.NO_POCKET` (exit `4`, stdout `{"outcome": "no_pocket"}`) and `_DataOutcome.NO_LEASE` (exit `5`, stdout `{"lease": None}`) right after `_DataOutcome.NOT_READY` (exit `3`), with dedicated `respx2` trigger helpers | Fails if any `ERROR_EXIT_CODES` row is untested or emits the wrong exit code, stream, or full JSON |
| `README.md:7`, `AGENTS.md:3` | Status sentences naming only `healthz` and `readyz` as implemented routes | Minimal wording update adding `pull` and `lease` to the implemented routes and removing them from the remaining routes list | Keeps user and agent docs accurate without introducing merge conflicts |

Confirmed no changes needed in `scripts/check_boundaries.py`, `tests/conftest.py` (leave the both-backends audit untouched), `tests/test_pact.py` (new Pact interactions go in a new file `tests/test_pact_lease.py`), `tests/test_respx2.py`, `tests/test_specs.py`, `tests/test_structured_concurrency.py`, `tests/test_coverage.py`, or `tests/test_policy_checks.py`.

### Modules touched in Phase 2

No new module is created under `src/pachinko_client/`. Acyclic internal import DAG stays strictly:

`_errors` <- `_codecs` <- `_types`, `_refusals` <- `_client` <- `__init__` <- `cli` <- `__main__`

1. **`src/pachinko_client/_types.py`** (imports `_errors.InvalidArgumentError` and `_codecs.LeaseId` — `_codecs` imports only `_errors`, so zero circularity):
   - `Mark(StrEnum)`: `UNSETTLED = "unsettled"`, `ACKED = "acked"`, `NACKED = "nacked"`.
   - `@dataclass(frozen=True, slots=True)` `PulledRecord(record_key: str, rank: int, payload: bytes)`.
   - `@dataclass(frozen=True, slots=True)` `Batch(lease_id: LeaseId, pocket_key: str, expires_at: int, records: tuple[PulledRecord, ...])` (docstring notes `expires_at` is on the service's anchored monotonic clock and not comparable with local wall time).
   - `@dataclass(frozen=True, slots=True)` `NoPocket()` (no fields).
   - `PullResult: TypeAlias = Batch | NoPocket`.
   - `@dataclass(frozen=True, slots=True)` `HeldRecord(record_key: str, rank: int, payload: bytes, mark: Mark)`.
   - `@dataclass(frozen=True, slots=True)` `Lease(lease_id: LeaseId, pocket_key: str, expires_at: int, records: tuple[HeldRecord, ...])` (docstring notes `expires_at` clock semantics).
2. **`src/pachinko_client/_client.py`** (reuses ticket 03 seams without forking: `parse_json_object`, `JsonObjectReader` methods `require_str`, `require_enum`, `require_lease_id`, `require_non_negative_int`, `require_object_list`, `require_rank`, `require_payload`, `encode_path_segment`, `validate_identifier`, `_active_http_client`, `_request`, `_decode_refusal`, `_response_body_excerpt`):
   - `_validate_pull_limit(limit: int) -> int`: rejects `bool`, non-`int`, and `limit < 0` with `InvalidArgumentError`; checks JSON serializability with **`json.dumps({"limit": raw})` only (never `str()`)** so `int` `Enum` members and `int` subclasses overriding `__str__` cannot slip past while still failing JSON encoding, wrapping `ValueError` in `InvalidArgumentError` chained `from exc` before sending; allows `0` and any JSON-serializable positive integer with no numeric upper cap (`2**100` is still sent).
   - `_decode_pulled_record`, `_decode_pull_response`, `_decode_held_record`, `_decode_lease_response`: pure fail-closed decoders built on `parse_json_object` and `JsonObjectReader`.
   - `async def pull(self, consumer_id: str, limit: int) -> PullResult:` (no default for `limit`):
     1. Calls `self._active_http_client()` **first** so unentered/closed/closed-supplied clients raise `ClientClosedError` even with bad arguments (`docs/specs/lease.allium` `RejectInvalidPullInput` guard).
     2. Validates `consumer_id` via `validate_identifier(consumer_id, field="consumer_id", allow_empty=False)` and encodes with `encode_path_segment(consumer_id)`; validates `limit` via `_validate_pull_limit(limit)`.
     3. Sends `POST /consumers/{encoded}/pull` with `json_body={"limit": validated_limit}` via `self._request(...)`.
     4. On `200`: parses JSON object via `parse_json_object`; dispatches `"outcome"`: `"batch"` -> `Batch(...)`, `"no_pocket"` -> `NoPocket()`, any other value (including `"nothing_claimed"`) or missing/malformed field -> `ProtocolError`.
     5. On any non-`200`: `raise self._decode_refusal(response, pull_consumer_id=consumer_id)` passing the **raw, unencoded** `consumer_id`.
     6. Docstring documents: recover-first for `PullTimeoutError`, `TransportError` / `TransportTimeoutError`, `ProtocolError`, and `ClientClosedError`; call `get_lease(consumer_id)` with a working client before pulling again; `get_lease` returns the held records (and `lease_id`) but does **not** extend the lease (so renew or settle before it lapses); `limit=0` is the secondary path, extends an active lease (returning `lease_id`) but returns **no** held records, and before T46 claims a queued pocket if none is held (once T46 lands it will answer `nothing_claimed`); two callers with one `consumer_id` share one lease; `expires_at` is on the service clock and not comparable with local time.
   - `async def get_lease(self, consumer_id: str) -> Lease | None:`:
     1. Calls `self._active_http_client()` **first** so unentered/closed/closed-supplied clients raise `ClientClosedError` even with bad `consumer_id` (`RejectInvalidGetLeaseInput` guard).
     2. Validates `consumer_id` via `validate_identifier(consumer_id, field="consumer_id", allow_empty=False)` and encodes with `encode_path_segment(consumer_id)`.
     3. Sends `GET /consumers/{encoded}/lease` via `self._request(...)` (no request body).
     4. On `204`: if `response.content` is non-empty, raises `ProtocolError(status_code=204, body_excerpt=...)`; otherwise returns `None`.
     5. On `200`: parses via `parse_json_object` (empty body fails closed with `ProtocolError(status_code=200)`) and extracts `lease_id` (`require_lease_id`), `pocket_key` (`require_str`, allowing `""`), `expires_at` (`require_non_negative_int`), and `records` (`require_object_list` -> `HeldRecord` with `require_str("record_key")`, `require_rank("rank")`, `require_payload("payload")`, `require_enum("mark", Mark)`).
     6. On any other status: `raise self._decode_refusal(response)` (**never** passing `pull_consumer_id`, so `408` is `RequestTimeoutError`, never `PullTimeoutError`).
     7. Docstring states that `get_lease` does not extend the lease or mutate state and notes `expires_at` service-clock semantics.
3. **`src/pachinko_client/__init__.py`**: imports and re-exports the 7 new public names in `__all__` in existing sort order.
4. **`src/pachinko_client/cli.py`**:
   - Imports `NoPocket` and `encode_payload` from `pachinko_client` in exact `EXPECTED_CLI_EXPORTS` order (never importing `Batch`, `Lease`, or `Mark`).
   - Adds `_DataOutcome.NO_POCKET = "no_pocket"` and `_DataOutcome.NO_LEASE = "no_lease"`, and registers `_DataOutcome.NO_POCKET: 4` and `_DataOutcome.NO_LEASE: 5` in `ERROR_EXIT_CODES` (zero literal exit codes in branches).
   - Adds `@app.command("pull")` (`ctx`, `consumer_id`, `--limit INT = 1`; 3 params: 2 pos / 1 kw-only): dispatches via `isinstance(result, NoPocket)` so mypy narrows the `else` branch to `Batch`; emits exact 0018 Section 9 stdout JSON with `encode_payload(rec.payload)`.
   - Adds `@app.command("lease")` (`ctx`, `consumer_id`; 2 params: 2 pos / 0 kw-only): dispatches via `if lease is None:` so mypy narrows the `else` branch to `Lease`; emits exact 0018 Section 9 stdout JSON with `encode_payload(rec.payload)` and `rec.mark.value`.
5. **Boundaries, packaging smoke, and docs:** `tach.toml`, `docs/boundaries.md`, `scripts/wheel_smoke.py`, `README.md`, `AGENTS.md`.

### New test files and cases mapped to ticket checkboxes

All HTTP test doubles use **Pact and `respx2` only** (no monkeypatched `httpx2`, no custom transports, no raw TCP listeners). Every async test runs on both `asyncio` and `trio` via the shared `anyio_backend` fixture (no local `anyio_backend` parametrization, no `@pytest.mark.parametrize` with empty argument names, `tests/conftest.py` untouched). Every batch/lease assertion checks **whole-object equality** on the returned `Batch` or `Lease` so dropping `lease_id` fails the test. New ids and prose obey `docs/terminology.md` ("consumer", never "worker").

1. **`tests/test_pull.py`** (Library checkboxes 1, 3, 4, 5, 6, 7; Contract/client checkbox 2):
   - **Batch & `NoPocket` return shapes (Library 1, 3, 6):**
     - `200` batch with multiple records (binary non-UTF-8 payload, empty `b""` payload, signed 64-bit boundary ranks `-(2**63)`, `0`, `2**63 - 1`, empty `pocket_key` / `record_key` accepted on decode, extra unknown top-level and record fields ignored, UUIDv7 and non-v7 UUIDv4 `lease_id` accepted) -> asserts whole-object `==` on returned `Batch(...)`, `POST` method, and exact decoded request body `{"limit": n}` (`decoded == {"limit": n}` AND `type(decoded["limit"]) is int`, since `True == 1` and `1.0 == 1` in Python).
     - `200 {"outcome": "no_pocket"}` (and with extra unknown key) -> asserts `result == NoPocket()`.
   - **Lifecycle-before-validation check (Library 1, 5):**
     - Unentered `NEW` client, exited `CLOSED` client, and closed caller-supplied `httpx2.AsyncClient` calling `pull("", -1)` and `pull("\ud800", True)` raise `ClientClosedError` (never `InvalidArgumentError`) with 0 requests sent.
   - **Input validation & `limit` semantics (Library 4, 5, 6):**
     - Empty `""`, lone surrogate `"\ud800"`, non-`str` `consumer_id` -> `InvalidArgumentError`, 0 requests.
     - Negative `limit` (`-1`, `-100`), `bool` (`True`, `False`), non-`int` (`1.0`, `"1"`, `None`) -> `InvalidArgumentError`, 0 requests.
     - Unserializable huge integer `limit`: plain `10**5000`, an `int` `Enum` member with value `10**5000`, and an `int` subclass whose `__str__` returns `"1"` with value `10**5000` -> each raises `InvalidArgumentError` chained from `ValueError` (`isinstance(exc.__cause__, ValueError)`) with zero calls (`respx2_router.calls.call_count == 0`).
     - `limit=0` always sent with exact body `{"limit": 0}` (`type(decoded["limit"]) is int`) (both empty `Batch` with `lease_id` and `NoPocket()`).
     - Large `limit` values (`10_000` above default `--max-pull-batch`, and `2**100` proving no numeric upper cap) sent unclamped as `{"limit": 10000}` and `{"limit": 2**100}` (`type(decoded["limit"]) is int`).
   - **Path-segment encoding & URL length (Library 4):**
     - Table-driven exact `request.url.raw_path` assertions (owned and caller-supplied client, with and without base-URL path prefix) for `consumer_id` containing `"/"` (`%2F`), `"%"` (`%25`), `" "` (`%20`), non-ASCII UTF-8 (e.g. `"café/日本語"`), `"."` (`%2E`), `".."` (`%2E%2E`), and `?`/`#`/`+`.
     - Overlong `consumer_id` on **both owned and caller-supplied clients**: ASCII `"a" * 70_000` and non-ASCII `"é" * 12_000` (exceeds limit only after percent-encoding to 72,000 ASCII chars) raise `InvalidArgumentError` (chained from `httpx2.InvalidURL`) with 0 calls (`respx2_router.calls.call_count == 0`). Does not assert the exact 65,536/65,537 boundary through `respx2` (because `respx2` re-parses the full URL earlier).
     - Separate short-id `414 URI Too Long` response raises `ProtocolError(status_code=414)`.
   - **Fail-closed protocol validation (Library 1, 3; Contract/client 2):**
     - Unknown `"outcome"` including `"nothing_claimed"` (unlanded T46), `"batch_v2"`, `""`, missing `"outcome"`, non-`str` `"outcome"` -> `ProtocolError(status_code=200)`.
     - HTTP `204` on `pull` -> `ProtocolError(status_code=204)`.
     - HTTP `200` with a hostile `Content-Type` charset (e.g. `application/json; charset=latin-1`, `charset=utf-16`, `charset=hex`) carrying valid UTF-8 JSON bytes containing non-ASCII text still decodes strictly as UTF-8.
     - Malformed or missing `lease_id` on batch (missing, empty, uppercase, unhyphenated, non-hex, trailing newline, non-`str`) -> `ProtocolError`.
     - Invalid record fields: bad base64 payload (non-canonical padding, whitespace, URL-safe, non-ASCII, non-`str`), bad rank (`bool`, float, str, `< -2**63`, `> 2**63 - 1`), negative or `bool` `expires_at`, missing required fields, non-list `records`, non-object element, empty/non-JSON/non-UTF-8/non-object 200 body, non-standard JSON constants (`NaN`, `Infinity`, `-Infinity`) -> `ProtocolError`.
   - **Refusals, transport errors, and no-retry (Contract/client 2):**
     - `408 request_timeout` raises `PullTimeoutError` carrying raw unencoded `consumer_id` (tested with `"consumer/1 %"`), `call_count == 1`.
     - `400 bad_request`, `413 body_too_large`, `503 not_ready`, and representative other 11-row refusals map to their typed `RefusalError` subclasses, `call_count == 1`.
     - Transport errors (`httpx2.ConnectError` -> `TransportError`, `httpx2.ReadError` -> `TransportError`, `httpx2.ReadTimeout` -> `TransportTimeoutError`), `call_count == 1`.
   - **Lost-batch recovery paths (Library 7):**
     - After each of the 6 ambiguous pull failures — (1) `408 request_timeout` (`PullTimeoutError`), (2) `httpx2.ReadTimeout` (`TransportTimeoutError`), (3) non-timeout disconnect `httpx2.ReadError` (`TransportError`), (4) proxy `502 Bad Gateway` (`ProtocolError`), (5) malformed `200` batch body (`ProtocolError`), and (6) in-flight client close on both owned and caller-supplied clients (`ClientClosedError`) — asserts the pull raises its 0018/R1 error, was sent exactly once (`call_count == 1`), and `get_lease(consumer_id)` on a working client returns the exact `Lease` with `lease_id` and held records.
     - Secondary recovery path: `pull(consumer_id, 0)` returning exact empty `Batch(lease_id=..., pocket_key=..., expires_at=..., records=())`.
     - `pull` docstring check verifying recover-first (`PullTimeoutError`, `TransportError`, `TransportTimeoutError`, `ProtocolError`, `ClientClosedError`), `get_lease` returning held records without extending the lease, `limit=0` extending the lease while returning no held records (plus T46 `nothing_claimed`), shared consumer id, and service clock notes are present.
2. **`tests/test_lease.py`** (Library checkboxes 2, 3, 4; Contract/client checkbox 2):
   - **Success & 204 data shapes (Library 2, 3):**
     - `200` lease with records under all three marks (`Mark.UNSETTLED`, `Mark.ACKED`, `Mark.NACKED`), binary and empty payloads, boundary signed 64-bit ranks, empty `pocket_key` / `record_key`, empty `records` list, UUIDv7 and non-v7 UUIDv4 `lease_id`, extra unknown JSON fields ignored -> asserts whole-object `==` on returned `Lease(...)`, `GET` method, and empty request body `b""`.
     - `200` with a hostile `Content-Type` charset (e.g. `application/json; charset=latin-1`, `charset=utf-16`, `charset=hex`) carrying valid UTF-8 JSON bytes containing non-ASCII text still decodes strictly as UTF-8.
     - `204` with empty body -> returns `None`.
   - **Lifecycle-before-validation check (Library 2):**
     - Unentered `NEW`, exited `CLOSED`, and closed supplied `httpx2.AsyncClient` calling `get_lease("")` / `get_lease("\ud800")` raise `ClientClosedError` with 0 requests.
   - **Path-segment encoding & URL length (Library 4):**
     - Exact `request.url.raw_path` for `/`, `%`, space, non-ASCII, `.`, `..` (owned + supplied, with/without path prefix).
     - Invalid `consumer_id` (`""`, `"\ud800"`, non-`str`) -> `InvalidArgumentError`, 0 calls.
     - Overlong ASCII (`"a" * 70_000`) and non-ASCII (`"é" * 12_000`) on **both owned and caller-supplied clients** -> `InvalidArgumentError`, 0 calls; short-id `414` -> `ProtocolError(status_code=414)`.
   - **Fail-closed protocol handling (Library 2, 3; Contract/client 2):**
     - `200` with empty body -> `ProtocolError(status_code=200)`.
     - `204` with non-empty body (including hostile `Content-Type` charsets) -> `ProtocolError(status_code=204)`.
     - Lease read missing `lease_id`, malformed `lease_id` shape, missing or non-`str` `pocket_key`, missing or non-`str` `record_key`, missing `expires_at`, negative or `bool` `expires_at`, missing `records`, non-list `records`, non-object record item, unknown `mark` (`"queued"`, `"held"`, `""`, non-`str`, missing), invalid payload base64, invalid rank, malformed/non-UTF-8 JSON, and non-standard JSON constants (`NaN`, `Infinity`, `-Infinity`) -> `ProtocolError`.
   - **Refusals & transport errors (Contract/client 2):**
     - `408 request_timeout` raises exact `RequestTimeoutError` (assert `not isinstance(err, PullTimeoutError)`), `call_count == 1`.
     - `503 not_ready` -> `NotReadyError`, plus representative 11-row refusals, `call_count == 1`.
     - Transport errors (`ConnectError` -> `TransportError`, `ReadTimeout` -> `TransportTimeoutError`), `call_count == 1`.
3. **`tests/test_pact_lease.py`** (Contract/client checkbox 1; Done fail-then-pass proofs):
   - All 6 Pact V4 interactions run through real `PachinkoClient` on both `asyncio` and `trio` via `pact_server: PactHarness` (unique descriptions and `.given(...)` provider states, writing into `/pacts/pachinko-client-pachinko.json`):
     1. `POST /consumers/consumer-1/pull` (`{"limit": 2}`) -> `200` batch with records (oldest first, binary payload, signed 64-bit ranks, `lease_id`); whole-object `==` on `Batch(...)`.
     2. `POST /consumers/consumer-1/pull` (`{"limit": 0}`) under an active lease -> `200` empty batch (`records: []`) with `lease_id`; whole-object `==` on `Batch(..., records=())`.
     3. `POST /consumers/consumer-1/pull` (`{"limit": 0}`) with no lease and nothing queued -> `200 {"outcome": "no_pocket"}`; asserts `NoPocket()`.
     4. `POST /consumers/consumer-1/pull` (`{"limit": 1}`) with no pocket queued -> `200 {"outcome": "no_pocket"}`; asserts `NoPocket()`.
     5. `GET /consumers/consumer-1/lease` -> `200` lease with `lease_id` and records under all three marks (`unsettled`, `acked`, `nacked`); whole-object `==` on `Lease(...)`.
     6. `GET /consumers/consumer-1/lease` with no active lease -> `204` empty body; asserts `None`.
4. **`tests/test_cli_pull.py`** (CLI checkbox 1):
   - `pull CONSUMER_ID` default `--limit 1` (verifies decoded body `{"limit": 1}` and `type(decoded["limit"]) is int`), `--limit 0` (empty batch), `--limit 5`: exit `0`, empty stderr, exact 0018 Section 9 stdout JSON with `encode_payload` canonical base64 payloads (binary non-UTF-8 and empty `b""` -> `""`).
   - `pull CONSUMER_ID` returning `no_pocket`: exit `4`, empty stderr, exact stdout JSON `{"outcome": "no_pocket"}`.
   - `pull CONSUMER_ID --limit -1`, `pull ""`, and missing `--base-url` (with `PACHINKO_BASE_URL` cleared): exit `2`, empty stdout, stderr JSON `{"error": "invalid_argument", ...}`, 0 requests.
   - `pull` with `408 request_timeout` (including special-char `consumer_id` `"consumer/1 %"` verifying encoded `raw_path` and raw unencoded `"consumer_id"` in stderr JSON): exit `31`, empty stdout, exact stderr JSON.
   - `pull` with every other refusal class (`400`, `403`, `404`, `409` x3, `413` x3, `503`), `TransportError` (`10`), `TransportTimeoutError` (`11`), `ProtocolError` (`12`).
   - `lease CONSUMER_ID` returning active lease with `unsettled`, `acked`, `nacked` records (binary + empty payloads): exit `0`, empty stderr, exact 0018 Section 9 stdout JSON `{"lease": {...}}`.
   - `lease CONSUMER_ID` returning `204`: exit `5`, empty stderr, exact stdout JSON `{"lease": null}`.
   - `lease ""` and missing `--base-url`: exit `2`, stderr `invalid_argument`, 0 requests.
   - `lease` with `408 request_timeout` -> exit `30` (NOT `31`, no `"consumer_id"` key), every other refusal class, `TransportError` (`10`), `TransportTimeoutError` (`11`), `ProtocolError` (`12`).
5. **Updated shared test files:** `tests/test_api.py`, `tests/test_boundaries.py`, `tests/test_cli.py`, `tests/test_cli_probes.py`, `tests/test_wheel_smoke.py` (as inventoried above).

### Inline snapshots (maintainer request, 2026-12-15)

Added after the hand-back, under [decision 0020](../../../docs/decisions/0020-inline-snapshots.md). Every assertion above stays, and the snapshots sit beside them. The setup and `tests/snapshot_views.py` are ticket 04's, unchanged, as they stand at its `414b0a8`.

- **`tests/test_cli_pull.py`:** a transcript of every command run. New tests cover `pull --help`, `lease --help`, a missing consumer id on each command, and a non-integer `--limit`.
- **`tests/test_pull.py` and `tests/test_lease.py`:** requests sent, decoded results, and every error's class, message, fields, and cause. The lost-batch tests show the pull, its error, and the lease read as one sequence.
- **Left out:** Pact tests, the overlong consumer ids, the docstring and type-shape tests, and `UNIFIED_EXIT_CODE_CASES`, whose rows already hold the full JSON.

### Order of red-green steps (Phase 2)

1. **Public types & exports:**
   - Update `tests/test_api.py` (`EXPECTED_PUBLIC_ALL`, 35 names) and write type/enum/equality/immutability assertions in `tests/test_pull.py` and `tests/test_lease.py` (red).
   - Add `Mark`, `PulledRecord`, `Batch`, `NoPocket`, `PullResult`, `HeldRecord`, and `Lease` to `src/pachinko_client/_types.py` and re-export in `src/pachinko_client/__init__.py` (green).
2. **`PachinkoClient.pull` and `PachinkoClient.get_lease`:**
   - Write the full `respx2` suites in `tests/test_pull.py` (including lifecycle-before-validation, exact body with `type(decoded["limit"]) is int`, `limit=10**5000` / `int` `Enum` / custom `__str__` subclass chained `InvalidArgumentError` with 0 calls, `limit=2**100` sent as is, exact `raw_path`, overlong IDs on owned & supplied clients + 414, `"nothing_claimed"`, `204` -> `ProtocolError(204)`, hostile charset on `200`, all 6 lost-batch recovery paths including `httpx2.ReadError`, `limit=0`, refusals, transport errors) and `tests/test_lease.py` (including 200 empty body, 204 with body, missing `lease_id`, missing/non-`str` `pocket_key`/`record_key`, missing `expires_at`/`records`, unknown `mark`, hostile charset on `200`, `NaN`/`Infinity`, `408` -> `RequestTimeoutError`, path encoding, overlong IDs on owned & supplied clients + 414) (red).
   - Implement `pull`, `get_lease`, and their private decode/validation helpers in `src/pachinko_client/_client.py`, reusing ticket 03's seams and enforcing the 2026-12-15 ruling via `json.dumps` only (green).
3. **Pact consumer contracts:**
   - Add `tests/test_pact_lease.py` with all 6 Pact V4 interactions through real `PachinkoClient` (red -> green on both `asyncio` and `trio`).
4. **CLI `pull` and `lease` commands & unified exit codes:**
   - Write `tests/test_cli_pull.py`, add `_DataOutcome.NO_POCKET` (4) and `_DataOutcome.NO_LEASE` (5) rows to `UNIFIED_EXIT_CODE_CASES` in `tests/test_cli_probes.py`, and add `"pull"` / `"lease"` to `tests/test_cli.py` (red).
   - Implement `pull` and `lease` commands, `_DataOutcome` members, and `ERROR_EXIT_CODES` rows in `src/pachinko_client/cli.py`, importing only `NoPocket` and `encode_payload` (green).
5. **Boundaries, wheel smoke, and docs:**
   - Update `tests/test_boundaries.py` (`EXPECTED_CLI_EXPORTS`, 22 names) and `tests/test_wheel_smoke.py` (`help_line` in stub wheels) (red).
   - Update `tach.toml` and `docs/boundaries.md` byte-for-byte (`"NoPocket"`, `"encode_payload"`), update `scripts/wheel_smoke.py` (`EXPECTED_PUBLIC_ALL` and `required_help_tokens`), and update `README.md` and `AGENTS.md` (green).
6. **Verification, manager-owned finish, and hand-back:**
   - **Builder local checks:** run available local checks (`uv run ruff`, `uv run mypy`, `uv run pytest`, `tach`), verify clean diff and zero forbidden suppressions or config weakening, draft `## Hand-back` with:
     - **Review table** starting with design review findings DA1 and DN1–DN8;
     - **Wire facts** with `http-api.md` sections at `2df967e`, plus **Risks** for facts not stated in `http-api.md` naming each upstream file and section (`docs/decisions/0026-clock-model.md`, "Open point 7: the source"; `tickets/T60-record-names-and-put-route.md`, "Context" and "What exists today"; `docs/project/terminology.md`, "The domain", "Lease" row);
     - **Spec divergence** (`docs/specs/lease.allium`, commits `d97c493` and `4bafc9d`);
     - **"Ruled, not landed" items**: ticket 05 must absorb **only T46** at the next re-pin; explain why T48, T52, and T60 change nothing on `pull` and `get_lease`, and note that T51 has already landed at `2df967e`;
     - `MANAGER TO RUN` placeholders for `just check`, `just spec-gate`, and both fail-then-pass proofs.
   - **Manager-owned finish (`MANAGER TO RUN`):**
     1. Rebase/merge current `main` onto the branch while builder is `IDLE`.
     2. Run `just spec-gate` and `just check` (worktree unchanged).
     3. Run and quote both fail-then-pass proofs: (a) lease-read Pact interaction failing when `lease_id` is dropped/ignored, then passing; (b) 204 test failing when the client tries to decode a body, then passing.
     4. Run the `handback` adversarial review (Astra + Neon) and code review; builder fixes or rebuts every finding and records every disposition in `## Hand-back`.

## Hand-back

### Review table

| ID | Reviewer | Moment | Finding | Disposition |
| --- | --- | --- | --- | --- |
| DA1 | Astra | design | Check `limit` serializability with `json.dumps` only, never `str()`, because an `int` subclass or `int` `Enum` can override `__str__` while `json.dumps` still raises `ValueError`. Add test cases for an `int` `Enum` member of `10**5000` and an `int` subclass whose `__str__` returns `"1"` with value `10**5000`. | fixed in `43aab30` (test plan) and `96f41fb` (`_validate_pull_limit` in `src/pachinko_client/_client.py` calls `json.dumps({"limit": raw})` only; `tests/test_pull.py` covers plain `10**5000`, `_HugeLimitEnum.HUGE`, and `_LyingInt(10**5000)`) |
| DN1 | Neon | design | Same fault as DA1 (`str()` can pass on `int` subclass / `int` `Enum` while `json.dumps` raises `ValueError`). | fixed in `43aab30` and `96f41fb` (same fix as DA1) |
| DN2 | Neon | design | `pull` docstring must also state that `get_lease` returns the held records but does not extend the lease (so renew or settle before it lapses), and that `pull` with `limit=0` extends the lease but returns no held records. | fixed in `43aab30` (test plan) and `96f41fb` (`PachinkoClient.pull` docstring in `src/pachinko_client/_client.py` and `test_pull_docstring_documents_recover_first_and_clock_rules` in `tests/test_pull.py`) |
| DN3 | Neon | design | Add a non-timeout disconnect (`httpx2.ReadError` -> `TransportError`) to the lost-batch recovery cases. | fixed in `43aab30` (test plan) and `96f41fb` (`non-timeout-disconnect` case in `test_lost_batch_recovery_via_get_lease_after_ambiguous_pull_failure`) |
| DN4 | Neon | design | List facts not stated in `http-api.md` as Risks naming each upstream file and section (`0026`, `T60`, `terminology.md`); state that ticket 05 absorbs only T46 at the next re-pin, explain why T48/T52/T60 change nothing on `pull` and `get_lease`, and state that T51 landed. | fixed in `43aab30` (test plan) and this hand-back commit (`Wire facts and risks` and `Ruled, not landed` sections below) |
| DN5 | Neon | design | Pull request body assertions must also check `type(decoded["limit"]) is int`, because `True == 1` and `1.0 == 1` in Python. | fixed in `43aab30` (test plan), `96f41fb` (`_assert_pull_body` in `tests/test_pull.py`), and `19152fa` (`_assert_pull_body` in `tests/test_cli_pull.py`) |
| DN6 | Neon | design | Run overlong consumer-id tests on both an owned and a caller-supplied client, for both `pull` and `get_lease`. | fixed in `43aab30` (test plan) and `96f41fb` (`owns_client` parametrization on overlong-id tests in `tests/test_pull.py` and `tests/test_lease.py`) |
| DN7 | Neon | design | Add to `pull`: HTTP `204` -> `ProtocolError(204)` and `200` with hostile `Content-Type` charset decoding as UTF-8. Add to `get_lease`: missing/non-`str` `pocket_key` and `record_key`, missing `expires_at`, missing `records`, hostile charset on `200`, and `NaN`/`Infinity`. | fixed in `43aab30` (test plan) and `96f41fb` (`tests/test_pull.py` and `tests/test_lease.py`) |
| DN8 | Neon | design | Do not use `"worker"` in new ids or text (`docs/terminology.md` says `consumer`); use `"consumer/1 %"`. | fixed in `43aab30` (test plan), `96f41fb` (`tests/test_pull.py`), and `19152fa` (`tests/test_cli_pull.py`) |
| G1 | Gate (`typos`) | gate | `typos` flagged the percent-encoded `"café"` non-ASCII parameter as a misspelling at `tests/test_pull.py:373` and `tests/test_lease.py:321`. | fixed in `b788ec4` (replaced both params with `("é/日本語", b"%C3%A9%2F%E6%97%A5%E6%9C%AC%E8%AA%9E")` with no typos exception) |
| M1 | Manager | gate | In `tests/test_pact_lease.py`, the `limit: 1` `no_pocket` interaction used `.given("no queued pockets")`, under which an active lease would answer an empty batch instead. | fixed in `b788ec4` (changed to `.given("no active lease and no queued pockets")`) |
| — | Astra | handback | No findings reported at `243b464`. | n/a |
| — | Code review | handback | Code-review skill reported no important findings at `243b464`. | n/a |
| HN1 | Neon | handback | In `tests/test_pact_lease.py:30`, the batch interaction provider state `"a queued pocket with two records"` must also state the consumer holds no active lease. | fixed in `5f56c14` (changed to `.given("no active lease and a queued pocket with two records")`) |
| HN2 | Neon | handback | Malformed-200 test matrices missed single-fault required-field cases (`missing-expires-at`, `missing-records`, `missing-rank`, `missing-payload`, `non-str-record-key` on `pull`; `missing-rank`, `missing-payload` on `get_lease`). | fixed in `5f56c14` (added all seven single-fault cases in `tests/test_pull.py` and `tests/test_lease.py`) |
| — | Astra | handback, round 2 (`243b464..884deb0`) | No findings. | — |
| — | Neon | handback, round 2 (`243b464..884deb0`) | No findings. | — |
| SN1 | Manager | snapshots | `pull --help`, `lease --help`, and their usage errors showed `{consumer_id}` and `<int>`, where decision 0018 and `PullCliCommand` / `LeaseCliCommand` say `CONSUMER_ID` and `INT`. | fixed in `6dee5b8` after the maintainer's ruling of 2026-12-15 (explicit `metavar` values, with assertions that failed first) |
| SN2 | Manager | snapshots | `non-canonical-base64` (`pull` and `get_lease`) and `invalid-base64` (`pull`) all failed the base64 length check, so they never reached the check they are named after. | fixed in `3f3a753` after the maintainer's ruling of 2026-12-15 (inputs are now `YWJ=` and `not valid!!!`; the assertions are unchanged) |
| SR1 | Neon | snapshots (`5f9e733..d4b6f23`) | The usage-error tests asserted only exit 2 and the usage line, so a wrong reason would be caught by the snapshot alone. | fixed in `dc722df` (each case asserts its reason; renaming `--limit` now fails that assertion) |
| SR2 | Astra, Neon | snapshots | The snapshot for a `limit` too long to serialise held Python's own message, which names its configurable digit limit (`PYTHONINTMAXSTRDIGITS`). | fixed in `dc722df` (snapshot removed; an assertion checks the client's own part of the message) |
| SR3 | Astra, Neon | snapshots | The gate evidence still said that the commits after `884deb0` change this ticket only. | fixed in the hand-back commit after `dc722df` |
| SR4 | Neon | snapshots | Thirteen lines in `tests/test_lease.py` run past 99 columns, so `just py-lint` fails (blocker). | rebutted: `just py-lint` passes, because Ruff's E501 skips lines that end in a URL. The lines were hard to read, so `dc722df` gives each request its own line |
| SR5 | Astra | snapshots | Rich draws square box corners on legacy Windows consoles, so the help snapshots would differ there. | rebutted: CI and the gate run on Linux and macOS only |
| SR6 | Astra, Neon | snapshots, round 2 (`d4b6f23..f2e6c40`) | The fix for SR1 named only the option for a non-integer `--limit`, so any other bad-value reason would still pass. | fixed in `7fcf3cc` (asserts `Input should be a valid integer`; making `--limit` a `float` now fails that assertion) |
| — | Astra, Neon | snapshots, round 3 (`f2e6c40..0139c74`) | No findings. | — |

### Gate and fail-then-pass evidence

- **`just check` (manager):** exit 0 at `884deb0`, worktree unchanged: `1112 passed in 230.79s`, total coverage `98.89%`, wheel smoke verified. It also passed at `b788ec4` (`1098 passed`). It failed once, at `14eb258`, in `lint` (G1). The baseline at `c2d5923` was `683 passed`. After the snapshot commits it passed again: exit 0 at `d4b6f23`, and at `dc722df` with only this ticket edited, each `1136 passed`. With the final snapshot setup it passed at `09198af`: exit 0, `1150 passed in 263.61s`, total coverage `98.89%`, worktree unchanged. After `main` was merged in at `0e84781` (ticket 04, PR #21) it passed again: exit 0, `1417 passed in 274.22s`, total coverage `98.96%`, worktree unchanged. The commits after `0e84781` change this ticket only.
- **`just spec-gate` (manager, inside `just check` at `884deb0`):** `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`.
- **Local builder checks run on `b788ec4`:**
  - `.venv/bin/python scripts/spec_gate.py`: `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`
  - `.venv/bin/python scripts/check_py_lint.py`, `scripts/check_py_typecheck.py`, `scripts/check_boundaries.py`, `scripts/check_toml.py`, `scripts/secret_scan.py`, `scripts/check_lockfile.py`, and `scripts/wheel_smoke.py`: all exited `0`.
  - `.venv/bin/coverage run -m pytest` across all 15 non-`just` client/CLI/Pact/contract suites: `897 passed` (`98.89%` total line+branch coverage; `100%` on new code in `_types.py`, `_client.py`, `__init__.py`, and `cli.py`), plus `68 passed` in `tests/test_wheel_smoke.py` and `tests/test_boundaries.py` (`-k "not just and not prek"`).

#### Fail-then-pass proofs (manager, in a scratch clone with its own environment)

At `243b464`, unchanged, the tests named below pass: `6 passed`.

1. **`lease_id` on the lease read.** Test: `tests/test_pact_lease.py::test_pact_get_lease_with_records_under_each_mark`.
   - `243b464` with `lease_id` removed from the `Lease` type and its decoder: `2 failed` (`asyncio` and `trio`).

     ```text
     TypeError: Lease.__init__() got an unexpected keyword argument 'lease_id'
     ```

   - `243b464` with the decoder ignoring `lease_id` and storing `None`: `2 failed`.

     ```text
     Differing attributes:
     ['lease_id']
       lease_id: None != LeaseId(value='01960c90-7c4e-7b2a-9a1b-1234567890ab')
     ```

2. **`204` with no body.** Tests: `tests/test_pact_lease.py::test_pact_get_lease_204_no_active_lease` and `tests/test_lease.py::test_get_lease_204_empty_body_returns_none`.
   - `243b464` with the `204` branch decoding a body: `4 failed` (each test on both backends).

     ```text
     pachinko_client._errors.ProtocolError: Expected JSON object in HTTP 204 response body.
     ```

`243b464` restored: `6 passed`.

For HN2, each of the seven fields was given a permissive default in the decoder at `884deb0`, one at a time. Each time only the new case for that field failed, on both backends.

#### Snapshot proofs (manager, at `6dee5b8`)

- **A changed message fails the gate:** with the `lease` help string and the negative-limit message reworded, `just coverage` exited 1 with `6 failed, 1130 passed`. The six failures are the tests that show those two texts, each with a line diff. Nothing was written to the test files, in that mode or in a plain `pytest` run in a terminal.
- **`just snapshots` updates only those entries:** it exited 0 and changed four lines. With the code restored, it changed nothing.
- **Assertions still decide:** with the no-pocket exit code changed from 4 to 7, `just snapshots` exited 1 on `assert result.exit_code == EXIT_NO_POCKET`.
- **No assertion lost:** `git diff 5f9e733 6dee5b8` removes no `assert` line from the three files. The `pytest.raises` lines it changes only gain `as exc_info`.
- **Same output everywhere tried:** the three files and `tests/test_snapshot_views.py` gave `441 passed` on Python 3.11, 3.14, and 3.15, each with a plain environment, with `GITHUB_ACTIONS=true`, and with `COLUMNS=41 TERMINAL_WIDTH=37 FORCE_COLOR=1`. At `09198af` the same runs, and one with `PYTHONINTMAXSTRDIGITS=4500`, gave `455 passed` each.

### Wire facts and risks

Authoritative upstream pin: `BiscuitBin/pachinko`, branch `quint-spec`, commit `2df967e4149c31a71b515d55093835d84905494e` (`2df967e`, T51 landed; decision 0018 Section 1). No ticket 05 checkbox was overridden by the `6778e9b` to `2df967e` wire diff.

#### Wire facts from `docs/reference/http-api.md` at `2df967e`

| Wire fact | `http-api.md` section |
| --- | --- |
| `POST /consumers/{consumer_id}/pull` with exact JSON body `{"limit": <int>}`; unknown fields refused with `400 bad_request` (T54); `consumer_id` percent-encoded in the path | Routes |
| Pull `200` answers `{"outcome": "batch", "lease_id", "pocket_key", "expires_at", "records": [{"record_key", "rank", "payload"}]}` (records oldest first, no `mark`, base64 payloads, signed 64-bit ranks) or `{"outcome": "no_pocket"}` (data, not an error) | Routes |
| Pull `limit <= 0` under a lease returns an empty batch and extends the lease; with no lease at `2df967e` it claims a queued pocket (empty batch) or answers `no_pocket`; limits above the service maximum return at most that many | Routes |
| `GET /consumers/{consumer_id}/lease` answers `200 {"lease_id", "pocket_key", "expires_at", "records": [{"record_key", "rank", "payload", "mark"}]}` (`mark` in `unsettled`, `acked`, `nacked`; carries `lease_id` per T50) or `204` with empty body for any consumer id | Routes |
| `lease_id` is a 36-character hyphenated lower-case UUIDv7 (`8-4-4-4-12`); `expires_at` is milliseconds since the Unix epoch on the service clock | Routes, Errors |
| Two callers sending the same `consumer_id` share one lease | Routes |
| Lost-batch recovery after `408` or disconnect: read `lease_id` and the held set from the lease read, or pull with `{"limit": 0}` ("which also extends the lease"); commands already handed to the owner are not withdrawn on `408` or shutdown | Routes, Request timeout, Shutdown |
| 11-row `(status_code, error)` refusal map and body `{"error": "<code>", "message": "<text>"}`, including `400 bad_request`, `408 request_timeout`, `413 body_too_large`, and `503 not_ready` | Errors |

#### Risks (facts not stated in `http-api.md`)

| Fact relied on | Upstream source and section | Risk and mitigation |
| --- | --- | --- |
| `expires_at` comes from an anchored monotonic clock carrying startup wall-clock error and falling behind true wall time across a host suspend | `docs/decisions/0026-clock-model.md`, "Open point 7: the source" | Not owned by `http-api.md`. Documented explicitly in `Batch`, `Lease`, `PachinkoClient.pull`, and `PachinkoClient.get_lease` docstrings so callers never compare `expires_at` against local wall time. |
| Service router caps encoded HTTP/1.1 request targets at 65,534 bytes (`414 URI Too Long`), and the pinned service accepts empty `pocket_key` / `record_key` (via batch publish or `PUT`) and `%2F` in `pocket_key` | `tickets/T60-record-names-and-put-route.md`, "Context" and "What exists today" | Router implementation details, not `http-api.md` guarantees. The client does not hard-code 65,534 bytes (letting `httpx2.InvalidURL` map to `InvalidArgumentError` and any `414` fail closed with `ProtocolError(414)`), and accepts empty `pocket_key` / `record_key` on decode so an already-granted lease is never discarded. |
| Exact set of operations that extend a lease (pull, ack, nack, and renew extend it; `GET /consumers/{consumer_id}/lease` does not) | `docs/project/terminology.md`, "The domain" ("Lease" row), corroborated indirectly by `http-api.md` ("Routes", lost-batch paragraph) | Non-extension is stated directly in `terminology.md` rather than as an explicit table column in `http-api.md`. Documented in `pull` and `get_lease` docstrings so callers renew or settle after `get_lease`. |

### Spec divergence

- **`docs/specs/lease.allium` (amended first in `d97c493` and `4bafc9d`):**
  - `d97c493`: Amended `PullRecoverFirstRule` to also name `ClientClosedError` (in-flight client close) and to direct callers to call `get_lease(consumer_id)` with a working client before pulling again, per maintainer ruling R1 of 2026-12-12 (ticket 03 hand-back).
  - `4bafc9d`: Amended `PullWireContract` to state that integer `limit` values Python cannot serialize to JSON (exceeding the int-to-str digit limit) raise `InvalidArgumentError` before sending, chained from `ValueError`, while no numeric upper cap is applied (`2**100` is still sent), per maintainer ruling of 2026-12-15.
- `docs/specs/helper.allium` was left untouched (ticket 09 owns it), and accepted decision records `0018` and `0019` were not edited.

### Status of README's "Ruled, not landed" items for ticket 05

- **T51 (0025 answers on `ack`/`nack`/`release`):** **Already landed** at `2df967e` (PR #93). Affects `ack`, `nack`, and `release` only; changes nothing on `pull` or `get_lease`.
- **T46 (0025 `nothing_claimed` for `pull` with `limit < 1` and no lease):** **Still unlanded — the ONLY item ticket 05 must absorb at the next re-pin.** At `2df967e`, `limit == 0` with no lease still claims a queued pocket (empty batch) or answers `no_pocket`, and an unexpected `"nothing_claimed"` fails closed with `ProtocolError` (covered in `tests/test_pull.py` and documented on `PachinkoClient.pull`). `PullResult = Batch | NoPocket` is a discriminated union so `NothingClaimed` can be added additively at re-pin time.
- **T48 (signed 64-bit rank bound):** Still unlanded; **changes nothing on `pull` or `get_lease`** (no wire change, and response rank decoding already enforces `[-2**63, 2**63 - 1]`).
- **T52 (named refusals in spec/library/double):** Still unlanded; **changes nothing on `pull` or `get_lease`** (error JSON body and 11-row status map are unchanged).
- **T60 (`PUT /records/{*name}`, key rules, `InvalidRecordName`, `pocket_key` on `ack`/`nack`):** Still unlanded; **changes nothing on `pull` or `get_lease`** (T60 alters single publish and `ack`/`nack`, not `POST /consumers/{consumer_id}/pull` or `GET /consumers/{consumer_id}/lease`, and `Batch`/`Lease` response decoding accepts `str` keys opaquely).

### Process notes

- **Maintainer rulings (2026-12-15):** an unserializable `limit` raises `InvalidArgumentError` (see "Spec divergence"); and a third Neon `handback` run was allowed, as described below.
- **Reviews:** `design` at `db0175b` by Astra and Neon; `handback` at `243b464` by Astra, Neon and the `code-review` skill; `handback` round 2 at `884deb0` by Astra and Neon, scoped to the fixes. The worktree was unchanged after each Astra and Neon run.
- **Neon at `243b464` came back empty twice.** Both runs exited `0` with no output, because headless mode denied a shell command outside the allowlist. The maintainer approved a third run with no shell commands and the branch diff supplied as a file. That run produced HN1 and HN2, and round 2 used the same form. Neon therefore read files but ran no commands in these two reviews.
- **`main`:** it stayed at `c2d5923` throughout, so there was nothing to bring in. The manager's brief replaces the rebase with a merge, because a live remote builder rules out a force-push.
- **For ticket 09:** `CallerOwnedLostBatchRecovery` in `docs/specs/helper.allium` still lists the recover-first errors without `ClientClosedError`. Ticket 09 should add it, as `d97c493` did here.
- **Testing note:** `respx2` re-parses the full URL, so it rejects a 65,535-character path that `httpx2` itself accepts. The manager confirmed decision 0018's limits without a double. The tests use ids clearly over the limit and do not assert the boundary.
- **Builder:** remote Antigravity agent, model `gemini-4-neon-high`, one session, no relaunch. The manager accepted its workspace trust prompt once, as the brief allows.
- **Session name:** the manager renamed its Rex session by mistake at the start, and the design review run renamed it once more. The manager restored the name both times. It happened twice more during the snapshot work, once by the manager and once by a review run, and was restored each time.
- **Snapshots:** the manager wrote the snapshot commits instead of the builder, because snapshots have to come from real local runs. PR #21 merged first, so `0e84781` brings `main` into this branch by merge. The conflicts were both tickets adding entries in the same places, and both sides are kept. `just snapshots` then changed only the two root help views in `tests/test_cli.py`, which gain the `pull` and `lease` lines. The merge had no separate Astra and Neon review.
- **Authorization:** the maintainer authorized pushing this branch and opening its pull request on 2026-12-11.
