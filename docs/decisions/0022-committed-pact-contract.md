# 0022: A committed Pact contract instead of the service binary

## Status

Accepted

Supersedes section 4 of [0021](0021-rebuild-server-wire-and-end-to-end-tests.md), the `.service-commit` file in its section 2, and its consequences that rest on the service binary or the end-to-end tests: that drift between the repositories fails a test here, the need for a built `pachinko`, `PACHINKO_BIN`, the Rust version, and what those tests check. The rest of 0021 stands. The item of [0018](0018-mvp-client-scope.md) that keeps Pact files in a gitignored folder and defers their delivery no longer holds; its rule of one pin does. In [0009](0009-respx2-for-client-http-faking.md) and [0011](0011-banned-imports-and-no-mocks.md), "Pact" is meant literally again, and means this record where they link to [0008](0008-pact-contract-testing.md).

## Context

Since 0021 the tests of what the service must honour run the library and the CLI against the real `pachinko` binary. Every contributor and every CI leg therefore builds a Rust service to test a pure-Python client, and the service learns nothing from those tests: they live here, and it cannot run them.

The maintainer asked for the opposite direction: this project stops depending on the service binary, and produces a contract that the service is tested and developed against.

[0008](0008-pact-contract-testing.md) had such a contract, and 0021 dropped it for a good reason. Its file was gitignored, how it reached the service was left open, and nothing ever verified it, so the client and the service drifted apart unnoticed.

## Decision

### 1. The contract is a tracked file

- `pacts/pachinko-client-pachinko.json` is a Pact V4 contract between consumer `pachinko-client` and provider `pachinko`. It is generated, and never edited by hand.
- `just pact` rewrites it. A test generates it again and fails when the tracked file differs, so `just check` keeps it current and a contract change shows in the diff of the pull request that makes it.
- The service reads it from this repository at a commit it chooses. There is no Pact Broker and no CI artifact.
- The versions that Pact records of itself are left out of the file, so upgrading `pact-python` does not change the contract.

### 2. One table is both the contract and the tests

`tests/contract.py` holds every interaction once: its provider states, its request, its reply, the library call and the CLI command that send it, and what each makes of the reply. The tracked file is written from that table. The tests run each row through the library, on both `anyio` backends, and through the CLI, against Pact's mock server on loopback. An interaction that the client does not send, or cannot read, fails.

The README's examples run against rows of the same table, so what the README shows is part of what the service promises.

### 3. The service can set up every state without a test hook

[`pacts/README.md`](../../pacts/README.md) is the hand-off to the service. It lists each provider state with its parameters and what it returns. Four rules keep the contract verifiable:

- **Every interaction starts from `the queue is empty`.** A pull takes the front pocket of the whole queue, so a record left by one interaction changes the next.
- **States are few and take parameters.** The first is a service started afresh, with one `serve` flag where the state names it. Every other one is set up with requests the service already answers. None needs a test hook in the service.
- **What the service makes up is matched by shape.** A lease id is a hyphenated lower-case UUID, `expires_at` is an integer, and a refusal's `message` is any text. Everything else is matched exactly. A request that names a lease the states made takes its id from the provider state's `lease_id`; an id that was never granted is written out.
- **Each refusal is asked for in a request that a later check would refuse too**, where one exists, so the order of the service's checks is part of the contract.

### 4. What the contract cannot hold stays with `respx2`

- Verifiers normalise a request path before they send it, so `%2E` and `%2E%2E` segments never reach the service. `tests/test_routes.py` covers how the client sends them.
- Verifiers do not fill in a reply from a provider state, so the contract cannot say that a release answers with the id of the lease it ended. The client checks that itself, and a `respx2` test covers it.
- Lapses, renewals over time, lost refusals, and what a batch or a mark does to the queue later are the service's behaviour, not one request and one reply. The service's own tests cover them. `hold_lease` is tested against faked replies.

### 5. The binary goes

`tests/test_end_to_end.py`, the service fixtures, `just install-service`, `.service-commit`, `PACHINKO_BIN`, `.tools/`, and the Rust and service-cache steps in CI are removed. The commit whose wire the specifications describe is written in `docs/specs/wire.allium`, and still moves only with a new record that amends the specifications first.

## Consequences

- `just initialize` needs no Rust toolchain, here or in CI.
- **Nothing in this repository notices when the service changes.** Drift is caught where the service verifies the contract, and until `BiscuitBin/pachinko` does that in its own CI, it is caught nowhere. This is the gap that 0021 closed, and it is open again until then.
- The contract is verified once, by hand, against the service at the commit in `wire.allium`, before it is handed off. The ticket records the run.
- `pact-python` is a development dependency again, pinned exactly. It brings a native library, and wheels exist for every platform CI uses. Its anonymous usage reporting is turned off.
- Where the states made the lease, the published path matches any well-formed id, because the service makes up its ids. The tests here serve the exact path instead, so a client that names another lease fails them.
- Revisit the delivery by file if a second consumer or several service versions need the contract at once; that is what a broker is for.
