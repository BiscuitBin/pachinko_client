# pachinko-client

`pachinko-client` is an MVP pure-Python `anyio` client (`pachinko_client`) and Typer CLI (`pachinko-client`) for the `pachinko` work queue ([BiscuitBin/pachinko](https://github.com/BiscuitBin/pachinko)).

## Status

Early development. No `pachinko` wire features exist yet. Today `pachinko-client` provides only the installable package skeleton (`pachinko_client.__version__`) and a placeholder CLI supporting `--help`, `--version`, and `version`.

## Run from source

Requires `git`, [uv](https://docs.astral.sh/uv/), and [just](https://just.systems/). `uv` manages the Python interpreter (from [.python-version](.python-version)) and virtual environment automatically.

```sh
git clone https://github.com/BiscuitBin/pachinko_client.git
cd pachinko_client
just initialize
uv run --frozen pachinko-client --help
uv run --frozen pachinko-client --version
```

`just initialize` prepares this worktree's environment (it needs the network and leaves tracked files untouched). You can also run `uv run --frozen pachinko-client version` or `uv run --frozen python -m pachinko_client --version`.

## Development

Run the offline check suite after `just initialize`:

```sh
just check
```

Run `just --list` to see all available recipes.

- [CONTRIBUTING.md](CONTRIBUTING.md) — setup, running the check, and working with secondary worktrees
- [docs/terminology.md](docs/terminology.md) — domain vocabulary shared with the `pachinko` service
- [docs/decisions/README.md](docs/decisions/README.md) — architecture and tooling decision records
- [AGENTS.md](AGENTS.md) — instructions for coding agents

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).
