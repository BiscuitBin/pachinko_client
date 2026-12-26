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

**Status:** done

## Library

- [x] The renew method returns the new `expires_at` in the type 0018 gives. The type carries milliseconds since the Unix epoch on the server's clock, and its docstring says it is not comparable with the local clock.
- [x] The release method returns the pocket's state, `queued` or `idle`. An unknown value, and an extra `lease_id` field (the T51 shape), are handled as 0018's drift policy says, with a test. *(Overridden by decision 0018 Section 1 and Section 5 at pin `2df967e4149c31a71b515d55093835d84905494e`: `lease_id` is required, returned on `ReleaseResult(pocket, lease_id)`, and must equal the requested `lease_id`; pre-T51 omission, malformed/mismatched `lease_id`, and missing/non-string/unknown `pocket` fail closed with `ProtocolError`, while extra unknown `200` JSON fields are ignored.)*
- [x] Both methods map each refusal as 0018 says, and send the lease id as 0018 decided, percent-encoded in the path by ticket 03's shared path-segment encoder.
- [x] Ticket 09's helper builds on these methods. Their errors are typed so that the helper can tell a refusal from a transport error and from a 408.

## Contract and client tests

- [x] Pact interactions through the real client:
  - renew answering `expires_at`;
  - release answering `queued` *(overridden by decision 0018 Section 1: reply includes `"lease_id"`)*;
  - release answering `idle` *(overridden by decision 0018 Section 1: reply includes `"lease_id"`)*;
  - `lease_not_active` and `lease_not_yours` on each route.
- [x] Malformed lease ids are handled as 0018 decided, with the same tests as ticket 06: refused before sending if shape-checked, or mapped from a respx2 400 if opaque. An id of the right shape that is not a valid UUIDv7 is tested as in ticket 06: sent and mapped from a respx2 409 `lease_not_active`, or refused before sending if 0018 checks the version too.
- [x] Each request body is exactly `{"consumer_id": "..."}`. A test asserts the decoded body on each route, so that no extra field, which the pin refuses, is ever sent.
- [x] respx2 tests cover a 408 on release, which is not retried. The release docstring says what a retry after a 408 can answer, as above. They also cover transport errors.

## CLI

- [x] The renew and release commands print JSON and exit with the codes 0018 gives for each outcome and refusal class, with a test for each.
- [x] The interface controls are updated in the same change, and each stays an exact list:
  - `__all__`, and the exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`;
  - for each new name the CLI imports, `tach.toml` `expose`, its stated-exactly block (ticket 03), and the exact-imports assertion in `tests/test_boundaries.py`. A name only library callers use stays out of `expose`. *(No new CLI imports per decision 0018 Section 7; all three stay unchanged.)*
  - every new module in `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`. *(No new module added; both lists stay unchanged.)*

## Done

- [x] `just check` passes
- [x] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [x] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Tickets 06 and 08 may land first. Re-run `just check`, then run the `handback` review, and fix or rebut each finding. *(Ticket 06 landed first, after this branch's pull request opened, so `main` at `ea7d7e5` was brought in by merge as `8ae2fdc`, then gated and reviewed. See "Process notes".)*
- [x] Fail-then-pass evidence in the hand-back: the release Pact interaction failing when the client omits `consumer_id` from the body, then passing.
- [x] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections.

## Test plan

### Spec confirmation and amendment

Checked [`docs/specs/renew_release.allium`](../../../docs/specs/renew_release.allium) by eye against [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) (sections 1, 2, 3, 4, 5, 6, 7, 8, 9, and 10), [decision 0019](../../../docs/decisions/0019-client-spec-layout-and-wire-imports.md), [docs/terminology.md](../../../docs/terminology.md), [`docs/specs/wire.allium`](../../../docs/specs/wire.allium), [`docs/specs/client.allium`](../../../docs/specs/client.allium), [`docs/specs/helper.allium`](../../../docs/specs/helper.allium), and maintainer ruling R1 of 2026-12-12 (ticket 03 hand-back, "Maintainer rulings"):

- **Upstream pin and overridden ticket checkboxes:** `renew_release.allium` targets authoritative pin `2df967e4149c31a71b515d55093835d84905494e` (`2df967e`, T51 landed; decision 0018 Section 1). Decision 0018 Section 1 ("Ticket checkboxes overridden by the re-pin") and Section 5 ("Post-T51 required shapes") override the stale pre-T51 release text in this ticket:
  - **Library checkbox 2:** `release` answers `200 {"pocket": "queued" | "idle", "lease_id": "<uuidv7>"}`. `lease_id` is **required** (not an extra field), is returned on `ReleaseResult(pocket: PocketFate, lease_id: LeaseId)`, and must equal the requested `lease_id`. A pre-T51 reply omitting `lease_id`, a malformed `lease_id` shape, a mismatched `lease_id`, or an unknown `pocket` value fails closed with `ProtocolError`. Extra unknown JSON fields on `200` are ignored per decision 0018 Section 5.
  - **Contract and client tests checkbox 1 (release bullets 2 and 3):** Pact release interactions for `queued` and `idle` both include `"lease_id"` in the `200` response body.
  - `renew` is unchanged between `6778e9b` and `2df967e`.
  - Accepted decision records `0018` and `0019` are not edited; each overridden checkbox will be recorded in `## Hand-back` and ticked in decision 0018's form with a note.
- **By-eye check of field names, enum values, invariants, surfaces, rules, and black-box functions (which `alliumpy 3.6.1.post1` does not check):**
  - `enum PocketFate`: `queued | idle` matches decision 0018 Section 2 and Section 5 (`PocketFate.QUEUED`, `PocketFate.IDLE`) and `docs/terminology.md` ("Pocket fate").
  - Entities `RenewResult` (`expires_at: Integer`, `NonNegativeRenewExpiry`), `ReleaseResult` (`pocket: PocketFate`, `lease_id: wire/LeaseId`), `RenewCall` (`session`, `lease_id`, `consumer_id`, `result: RenewResult?`, `renew_state: pending | succeeded | refused | failed`, `NonEmptyRenewConsumerId`), and `ReleaseCall` (`session`, `lease_id`, `consumer_id`, `result: ReleaseResult?`, `release_state: pending | succeeded | refused | failed`, `NonEmptyReleaseConsumerId`) match decision 0018 Section 5 and `docs/specs/helper.allium` (`renew_release/ReleaseResult`).
  - `RenewReleaseLibrarySurface` (`exposes: session.base_url`, `provides` guards `session.state = open and (session.owns_http_client or not session.supplied_client_closed)` on `CallRenew`, `RejectInvalidRenewInput`, `CallRelease`, and `RejectInvalidReleaseInput`) matches `client/PachinkoClient` fields and requires open-state lifecycle checks before argument validation.
  - `RenewWireSurface`, `ReleaseWireSurface`, `RenewReleaseCliSurface`, and all 12 rules (`CallRenew`, `RejectInvalidRenewInput`, `DeliverRenewResult`, `DeliverRenewRefusal`, `FailRenewCall`, `CallRelease`, `RejectInvalidReleaseInput`, `DeliverReleaseResult`, `DeliverReleaseRefusal`, `FailReleaseCall`, `RunCliRenewOk`, `RunCliReleaseOk`) reference only valid fields and enum literals on `wire/RefusalError` (`refusal.kind != PullTimeoutError`), `wire/ExceptionCause`, `wire/PachinkoError` (including `ClientClosedError`, `InvalidArgumentError`, `TransportError`, `TransportTimeoutError`, and `ProtocolError`), `client/CliRootOptions`, and `client/CliRouteInvocation` (`renew` / `succeeded` exit `0`, `release` / `succeeded` exit `0`). No free-standing black-box functions appear in `renew_release.allium`.
- **Amendments landed first (`90ef409`, `1e9c36d`):**
  - `90ef409`: `ReleaseWireContract` in `docs/specs/renew_release.allium` previously named only `408` and a post-send transport failure as hiding an applied release. Amended `ReleaseWireContract` in its own commit to also name `ProtocolError` (such as a proxy `502`/`504` after the service applied the release, or a malformed `200` body) and `ClientClosedError` (when an owned or caller-supplied HTTP client is closed while `release` is in flight, per maintainer ruling R1 of 2026-12-12) as each potentially hiding an already-applied release, so retrying `release` (with a working client) is not safe and answers `409 lease_not_active` with `PocketFate` lost. This aligns `ReleaseWireContract` with `FailReleaseCall`, `PullRecoverFirstRule` (`docs/specs/lease.allium`, `d97c493`), and decision 0018 Section 3/4 without contradicting 0018.
  - `1e9c36d` (DN6): Amended `ReleaseWireContract` in its own commit to state the same input validation rules as `RenewWireContract` (`lease_id` shape-checked without inspecting version or variant bits and percent-encoded in the path, `consumer_id` non-empty strict UTF-8 sent unencoded in JSON, `InvalidArgumentError` before sending) and to name missing or non-string `pocket` values alongside unknown `pocket` values as failing closed with `ProtocolError`.
- **Out-of-scope spec files:** `docs/specs/client.allium`, `docs/specs/wire.allium`, `docs/specs/helper.allium` (ticket 09), and sibling route specs are left untouched (decision 0019 Section 3).
- **`just spec-gate`:** passed at `4c71a75`, and after `1e9c36d` at `fb20408` and `a640cff` (`0 errors`, `0 warnings`, run by the manager inside `just check`).

### Inventory of existing exact-surface assertions and shared files that must move

Sibling tickets 06 and 08 are being built concurrently and edit the same shared files; every edit below stays minimal and preserves existing sort order (`RUF022` / isort order in `__all__` and `EXPECTED_PUBLIC_ALL`).

| File and exact lines | Existing assertion or control | How it moves in Phase 2 | Exact failure condition preserved |
| --- | --- | --- | --- |
| `src/pachinko_client/__init__.py:47-84`, `tests/test_api.py:64-101` (`EXPECTED_PUBLIC_ALL`), `scripts/wheel_smoke.py:28-65` (`EXPECTED_PUBLIC_ALL`) | Exact 36-name `list[str]` `__all__` assertion (`test_public_api_exports_expected_surface` and wheel API smoke probe) | Add the 3 new public names from decision 0018 Section 7 (`PocketFate` between `PayloadTooLargeError` and `ProtocolError`; `ReleaseResult` and `RenewResult` between `RefusalError` and `RequestTimeoutError`) in existing `RUF022` sort order (36 -> 39 names total) | Fails on any extra, missing, or reordered symbol in `pachinko_client.__all__` or non-`list` `__all__` |
| `tach.toml`, `docs/boundaries.md`, `tests/test_boundaries.py:37-60, 263, 446` (`EXPECTED_CLI_EXPORTS`), `src/pachinko_client/cli.py:19-42` | Exact 22-name `[[interfaces]] expose` list, verbatim byte-for-byte `tach.toml` / `docs/boundaries.md` check, and exact `cli.py` `from pachinko_client import ...` order check | **Unchanged** — per decision 0018 Section 7, ticket 07 adds no CLI imports (`renew` reads `.expires_at` inline and `release` reads `.pocket.value` and `.lease_id.value` inline; `RenewResult`, `PocketFate`, and `ReleaseResult` stay out of `expose` and are never imported in `cli.py`) | Fails if `cli.py` imports any unexposed/unlisted symbol or submodule, or if `tach.toml` / `docs/boundaries.md` drift |
| `src/pachinko_client/cli.py:47-79` (`_DataOutcome`, `ERROR_EXIT_CODES`), `tests/test_cli_probes.py` (`UNIFIED_EXIT_CODE_CASES`) | Exact exit-code mapping table and exhaustive coverage test | **Unchanged** — `renew` and `release` have no special non-zero data outcome exit codes (success exits `0`; refusals and errors use existing `ERROR_EXIT_CODES` rows) | Fails if any `ERROR_EXIT_CODES` row is untested or emits the wrong exit code, stream, or JSON |
| `scripts/wheel_smoke.py:66-82, 108-120` (`REQUIRED_SDIST_FILES`, `REQUIRED_PACKAGE_FILES`) | Exact frozensets matching `src/pachinko_client/` (verified by `tests/test_wheel_smoke.py`) | **Unchanged** — `PocketFate`, `RenewResult`, and `ReleaseResult` live in `src/pachinko_client/_types.py`, so no new module is added | Fails if any new module were added without updating both lists, or if an existing module is missing from sdist/wheel |
| `scripts/wheel_smoke.py:584-594` (`required_help_tokens`) | Checks `("--version", "--base-url", "--timeout", "--trust-env", "healthz", "publish", "readyz", "pull", "lease")` in installed `--help` | Add `"renew"` and `"release"` to `required_help_tokens` | Fails clean-venv wheel CLI smoke if `renew` or `release` disappears from installed `--help` |
| `tests/test_wheel_smoke.py:594, 659` (`help_line` in stub wheels) | Both stub wheels emit `"--version --base-url --timeout --trust-env healthz publish readyz pull lease"` for `--help` | Append `renew release` to `help_line` in both stub wheels so the wheel smoke probe tests continue isolating proxy-stripping and probe exit/stdout failures | Preserves exact failure controls for hostile proxy env stripping and bad `healthz` probe exit/stdout |
| `tests/test_cli.py:77-89, 130-139` (`test_help_lists_version_option_and_command`, `test_no_arguments_prints_help_and_exits_2`) | Asserts shared root options plus `"healthz"`, `"publish"`, `"readyz"`, `"pull"`, `"lease"` in `--help` and bare no-args output, beside root-help inline snapshots (`lines 92-121, 142-170`) | Add `"renew"` and `"release"` to both token checks; leave the two existing root-help `snapshot(...)` strings untouched by hand (`MANAGER TO RUN` `just snapshots` per decision 0020) | Fails if `renew` or `release` is missing from `--help` or bare no-argument usage text |
| `README.md:7`, `AGENTS.md:3` | Status sentences listing `healthz`, `readyz`, `publish`, `pull`, and `lease` as implemented routes | Minimal wording update adding `renew` and `release` to the implemented routes (and removing them from the remaining routes list in `README.md:7`) | Keeps user and agent docs accurate without introducing merge conflicts |

Confirmed no changes needed in `scripts/check_boundaries.py`, `tests/conftest.py` (leave the both-backends audit untouched), `tests/test_pact.py` (new Pact interactions go in `tests/test_pact_renew_release.py`), `tests/test_respx2.py`, `tests/test_specs.py`, `tests/test_structured_concurrency.py`, `tests/test_coverage.py`, `tests/test_policy_checks.py`, or `tests/snapshot_views.py`.

### Modules touched in Phase 2

No new module is created under `src/pachinko_client/`. Acyclic internal import DAG stays strictly:

`_errors` <- `_codecs` <- `_types`, `_refusals` <- `_client` <- `__init__` <- `cli` <- `__main__`

1. **`src/pachinko_client/_types.py`** (already imports `_codecs.LeaseId` and `_errors.InvalidArgumentError`):
   - `PocketFate(StrEnum)`: `QUEUED = "queued"`, `IDLE = "idle"` (docstring per `docs/terminology.md`).
   - `@dataclass(frozen=True, slots=True)` `RenewResult(expires_at: int)` (kept distinct from `MarkResult`; docstring states `expires_at` is milliseconds since the Unix epoch on the service's anchored monotonic clock, is not comparable with the local wall clock, and falls behind wall time across a host suspend).
   - `@dataclass(frozen=True, slots=True)` `ReleaseResult(pocket: PocketFate, lease_id: LeaseId)` (docstring documents the post-T51 wire reply carrying both pocket fate and the ended `lease_id`).
2. **`src/pachinko_client/_client.py`** (reuses ticket 03 seams without forking: `LeaseId`, `coerce_lease_id`, `encode_path_segment`, `validate_identifier`, `parse_json_object`, `JsonObjectReader` methods `require_non_negative_int`, `require_enum`, `require_lease_id`, `protocol_error`, plus `_active_http_client`, `_request`, and `_decode_refusal`):
   - `_decode_renew_response(response: httpx2.Response) -> RenewResult`: parses JSON via `parse_json_object` and returns `RenewResult(expires_at=reader.require_non_negative_int("expires_at"))`.
   - `_decode_release_response(response: httpx2.Response, *, expected_lease_id: LeaseId) -> ReleaseResult`: parses JSON via `parse_json_object`, extracts `pocket = reader.require_enum("pocket", PocketFate)` and `returned_lease_id = reader.require_lease_id("lease_id")`, verifies `returned_lease_id == expected_lease_id` (otherwise raises `reader.protocol_error(...)`), and returns `ReleaseResult(pocket=pocket, lease_id=returned_lease_id)`.
   - `async def renew(self, lease_id: LeaseId | str, consumer_id: str) -> RenewResult:`:
     1. Calls `self._active_http_client()` **first** so unentered/closed/closed-supplied clients raise `ClientClosedError` even with bad arguments (`docs/specs/renew_release.allium` `RejectInvalidRenewInput` guard).
     2. Validates `validated_lease_id = coerce_lease_id(lease_id)` (exact 36-char hyphenated lower-case UUID shape without version/variant checks) and `validated_consumer_id = validate_identifier(consumer_id, field="consumer_id", allow_empty=False)`, then encodes `encoded_lease_id = encode_path_segment(validated_lease_id.value)`.
     3. Sends `POST /leases/{encoded_lease_id}/renew` with exact `json_body={"consumer_id": validated_consumer_id}` (unencoded in JSON) via `self._request(...)`.
     4. On `200`: returns `_decode_renew_response(response)`.
     5. On any non-`200`: `raise self._decode_refusal(response)` (**never** passing `pull_consumer_id`, so `408` is `RequestTimeoutError`, never `PullTimeoutError`).
     6. Docstring states `expires_at` clock semantics (milliseconds since Unix epoch on the service's anchored monotonic clock, not comparable with local wall time, falls behind wall time across a host suspend), never retried automatically, safe to retry after `408` or transport failure because it is fenced to `lease_id`, and late renew applied before the service sweeps the lapse succeeds.
   - `async def release(self, lease_id: LeaseId | str, consumer_id: str) -> ReleaseResult:`:
     1. Calls `self._active_http_client()` **first** (`RejectInvalidReleaseInput` guard).
     2. Validates `validated_lease_id = coerce_lease_id(lease_id)` and `validated_consumer_id = validate_identifier(consumer_id, field="consumer_id", allow_empty=False)`, then encodes `encoded_lease_id = encode_path_segment(validated_lease_id.value)`.
     3. Sends `POST /leases/{encoded_lease_id}/release` with exact `json_body={"consumer_id": validated_consumer_id}` (unencoded in JSON) via `self._request(...)`.
     4. On `200`: returns `_decode_release_response(response, expected_lease_id=validated_lease_id)`.
     5. On any non-`200`: `raise self._decode_refusal(response)` (**never** passing `pull_consumer_id`, so `408` is `RequestTimeoutError`, never `PullTimeoutError`).
     6. Docstring states never retried automatically; retrying `release` after `RequestTimeoutError` (`408`), a post-send `TransportError` or `TransportTimeoutError`, a `ProtocolError` (such as a proxy `502`/`504` after the service applied the release or a malformed `200` body), or `ClientClosedError` (in-flight client close) is not safe — if the first release already applied, a retry answers `409 lease_not_active` (`LeaseNotActiveError`) and `PocketFate` is lost; a late release applied before the service sweeps the lapse succeeds and reconciles the held set.
3. **`src/pachinko_client/__init__.py`**: imports and re-exports `PocketFate`, `ReleaseResult`, and `RenewResult` in `__all__` in existing sort order (36 -> 39 names).
4. **`src/pachinko_client/cli.py`**:
   - Zero new imports from `pachinko_client`, zero changes to `_DataOutcome` or `ERROR_EXIT_CODES`.
   - Adds `@app.command("renew")` (`ctx`, `lease_id` with `metavar="LEASE_ID"`, `consumer_id` with `metavar="CONSUMER_ID"`; 3 params: 3 pos / 0 kw-only): prints `{"expires_at": result.expires_at}` on stdout and exits `0` (`_DataOutcome.OK`).
   - Adds `@app.command("release")` (`ctx`, `lease_id` with `metavar="LEASE_ID"`, `consumer_id` with `metavar="CONSUMER_ID"`; 3 params: 3 pos / 0 kw-only): prints `{"pocket": result.pocket.value, "lease_id": result.lease_id.value}` on stdout and exits `0` (`_DataOutcome.OK`).
5. **Packaging smoke and docs:** `scripts/wheel_smoke.py`, `README.md`, `AGENTS.md`.

### New test files and cases mapped to ticket checkboxes

All HTTP test doubles use **Pact and `respx2` only** (no monkeypatched `httpx2`, no custom transports, no raw TCP listeners, no mocks). Every async test runs on both `asyncio` and `trio` via the shared `anyio_backend` fixture (no local `anyio_backend` parametrization, no `@pytest.mark.parametrize` with empty argument names, `tests/conftest.py` untouched). Every result assertion checks **whole-object equality** on `RenewResult` or `ReleaseResult`. New ids and prose obey `docs/terminology.md` ("consumer", never "worker") and avoid `typos`-flagged words (using `"é/日本語"` for non-ASCII cases).

1. **`tests/test_renew_release.py`** (Library checkboxes 1, 2, 3, 4; Contract/client checkboxes 2, 3, 4):
   - **Types, signatures & docstrings (Library 1, 2; Contract/client 4; DN4):**
     - `PocketFate`, `RenewResult`, and `ReleaseResult` are frozen, slotted, comparable; `PocketFate` inherits `StrEnum` with exact members `QUEUED == "queued"` and `IDLE == "idle"`; `RenewResult(expires_at=...)` and `ReleaseResult(pocket=..., lease_id=...)` match decision 0018 Section 5.
     - `inspect.signature` checks on `PachinkoClient.renew` and `PachinkoClient.release` (`["self", "lease_id", "consumer_id"]`, both positional-or-keyword with no defaults).
     - Docstring assertions: `RenewResult` and `PachinkoClient.renew` state `expires_at` is milliseconds since the Unix epoch on the service's anchored monotonic clock, not comparable with local wall time, and falls behind across a host suspend (and no automatic retry on `renew`); `PachinkoClient.release` states no automatic retry and explains that retrying after `408`, post-send transport failure, `ProtocolError`, or in-flight `ClientClosedError` can answer `lease_not_active` with `PocketFate` lost.
   - **Success paths, `LeaseId | str` input, exact JSON body, and extra fields (Library 1, 2, 3; Contract/client 3):**
     - `renew` with `LeaseId(VALID_UUIDV7)` and raw `str` `VALID_UUIDV7` (both owned and caller-supplied client, with and without base-URL path prefix): asserts `POST`, exact `request.url.raw_path` (`/leases/{lease_id}/renew`, or prefixed), exact decoded JSON body `{"consumer_id": ...}` with `type(decoded["consumer_id"]) is str` (including unencoded special characters `"consumer/1 %"` and non-ASCII `"é/日本語"`), whole-object equality `result == RenewResult(expires_at=...)` (also covering `expires_at=0`, extra unknown JSON fields ignored on `200`, and hostile `Content-Type` charsets `latin-1`/`utf-16`/`hex` carrying valid UTF-8 JSON bytes).
     - `release` with `LeaseId(VALID_UUIDV7)` and raw `str` `VALID_UUIDV7` (owned and caller-supplied client, with and without base-URL path prefix), for both `"queued"` (`PocketFate.QUEUED`) and `"idle"` (`PocketFate.IDLE`): asserts `POST`, exact `raw_path`, exact decoded JSON body `{"consumer_id": ...}` (including unencoded special/non-ASCII chars), whole-object equality `result == ReleaseResult(pocket=..., lease_id=LeaseId(VALID_UUIDV7))` (extra unknown JSON fields ignored on `200`, hostile `Content-Type` charsets decoded strictly as UTF-8).
     - Compatibility with ticket 05's `Batch.lease_id`: verify `renew` and `release` accept `Batch.lease_id` directly (for both UUIDv7 and well-formed non-v7 UUID shapes).
   - **Lifecycle-before-validation check (Library 3, 4):**
     - Unentered `NEW` client, exited `CLOSED` client, and closed caller-supplied `httpx2.AsyncClient` calling `renew("not-a-uuid", "")`, `renew(VALID_UUIDV7, "\ud800")`, `release("not-a-uuid", "")`, and `release(VALID_UUIDV7, "\ud800")` raise `ClientClosedError` (never `InvalidArgumentError`) with 0 requests sent.
   - **Malformed `lease_id`, non-v7 UUIDv4, and invalid `consumer_id` (Library 3; Contract/client 2, matching ticket 06 bullets):**
     - On both `renew` and `release`: malformed `lease_id` inputs — empty `""`, upper-case UUID, mixed-case UUID, unhyphenated 32-hex UUID, non-hex 36-char string, short/long string, trailing newline `f"{VALID_UUIDV7}\n"`, slash/path-traversal (`"../other"`, `"a/b"`), and non-`str` (`123`, `None`) — raise `InvalidArgumentError` before sending (`respx2_router.calls.call_count == 0`).
     - On both `renew` and `release`: well-formed lower-case hyphenated non-v7 UUID (`VALID_UUIDV4 = "550e8400-e29b-41d4-a716-446655440000"`, passed as both `str` and `LeaseId(VALID_UUIDV4)`) is sent on the wire to exact `/leases/{VALID_UUIDV4}/renew` or `/release` and maps a `respx2` `409 lease_not_active` response to `LeaseNotActiveError` (exact 1 `POST`, `respx2_router.calls.call_count == 1`).
     - On both `renew` and `release`: invalid `consumer_id` (`""`, lone surrogate `"\ud800"`, non-`str` `123` / `None`) raises `InvalidArgumentError` before sending (`call_count == 0`).
   - **Fail-closed protocol handling on `200` and non-`200` (Library 1, 2; Contract/client 4; DA2, DN5):**
     - Every error case asserts **exact 1 `POST`** (`respx2_router.calls.call_count == 1` and `respx2_router.calls[0].request.method == "POST"`, DA2).
     - `renew` malformed `200` matrix: missing `expires_at`, negative `expires_at` (`-1`), `bool` (`True`, `False`), float (`1.5`), string (`"1700000000000"`), `null`, empty `200` body, non-JSON, non-object JSON (`[]`, `123`), non-UTF-8 bytes, `NaN`/`Infinity`/`-Infinity` -> `ProtocolError(status_code=200)`, 1 `POST`.
     - `release` malformed `200` matrix (0018 Section 1 and Section 5):
       - pre-T51 reply omitting `lease_id` (`{"pocket": "queued"}`, `{"pocket": "idle"}`) -> `ProtocolError(status_code=200)`, 1 `POST`;
       - missing `pocket` (`{"lease_id": VALID_UUIDV7}`) -> `ProtocolError(status_code=200)`, 1 `POST`;
       - unknown or non-string `pocket` (`"parked"`, `"leased"`, `"active"`, `""`, `123`, `None`) -> `ProtocolError(status_code=200)`, 1 `POST`;
       - malformed `lease_id` in reply (empty `""`, upper-case, unhyphenated, non-hex, trailing newline, non-`str` `123`/`None`) -> `ProtocolError(status_code=200)`, 1 `POST`;
       - mismatched `lease_id` in reply (different valid UUIDv7 `"01960c90-7c4e-7b2a-9a1b-ffffffffffff"` != requested `VALID_UUIDV7`) -> `ProtocolError(status_code=200)`, 1 `POST`;
       - empty `200` body, non-JSON, non-object JSON, non-UTF-8 bytes, `NaN`/`Infinity`/`-Infinity` -> `ProtocolError(status_code=200)`, 1 `POST`.
     - Unexpected HTTP statuses on both `renew` and `release`: `201`, `204`, `307` (asserts `follow_redirects=False`), empty `404`, `414`, `500`, proxy `502` -> `ProtocolError(status_code=...)`, 1 `POST`.
     - Unknown refusal code (e.g. `409 {"error": "future_code", "message": "x"}`) and known refusal code at the wrong HTTP status (e.g. `400 {"error": "lease_not_active", "message": "x"}`) on both `renew` and `release` -> `ProtocolError`, 1 `POST` (DN5).
     - Release ambiguous-first-answer sequence tests (DA2): `respx2` `side_effect` returning (a) proxy `502` then `409 lease_not_active`, and (b) malformed `200` (`{"pocket": "queued"}` missing `lease_id`) then `409 lease_not_active` -> `release` raises `ProtocolError` after exact 1 `POST` (never consuming the queued `409`).
   - **Refusals, `408` no-retry, transport errors, in-flight cancellation, in-flight client close, and ticket 09 error discrimination (Library 3, 4; Contract/client 4; DA1, DA2):**
     - Documented refusals on both `renew` and `release`: `400 bad_request` -> `BadRequestError`, `409 lease_not_active` -> `LeaseNotActiveError`, `403 lease_not_yours` -> `LeaseNotYoursError`, `413 body_too_large` -> `BodyTooLargeError`, `408 request_timeout` -> exact `RequestTimeoutError` (asserts `type(err) is RequestTimeoutError` and `not isinstance(err, PullTimeoutError)`), `503 not_ready` -> `NotReadyError`, plus remaining 11-row refusals (`404 record_not_held`, `409 mark_conflict`, `409 equal_rank`, `413 too_many_rows`, `413 payload_too_large`), asserting exact 1 `POST`, verbatim `message`, `code`, and `status_code`.
     - Transport errors on both `renew` and `release`: `httpx2.ConnectError` -> `TransportError`, `httpx2.ReadError` -> `TransportError`, `httpx2.ReadTimeout` -> `TransportTimeoutError`, `httpx2.WriteTimeout` -> `TransportTimeoutError`, asserting exact 1 `POST` (never retried) and `__cause__` chained.
     - In-flight cancellation propagation on both `renew` and `release` across both backends (DA1): async `respx2` `side_effect` increments its own `attempts` counter, sets a `started` `anyio.Event`, runs `with anyio.move_on_after(1): await anyio.sleep_forever()` inside `try / except anyio.get_cancelled_exc_class()` recording `cancelled = True` and re-raising, and after the bound returns a normal `200`; the test starts the call in a task group, awaits `started`, cancels `tg.cancel_scope`, and asserts `attempts == 1`, `cancelled is True`, and `finished is False`.
     - In-flight client close on both `renew` and `release` (owned and caller-supplied clients, closing client inside a `respx2` side effect before raising `httpx2.ReadError` / `RuntimeError`) -> `ClientClosedError` (chained `__cause__`), exact 1 `POST`.
     - Ticket 09 helper discrimination check: verifies on both `renew` and `release` that non-408 refusals (`LeaseNotActiveError`, `LeaseNotYoursError`, `NotReadyError`), `408` (`RequestTimeoutError`, subclass of `RefusalError` and not `PullTimeoutError` / `TransportError`), transport errors (`TransportError` / `TransportTimeoutError`, not `RefusalError`), `ProtocolError` (not `RefusalError` / `TransportError`), and `ClientClosedError` (not `RefusalError` / `TransportError`) are cleanly distinguished via `isinstance(...)` without inspecting strings.
2. **`tests/test_pact_renew_release.py`** (Contract/client checkbox 1; Done fail-then-pass proof; DN2):
   - All 7 Pact V4 interactions run through real `PachinkoClient` on both `asyncio` and `trio` via `pact_server: PactHarness` (unique descriptions and `.given(...)` provider states, writing into `/pacts/pachinko-client-pachinko.json`):
     1. `POST /leases/{VALID_UUIDV7}/renew` (`{"consumer_id": "consumer-1"}`) -> `200 {"expires_at": EXPIRES_AT}`; asserts `RenewResult(expires_at=EXPIRES_AT)`.
     2. `POST /leases/{VALID_UUIDV7}/release` (`{"consumer_id": "consumer-1"}`) -> `200 {"pocket": "queued", "lease_id": VALID_UUIDV7}` (post-T51 per decision 0018); asserts `ReleaseResult(pocket=PocketFate.QUEUED, lease_id=LeaseId(VALID_UUIDV7))`. Also serves as the Done fail-then-pass proof when `consumer_id` is omitted from the body.
     3. `POST /leases/{VALID_UUIDV7}/release` (`{"consumer_id": "consumer-1"}`) -> `200 {"pocket": "idle", "lease_id": VALID_UUIDV7}` (post-T51 per decision 0018); asserts `ReleaseResult(pocket=PocketFate.IDLE, lease_id=LeaseId(VALID_UUIDV7))`.
     4. `POST /leases/{VALID_UUIDV7}/renew` (`{"consumer_id": "consumer-1"}`) -> `409 {"error": "lease_not_active", "message": match.type(example_message)}`; asserts `LeaseNotActiveError`, `status_code == 409`, `code == "lease_not_active"`, and `message == example_message` (DN2).
     5. `POST /leases/{VALID_UUIDV7}/renew` (`{"consumer_id": "consumer-2"}`) -> `403 {"error": "lease_not_yours", "message": match.type(example_message)}`; asserts `LeaseNotYoursError`, `status_code == 403`, `code == "lease_not_yours"`, and `message == example_message` (DN2).
     6. `POST /leases/{VALID_UUIDV7}/release` (`{"consumer_id": "consumer-1"}`) -> `409 {"error": "lease_not_active", "message": match.type(example_message)}`; asserts `LeaseNotActiveError`, `status_code == 409`, `code == "lease_not_active"`, and `message == example_message` (DN2).
     7. `POST /leases/{VALID_UUIDV7}/release` (`{"consumer_id": "consumer-2"}`) -> `403 {"error": "lease_not_yours", "message": match.type(example_message)}`; asserts `LeaseNotYoursError`, `status_code == 403`, `code == "lease_not_yours"`, and `message == example_message` (DN2).
3. **`tests/test_cli_renew_release.py`** (CLI checkbox 1; DN3):
   - Uses the autouse `plain_help_output` fixture (setting `rich_utils.FORCE_TERMINAL = False` and `rich_utils.MAX_WIDTH = HELP_WIDTH`) and fixed-width `_runner()` (`CliRunner(env={"COLUMNS": "200", "TERMINAL_WIDTH": "200"})`) with `prog_name="pachinko-client"` matching `tests/test_cli_pull.py` (DN3).
   - `renew LEASE_ID CONSUMER_ID`: exit `0`, empty stderr, exact single-line UTF-8 stdout JSON `{"expires_at": <int>}`, asserts `POST /leases/{lease_id}/renew` and exact decoded body `{"consumer_id": ...}` (including unencoded special chars in `consumer_id`).
   - `release LEASE_ID CONSUMER_ID` (`queued` and `idle`): exit `0`, empty stderr, exact stdout JSON `{"pocket": "queued"|"idle", "lease_id": "<uuid>"}`, asserts `POST /leases/{lease_id}/release` and exact decoded body `{"consumer_id": ...}`.
   - Client-side validation errors on both `renew` and `release` (malformed `lease_id`, empty `consumer_id`, missing `--base-url` with `PACHINKO_BASE_URL` cleared): exit `2`, empty stdout, stderr JSON `{"error": "invalid_argument", "message": ...}`, 0 requests.
   - Well-formed non-v7 UUIDv4 on both `renew` and `release`: sent on wire, `409 lease_not_active` -> exit `22`, empty stdout, stderr JSON `{"error": "lease_not_active", "status_code": 409, "message": ...}`.
   - Every refusal class on both `renew` and `release` (`400 bad_request` -> `20`, `409 equal_rank` -> `21`, `409 lease_not_active` -> `22`, `403 lease_not_yours` -> `23`, `404 record_not_held` -> `24`, `409 mark_conflict` -> `25`, `413 too_many_rows` -> `26`, `413 payload_too_large` -> `27`, `413 body_too_large` -> `28`, `503 not_ready` -> `29`, `408 request_timeout` -> `30` — asserts NOT `31` and no `"consumer_id"` key).
   - Transport error (`10`), transport timeout (`11`), and protocol error (`12`, including pre-T51 release reply missing `lease_id` and mismatched `lease_id`) on both `renew` and `release`.
   - `renew --help` and `release --help`: exit `0`, empty stderr, explicitly asserts `Usage: pachinko-client {command} [OPTIONS] {LEASE_ID} {CONSUMER_ID}`, asserts `"LEASE_ID"` and `"CONSUMER_ID"` metavars appear and `"lease_id"` / `"consumer_id"` do not appear.
   - Usage errors (missing `LEASE_ID`, missing `CONSUMER_ID` on each command): exit `2`, empty stdout, asserts usage line and exact missing-argument reason (`Missing argument 'LEASE_ID'.` / `Missing argument 'CONSUMER_ID'.`), 0 requests.
4. **Updated shared test files:** `tests/test_api.py`, `tests/test_cli.py`, and `tests/test_wheel_smoke.py` (as inventoried above).

### Inline snapshots (decision 0020)

Every ordinary assertion comes first, with an empty `snapshot()` placed beside it using [`tests/snapshot_views.py`](../../../tests/snapshot_views.py) (`cli_transcript`, `request_view`, `error_view`, `case_name`). Snapshot contents are never written or edited by hand (`MANAGER TO RUN` `just snapshots`). While `snapshot()` placeholders remain empty before the manager runs `just snapshots`, a plain `pytest` run passes every test body and reports `'your snapshot is missing one value'` as a teardown `ERROR`, and the two root-help tests in `tests/test_cli.py` fail on their old snapshots: those are the only non-green results allowed (DN1):

- **`tests/test_cli_renew_release.py`:** a transcript of every command run, including `renew --help`, `release --help`, and missing-argument usage errors.
- **`tests/test_renew_release.py`:** requests sent, decoded results, and error views (class, message, fields, and cause).
- **`tests/test_cli.py`:** the two existing root-help snapshots gain the `renew` and `release` command rows via `MANAGER TO RUN` `just snapshots`.
- **Left out:** Pact tests (`tests/test_pact_renew_release.py`), in-flight cancellation tests, and the type-shape, signature, and docstring tests.

### Order of red-green steps (Phase 2)

1. **Public types & exports:**
   - Update `tests/test_api.py` (`EXPECTED_PUBLIC_ALL`, 39 names) and write type/enum/immutability/signature/docstring tests in `tests/test_renew_release.py` (red).
   - Add `PocketFate`, `RenewResult`, and `ReleaseResult` to `src/pachinko_client/_types.py` and re-export in `src/pachinko_client/__init__.py` (green).
2. **`PachinkoClient.renew` and `PachinkoClient.release`:**
   - Write the full `respx2` suites in `tests/test_renew_release.py` (success with `LeaseId | str` and owned/supplied clients with/without path prefix, exact `{"consumer_id": ...}` body with unencoded special/non-ASCII chars, extra `200` fields, hostile `Content-Type` charsets, `Batch.lease_id` compatibility, lifecycle-before-validation, malformed `lease_id` matrix -> 0 calls, UUIDv4 -> sent + `409 lease_not_active`, invalid `consumer_id` -> 0 calls, malformed `200` matrices including pre-T51 missing `lease_id`, mismatched `lease_id`, and missing/non-string/unknown `pocket`, unexpected HTTP statuses, unknown refusal code and status-mismatched refusal code -> `ProtocolError`, release ambiguous-first-answer sequence tests (`502` and malformed `200` followed by queued `409`), exact 1 `POST` on every error case, all refusals with `408` -> `RequestTimeoutError` not `PullTimeoutError` and no retry, transport errors with no retry, in-flight cancellation propagation on both backends, in-flight client close -> `ClientClosedError`, ticket 09 error-discrimination checks, plus empty `snapshot()` placeholders) (red).
   - Implement `_decode_renew_response`, `_decode_release_response`, `PachinkoClient.renew`, and `PachinkoClient.release` in `src/pachinko_client/_client.py`, reusing ticket 03 seams without forking (green).
3. **Pact consumer contracts:**
   - Add `tests/test_pact_renew_release.py` with all 7 Pact V4 interactions through real `PachinkoClient` on both `asyncio` and `trio`, using `match.type(example_message)` on refusals and asserting `status_code`, `code`, and `message` (red -> green).
4. **CLI `renew` and `release` commands:**
   - Write `tests/test_cli_renew_release.py` (using autouse `plain_help_output`, fixed-width `_runner()`, `prog_name="pachinko-client"`, success JSON, all refusal exit codes including `408` -> `30`, transport/protocol/invalid-argument exit codes, `renew --help` / `release --help` explicit `LEASE_ID` and `CONSUMER_ID` metavar assertions, missing-argument usage errors, plus empty `snapshot()` placeholders) and add `"renew"` / `"release"` to token checks in `tests/test_cli.py` (red).
   - Implement `renew` and `release` commands in `src/pachinko_client/cli.py` with explicit `metavar="LEASE_ID"` and `metavar="CONSUMER_ID"`, zero new imports from `pachinko_client`, and zero edits to `ERROR_EXIT_CODES` (green).
5. **Wheel smoke and docs:**
   - Update `tests/test_wheel_smoke.py` (`help_line` in both stub wheels) (red).
   - Update `scripts/wheel_smoke.py` (`EXPECTED_PUBLIC_ALL` 39 names, `required_help_tokens` adding `"renew"` and `"release"`), `README.md`, and `AGENTS.md` (green).
6. **Verification, manager-owned finish, and hand-back:**
   - **Builder local checks:** run available local checks (`pytest`, `mypy`, `ruff`), confirming the only non-green pytest outcomes are the empty-`snapshot()` teardown `ERROR`s (`'your snapshot is missing one value'`) and the two old root-help snapshots in `tests/test_cli.py`, verify clean diff and zero forbidden suppressions or config weakening, tick only the builder-verified Library, Contract/client, and CLI checkboxes (recording each decision 0018 override with a note, leaving the Done boxes for `just check`, the reviews, rebase/merge, and the fail-then-pass proof unticked for the manager per DN1), and draft `## Hand-back` with:
     - **Review table** recording all eight Phase 1 design findings (DA1, DA2, DN1–DN6) with their fixing commits;
     - **Overridden checkboxes** (Library checkbox 2 and Contract/client checkbox 1 release bullets 2 and 3, per decision 0018 Section 1 and Section 5);
     - **Wire facts** with `http-api.md` sections at `2df967e`, plus **Risks** naming upstream files and sections for facts not stated in `http-api.md` (`docs/decisions/0026-clock-model.md`, "Open point 7: the source"; `docs/project/terminology.md`, "The domain" — "Lease" and "Pocket fate" rows);
     - **Spec divergence** (`docs/specs/renew_release.allium`, commits `90ef409` and `1e9c36d`);
     - `MANAGER TO RUN` placeholders for `just snapshots`, `just spec-gate`, `just check`, and the fail-then-pass proof (the release Pact interaction failing when the client omits `consumer_id` from the body, then passing).
   - **Manager-owned finish (`MANAGER TO RUN`, DN1 order):**
     1. Bring in current `main` first (if sibling tickets 06 or 08 landed).
     2. Run `just snapshots` to populate the empty `snapshot()` placeholders in `tests/test_renew_release.py` and `tests/test_cli_renew_release.py` and refresh the two root-help snapshots in `tests/test_cli.py`.
     3. Run `just spec-gate` and `just check` (worktree unchanged).
     4. Run and quote the fail-then-pass proof: the release Pact interaction failing when the client omits `consumer_id` from the body, then passing.
     5. Run the `handback` adversarial reviews (Astra + Neon) and code review; builder fixes or rebuts every finding and records every disposition in `## Hand-back`.

## Hand-back

### Review table

| ID | Reviewer | Moment | Finding | Disposition |
| --- | --- | --- | --- | --- |
| DA1 | Astra | design | Add a test on both backends, for `renew` and `release`, that cancels an in-flight request via an async `respx2` `side_effect` (counting `attempts` itself, setting a `started` `anyio.Event`, bounding `sleep_forever()` inside `move_on_after(1)` and recording cancellation before re-raising) and proves cancellation propagates, `attempts == 1`, and the call never returns. | fixed in `025dc0f` (test plan) and `51f3103` (`test_inflight_cancellation_propagates_with_single_attempt` in `tests/test_renew_release.py`, using `respx2.MockRouter(assert_all_called=False, assert_all_mocked=True)` because `respx2` leaves `call_count == 0` for a cancelled call) |
| DA2 | Astra | design | Assert exact 1 `POST` on every error case (malformed `200`s, unexpected statuses, refusals, transport errors), and add a `release` sequence test where an ambiguous first answer (`502` or malformed `200`) followed by a queued `409 lease_not_active` raises `ProtocolError` after 1 `POST`. | fixed in `025dc0f` (test plan) and `51f3103` (`_assert_single_post` across every error test and `test_release_ambiguous_first_answer_never_retries_into_queued_409` in `tests/test_renew_release.py`) |
| DN1 | Neon | design | Fix finish order (`main` merged in first, then `just snapshots`, then `just check`); state in the plan that empty `snapshot()` teardown `ERROR`s and the two old root-help snapshots in `tests/test_cli.py` are the only non-green pytest outcomes allowed; leave Done boxes for `just check`, the reviews, and the fail-then-pass proof unticked for the manager. | fixed in `025dc0f` (test plan) and this hand-back commit (manager-owned Done boxes left unticked) |
| DN2 | Neon | design | Pact refusal replies must use `match.type(example_message)` for `message` (as in `tests/test_publish_pact.py`) and assert `status_code`, `code`, and `message`, not only the exception class. | fixed in `025dc0f` (test plan) and `8131ff3` (all four refusal interactions in `tests/test_pact_renew_release.py`) |
| DN3 | Neon | design | `tests/test_cli_renew_release.py` needs the autouse `plain_help_output` fixture and fixed-width `_runner()` from `tests/test_cli_pull.py`, with `prog_name="pachinko-client"`. | fixed in `025dc0f` (test plan) and `74ca2a0` (`tests/test_cli_renew_release.py`) |
| DN4 | Neon | design | Add `inspect.signature` checks for `renew` and `release` (as `tests/test_pull.py` has for `pull`) and assert the host-suspend caveat in `RenewResult` and `renew` docstrings. | fixed in `025dc0f` (test plan), `68dc913` (`RenewResult` docstring), and `51f3103` (`PachinkoClient.renew` docstring plus `test_renew_and_release_signatures_require_lease_id_and_consumer_id` and `test_renew_result_and_renew_docstrings_document_clock_suspend_and_no_retry` in `tests/test_renew_release.py`) |
| DN5 | Neon | design | Add an unknown refusal code and a known refusal code at the wrong HTTP status on both `renew` and `release`, each raising `ProtocolError`. | fixed in `025dc0f` (test plan) and `51f3103` (`unknown-refusal-code` and `known-code-wrong-status` rows in `test_unexpected_status_and_invalid_refusals_raise_protocol_error` in `tests/test_renew_release.py`) |
| DN6 | Neon | design | `ReleaseWireContract` in `docs/specs/renew_release.allium` should state the same input rules as `RenewWireContract` and name missing or non-string `pocket` as `ProtocolError`. | fixed in `1e9c36d` (`docs/specs/renew_release.allium`) and `025dc0f` (test plan) |
| HA1 | Astra | handback | `release` raises a mismatched `lease_id` `ProtocolError` after a successful release when the caller passes an instance of a `LeaseId` subclass, because dataclass equality requires the same class; compare `.value` in `_decode_release_response`, leave `coerce_lease_id` alone, and add a both-backends test with a `LeaseId` subclass for `release` and `renew`. | fixed in `3f85f23` (`_decode_release_response` in `src/pachinko_client/_client.py` compares `returned_lease_id.value != expected_lease_id.value`, and `test_renew_and_release_accept_lease_id_subclass` in `tests/test_renew_release.py` failed red before the fix and passes on both `asyncio` and `trio`, asserting a plain `LeaseId` on `ReleaseResult`) |
| CR1 | code review | handback | Same `LeaseId` subclass equality bug in `_decode_release_response` as HA1. | fixed in `3f85f23` (same fix and both-backends regression test as HA1) |
| HN1 | Neon | handback | In `tests/test_pact_renew_release.py`, the `idle` provider state `'with all records settled'` is too weak because a queued or deferred record still yields `queued`; state that every held record is acked and the pocket has no queued or deferred records, and make the `queued` state equally exact (an unsettled held record). | fixed in `3f85f23` (`tests/test_pact_renew_release.py` updated `.given(...)` for both `queued` and `idle` release interactions) |
| M1 | manager | handback | Invalid-argument and malformed-`200` tests asserted class/code without asserting the reason outside inline snapshots; assert the reason in the library malformed-`lease_id`, invalid-`consumer_id`, and malformed-`200` tests (each case asserting the field or check it is named after) and for all four inputs in the CLI invalid-argument test, without editing snapshots. | fixed in `3f85f23` (`tests/test_renew_release.py` and `tests/test_cli_renew_release.py` assert exact reason messages and chained causes alongside the untouched snapshots) |
| — | Astra, Neon | handback, round 2 (`fb20408..a640cff`) | No findings. | — |
| — | Astra, Neon | handback, round 3 (merge `8ae2fdc` only) | No findings. | — |
| M2 | manager | handback, after the merge of `main` | In `tests/test_pact_renew_release.py`, `test_pact_renew_returns_expires_at` pins the literal `EXPIRES_AT` in the `200` response body, which would fail provider verification because the service computes `expires_at` from its clock; use `match.int(EXPIRES_AT)` as `tests/test_pact_ack_nack.py` does while keeping the exact `RenewResult` assertion and leaving the two release bodies exact. | fixed in `c478101` (`tests/test_pact_renew_release.py` uses `match.int(EXPIRES_AT)` in `test_pact_renew_returns_expires_at` and keeps `assert result == RenewResult(expires_at=EXPIRES_AT)`) |
| — | Astra, Neon | handback, round 4 (`438ae7c..482a9ec`, the M2 fix) | No findings. | — |

### Overridden checkboxes (decision 0018 re-pin at `2df967e`)

Under `.scratch/mvp-client/README.md`'s precedence rule, [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) (Section 1 "Ticket checkboxes overridden by the re-pin" and Section 5 "Post-T51 required shapes", pin `2df967e4149c31a71b515d55093835d84905494e`) overrides this ticket's stale pre-T51 release text:

- **Library checkbox 2:** `release` answers `200 {"pocket": "queued" | "idle", "lease_id": "<uuidv7>"}`. `lease_id` is required (not an extra field), is returned on `ReleaseResult(pocket: PocketFate, lease_id: LeaseId)`, and must equal the requested `lease_id`. Pre-T51 replies omitting `lease_id`, malformed or mismatched `lease_id` values, and missing, non-string, or unknown `pocket` values all fail closed with `ProtocolError`, while extra unknown JSON fields on `200` are ignored.
- **Contract and client tests checkbox 1 (release bullets 2 and 3):** Pact release interactions for both `queued` and `idle` include `"lease_id"` in the `200` JSON body.
- `renew` is unchanged between `6778e9b` and `2df967e`. Neither decision `0018` nor decision `0019` was edited.

### Gate and fail-then-pass evidence

- **`just check` after merging `main` (manager):** exit 0 at `482a9ec`, which has the merge and the M2 fix, worktree unchanged: `2195 passed in 246.47s`, total coverage `99.04%`, spec gate 0 errors and 0 warnings, wheel smoke verified. It also passed at the merge itself, `8ae2fdc` (`2195 passed`). The commit after `482a9ec` changes this ticket only.
- **`just snapshots` after merging `main` (manager):** exit 0 before the merge was committed, with an empty diff.
- **`just check` before the merge (manager):** exit 0 at `a640cff`, worktree unchanged: `1763 passed in 222.56s`, total coverage `99.01%`, wheel smoke verified. It also passed at `4c71a75` (`1417 passed`) and at `fb20408` (`1761 passed`). The baseline at `59830b1` was `1417 passed`. The commits after `3f85f23` change this ticket only.
- **`just spec-gate` (manager, inside `just check` at `a640cff`):** `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`.
- **`just snapshots` (manager):** exit 0 on `4182371`, committed as `fb20408`. It filled the empty snapshots in the two new test files and added the `renew` and `release` lines to the two root-help snapshots in `tests/test_cli.py`. It changed nothing else. The manager read the recorded output against decision 0018.
- **Local builder checks run on `39c0b05` (Python 3.12.3 `.venv` synced from `uv.lock`):**
  - `.venv/bin/python scripts/spec_gate.py`: `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`
  - `.venv/bin/ruff check src tests scripts`, `.venv/bin/ruff format --check src tests scripts`, `.venv/bin/python scripts/check_py_lint.py`: exited `0` (55 files formatted, all checks passed).
  - `.venv/bin/mypy src tests scripts`, `.venv/bin/python scripts/check_py_typecheck.py`: exited `0` (`Success: no issues found in 55 source files`).
  - `.venv/bin/tach check`, `.venv/bin/tach check-external`, `.venv/bin/python scripts/check_boundaries.py`: exited `0` (zero edits to `tach.toml`, `docs/boundaries.md`, or `tests/test_boundaries.py`).
  - `.venv/bin/python scripts/check_toml.py`, `.venv/bin/python scripts/secret_scan.py`, `.venv/bin/python scripts/check_lockfile.py`, `.venv/bin/python scripts/wheel_smoke.py`: all exited `0`.
  - Targeted suites: `tests/test_api.py` (`7 passed`), `tests/test_pact_renew_release.py` (`14 passed` on both `asyncio` and `trio`), `tests/test_wheel_smoke.py -k "not just"` (`30 passed`), `tests/test_boundaries.py -k "not just and not prek"` (`38 passed, 3 deselected`), `tests/test_renew_release.py` (`292 passed`, only empty-`snapshot()` teardown `ERROR`s), `tests/test_cli_renew_release.py` (`38 passed`, only empty-`snapshot()` teardown `ERROR`s), `tests/test_cli.py` (`12 passed`, only the 2 old root-help snapshots failed).
  - Coverage on all new code in `src/pachinko_client/__init__.py`, `_types.py` (lines 146–170), `_client.py` (lines 144–165, 630–688), and `cli.py` (lines 438–480): `100.00%` line and branch coverage.
  - Full non-`just`/non-`prek` pytest run (`.venv/bin/pytest -k "not just and not prek"`): `1739 passed`; the only non-green outcomes were the 2 old root-help snapshots in `tests/test_cli.py`, the 318 empty-`snapshot()` teardown `ERROR`s (`280` in `tests/test_renew_release.py` + `38` in `tests/test_cli_renew_release.py`), and 6 sandbox-only tests in `tests/test_check_runner.py` (1) and `tests/test_hooks.py` (5) whose names do not contain `just`/`prek` but call `_just_bin()` / `_init_full_repo_for_gate` (no `just` installed in builder sandbox).

#### Fail-then-pass proof

Run by the manager in a scratch clone with its own environment.

1. **`consumer_id` in the release body.** Tests: `tests/test_pact_renew_release.py`, 14 in all (seven interactions on `asyncio` and `trio`).
   - `a640cff` with `release` sending `{}` as its body: `8 failed, 6 passed, 8 errors`. The failures are the four release interactions, including `test_pact_release_returns_queued_and_lease_id`, on both backends. Each of the eight reports:

     ```text
     pact.error.MismatchesError: Mismatches:
       (1) Request mismatch: POST /leases/01960c90-7c4e-7b2a-9a1b-1234567890ab/release
         (1) Body mismatch: Expected a Map with keys [consumer_id] but received one with keys []
     ```

   - `a640cff` restored: `14 passed`.
2. **`LeaseId` subclass (HA1, CR1).** Test: `tests/test_renew_release.py::test_renew_and_release_accept_lease_id_subclass`.
   - `a640cff` with `_client.py` from `fb20408`: `2 failed`.

     ```text
     pachinko_client._errors.ProtocolError: Mismatched lease_id in HTTP 200 release response: expected '01960c90-7c4e-7b2a-9a1b-1234567890ab', got '01960c90-7c4e-7b2a-9a1b-1234567890ab'.
     ```

   - `a640cff` restored: `2 passed`.

#### Deliberate breakages (manager, at `fb20408`)

Each change was made alone in the scratch clone. The three ticket 07 test files (`344 passed` unchanged) then failed:

| Change to `_client.py` | Result |
| --- | --- |
| The returned `lease_id` is not compared with the requested one | `3 failed` |
| An empty `consumer_id` is replaced instead of refused | `10 failed` |
| `renew` passes `pull_consumer_id`, so a 408 becomes `PullTimeoutError` | failed in the refusal, error-type, and CLI exit-code tests |
| Lease requests run inside a shielded cancel scope | `4 failed`, all in the cancellation test, with no hang |
| `release` sends a second `POST` after a `ProtocolError` | `72 failed` |

### Wire facts and risks

Authoritative upstream pin: `BiscuitBin/pachinko`, branch `quint-spec`, commit `2df967e4149c31a71b515d55093835d84905494e` (`2df967e`, T51 landed; decision 0018 Section 1).

#### Wire facts from `docs/reference/http-api.md` at `2df967e`

| Wire fact | `http-api.md` section |
| --- | --- |
| `POST /leases/{lease_id}/renew` with exact JSON body `{"consumer_id": "..."}` answers `200 {"expires_at": <ms>}`; unknown fields in JSON request bodies are refused with `400 bad_request` naming the field (T54) | Routes |
| `POST /leases/{lease_id}/release` with exact JSON body `{"consumer_id": "..."}` answers `200 {"pocket": "queued", "lease_id": "<uuidv7>"}` or `{"pocket": "idle", "lease_id": "<uuidv7>"}` (post-T51); release ends the lease and reconciles the held set by each record's mark | Routes (table, `lease_id` paragraph, and lease-end paragraph) |
| `lease_id` is a 36-character hyphenated lower-case UUIDv7 (`8-4-4-4-12`), checked first on lease routes (`400 bad_request` for malformed shape; `409 lease_not_active` for well-formed non-v7 UUIDs such as UUIDv4) | Routes, Errors |
| Refusal check order on lease routes: (1) `400 bad_request`, (2) `409 lease_not_active`, (3) `403 lease_not_yours`; a refused action changes and extends nothing | Routes |
| Cross-cutting refusals and 11-row `(status_code, error)` refusal map with body `{"error": "<code>", "message": "<text>"}`, including `408 request_timeout`, `413 body_too_large`, and `503 not_ready` | Errors |
| Commands handed to the service owner before `408` or disconnect are not withdrawn; only publish promises safe retry after `408`; retrying an already-applied `release` answers `409 lease_not_active` and loses `PocketFate`, whereas retrying `renew` harmlessly extends the lease again | Routes, Request timeout, Shutdown |
| Late `renew` or `release` applied before the service sweeps a lapse succeeds; once the lapse is applied, lease routes answer `409 lease_not_active` | Routes |

#### Risks (facts not stated in `http-api.md`)

| Fact relied on | Upstream source and section | Risk and mitigation |
| --- | --- | --- |
| `expires_at` comes from an anchored monotonic clock carrying startup wall-clock error and falling behind true wall time across a host suspend | `docs/decisions/0026-clock-model.md`, "Open point 7: the source" | Not owned by `http-api.md`. Documented explicitly in `RenewResult` and `PachinkoClient.renew` docstrings (and verified by tests) so callers never compare `expires_at` against local wall time. |
| Canonical vocabulary for **Pocket fate** (`queued` vs `idle`) and **Lease** lifecycle (only pull, ack, nack, and renew extend a lease; release ends it) | `docs/project/terminology.md`, "The domain" ("Lease" and "Pocket fate" rows) | Vocabulary owned by `terminology.md` rather than repeated verbatim in `http-api.md`. Adopted verbatim as `PocketFate` (`QUEUED`, `IDLE`) and synced with `docs/terminology.md`. |

### Spec divergence

- **`docs/specs/renew_release.allium` (amended first in `90ef409` and `1e9c36d`):**
  - `90ef409`: Amended `@guarantee ReleaseWireContract` to also name `ProtocolError` (e.g. proxy `502`/`504` after an applied release or malformed `200` body) and in-flight `ClientClosedError` (maintainer ruling R1 of 2026-12-12) alongside `408` (`RequestTimeoutError`) and post-send `TransportError`/`TransportTimeoutError` as potentially hiding an applied release.
  - `1e9c36d` (DN6): Amended `@guarantee ReleaseWireContract` to state the same input rules as `RenewWireContract` (shape check without version or variant bits, percent-encoded `lease_id`, unencoded non-empty strict UTF-8 `consumer_id`, `InvalidArgumentError` before sending) and to name missing or non-string `pocket` values alongside unknown `pocket` values as failing closed with `ProtocolError`.
- Sibling spec files (`client.allium`, `wire.allium`, `helper.allium`, etc.) and accepted decision records `0018` and `0019` were not edited.

### Status of README's "Ruled, not landed" items for ticket 07

- **T51 (`release` carrying `lease_id`):** **Already landed** at `2df967e` (PR #93) and absorbed in this ticket (`ReleaseResult(pocket, lease_id)` requires matching `lease_id`; pre-T51 replies omitting `lease_id` fail closed with `ProtocolError`).
- **T46 (`nothing_claimed` on `pull`), T48 (signed 64-bit rank bound), T52 (named refusals, no wire change), and T60 (`PUT /records/{*name}`, key rules, `pocket_key` on `ack`/`nack`):** Still unlanded; **change nothing on `renew` or `release`**.

### Known limits

- **Dash-prefixed `CONSUMER_ID`:** as on `pull` and `lease`, a consumer id that starts with `-` is read as an option unless `--` comes first. The manager ran both commands at `8ae2fdc`: `release LEASE_ID --help` prints help, exits 0 and sends nothing; `release LEASE_ID -c1` exits 2; `release -- LEASE_ID -c1` is sent. `renew` does the same. Ticket 06 documents `--` in the help of `ack` and `nack`, and leaves the other commands to the maintainer or ticket 10. This ticket leaves `renew` and `release` with that group.

### Process notes

- **Maintainer rulings:** none were needed. No finding was structural, and none touched decision 0018 or 0019.
- **Reviews:** `design` at `4c71a75` by Astra and Neon; `handback` at `fb20408` by Astra, Neon, and the `code-review` skill; `handback` round 2 over `fb20408..a640cff`, round 3 over the merge `8ae2fdc`, and round 4 over `438ae7c..482a9ec`, each by Astra and Neon. The worktree was unchanged after each Astra and Neon run.
- **Neon at `fb20408` came back empty once.** Headless mode denied it a shell command. The README's one re-run used the form with no shell commands and the diff supplied as a file, and it produced HN1. Round 2 used that form from the start. Neon therefore read files but ran no commands in those two reviews.
- **`main`:** ticket 06 merged as `ea7d7e5` while this pull request was open. The manager brought it in by merge (`8ae2fdc`), not rebase, because the brief rules out a force-push. The conflicts were additions at the same places, in `AGENTS.md`, `README.md`, `scripts/wheel_smoke.py`, `_client.py`, `_types.py`, `cli.py`, `tests/test_cli.py`, and `tests/test_wheel_smoke.py`. Both tickets' entries are kept, `ack` and `nack` first. Two places that Git merged cleanly also needed `renew` and `release`: ticket 06's `_has_command_row` control in `tests/test_cli.py`, and the fake help text in `test_smoke_fails_when_help_lists_nack_without_ack`. If ticket 08 merges before this one, `main` comes in the same way again.
- **Reviews of the merge and of M2:** Neon used the form with no shell commands. Astra's sandbox could not run the tests. The manager's `just check` is the only test run of the merged code before CI.
- **Snapshots:** the manager generated and committed them (`fb20408`), because they have to come from real local runs. The builder wrote the assertions and the empty `snapshot()` calls.
- **For ticket 09:** `respx2` does not record a call that is cancelled in flight, so `call_count` stays 0 and a test must count attempts in its own side effect. `test_inflight_cancellation_propagates_with_single_attempt` shows the pattern.
- **Builder:** remote Antigravity agent, model `gemini-4-neon-high`, one session, no relaunch. No workspace trust prompt appeared.
- **Session name:** the manager renamed its Rex session by mistake at the start, and review runs renamed it twice more. The manager restored the name each time.
- **Authorization:** the maintainer authorized pushing this branch and opening its pull request on 2026-12-11.
