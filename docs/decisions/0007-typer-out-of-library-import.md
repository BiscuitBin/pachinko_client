# 0007: Keep Typer out of the library import

## Status

Accepted

## Context

`pachinko-client` distributes both an importable async Python library (`pachinko_client`) and a Typer command-line interface (`pachinko-client`) in one package. Applications that import `pachinko_client` as a library should not pay CLI import overhead or pull terminal presentation dependencies (`typer`, `click`, `rich`) into library code paths.

## Decision

Only `pachinko_client.cli` imports `typer` (and `pachinko_client.__main__` delegates to `pachinko_client.cli:app` only when executed as `__main__`). `import pachinko_client` and all library modules must never import `typer`, `click`, or `rich`.

## Consequences

- Today's automated tests in `tests/test_api.py` cover two specific checks:
  - `test_import_pachinko_client_does_not_load_cli_stack` runs `import pachinko_client` in a fresh isolated interpreter (`python -I`) and fails if `typer`, `click`, or `rich` appears in `sys.modules` (it checks top-level package import, not lazy library submodules not imported by `__init__.py`).
  - `test_only_cli_module_imports_typer_and_no_hardcoded_version` scans the AST of `src/pachinko_client/**/*.py` and fails if any module other than `cli.py` directly imports `typer` (it does not statically check for direct `click` or `rich` imports in library submodules).
- Broader static module-boundary and third-party dependency enforcement across all library modules is left to ticket 13 (`tach`), where `pachinko_client.cli` may depend on `pachinko_client`, never the reverse.
- Library code remains decoupled from CLI argument parsing, exit codes, and terminal formatting; if the CLI is ever split into an optional extra or separate distribution later, the import boundary is already clean.
