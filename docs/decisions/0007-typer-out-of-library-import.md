# 0007: Keep Typer out of the library import

## Status

Accepted

## Context

`pachinko-client` distributes both an importable async Python library (`pachinko_client`) and a Typer command-line interface (`pachinko-client`) in one package. Applications that import `pachinko_client` as a library should not pay CLI import overhead or pull terminal presentation dependencies (`typer`, `click`, `rich`) into library code paths.

## Decision

Only `pachinko_client.cli` imports `typer` (and `pachinko_client.__main__` delegates to `pachinko_client.cli:app` only when executed as `__main__`). `import pachinko_client` and all library modules must never import `typer`, `click`, or `rich`.

## Consequences

- `tests/test_api.py` enforces this boundary at runtime by inspecting `sys.modules` in a fresh isolated interpreter (`python -I`) and via an AST scan over `src/pachinko_client`.
- Ticket 13 adds static layer enforcement with `tach` so `pachinko_client.cli` may depend on `pachinko_client`, never the reverse.
- Library code remains decoupled from CLI argument parsing, exit codes, and terminal formatting; if the CLI is ever split into an optional extra or separate distribution later, the import boundary is already clean.
