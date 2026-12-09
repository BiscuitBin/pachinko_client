# 01: Installable client and CLI behind one green check

**What to build:** A contributor clones the repo, runs `just initialize`, then `just check`, and gets a green result. The project ships `pachinko-client`, an MVP pure-Python client for the pachinko work queue (service: `BiscuitBin/pachinko`, branch `quint-spec`). It has two faces: a Python API importable as `pachinko_client`, and a Typer command, `pachinko-client`. At this stage the only behaviour is the version and help output, plus one async test that proves the anyio test setup works. smolquint (`BiscuitBin/smolquint` at `bd39898`) is the reference for the project's shape.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. No pachinko wire behaviour yet. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

## Package

- [ ] Distribution `pachinko-client`, import package `pachinko_client`, console script `pachinko-client`
- [ ] Uses a src layout, ships `py.typed`, supports Python 3.11 and later, and carries the Apache-2.0 licence file and metadata; the tooling interpreter (`.python-version`) is the newest stable Python
- [ ] The version is written in exactly one place. `pachinko-client --version` prints it, `pachinko_client.__version__` exposes it, and `pachinko-client --help` works
- [ ] The direct runtime dependencies are exactly anyio, httpx2 (not httpx, which is unmaintained) and typer, each as a compatible range; `uv.lock` holds the real pins. The typer range must overlap `>=0.29.2,<0.30`, which is alliumpy's range (see ticket 06)
- [ ] `import pachinko_client` never imports typer, click or rich; a test proves it in a fresh interpreter. Only the CLI module imports Typer
- [ ] The build backend is hatchling, exact-pinned. Development tools are exact pins in a `dev` dependency group, at the stable version current when this ticket is done, and the lockfile is committed
- [ ] The pytest anyio plugin is active. One async test runs on both the asyncio and trio backends (trio is a dev dependency only)

## One green check

- [ ] `just` is the task runner. Recipes run tools through `uv run --frozen`
- [ ] `just check` runs the lockfile check, ruff lint and format check, mypy strict and pytest, and stops at the first failure
- [ ] `just check` fails if any step changes the worktree, and still works when there were uncommitted changes before it started. This guard is a small repository script written here; smolquint's check runner shows the pattern
  - What it protects: HEAD, the index, and the content hash of every tracked file and every untracked file that isn't ignored, taken before the first step and compared after each one. Files that were already dirty are fingerprinted too, so a step that rewrites them is caught.
  - What it doesn't: generated output. Every tool that writes (coverage data, the wheel build and smoke environment, Pact files, caches) writes into its own named, gitignored location, listed in one place in `.gitignore` with a comment per entry. Writing anywhere else is a failure.
- [ ] `just format` applies automatic fixes; no check does
- [ ] After `just initialize`, `just check` passes with no network. The hand-back proves it with outside network access actually blocked (loopback still available), not just with tools' offline flags
- [ ] Both commands work in a fresh clone and in a secondary git worktree, and two worktrees do not share an environment
- [ ] Before hand-back, rebase onto the current `main`, resolve conflicts in shared files (`uv.lock`, `Justfile`, `ruff.toml`, the hook config, the check sequence) by keeping every gate already on `main`, and re-run `just check`
- [ ] Before hand-back, request an adversarial Codex review of the branch against `main` (the Codex plugin's adversarial-review), then fix or rebut each finding in the hand-back
- [ ] The hand-back shows each check failing on a deliberate violation, then passing once it is removed

## Lint and type rules (state these exactly)

Taken from smolquint `bd39898`. Keep the reason comments. Ticket 02 adds the banned imports (asyncio, unittest, mock and others) and positive controls on top of these. Ticket 13 adds tach.

`ruff.toml`:

```toml
# Match the package's minimum supported Python version.
target-version = "py311"
line-length = 99
src = ["src", "tests"]

[lint]
# Check every rule so new Python code cannot silently escape a rule family.
select = ["ALL"]
ignore = [
  "COM812", # Conflicts with the formatter's trailing-comma handling.
  "ISC001", # Conflicts with the formatter's string layout.
]

[lint.pydocstyle]
convention = "google"

[lint.flake8-copyright]
# CPY001 stays on: every Python file opens with the project's notice (see below).
# Anchored at the start of the file (after an optional shebang), with the holder spelled out.
notice-rgx = "\\A(#!.*\\n)?# Copyright \\d{4}(-\\d{4})? <holder>\\n# SPDX-License-Identifier: Apache-2\\.0\\n"

[lint.flake8-tidy-imports]
# Absolute imports only, so a module reads the same wherever it is moved.
ban-relative-imports = "all"

[lint.per-file-ignores]
"tests/**" = [
  "S101",   # Assertions are how pytest states the contract.
  "INP001", # Tests are discovered without an importable test package.
  "S603",   # Tests run sys.executable and the installed command, fixed arguments, no shell.
]
"scripts/**" = [
  "INP001", # Repository scripts are standalone, not an importable package.
  "S603",   # Scripts invoke fixed git and just commands without a shell.
]

# ruff also formats Python blocks inside Markdown; exclude Markdown so
# `just format` never rewrites prose or tickets.
[format]
exclude = ["*.md"]
```

Add `T201` to `scripts/**` only if a script prints its verdict, with that reason.

`mypy.ini`:

```ini
[mypy]
strict = True
files = src, tests, scripts
python_version = 3.11
warn_unused_ignores = True
warn_unused_configs = True
follow_imports = normal
warn_unreachable = True
warn_redundant_casts = True
```

`pytest.ini` (anyio's plugin is configured on top of this):

```ini
[pytest]
addopts = -ra --strict-config --strict-markers
testpaths = tests
xfail_strict = true
filterwarnings =
    error
```

- [ ] The three configs above are in place, with no rule weakened or ignore added
- [ ] `CPY001` (missing copyright notice) is enforced, not ignored. Every Python file, including tests, scripts and fixtures, opens with:

  ```python
  # Copyright <year> <holder>
  # SPDX-License-Identifier: Apache-2.0
  ```

  The holder matches the LICENSE file and the package metadata; ask the maintainer if it isn't settled. `notice-rgx` requires both lines, and a test or positive control shows a file without them fails lint. Replace `<holder>` in the regex with the real holder, escaped. The anchored form was checked against ruff 0.17.6 with a sample holder: it accepts the header, with or without a shebang line above it, and rejects a missing SPDX line, a different holder, and the same two lines inside a module docstring
- [ ] Every inline suppression names its rule and a reason (`# noqa: XXX123  reason`, `# type: ignore[code]  reason`), and every per-file ignore carries a comment
- [ ] No other type checker (pyright, basedpyright, ty) is added
