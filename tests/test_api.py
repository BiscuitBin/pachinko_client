# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Public package surface and packaging metadata tests for `import pachinko_client`."""

import ast
import importlib.metadata
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

# Probe runs in a fresh, isolated interpreter (`python -I`) so imports from the
# pytest process cannot affect `sys.modules`.
PROBE = """
import importlib.metadata
import json
from pathlib import Path
import sys

import pachinko_client

package_dir = Path(pachinko_client.__file__).resolve().parent
print(json.dumps({
    "modules": sorted(sys.modules),
    "all": getattr(pachinko_client, "__all__", None),
    "all_type": type(getattr(pachinko_client, "__all__", None)).__name__,
    "version": getattr(pachinko_client, "__version__", None),
    "metadata_version": importlib.metadata.version("pachinko-client"),
    "has_py_typed": (package_dir / "py.typed").is_file(),
}))
"""

CLI_ONLY = frozenset({"typer", "rich", "click"})
REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_PACKAGE_DIR = REPO_ROOT / "src" / "pachinko_client"


@pytest.fixture(scope="module")
def imported() -> dict[str, object]:
    """Inspect `import pachinko_client` inside a fresh isolated Python process."""
    result = subprocess.run(
        [sys.executable, "-I", "-c", PROBE],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    report: dict[str, object] = json.loads(result.stdout)
    return report


def test_import_pachinko_client_does_not_load_cli_stack(imported: dict[str, object]) -> None:
    """`import pachinko_client` does not eagerly import typer, rich, or click."""
    modules = imported["modules"]
    assert isinstance(modules, list)
    loaded = sorted(name for name in modules if str(name).partition(".")[0] in CLI_ONLY)
    assert loaded == []


EXPECTED_PUBLIC_ALL: list[str] = [
    "DEFAULT_TIMEOUT",
    "BadRequestError",
    "Batch",
    "BatchPublishOutcome",
    "BatchPublishResult",
    "BodyTooLargeError",
    "ClientClosedError",
    "ClientTimeout",
    "EqualRankError",
    "HealthStatus",
    "HeldRecord",
    "InvalidArgumentError",
    "Lease",
    "LeaseId",
    "LeaseLostError",
    "LeaseNotActiveError",
    "LeaseNotYoursError",
    "LeaseReleaseError",
    "Mark",
    "MarkConflictError",
    "MarkResult",
    "NoPocket",
    "NotReadyError",
    "PachinkoClient",
    "PachinkoError",
    "PayloadTooLargeError",
    "PocketFate",
    "ProtocolError",
    "PublishOutcome",
    "PublishRecord",
    "PullResult",
    "PullTimeoutError",
    "PulledRecord",
    "ReadinessStatus",
    "RecordNotHeldError",
    "RefusalError",
    "ReleaseResult",
    "RenewResult",
    "RequestTimeoutError",
    "TooManyRowsError",
    "TransportError",
    "TransportTimeoutError",
    "__version__",
    "decode_payload",
    "encode_payload",
]


def test_public_api_exports_expected_surface(imported: dict[str, object]) -> None:
    """`pachinko_client.__all__` exports the exact expected public surface."""
    assert imported["all"] == EXPECTED_PUBLIC_ALL
    assert imported["all_type"] == "list"


def test_public_all_and_removed_hold_lease_symbols(imported: dict[str, object]) -> None:
    """Old `hold_lease` API is removed; `LeaseLostError`/`LeaseReleaseError` and T08 stay."""
    import pachinko_client  # noqa: PLC0415 -- verify module attributes directly alongside probe

    exported = imported["all"]
    assert isinstance(exported, list)
    assert len(exported) == len(EXPECTED_PUBLIC_ALL)
    assert exported == EXPECTED_PUBLIC_ALL
    for removed in ("DEFAULT_LEASE_HOLD_POLICY", "HeldLease", "LeaseHoldPolicy"):
        assert removed not in exported
        assert not hasattr(pachinko_client, removed)
    assert not hasattr(pachinko_client.PachinkoClient, "hold_lease")
    assert not hasattr(pachinko_client.PachinkoClient, "pull")
    assert hasattr(pachinko_client.PachinkoClient, "acquire_lease")
    for kept in (
        "LeaseLostError",
        "LeaseReleaseError",
        "PublishRecord",
        "BatchPublishOutcome",
        "BatchPublishResult",
        "decode_payload",
    ):
        assert kept in exported
        assert hasattr(pachinko_client, kept)


def test_version_matches_installed_metadata(imported: dict[str, object]) -> None:
    """`pachinko_client.__version__` comes from installed package metadata."""
    expected = importlib.metadata.version("pachinko-client")
    assert imported["version"] == imported["metadata_version"]
    assert imported["version"] == expected


def test_package_ships_py_typed_marker(imported: dict[str, object]) -> None:
    """The installed package includes a PEP 561 `py.typed` marker."""
    assert imported["has_py_typed"] is True


def test_package_metadata_carries_apache_license_and_python_floor() -> None:
    """Installed distribution metadata declares Apache-2.0, author, and Python >=3.11."""
    metadata = importlib.metadata.metadata("pachinko-client")
    assert metadata["License-Expression"] == "Apache-2.0"
    assert metadata["Requires-Python"] == ">=3.11"
    author = metadata["Author"]
    assert author == "Steven Cutting"

    license_path = REPO_ROOT / "LICENSE"
    assert license_path.is_file()
    license_text = license_path.read_text(encoding="utf-8")
    assert "Apache License" in license_text
    assert "Version 2.0, January 2004" in license_text
    assert re.search(
        rf"^   Copyright \d{{4}}(?:-\d{{4}})? {re.escape(author)}$",
        license_text,
        re.MULTILINE,
    ), "LICENSE does not name the package Author as copyright holder"

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["authors"] == [{"name": author}]

    ruff_cfg = tomllib.loads((REPO_ROOT / "ruff.toml").read_text(encoding="utf-8"))
    notice_rgx = ruff_cfg["lint"]["flake8-copyright"]["notice-rgx"]
    compiled = re.compile(notice_rgx)
    assert compiled.match(f"# Copyright 2026 {author}\n# SPDX-License-Identifier: Apache-2.0\n")
    assert not compiled.match(
        "# Copyright 2026 Different Holder\n# SPDX-License-Identifier: Apache-2.0\n"
    )


def test_runtime_dependencies_are_exact_expected_set() -> None:
    """Direct runtime dependencies are exactly anyio, httpx2, and typer."""
    requires = importlib.metadata.requires("pachinko-client") or []
    names = {
        re.split(r"[<>=!~;\[\s]", req, maxsplit=1)[0].lower().replace("_", "-") for req in requires
    }
    assert names == {"anyio", "httpx2", "typer"}


def test_only_cli_module_imports_typer_and_no_hardcoded_version() -> None:
    """Within `src/pachinko_client`, only `cli.py` imports typer and version isn't duplicated."""
    metadata_version = importlib.metadata.version("pachinko-client")
    for path in sorted(SRC_PACKAGE_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.partition(".")[0] == "typer":
                        assert path.name == "cli.py", f"{path} unexpectedly imports typer"
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module.partition(".")[0] == "typer":
                    assert path.name == "cli.py", f"{path} unexpectedly imports typer"
            elif isinstance(node, ast.Constant) and node.value == metadata_version:
                pytest.fail(f"{path} duplicates version literal {metadata_version!r}")
