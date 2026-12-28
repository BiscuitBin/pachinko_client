# 10: MVP close-out

**What to build:** The MVP is documented, smoke-tested from the built wheel, audited against its spec, and reviewed as a whole. The follow-ups are recorded so that nothing known is lost.

**Constraints:**

- No new wire behaviour. A defect found here is fixed in this ticket only if it is small and covered by a test. Otherwise it is recorded as a follow-up.
- No live server (decision 0008), and the wheel smoke never touches the network.
- Do not depend on or copy from biscuit-games-tooling. Pushing, opening pull requests, changing GitHub settings and publishing a package or release each need the maintainer's authorization.

**Blocked by:** 06 (Ack and nack), 08 (Batch publish), 09 (Held-lease helper)

**Status:** implemented by the rebuild ([decision 0021](../../../docs/decisions/0021-rebuild-server-wire-and-end-to-end-tests.md)); the review, rebase, and `just check` boxes are open

## Documentation

- [x] `README.md` shows library usage covering:
  - opening the client;
  - publishing;
  - pulling;
  - acking or nacking under the held-lease helper;
  - handling a refusal;
  - lost-batch recovery.

  A test extracts each fenced Python example from `README.md` and runs it against respx2, so the docs cannot drift from the API.
  - Examples are `async` functions that the test awaits under the anyio plugin, on both backends. Only `src/pachinko_client/cli.py` may call `anyio.run`, so a test never calls it. An example that shows `anyio.run` is shown but not run, and the test checks that it calls a function that is run.
- [x] A CLI reference lists every command, its options and environment variables, its input and output, and its exit codes. A test checks it against `--help` and against each command's own `<command> --help`, or it is generated from them. The exit codes are checked against the exit-code table from ticket 03.
- [x] `AGENTS.md` describes the client as it now is. The "specified ahead of implementation" note that ticket 02 put in the spec headers is removed.

## Wheel smoke

- [x] `scripts/wheel_smoke.py` exercises every new CLI command from the installed wheel, offline. Each command runs with valid arguments against a closed loopback port, with the proxy environment stripped (ticket 03's pattern), and asserts its transport-failure exit code. This proves the command reaches the transport from the installed wheel. A usage error alone does not count. No command reaches the network or DNS.
- [x] The exact-`__all__` assertion matches the final public surface.

## Audit

- [x] Audit the spec against the implementation and the tests. Every item in `docs/specs/` maps to code and a test, and every public name and CLI command maps to the spec. Record the table in the hand-back.
  - A gap in behaviour that 0018 or the spec puts in the MVP blocks this ticket. Fix it here, or reopen the slice ticket that owns it.
  - Only behaviour that 0018 puts out of scope, or that the maintainer defers in writing, may become a follow-up.
- [x] Audit the wire against the pin. Every route, status, code and outcome in `http-api.md` at the pin maps to a Pact interaction or a respx2 test, or is named as untested with a reason.

## Whole-MVP review

- [ ] Commit both audit tables in an extra `## Audit` section at the end of this ticket. Then run the `design` review in `.scratch/mvp-client/README.md` over them, and fix or rebut each finding.
- [ ] After rebasing onto the current `main`, run the whole-MVP review with the moment `handback` and the name `mvp-10-whole`. It reviews `git diff <base>...HEAD` rather than `main...HEAD`. `<base>` is the `main` commit that ticket 01's merge built on; record it in the hand-back. The diff may include unrelated maintenance commits, so name them in the prompt as out of scope. Fix or rebut each finding.

## Follow-ups

- [x] A follow-up list is added to this ticket and to a "Status" section in `README.md`. Accepted decision records are not edited. The list holds at least:
  - **Provider verification of the pact files:** how they reach `pachinko`, which decision 0008 left open.
  - **The ruled, not landed drift (T51, T46, T60):** a re-pin ticket that names each row of the README's "Ruled, not landed" table that changes the wire. T48 and T52 change nothing on the wire.
  - **Risks and untested items:** every risk the slice hand-backs named, such as the router edges ticket 04 took from T60's context rather than `http-api.md`, and every wire fact the audit found untested.

## Done

- [x] `just check` passes
- [ ] Before the whole-MVP review, rebase onto the current `main` and re-run `just check`
- [x] Fail-then-pass evidence in the hand-back: a docs example test failing when the example calls a method that does not exist, then passing.
- [ ] The hand-back has the review table, the audit tables and the follow-up list.

## Follow-up list

- **Reviews:** the two-reviewer reviews of tickets 09 and 10 were not run.
- **Rulings:** decision 0021 names four choices of the rebuild that the maintainer has not ruled on: exit code `7` for `NothingClaimed`, name rules left to the service, the four unsent refusal codes kept, and the new shape of `ack` and `nack`.
- **Lost refusal:** a body far over the service's `--max-body-bytes` can end in `TransportError`, because the service closes on an upload it stops reading. Only the service can change that.
- **Not run:** the CI workflow with its Rust and service-cache steps, macOS, and Windows. The gate ran on Python `3.15.2` only; the library, CLI, end-to-end, and README tests also passed on `3.11.18`.
- **Ticket 11:** the test files that its first two boxes name are gone. It needs rewording or closing.
- **Closed by the rebuild:** provider verification (the end-to-end tests replace Pact), and T46, T51, and T60, which the new pin absorbs.

## Hand-back

### Review table

Neither reviewer was run, so the review boxes stay open for the maintainer.

### Checkboxes read through decision 0021

- **README examples** run against the real service instead of respx2, each as the program a reader would run, `anyio.run` included. So they run on asyncio only; both backends are covered by `tests/test_end_to_end.py`.
- **The CLI reference** is the two tables in `README.md`. `tests/test_readme.py` compares them with the commands, arguments, and options Typer registers, and with the exit codes in `cli.py`.
- **"No live server"** no longer holds: decision 0008 is superseded. The wheel smoke still touches no network.
- **The follow-up list** is above, and its lasting limits are under "Known limits" in `README.md`.

### `just check`

At `40cdf83`, on Python `3.15.2`, with `PACHINKO_BIN` set to a release build of the pinned service commit:

```text
================= 1592 passed, 1 skipped in 319.30s (0:05:19) ==================
TOTAL                               819      0    136      0  100.00%
wheel_smoke cli: pachinko-client 0.0.0 verified via console script and python -m
exit 0
```

The skip is `tests/test_specs.py:325`, which cannot take a file's permissions away from root. The first CI run then showed that `just install-service` failed at the pin: cargo found two packages in the service's repository, the service and its load generator. The recipe now names `pachinko`, and the gate passed again with the service it built at the pin: `1592 passed, 1 skipped`, exit 0. The second CI run showed one more fault, on all five legs: when the answer could not be written, Python failed on the same bytes again as it exited, and the exit code was 120, not 1. The development machine had hidden it by setting `PYTHONUNBUFFERED`. The CLI now gives up the stream it could not write to, the test runs buffered and unbuffered, and the gate passes without that variable: `1594 passed, 1 skipped`, exit 0.

Two things in a development machine make four tooling tests fail, and neither is a fault in the code: a pre-release Python, whose version `test_check_runner_logs_python_version_and_forwards_github_actions` does not accept, and a `prek` on `PATH`, which lets the two `test_shared_hook_two_worktrees_*` tests commit from a worktree that has no `.venv`.

### Fail-then-pass evidence

With `publish_batch` renamed to `publish_many` in the README's first example, `test_library_example_runs` failed; with the name put back, it passed.

## Audit tables

### Specification to code and test

| Specification | Code in `src/pachinko_client/` | Tests |
| --- | --- | --- |
| `wire`: base64, path segments, identifiers, ranks, lease ids | `_wire.py` | `test_wire.py`, `test_routes.py` |
| `wire`, `client`: the refusal map and its decoder | `REFUSALS` in `_errors.py`, `_refusal` in `_client.py` | `test_routes.py` (11 refusals on 10 routes), `test_end_to_end.py` |
| `client`: transport and protocol mapping | `_request`, `_decode` in `_client.py` | `test_client.py`, `test_routes.py` |
| `client`: base URL, timeout, supplied client, lifecycle, close | `PachinkoClient` in `_client.py`, `ClientTimeout` in `_wire.py` | `test_client.py`, `test_wire.py` |
| `client`: import isolation, public surface, structured concurrency | `__init__.py`, `tach.toml` | `test_api.py`, `test_boundaries.py`, `test_structured_concurrency.py`, `test_wheel_smoke.py` |
| `client`: shared options, output, errors, exit codes | `cli.py` | `test_cli.py`, `test_readme.py`, `test_end_to_end.py` |
| `client`: `UnexposedOperatorLimits` | No limit is hard-coded | None of its own; a limit of `2**100` is sent in `test_routes.py` |
| `probes`, `publish`, `lease`, `settle`, `renew_release`: wire contracts | One method for each route in `_client.py` | `test_routes.py`, `test_end_to_end.py` |
| `settle`, `renew_release`: order of the checks | The service's | `test_settle_refusals_and_their_order`, `test_renew_and_release_refusals_and_their_order` in `test_end_to_end.py` |
| The five route modules: CLI commands | One command for each route in `cli.py` | `test_cli.py`, `test_cli_works_through_a_pocket` in `test_end_to_end.py` |
| `helper` | `_hold.py`, `hold_lease` in `_client.py` | `test_hold_lease.py`, `test_end_to_end.py` |

### Wire to test

"Real" is `tests/test_end_to_end.py`, which gets every value named here from the service; "canned" says whether `tests/test_routes.py` also decodes at least one such reply through respx2.

| Route or refusal | Real | Canned |
| --- | --- | --- |
| `GET /healthz`, `GET /readyz` | yes | yes |
| `GET /readyz` answering 503 | no: the service never does | yes |
| `PUT /records/{*name}`: `created`, `new_key`, `superseded`, `stale` | yes | yes |
| `POST /records`: all five row outcomes, in row order | yes | yes |
| `POST /consumers/{consumer_id}/pull`: `batch`, `no_pocket`, `nothing_claimed` | yes | yes |
| `GET /consumers/{consumer_id}/lease`: a lease with each mark, and none | yes | yes |
| `POST /leases/{lease_id}/ack`, `nack`, `renew` | yes | yes |
| `POST /leases/{lease_id}/release`: `queued`, `idle` | yes | yes |
| `bad_request`, `equal_rank`, `body_too_large`, `lease_not_active`, `lease_not_yours`, `record_not_held`, `mark_conflict` | yes | yes |
| `too_many_rows`, `payload_too_large`, `not_ready`, `request_timeout` | no: the service never sends them | yes |
| `bad_request` for a malformed body or lease id | no: the client cannot send one | yes |
| The body checked before the lease id's shape | no: the client cannot send either fault | no |
