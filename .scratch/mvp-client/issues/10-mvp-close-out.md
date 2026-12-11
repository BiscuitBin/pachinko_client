# 10: MVP close-out

**What to build:** The MVP is documented, smoke-tested from the built wheel, audited against its spec, and reviewed as a whole. The follow-ups are recorded so that nothing known is lost.

**Constraints:**

- No new wire behaviour. A defect found here is fixed in this ticket only if it is small and covered by a test. Otherwise it is recorded as a follow-up.
- No live server (decision 0008), and the wheel smoke never touches the network.
- Do not depend on or copy from biscuit-games-tooling. Pushing, opening pull requests, changing GitHub settings and publishing a package or release each need the maintainer's authorization.

**Blocked by:** 06 (Ack and nack), 08 (Batch publish), 09 (Held-lease helper)

**Status:** ready-for-agent

## Documentation

- [ ] `README.md` shows library usage covering:
  - opening the client;
  - publishing;
  - pulling;
  - acking or nacking under the held-lease helper;
  - handling a refusal;
  - lost-batch recovery.

  A test extracts each fenced Python example from `README.md` and runs it against respx2, so the docs cannot drift from the API.
  - Examples are `async` functions that the test awaits under the anyio plugin, on both backends. Only `src/pachinko_client/cli.py` may call `anyio.run`, so a test never calls it. An example that shows `anyio.run` is shown but not run, and the test checks that it calls a function that is run.
- [ ] A CLI reference lists every command, its options and environment variables, its input and output, and its exit codes. A test checks it against `--help` and against each command's own `<command> --help`, or it is generated from them. The exit codes are checked against the exit-code table from ticket 03.
- [ ] `AGENTS.md` describes the client as it now is. The "specified ahead of implementation" note that ticket 02 put in the spec headers is removed.

## Wheel smoke

- [ ] `scripts/wheel_smoke.py` exercises every new CLI command from the installed wheel, offline. Each command runs with valid arguments against a closed loopback port, with the proxy environment stripped (ticket 03's pattern), and asserts its transport-failure exit code. This proves the command reaches the transport from the installed wheel. A usage error alone does not count. No command reaches the network or DNS.
- [ ] The exact-`__all__` assertion matches the final public surface.

## Audit

- [ ] Audit the spec against the implementation and the tests. Every item in `docs/specs/` maps to code and a test, and every public name and CLI command maps to the spec. Record the table in the hand-back.
  - A gap in behaviour that 0018 or the spec puts in the MVP blocks this ticket. Fix it here, or reopen the slice ticket that owns it.
  - Only behaviour that 0018 puts out of scope, or that the maintainer defers in writing, may become a follow-up.
- [ ] Audit the wire against the pin. Every route, status, code and outcome in `http-api.md` at the pin maps to a Pact interaction or a respx2 test, or is named as untested with a reason.

## Whole-MVP review

- [ ] Commit both audit tables in an extra `## Audit` section at the end of this ticket. Then run the `design` review in `.scratch/mvp-client/README.md` over them, and fix or rebut each finding.
- [ ] After rebasing onto the current `main`, run the whole-MVP review with the moment `handback` and the name `mvp-10-whole`. It reviews `git diff <base>...HEAD` rather than `main...HEAD`. `<base>` is the `main` commit that ticket 01's merge built on; record it in the hand-back. The diff may include unrelated maintenance commits, so name them in the prompt as out of scope. Fix or rebut each finding.

## Follow-ups

- [ ] A follow-up list is added to this ticket and to a "Status" section in `README.md`. Accepted decision records are not edited. The list holds at least:
  - **Provider verification of the pact files:** how they reach `pachinko`, which decision 0008 left open.
  - **The ruled, not landed drift (T51, T46, T60):** a re-pin ticket that names each row of the README's "Ruled, not landed" table that changes the wire. T48 and T52 change nothing on the wire.
  - **Risks and untested items:** every risk the slice hand-backs named, such as the router edges ticket 04 took from T60's context rather than `http-api.md`, and every wire fact the audit found untested.

## Done

- [ ] `just check` passes
- [ ] Before the whole-MVP review, rebase onto the current `main` and re-run `just check`
- [ ] Fail-then-pass evidence in the hand-back: a docs example test failing when the example calls a method that does not exist, then passing.
- [ ] The hand-back has the review table, the audit tables and the follow-up list.
