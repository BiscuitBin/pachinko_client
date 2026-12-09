# 0005: Self-contained tooling without `biscuit-games-tooling`

## Status

Accepted

## Context

Sibling BiscuitBin repositories route their check runner and validators through an external Git-sourced package, `biscuit-games-tooling`. That package raises the Python requirement for tooling (forcing split dependency groups so the full check cannot run on Python 3.11) and couples repository checks to conventions owned outside `pachinko-client`.

## Decision

Do not depend on or copy from `biscuit-games-tooling`. Keep `pachinko-client`'s `Justfile`, `scripts/check.py`, `scripts/initialize.sh`, and any future helper scripts self-contained in this repository, written against Python 3.11+ and POSIX `sh`.

## Consequences

- The entire `just check` gate runs identically on Python 3.11 and Python 3.15 with no split tooling dependency group and no external Git dependency.
- Contributors and agents can inspect and update the check runner directly in this repository without coordinating releases across another repository.
- Shared conventions with sibling repositories are maintained explicitly rather than inherited through a shared checker package.
