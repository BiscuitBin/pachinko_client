# 0017: Module boundaries with `tach`

## Status

Accepted

## Context

`pachinko-client` ships both an importable pure-Python `anyio` library (`pachinko_client`) and a Typer command-line interface (`pachinko_client.cli` and `pachinko_client.__main__`) in one distribution. Library callers must never pull in CLI code or terminal dependencies (`typer`, `click`, `rich`), and package modules under `src/` must only import declared runtime dependencies rather than dev tools or transitive packages. Runtime import probes on `import pachinko_client` alone cannot inspect unimported submodules, `TYPE_CHECKING` imports, or internal symbol exposure across the codebase.

## Decision

Enforce the internal architecture and third-party dependency boundary statically with `tach` (exact-pinned in `[dependency-groups].dev` in [pyproject.toml](../../pyproject.toml), `0.35.3` at adoption, not a runtime dependency) configured in [tach.toml](../../tach.toml):

- **Layers and why the library may never depend on the CLI:** `layers = ["cli", "client"]` (highest first), with `exact = true`, `forbid_circular_dependencies = true`, `layers_explicit_depends_on = true`, `ignore_type_checking_imports = false`, and `root_module = "forbid"`.
  - `client` (`pachinko_client`) is the reusable lower layer containing core client logic (`depends_on = []`).
  - `cli` (`pachinko_client.cli`, `depends_on = ["pachinko_client"]`; and `pachinko_client.__main__`, `depends_on = ["pachinko_client.cli"]`) is the outer presentation and command-dispatch layer.
  - Because `pachinko_client.__main__.py` delegates to `pachinko_client.cli:app` when run via `python -m pachinko_client`, `tach.toml` declares `pachinko_client.__main__` in `layer = "cli"` so the real package structure validates cleanly while keeping `pachinko_client` (`client` layer) unable to import either `pachinko_client.cli` or `pachinko_client.__main__`.
  - Allowing the library to depend on the CLI would invert the architecture, create upward coupling to Typer/Click/Rich, pull CLI overhead into every library consumer, and block cleanly splitting or packaging the library independently later ([decision 0007](0007-typer-out-of-library-import.md)).
- **Explicit public interface and import discipline:** `[[interfaces]]` restricts `pachinko_client` exports to `["__version__"]` so the CLI cannot reach private library internals. Because `tach` does not check qualified attribute access through a whole-package import (`import pachinko_client; pachinko_client._private`), CLI-layer modules use explicit `from pachinko_client import ...` imports, and `scripts/check_boundaries.py` rejects whole-package or wildcard imports of `pachinko_client` from CLI-layer files via AST inspection. Extra modules, layers, or interfaces are added only in the same change as the code that needs them.
- **Direct source-file membership:** `scripts/check_boundaries.py` also verifies that every `.py`/`.pyi` file under `src/` belongs to a declared module in `tach.toml` (with `root_module = "forbid"`), catching undeclared files even when they contain only constants or stdlib imports.
- **Static vs. runtime enforcement:** `tach check`, `tach check-external`, and `scripts/check_boundaries.py` enforce module boundaries, explicit interface exposure, source-file membership, ignore-directive hygiene (`unused_ignore_directives = "error"`, `require_ignore_directive_reasons = "error"`), and declared runtime dependencies statically across all of `src/` (including `TYPE_CHECKING` imports). Because `typer` is a declared runtime dependency of the `pachinko-client` distribution, `tach check-external` still allows `typer` at the distribution level; the AST check and fresh-interpreter `sys.modules` probe in `tests/test_api.py` plus the clean-venv wheel probe in `scripts/wheel_smoke.py` prove at runtime that `import pachinko_client` never imports `typer`, `click`, or `rich` ([decision 0007](0007-typer-out-of-library-import.md), [decision 0010](0010-coverage-and-wheel-smoke.md)).
- **External dependency rule during bootstrap:** `tach check-external` rejects any undeclared, dev-only, or transitive third-party import in `src/` today. `unused_external_dependencies = "off"` remains off during bootstrap because the skeleton does not yet import `anyio` or `httpx2`; **the first wire-feature ticket** turns `unused_external_dependencies` to `"error"`.
- **Offline gate, positive controls, and commit hook:** `just boundaries` runs `tach check`, `tach check-external`, and `scripts/check_boundaries.py` (membership check, explicit CLI import check, and positive controls executed on throwaway copies, never on real `src/`) offline as part of `just check`. A local `prek` hook in [.pre-commit-config.yaml](../../.pre-commit-config.yaml) runs `just boundaries` with `pass_filenames: false` whenever a Python file, `tach.toml`, or `pyproject.toml` changes.

## Consequences

- Any library import of the CLI (including behind `TYPE_CHECKING`), private library symbol access or whole-package `import pachinko_client` from CLI-layer modules, undeclared file under `src/` (even without cross-module imports), undeclared third-party import in `src/`, or undocumented/unused `# tach-ignore` directive fails `just boundaries`, `just check`, and `git commit` hooks.
- Weakening `tach.toml` (such as excluding `src/`, dropping `layers`, relaxing `[[interfaces]]`, changing `root_module`, or downgrading ignore rules to `"warn"`) causes `scripts/check_boundaries.py` positive controls to fail.
- Adding new modules, layers, or library exports requires updating `tach.toml` alongside the code that introduces them, and the first wire-feature ticket must flip `unused_external_dependencies = "error"` once `anyio` and `httpx2` are imported.
