# 03: Agent and contributor guide

**What to build:** An agent or person new to the repo can learn what pachinko-client is for, set it up, make a change, and know when it is done. They use the same domain words as the pachinko service.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. No pachinko wire behaviour yet. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 01 (Installable client and CLI behind one green check)

**Status:** ready-for-agent

- [ ] `AGENTS.md` is the single source of agent instructions, and `CLAUDE.md` contains only `@AGENTS.md`
- [ ] `AGENTS.md` covers:
  - the purpose;
  - `just initialize`;
  - "done" means `just check` passes, and a check is never weakened to get there;
  - test-first;
  - one worktree per ticket;
  - tickets in `.scratch/<feature>/issues/NN-slug.md` (tracked);
  - scratch space in `ai_tmp/` (gitignored);
  - structured concurrency on anyio only;
  - pytest only: no unittest and no mock libraries. HTTP is faked with respx2 or Pact, and other collaborators with small hand-written fakes;
  - not depending on or copying from biscuit-games-tooling;
  - which actions need explicit authorization: push, open a pull request, change GitHub settings, publish.
- [ ] `AGENTS.md` points to the recipe list instead of repeating it, and stays short enough to read in full every session
- [ ] The README states the goal (an MVP anyio client and CLI for pachinko). It says no wire features exist yet and shows how to run the command from source
- [ ] A contributing guide covers setup, the check, and secondary worktrees
- [ ] A terminology page adopts the service's vocabulary for names in the API and CLI, and links to the upstream terminology page at a recorded commit (`BiscuitBin/pachinko` `quint-spec`, `cccf280` or newer)
  - Terms: Pocket, Record, Rank, Payload, Supersede, Lease, Consumer, Publisher, Batch, Held set, Mark, Dead letter.
  - Words to avoid: "partition" or "group" for pocket; "message" or "item" for record; "body" for payload; "upsert" for supersede; "worker" or "subscriber" for consumer; "producer" for publisher.
- [ ] A decisions folder has a short format (Status, Context, Decision, Consequences), an index, and records for:
  - the toolchain: uv, hatchling, just, prek;
  - the Python 3.11 floor;
  - the dependency pinning policy: runtime dependencies as ranges, dev tools as exact pins, the lockfile as the real pin;
  - not using biscuit-games-tooling;
  - httpx2 over httpx;
  - keeping Typer out of the library import.
- [ ] Records that later tickets own (01: copyright headers, 02: structured concurrency and banned imports, 05: the secrets scanner and taplo, 06: specs, 07: Pact instead of a real server and respx2 instead of respx, 13: module boundaries with tach) are written in those tickets; this one leaves room for them in the index
- [ ] Before hand-back, rebase onto the current `main`, resolve conflicts in shared files (`uv.lock`, `Justfile`, `ruff.toml`, the hook config, the check sequence) by keeping every gate already on `main`, and re-run `just check`
- [ ] Before hand-back, request an adversarial Codex review of the branch against `main` (the Codex plugin's adversarial-review), then fix or rebut each finding in the hand-back
- [ ] Following only these docs in a fresh clone reaches a green `just check`
