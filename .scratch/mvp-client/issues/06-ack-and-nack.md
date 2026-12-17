# 06: Ack and nack

**What to build:** A consumer can ack or nack a held record under its lease, from the library and from the CLI.

- **Library:** the ack and nack methods that decision 0018 names take a lease id, a consumer id and a record key, and a pocket key too if 0018's drift policy takes it ahead of T60.
- **CLI:** the ack and nack commands.

The wire at the pin (`http-api.md`, "Routes" and the paragraphs on marks and on the order of checks):

- **Requests:** `POST /leases/{lease_id}/ack` and `POST /leases/{lease_id}/nack`, each with the body `{"consumer_id": "...", "record_key": "..."}`. An unknown field in the body is refused with 400 `bad_request` naming it (T54), so the body holds exactly these two fields.
- **Answers:** 200 `{"outcome": "acked"}` or `{"outcome": "nacked"}`.
- **Repeats:** the first mark stands. A repeat answers as the first did and changes nothing but `expires_at`. The other mark is refused.
- **Refusals,** in check order:
  1. 400 `bad_request`, when the path's lease id is not a 36-character hyphenated lower-case UUID (`8-4-4-4-12`; checked first), or when the body is not the JSON the route takes;
  2. 409 `lease_not_active`, for a lease that ended or never existed. This includes an id of the right shape that is not a valid UUIDv7, such as a lower-case hyphenated UUIDv4;
  3. 403 `lease_not_yours`;
  4. 404 `record_not_held`;
  5. 409 `mark_conflict`.

  Two of these are 409s, so the client decodes by code, never by status alone. Like every route, these can also answer 413 `body_too_large`, 408 `request_timeout` and 503 `not_ready`.
- **Lease extension:** an ack or a nack moves `expires_at` to now plus the lease TTL. A refused action moves nothing.

Two ruled changes have not landed (`.scratch/mvp-client/README.md`, "Ruled, not landed"):

- T51 changes the answer to `{"expires_at": ...}`, the same for a first mark and a repeat, and drops `outcome`;
- T60 adds `pocket_key` to the ack and nack body. Whether it will be required, and what a missing or wrong one answers, are still open upstream. Until it lands, the pin refuses the field.

**Constraints:**

- Follow decision 0018 and the spec. Confirm or amend the ack and nack parts of `docs/specs/` first on this branch, and say so in the hand-back if they changed.
- The same structured-concurrency, no-mocks, library-boundary and positive-control rules as ticket 03 apply. Add to ticket 03's seams and do not fork them.
- Do not depend on or copy from biscuit-games-tooling. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 05 (Pull and read the lease)

**Status:** done

## Library

- [x] The ack and nack methods exist with the names and result types 0018 gives. They send the request above and decode both answers. *(Overridden by decision 0018 Section 1: decodes post-T51 `200 {"expires_at": <int>}` into `MarkResult(expires_at: int)`.)*
- [x] Each refusal reaches the caller as its own type or value (0018). The two 409 codes are told apart by code, with a test for each.
- [x] The lease id is sent as 0018 decided, opaque or shape-checked, and percent-encoded in the path by ticket 03's shared path-segment encoder. If it is shape-checked, a test shows that the check accepts every id ticket 05's batch type can hold.
- [x] An answer with an unknown `outcome`, or with `expires_at` in place of `outcome` (the T51 shape), is handled as 0018's drift policy says, with a test. *(Overridden by decision 0018 Section 1: T51 has landed, so `{"expires_at": <int>}` succeeds while pre-T51 `{"outcome": "acked" | "nacked"}` and unknown/malformed bodies fail closed with `ProtocolError`.)*
- [x] The request body is exactly `consumer_id` and `record_key`. A test asserts the decoded body equals that two-key object on each route, so that no extra field, `pocket_key` included, is sent before the wire takes it. The method signatures take a pocket key or not, as 0018's drift policy decided.

## Contract and client tests

- [x] Pact interactions through the real client, each with the provider state it needs *(sub-items 1–3 overridden by decision 0018 Section 1: `ack`, `nack`, and repeat `ack` expect post-T51 `200 {"expires_at": <int>}`)*:
  - ack answering `acked`;
  - nack answering `nacked`;
  - a repeat ack answering `acked`;
  - `lease_not_active`;
  - `lease_not_yours`;
  - `record_not_held`;
  - `mark_conflict`.
- [x] Malformed lease ids are handled as 0018 decided, with a test:
  - if the client checks the shape, a malformed id is refused before any request is sent, and the respx2 router records no call;
  - if the id is opaque, a respx2 route answers 400 `bad_request` and the client maps it;
  - an id of the right shape that is not a valid UUIDv7, such as a lower-case hyphenated UUIDv4: if 0018 does not check the version, it is sent, and a respx2 route answering 409 `lease_not_active` is mapped as that refusal; if 0018 checks the version too, it is refused before sending, and the respx2 router records no call. An upper-case or unhyphenated UUID is a wrong shape, answered 400, not 409.
- [x] respx2 tests cover a 408 that is not retried, and transport errors.

## CLI

- [x] The ack and nack commands print JSON and exit with the codes 0018 gives for each outcome and refusal class, with a test for each.
- [x] The interface controls are updated in the same change, and each stays an exact list:
  - `__all__`, and the exact `__all__` assertions in `tests/test_api.py` and `scripts/wheel_smoke.py`;
  - for each new name the CLI imports, `tach.toml` `expose`, its stated-exactly block (ticket 03), and the exact-imports assertion in `tests/test_boundaries.py`. A name only library callers use stays out of `expose`.
  - every new module in `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` in `scripts/wheel_smoke.py`.

## Done

- [x] `just check` passes
- [x] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [x] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Tickets 07 and 08 may land first. Re-run `just check`, then run the `handback` review, and fix or rebut each finding. *(`main` has not moved from `59830b1`, so there was nothing to bring in; it would come in by merge, not rebase, see DA4.)*
- [x] Fail-then-pass evidence in the hand-back: the Pact `mark_conflict` and `record_not_held` interactions written first and failing before the nack and ack methods exist, then passing. The repeat-ack test fails if the client treats a repeat as an error. *(The failing runs are the manager's, made after the fact in a scratch clone; `a86d6d7` holds the tests and the methods together, so the history does not show the order.)*
- [x] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections.

## Test plan

### Spec confirmation and amendment

Checked [`docs/specs/settle.allium`](../../../docs/specs/settle.allium) by eye against [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) (sections 1, 2, 3, 4, 5, 6, 7, 9, and 10), [decision 0019](../../../docs/decisions/0019-client-spec-layout-and-wire-imports.md), [docs/terminology.md](../../../docs/terminology.md), [`docs/specs/wire.allium`](../../../docs/specs/wire.allium), [`docs/specs/client.allium`](../../../docs/specs/client.allium), and maintainer ruling R1 of 2026-12-12 (ticket 03 hand-back, "Maintainer rulings"):

- **Upstream pin and overridden ticket 06 text:** `settle.allium` references pin `2df967e4149c31a71b515d55093835d84905494e` (`2df967e`, T51 landed; T46 and T60 unlanded), matching decision 0018 Section 1. Under `.scratch/mvp-client/README.md`'s precedence rule, decision 0018 overrides these stale passages in this ticket:
  - Wire summary lines 11–12 and 25: `ack` and `nack` each answer `200 {"expires_at": <int>}` (identical for a first mark and a repeat; repeats may even return the same `expires_at` within the same millisecond or when the clock sits behind `queue.latest`). Pre-T51 `{"outcome": "acked"}` and `{"outcome": "nacked"}` fail closed with `ProtocolError`.
  - Library bullets 1 and 4: `ack` and `nack` decode `{"expires_at": <int>}` into `MarkResult(expires_at: int)`; pre-T51 `{"outcome": "acked"}` / `{"outcome": "nacked"}` (and missing, negative, boolean, or non-integer `expires_at`) fail closed with `ProtocolError`.
  - Contract bullets 1–3: Pact interactions for `ack`, `nack`, and repeat `ack` expect `200 {"expires_at": <int>}`.
  - T60 has not landed: request bodies hold strictly `{"consumer_id": "...", "record_key": "..."}` and method signatures are `ack(lease_id, consumer_id, record_key)` and `nack(lease_id, consumer_id, record_key)` (no `pocket_key` anywhere).
  - Each overridden checkbox will be ticked in decision 0018's form with a note, and every override will be listed in the hand-back's spec section.
- **By-eye check of field names, enum values, invariants, surfaces, rules, and black-box functions (which `alliumpy 3.6.1.post1` does not check):**
  - Entity `MarkResult` (`expires_at: Integer`, `invariant NonNegativeMarkExpiry { expires_at >= 0 }`) matches decision 0018 Section 5 (`MarkResult(expires_at: int)`, distinct from `RenewResult`, anchored monotonic clock per upstream decision 0026).
  - Entities `AckCall` and `NackCall` (`session: client/PachinkoClient`, `lease_id: wire/LeaseId`, `consumer_id: String`, `record_key: String`, `result: MarkResult?`, `ack_state` / `nack_state: pending | succeeded | refused | failed`) enforce `NonEmptyAckConsumerId` / `NonEmptyNackConsumerId` (`consumer_id != ""`) while deliberately permitting `record_key = ""`.
  - `SettleLibrarySurface` (`facing caller: client/LibraryCaller`, `context session: client/PachinkoClient`, `exposes: session.base_url`, `provides` guards `session.state = open and (session.owns_http_client or not session.supplied_client_closed)` on `CallAck`, `RejectInvalidAckInput`, `CallNack`, and `RejectInvalidNackInput`) matches `client/PachinkoClient` fields and requires open-client lifecycle checks before argument validation.
  - `AckWireSurface`, `NackWireSurface`, `SettleCliSurface`, and all 12 rules (`CallAck`, `RejectInvalidAckInput`, `DeliverAckResult`, `DeliverAckRefusal`, `FailAckCall`, `CallNack`, `RejectInvalidNackInput`, `DeliverNackResult`, `DeliverNackRefusal`, `FailNackCall`, `RunCliAckOk`, `RunCliNackOk`) reference only valid fields and enum literals on `wire/RefusalError` (`PullTimeoutError`), `wire/ExceptionCause` (`cause_kind`, `from_pachinko_error`, `from_foreign_exception`, `pachinko_error`), `wire/PachinkoError` (`ClientClosedError`, `InvalidArgumentError`, `TransportError`, `TransportTimeoutError`, `ProtocolError`), `client/CliRootOptions` (`base_url`, `timeout`, `trust_env`), and `client/CliRouteInvocation` (`command: ack | nack`, `exit_class: succeeded`, `exit_code: 0`, `stdout_json: true`, `stderr_json: false`). `FailAckCall` and `FailNackCall` already include `ClientClosedError`. No free-standing black-box functions appear in `settle.allium`, and all vocabulary obeys `docs/terminology.md`.
- **Amendments landed first (`04785cb` and this commit):**
  - `04785cb`: `AckAndNackWireContract` in `docs/specs/settle.allium` previously named only `408` and transport failure as hiding a mark that may have landed. Amended before this test plan to also name `ClientClosedError` (when an owned or caller-supplied HTTP client is closed while `ack` or `nack` is in flight, per maintainer ruling R1 of 2026-12-12) and `ProtocolError` (such as a proxy `502`/`504` after the service applied the mark, or a malformed `200` body — an addition inferred from `http-api.md` because a repeat changes only `expires_at`, not part of R1 or decision 0018's retry table; M1), specifying safe same-mark retry with a working client while keeping `409 lease_not_active` non-conclusive after the lease ended.
  - DN5 (this commit): updated `AckAndNackWireContract` and `SettleRefusalCheckOrder` in `docs/specs/settle.allium` to say that a repeat sets `expires_at` just as a first mark does, may answer the same value, and returns `MarkResult` with nothing telling a repeat from a first mark, and that a refused action changes and resets nothing (matching decision 0018 Section 1).
- **Out-of-scope spec files and decisions:** all other `.allium` files and accepted decision records `0018` and `0019` are left untouched.
- **`just spec-gate`:** passed at `0163e1f` (manager: 0 errors) and locally after the DN5 amendment (`uv run --frozen --offline python scripts/spec_gate.py`: `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`).

### Inventory of existing exact-surface assertions and shared files that must move

Sibling tickets 07 and 08 are being built concurrently and edit the same shared lists; every edit below stays minimal and preserves existing sort order (`RUF022` / isort order in `__all__` and `EXPECTED_PUBLIC_ALL`, existing command order in help token lists and stub help lines).

| File and exact lines | Existing assertion or control | How it moves in Phase 2 | Exact failure condition preserved |
| --- | --- | --- | --- |
| `src/pachinko_client/__init__.py:30-43, 47-84`, `tests/test_api.py:64-101` (`EXPECTED_PUBLIC_ALL`), `scripts/wheel_smoke.py:28-65` (`EXPECTED_PUBLIC_ALL`) | Exact 36-name `list[str]` `__all__` assertion (`test_public_api_exports_expected_surface` and wheel API smoke probe) | Add `"MarkResult"` between `"MarkConflictError"` and `"NoPocket"` in existing sort order (36 -> 37 names total) | Fails on any extra, missing, or reordered symbol in `pachinko_client.__all__` or non-`list` `__all__` |
| `tach.toml:33-56`, `docs/boundaries.md:44-67`, `tests/test_boundaries.py:37-60`, `src/pachinko_client/cli.py:19-42` | Exact 22-name `[[interfaces]] expose` list, verbatim byte-for-byte `tach.toml` / `docs/boundaries.md` check, and exact `cli.py` imports check | **Unchanged** — per decision 0018 Section 7, `MarkResult` is not imported by `cli.py` (the CLI reads `.expires_at` inline) and stays out of `expose` | Preserves zero unused or unexposed CLI imports and exact byte-for-byte boundary config |
| `scripts/wheel_smoke.py:66-82, 108-120` (`REQUIRED_SDIST_FILES`, `REQUIRED_PACKAGE_FILES`) | Exact frozensets matching `src/pachinko_client/` (verified by `tests/test_wheel_smoke.py:471-488`) | **Unchanged** — `MarkResult` lives in `src/pachinko_client/_types.py`, so no new module is added | Fails if any new module were added without updating both lists, or if an existing module is missing from sdist/wheel |
| `scripts/wheel_smoke.py:584-601` (`required_help_tokens`) | Checks 9 help tokens with plain substring `in` | Add `"ack"` and `"nack"` to `required_help_tokens`, and match every token as a whole token via `re.search(rf"(?<![\w-]){re.escape(tok)}(?![\w-])", help_proc.stdout) is None` so `"nack"` cannot mask a missing `"ack"` | Fails clean-venv wheel CLI smoke if `ack` or `nack` (or any existing token) disappears from installed `--help`, even when `nack` is still present |
| `tests/test_wheel_smoke.py:594, 659` (`help_line` in stub wheels) | Both stub wheels emit `"--version --base-url --timeout --trust-env healthz publish readyz pull lease"` for `--help` | Append `ack nack` to `help_line` in both stub wheels, and add a control test (`test_smoke_fails_when_help_lists_nack_without_ack`) with a stub wheel whose `--help` lists `nack` without `ack`, asserting failure naming `'ack'` | Preserves proxy-stripping and probe exit/stdout failure controls and proves a missing `ack` command is not masked by `nack` |
| `tests/test_cli.py:77-90, 92-121, 130-140, 142-170` (`test_help_lists_version_option_and_command`, `test_no_arguments_prints_help_and_exits_2`) | Asserts shared root options plus shipped commands via `in`, plus inline snapshots of `--help` and bare no-args output | Add `"ack"` and `"nack"` to both token checks using whole-token helper `_has_help_token` (`re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", text) is not None`), add a generic control test dropping each of the 7 route command rows (`healthz`, `readyz`, `publish`, `pull`, `lease`, `ack`, `nack`) from real `--help` output and asserting `_has_help_token` fails for that command (DN4), and update both root help inline snapshots via `pytest --inline-snapshot=create,fix` + `--inline-snapshot=disable` | Fails if any route command is missing from `--help` or bare no-argument usage text (even when another command name or summary contains a similar word) or if root help layout changes unexpectedly |
| `tests/test_cli_probes.py:672-780` (`UNIFIED_EXIT_CODE_CASES`) | Covers all 20 keys of `ERROR_EXIT_CODES` plus 2 internal-error fallbacks | **Unchanged** — `ack` and `nack` reuse existing `ERROR_EXIT_CODES` rows (`0`, `1`, `2`, `10`, `11`, `12`, `20`, `22`, `23`, `24`, `25`, `28`, `29`, `30`) | Existing unified exit-code coverage stays exact |
| `README.md:7`, `AGENTS.md:3` | Status sentences listing implemented routes (`healthz`, `readyz`, `publish`, `pull`, `lease`) | Minimal wording update adding `ack` and `nack` to the implemented routes and removing them from the remaining routes list in `README.md` | Keeps user and agent docs accurate with minimal diff |

Confirmed no changes needed in `scripts/check_boundaries.py`, `tests/conftest.py` (leave the both-backends audit untouched), `tests/test_boundaries.py`, `tests/test_pact.py` (new Pact interactions go in `tests/test_pact_ack_nack.py`), `tests/test_respx2.py`, `tests/test_specs.py`, `tests/test_structured_concurrency.py`, `tests/test_coverage.py`, or `tests/test_policy_checks.py`.

### Modules touched in Phase 2

No new module is created under `src/pachinko_client/`. Acyclic internal import DAG stays strictly:

`_errors` <- `_codecs` <- `_types`, `_refusals` <- `_client` <- `__init__` <- `cli` <- `__main__`

1. **`src/pachinko_client/_types.py`**:
   - `@dataclass(frozen=True, slots=True)` `MarkResult(expires_at: int)`: return type of `PachinkoClient.ack()` and `PachinkoClient.nack()` (kept distinct from `RenewResult`), with docstring noting that `expires_at` is milliseconds since the Unix epoch on the service's anchored monotonic clock (upstream decision 0026; not comparable with local wall time and falls behind wall time across a host suspend).
2. **`src/pachinko_client/_client.py`** (reuses ticket 03 seams without forking: `LeaseId`, `coerce_lease_id`, `encode_path_segment`, `validate_identifier`, `parse_json_object`, `JsonObjectReader.require_non_negative_int`, `_active_http_client`, `_request`, `_decode_refusal`):
   - Private shared helper `_settle(self, action: Literal["ack", "nack"], lease_id: LeaseId | str, consumer_id: str, record_key: str) -> MarkResult` (4 params excluding `self`, within Ruff `PLR0913` / `PLR0917`):
     1. Calls `self._active_http_client()` **first** so unentered `NEW`, exited `CLOSED`, and closed caller-supplied `httpx2.AsyncClient` instances raise `ClientClosedError` even when given invalid arguments (`docs/specs/settle.allium` `RejectInvalidAckInput` / `RejectInvalidNackInput` guards).
     2. Validates and coerces `lease_id` via `coerce_lease_id(lease_id)` (exact 36-char hyphenated lower-case UUID shape without version/variant check, raising `InvalidArgumentError` before sending) and encodes `coerced.value` through `encode_path_segment(...)` (per decision 0018 Section 4; confirmed by code reading per DN6 since valid UUID chars are all RFC 3986 unreserved).
     3. Validates `consumer_id` via `validate_identifier(consumer_id, field="consumer_id", allow_empty=False)` and `record_key` via `validate_identifier(record_key, field="record_key", allow_empty=True)` (allowing `""`, rejecting non-`str` and lone surrogates before sending).
     4. Sends `POST /leases/{encoded_lease_id}/{action}` with exact two-key body `json_body={"consumer_id": validated_consumer_id, "record_key": validated_record_key}` (identifiers unencoded in JSON; no `pocket_key` or extra fields) via `self._request(...)`.
     5. On `200`: parses via `parse_json_object(response.content, status_code=response.status_code)` and returns `MarkResult(expires_at=reader.require_non_negative_int("expires_at"))` (extra unknown fields ignored; pre-T51 `{"outcome": "acked" | "nacked"}`, negative/boolean/non-int/missing `expires_at`, malformed JSON, or non-`200` empty/unexpected replies fail closed with `ProtocolError`).
     6. On any non-`200`: `raise self._decode_refusal(response)` (**never** passing `pull_consumer_id`, so `408` is `RequestTimeoutError`, never `PullTimeoutError`; `409 lease_not_active` and `409 mark_conflict` are decoded strictly by wire `code`).
   - `async def ack(self, lease_id: LeaseId | str, consumer_id: str, record_key: str) -> MarkResult:` and `async def nack(self, lease_id: LeaseId | str, consumer_id: str, record_key: str) -> MarkResult:` (3 positional-or-keyword params with no defaults excluding `self`; no `pocket_key`):
     - Delegate to `self._settle("ack", ...)` and `self._settle("nack", ...)`.
     - Docstrings document (DN5, M1): exact route and two-key body (empty `record_key` accepted); first mark stands — repeating the same mark sets `expires_at` just as a first mark does, may answer the same value, and returns `MarkResult` with nothing telling a repeat from a first mark; opposite mark raises `MarkConflictError`; a refused action changes and resets nothing; never retried automatically; retrying the same mark with a working client after `RequestTimeoutError` (`408`), `TransportError` / `TransportTimeoutError`, `ProtocolError`, or `ClientClosedError` (R1) is safe because the route is fenced to `lease_id`, though `LeaseNotActiveError` (`409`) after the lease ended does not prove whether the first mark applied; `MarkResult.expires_at` service-clock semantics.
3. **`src/pachinko_client/__init__.py`**: imports and re-exports `MarkResult` in `__all__` in existing sort order (36 -> 37 names).
4. **`src/pachinko_client/cli.py`**:
   - Adds zero new imports from `pachinko_client` (`MarkResult` stays out of `cli.py`, `tach.toml`, and `docs/boundaries.md`) and zero new `ERROR_EXIT_CODES` rows.
   - Adds `@app.command("ack")` (`ctx`, `lease_id` metavar `LEASE_ID`, `consumer_id` metavar `CONSUMER_ID`, `record_key` metavar `RECORD_KEY`; 4 positional / 0 kw-only params): summary `"Ack a held record."` (DN4 — omits `"lease"` and `"nack"`), calls `client.ack(lease_id, consumer_id, record_key)` and prints `{"expires_at": result.expires_at}` with `_DataOutcome.OK` (exit `0`).
   - Adds `@app.command("nack")` (`ctx`, `lease_id` metavar `LEASE_ID`, `consumer_id` metavar `CONSUMER_ID`, `record_key` metavar `RECORD_KEY`; 4 positional / 0 kw-only params): summary `"Nack a held record."` (DN4 — omits `"lease"` and `"ack"`), calls `client.nack(lease_id, consumer_id, record_key)` and prints `{"expires_at": result.expires_at}` with `_DataOutcome.OK` (exit `0`).
5. **Wheel smoke and docs:** `scripts/wheel_smoke.py`, `README.md`, `AGENTS.md`.

### New test files and cases mapped to ticket checkboxes

All HTTP test doubles use **Pact and `respx2` only** (no monkeypatched `httpx2.AsyncClient`, no custom transport, no raw TCP listener). No mock library, no `asyncio`/`trio` import, no local `anyio_backend` parametrization, no `@pytest.mark.parametrize` with empty argument names, and `tests/conftest.py` is left untouched. Every async test runs on both `asyncio` and `trio` through the shared `anyio_backend` fixture. All new identifiers and prose obey `docs/terminology.md`.

1. **`tests/test_ack_nack.py`** (Library bullets 1, 2, 3, 4, 5; Contract/client bullets 2 and 3; Done repeat-ack / repeat-nack proofs):
   - **Type shape, signatures, and docstrings (Library 1, 5; DN5, DN8):**
     - `MarkResult` is frozen and slotted (`not hasattr(result, "__dict__")`, `FrozenInstanceError` on mutation), compares by value (`MarkResult(expires_at=...)`), and documents `expires_at` service-clock semantics.
     - `inspect.signature` on `PachinkoClient.ack` and `PachinkoClient.nack`: parameters are strictly `["self", "lease_id", "consumer_id", "record_key"]` (no `pocket_key`), and every non-`self` parameter has `kind is inspect.Parameter.POSITIONAL_OR_KEYWORD` and `default is inspect.Parameter.empty` (DN8).
     - Docstrings on `ack` and `nack` state repeat same-mark behaviour (sets `expires_at` just as a first mark does, may answer the same value, nothing tells a repeat from a first mark; DN5), `MarkConflictError`, refused actions change and reset nothing, no automatic retry, safe same-mark retry after `RequestTimeoutError` / `TransportError` / `TransportTimeoutError` / `ProtocolError` / `ClientClosedError`, `LeaseNotActiveError` ambiguity, empty `record_key`, and `expires_at` clock semantics.
   - **Success, exact two-key body, unencoded JSON identifiers, and empty `record_key` (Library 1, 3, 5; DA2/DN2):**
     - Parametrized over `ack` and `nack`: `200 {"expires_at": EXPIRES_AT}`, `200 {"expires_at": 0}` (non-negative boundary), and `200 {"expires_at": EXPIRES_AT, "extra_future_field": "ignored"}` -> asserts exact `MarkResult(expires_at=...)`, `POST` method, `call_count == 1`, exact `raw_path` (`/leases/{lease_id}/ack` or `/leases/{lease_id}/nack`, tested on both owned and caller-supplied clients with and without a `/api/v1` base-URL path prefix), and exact decoded body `decoded == {"consumer_id": consumer_id, "record_key": record_key}` with `set(decoded.keys()) == {"consumer_id", "record_key"}` and `type(...) is str` for both fields (no `pocket_key` or extra keys).
     - `LeaseId` compatibility with ticket 05's `Batch` (Library 3; DA2/DN2): pulls `Batch` replies carrying (1) a UUIDv7 `lease_id`, (2) a non-v7 UUIDv4 `lease_id`, and (3) a non-standard-variant UUID `01960c90-7c4e-7b2a-0a1b-1234567890ab`, and passes both `batch.lease_id` (`LeaseId`) and `str(batch.lease_id)` (`str`) into `ack` and `nack`, confirming every id `Batch` can hold is accepted and sent.
     - Empty `record_key == ""` accepted on both `ack` and `nack` (`{"consumer_id": "consumer-1", "record_key": ""}`).
     - Special characters in `consumer_id` and `record_key` (`"/"`, `"%"`, `" "`, `"?"`, `"#"`, `"+"`, `"."`, `".."`, `"é/日本語"`) travel unencoded in JSON body.
     - Hostile `Content-Type` charset headers on `200` (`charset=latin-1`, `charset=utf-16`, `charset=hex`) carrying valid UTF-8 JSON bytes still decode strictly as UTF-8.
   - **Repeat `ack` and repeat `nack` through one client (Library 1; Done repeat proof):**
     - Sends the same `ack(lease_id, consumer_id, record_key)` twice through one `PachinkoClient` (testing both strictly increasing `expires_at` and equal `expires_at` per 0018 Section 1) -> both calls return `MarkResult(...)`, `call_count == 2`, identical two-key request bodies. Fails if the client treats a repeat as an error.
     - Same two-call repeat test for `nack`.
   - **In-flight caller cancellation (DA1):**
     - Parametrized over `ack` and `nack`: a `respx2` async `side_effect` counts invocations in its own counter, sets `entered` on the first invocation and awaits `release`; the test runs `client.ack`/`client.nack` inside a task group in its own `CancelScope`, waits for `entered`, cancels that scope, waits for `done` under `anyio.move_on_after(1)`, and always sets `release` in `finally`. Asserts prompt termination, `scope.cancelled_caught is True`, and `attempts == 1` before retrying the same mark on the same client and asserting `MarkResult` (leaving `route.call_count == 1` because `respx2` does not record a cancelled call; fails promptly if the request were shielded).
   - **Lifecycle-before-validation check (Library 1, 3):**
     - Unentered `NEW`, exited `CLOSED`, and closed caller-supplied `httpx2.AsyncClient` calling `ack("bad", "", "\ud800")` and `nack("bad", "", "\ud800")` raise `ClientClosedError` (never `InvalidArgumentError`) with 0 requests.
   - **Input validation & malformed `lease_id` (Library 3, 5; Contract/client 2):**
     - Malformed `lease_id` shapes on both `ack` and `nack`: `""`, upper-case UUID, mixed-case UUID, unhyphenated 32-hex UUID, wrong hyphen placement, non-hex char, trailing newline `f"{VALID_UUIDV7}\n"`, too short/long, non-`str` (`123`, `None`) -> `InvalidArgumentError` before sending, `respx2_router.calls.call_count == 0`.
     - Valid-shape non-v7 UUID (lower-case hyphenated UUIDv4, as `str` and as `LeaseId`) passes shape check, sends one request (`call_count == 1`), and maps `409 lease_not_active` to `LeaseNotActiveError` on both `ack` and `nack`.
     - Invalid `consumer_id` (`""`, `"\ud800"`, `123`, `None`) and invalid `record_key` (`"\ud800"`, `123`, `None`, `b"bytes"`) -> `InvalidArgumentError`, `call_count == 0`.
   - **Fail-closed protocol validation & post-T51 drift check (Library 1, 4; DA3/DN3, DN7):**
     - Pre-T51 `200 {"outcome": "acked"}` and `200 {"outcome": "nacked"}`, plus unknown `{"outcome": "unknown"}`, fail closed with `ProtocolError(status_code=200)` and `route.call_count == 1` (`respx2_router.calls.call_count == 1`) on both `ack` and `nack`.
     - Single-fault malformed `200` bodies on both `ack` and `nack`: missing `expires_at` (`{}`), negative `expires_at` (`-1`), `bool` `expires_at` (`True`, `False`), float `expires_at` (`1.5`), string `expires_at` (`"1700000000000"`), `null` `expires_at`, empty body, non-JSON body, JSON array `[]`, invalid UTF-8 bytes, non-standard JSON constants (`NaN`, `Infinity`, `-Infinity`), over-long integer literal -> `ProtocolError(status_code=200)`, asserting `route.call_count == 1` on every case (DA3/DN3).
     - Unexpected statuses: `204` empty body (`204`), `500` (`500`), wrong status/code pairs (`409 record_not_held`, `404 mark_conflict`), and unknown refusal code -> `ProtocolError`, asserting `route.call_count == 1` on every case (DA3/DN3).
     - `307` redirect on both `ack` and `nack`, tested on **both** an owned client and a caller-supplied `httpx2.AsyncClient(follow_redirects=True)` (DN7), asserting `ProtocolError(status_code=307)`, `route.call_count == 1`, and `[str(call.request.url) for call in respx2_router.calls] == [route_url]`.
   - **Refusals, 409 code disambiguation, 408 non-retry, transport errors, and R1 in-flight close (Library 2; Contract/client 3; DA3/DN3):**
     - All documented refusals on both `ack` and `nack`: `400 bad_request` (`BadRequestError`), `409 lease_not_active` (`LeaseNotActiveError`), `403 lease_not_yours` (`LeaseNotYoursError`), `404 record_not_held` (`RecordNotHeldError`), `409 mark_conflict` (`MarkConflictError`), `413 body_too_large` (`BodyTooLargeError`), `503 not_ready` (`NotReadyError`), plus representative cross-route refusal (`409 equal_rank` -> `EqualRankError`). Explicitly asserts exact class equality distinguishing the two `409` codes (`type(exc) is LeaseNotActiveError` vs `type(exc) is MarkConflictError`), verbatim `message`, and `route.call_count == 1` (`respx2_router.calls.call_count == 1`) on **every** refusal including `503` (DA3/DN3).
     - `408 request_timeout` on both `ack` and `nack`: exact `RequestTimeoutError` (`type(exc) is RequestTimeoutError` and `not isinstance(exc, PullTimeoutError)`), `route.call_count == 1` (never retried).
     - Transport errors on both `ack` and `nack`: `httpx2.ConnectError` -> `TransportError`, `httpx2.ReadError` -> `TransportError`, `httpx2.ReadTimeout` -> `TransportTimeoutError`, each `route.call_count == 1` (never retried).
     - R1 in-flight close on owned and caller-supplied clients during `ack` / `nack` -> raises `ClientClosedError`, and retrying the same mark on a fresh working client returns `MarkResult`.
   - **Inline snapshots (decision 0020):** `request_view` and `error_view` snapshots sit beside ordinary assertions on requests and errors (omitting Pact tests, docstring/signature tests, and Python-version-dependent text).
2. **`tests/test_pact_ack_nack.py`** (Contract/client checkbox 1; Done fail-then-pass proofs; DN1):
   - All 7 Pact V4 interactions through real `PachinkoClient` on both `asyncio` and `trio` via `pact_server: PactHarness` (unique descriptions and explicit `.given(...)` provider states naming who holds the lease and how the record is already marked; every refusal uses `match.type(example_message)` per DN1 and asserts `status_code`, `code`, and `message` on the raised error):
     1. **`mark_conflict` (written first for fail-then-pass):** `POST /leases/{VALID_UUIDV7}/nack` (`{"consumer_id": "consumer-1", "record_key": "rec-1"}`) -> `409 {"error": "mark_conflict", "message": match.type(example_message)}`, `.given("consumer-1 holds active lease 01960c90-7c4e-7b2a-9a1b-1234567890ab with rec-1 already acked")` -> asserts `MarkConflictError` with `status_code`, `code`, `message`.
     2. **`record_not_held` (written first for fail-then-pass):** `POST /leases/{VALID_UUIDV7}/ack` (`{"consumer_id": "consumer-1", "record_key": "missing-rec"}`) -> `404 {"error": "record_not_held", "message": match.type(example_message)}`, `.given("consumer-1 holds active lease 01960c90-7c4e-7b2a-9a1b-1234567890ab without missing-rec held")` -> asserts `RecordNotHeldError` with `status_code`, `code`, `message`.
     3. **`ack` (post-T51):** `POST /leases/{VALID_UUIDV7}/ack` (`{"consumer_id": "consumer-1", "record_key": "rec-1"}`) -> `200 {"expires_at": EXPIRES_AT}`, `.given("consumer-1 holds active lease 01960c90-7c4e-7b2a-9a1b-1234567890ab with rec-1 unsettled")` -> asserts `MarkResult(expires_at=EXPIRES_AT)`.
     4. **`nack` (post-T51):** `POST /leases/{VALID_UUIDV7}/nack` (`{"consumer_id": "consumer-1", "record_key": "rec-2"}`) -> `200 {"expires_at": EXPIRES_AT}`, `.given("consumer-1 holds active lease 01960c90-7c4e-7b2a-9a1b-1234567890ab with rec-2 unsettled")` -> asserts `MarkResult(expires_at=EXPIRES_AT)`.
     5. **Repeat `ack` (post-T51):** `POST /leases/{VALID_UUIDV7}/ack` (`{"consumer_id": "consumer-1", "record_key": "rec-1"}`) -> `200 {"expires_at": EXPIRES_AT_EXTENDED}`, `.given("consumer-1 holds active lease 01960c90-7c4e-7b2a-9a1b-1234567890ab with rec-1 already acked")` -> asserts `MarkResult(expires_at=EXPIRES_AT_EXTENDED)`.
     6. **`lease_not_active`:** `POST /leases/{VALID_UUIDV7}/ack` (`{"consumer_id": "consumer-1", "record_key": "rec-1"}`) -> `409 {"error": "lease_not_active", "message": match.type(example_message)}`, `.given("lease 01960c90-7c4e-7b2a-9a1b-1234567890ab is not active")` -> asserts `LeaseNotActiveError` with `status_code`, `code`, `message`.
     7. **`lease_not_yours`:** `POST /leases/{VALID_UUIDV7}/ack` (`{"consumer_id": "consumer-2", "record_key": "rec-1"}`) -> `403 {"error": "lease_not_yours", "message": match.type(example_message)}`, `.given("consumer-1 holds active lease 01960c90-7c4e-7b2a-9a1b-1234567890ab with rec-1 unsettled")` -> asserts `LeaseNotYoursError` with `status_code`, `code`, `message`.
   - No inline snapshots in Pact tests (decision 0020).
3. **`tests/test_cli_ack_nack.py`** (CLI checkbox 1; DN8):
   - **Success on `ack` and `nack`:** prints `{"expires_at": <int>}` on stdout (empty stderr), exits `0`, sends exact two-key body (`call_count == 1`). Covers standard keys, empty `RECORD_KEY` (`""`), special characters unencoded in JSON body, and `PACHINKO_BASE_URL` fallback.
   - **Invalid arguments (exit `2`, 0 requests):** missing `--base-url` (with `PACHINKO_BASE_URL` cleared), malformed `LEASE_ID` (non-UUID and uppercase UUID), empty `CONSUMER_ID` -> stderr JSON `{"error": "invalid_argument", ...}`, empty stdout, `call_count == 0`.
   - **Refusals and wire errors on both `ack` and `nack` (DN8 — every case asserts empty stdout, exact stderr JSON, and `call_count == 1` beside the snapshot):**
     - `400 bad_request` (`20`), `409 lease_not_active` (`22`, including UUIDv4 reaching the wire), `403 lease_not_yours` (`23`), `404 record_not_held` (`24`), `409 mark_conflict` (`25`), `413 body_too_large` (`28`), `503 not_ready` (`29`), `408 request_timeout` (`30`, asserting `exit_code == 30`, `"consumer_id" not in err`), plus representative remaining 11-row refusals (`21`, `26`, `27`).
     - `TransportError` (`10`), `TransportTimeoutError` (`11`), `ProtocolError` (`12`, including pre-T51 `{"outcome": "acked" | "nacked"}`).
   - **Subcommand `--help` and usage errors:**
     - `ack --help` and `nack --help` exit `0`, empty stderr, assert exact usage line `Usage: pachinko-client {command} [OPTIONS] {LEASE_ID} {CONSUMER_ID} {RECORD_KEY}` and explicit `LEASE_ID`, `CONSUMER_ID`, `RECORD_KEY` metavars (and absence of lower-case `lease_id` / `consumer_id` / `record_key`).
     - Missing positional arguments (0, 1, or 2 args after `ack` / `nack`) keep Typer's usage error naming the missing metavar (`'LEASE_ID'`, `'CONSUMER_ID'`, `'RECORD_KEY'`), exit `2`, empty stdout, 0 requests.
   - **Inline snapshots (decision 0020):** `cli_transcript` snapshots beside ordinary assertions for command runs, help output, and usage errors.
4. **Updated shared test files:** `tests/test_api.py`, `tests/test_cli.py`, and `tests/test_wheel_smoke.py` (as inventoried above).

### Order of red-green steps (Phase 2)

1. **Design findings commit (spec + test plan + review table):**
   - Amend `docs/specs/settle.allium` for DN5, update this `## Test plan`, and start `## Hand-back` with the design review table (DA1–DA4, DN1–DN8, M1, M2).
2. **Pact `mark_conflict` and `record_not_held` first (red for fail-then-pass evidence):**
   - Create `tests/test_pact_ack_nack.py` with the `mark_conflict` (`nack`) and `record_not_held` (`ack`) interactions first using `match.type(...)` (DN1), run them to observe red before `ack`/`nack` exist (manager runs and quotes the formal fail-then-pass proof).
3. **Public type & exports (`MarkResult`):**
   - Update `tests/test_api.py` (`EXPECTED_PUBLIC_ALL`, 37 names) and write `MarkResult` type/immutability/equality/signature/docstring assertions in `tests/test_ack_nack.py` (red).
   - Add `MarkResult` to `src/pachinko_client/_types.py` and re-export in `src/pachinko_client/__init__.py` (green).
4. **`PachinkoClient.ack` and `PachinkoClient.nack`:**
   - Complete the `respx2` suite in `tests/test_ack_nack.py` (success, exact two-key body, `Batch.lease_id` compatibility with UUIDv7, UUIDv4, and odd-variant `01960c90-7c4e-7b2a-0a1b-1234567890ab`, empty `record_key`, special chars, repeat-ack and repeat-nack through one client, DA1 in-flight cancellation, lifecycle-before-validation, malformed `lease_id` with 0 calls, UUIDv4 -> `409 lease_not_active`, pre-T51 `{"outcome": ...}` -> `ProtocolError`, single-fault malformed 200s, hostile charsets, unexpected statuses, owned and supplied `follow_redirects=True` `307` redirect, all refusals with 409 disambiguation by code and `call_count == 1` on every case, `408` -> `RequestTimeoutError`, transport errors, R1 in-flight client close -> `ClientClosedError` + safe retry) (red).
   - Implement `_settle`, `ack`, and `nack` in `src/pachinko_client/_client.py`, reusing ticket 03's seams without forking (green).
5. **Remaining Pact consumer contracts:**
   - Add the remaining 5 Pact V4 interactions (`ack`, `nack`, repeat `ack`, `lease_not_active`, `lease_not_yours`) to `tests/test_pact_ack_nack.py` (green on both `asyncio` and `trio`).
6. **CLI `ack` and `nack` commands & whole-token help checks:**
   - Write `tests/test_cli_ack_nack.py` and update `tests/test_cli.py` (whole-token `_has_help_token`, `"ack"` and `"nack"` tokens, generic per-command missing-row control for all 7 route commands) (red).
   - Implement `ack` and `nack` commands in `src/pachinko_client/cli.py` with explicit `LEASE_ID`, `CONSUMER_ID`, `RECORD_KEY` metavars, summaries `"Ack a held record."` and `"Nack a held record."`, and zero new CLI imports from `pachinko_client` (green).
   - Write/update inline snapshots in `tests/test_cli.py`, `tests/test_ack_nack.py`, and `tests/test_cli_ack_nack.py` via `uv run --frozen pytest --inline-snapshot=create,fix` followed by `--inline-snapshot=disable` (never by hand).
7. **Wheel smoke, help-token control, and docs:**
   - Update `tests/test_wheel_smoke.py` (`help_line` in both stub wheels + `test_smoke_fails_when_help_lists_nack_without_ack` control) (red).
   - Update `scripts/wheel_smoke.py` (`EXPECTED_PUBLIC_ALL`, `required_help_tokens` adding `"ack"` and `"nack"`, and whole-token regex matching) and status sentences in `README.md` and `AGENTS.md` (green).
8. **Verification, manager-owned finish, and hand-back:**
   - **Builder local checks:** run `scripts/spec_gate.py`, `ruff`, `mypy`, `scripts/check_py_lint.py`, `scripts/check_py_typecheck.py`, `tach check` / `tach check-external` / `scripts/check_boundaries.py`, `scripts/check_toml.py`, `scripts/secret_scan.py`, `scripts/check_lockfile.py`, `scripts/wheel_smoke.py`, and full `pytest --inline-snapshot=disable` under coverage, verify clean diff and zero forbidden suppressions or weakened gates, tick ticket checkboxes (noting each 0018 override), and complete `## Hand-back` with:
     - **Review table** covering every finding from both moments and both reviewers;
     - **Wire facts and risks** citing `http-api.md` sections at `2df967e` plus every overridden passage in ticket 06 and every fact not owned by `http-api.md` (`docs/decisions/0026-clock-model.md`, "Open point 7: the source"; `tickets/T60-record-names-and-put-route.md`, "Context" and "What exists today"; `docs/project/terminology.md`, "The domain", "Lease" row);
     - **Spec divergence** (`docs/specs/settle.allium`, commit `04785cb` and the DN5 commit, noting M1 that `ProtocolError` retry safety is inferred from `http-api.md` rather than R1) and 0018 override list;
     - **Status of README's "Ruled, not landed" items** (T51 landed at `2df967e`; T60 is the only unlanded item affecting `ack`/`nack` at the next re-pin; T46, T48, and T52 change nothing on `ack`/`nack`);
     - `MANAGER TO RUN` placeholders for `just check` and formal fail-then-pass proofs.
   - **Manager-owned finish (`MANAGER TO RUN`):**
     1. Merge current `main` into `ticket/06-ack-and-nack` (never rebase — the manager's brief overrides the ticket's rebase wording because a remote builder is live and force-push is forbidden; DA4) while builder is `IDLE` if `main` moved.
     2. Run `just spec-gate` and `just check` (worktree unchanged).
     3. Run and quote formal fail-then-pass proofs: (a) Pact `mark_conflict` and `record_not_held` failing before `ack`/`nack` exist, then passing; (b) repeat-ack (and repeat-nack) tests failing if the client treats a repeat as an error, then passing; (c) missing-`ack`-with-`nack` help-token control proving a missing `ack` command is caught.
     4. Run the `handback` adversarial review (Astra + Neon) and code review; builder fixes or rebuts every finding and records every disposition in `## Hand-back`.

## Hand-back

### Review table

| ID | Reviewer | Moment | Finding | Disposition |
| --- | --- | --- | --- | --- |
| DA1 | Astra | design | No test cancels a caller while `ack` or `nack` is in flight, so a client that shields the request would pass. | fixed in `520c798` (test plan) and `a86d6d7` (`test_ack_and_nack_cancel_promptly_when_caller_scope_cancelled_in_flight` in `tests/test_ack_nack.py`: `respx2` `side_effect` with `entered`/`release`/`done` events, `CancelScope`, prompt cancellation assertion, and same-mark retry on same client) |
| DA2 | Astra | design | Both planned `lease_id` values have standard variant bits; add an odd-variant UUID (`01960c90-7c4e-7b2a-0a1b-1234567890ab`) through `Batch` and as `LeaseId` and `str` on `ack` and `nack`. | fixed in `520c798` (test plan) and `a86d6d7` (`ODD_VARIANT_UUID` in `test_ack_and_nack_accept_every_lease_id_held_by_batch` in `tests/test_ack_nack.py`) |
| DA3 | Astra | design | Assert exactly one request (`call_count == 1`) for every refusal (`503` included), every malformed `200`, and every unexpected status, not only for `408` and transport errors. | fixed in `520c798` (test plan) and `a86d6d7` (`route.call_count == 1` and `respx2_router.calls.call_count == 1` on every refusal, malformed 200, over-long int, and unexpected status test in `tests/test_ack_nack.py`) |
| DA4 | Astra | design | Ticket says rebase while plan says merge; record that the manager's brief overrides this because a remote builder is live and force-push is forbidden. | recorded in `520c798` (test plan) and Process notes below |
| DN1 | Neon | design | Pact refusals pinned invented message text; use `match.type(example_message)` as `tests/test_publish_pact.py` does and assert `status_code`, `code`, and `message`. | fixed in `520c798` (test plan) and `a86d6d7` (all four refusal interactions in `tests/test_pact_ack_nack.py` use `match.type(example_message)` and assert `status_code`, `code`, and `message`) |
| DN2 | Neon | design | Same finding as DA2: add odd-variant UUID `01960c90-7c4e-7b2a-0a1b-1234567890ab` through `Batch`, as `LeaseId` and as `str`, on `ack` and `nack`. | fixed in `520c798` and `a86d6d7` (same fix as DA2) |
| DN3 | Neon | design | Same finding as DA3: assert `call_count == 1` on every refusal (`503` included), every malformed `200`, and every unexpected status. | fixed in `520c798` and `a86d6d7` (same fix as DA3) |
| DN4 | Neon | design | Putting `"lease"` in `ack`/`nack` help summaries masks a missing `lease` command; use `"Ack a held record."` and `"Nack a held record."` and make the `tests/test_cli.py` control drop each route command's row from real `--help`. | fixed in `520c798` (test plan) and `0073c98` (`ack_command` / `nack_command` docstrings in `src/pachinko_client/cli.py` and `test_command_row_check_catches_any_missing_route_command` across all 7 route commands in `tests/test_cli.py`, originally named `test_help_token_check_catches_any_missing_route_command` and updated in `1a36323` under M3) |
| DN5 | Neon | design | `settle.allium` and planned docstrings said a repeat "extends" `expires_at` and a refused action "extends and resets nothing"; per 0018 Section 1, a repeat sets `expires_at` just as a first mark does, may answer the same value, nothing tells a repeat from a first mark, and a refused action changes and resets nothing. | fixed in `520c798` (`docs/specs/settle.allium` and test plan) and `a86d6d7` (`PachinkoClient.ack` / `PachinkoClient.nack` docstrings in `src/pachinko_client/_client.py` and docstring test in `tests/test_ack_nack.py`) |
| DN6 | Neon | design | No test can observe whether `encode_path_segment` is called on a valid `lease_id`, because all valid UUID characters are RFC 3986 unreserved. | rebutted (confirmed by manager across the full alphabet and 20,000 IDs: encoding is a no-op on valid UUIDs; `_settle` in `src/pachinko_client/_client.py` still calls `encode_path_segment(coerced_lease_id.value)` as decision 0018 Section 4 requires, confirmed by code reading) |
| DN7 | Neon | design | Run the `307` redirect test on both an owned client and a supplied `httpx2.AsyncClient(follow_redirects=True)`, as `test_publish_does_not_follow_307_redirect` does. | fixed in `520c798` (test plan) and `a86d6d7` (`test_ack_and_nack_do_not_follow_307_redirect` in `tests/test_ack_nack.py`) |
| DN8 | Neon | design | Assert empty stdout, exact stderr JSON, and `call_count == 1` for every CLI refusal, transport, and protocol case beside the snapshots; assert every `ack`/`nack` parameter is positional-or-keyword with no default. | fixed in `520c798` (test plan), `a86d6d7` (signature check in `tests/test_ack_nack.py`), and `0073c98` (all refusal, transport, and protocol tests in `tests/test_cli_ack_nack.py`) |
| M1 | Manager | design | `04785cb` also says a same-mark retry is safe after `ProtocolError`, which R1 and 0018's retry table do not name; keep it (supported by the wire) and record it as inferred from `http-api.md`, not part of R1. | recorded in `520c798` (test plan) and Spec divergence / Risks below |
| M2 | Manager | design | Try `uv sync --frozen` and report whether `uv run pytest tests/test_lease.py` works in the sandbox before writing code. | answered: `uv sync --frozen` downloaded CPython 3.15.2 and installed all 57 packages; `uv run pytest tests/test_lease.py` passed (`170 passed in 1.87s`) |
| HA1 | Astra | handback | The three `200` Pact interactions in `tests/test_pact_ack_nack.py` pinned literal `expires_at` values, which would fail provider verification because the service computes `expires_at` from its clock. | fixed in `1656908` (`match.int(EXPIRES_AT)` and `match.int(EXPIRES_AT_EXTENDED)` in the three `200` response bodies in `tests/test_pact_ack_nack.py`, keeping exact `MarkResult` assertions) |
| HN1 | Neon | handback | `test_ack_and_nack_decode_200_strictly_as_utf8_ignoring_charset_header` built its JSON body without `ensure_ascii=False`, so it held ASCII escapes instead of multi-byte UTF-8. | fixed in `1656908` (added `ensure_ascii=False` and `assert not raw.isascii()` in `tests/test_ack_nack.py`) |
| HN2 | Neon | handback | Same finding as HA1: the three `200` Pact interactions pinned literal `expires_at` values instead of `match.int(...)`. | fixed in `1656908` (same fix as HA1) |
| HN3 | Neon | handback | `test_ack_and_nack_in_flight_close_raises_client_closed_and_retry_succeeds` could hang if the call raised before sending (leaving `_closer` waiting forever) and called `__aenter__` by hand in the owned branch. | fixed in `1656908` (single `PachinkoClient(BASE_URL, http_client=supplied)`, single `_closer`, `async with client, anyio.create_task_group() as tg:`, and `tg.cancel_scope.cancel()` in `finally:` after `pytest.raises(ClientClosedError)`) |
| HC1 | Code review | handback | `ack LEASE CONSUMER --help` prints help and sends nothing (exit 0) and `-rec` exits 2 as an unknown option unless preceded by `--`; document `--` in both commands' help text, test `--help` and `-rec` with and without `--`, regenerate snapshots, and record pre-existing limits. | documented and tested; parsing kept as it is, so a record key of `--help` without `--` still prints help and exits 0 (`1656908`: added the two single-line `--` paragraphs to `ack_command` and `nack_command` docstrings in `src/pachinko_client/cli.py`, asserted the new help text, added dash-prefixed key tests with and without `--` and regenerated snapshots in `tests/test_cli_ack_nack.py`; pre-existing limits recorded under Known limits below) |
| R2A1 | Astra | handback (round 2) | The second help paragraph said nothing is sent without `--`, but a literal `-` `RECORD_KEY` without `--` is a normal value and is sent. | fixed in `7d56e38` (updated second docstring paragraph in `ack_command` and `nack_command` to say that such a value can be read as an option, and then nothing is sent, updated help assertions, added `test_cli_ack_and_nack_single_dash_record_key_without_double_dash_succeeds` for both commands, and regenerated snapshots in `tests/test_cli_ack_nack.py`) |
| R2N | Neon | handback (round 2) | No findings at `2ea6b45`. | none |
| — | Astra, Neon | handback (round 3, `2ea6b45..a2090c3`) | No findings. | — |
| M3 | Manager | handback | `test_help_token_check_catches_any_missing_route_command[lease]` fails as soon as ticket 07 merges because its `renew` and `release` summaries contain the word `"lease"`. | fixed in `1a36323` (added `_has_command_row` in `tests/test_cli.py`, switched all 7 route commands in both root-help tests and the renamed `test_command_row_check_catches_any_missing_route_command` control to it using the same row pattern so `publish` does not match `publish-batch`, kept `_has_help_token` for options and `"Print the version."`, and added `test_command_row_check_ignores_command_name_in_other_summary`; left `scripts/wheel_smoke.py` unchanged and recorded its limit under Known limits) |
| R4A | Astra | handback (round 4) | No findings at `6352189`. | none |
| R4N1 | Neon | handback (round 4) | `test_command_row_check_ignores_command_name_in_other_summary` had `"lease"` only before a full stop, so a helper without the row anchor still passed. | fixed in `919df31` (added the `release` row containing mid-sentence `"lease"` next to `renew` in `tests/test_cli.py` and asserted `_has_command_row(help_text, "release")`) |
| R4N2 | Neon | handback (round 4) | `_has_command_row` matches a row in any Rich panel rather than specifically the Commands panel. | rebutted with docstring fix in `919df31` (in the root help the only other panel lists options and every row starts with `--`, so no command name can match; updated `_has_command_row` docstring in `tests/test_cli.py` to say so) |
| R4N3 | Neon | handback (round 4) | Ticket status was still `done` and the `just check` and rebase checkboxes stayed ticked while changes were still landing. | fixed (reset in `37ee474`, and set again by the manager only after the gate and round 5 passed at `37ee474`) |
| — | Astra, Neon | handback (round 5, `6352189..37ee474`) | No findings. | — |

### Gate and fail-then-pass evidence

- **`just check` (manager):** exit 0 at `37ee474`, worktree unchanged: `1847 passed in 217.75s`, total coverage `98.99%`, wheel smoke verified. It also passed at `d62d6f3` (`1836 passed`), `2ea6b45` (`1844 passed`), `a2090c3` (`1846 passed`) and `6352189` (`1847 passed`); the baseline at `59830b1` was `1417 passed`. It failed twice in `lint`, at `3dbf90c` and `78b24be`, each time on one Markdown table cell in this ticket, fixed in `d62d6f3` and `a2090c3`. The commit after `37ee474` changes this ticket only.
- **`just spec-gate` (manager, inside `just check` at `37ee474`):** `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`.
- **Local builder checks run on `919df31` (sandbox lacks `just` and `prek` hook caches):**
  - `uv run --frozen python scripts/secret_scan.py`: `gitleaks (secrets)` and `detect private key` passed.
  - `uv lock --check --offline` and `uv run --frozen python scripts/check_lockfile.py`: passed (`Resolved 60 packages`).
  - `uv run --frozen ruff check .`, `uv run --frozen ruff format --check .`, `uv run --frozen python scripts/check_py_lint.py`: `All checks passed!`, `55 files already formatted`.
  - `uv run --frozen mypy` and `uv run --frozen python scripts/check_py_typecheck.py`: `Success: no issues found in 55 source files`.
  - `uv run --frozen --offline tach check`, `tach check-external`, `scripts/check_boundaries.py`: `All modules validated!`, `All external dependencies validated!`.
  - `uv run --frozen python scripts/check_toml.py`: passed.
  - `UV_OFFLINE=1 uv run --frozen python scripts/spec_gate.py`: `alliumpy gate: 8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`.
  - `uv run --frozen python scripts/wheel_smoke.py`: passed (`sdist`, `api`, `cli` probes verified).
  - `uv run --frozen coverage run --rcfile=.coveragerc -m pytest --inline-snapshot=disable` across all 20 client, CLI, Pact, and snapshot suites (`tests/test_api.py`, `test_async.py`, `test_client.py`, `test_codecs.py`, `test_refusals.py`, `test_respx2.py`, `test_pact.py`, `test_publish.py`, `test_publish_pact.py`, `test_pull.py`, `test_lease.py`, `test_pact_lease.py`, `test_ack_nack.py`, `test_pact_ack_nack.py`, `test_cli.py`, `test_cli_probes.py`, `test_cli_publish.py`, `test_cli_pull.py`, `test_cli_ack_nack.py`, `test_snapshot_views.py`): `1604 passed`, total line+branch coverage `98.99%` (`100%` on all new lines and branches in `_types.py`, `__init__.py`, `_client.py`, and `cli.py`).

#### Fail-then-pass proofs (manager, in a scratch clone with its own environment)

At `3dbf90c`, unchanged, the tests of proofs 1 and 2 pass: `12 passed`.

1. **Pact `mark_conflict` and `record_not_held`.** Tests: `test_pact_nack_mark_conflict_refusal` and `test_pact_ack_record_not_held_refusal` in `tests/test_pact_ack_nack.py`.
   - `520c798` (`src/` before ack and nack) with the test file of `3dbf90c`: collection fails.

     ```text
     ImportError: cannot import name 'MarkResult' from 'pachinko_client'
     ```

   - `3dbf90c` with only the `ack` and `nack` methods removed, so that the tests reach the missing methods: `4 failed, 4 errors` (each test on `asyncio` and `trio`; the errors are Pact reporting the request it never received).

     ```text
     AttributeError: 'PachinkoClient' object has no attribute 'ack'
     AttributeError: 'PachinkoClient' object has no attribute 'nack'
     ```

2. **Repeat ack and repeat nack.** Test: `test_repeat_ack_and_nack_through_one_client_both_return_mark_result` in `tests/test_ack_nack.py`.
   - `3dbf90c` with `_settle` raising on a mark it has already sent: `8 failed`.

     ```text
     pachinko_client._errors.ProtocolError: repeat mark
     ```

3. **Whole-token help check.**
   - `3dbf90c` with the `ack` command unregistered: `3 failed, 18 passed` in `tests/test_cli.py`.
   - `3dbf90c` with `scripts/wheel_smoke.py` matching tokens by plain `in` again: `test_smoke_fails_when_help_lists_nack_without_ack` fails (`1 failed`).

Other faults put into `3dbf90c`, run against the three new test files (unchanged: `411 passed`):

| Fault | Result |
| --- | --- |
| The request runs in a shielded cancel scope (DA1) | `4 failed, 407 passed` |
| The body also carries `pocket_key` | `120 failed, 291 passed, 14 errors` |
| The lease id's variant bits are checked (DA2, DN2) | `8 failed, 403 passed, 8 errors` |
| A `408` is decoded as `PullTimeoutError` | `6 failed, 405 passed` |

### Wire facts and risks

Authoritative upstream pin: `BiscuitBin/pachinko`, branch `quint-spec`, commit `2df967e4149c31a71b515d55093835d84905494e` (`2df967e`, T51 landed; decision 0018 Section 1).

#### Wire facts from `docs/reference/http-api.md` at `2df967e`

| Wire fact | `http-api.md` section |
| --- | --- |
| `POST /leases/{lease_id}/ack` and `POST /leases/{lease_id}/nack` each take exact JSON body `{"consumer_id": "...", "record_key": "..."}`; unknown fields (including `pocket_key` before T60) are refused with `400 bad_request` (T54) | Routes |
| Both routes answer `200 {"expires_at": <int>}` (`at + --lease-ttl-ms`, where `at = max(clock, queue.latest)`); pre-T51 `{"outcome": "acked"}` or `{"outcome": "nacked"}` is superseded by T51 | Routes (table and mark paragraph) |
| First mark stands: a repeat `ack` or `nack` sets `expires_at` to `at + --lease-ttl-ms` just as a first mark does and answers that `expires_at`, changing nothing else; a repeat may answer the same `expires_at`, and nothing in the answer tells a repeat from a first mark; the opposite mark is refused with `409 mark_conflict` | Routes (mark paragraph) |
| Refusal check order: (1) `400 bad_request` (`lease_id` shape `8-4-4-4-12` lower-case hex UUID checked first, or invalid JSON/unknown field), (2) `409 lease_not_active` (ended or never-existed lease, including valid-shape non-v7 UUIDs such as UUIDv4), (3) `403 lease_not_yours`, (4) `404 record_not_held`, (5) `409 mark_conflict`; a refused action changes and resets nothing | Routes, Errors |
| Cross-cutting refusals and 11-row `(status_code, error)` refusal map with body `{"error": "<code>", "message": "<text>"}`, including `413 body_too_large`, `408 request_timeout`, and `503 not_ready` | Errors |
| Commands handed to the owner before `408` or disconnect are not withdrawn; during shutdown routes answer `503 not_ready` once the owner stops | Request timeout, Shutdown |

#### Risks (facts not stated in `http-api.md`)

| Fact relied on | Upstream source and section | Risk and mitigation |
| --- | --- | --- |
| `expires_at` comes from an anchored monotonic clock carrying startup wall-clock error and falling behind true wall time across a host suspend | `docs/decisions/0026-clock-model.md`, "Open point 7: the source" | Not owned by `http-api.md`. Documented explicitly on `MarkResult`, `PachinkoClient.ack`, and `PachinkoClient.nack` so callers never compare `expires_at` with local wall time. |
| Pinned service accepts empty `record_key` (via batch publish), while unlanded T60 will add `pocket_key` to `ack`/`nack` and key rules | `tickets/T60-record-names-and-put-route.md`, "Context" and "What exists today" | Router/implementation detail, not an `http-api.md` guarantee. `ack` and `nack` accept empty `record_key` in both library and CLI so held empty-key records can be settled, and omit `pocket_key` until T60 lands. |
| Exact set of operations that extend a lease (`pull`, `ack`, `nack`, `renew`) | `docs/project/terminology.md`, "The domain" ("Lease" row) | Stated in `terminology.md` alongside `http-api.md` ("Routes", mark paragraph). |
| Same-mark retry safety after `ProtocolError` (e.g. proxy `502`/`504` after the service applied the mark, or a malformed `200` body) | Inferred from `http-api.md` ("Routes", mark paragraph: a repeat sets `expires_at` and changes nothing else); not part of R1 or decision 0018's retry table (M1) | Kept in `docs/specs/settle.allium` (`04785cb`) and docstrings because the wire supports safe same-mark repeats fenced to `lease_id`, while noting `409 lease_not_active` after lease end is non-conclusive. |

### Spec divergence and decision 0018 overrides

- **Stale ticket 06 passages overridden by decision 0018 Section 1 (re-pin from `6778e9b` to `2df967e`, T51 landed):**
  - Wire summary lines 11–12 and 25 (`200 {"expires_at": <int>}` replaces `200 {"outcome": "acked" | "nacked"}`).
  - Library bullets 1 and 4 (`ack` and `nack` return `MarkResult(expires_at: int)`; pre-T51 `{"outcome": "acked" | "nacked"}` fails closed with `ProtocolError`).
  - Contract bullets 1–3 (Pact interactions for `ack`, `nack`, and repeat `ack` expect `200 {"expires_at": <int>}`).
  - T60 remains unlanded at `2df967e`: signatures are `ack(lease_id, consumer_id, record_key)` and `nack(lease_id, consumer_id, record_key)` with exact two-key body `{"consumer_id", "record_key"}` (no `pocket_key`).
- **`docs/specs/settle.allium` amendments (landed first on this branch):**
  - `04785cb`: Amended `AckAndNackWireContract` to also name `ClientClosedError` (in-flight client close, per maintainer ruling R1 of 2026-12-12) and `ProtocolError` (M1: inferred from `http-api.md` because a repeat changes only `expires_at`, not part of R1 or decision 0018's retry table) alongside `408` and transport failures as hiding a mark that may have landed, with safe same-mark retry using a working client.
  - `520c798`: Amended `AckAndNackWireContract` and `SettleRefusalCheckOrder` (DN5) so a repeat sets `expires_at` just as a first mark does, may answer the same value, and returns `MarkResult` with nothing telling a repeat from a first mark, and a refused action changes and resets nothing.
- Accepted decision records `0018` and `0019` were not edited.

### Status of README's "Ruled, not landed" items for ticket 06

- **T51 (0025 answers on `ack`/`nack`/`release`):** **Already landed** at `2df967e` (PR #93) and absorbed here (`200 {"expires_at": <int>}` -> `MarkResult`; pre-T51 `{"outcome": "acked" | "nacked"}` fails closed with `ProtocolError`).
- **T60 (`PUT /records/{*name}`, key rules, `InvalidRecordName`, `pocket_key` on `ack`/`nack`):** **Still unlanded — the ONLY item ticket 06 must absorb at the next re-pin.** Until T60 lands, `ack` and `nack` omit `pocket_key` (because T54 refuses unknown fields with `400 bad_request`) and accept empty `record_key`.
- **T46 (`nothing_claimed` on `pull`), T48 (signed 64-bit `rank`), and T52 (named refusals in spec/library/double):** Still unlanded; **change nothing on `ack` and `nack`** (T46 affects `pull` only; T48 affects publish `rank`; T52 keeps the refusal JSON envelope and 11-row status map unchanged).

### Known limits

- **Dash-prefixed arguments on earlier commands (HC1, predates ticket 06):** `publish` on `main` also prints help when given a record key of `--help`, and `pull` and `lease` parse their positional arguments the same way. No code change was made to those commands here; whether to document `--` on them is for the maintainer or ticket 10.
- **Literal `expires_at` in lease Pact tests (HA1/HN2, predates ticket 06):** `tests/test_pact_lease.py` also pins literal `expires_at` values rather than `match.int(...)`. No code change was made to `tests/test_pact_lease.py` here.
- **Wheel smoke help token matching (M3):** The wheel smoke check in `scripts/wheel_smoke.py` matches whole tokens anywhere in the help, so once ticket 07's summaries say `"lease"` it no longer notices a missing `lease` command; `tests/test_cli.py` does via `_has_command_row`.

### Process notes

- **Merge vs. rebase (DA4):** Ticket 06's Done bullet says rebase onto `main`, whereas the manager's brief overrides that with merge because a remote builder is live and force-push is forbidden.
- **Reviews:** `design` at `0163e1f` by Astra (DA1–DA4), Neon (DN1–DN8), and manager (M1–M2); `handback` round 1 at `d62d6f3` by Astra (HA1), Neon (HN1–HN3), and code review (HC1), all fixed in `1656908`; `handback` round 2 at `2ea6b45` by Astra (R2A1, fixed in `7d56e38`) and Neon (no findings); `handback` round 3 at `a2090c3` by Astra and Neon (no findings); manager finding M3 fixed in `1a36323`; `handback` round 4 at `6352189` by Astra (no findings) and Neon (R4N1–R4N3, addressed in `919df31` and this ticket). Neon's first round 4 run came back empty because a shell command was denied; the one re-run, in the no-shell form, completed. `handback` round 5 at `37ee474` by Astra and Neon (no findings).
- **Builder:** `gemini-4-neon-high` as a remote agent throughout, in one launch. The manager wrote `d62d6f3`, `a2090c3`, `d5d447f`, and the final hand-back commit, each while the builder was idle.
