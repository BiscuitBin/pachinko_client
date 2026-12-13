# 03: Tracer: health and readiness end to end

**What to build:** The thinnest route goes through every layer, and this ticket builds every seam the later slices share. After it:

- the library has the client that decision 0018 names, with its lifecycle, and the health and readiness methods;
- the CLI has a command, or commands, for both probes;
- the shared pieces are in place:
  - the refusal decoder, the error hierarchy and the transport-error mapping;
  - the shared wire codecs: the path-segment encoder, payload base64, the rank range check and the lease-id type, as 0018 decided;
  - the CLI's single `anyio.run` entry, the shared CLI options and output, and the exit-code mapping.

The later slices only add routes to these seams.

The wire at the pin (`http-api.md`, "Routes" and "`GET /readyz`"):

- `GET /healthz` answers 200 with the text `ok`.
- `GET /readyz` answers 204 with no body while the service is serving. While it is starting or stopping it answers 503 `{"error": "not_ready", "message": "starting"}` or `"stopping"`.
- Neither probe is bounded by the service's request timeout.

Every refusal on every route has the body `{"error": code, "message": text}`, and one fixed map gives each code its status (`http-api.md`, "Errors"). No route answers 500.

**Constraints:**

- Follow decision 0018 and the spec from ticket 02. Where the implementation has to differ, amend the spec first on this branch and say so in the hand-back.
- Async code uses `anyio` under structured concurrency (decision 0012). Only `src/pachinko_client/cli.py` calls `anyio.run`, and every async test runs on asyncio and trio.
- No mocks (decision 0011). HTTP test doubles are Pact and respx2 only. `import pachinko_client` never imports `typer`, `click` or `rich`.
- AGENTS.md forbids weakening positive controls. Every control changed here keeps its strength, as the criteria below spell out.
- Do not depend on or copy from biscuit-games-tooling. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 02 (Draft the client's Allium spec), which must be signed off

**Status:** ready-for-agent

## Library

- [ ] The client is an async context manager that owns one `httpx2.AsyncClient`, with the base URL, timeouts and `trust_env` that decision 0018 chose. Tests prove that:
  - leaving the context closes the transport, including when the body raises or is cancelled;
  - using the client after it is closed fails as 0018 says.
- [ ] Health and readiness methods return the types 0018 names. `healthz` checks for 200 and the text `ok`. `readyz` maps 204 to ready, and 503 `not_ready` to not-ready with its message, as 0018 says.
- [ ] The refusal decoder covers every code in the "Errors" table at the pin, and turns each into an error or a value as 0018's error model says. It is tested table-driven through respx2, one case per code and status. It also handles each of these as 0018 decided, with a test for each:
  - an unknown code;
  - a known code at the wrong status;
  - a body that is not JSON;
  - JSON without `error`;
  - an unexpected status with no error body.
- [ ] Transport errors are mapped as 0018 says and tested through respx2: connect error, read timeout and a closed connection.
- [ ] 408 `request_timeout` and 503 `not_ready` are never retried automatically. A respx2 test asserts the route was called exactly once.
- [ ] One shared path-segment encoder builds every path the client sends. It percent-encodes keys, consumer ids and lease ids as 0018 says. Tickets 04–07 use it and do not write their own.
  - Table-driven tests cover a plain value and values with `/`, `%`, `?`, `#`, a space and non-ASCII text, and assert the exact encoded segment.
  - `.` and `..` are unreserved, so a plain percent-encoder leaves them as they are, and URL normalization then removes them, sending `/consumers/../pull` as `/pull`. The encoder encodes them as `%2E` and `%2E%2E`, or refuses them, as 0018 decided. A test asserts the exact path sent for each, through respx2.
- [ ] The other shared wire codecs exist and are unit-tested here: payload bytes to padded standard base64 and back, the signed 64-bit rank range, the key and consumer-id validation 0018 chose (for values in a path and in a JSON body), and the lease-id type 0018 chose. Tickets 04–08 use them. 04 and 05 run in parallel, so neither may write its own.

## CLI

- [ ] The probe command or commands that 0018 names exist. Each prints JSON on stdout as 0018 says, and exits with 0018's code for each outcome. Tests cover healthy, a `healthz` body that is not `ok`, ready, not ready, transport failure and a missing base URL.
- [ ] The shared CLI options that 0018 chose, such as the base URL, live in one place that later commands reuse.
- [ ] The exit-code mapping is one table from each error class and data outcome to its exit code, as 0018 decided. This ticket fills in the rows for what exists after it: every refusal code, transport failures, a missing base URL, healthy and ready. Each later slice adds the rows for its own data outcomes, such as `no_pocket`. A table-driven test covers every row, so a later slice adds rows, not branches.
- [ ] `cli.py` is the only caller of `anyio.run`, through one entry helper that later commands reuse. `tests/test_structured_concurrency.py` still passes unchanged, or is tightened.
- [ ] `--help` lists the new commands. The existing version and help guarantees, and their tests, still pass.

## Tests and harnesses

- [ ] The placeholder Pact healthz interaction in `tests/test_pact.py` is replaced by interactions driven through the real client. There is one for `healthz` and one each for `readyz` serving, starting and stopping.
  - Keep the harness tests (mismatch, no-write and proxy-environment) and point them at the real client where they can.
- [ ] The placeholder respx2 healthz test in `tests/test_respx2.py` becomes a real client test. The unmatched-request control and `test_httpx_package_is_not_installed` are kept.
- [ ] Every new async test runs on asyncio and trio, through the shared `anyio_backend` fixture with no local parametrization.

## Gates that pinned "version only"

Each of these was a positive control for a version-only surface. Each one moves to the new public surface without losing strength.

- [ ] **`tach.toml`:** `[[interfaces]] expose` lists exactly the public names the CLI imports, in the same change as the code. A public name that only library callers use goes in `__all__` and not in `expose`.
  - Several controls find `expose = ["__version__"]` by its literal text: `tests/test_boundaries.py` (about lines 239, 418, 618 and 619) and `scripts/check_boundaries.py` (about line 291). Change each one to read and rewrite the `expose` array through the parsed TOML, or a pattern that matches the array whatever it holds, so later slices can grow `expose` without touching the controls. `taplo` may wrap the array across lines. Each control must still rewrite the array and still fail.
  - The control in `scripts/check_boundaries.py`, which drops the exposed name and expects `tach check` to fail naming it, must still drop a name the CLI really imports and must still fail.
  - The private-symbol control is kept.
- [ ] **`unused_external_dependencies`:** flip it to `"error"`. Decision 0017 assigns this to the first wire ticket.
  - Update the exact-config assertion and its rule-weakening controls in `tests/test_boundaries.py`, about lines 230–250 and 610–630, so that setting it back to `"off"` or `"warn"` fails.
  - Add the positive control that the rule needs, because none exists yet. In `scripts/check_boundaries.py`, on a throwaway copy, declare a runtime dependency that nothing imports, and expect `tach check-external` to fail. `tests/test_boundaries.py`'s weakening test then proves that setting the rule back to `"off"` or `"warn"` makes the control fail.
  - Rename and rewrite `test_throwaway_declared_runtime_deps_pass_even_while_unused_off` (about line 550), because its premise no longer holds.
  - If a declared runtime dependency is still unused, stop and report. Do not drop the dependency to make the flip pass.
- [ ] **`tests/test_boundaries.py`:** the assertion that the CLI imports exactly `__version__` from the library (about line 412) becomes an exact list of the CLI's imports, not a subset check. The no-expose control still fails on the real CLI.
- [ ] **The stated-exactly `tach.toml`:** `test_tach_toml_matches_ticket_13_configuration` (about line 249) compares `tach.toml` byte for byte with the configuration block in bootstrap ticket 13. That ticket is closed and must not be edited.
  - Move the stated-exactly block to a document every later ticket may edit, and point the test at it. Use a plain document such as `docs/boundaries.md`, not a decision record, because accepted records are not edited. The comparison stays byte for byte.
  - Later tickets update that block in the same change as `tach.toml`.
- [ ] **`tests/test_api.py`:** `test_public_api_exports_only_version` (about line 64) becomes an exact comparison with the new `__all__`, renamed to match.
- [ ] **`scripts/wheel_smoke.py`:** the `__all__ == ["__version__"]` assertion (about line 384) becomes an exact comparison with the new `__all__`.
  - It also runs the probe command from the installed wheel against `http://127.0.0.1:<port>`, a loopback port that nothing listens on (as in `tests/test_pact.py`), and asserts the transport-failure exit code.
  - It strips the proxy environment variables (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and their lower-case forms), so the request never leaves the machine. Never use a `.invalid` host: resolving it can reach DNS or a proxy.
- [ ] **Throwaway controls that stub the package:** many controls overwrite `__init__.py` on a throwaway copy with `__version__ = '0.0.0'` plus one bad line. They are in `tests/test_boundaries.py` (about lines 339 and 514–605) and `scripts/check_boundaries.py` (about lines 239, 363, 382 and 394). Once the package has more modules and the CLI imports more names, check that each control still fails for the reason it names, and not for an unrelated reason such as a missing name. Adjust the stub where needed, without weakening the control.
- [ ] **Package file lists in `scripts/wheel_smoke.py`:** `REQUIRED_PACKAGE_FILES` and `REQUIRED_SDIST_FILES` list the files a wheel and an sdist must contain. Add every new module, so a build that drops one fails. Later slices do the same for their modules.
- [ ] **Decision 0017:** not edited, because the flip carries out what it decided. The hand-back says the flip that 0017 assigned to the first wire ticket is done.
- [ ] **Docs:** the "no wire behaviour" sentences in `AGENTS.md` and `README.md` now say what the client does today and that the other routes follow in `.scratch/mvp-client/`.

## Done

- [ ] `just check` passes
- [ ] Commit the spec confirmation or amendment and a test plan (an extra `## Test plan` section in this ticket). The test plan lists every existing test or script assertion that assumes the version-only package, found with a search of `tests/` and `scripts/`, and says how each one moves without losing strength. Then run the `design` review in `.scratch/mvp-client/README.md`, and fix or rebut each finding before you implement.
- [ ] Before hand-back, rebase onto the current `main` and resolve conflicts in the shared files the README lists by keeping every gate already on `main`. Re-run `just check`, then run the `handback` review, and fix or rebut each finding.
- [ ] Fail-then-pass evidence in the hand-back:
  - the Pact test failing on a wrong path, then passing;
  - the decoder test failing on an unknown code before fail-closed handling exists, then passing;
  - each moved control failing once it is weakened, then passing once it is restored.
- [ ] The hand-back has the review table and the wire facts relied on, with their `http-api.md` sections.

## Test plan

### Spec slice confirmation

Checked `docs/specs/wire.allium`, `docs/specs/client.allium`, and `docs/specs/probes.allium` by eye against [decision 0018](../../../docs/decisions/0018-mvp-client-scope.md) (sections 1, 3, 4, 5, 6, 7, and 9), [decision 0019](../../../docs/decisions/0019-client-spec-layout-and-wire-imports.md), and [docs/terminology.md](../../../docs/terminology.md):

- **Upstream pin:** `wire.allium` pins `BiscuitBin/pachinko` branch `quint-spec` commit `2df967e4149c31a71b515d55093835d84905494e` (T51 landed), matching decision 0018 Section 1.
- **`wire.allium` (amended in `06e3871`):** Design review finding DA1 caught that `WireCodecs.coerce_lease_id` declared `(raw_lease_id: String) -> LeaseId` whereas decision 0018 Section 4 requires `coerce_lease_id(lease_id: LeaseId | str) -> LeaseId`. Amended `docs/specs/wire.allium` first in its own commit (`06e3871`), adding modelling-only `value LeaseIdInput` (`from_lease_id | from_string`, matching `ExceptionCause`), updating `WireCodecs.coerce_lease_id` to `(lease_id: LeaseIdInput) -> LeaseId`, and stating both `LeaseId` and `String` inputs in `@invariant LeaseIdShapeCheck` (`just spec-gate`: `MANAGER TO RUN`). All other declarations (`PayloadBytes`, `LeaseId`, `ExceptionCause`, `PayloadCodec`, `WireCodecs`, all 11 `WireRefusalCode` literals, `PachinkoError` and variants, `ProtocolError` with `config.body_excerpt_max_chars = 256`, `RefusalError` with all 11 status and 12 kind invariants including `PullTimeoutError.consumer_id`, and `config.min_rank` / `config.max_rank`) match decision 0018 sections 3 and 4.
- **`client.allium`:** `ClientTimeout` (`default_timeout` = `5.0 / 35.0 / 10.0 / 5.0`), `CliRootOptions`, all 10 `CliCommand` literals, all 22 `CliExitClass` literals and `CliRouteInvocation` exit-code/stream/command invariants (`0, 1, 2, 3, 4, 5, 6, 10, 11, 12, 20..31`), `PachinkoClient` lifecycle states (`new -> open -> closed`), invariants (`CanonicalBaseUrl` with black-box `is_valid_base_url` and `normalize_base_url`, `NoTrustEnvWithSuppliedHttpClient`, `OwnedClientHasBooleanTrustEnv`, `OwnedClientNotExternallyClosed`, `ValidClientTimeout`), `ClientLifecycleSurface`, `InternalWireCodecSurface`, `WireRefusalMappingSurface`, `CliSurface`, and `CliRuntimeSurface` all match decision 0018 sections 3, 4, 6, 7, and 9. The ahead-of-implementation note already accounts for the remaining eight route commands landing in tickets 04–08.
- **`probes.allium`:** `HealthStatus` (`ok = true`), `ReadinessStatus` (`ready`, `message?`, `ReadyHasNoMessage`, `NotReadyHasMessage`), `HealthzCall`, `ReadyzCall`, `ProbeLibrarySurface`, `HealthzWireSurface`, `ReadyzWireSurface`, `ProbeCliSurface`, and all 12 rules match decision 0018 sections 3, 4, 5, and 9.
- **Public surface count check (decision 0018 Section 7):** 27 new names join `__version__` in `pachinko_client.__all__` (**28 total**), and exactly 19 of those join `__version__` in `tach.toml` `[[interfaces]] expose` (**20 total**; the 8 ticket 03 public names not imported by `cli.py` are `ClientTimeout`, `DEFAULT_TIMEOUT`, `LeaseId`, `encode_payload`, `decode_payload`, `HealthStatus`, `ReadinessStatus`, and `ClientClosedError`).
- **Result:** One spec divergence was found (`wire.allium` `coerce_lease_id` parameter type) and amended first in commit `06e3871` (recorded in `## Hand-back` under **Spec divergence**); `client.allium` and `probes.allium` require no amendment.

### Inventory of existing tests and scripts assuming the version-only package

Searched `tests/` and `scripts/` for `__version__`, `expose`, `0.0.0`, `__all__`, `REQUIRED_`, `unused_external_dependencies`, `ticket_13`, version-only prose, and Pact/`respx2` placeholders. Every affected assertion and how it moves without losing strength:

| File and exact lines | Existing assertion or control | How it moves in phase 2 | Exact failure condition preserved |
| --- | --- | --- | --- |
| `tests/test_api.py:64-67` (`test_public_api_exports_only_version`) | `assert imported["all"] == ["__version__"]` and `all_type == "list"` | Rename to `test_public_api_exports_expected_surface`; assert exact `==` against the 28-name list (`__version__` + 27 ticket 03 exports from decision 0018 Section 7), keeping `all_type == "list"` | Fails on any extra, missing, or reordered symbol in `pachinko_client.__all__` or non-`list` `__all__` |
| `scripts/wheel_smoke.py:25-36` (`REQUIRED_SDIST_FILES`) & `62-69` (`REQUIRED_PACKAGE_FILES`) | Lists only `__init__.py`, `__main__.py`, `cli.py`, `py.typed` (plus sdist root files) | Add `_client.py`, `_codecs.py`, `_errors.py`, and `_types.py` under `src/pachinko_client/` (sdist) and `pachinko_client/` (wheel) | Fails `_validate_sdist` or `_check_installed_files` if any module is dropped from sdist or wheel |
| `scripts/wheel_smoke.py:384-386` (`_run_api_checks`) | `getattr(pachinko_client, "__all__", None) != ["__version__"]` | Define `EXPECTED_PUBLIC_ALL` with the exact 28 names and keep strict `!=` equality check | Fails clean-venv wheel API probe if `__all__` adds, omits, or reorders any symbol |
| `scripts/wheel_smoke.py:426-483` (`_run_cli_checks`) | Checks `--version`, `version`, `python -I -m`, and `--help` containing `--version` | Keep all version/help checks, also assert `--base-url`, `healthz`, and `readyz` in `--help`, and run installed `pachinko-client --base-url http://127.0.0.1:<closed-port> healthz` with `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` (and lower-case forms) stripped, asserting exit `10`, empty stdout, and stderr JSON `{"error": "transport_error", ...}` | Fails if console script breaks version/help, fails to run `anyio.run`, leaks stdout on error, or exits with anything other than `10` on connection refused |
| `tests/test_wheel_smoke.py:396-419` & `437-453` | Stubs `__init__.py` with `__all__ = ["__version__"]` to test eager CLI import and version mismatch (which would mask a deleted version/eager check via the `__all__` failure message) | Keep the real `pachinko_client/__init__.py` from the built wheel in both tests: in `test_smoke_fails_on_version_mismatch`, override only `__version__ = "9.9.9"` (keeping real `__all__` intact) and assert `"pachinko_client.__version__ is '9.9.9', metadata says"` in stderr; in `test_smoke_fails_on_eager_cli_stack_import`, prepend only `import {cli_dep}\n` to the real `__init__.py` (keeping real `__version__` and `__all__`) and assert `"import pachinko_client loaded CLI stack modules:"` and `cli_dep` in stderr. Add `test_smoke_fails_on_missing_required_module` (removing `pachinko_client/_client.py`, asserting `"wheel is missing required package files:"` and `"pachinko_client/_client.py"`) and `test_smoke_fails_on_unexpected_public_all` (keeping real `__init__.py` with real `__version__`, changing only `__all__ = ["__version__"]`, asserting `"pachinko_client.__all__ is ['__version__']"`) | Removing any single guard in `_run_api_checks` (eager CLI check, version check, missing-file check, or `__all__` check) makes its corresponding test pass the wheel and fail the control; no guard masks another |
| `scripts/check_boundaries.py:238-241` (`_control_library_imports_cli`) | Overwrites throwaway `__init__.py` with `import pachinko_client.cli\n__version__ = '0.0.0'\n` | Prepend `import pachinko_client.cli\n` to the throwaway copy's existing `__init__.py` so all real exports and imports stay intact | Fails `tach check` with exit `1` solely on the `client -> cli` layer violation (`pachinko_client.cli` and `client` in output) |
| `scripts/check_boundaries.py:289-306` (`_control_interface_enforcement`) | Looks for literal `'expose = ["__version__"]'` and replaces with `'expose = []'` | Add a TOML/regex helper (`replace_interface_expose`) that parses `tach.toml` `[[interfaces]]`, requires `"__version__"` in `expose`, and rewrites any single- or multi-line `expose = [...]` array (handling `taplo` wrapping) to drop `"__version__"` (or empty `expose = []`), running `tach check` | Fails if `expose` is emptied/removed, if private `_version` is allowed (`priv_copy`), or if dropping an exposed CLI import (`__version__`) fails to trigger `tach check` naming `pachinko_client.__version__` |
| `scripts/check_boundaries.py:359-373` (`_control_undeclared_external`) | Overwrites throwaway `__init__.py` with `import requests\n__version__ = '0.0.0'\n` | Prepend `import requests\n` to throwaway `__init__.py` (preserving real `anyio`/`httpx2` imports) | Fails `tach check-external` with exit `1` solely on undeclared `requests`, never on unused runtime deps |
| `scripts/check_boundaries.py:376-404` (`_control_ignore_directives`) | Overwrites throwaway `__init__.py` with `# tach-ignore` stubs | Prepend `# tach-ignore\nimport pachinko_client.cli\n` to throwaway `__init__.py` for missing-reason; write `# tach-ignore(stale suppression)\n_PROBE = 0\n` into throwaway `src/pachinko_client/_probe_unused_ignore.py` for unused-ignore | Missing-reason fails `tach check` with `"missing a reason"`; unused-ignore fails `tach check` with `"unused"` without disturbing real imports |
| `scripts/check_boundaries.py:407-425` (`check_positive_controls`) | No positive control yet for `unused_external_dependencies` | Add `_control_unused_external`: add a fake runtime dependency (`unused-probe-pkg>=1.0,<2`) to throwaway `pyproject.toml`, run `tach check-external`, and assert exit `1` naming `unused-probe-pkg` | Fails if `unused_external_dependencies` is weakened to `"off"` or `"warn"` |
| `tests/test_boundaries.py:205-246` (`test_tach_toml_matches_architecture_policy`) | Asserts `expose == ["__version__"]` and `unused_external_dependencies == "off"` | Assert exact `expose == EXPECTED_CLI_EXPORTS` (all 20 names) and `unused_external_dependencies == "error"` | Fails on any deviation from the 20 exposed symbols or any weakening of `unused_external_dependencies` |
| `tests/test_boundaries.py:32, 36, 249-259` (`test_tach_toml_matches_ticket_13_configuration`) | Compares `tach.toml` byte-for-byte against closed bootstrap ticket 13 | Create `docs/boundaries.md` holding the verbatim `tach.toml` TOML block, rename test to `test_tach_toml_matches_documented_configuration`, and compare `tach.toml` byte-for-byte against `docs/boundaries.md` (ticket 13 stays untouched) | Fails on any byte difference between `tach.toml` and the documented block in `docs/boundaries.md` |
| `tests/test_boundaries.py:328-355` (`test_throwaway_library_importing_cli_fails_tach_check`, line 339) | Overwrites `__init__.py` with `f"{bad_import}__version__ = '0.0.0'\n"` | Prepend `bad_import` to existing `__init__.py` content (`f"{bad_import}{original}"`) | Fails `tach check` with exit `1` solely on `expected_target`, `"client"`, `"cli"`, and passes once restored |
| `tests/test_boundaries.py:389-425` (`test_cli_imports_public_version_explicitly_and_expose_enforces_it`, lines 412 & 418) | Asserts `from_imports == ["__version__"]` and replaces literal `'expose = ["__version__"]'` | Rename to `test_cli_imports_exposed_symbols_explicitly_and_expose_enforces_them`; assert exact match (no duplicates, no submodule imports, no subset check) between `cli.py`'s `from pachinko_client import ...` names and `EXPECTED_CLI_EXPORTS`; rewrite `expose` via `mod.replace_interface_expose(cfg, [])` and assert `tach check` fails naming `pachinko_client.__version__` and `pachinko_client.PachinkoClient` | Fails if `cli.py` imports any unexposed or unlisted symbol, imports a `pachinko_client.*` submodule, leaves an unused entry in `expose`, or passes `tach check` when `expose` is cleared |
| `tests/test_boundaries.py:511-547` (`test_throwaway_undeclared_third_party_import_fails_tach_check_external`) | Overwrites `__init__.py` with `"import <pkg>\n__version__ = '0.0.0'\n"` | Prepend each bad import snippet to existing `__init__.py` content | Fails `tach check-external` with exit `1` solely on each undeclared/dev/transitive `pkg_name` and passes once restored |
| `tests/test_boundaries.py:550-561` (`test_throwaway_declared_runtime_deps_pass_even_while_unused_off`) | Assumes `unused_external_dependencies = "off"` during bootstrap | Rename and rewrite to `test_throwaway_unused_declared_runtime_dep_fails_tach_check_external`: assert real copy passes `tach check-external`, adding an unused runtime dep to throwaway `pyproject.toml` fails exit `1` naming it, and restoring passes | Fails if `tach check-external` stops rejecting unused declared runtime dependencies |
| `tests/test_boundaries.py:563-610` (`test_throwaway_tach_ignore_directives_require_reason_and_forbid_unused`) | Overwrites `__init__.py` with `__version__ = '0.0.0'` stubs | Prepend missing-reason cases to existing `__init__.py`; write unused-ignore and reasoned-ignore cases to throwaway `src/pachinko_client/_probe_*.py` modules | Each `tach-ignore` rule fails/passes solely for its named directive condition |
| `tests/test_boundaries.py:612-650` (`test_positive_controls_fail_when_tach_config_is_weakened`, lines 618–619) | Literal string replace on `'expose = ["__version__"]'`; no cases for `unused_external_dependencies` | Use structured mutators so `expose` weakenings (`+ "_version"`, `[]`) rewrite multi-line `expose` via `mod.replace_interface_expose`, and add mutations flipping `unused_external_dependencies = "error"` to `"off"` and `"warn"` | Every one of the 10 config weakenings must cause `mod.check_positive_controls` to return a non-empty error list |
| `tests/test_pact.py:36-244` | Raw `httpx2.AsyncClient` placeholder `GET /healthz` interactions and harness tests | Replace `test_pact_healthz_contract` with real `PachinkoClient.healthz()`; add real `PachinkoClient.readyz()` interactions for serving (`204`), starting (`503 not_ready`), and stopping (`503 not_ready`); drive proxy-env, contract-write, no-write, post-match failure, mismatch (using prefix `f"{base_url}/wrong"` expecting `ProtocolError` then `MismatchesError`), and closed-port connection-failure (`TransportError` then `MissingRequest` only) harness tests through real `PachinkoClient` | Pact mismatch, post-match failure, proxy-env isolation (keeping raw proxied `httpx2` control), and connection-failure harness controls all keep their exact failure assertions |
| `tests/test_respx2.py:17-42` | Raw `httpx2.AsyncClient` placeholder `GET /healthz` and unmatched-request tests | Drive `test_respx2_routes_healthz_and_records_call` and `test_respx2_unmatched_request_fails_without_network` through real `PachinkoClient`; keep `test_httpx_package_is_not_installed` unchanged | Unmatched request still raises `AllMockedAssertionError` with 0 calls; `httpx` remains uninstalled |
| `tests/test_cli.py:48-66` | Checks `--help` and no-args output for `--version`, `--help`, and `version` | Keep all existing version, help, unknown-command, installed-script, `python -I -m`, and ANSI/colour-opt-out tests unchanged; also assert `--base-url`, `--timeout`, `--trust-env`, `--no-trust-env`, `healthz`, and `readyz` appear in `--help` and bare no-args output | Any regression in version banner, help layout, colour opt-out, or missing root options / probe commands fails |

Verified no version-only assumptions exist in `scripts/check_py_lint.py`, `scripts/check_py_typecheck.py`, `scripts/check.py`, `scripts/check_links.py`, `scripts/check_lockfile.py`, `scripts/check_toml.py`, `scripts/install_hooks.py`, `scripts/secret_scan.py`, `scripts/spec_gate.py`, `tests/test_async.py`, `tests/test_audit_workflow.py`, `tests/test_check_runner.py`, `tests/test_ci_workflow.py`, `tests/test_copyright.py`, `tests/test_coverage.py` (keep `_print_version` top-level in `cli.py` for line 257), `tests/test_hooks.py`, `tests/test_policy_checks.py`, `tests/test_renovate_config.py`, `tests/test_specs.py`, or `tests/test_structured_concurrency.py` (optionally tightened to assert `cli.py` contains at most one `anyio.run` call site).

### New and updated modules under `src/pachinko_client/`

All new library modules are private (`_*`) submodules of the declared `pachinko_client` package module (`layer = "client"`, `depends_on = []` in `tach.toml`), re-exported solely through `src/pachinko_client/__init__.py` so `pachinko_client.cli` can only import the 20 exposed public names:

1. **`src/pachinko_client/_errors.py`:** Complete exception hierarchy rooted at `PachinkoError` (`ClientClosedError`, `InvalidArgumentError`, `TransportError`, `TransportTimeoutError`, `ProtocolError`, `RefusalError`, all 11 wire refusal subclasses, and `PullTimeoutError`), `BODY_EXCERPT_MAX_CHARS = 256` and `truncate_body_excerpt`, the 11-row `REFUSAL_MAP`, and `decode_refusal` (including the `pull_consumer_id` path for `PullTimeoutError` and fail-closed `ProtocolError` on unknown code, status mismatch, non-JSON, or malformed body).
2. **`src/pachinko_client/_codecs.py`:** All six shared wire codecs and strict JSON helpers from decision 0018 Section 4: `encode_path_segment` (including `"." -> "%2E"` and `".." -> "%2E%2E"`), `validate_identifier` (`allow_empty: bool = False`), `encode_payload` / `decode_payload` (version-independent 4-step canonical RFC 4648 base64), `validate_rank` (`[-2**63, 2**63 - 1]`), `LeaseId` (`re.fullmatch` 36-char hyphenated lower-case UUID without checking version/variant bits) + `coerce_lease_id(lease_id: LeaseId | str) -> LeaseId`, response-side wrappers (`decode_response_rank`, `decode_response_payload`, `decode_response_lease_id`), and strict JSON object/field helpers (`parse_json_object`, `require_str_field`, `require_int_field`, `require_non_negative_int_field`, `require_list_field`, `require_enum_field`) rejecting `bool` for `int` and ignoring extra unknown keys.
3. **`src/pachinko_client/_types.py`:** Public frozen dataclasses (`@dataclass(frozen=True, slots=True)`) and constants: `ClientTimeout` (with `__post_init__` validation), `DEFAULT_TIMEOUT` (`5.0 / 35.0 / 10.0 / 5.0`), `HealthStatus(ok: Literal[True] = True)`, and `ReadinessStatus(ready: bool, message: str | None = None)`.
4. **`src/pachinko_client/_client.py`:**
   - Small internal async-closeable helper `_shielded_aclose(resource: _AsyncCloseable, *, body_raised: bool) -> None` (where `_AsyncCloseable` is a `Protocol` with `async def aclose(self) -> None`) that awaits `resource.aclose()` inside `anyio.CancelScope(shield=True)` and calls `await anyio.lowlevel.checkpoint_if_cancelled()` immediately after only when `not body_raised`.
   - `PachinkoClient` single-use async context manager (`NEW -> OPEN -> CLOSED`) using `_shielded_aclose` in `__aexit__` for its owned `httpx2.AsyncClient`, strict base-URL validation and normalization, owned vs. caller-supplied `httpx2.AsyncClient` lifecycle (per-request `timeout` and `follow_redirects=False`, absolute vs. relative URL routing, never closing a caller-supplied client, and closed-client `RuntimeError -> ClientClosedError` mapping), shared `_request` transport/hook error mapping (no automatic retries), shared `_raise_refusal`, and `healthz()` / `readyz()`.
5. **`src/pachinko_client/__init__.py`:** Public facade keeping `_version` / `__version__` and re-exporting all 28 names in `__all__` without importing `typer`, `click`, or `rich`.
6. **`src/pachinko_client/cli.py`:** Shared root `@app.callback()` (`--version`, `--base-url` / `PACHINKO_BASE_URL`, `--timeout`, `--trust-env/--no-trust-env`, 5 params total, no `click` import), `_CliOptions` / `_require_cli_options`, single `anyio.run` entry helper `_run_client_command`, JSON stdout/stderr helpers, complete 16-row `ERROR_EXIT_CODES` table plus data/fallback exit codes, `healthz` and `readyz` commands, preserving `_print_version` and `version`.

### New test files and cases mapped to ticket checkboxes

Every async test uses the shared `anyio_backend` fixture with no local parametrization (Tests & harnesses checkbox 3). **HTTP doubles are Pact and `respx2` only** (decision 0011): zero custom `httpx2` transport subclasses appear anywhere in tests.

1. **`tests/test_codecs.py`** (Library checkboxes 6 & 7):
   - `encode_path_segment`: table-driven plain, `/`, `%`, `?`, `#`, `+`, space, non-ASCII UTF-8, already-percent-encoded literal, `.` -> `%2E`, `..` -> `%2E%2E`; rejects empty, non-`str`, lone UTF-16 surrogates with `InvalidArgumentError`.
   - Async `respx2` wire test asserting exact `request.url.raw_path` for encoded `.` (`%2E`) and `..` (`%2E%2E`) segments (with and without base-URL path prefix).
   - `validate_identifier`: accepts non-empty strict UTF-8 (including `/`, spaces, non-ASCII), accepts `""` only when `allow_empty=True`, rejects empty / non-`str` / lone surrogates naming `field`.
   - `encode_payload` / `decode_payload`: empty `b""` <-> `""`, arbitrary binary round-trips, rejects non-`bytes` (`str`, `bytearray`, `memoryview`, `int`, `None`), rejects non-ASCII, length mod 4 != 0, whitespace, excess `=`, non-canonical trailing padding bits, URL-safe `-_`.
   - `validate_rank` & `decode_response_rank`: `-2**63`, `0`, `2**63 - 1` pass; out-of-range, `bool`, `float`, `str`, `None` fail (`InvalidArgumentError` / `ProtocolError`).
   - `LeaseId`, `coerce_lease_id`, `decode_response_lease_id`:
     - `LeaseId` accepts valid UUIDv7 and non-v7 UUIDv4; rejects empty, upper-case, mixed-case, unhyphenated, non-hex, trailing newline (`"<uuid>\n"`), non-`str`.
     - `coerce_lease_id` accepts an existing `LeaseId` instance (both UUIDv7 and non-v7 UUIDv4) and returns it unchanged, accepts a valid `str` and wraps it in `LeaseId`, and rejects invalid strings and non-`LeaseId`/non-`str` values (`int`, `None`) with `InvalidArgumentError`.
     - `decode_response_lease_id` wraps invalid shapes as `ProtocolError`.
   - Strict JSON response helpers: valid objects with extra unknown fields pass; invalid JSON, non-object JSON, missing required field, `bool` for `int`, negative `expires_at`, unknown enum literal, invalid base64 payload, and >256-char `body_excerpt` truncation all fail closed with `ProtocolError`.
2. **`tests/test_refusals.py`** (Library checkboxes 3, 4 & 5):
   - Table-driven async `respx2` test covering all 11 `(status_code, code)` refusal rows via `PachinkoClient.healthz()` (checking exact subclass, `status_code`, `code`, verbatim `message`, and that `408` on non-pull is `RequestTimeoutError` and not `PullTimeoutError`).
   - Unit tests for `decode_refusal` with `pull_consumer_id` producing `PullTimeoutError(consumer_id=...)` on `408 request_timeout` and keeping all other refusal classes unchanged, plus ignoring extra refusal JSON fields.
   - Async `respx2` fail-closed `ProtocolError` tests: unknown code, known code at wrong status, non-JSON body, JSON without `error`, JSON without `message`, non-string `error`/`message`, non-object JSON, unexpected statuses with no error body (empty `404`, `414`, `500`, `201`, `302`/`307` with `follow_redirects=False`), and 256-char `body_excerpt` truncation.
   - Async transport, `InvalidURL`, hook, and foreign-exception mapping tests — **every case driven through `respx2` `side_effect` or `httpx2.AsyncClient(event_hooks=...)` routed through `respx2_router`** (no custom `httpx2` transports):
     - `respx2` `side_effect=httpx2.ConnectError(...)` -> `TransportError` (`__cause__` preserved);
     - `respx2` `side_effect=httpx2.ReadTimeout(...)` and `httpx2.ConnectTimeout(...)` -> `TransportTimeoutError` (`__cause__` preserved);
     - `respx2` `side_effect=httpx2.RemoteProtocolError(...)` / `httpx2.ReadError(...)` (closed connection) -> `TransportError`;
     - `respx2` `side_effect=httpx2.InvalidURL(...)` -> `InvalidArgumentError` (`__cause__` preserved);
     - caller-supplied `httpx2.AsyncClient(event_hooks={"response": [_raise_for_status]})` routed through `respx2_router` raising `httpx2.HTTPStatusError` -> `ProtocolError` (`status_code`, `body_excerpt`, `__cause__` preserved);
     - foreign non-`httpx2` `Exception` (e.g. `ValueError`) via `respx2` `side_effect` and via a caller-supplied `httpx2.AsyncClient` event hook -> propagates unchanged.
   - Async `respx2` no-automatic-retry tests: `408 request_timeout`, `503 not_ready` (on both `healthz` and `readyz`), `ConnectError`, and `ReadTimeout` each assert `route.call_count == 1`.
3. **`tests/test_client.py`** (Library checkboxes 1 & 2):
   - `ClientTimeout` & `DEFAULT_TIMEOUT` defaults, `None` phase disabling, scalar timeout coercion, and rejection of `bool`, `<= 0`, `NaN`, `inf`, non-numeric values.
   - Base-URL validation and canonical normalization (scheme lower-casing, path prefix preserved without trailing `/`, rejection of empty, whitespace, control chars, lone surrogates, non-http/https, schemeless, hostless, invalid port, userinfo including empty `@`, query including empty `?`, fragment including empty `#`).
   - Async `_shielded_aclose` cancellation tests (asyncio + trio) using a small hand-written `_FakeCloseable` (plain class with `async def aclose(self) -> None`, **not** an HTTP double or `httpx2` transport) whose `aclose()` cancels an enclosing `anyio.CancelScope` and awaits a checkpoint:
     - proves `aclose()` completes despite outer cancellation (`shield=True`);
     - when `body_raised=False`, `checkpoint_if_cancelled()` delivers pending outer cancellation on both `asyncio` and `trio`;
     - when `body_raised=True`, `checkpoint_if_cancelled()` is skipped so the body exception propagates unchanged on both `asyncio` and `trio`.
   - Async real `PachinkoClient` owned-lifecycle tests (asyncio + trio, constructed without `http_client=`, routed via `respx2_router`):
     - unentered `NEW` client -> `ClientClosedError`; re-entering `OPEN` -> `InvalidArgumentError`;
     - proves `__aexit__` actually closes the owned `httpx2.AsyncClient` (`is_closed is True`) on normal exit, on a raised body exception (propagating the exception unchanged), and on a cancelled body (`anyio.CancelScope`);
     - calling `healthz()` / `readyz()` or re-entering after exit raises `ClientClosedError` without touching transport.
   - Async caller-supplied `http_client` tests (asyncio + trio, routed via `respx2_router`):
     - rejects non-`None` `trust_env`;
     - does not close supplied `http_client` on exit (`supplied.is_closed is False` across normal, raised, and cancelled exits), while `PachinkoClient` transitions to `CLOSED` and raises `ClientClosedError` on further calls;
     - routes absolute URLs with path prefix regardless of `http_client.base_url`;
     - enforces per-request `timeout` and `follow_redirects=False` even when supplied client has `follow_redirects=True`;
     - already-closed supplied client at `__aenter__` or closed before/during a request (via an event hook or `respx2` `side_effect`) raises `ClientClosedError` (never bare `RuntimeError`).
   - Async `healthz()` & `readyz()` tests via `respx2_router`: `healthz` 200 `"ok"` -> `HealthStatus(ok=True)`; `healthz` non-`"ok"` 200 (`"ok\n"`, `""`, `"OK"`, JSON) -> `ProtocolError`; `readyz` 204 empty -> `ReadinessStatus(ready=True, message=None)`; `readyz` 204 non-empty -> `ProtocolError`; `readyz` 503 `not_ready` (`"starting"`, `"stopping"`, extra unknown key) -> `ReadinessStatus(ready=False, message=...)`; `readyz` 503 malformed/other code and `not_ready` at wrong status -> `ProtocolError`; `readyz` other valid refusal (`408`) -> `RequestTimeoutError`.
4. **`tests/test_cli_probes.py`** (CLI checkboxes 1, 2, 3, 4 & 5):
   - `healthz` healthy (`{"ok": true}`, exit `0`), non-`ok` body (exit `12`, stderr `protocol_error`), and `503 not_ready` (exit `29`, stderr `not_ready`).
   - `readyz` ready (`{"ready": true}`, exit `0`) and not ready (`starting`/`stopping`: `{"ready": false, "message": "..."}`, exit `3`, stdout only).
   - Shared root options: `--base-url`, `PACHINKO_BASE_URL`, `--base-url` precedence, missing/empty base URL (exit `2`, stderr `invalid_argument`, 0 requests), invalid base URL/timeout (exit `2`), `--timeout` passed vs. omitted (`DEFAULT_TIMEOUT`), `--no-trust-env` default vs. `--trust-env`, and `version`/`--version` without base URL.
   - Transport failures through `respx2_router`: `ConnectError` (exit `10`, stderr `transport_error`) and `ReadTimeout` (exit `11`, stderr `transport_timeout`).
   - Table-driven test over every row of `ERROR_EXIT_CODES` (all 16 error classes: `2, 10, 11, 12, 20..31`), `ClientClosedError` and unexpected `RuntimeError` fallback (`1`, `internal_error`), and probe data outcomes (`0`, `3`), verifying exact exit codes and JSON output schemas (including `"consumer_id"` on `PullTimeoutError`).
5. **Updated existing test files:** `tests/test_api.py`, `tests/test_pact.py`, `tests/test_respx2.py`, `tests/test_cli.py`, `tests/test_boundaries.py`, `tests/test_wheel_smoke.py`, and `tests/test_structured_concurrency.py` (as inventoried above).

### Order of red-green steps (phase 2)

1. **Errors & refusal decoder:** write unit tests in `tests/test_refusals.py` (red, including fail-closed unknown code) -> implement `src/pachinko_client/_errors.py` (green).
2. **Shared codecs & result/timeout types:** write unit tests in `tests/test_codecs.py` (including `coerce_lease_id(LeaseId(...))`) and timeout/type tests in `tests/test_client.py` (red) -> implement `src/pachinko_client/_codecs.py` and `src/pachinko_client/_types.py` (green).
3. **Client lifecycle, probes, transport mapping, and public exports:** write `_shielded_aclose`, owned-close, supplied-client, and probe tests in `tests/test_client.py`, `respx2` refusal/transport/hook/no-retry tests in `tests/test_refusals.py`, `respx2` `.`/`..` wire test in `tests/test_codecs.py`, and update `tests/test_api.py` (red) -> implement `src/pachinko_client/_client.py` and `src/pachinko_client/__init__.py` (green).
4. **Pact & respx2 harness migration:** replace placeholder interactions in `tests/test_pact.py` and `tests/test_respx2.py` with real `PachinkoClient` calls and `readyz` interactions (red -> green).
5. **CLI shared runner, options, exit codes, and probe commands:** write `tests/test_cli_probes.py` and extend `tests/test_cli.py` (red) -> implement `src/pachinko_client/cli.py` (green); verify `tests/test_structured_concurrency.py` passes (and tighten to single `anyio.run` call site).
6. **Boundary gates, wheel smoke, and docs:** update `tests/test_boundaries.py` and `tests/test_wheel_smoke.py` (red) -> update `tach.toml`, create `docs/boundaries.md`, update `scripts/check_boundaries.py`, update `scripts/wheel_smoke.py`, and update `AGENTS.md` and `README.md` (green).
7. **Verification, manager-owned finish, and hand-back:**
   - **Builder local checks:** run available local checks (`uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy`, `uv run pytest`), verify clean diff and zero forbidden suppressions (`noqa`, `type: ignore`, `tach-ignore`) or config weakening, draft `## Hand-back` (wire facts with `http-api.md` sections, spec divergence entry for `wire.allium`, and `MANAGER TO RUN` placeholders), push, and report `READY FOR REVIEW <sha>`.
   - **Manager-owned finish (`MANAGER TO RUN`):**
     1. Bring `main` in by merge while the builder is `IDLE` (builder never rebases or force-pushes).
     2. Run the full offline `just check` gate (must pass with worktree unchanged).
     3. Run the `handback` adversarial review (Astra + Neon) and code review; builder fixes or rebuts every finding and records every disposition in `## Hand-back`.
     4. Run and quote the three required fail-then-pass proofs:
        - **Pact wrong-path proof:** `tests/test_pact.py` failing on a wrong path, then passing once restored.
        - **Refusal decoder unknown-code proof:** `tests/test_refusals.py` failing on an unknown refusal code before fail-closed handling exists (or with fail-closed handling disabled), then passing once restored.
        - **Every moved control failing once weakened, then passing once restored:**
          1. `tests/test_api.py` (`test_public_api_exports_expected_surface`) — weaken `pachinko_client.__all__` (add/drop a symbol), fail, restore, pass.
          2. `scripts/wheel_smoke.py` (`REQUIRED_PACKAGE_FILES` / `REQUIRED_SDIST_FILES`) — drop a required module (`pachinko_client/_client.py`) from the built wheel/sdist, fail, restore, pass.
          3. `scripts/wheel_smoke.py` (`EXPECTED_PUBLIC_ALL`) — replace `__all__` with `["__version__"]` while keeping real `__version__`, fail, restore, pass.
          4. `scripts/wheel_smoke.py` (`_run_cli_checks` loopback probe) — break transport-failure exit code or probe check, fail, restore, pass.
          5. `tests/test_wheel_smoke.py` (`test_smoke_fails_on_version_mismatch` and `test_smoke_fails_on_eager_cli_stack_import`) — remove the version comparison or `loaded_cli` check in `scripts/wheel_smoke.py`, verify each test fails (not masked by `__all__`), restore, pass.
          6. `tach.toml` `[[interfaces]] expose` controls (`scripts/check_boundaries.py` `_control_interface_enforcement` and `tests/test_boundaries.py`) — weaken `expose` by adding private `"_version"` or emptying `expose = []`, fail, restore, pass.
          7. `tach.toml` `unused_external_dependencies = "error"` control (`scripts/check_boundaries.py` `_control_unused_external` and `tests/test_boundaries.py`) — weaken to `"off"` and to `"warn"`, fail, restore, pass.
          8. `tests/test_boundaries.py` CLI exact-imports control (`test_cli_imports_exposed_symbols_explicitly_and_expose_enforces_them`) — add an unapproved import or submodule import in `cli.py`, or clear `expose`, fail, restore, pass.
          9. `tests/test_boundaries.py` verbatim `tach.toml` control (`test_tach_toml_matches_documented_configuration`) — alter `tach.toml` or `docs/boundaries.md` by one byte, fail, restore, pass.
          10. `scripts/check_boundaries.py` & `tests/test_boundaries.py` throwaway controls (`_control_library_imports_cli`, `_control_undeclared_external`, `_control_ignore_directives`, and corresponding tests) — weaken `exclude`, `depends_on`, `ignore_type_checking_imports`, `root_module`, `unused_ignore_directives`, or `require_ignore_directive_reasons` in `tach.toml`, fail, restore, pass.

## Hand-back

### Review table

| ID | Reviewer | Moment | Finding | Disposition |
| --- | --- | --- | --- | --- |
| DA1 | Astra | design | `coerce_lease_id` must accept `LeaseId` or `str` (decision 0018 Section 4), but `docs/specs/wire.allium` gave its parameter as `String` and the plan had no `LeaseId` success case. | fixed in `06e3871` (`docs/specs/wire.allium` adds modelling-only `LeaseIdInput`, updates `WireCodecs.coerce_lease_id` and `@invariant LeaseIdShapeCheck`) and `1667cc8` (`test_codecs.py` `LeaseId` success cases and updated spec confirmation) |
| DA2 | Astra | design | `tests/test_wheel_smoke.py` version-mismatch stub kept `__all__ = ["__version__"]`, masking a removed version check via the `__all__` error text (and eager-import stub risked the same trap). | fixed in `1667cc8` (keep real `__init__.py` from built wheel in both tests, mutate only `__version__` or prepend only `import {cli_dep}`, and assert exact metadata-mismatch / eager-import messages) |
| DA3 | Astra | design | Custom `httpx2` transport fakes violate the Pact/`respx2`-only HTTP double rule, and a caller-supplied transport cannot test owned-client close. | fixed in `1667cc8` (all transport, `InvalidURL`, hook, and foreign-exception cases go through `respx2` side effects or `event_hooks`; added internal `_shielded_aclose` helper tested with a non-HTTP `_FakeCloseable` plus separate real owned-client `is_closed` tests) |
| DN1 | Neon | design | Same blocker as DA3: no custom `httpx2` transport fakes; test shielded close + `checkpoint_if_cancelled` via an internal closeable helper and prove owned-client `__aexit__` close separately on normal, raised, and cancelled bodies. | fixed in `1667cc8` (same fix as DA3) |
| DA4 | Astra | design | Step 7 omitted the real finish (`just check`, merging `main`, handback and code reviews, and the three fail-then-pass proofs with each moved control listed). | fixed in `1667cc8` (step 7 now names builder local checks and manager-owned finish with `MANAGER TO RUN` and enumerates all 10 moved control groups to weaken and restore) |
| DN2 | Neon | design | Same finding as DA4: step 7 must name `just check`, `main` brought in by merge, handback review, code review, and the three fail-then-pass proofs (run by manager) listing each moved control. | fixed in `1667cc8` (same fix as DA4) |

### Spec divergence

- **`docs/specs/wire.allium` (amended first in `06e3871`):** `WireCodecs.coerce_lease_id` previously declared `(raw_lease_id: String) -> LeaseId`, diverging from decision 0018 Section 4 (`coerce_lease_id(lease_id: LeaseId | str) -> LeaseId`). Added modelling-only `value LeaseIdInput` (`from_lease_id | from_string`), changed the signature to `coerce_lease_id: (lease_id: LeaseIdInput) -> LeaseId`, and updated `@invariant LeaseIdShapeCheck`. `just spec-gate`: `MANAGER TO RUN`.
