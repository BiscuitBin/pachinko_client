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
