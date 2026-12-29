# Module boundaries

`pachinko-client` enforces its package layer and external-dependency boundaries offline with `tach` ([decision 0017](decisions/0017-module-boundaries-with-tach.md)) and [scripts/check_boundaries.py](../scripts/check_boundaries.py).

- The library (`pachinko_client`, layer `client`) never depends on the CLI (`pachinko_client.cli` or `pachinko_client.__main__`, layer `cli`).
- The CLI imports from `pachinko_client` only through the exact runtime symbols listed in `[[interfaces]] expose` ([decision 0018](decisions/0018-mvp-client-scope.md), Section 7, extended by [decision 0021](decisions/0021-rebuild-server-wire-and-end-to-end-tests.md)).
- Every declared runtime dependency in [pyproject.toml](../pyproject.toml) must be imported by `src/pachinko_client/` (`unused_external_dependencies = "error"`), and undeclared, dev-only, or transitive imports are rejected.

## Configuration (state this exactly)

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
path = "pachinko_client.__main__"
layer = "cli"
depends_on = ["pachinko_client.cli"]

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
expose = [
  "BadRequestError",
  "BatchPublishOutcome",
  "BodyTooLargeError",
  "EqualRankError",
  "InvalidArgumentError",
  "LeaseNotActiveError",
  "LeaseNotYoursError",
  "MarkConflictError",
  "NoPocket",
  "NothingClaimed",
  "NotReadyError",
  "PachinkoClient",
  "PachinkoError",
  "PayloadTooLargeError",
  "ProtocolError",
  "PublishRecord",
  "PullTimeoutError",
  "RecordNotHeldError",
  "RefusalError",
  "RequestTimeoutError",
  "TooManyRowsError",
  "TransportError",
  "TransportTimeoutError",
  "__version__",
  "decode_payload",
  "encode_payload",
]

[rules]
unused_ignore_directives = "error"
require_ignore_directive_reasons = "error"
unused_external_dependencies = "error"
```
