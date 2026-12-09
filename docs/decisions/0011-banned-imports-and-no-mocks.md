# 0011: Banned imports and no mocks

## Status

Accepted

## Context

`pachinko-client` must avoid unmaintained libraries (`httpx`), incompatible test doubles (`respx`, which only patches `httpx`), split async ecosystems (`asyncio` vs. `trio` direct imports), `unittest`-style tests, and mock libraries. Relying on mock patching couples tests to internal call paths rather than observable behavior at boundaries, and silent `# noqa` suppressions or transitive lockfile additions can undermine lint rules.

## Decision

- `ruff.toml` bans the following modules under `[lint.flake8-tidy-imports.banned-api]` (`TID251`) across `src`, `tests`, and `scripts` with no per-file exceptions:
  - `asyncio` — use `anyio` under structured concurrency;
  - `trio` — use `anyio`, with tests selecting backends through the `anyio` pytest plugin;
  - `unittest` — use `pytest`;
  - `unittest.mock`, `mock`, `pytest_mock` — do not mock;
  - `httpx` — use `httpx2` (`httpx` is unmaintained);
  - `respx` — use `respx2` (upstream `respx` only patches `httpx`).
- **Why mocks are banned:** tests exercise real code against fakes at the boundary rather than patching internal collaborators.
- **What to use instead:** fake HTTP boundaries with `respx2` ([decision 0009](0009-respx2-for-client-http-faking.md)) or Pact ([decision 0008](0008-pact-contract-testing.md)), and fake other collaborators with small hand-written fakes.
- Ruff's `PT` (`flake8-pytest-style`) rules stay enabled through `select = ["ALL"]` so `unittest`-style assertions (`PT009`, `PT027`) fail lint.
- Inline `noqa` directives (including secondary directives inside comments across every `.py`, `.pyi`, and `.pyw` file Ruff checks, as well as the positive-control fixtures) naming `TID251` or `CPY001` (or their rule prefixes) are rejected by `just py-lint`, while blanket `noqa` comments remain rejected by Ruff (`PGH004`).
- `just lock-check` scans `uv.lock` (normalized via PEP 503) and fails if any resolved distribution, direct or transitive, is in `mock`, `pytest-mock`, `asynctest`, `httpx`, `respx`, or `biscuit-games-tooling`.
- Dynamic imports (`importlib.import_module`, `__import__`) of banned modules cannot be caught statically by `TID251` and are an explicit review item in `AGENTS.md`.
- Positive-control fixtures in `tests/fixtures/py-lint-violation/` prove `just py-lint` and `just py-typecheck` still fire on all expected rules and cover all Python source roots (`src`, `tests`, `scripts`).

## Consequences

- Every import ban and copyright notice requirement is verified both statically and by positive controls on every `just check`.
- Introducing a banned dependency transitively through `uv.lock` fails `just lock-check` before tests run.
- Reviewers check diffs for dynamic imports (`importlib.import_module`, `__import__`) of banned modules and non-approved HTTP test doubles.
