# Instructions for agents

`pachinko-client` is a small synchronous Python client for the
[pachinko](https://github.com/BiscuitBin/pachinko) work queue. The queue's behaviour and wire are
specified by pachinko's README; this repository's [README.md](README.md) documents the client.

## Prime directive: keep it simple

- The whole client is one module, `src/pachinko_client/__init__.py`, on one dependency, `httpx2`.
  A change that adds a concept, a public name, a dependency or a file must show that the client is
  broken without it. Prefer deleting and merging to adding.
- Objects in the Alan Kay sense: `Pachinko` is the queue as a local object and `Lease` is a
  consumer's claim on a pocket; you tell them what to do. `Record` is a plain value.
- No mock libraries and no fake queue: unit tests replay canned replies through
  `httpx2.MockTransport`, and the end-to-end tests run against the real `pachinko` binary.
- Every Python file opens with the two-line Apache-2.0 copyright header.
- Behaviour, its test and its README text land together.

## Check

A change is done when all of these pass, with no end-to-end test skipped:

```sh
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy
PACHINKO_BIN=/path/to/pachinko uv run pytest
```

`PACHINKO_BIN` names a built `pachinko` server binary (`cargo build --release` in the pachinko
repository gives `target/release/pachinko`). Never weaken a check or skip a test to make a run
pass, and never hand-edit `uv.lock`.

## Authority

Authority stops at the worktree. Pushing, opening or merging a pull request, publishing a package
or release and changing repository settings each need the maintainer's explicit authorization,
and approval for one action is not approval for the next. Never read, print or commit a credential.
