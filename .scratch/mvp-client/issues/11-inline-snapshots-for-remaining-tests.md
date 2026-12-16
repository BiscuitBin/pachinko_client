# 11: Inline snapshots for the remaining tests

**What to build:** The tests that ticket 04 left alone show their output in inline snapshots too, under the rules of [decision 0020](../../../docs/decisions/0020-inline-snapshots.md). A reviewer can then read what the library and the repository's scripts say, and a changed message becomes a diff to approve.

**Constraints:**

- Snapshots go beside ordinary assertions and never replace one. No assertion is removed.
- Use `tests/snapshot_views.py`. Extend it only when two tests need the same new view.
- Write snapshots with `just snapshots`, never by hand.
- Leave out what decision 0020 leaves out: Pact tests, colour tests, very long URLs, tables that already hold the full output, and text that differs by operating system or Python version.

**Blocked by:** 04 (Publish one record)

**Status:** ready-for-agent

## Tests

- [ ] **Pull and lease:** `tests/test_cli_pull.py`, `tests/test_pull.py` and `tests/test_lease.py`. Ticket 05's pull request (#20) plans to add these itself. Tick this box if it landed with them; otherwise add them here.
- [ ] **Other library tests:** the errors raised in `tests/test_client.py`, `tests/test_codecs.py` and `tests/test_refusals.py`.
- [ ] **Tooling scripts:** the messages that contributors read when a check fails, from the tests of the scripts under `scripts/`, such as `tests/test_check_runner.py`, `tests/test_policy_checks.py` and `tests/test_wheel_smoke.py`. Replace temporary paths, commit hashes and durations with placeholders, or leave the message out.

Tests that tickets 06 to 09 add are out of scope here.

## Done

- [ ] `just check` passes.
- [ ] Every assertion in the changed tests is still there. The hand-back says how that was checked.
- [ ] Fail-then-pass evidence in the hand-back: a changed script message fails `just check` with a readable diff, and `just snapshots` updates only that snapshot.
- [ ] The changed tests pass on Python 3.11 and 3.15, and with `GITHUB_ACTIONS=true`.
