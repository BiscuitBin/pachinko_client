# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for tach module boundaries, external dependency checks, controls, and prek hook."""

import ast
import importlib.metadata
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from git_helpers import isolated_git_env, run_git

if TYPE_CHECKING:
    from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
TACH_CONFIG = REPO_ROOT / "tach.toml"
PYPROJECT_TOML = REPO_ROOT / "pyproject.toml"
PRE_COMMIT_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
JUSTFILE = REPO_ROOT / "Justfile"
CHECK_BOUNDARIES_SCRIPT = SCRIPTS_DIR / "check_boundaries.py"
CLI_SOURCE = REPO_ROOT / "src" / "pachinko_client" / "cli.py"
BOUNDARIES_DOC = REPO_ROOT / "docs" / "boundaries.md"

TACH_FAILURE_EXIT = 1
_EXACT_TACH_PIN_RE = re.compile(r"^tach==([0-9][0-9A-Za-z._+-]*)$")

EXPECTED_CLI_EXPORTS: list[str] = [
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


def _parse_dist_name(requirement: str) -> str:
    """Return the PEP 503 normalized package name from a PEP 508 dependency string."""
    raw = re.split(r"[<>=!~;\[\s@]", requirement.strip(), maxsplit=1)[0]
    return re.sub(r"[-_.]+", "-", raw).lower()


def _load_check_boundaries() -> "ModuleType":
    """Load scripts/check_boundaries.py by path without mutating sys.path."""
    assert CHECK_BOUNDARIES_SCRIPT.is_file(), f"missing script: {CHECK_BOUNDARIES_SCRIPT}"
    spec = importlib.util.spec_from_file_location("check_boundaries", CHECK_BOUNDARIES_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tach_bin() -> str:
    """Resolve the tach executable beside the active Python interpreter."""
    resolved = shutil.which("tach", path=str(Path(sys.executable).parent))
    assert resolved is not None, f"tach executable not found beside {sys.executable}"
    return resolved


def _just_bin() -> str:
    """Resolve `just` on PATH or in `~/.local/bin`."""
    search_path = os.pathsep.join(
        part for part in (os.environ.get("PATH", ""), str(Path.home() / ".local" / "bin")) if part
    )
    resolved = shutil.which("just", path=search_path)
    assert resolved is not None, "just executable not found on PATH or in ~/.local/bin"
    return resolved


def _uv_bin() -> str:
    """Resolve `uv` on PATH."""
    resolved = shutil.which("uv")
    assert resolved is not None, "uv executable not found on PATH"
    return resolved


def _run_tach(workdir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run tach inside `workdir` offline without modifying repository files."""
    return subprocess.run(
        [_tach_bin(), *args],
        cwd=workdir,
        capture_output=True,
        text=True,
        check=False,
    )


def _copy_package_shape(dest: Path) -> Path:
    """Copy `tach.toml`, `pyproject.toml`, and `src/` into a throwaway directory."""
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(TACH_CONFIG, dest / "tach.toml")
    shutil.copy2(PYPROJECT_TOML, dest / "pyproject.toml")
    shutil.copytree(
        REPO_ROOT / "src",
        dest / "src",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    return dest


def _clean_commit_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return an isolated environment for running git commits with production prek hooks."""
    env = isolated_git_env(extra, strip_virtual_env=True)
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    venv_bin = Path(sys.executable).parent.resolve()
    path_entries = [
        entry
        for entry in env.get("PATH", "").split(os.pathsep)
        if entry and Path(entry).resolve() != venv_bin
    ]
    just_dir = str(Path(_just_bin()).parent)
    if just_dir not in path_entries:
        path_entries.insert(0, just_dir)
    env["PATH"] = os.pathsep.join(path_entries)
    return env


def _init_gate_repo(repo: Path) -> Path:
    """Copy full repository gate configuration into a temp git repo and install prek hooks."""
    repo.mkdir(parents=True, exist_ok=True)
    run_git(repo, "init")
    for rel in (
        ".coveragerc",
        ".editorconfig",
        ".gitignore",
        ".markdownlint-cli2.jsonc",
        ".pre-commit-config.yaml",
        ".pre-commit-fix.yaml",
        ".python-version",
        "Justfile",
        "LICENSE",
        "README.md",
        "_typos.toml",
        "lychee.toml",
        "mypy.ini",
        "pyproject.toml",
        "pytest.ini",
        "ruff.toml",
        "tach.toml",
        "taplo.toml",
        "uv.lock",
    ):
        (repo / rel).write_bytes((REPO_ROOT / rel).read_bytes())
    for folder in ("src", "scripts", "docs"):
        shutil.copytree(REPO_ROOT / folder, repo / folder)
    shutil.copytree(
        REPO_ROOT / "tests",
        repo / "tests",
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"),
    )
    sync_proc = subprocess.run(
        [_uv_bin(), "sync", "--locked", "--offline", "--quiet"],
        cwd=repo,
        env=_clean_commit_env({"UV_PROJECT_ENVIRONMENT": str(repo / ".venv")}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert sync_proc.returncode == 0, sync_proc.stdout + sync_proc.stderr
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "--no-verify", "-m", "initial")

    install_proc = subprocess.run(
        [
            str(repo / ".venv" / "bin" / "python"),
            str(repo / "scripts" / "install_hooks.py"),
            "--skip-prepare",
        ],
        cwd=repo,
        env=_clean_commit_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert install_proc.returncode == 0, install_proc.stdout + install_proc.stderr
    return repo


def test_tach_is_exact_pinned_dev_dependency_only() -> None:
    """Tach has one exact dev pin in `pyproject.toml` and is absent from runtime deps."""
    pyproject = tomllib.loads(PYPROJECT_TOML.read_text(encoding="utf-8"))
    project = pyproject["project"]
    runtime_deps = project["dependencies"]
    optional_deps = project.get("optional-dependencies", {})
    build_requires = pyproject["build-system"]["requires"]
    dev_deps = pyproject["dependency-groups"]["dev"]

    assert not any(_parse_dist_name(dep) == "tach" for dep in runtime_deps)
    for extra_deps in optional_deps.values():
        assert not any(_parse_dist_name(dep) == "tach" for dep in extra_deps)
    assert not any(_parse_dist_name(dep) == "tach" for dep in build_requires)

    tach_entries = [dep for dep in dev_deps if _parse_dist_name(dep) == "tach"]
    assert len(tach_entries) == 1, f"expected exactly one tach dev entry, got {tach_entries!r}"
    match = _EXACT_TACH_PIN_RE.fullmatch(tach_entries[0])
    assert match is not None, (
        f"tach dev dependency must be an exact == pin, got {tach_entries[0]!r}"
    )
    assert importlib.metadata.version("tach") == match.group(1)


def test_tach_toml_matches_architecture_policy() -> None:
    """tach.toml enforces layers, exact CLI interface, ignore rules, and external dep rule."""
    assert TACH_CONFIG.is_file(), f"missing {TACH_CONFIG}"
    cfg = tomllib.loads(TACH_CONFIG.read_text(encoding="utf-8"))

    assert cfg["source_roots"] == ["src"]
    assert cfg["exclude"] == ["**/__pycache__", "build/", "dist/", "tests/", "scripts/"]
    assert cfg["exact"] is True
    assert cfg["forbid_circular_dependencies"] is True
    assert cfg["layers_explicit_depends_on"] is True
    assert cfg["ignore_type_checking_imports"] is False
    assert cfg["root_module"] == "forbid"
    assert cfg["layers"] == ["cli", "client"]

    assert cfg["modules"] == [
        {
            "path": "pachinko_client.__main__",
            "layer": "cli",
            "depends_on": ["pachinko_client.cli"],
        },
        {
            "path": "pachinko_client.cli",
            "layer": "cli",
            "depends_on": ["pachinko_client"],
        },
        {
            "path": "pachinko_client",
            "layer": "client",
            "depends_on": [],
        },
    ]
    assert cfg["interfaces"] == [
        {
            "from": ["pachinko_client"],
            "expose": EXPECTED_CLI_EXPORTS,
        }
    ]
    assert cfg["rules"] == {
        "unused_ignore_directives": "error",
        "require_ignore_directive_reasons": "error",
        "unused_external_dependencies": "error",
    }


def test_tach_toml_matches_documented_configuration() -> None:
    """The shipped `tach.toml` matches `docs/boundaries.md` verbatim byte-for-byte."""
    doc_text = BOUNDARIES_DOC.read_text(encoding="utf-8")
    match = re.search(
        r"^## Configuration \(state this exactly\)\n.*?```toml\n(?P<toml>.*?\n)```\n",
        doc_text,
        re.MULTILINE | re.DOTALL,
    )
    assert match is not None, f"missing configuration TOML block in {BOUNDARIES_DOC}"
    assert TACH_CONFIG.read_text(encoding="utf-8") == match.group("toml")


def test_just_boundaries_and_check_recipe_configuration() -> None:
    """`just boundaries` runs tach offline and is wired into `just check`."""
    justfile_text = JUSTFILE.read_text(encoding="utf-8")
    assert re.search(r"^boundaries:\s*$", justfile_text, re.MULTILINE)
    assert "tach check" in justfile_text
    assert "tach check-external" in justfile_text
    assert "scripts/check_boundaries.py" in justfile_text

    check_block_match = re.search(r"^check:\n(?P<body>(?:    .+\n)+)", justfile_text, re.MULTILINE)
    assert check_block_match is not None
    assert re.search(r"\bboundaries\b", check_block_match.group("body"))

    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env["UV_OFFLINE"] = "1"
    proc = subprocess.run(
        [_just_bin(), "boundaries"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_boundaries_script_passes_on_real_repo() -> None:
    """scripts/check_boundaries.py passes against the real repository."""
    proc = subprocess.run(
        [sys.executable, str(CHECK_BOUNDARIES_SCRIPT)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize(
    ("rel_path", "bad_import", "expected_target"),
    [
        (
            "src/pachinko_client/__init__.py",
            "import pachinko_client.cli\n",
            "pachinko_client.cli",
        ),
        (
            "src/pachinko_client/library_helper.py",
            "from pachinko_client import cli\n",
            "pachinko_client.cli",
        ),
        (
            "src/pachinko_client/__init__.py",
            "import pachinko_client.__main__\n",
            "pachinko_client.__main__",
        ),
        (
            "src/pachinko_client/library_type_only.py",
            (
                "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n"
                "    import pachinko_client.cli\n"
            ),
            "pachinko_client.cli",
        ),
    ],
)
def test_throwaway_library_importing_cli_fails_tach_check(
    tmp_path: Path,
    rel_path: str,
    bad_import: str,
    expected_target: str,
) -> None:
    """A library module importing the CLI (even behind TYPE_CHECKING) fails `tach check`."""
    copy_dir = _copy_package_shape(tmp_path / "copy")
    target = copy_dir / rel_path
    original = target.read_text(encoding="utf-8") if target.exists() else None
    target.write_text(
        f"{bad_import}{original}" if original is not None else bad_import,
        encoding="utf-8",
    )

    fail_proc = _run_tach(copy_dir, "check")
    combined = fail_proc.stdout + fail_proc.stderr
    assert fail_proc.returncode == TACH_FAILURE_EXIT, combined
    assert expected_target in combined
    assert "client" in combined
    assert "cli" in combined

    if original is None:
        target.unlink()
    else:
        target.write_text(original, encoding="utf-8")
    pass_proc = _run_tach(copy_dir, "check")
    assert pass_proc.returncode == 0, pass_proc.stdout + pass_proc.stderr


def test_throwaway_cli_interface_cycle_and_root_module_enforced(tmp_path: Path) -> None:
    """Private library symbols, cli->main cycles, and stray src root imports fail `tach check`."""
    # 1. CLI importing a non-exposed private symbol from pachinko_client fails interface check.
    iface_copy = _copy_package_shape(tmp_path / "iface")
    iface_cli = iface_copy / "src" / "pachinko_client" / "cli.py"
    iface_cli.write_text(
        f"from pachinko_client import _version\n{iface_cli.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    iface_proc = _run_tach(iface_copy, "check")
    iface_out = iface_proc.stdout + iface_proc.stderr
    assert iface_proc.returncode == TACH_FAILURE_EXIT, iface_out
    assert "pachinko_client._version" in iface_out

    # 2. cli.py importing __main__ violates declared dependencies.
    cycle_copy = _copy_package_shape(tmp_path / "cycle")
    cycle_cli = cycle_copy / "src" / "pachinko_client" / "cli.py"
    cycle_cli.write_text(
        f"import pachinko_client.__main__\n{cycle_cli.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    cycle_proc = _run_tach(cycle_copy, "check")
    assert cycle_proc.returncode == TACH_FAILURE_EXIT, cycle_proc.stdout + cycle_proc.stderr

    # 3. Stray file directly under src/ importing pachinko_client fails root_module = "forbid".
    root_copy = _copy_package_shape(tmp_path / "root")
    (root_copy / "src" / "stray.py").write_text("import pachinko_client\n", encoding="utf-8")
    root_proc = _run_tach(root_copy, "check")
    root_out = root_proc.stdout + root_proc.stderr
    assert root_proc.returncode == TACH_FAILURE_EXIT, root_out
    assert "<root>" in root_out


def test_cli_imports_exposed_symbols_explicitly_and_expose_enforces_them(
    tmp_path: Path,
) -> None:
    """CLI imports the exact exposed surface explicitly, and clearing `expose` fails tach."""
    mod = _load_check_boundaries()
    assert mod.check_cli_explicit_imports(REPO_ROOT) == []

    tree = ast.parse(CLI_SOURCE.read_text(encoding="utf-8"), filename=str(CLI_SOURCE))
    imported_whole_pkg = [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "pachinko_client" or alias.name.startswith("pachinko_client.")
    ]
    assert imported_whole_pkg == []

    submodule_from_imports = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module is not None
        and node.module.startswith("pachinko_client.")
    ]
    assert submodule_from_imports == []

    from_imports = [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "pachinko_client"
        for alias in node.names
    ]
    assert from_imports == EXPECTED_CLI_EXPORTS

    # Removing exposed symbols from `expose` in tach.toml must fail `tach check` on the real CLI.
    no_expose_copy = _copy_package_shape(tmp_path / "no-expose")
    cfg = (no_expose_copy / "tach.toml").read_text(encoding="utf-8")
    (no_expose_copy / "tach.toml").write_text(
        mod.replace_interface_expose(cfg, []),
        encoding="utf-8",
    )
    proc = _run_tach(no_expose_copy, "check")
    combined = proc.stdout + proc.stderr
    assert proc.returncode == TACH_FAILURE_EXIT, combined
    assert "pachinko_client.__version__" in combined
    assert "pachinko_client.PachinkoClient" in combined


@pytest.mark.parametrize(
    "bad_cli_source",
    [
        (
            "import pachinko_client\n"
            'def show() -> str:\n    return str(pachinko_client._version("pachinko-client"))\n'
        ),
        (
            "import pachinko_client as pc\n"
            'def show() -> str:\n    return str(pc._version("pachinko-client"))\n'
        ),
        "from pachinko_client import *\n",
    ],
)
def test_throwaway_cli_qualified_private_access_fails_boundaries_check(
    tmp_path: Path,
    bad_cli_source: str,
) -> None:
    """Whole-package imports allowing qualified private attribute access in cli.py fail."""
    mod = _load_check_boundaries()
    copy_dir = _copy_package_shape(tmp_path / "qualified-private")
    cli_path = copy_dir / "src" / "pachinko_client" / "cli.py"
    original_cli = cli_path.read_text(encoding="utf-8")

    cli_path.write_text(f"{bad_cli_source}\n{original_cli}", encoding="utf-8")
    errors = mod.check_cli_explicit_imports(copy_dir)
    assert errors, f"expected whole-package/wildcard import failure for:\n{bad_cli_source}"

    proc = subprocess.run(
        [sys.executable, str(CHECK_BOUNDARIES_SCRIPT), "--repo-root", str(copy_dir)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == TACH_FAILURE_EXIT
    assert "cli.py" in proc.stderr
    assert "bypasses tach [[interfaces]]" in proc.stderr

    cli_path.write_text(original_cli, encoding="utf-8")
    assert mod.check_cli_explicit_imports(copy_dir) == []


@pytest.mark.parametrize(
    ("rel_path", "content"),
    [
        ("src/undeclared_const.py", "CONSTANT = 42\n"),
        ("src/undeclared_stdlib.py", "import os\n\nNAME = os.name\n"),
        ("src/undeclared_pkg/__init__.py", "VALUE = 'x'\n"),
        ("src/__init__.py", "ROOT_CONST = 1\n"),
    ],
)
def test_throwaway_undeclared_source_file_without_bad_imports_fails_membership(
    tmp_path: Path,
    rel_path: str,
    content: str,
) -> None:
    """An undeclared file under src/ containing only constants or stdlib imports must fail."""
    mod = _load_check_boundaries()
    copy_dir = _copy_package_shape(tmp_path / "membership")
    assert mod.check_source_membership(REPO_ROOT) == []
    assert mod.check_source_membership(copy_dir) == []

    stray = copy_dir / rel_path
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text(content, encoding="utf-8")

    errors = mod.check_source_membership(copy_dir)
    assert errors, f"undeclared file {rel_path} passed membership check"
    assert rel_path in errors[0]

    proc = subprocess.run(
        [sys.executable, str(CHECK_BOUNDARIES_SCRIPT), "--repo-root", str(copy_dir)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == TACH_FAILURE_EXIT
    assert rel_path in proc.stderr

    stray.unlink()
    assert mod.check_source_membership(copy_dir) == []


@pytest.mark.parametrize(
    ("pkg_name", "snippet"),
    [
        ("requests", "import requests\n"),
        ("pytest", "import pytest\n"),
        ("trio", "import trio\n"),
        ("tach", "import tach\n"),
        ("click", "import click\n"),
        ("rich", "import rich\n"),
        (
            "requests",
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import requests\n",
        ),
    ],
)
def test_throwaway_undeclared_third_party_import_fails_tach_check_external(
    tmp_path: Path,
    pkg_name: str,
    snippet: str,
) -> None:
    """Undeclared, dev-only, or transitive third-party imports fail `tach check-external`."""
    copy_dir = _copy_package_shape(tmp_path / f"ext-{pkg_name}")
    init_file = copy_dir / "src" / "pachinko_client" / "__init__.py"
    original = init_file.read_text(encoding="utf-8")
    init_file.write_text(f"{snippet}{original}", encoding="utf-8")

    fail_proc = _run_tach(copy_dir, "check-external")
    combined = fail_proc.stdout + fail_proc.stderr
    assert fail_proc.returncode == TACH_FAILURE_EXIT, combined
    assert pkg_name in combined

    init_file.write_text(original, encoding="utf-8")
    pass_proc = _run_tach(copy_dir, "check-external")
    assert pass_proc.returncode == 0, pass_proc.stdout + pass_proc.stderr


def test_throwaway_unused_declared_runtime_dep_fails_tach_check_external(tmp_path: Path) -> None:
    """Declared runtime dependencies pass when all used and fail when an unused dep is added."""
    copy_dir = _copy_package_shape(tmp_path / "unused-dep")
    assert _run_tach(copy_dir, "check-external").returncode == 0

    pyproject_path = copy_dir / "pyproject.toml"
    original = pyproject_path.read_text(encoding="utf-8")
    mutated = original.replace("dependencies = [", 'dependencies = [\n  "urllib3>=2.0",', 1)
    assert mutated != original
    pyproject_path.write_text(mutated, encoding="utf-8")

    fail_proc = _run_tach(copy_dir, "check-external")
    combined = fail_proc.stdout + fail_proc.stderr
    assert fail_proc.returncode == TACH_FAILURE_EXIT, combined
    assert "urllib3" in combined

    pyproject_path.write_text(original, encoding="utf-8")
    pass_proc = _run_tach(copy_dir, "check-external")
    assert pass_proc.returncode == 0, pass_proc.stdout + pass_proc.stderr


def test_throwaway_tach_ignore_directives_require_reason_and_forbid_unused(
    tmp_path: Path,
) -> None:
    """Missing-reason and unused `tach-ignore` directives fail; reasoned suppression passes."""
    # 1. Missing reason on internal boundary fails `tach check`.
    no_reason_copy = _copy_package_shape(tmp_path / "no-reason")
    no_reason_init = no_reason_copy / "src" / "pachinko_client" / "__init__.py"
    no_reason_init.write_text(
        f"# tach-ignore\nimport pachinko_client.cli\n{no_reason_init.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    no_reason_proc = _run_tach(no_reason_copy, "check")
    no_reason_out = no_reason_proc.stdout + no_reason_proc.stderr
    assert no_reason_proc.returncode == TACH_FAILURE_EXIT, no_reason_out
    assert "missing a reason" in no_reason_out.lower()

    # 2. Missing reason on external dependency fails `tach check-external`.
    ext_no_reason_copy = _copy_package_shape(tmp_path / "ext-no-reason")
    ext_init = ext_no_reason_copy / "src" / "pachinko_client" / "__init__.py"
    ext_init.write_text(
        f"# tach-ignore\nimport requests\n{ext_init.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    ext_no_reason_proc = _run_tach(ext_no_reason_copy, "check-external")
    ext_no_reason_out = ext_no_reason_proc.stdout + ext_no_reason_proc.stderr
    assert ext_no_reason_proc.returncode == TACH_FAILURE_EXIT, ext_no_reason_out
    assert "missing a reason" in ext_no_reason_out.lower()

    # 3. Unused tach-ignore with a reason fails `tach check`.
    unused_copy = _copy_package_shape(tmp_path / "unused")
    (unused_copy / "src" / "pachinko_client" / "_probe_unused_ignore.py").write_text(
        "# tach-ignore(stale suppression)\nVALUE = 1\n",
        encoding="utf-8",
    )
    unused_proc = _run_tach(unused_copy, "check")
    unused_out = unused_proc.stdout + unused_proc.stderr
    assert unused_proc.returncode == TACH_FAILURE_EXIT, unused_out
    assert "unused" in unused_out.lower()

    # 4. Reasoned tach-ignore on a suppressed line passes `tach check`.
    valid_copy = _copy_package_shape(tmp_path / "valid-ignore")
    valid_init = valid_copy / "src" / "pachinko_client" / "__init__.py"
    valid_init.write_text(
        "# tach-ignore(explicit test exception)\n"
        f"import pachinko_client.cli\n{valid_init.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    valid_proc = _run_tach(valid_copy, "check")
    assert valid_proc.returncode == 0, valid_proc.stdout + valid_proc.stderr


@pytest.mark.parametrize(
    ("label", "target_fragment", "replacement_fragment", "expose_override"),
    [
        (
            "exclude-src",
            'exclude = ["**/__pycache__"',
            'exclude = ["src/", "**/__pycache__"',
            None,
        ),
        (
            "depends-on-cli",
            "depends_on = []",
            'depends_on = ["pachinko_client.cli"]',
            None,
        ),
        (
            "ignore-type-checking",
            "ignore_type_checking_imports = false",
            "ignore_type_checking_imports = true",
            None,
        ),
        ("expose-private", None, None, [*EXPECTED_CLI_EXPORTS, "_version"]),
        ("expose-empty", None, None, []),
        ("root-module-ignore", 'root_module = "forbid"', 'root_module = "ignore"', None),
        (
            "unused-ignore-warn",
            'unused_ignore_directives = "error"',
            'unused_ignore_directives = "warn"',
            None,
        ),
        (
            "require-reason-warn",
            'require_ignore_directive_reasons = "error"',
            'require_ignore_directive_reasons = "warn"',
            None,
        ),
        (
            "unused-external-off",
            'unused_external_dependencies = "error"',
            'unused_external_dependencies = "off"',
            None,
        ),
        (
            "unused-external-warn",
            'unused_external_dependencies = "error"',
            'unused_external_dependencies = "warn"',
            None,
        ),
    ],
)
def test_positive_controls_fail_when_tach_config_is_weakened(
    tmp_path: Path,
    label: str,
    target_fragment: str | None,
    replacement_fragment: str | None,
    expose_override: list[str] | None,
) -> None:
    """Weakening any boundary, interface, or external-dep rule fails positive controls."""
    mod = _load_check_boundaries()
    mini_repo = _copy_package_shape(tmp_path / f"mini-{label}")
    tach_bin = _tach_bin()

    assert mod.check_positive_controls(tach_bin, mini_repo) == []

    cfg_path = mini_repo / "tach.toml"
    original_cfg = cfg_path.read_text(encoding="utf-8")
    if expose_override is not None:
        weakened_cfg = mod.replace_interface_expose(original_cfg, expose_override)
    else:
        assert target_fragment is not None
        assert replacement_fragment is not None
        assert target_fragment in original_cfg
        weakened_cfg = original_cfg.replace(target_fragment, replacement_fragment)
    assert weakened_cfg != original_cfg
    cfg_path.write_text(weakened_cfg, encoding="utf-8")

    errors = mod.check_positive_controls(tach_bin, mini_repo)
    assert errors, f"weakening {label!r} went undetected"


def test_positive_controls_catch_multiline_empty_interface_expose(tmp_path: Path) -> None:
    """Multi-line empty `expose` array is caught by tomllib parsing in positive controls."""
    mod = _load_check_boundaries()
    mini_repo = _copy_package_shape(tmp_path / "mini-multiline-empty-expose")
    tach_bin = _tach_bin()

    cfg_path = mini_repo / "tach.toml"
    original_cfg = cfg_path.read_text(encoding="utf-8")
    emptied_one_line = mod.replace_interface_expose(original_cfg, [])
    multiline_empty = emptied_one_line.replace("expose = []", "expose = [\n]", 1)
    assert multiline_empty != emptied_one_line
    cfg_path.write_text(multiline_empty, encoding="utf-8")

    errors = mod.check_positive_controls(tach_bin, mini_repo)
    assert any("non-empty [[interfaces]] expose" in err for err in errors), errors


def test_replace_interface_expose_rejects_misplaced_interface_or_bracket_entry() -> None:
    """`replace_interface_expose` re-parses via tomllib and rejects wrong blocks or `]` entries."""
    mod = _load_check_boundaries()
    original_cfg = TACH_CONFIG.read_text(encoding="utf-8")

    # Another [[interfaces]] block placed first must not be silently mutated.
    other_first = original_cfg.replace(
        "[[interfaces]]",
        '[[interfaces]]\nfrom = ["other_pkg"]\nexpose = ["foo"]\n\n[[interfaces]]',
        1,
    )
    with pytest.raises(ValueError, match=r"tach\.toml"):
        mod.replace_interface_expose(other_first, [])

    # An entry containing `]` breaks the naive bracket slice and must fail re-parse.
    bracket_entry = mod.replace_interface_expose(original_cfg, ["__version__", "bad]name"])
    with pytest.raises(ValueError, match=r"tach\.toml"):
        mod.replace_interface_expose(bracket_entry, [])


def _extract_hook_block(config_text: str, hook_id: str) -> dict[str, str]:
    """Extract key-value fields from one hook entry in `.pre-commit-config.yaml`."""
    lines = config_text.splitlines()
    target = f"- id: {hook_id}"
    start_idx = next(
        (idx for idx, line in enumerate(lines) if line.strip() == target),
        None,
    )
    assert start_idx is not None, f"missing hook {hook_id!r} in .pre-commit-config.yaml"
    base_indent = len(lines[start_idx]) - len(lines[start_idx].lstrip())
    fields: dict[str, str] = {}
    for line in lines[start_idx + 1 :]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= base_indent:
            break
        key, sep, value = stripped.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    return fields


def test_prek_config_defines_boundaries_hook() -> None:
    """`.pre-commit-config.yaml` runs `just boundaries` with `pass_filenames: false`."""
    raw = PRE_COMMIT_CONFIG.read_text(encoding="utf-8")
    boundaries = _extract_hook_block(raw, "boundaries")
    assert boundaries["entry"] == "just boundaries"
    assert boundaries["language"] == "system"
    assert boundaries["pass_filenames"].casefold() == "false"

    pattern = re.compile(boundaries["files"])
    for should_match in (
        "src/pachinko_client/__init__.py",
        "tests/test_boundaries.py",
        "scripts/check_boundaries.py",
        "src/pachinko_client/mod.pyi",
        "tach.toml",
        "pyproject.toml",
    ):
        assert pattern.search(should_match), f"{should_match} did not match {pattern.pattern}"
    for should_skip in ("README.md", "notes.txt", "sub/tach.toml", "sub/pyproject.toml"):
        assert not pattern.search(should_skip), f"{should_skip} matched {pattern.pattern}"

    assert raw.index("id: gitleaks") < raw.index("id: boundaries")
    assert raw.index("id: detect-private-key") < raw.index("id: boundaries")


def test_prek_boundaries_hook_fires_on_commit_for_python_tach_and_pyproject(
    tmp_path: Path,
) -> None:
    """Real git commits trigger `boundaries` on Python, tach.toml, and pyproject.toml changes."""
    repo = _init_gate_repo(tmp_path / "gate-repo")
    commit_env = _clean_commit_env()

    # 1. Python file violating library -> CLI boundary blocks commit at `boundaries` hook.
    bad_py = repo / "src" / "pachinko_client" / "bad_boundary.py"
    bad_py.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Deliberate boundary violation for commit-hook test."""\n\n'
        "from pachinko_client import cli\n\n"
        "APP_REF = cli.app\n",
        encoding="utf-8",
    )
    run_git(repo, "add", str(bad_py.relative_to(repo)), extra_env=commit_env)
    py_fail = run_git(
        repo,
        "commit",
        "-m",
        "bad boundary import",
        check_ok=False,
        extra_env=commit_env,
    )
    py_out = py_fail.stdout + py_fail.stderr
    assert py_fail.returncode != 0
    assert "hook id: boundaries" in py_out, py_out

    bad_py.unlink()
    run_git(repo, "rm", "--quiet", str(bad_py.relative_to(repo)), extra_env=commit_env)

    # 1b. Undeclared root file containing only a constant is also blocked by `boundaries`.
    undeclared_py = repo / "src" / "undeclared_const.py"
    undeclared_py.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Undeclared source file with only a constant."""\n\n'
        "VALUE = 1\n",
        encoding="utf-8",
    )
    run_git(repo, "add", str(undeclared_py.relative_to(repo)), extra_env=commit_env)
    undeclared_fail = run_git(
        repo,
        "commit",
        "-m",
        "undeclared source file",
        check_ok=False,
        extra_env=commit_env,
    )
    undeclared_out = undeclared_fail.stdout + undeclared_fail.stderr
    assert undeclared_fail.returncode != 0
    assert "hook id: boundaries" in undeclared_out, undeclared_out

    undeclared_py.unlink()
    run_git(repo, "rm", "--quiet", str(undeclared_py.relative_to(repo)), extra_env=commit_env)

    clean_py = repo / "src" / "pachinko_client" / "clean_helper.py"
    clean_py.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Clean library helper module."""\n\n'
        "VALUE = 1\n",
        encoding="utf-8",
    )
    run_git(repo, "add", str(clean_py.relative_to(repo)), extra_env=commit_env)
    py_pass = run_git(repo, "commit", "-m", "clean python helper", extra_env=commit_env)
    assert py_pass.returncode == 0, py_pass.stdout + py_pass.stderr

    # 2. Weakening tach.toml triggers `boundaries` on commit and blocks until restored.
    tach_path = repo / "tach.toml"
    original_tach = tach_path.read_text(encoding="utf-8")
    tach_path.write_text(
        original_tach.replace(
            'unused_ignore_directives = "error"',
            'unused_ignore_directives = "warn"',
        ),
        encoding="utf-8",
    )
    run_git(repo, "add", "tach.toml", extra_env=commit_env)
    tach_fail = run_git(repo, "commit", "-m", "weaken tach", check_ok=False, extra_env=commit_env)
    tach_out = tach_fail.stdout + tach_fail.stderr
    assert tach_fail.returncode != 0
    assert "hook id: boundaries" in tach_out, tach_out

    tach_path.write_text(
        f"{original_tach}# verified boundary commit trigger\n",
        encoding="utf-8",
    )
    run_git(repo, "add", "tach.toml", extra_env=commit_env)
    tach_pass = run_git(repo, "commit", "-m", "valid tach comment", extra_env=commit_env)
    assert tach_pass.returncode == 0, tach_pass.stdout + tach_pass.stderr

    # 3. Dropping a declared runtime dependency in pyproject.toml triggers `boundaries` on commit.
    pyproject_path = repo / "pyproject.toml"
    original_pyproject = pyproject_path.read_text(encoding="utf-8")
    pyproject_path.write_text(
        "\n".join(
            line
            for line in original_pyproject.splitlines()
            if not line.strip().startswith('"typer')
        )
        + "\n",
        encoding="utf-8",
    )
    run_git(repo, "add", "pyproject.toml", extra_env=commit_env)
    pyproj_fail = run_git(
        repo,
        "commit",
        "-m",
        "drop typer dep",
        check_ok=False,
        extra_env=commit_env,
    )
    pyproj_out = pyproj_fail.stdout + pyproj_fail.stderr
    assert pyproj_fail.returncode != 0
    assert "hook id: boundaries" in pyproj_out, pyproj_out

    pyproject_path.write_text(
        f"{original_pyproject}# verified pyproject boundary commit trigger\n",
        encoding="utf-8",
    )
    run_git(repo, "add", "pyproject.toml", extra_env=commit_env)
    pyproj_pass = run_git(repo, "commit", "-m", "restore typer dep", extra_env=commit_env)
    assert pyproj_pass.returncode == 0, pyproj_pass.stdout + pyproj_pass.stderr
