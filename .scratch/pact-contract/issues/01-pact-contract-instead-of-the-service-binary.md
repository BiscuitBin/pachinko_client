# 01: A Pact contract instead of the service binary

**Status:** in progress

**Blocked by:** nothing. The branch is stacked on `claude/bold-curie-w724zk` (pull request 26).

**What to build:** This project no longer builds or runs the `pachinko` binary. What the service must honour is written once, as a table of interactions. The table is run through the library and the CLI against Pact's mock server, and written to a tracked contract that the service can be tested and developed against. [Decision 0022](../../../docs/decisions/0022-committed-pact-contract.md) says why and fixes the rules; read it first.

**Rulings by the maintainer (2026-12-28):**

- The pact file is committed to this repository.
- The contract is verified once against the pinned service, with a throwaway script that is not committed. Then it is handed off with a document of the provider states. No change to `BiscuitBin/pachinko` is part of this ticket.
- The work goes on its own branch, with a pull request stacked on pull request 26. The maintainer merges.

## The contract

- [x] `pact-python==4.3.0` is an exact development dependency, and `uv.lock` is updated with `just lock`
- [x] `tests/contract.py` holds the interactions, one row each: description, provider states, method, raw path, request body, status, reply, the library call with its result or error, and the CLI command with its standard input, exit code, and answer. Reuse `tests/routes.py` where it already says the same (`REFUSALS`, `LEASE_ID`)
- [x] It writes the contract from the table without running a test, in an order that does not depend on the tests, as indented JSON with a final newline and without `metadata.pactRust`
- [x] Every row's description is its own: Pact silently keeps only the last of two interactions with one description. The writer refuses a duplicate, writes into an empty directory, and checks that the file holds as many interactions as the table
- [x] Every JSON request row fixes `Content-Type: application/json`
- [x] `just pact` rewrites `pacts/pachinko-client-pachinko.json`, and its comment in the `Justfile` says so
- [x] `PACT_DO_NOT_TRACK` is set for every use of Pact, a plain `just py-test` included
- [x] `tests/test_contract.py` tests, on every row:
  - the library call against the mock server, on both backends;
  - the CLI command against the mock server, in process, as `tests/test_cli.py` runs it
- [x] `tests/test_contract.py` also tests that:
  - the tracked file is byte for byte what the table writes, with a failure message that names `just pact`;
  - a request that differs from its row fails (a control, one case each for the path's encoding, the body, the action of a lease route, and the same bytes sent as `text/plain`);
  - every interaction starts from `the queue is empty`;
  - the states used, and their parameter names, are exactly those `pacts/README.md` lists

### Provider states

| State | Parameters | The service has done this | Returns |
| --- | --- | --- | --- |
| `the queue is empty` | optional `max_body_bytes` | started afresh, with `--max-body-bytes` if given | — |
| `records are queued` | `records`, the rows of `POST /records` | answered that batch publish | — |
| `a consumer holds a lease` | `consumer_id`, `limit` | answered that pull with a batch | `lease_id` |
| `a held record is marked` | `consumer_id`, `pocket_key`, `record_key`, `mark` (`acked` or `nacked`) | answered that ack or nack under the consumer's lease | — |
| `the lease is released` | `consumer_id` | answered a release of the consumer's lease | — |

A lease route's path is a regular-expression matcher over the whole path, with the generator `ProviderState` and the expression `/leases/${lease_id}/<action>`. A `type` matcher would accept every path. Pact matches a regular expression against the whole string. The generator is only for a lease that the states made, whether it is still held or was released. A lease id that was never granted is a literal path with a well-formed UUIDv4, and its row has no lease that the generator could name instead.

### Interactions

Names come from the README where it has them: consumer `consumer-1`, pocket `invoices/eu`, records `7` (payload `send`) and `8` (payload `\xff`), rank 1, limit 10.

| Route | Rows |
| --- | --- |
| `GET /healthz`, `GET /readyz` | 200 `ok`; 204 |
| `PUT /records/{*name}` | `created` (README record `7`); `new_key`, `superseded` and `stale`, which between them carry a pocket key with `/`, a space, `?` and a non-ASCII letter, a record key holding a literal `%2F`, payloads that are not UTF-8 and empty, and the ranks `-2^63` and `2^63 - 1`; `equal_rank` (README); `bad_request` for the record key `b/c`; `body_too_large` under `max_body_bytes` |
| `POST /records` | the README's two rows; one batch with all five outcomes; `bad_request` for a second row whose record key is `..`; `body_too_large` |
| `POST /consumers/{consumer_id}/pull` | the README's batch of two records; its batch of one record, for the shell example; a batch for a consumer id with `/`; `no_pocket`; `nothing_claimed` at limit 0, once with an empty queue and once with a pocket queued; an empty batch at limit 0 under a lease; an empty batch at limit 10 when every record of the pocket is held |
| `GET /consumers/{consumer_id}/lease` | the README's unsettled record; a lease with one record of each mark; 204 |
| `POST /leases/{lease_id}/ack` and `/nack` | each: 200; 200 for a repeat; `lease_not_active` for an id never granted, sent for an unknown record; `lease_not_yours` for an unknown record; `record_not_held`, three times: an unknown key in the lease's pocket, two empty keys, and another pocket with the key of a record that carries the opposite mark; `mark_conflict` |
| `POST /leases/{lease_id}/renew` | 200; `lease_not_active` for an id never granted, and after a release; `lease_not_yours` |
| `POST /leases/{lease_id}/release` | 200 `idle`, once with both README records marked and once with the only record acked; 200 `queued`; `lease_not_active` for an id never granted, and after a release; `lease_not_yours` |

## Where each service test goes

Nothing in `tests/test_end_to_end.py` disappears without a line here. Correct a line that turns out wrong, and say so in the hand-back.

| Test in `tests/test_end_to_end.py` | Goes to |
| --- | --- |
| `test_probes` | contract |
| `test_publish_answers_what_became_of_the_record` | contract, one row for each outcome |
| `test_marks_stay_until_the_lease_ends` | contract for each request and reply. Dropped: that marks take effect at the release, and that `expires_at` never falls. Both are the service's behaviour across requests |
| `test_pull_of_nothing` | contract |
| `test_bad_record_name_is_refused_on_both_publish_routes` | contract, one bad name for each route. Dropped: the other bad names, that nothing is stored, and that the message names row 2, because the wire says a message may change; and the service owns the rules (decision 0021). The client sending dot segments and empty segments as given stays in `tests/test_routes.py` |
| `test_equal_rank_is_refused` | contract. Dropped: that nothing changes |
| `test_body_over_the_limit_is_refused` | contract, both routes. Dropped: that nothing is stored |
| `test_body_far_over_the_limit_may_lose_its_refusal` | dropped: a race on the service's side. `tests/test_client.py` covers a transport error, and the README keeps the known limit |
| `test_settle_refusals_and_their_order` | contract. Requests are chosen so that later checks would refuse them too |
| `test_renew_and_release_refusals_and_their_order` | contract |
| `test_lapsed_lease_is_over` | dropped: a lapse is the service's behaviour. `lease_not_active` is in the contract |
| `test_hold_lease_outlives_the_ttl_and_releases`, `test_hold_lease_reports_a_lapse` | `tests/test_hold_lease.py`, which already fakes both. Its fake service looks only at the last path segment, so it now also checks the whole path and the body of every renewal and release, against the lease id and consumer the test held. Name the tests in the hand-back |
| `test_cli_works_through_a_pocket` | the contract's CLI run, one command at a time, and the README's shell example |
| `test_cli_reports_an_answer_it_cannot_print` | moves to `tests/test_cli.py`, all four cases, against a mock server that answers `healthz` |
| `test_cli_reports_every_refusal_the_service_sends` | the contract's CLI run |
| `test_missing_service_binary_fails_the_test` | dropped with `service_binary` |
| `tests/test_readme.py`, three examples | run against mock servers that serve the contract rows the example needs. The shell example uses record `7` in place of `9`, and its own pull and release rows with that one record, so that the replies it is shown could follow one another |

## What goes

- [x] `tests/test_end_to_end.py`; `service_binary`, `start_service`, `service_url` and `INSTALLED_SERVICE` in `tests/conftest.py`
- [x] `install-service` in the `Justfile`, its call in `scripts/initialize.sh`, `.service-commit`, `.tools/` in `.gitignore` and `taplo.toml`, and every use of `PACHINKO_BIN`
- [x] the Rust and service-cache steps in `.github/actions/setup/action.yml`, and what `tests/test_ci_workflow.py` asserts of them. The validator refuses an action that installs Rust, with a mutation that proves it. No other assertion or mutation there gets weaker
- [x] `test_the_pinned_service_is_the_specified_one_and_is_built_by_initialize`. In its place, one test that `docs/specs/wire.allium` and `docs/terminology.md` name the same full commit
- [x] the link to `.service-commit` in decision 0021 becomes plain code, because its target is gone. Its words stay
- [x] every other mention: `.github/workflows/ci.yml`, `AGENTS.md` (setup, the end-to-end rule, the review focus), `CONTRIBUTING.md`, `README.md`, `docs/terminology.md`. Say what is true now, in the voice each file already has. The README keeps how to install and run a service, because a reader needs one

## What is added

- [x] In `tests/test_routes.py`, a test that each lease action puts the id it was given into its path, with two different ids. Pact's mock server accepts any well-formed id there, and `ROUTES` always uses the same one. Show it failing against a client that sends a constant
- [x] `docs/decisions/0022-committed-pact-contract.md`, its row in the index, and 0021's status line pointing to it. No accepted record changes otherwise
- [x] `pacts/README.md`, the hand-off to the service. Correct it where the finished contract differs

## Done when

- [ ] `just check` passes in a worktree whose `.tools/` is gone and with no `cargo` on `PATH`, and coverage stays at 100% (the baseline on `e960315`: 1595 tests, 100.00%) — MANAGER TO RUN
- [ ] the manager has verified `pacts/pachinko-client-pachinko.json` against the binary at `896f3351e3d120f485a869c604dccabedc15d270`, and has shown that a changed contract fails; both runs are in the hand-back — MANAGER TO RUN
- [ ] both reviews at both moments (`design`, `handback`) are worked through, as `.scratch/mvp-client/README.md` describes, with the models named in the hand-back — MANAGER TO RUN (`handback`)
- [x] `docs/specs/` is unchanged: this ticket changes how behaviour is tested, not behaviour

## Hand-back

### Review table

| Moment | Reviewer / model | Commit | Outcome |
| --- | --- | --- | --- |
| `design` (round 1) | MANAGER TO FILL | `7f00940` | Applied in `a2d0d18` (single `PACT_DO_NOT_TRACK` in `tests/contract.py`, bidirectional state/optional-param check, duplicate-description guard & interaction count check, `text/plain` control, never-granted UUIDv4 literal paths vs released-lease generator) and `5aeeb46` (two-id lease test, `hold_lease` path/body check). |
| `design` (round 2) | MANAGER TO FILL | `f241535` | Applied in `f241535` (bad record names `b/c` and `..` on `body_too_large` rows; `other` consumer on released-lease `renew`/`release`; `pacts/README.md` clarifications for `{"records": [...]}`, percent-encoded `consumer_id`, and keeping `lease_id` across release; `Returns` vs `${...}` check in `tests/test_contract.py`; `pact` in `DEV_ONLY_MODULES`), `5aeeb46` (Pact mock server for README and moved CLI test), `8de23a8`, and Step 5 docs. |
| `handback` (round 1) | MANAGER TO FILL | `c4b73d3` | Applied all 13 hand-back review fixes in `c4b73d3` (literal lease paths on serve with generator/regex only in `render_contract` + rendered-JSON lease-path check; second UUIDv7 `SECOND_LEASE_ID` and `expires_at=42` on `c/1` pull and marks lease rows; unsorted-by-key record order on those two rows; limit-0 under-lease row queues 2 records and holds with limit 1; exact `type(got) is type(expected)` check for `StrEnum`; non-refusal coverage check for every route in `routes.ROUTES`; bytes contract rendering/comparison + `REPO_ROOT`; `trust_env=False` on raw `httpx2` controls; parametrized `hold_lease` renewal test; dropped `@needs_posix` on moved CLI test; `rustc` in `rust_install_re` + mutation and `rustup`/`cargo` in `DISALLOWED_DIRECT_CI_TOOLS`; `POST /consumers/{consumer_id}/pull` in `pacts/README.md`; tightened `AGENTS.md` `respx2` wording). Re-verification: MANAGER TO RUN. |

### Fail-then-pass evidence

1. **Contract scaffold (`tests/test_contract.py`):**
   - Before `tests/contract.py` existed: `pytest tests/test_contract.py` failed during collection with `ModuleNotFoundError: No module named 'contract'`.
   - Before `pacts/pachinko-client-pachinko.json` was written: `test_tracked_contract_is_up_to_date` failed with ``AssertionError: Missing .../pacts/pachinko-client-pachinko.json: run `just pact` ``.
   - After `python tests/contract.py` (at `c4b73d3`, `tests/contract.py` at 697 lines): all 170 tests in `tests/test_contract.py` (50 interactions × library on `asyncio` and `trio` + CLI in-process + tracked-file bytes check, duplicate-description, `ROUTES` non-refusal coverage, `Content-Type`, rendered lease-path generator/literal check, empty-queue, `pacts/README.md` bidirectional state/parameter/return checks, and 6 mismatch controls) pass.

2. **Two-id lease path test (`tests/test_routes.py::test_lease_actions_put_the_given_id_in_the_path`):**
   - Temporarily broke `src/pachinko_client/_client.py` (`_on_lease`) to hardcode `/leases/0197c2f0-0000-7000-8000-000000000001/{action}` instead of encoding the passed `lease_id`.
   - Failure (`pytest tests/test_routes.py::test_lease_actions_put_the_given_id_in_the_path --tb=line`): 8 failed (all 4 actions `ack`, `nack`, `renew`, `release` on both `asyncio` and `trio`):

     ```text
     At index 1 diff: '/leases/0197c2f0-0000-7000-8000-000000000001/renew' != '/leases/0197c2f0-0000-4000-8000-000000000002/renew'
     At index 1 diff: '/leases/0197c2f0-0000-7000-8000-000000000001/release' != '/leases/0197c2f0-0000-4000-8000-000000000002/release'
     FAILED tests/test_routes.py::test_lease_actions_put_the_given_id_in_the_path[asyncio-ack]
     FAILED tests/test_routes.py::test_lease_actions_put_the_given_id_in_the_path[asyncio-nack]
     FAILED tests/test_routes.py::test_lease_actions_put_the_given_id_in_the_path[asyncio-renew]
     FAILED tests/test_routes.py::test_lease_actions_put_the_given_id_in_the_path[asyncio-release]
     FAILED tests/test_routes.py::test_lease_actions_put_the_given_id_in_the_path[trio-ack]
     FAILED tests/test_routes.py::test_lease_actions_put_the_given_id_in_the_path[trio-nack]
     FAILED tests/test_routes.py::test_lease_actions_put_the_given_id_in_the_path[trio-renew]
     FAILED tests/test_routes.py::test_lease_actions_put_the_given_id_in_the_path[trio-release]
     ============================== 8 failed in 0.36s ===============================
     ```

   - Restored `src/pachinko_client/_client.py`: all 8 passed.

3. **`hold_lease` fake service path/body checks (`tests/test_hold_lease.py`):**
   - Replaces `test_hold_lease_outlives_the_ttl_and_releases` via `tests/test_hold_lease.py::test_renews_at_every_interval_then_releases` (now parametrized over `(LEASE_ID, "c")` and `(OTHER_LEASE_ID, "c/1")`), and `test_hold_lease_reports_a_lapse` via `tests/test_hold_lease.py::test_ended_lease_is_not_released` (`lease_not_active` case). `Service._answer` asserts `request.method == "POST"`, `request.url.raw_path.decode() == f"/leases/{self.lease_id}/{action}"`, and `json.loads(request.content) == {"consumer_id": self.consumer_id}` on every renewal and release.
   - Temporarily broke `src/pachinko_client/_hold.py` (`_try_renew`) to pass `"wrong"` as `consumer_id`:

     ```text
     tests/test_hold_lease.py:178: assert LeaseLostError('Lease 0197c2f0-0000-7000-8000-000000000001 of \'c\' was lost: AssertionError("assert {\'consumer_id\':...\\n  \\n  Differing items:\\n  {\'consumer_id\': \'wrong\'} != {\'consumer_id\': \'c\'}\\n  Use -v to get more diff")') is None
     FAILED tests/test_hold_lease.py::test_renews_at_every_interval_then_releases[asyncio]
     FAILED tests/test_hold_lease.py::test_renews_at_every_interval_then_releases[trio]
     ============================== 2 failed in 0.30s ===============================
     ```

   - Temporarily broke `src/pachinko_client/_hold.py` (`_release`) to pass `"wrong"` as `consumer_id`:

     ```text
     tests/test_hold_lease.py:178: assert LeaseReleaseError('Release of lease 0197c2f0-0000-7000-8000-000000000001 of \'c\' failed: AssertionError("assert {\'co...\\n  \\n  Differing items:\\n  {\'consumer_id\': \'wrong\'} != {\'consumer_id\': \'c\'}\\n  Use -v to get more diff")') is None
     FAILED tests/test_hold_lease.py::test_renews_at_every_interval_then_releases[asyncio]
     FAILED tests/test_hold_lease.py::test_renews_at_every_interval_then_releases[trio]
     ============================== 2 failed in 0.41s ===============================
     ```

   - Restored `src/pachinko_client/_hold.py`: all tests in `tests/test_hold_lease.py` passed.

4. **Exact lease id path on mock server (`c4b73d3`, review item 1):**
   - Temporarily broke `src/pachinko_client/_client.py` (`_on_lease`) to send `0197c2f0-0000-7000-8000-000000000003` (another valid UUIDv7) instead of the passed `lease_id`.
   - Failure (`pytest -p no:tach -q --tb=line` on `ack marks a held record`, both backends):

     ```text
     E   pact.error.MismatchesError: Mismatches:
           (1) Request not found: POST /leases/0197c2f0-0000-7000-8000-000000000003/ack: {'body': {'consumer_id': 'consumer-1', 'pocket_key': 'invoices/eu', 'record_key': '7'}, 'headers': {'accept': '*/*', 'accept-encoding': 'gzip, deflate, zstd', 'connection': 'keep-alive', 'content-length': '72', 'content-type': 'application/json', 'host': 'localhost:41509', 'user-agent': 'python-httpx2/2.18.1'}}
           (2) Missing request: POST /leases/0197c2f0-0000-7000-8000-000000000001/ack: {'body': {'consumer_id': 'consumer-1', 'pocket_key': 'invoices/eu', 'record_key': '7'}, 'headers': {'Content-Type': 'application/json'}}
     FAILED tests/test_contract.py::test_library_honours_contract_row[asyncio-ack marks a held record]
     FAILED tests/test_contract.py::test_library_honours_contract_row[trio-ack marks a held record]
     2 failed in 0.25s
     ```

   - Restored `src/pachinko_client/_client.py`: both passed.

5. **Second `lease_id` and `expires_at` (`c4b73d3`, review item 2):**
   - Temporarily broke `src/pachinko_client/_wire.py` (`_lease_fields`) to return hardcoded `LeaseId("0197c2f0-0000-7000-8000-000000000001")` and `expires_at = 9`.
   - Failure (`pytest -p no:tach -q --tb=line` on both `c/1` pull and marks lease rows, both backends):

     ```text
     E   AssertionError: assert Batch(lease_i...payload=b''))) == Batch(lease_i...payload=b'')))
           Differing attributes:
           ['lease_id', 'expires_at']
           Drill down into differing attribute lease_id:
             lease_id: LeaseId(value='0197c2f0-0000-7000-8000-000000000001') != LeaseId(value='0197c2f0-0000-7000-8000-000000000003')...
     FAILED tests/test_contract.py::test_library_honours_contract_row[asyncio-pull returns a batch for a consumer id with a slash]
     FAILED tests/test_contract.py::test_library_honours_contract_row[asyncio-lease returns one record of each mark]
     FAILED tests/test_contract.py::test_library_honours_contract_row[trio-pull returns a batch for a consumer id with a slash]
     FAILED tests/test_contract.py::test_library_honours_contract_row[trio-lease returns one record of each mark]
     4 failed in 0.26s
     ```

   - Restored `src/pachinko_client/_wire.py`: all 4 passed.

6. **Unsorted-by-key record order (`c4b73d3`, review item 3):**
   - Temporarily broke `src/pachinko_client/_wire.py` (`decode_pull` and `decode_lease`) to sort decoded records by `record_key`.
   - Failure (`pytest -q --tb=line` on both `c/1` pull and marks lease rows, both backends):

     ```text
     Drill down into differing attribute records:
       records: (PulledRecord(record_key='a', rank=2, payload=b''), PulledRecord(record_key='z', rank=1, payload=b'\xff\x00')) != (PulledRecord(record_key='z', rank=1, payload=b'\xff\x00'), PulledRecord(record_key='a', rank=2, payload=b''))
     Drill down into differing attribute records:
       records: (HeldRecord(record_key='acked', rank=2, payload=b'\xff\x00', mark=<Mark.ACKED: 'acked'>), HeldRecord(record_key='nacked', rank=3, payload=b'', mark=<Mark.NACKED: 'nacked'>), HeldRecord(record_key='unsettled', rank=1, payload=b'later', mark=<Mark.UNSETTLED: 'unsettled'>)) != (HeldRecord(record_key='unsettled', rank=1, payload=b'later', mark=<Mark.UNSETTLED: 'unsettled'>), ...)
     FAILED tests/test_contract.py::test_library_honours_contract_row[asyncio-pull returns a batch for a consumer id with a slash]
     FAILED tests/test_contract.py::test_library_honours_contract_row[asyncio-lease returns one record of each mark]
     FAILED tests/test_contract.py::test_library_honours_contract_row[trio-pull returns a batch for a consumer id with a slash]
     FAILED tests/test_contract.py::test_library_honours_contract_row[trio-lease returns one record of each mark]
     4 failed in 0.35s
     ```

   - Restored `src/pachinko_client/_wire.py`: all 4 passed.

7. **Exact `StrEnum` type check (`c4b73d3`, review item 5):**
   - Temporarily broke `src/pachinko_client/_wire.py` (`decode_publish`) to return the raw `str` outcome instead of `PublishOutcome(...)` (which still passes `got == expected` because `PublishOutcome` is a `StrEnum`).
   - Failure (`pytest -q --tb=line` on `publish creates a record`, both backends):

     ```text
     E   AssertionError: assert <class 'str'> is <enum 'PublishOutcome'>
          +  where <class 'str'> = type('created')
          +  and   <enum 'PublishOutcome'> = type(<PublishOutcome.CREATED: 'created'>)
     tests/test_contract.py:81: AssertionError: assert <class 'str'> is <enum 'PublishOutcome'>
     FAILED tests/test_contract.py::test_library_honours_contract_row[asyncio-publish creates a record]
     FAILED tests/test_contract.py::test_library_honours_contract_row[trio-publish creates a record]
     2 failed in 0.33s
     ```

   - Restored `src/pachinko_client/_wire.py`: both passed.

### Verification runs

- **Step 1 smoke verification against the real service:** 3 of 3 verified by the manager on `4af8e51`.
- **Step 2 full 50-interaction verification against the real service:** 50 of 50 verified by the manager (every changed status and reply caught) before the `7293567` refactor.
- **Re-verification of updated 50-interaction contract (`c4b73d3`) against the real service (`896f3351e3d120f485a869c604dccabedc15d270`) and changed-contract failure control:** MANAGER TO RUN.
- **Full `just check` (no `.tools/`, no `cargo` on `PATH`, including `prek` hooks):** MANAGER TO RUN (`just` and warmed `prek` hook caches are not installed in the builder sandbox).
- **Direct recipe equivalents run in the builder sandbox on `c4b73d3` (no `.tools/`):**
  - `uv lock --check --offline` & `python scripts/check_lockfile.py`: passed (60 packages).
  - `ruff check .`, `ruff format --check .`, `python scripts/check_py_lint.py`: passed (46 files).
  - `mypy` & `python scripts/check_py_typecheck.py`: passed (46 source files).
  - `tach check`, `tach check-external`, `python scripts/check_boundaries.py`: passed.
  - `python scripts/check_toml.py`: passed (8 TOML files).
  - `UV_OFFLINE=1 python scripts/spec_gate.py`: passed (`8 files, 0 errors, 0 warnings, 4 info, 0 findings, 0 unreadable: passed`).
  - `python scripts/secret_scan.py`: passed (`gitleaks`, `detect-private-key`).
  - `python scripts/wheel_smoke.py`: passed (`sdist`, `api`, `cli`, with `"pact"` in `DEV_ONLY_MODULES`).
  - Coverage run on all 16 non-`just` test files (`test_api`, `test_async`, `test_ci_workflow`, `test_cli`, `test_client`, `test_contract`, `test_copyright`, `test_hold_lease`, `test_policy_checks`, `test_readme`, `test_renovate_config`, `test_respx2`, `test_routes`, `test_snapshot_views`, `test_structured_concurrency`, `test_wire`): **1587 passed**, `TOTAL 824 stmts, 0 miss, 136 branches, 0 partial, 100.00%`.

### Corrections to the table of tests

None required: every row of the table above matched as written. In addition, per the second design review and hand-back review:

- both `body_too_large` rows use invalid record names (`b/c` on `PUT`, `..` on `POST`) so the size check must precede name validation;
- both released-lease `lease_not_active` rows (`renew` and `release`) are sent by `"other"` so `lease_not_active` must precede `lease_not_yours`;
- `pull returns a batch for a consumer id with a slash` and `lease returns one record of each mark` queue records in non-key-sorted order and answer with a second valid UUIDv7 lease id and `expires_at = 42`;
- `pull extends a lease with an empty batch at limit 0` queues two records and holds the lease with `limit = 1`;
- `tests/test_hold_lease.py` replaces `test_hold_lease_outlives_the_ttl_and_releases` (`test_renews_at_every_interval_then_releases`, parametrized over `(LEASE_ID, "c")` and `(OTHER_LEASE_ID, "c/1")`) and `test_hold_lease_reports_a_lapse` (`test_ended_lease_is_not_released`, `lease_not_active` case).

### Spec divergence

None (`docs/specs/` is unchanged; `git diff docs/specs/` is empty).
