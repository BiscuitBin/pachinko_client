# pachinko-client

`pachinko-client` is an MVP pure-Python `anyio` client (`pachinko_client`) and Typer CLI (`pachinko-client`) for the `pachinko` work queue ([BiscuitBin/pachinko](https://github.com/BiscuitBin/pachinko)).

## Status

Early development. `pachinko-client` currently implements the shared `anyio` client core (`PachinkoClient`, wire codecs, refusal decoder, error taxonomy), the `healthz`, `readyz`, `publish`, `publish-batch`, `pull`, `lease`, `ack`, `nack`, `renew`, and `release` routes in both the Python API and the `pachinko-client` CLI (alongside `--help`, `--version`, and `version`), and the `hold_lease` library helper (`PachinkoClient.hold_lease`, `LeaseHoldPolicy`, `DEFAULT_LEASE_HOLD_POLICY`, `HeldLease`, `LeaseLostError`, `LeaseReleaseError`).

## Run from source

Requires `git`, [uv](https://docs.astral.sh/uv/), and [just](https://just.systems/). `uv` manages the Python interpreter (from [.python-version](.python-version)) and virtual environment automatically.

```sh
git clone https://github.com/BiscuitBin/pachinko_client.git
cd pachinko_client
just initialize
.venv/bin/pachinko-client --help
.venv/bin/pachinko-client --version
```

`just initialize` prepares this worktree's `.venv` (it needs the network and leaves tracked files untouched). Calling `.venv/bin/pachinko-client` directly uses this worktree's environment even if `UV_PROJECT_ENVIRONMENT` is set in your shell. You can also run `.venv/bin/pachinko-client version` or `.venv/bin/python -m pachinko_client --version`.

## Development

Run the offline check suite after `just initialize`:

```sh
just check
```

Run `just --list` to see all available recipes.

- [CONTRIBUTING.md](CONTRIBUTING.md) — setup, running the check, and working with secondary worktrees
- [docs/boundaries.md](docs/boundaries.md) — module-layer boundaries and `tach.toml` configuration
- [docs/terminology.md](docs/terminology.md) — domain vocabulary shared with the `pachinko` service
- [docs/decisions/README.md](docs/decisions/README.md) — architecture and tooling decision records
- [AGENTS.md](AGENTS.md) — instructions for coding agents

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).
