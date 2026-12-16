# 0020: Inline snapshots beside assertions

## Status

Accepted

## Context

The CLI and route tests assert exit codes and chosen JSON fields. A reader cannot see from them what a command prints, and a changed help text or error message can pass every test. Snapshot tests solve both, but a snapshot is accepted by running a command, so on its own it proves only that output did not change, not that it is right.

## Decision

- **Library:** `inline-snapshot`, an exact dev pin, keeps the expected text in the test file. Its classifiers do not list Python 3.15, this project's default; creating, fixing, and comparing snapshots was tried on 3.11, 3.14, and 3.15 before adopting it.
- **Purpose:** snapshots make output readable and make every change to it a diff that someone approves. They never replace an assertion. What a test proves is stated by ordinary assertions, and a snapshot sits beside them.
- **Approval:** `just snapshots` is the only recipe that writes. It rewrites the snapshots, then runs the same tests again with the library disabled, so it still fails when an ordinary assertion does. The diff is the thing to review. Snapshots are never edited by hand.
- **Gate:** `just coverage`, and so `just check`, passes `--inline-snapshot=disable`. Snapshots are then plain values: a mismatch fails and nothing is written. `default-flags` and `default-flags-tui` are both `report`, so a plain test run in a terminal does not write or prompt either. The `INLINE_SNAPSHOT_DEFAULT_FLAGS` environment variable overrides them, so the `Justfile` unexports it.
- **Views:** `tests/snapshot_views.py` renders CLI runs, requests, and errors as labelled lines. The labels show which stream a line came from and keep captured output from breaking the EditorConfig and line-length checks, so neither check needs an exception. Temporary paths, ports, and the package version become placeholders. Help is rendered 88 columns wide without colour.
- **Left out:** Pact tests, colour tests, 65,536-character URLs, tables whose rows already hold the full output, and text that differs by operating system or Python version.

## Consequences

- A change to help or error text needs `just snapshots` and shows up in review.
- Two branches that each add a command both change the root help, so the second to merge must bring in `main` and run `just snapshots`, even when Git reports no conflict.
- The views drop trailing spaces, because the repository allows none, so a change in trailing spaces alone is not seen. `CliRunner` reads `\r\n` as a newline, so that change is not seen either.
- A snapshot entry for a removed test case stays until someone runs `uv run --frozen pytest --inline-snapshot=trim` on that file.
- If a Python or `inline-snapshot` release stops snapshots being written, the gate still compares them, and only `just snapshots` is affected.
