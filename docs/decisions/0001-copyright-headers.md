# 0001: Copyright and SPDX headers

## Status

Accepted

## Context

Every Python source, test, script, and fixture file in `pachinko-client` is licensed under Apache-2.0 and needs an unambiguous, machine-checked copyright and license header. Relying on manual review or unanchored copyright matching lets files slip through with a missing SPDX line, a mismatched holder, or a notice hidden inside a module docstring.

## Decision

Every Python file opens with:

```python
# Copyright <year> Steven Cutting
# SPDX-License-Identifier: Apache-2.0
```

`ruff.toml` keeps `CPY001` enabled under `select = ["ALL"]` and configures `[lint.flake8-copyright]` with an anchored `notice-rgx` matching an optional shebang followed by both header lines with `Steven Cutting` as the holder.

## Consequences

- Missing headers, missing SPDX lines, wrong copyright holders, and notices placed inside module docstrings fail `just py-lint`.
- Automated tests verify the regex rejects each failure mode.
- Ticket 02 adds permanent positive-control fixtures and forbids inline `# noqa: CPY001` suppressions.
