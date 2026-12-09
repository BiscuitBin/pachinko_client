# 13: Module boundaries with tach

**What to build:** The package's internal architecture is declared and enforced by tach (<https://github.com/tach-org/tach>), so a boundary can't be crossed silently. At this stage there are two modules: the library, `pachinko_client`, and the CLI, `pachinko_client.cli`. The CLI may import the library; the library may never import the CLI. tach also checks that every third-party import in `src` is a declared runtime dependency.

**Constraints:** Do not depend on or copy from biscuit-games-tooling. No pachinko wire behaviour yet. Pushing, opening pull requests and changing GitHub settings each need the maintainer's authorization.

**Blocked by:** 01 (Installable client and CLI behind one green check)

**Status:** ready-for-agent

## Configuration (state this exactly)

`tach.toml`. It was checked against tach 0.35.3 on a throwaway copy of the package shape: the clean layout passes `tach check` and `tach check-external`, and a library import of the CLI module fails with a layer error.

```toml
source_roots = ["src"]
exclude = ["**/__pycache__", "build/", "dist/", "tests/", "scripts/"]
# Fail on declared dependencies that are no longer used.
exact = true
forbid_circular_dependencies = true
# Every cross-layer dependency is declared, even when the layer order would allow it.
layers_explicit_depends_on = true
# Type-only imports respect the boundaries too.
ignore_type_checking_imports = false
# Every file under src belongs to a declared module.
root_module = "forbid"
# Highest first: a layer may depend on the layers below it, never above.
layers = ["cli", "client"]

[[modules]]
path = "pachinko_client.cli"
layer = "cli"
depends_on = ["pachinko_client"]

[[modules]]
path = "pachinko_client"
layer = "client"
depends_on = []

# The CLI uses the library only through what it exposes.
[[interfaces]]
from = ["pachinko_client"]
expose = ["__version__"]

[rules]
unused_ignore_directives = "error"
require_ignore_directive_reasons = "error"
unused_external_dependencies = "error"
```

## Acceptance

- [ ] tach is an exact-pinned development dependency at the latest release (0.35.3 at the time of writing), not a runtime one
- [ ] The configuration above is in place. Extra modules, layers or interfaces are added only as the code needs them, each in the same change as that code
- [ ] `just boundaries` runs `tach check` and `tach check-external`, offline, and is part of `just check`
- [ ] If ticket 05 has landed, a local prek hook runs `just boundaries` when a Python file, `tach.toml` or `pyproject.toml` changes, with `pass_filenames: false`; otherwise 05 adds it alongside `py-lint`
- [ ] Every `tach-ignore` comment carries a reason, and an unused one fails the check
- [ ] Positive controls (ticket 02's pattern) prove the gate still fires. Each runs on a throwaway copy, never on the real `src`:
  - a library module importing the CLI fails `tach check`;
  - an import of an undeclared third-party package fails `tach check-external`.
- [ ] A decision record covers:
  - the layers and why the library may never depend on the CLI;
  - that tach enforces the boundary statically, while the import test and wheel smoke prove it at run time.

  If the decisions folder doesn't exist yet (ticket 03 owns its index), create it with the short Status, Context, Decision, Consequences format.
- [ ] Before hand-back, request an adversarial Codex review of the branch against `main` (the Codex plugin's adversarial-review), then fix or rebut each finding in the hand-back
- [ ] The hand-back shows each control failing, then passing once it is removed
