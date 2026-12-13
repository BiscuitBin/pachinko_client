# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Verify tach source membership, CLI explicit imports, and boundary positive controls."""

import argparse
import ast
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_FAILURE_EXIT = 1
PYTHON_SUFFIXES: frozenset[str] = frozenset({".py", ".pyi"})
_INTERFACE_EXPOSE_RE = re.compile(r"(?ms)(^\[\[interfaces\]\]\n.*?^expose\s*=\s*)\[.*?\]")


def _extract_client_expose_and_rest(
    cfg_text: str,
) -> tuple[list[str], dict[str, object]]:
    """Parse `tach.toml` via `tomllib`, returning `(client_expose, rest_of_config)`."""
    try:
        parsed = tomllib.loads(cfg_text)
    except tomllib.TOMLDecodeError as exc:
        msg = f"boundaries: invalid TOML in tach.toml: {exc}"
        raise ValueError(msg) from exc
    raw_interfaces = parsed.get("interfaces")
    if not isinstance(raw_interfaces, list) or not raw_interfaces:
        msg = "boundaries: could not locate [[interfaces]] section in tach.toml"
        raise ValueError(msg)
    found_expose: list[str] | None = None
    stripped_interfaces: list[object] = []
    for entry in raw_interfaces:
        if not isinstance(entry, dict):
            stripped_interfaces.append(entry)
            continue
        from_modules = entry.get("from")
        if (
            found_expose is None
            and isinstance(from_modules, list)
            and "pachinko_client" in from_modules
        ):
            expose = entry.get("expose")
            if not isinstance(expose, list) or not all(isinstance(item, str) for item in expose):
                msg = "boundaries: [[interfaces]] expose must be a list of strings in tach.toml"
                raise ValueError(msg)
            found_expose = list(expose)
            stripped_entry = {k: v for k, v in entry.items() if k != "expose"}
            stripped_interfaces.append(stripped_entry)
        else:
            stripped_interfaces.append(entry)
    if found_expose is None:
        msg = "boundaries: could not locate [[interfaces]] entry for pachinko_client in tach.toml"
        raise ValueError(msg)
    rest = dict(parsed)
    rest["interfaces"] = stripped_interfaces
    return found_expose, rest


def replace_interface_expose(
    cfg_text: str,
    new_expose: list[str],
    *,
    require_version: bool = False,
) -> str:
    """Parse `tach.toml` `[[interfaces]]`, rewrite `expose`, and verify via `tomllib`."""
    current_expose, before_rest = _extract_client_expose_and_rest(cfg_text)
    if require_version and (not current_expose or "__version__" not in current_expose):
        msg = (
            "boundaries: positive control expected non-empty [[interfaces]] expose list "
            "containing '__version__'"
        )
        raise ValueError(msg)
    if not new_expose:
        rendered = "[]"
    else:
        items = "\n".join(f'  "{name}",' for name in new_expose)
        rendered = f"[\n{items}\n]"
    updated, count = _INTERFACE_EXPOSE_RE.subn(rf"\g<1>{rendered}", cfg_text, count=1)
    if count != 1:
        msg = "boundaries: could not locate [[interfaces]] expose array in tach.toml"
        raise ValueError(msg)
    after_expose, after_rest = _extract_client_expose_and_rest(updated)
    if after_expose != new_expose or after_rest != before_rest:
        msg = "boundaries: rewriting [[interfaces]] expose altered unexpected tach.toml content"
        raise ValueError(msg)
    return updated


def _require_tach() -> str:
    """Resolve the tach executable living beside the active Python interpreter."""
    resolved = shutil.which("tach", path=str(Path(sys.executable).parent))
    if resolved is None:
        resolved = shutil.which("tach")
    if resolved is None:
        msg = "boundaries: tach executable not found"
        raise RuntimeError(msg)
    return resolved


def _run_tach(tach_bin: str, workdir: Path, *args: str) -> tuple[int, str]:
    """Invoke tach in `workdir` and return `(returncode, combined_output)`."""
    proc = subprocess.run(
        [tach_bin, *args],
        cwd=workdir,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout + proc.stderr


def _load_tach_config(repo_root: Path) -> dict[str, object]:
    """Load `tach.toml` from `repo_root`."""
    return tomllib.loads((repo_root / "tach.toml").read_text(encoding="utf-8"))


def _declared_modules(cfg: dict[str, object]) -> list[dict[str, object]]:
    """Extract typed module dictionaries from `tach.toml`."""
    raw = cfg.get("modules", [])
    if not isinstance(raw, list):
        return []
    return [entry for entry in raw if isinstance(entry, dict)]


def _source_root_paths(cfg: dict[str, object], repo_root: Path) -> list[Path]:
    """Return configured source-root paths resolved under `repo_root`."""
    raw = cfg.get("source_roots", [])
    if not isinstance(raw, list):
        return []
    return [repo_root / entry for entry in raw if isinstance(entry, str)]


def _module_dotted_name(path: Path, source_root: Path) -> str:
    """Map a Python source file under `source_root` to its dotted module path."""
    rel = path.relative_to(source_root)
    parts = list(rel.parts)
    if path.name in {"__init__.py", "__init__.pyi"}:
        return ".".join(parts[:-1])
    parts[-1] = path.stem
    return ".".join(parts)


def _declared_package_names(declared_paths: set[str], roots: list[Path]) -> set[str]:
    """Identify declared modules backed by an `__init__` package directory."""
    packages: set[str] = set()
    for mod_path in declared_paths:
        rel_pkg = Path(*mod_path.split("."))
        for root in roots:
            if (root / rel_pkg / "__init__.py").is_file() or (
                root / rel_pkg / "__init__.pyi"
            ).is_file():
                packages.add(mod_path)
                break
    return packages


def _root_membership_errors(
    root: Path,
    repo_root: Path,
    declared_paths: set[str],
    declared_packages: set[str],
) -> list[str]:
    """Check that every Python source file under `root` belongs to a declared module."""
    if not root.is_dir():
        return [f"boundaries: missing source root directory {root}"]
    errors: list[str] = []
    for file_path in sorted(root.rglob("*")):
        if not file_path.is_file() or file_path.suffix not in PYTHON_SUFFIXES:
            continue
        if "__pycache__" in file_path.parts:
            continue
        mod_name = _module_dotted_name(file_path, root)
        belongs = bool(mod_name) and (
            mod_name in declared_paths
            or any(mod_name.startswith(f"{pkg}.") for pkg in declared_packages)
        )
        if not belongs:
            rel_posix = file_path.relative_to(repo_root).as_posix()
            display_mod = mod_name or "<root>"
            errors.append(
                f"boundaries: undeclared source file {rel_posix} "
                f"(module {display_mod!r} does not belong to any declared module in tach.toml)"
            )
    return errors


def check_source_membership(repo_root: Path) -> list[str]:
    """Ensure `root_module = 'forbid'` and every `.py`/`.pyi` under `src` has a declared module."""
    cfg_path = repo_root / "tach.toml"
    if not cfg_path.is_file():
        return [f"boundaries: missing required file {cfg_path}"]

    cfg = _load_tach_config(repo_root)
    if cfg.get("root_module") != "forbid":
        msg = (
            "boundaries: tach.toml must set root_module = 'forbid', "
            f"got {cfg.get('root_module')!r}"
        )
        return [msg]

    roots = _source_root_paths(cfg, repo_root)
    if not roots:
        return ["boundaries: tach.toml must declare at least one source root"]

    modules = _declared_modules(cfg)
    declared_paths = {
        path for entry in modules if isinstance((path := entry.get("path")), str) and path
    }
    declared_packages = _declared_package_names(declared_paths, roots)
    return [
        err
        for root in roots
        for err in _root_membership_errors(root, repo_root, declared_paths, declared_packages)
    ]


def _cli_source_files(cfg: dict[str, object], repo_root: Path) -> tuple[list[Path], set[str]]:
    """Return existing Python files for `layer = 'cli'` modules and their dotted names."""
    roots = _source_root_paths(cfg, repo_root)
    modules = _declared_modules(cfg)
    cli_paths = {
        path
        for entry in modules
        if entry.get("layer") == "cli" and isinstance((path := entry.get("path")), str)
    }

    files: list[Path] = []
    for mod_path in sorted(cli_paths):
        rel_parts = Path(*mod_path.split("."))
        for root in roots:
            candidates = (
                root / f"{rel_parts}.py",
                root / f"{rel_parts}.pyi",
                root / rel_parts / "__init__.py",
                root / rel_parts / "__init__.pyi",
            )
            files.extend(candidate for candidate in candidates if candidate.is_file())
    return sorted(set(files)), cli_paths


def check_cli_explicit_imports(repo_root: Path) -> list[str]:
    """Reject whole-package or wildcard imports of `pachinko_client` in CLI-layer modules."""
    cfg_path = repo_root / "tach.toml"
    if not cfg_path.is_file():
        return [f"boundaries: missing required file {cfg_path}"]

    cfg = _load_tach_config(repo_root)
    cli_files, cli_module_paths = _cli_source_files(cfg, repo_root)
    errors: list[str] = []

    for file_path in cli_files:
        rel_posix = file_path.relative_to(repo_root).as_posix()
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    is_client_module = alias.name == "pachinko_client" or (
                        alias.name.startswith("pachinko_client.")
                        and alias.name not in cli_module_paths
                    )
                    if is_client_module:
                        errors.append(
                            f"boundaries: {rel_posix}:{node.lineno}: whole-module import "
                            f"'{alias.name}' in CLI layer bypasses tach [[interfaces]]; "
                            f"use explicit 'from {alias.name} import ...'"
                        )
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                is_client_module = module == "pachinko_client" or (
                    module.startswith("pachinko_client.") and module not in cli_module_paths
                )
                if is_client_module and any(alias.name == "*" for alias in node.names):
                    errors.append(
                        f"boundaries: {rel_posix}:{node.lineno}: wildcard import from "
                        f"'{module}' in CLI layer bypasses tach [[interfaces]]"
                    )
    return errors


def _prepare_throwaway(repo_root: Path, dest: Path) -> Path:
    """Copy `tach.toml`, `pyproject.toml`, and `src/` into a clean throwaway directory."""
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(repo_root / "tach.toml", dest / "tach.toml")
    shutil.copy2(repo_root / "pyproject.toml", dest / "pyproject.toml")
    shutil.copytree(
        repo_root / "src",
        dest / "src",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    return dest


def _check_required_files(repo_root: Path) -> list[str]:
    """Ensure required tach inputs exist at the repository root."""
    required = (
        repo_root / "tach.toml",
        repo_root / "pyproject.toml",
        repo_root / "src" / "pachinko_client" / "__init__.py",
        repo_root / "src" / "pachinko_client" / "__main__.py",
        repo_root / "src" / "pachinko_client" / "cli.py",
    )
    return [f"boundaries: missing required file {path}" for path in required if not path.is_file()]


def _control_library_imports_cli(tach_bin: str, repo_root: Path, base_tmp: Path) -> list[str]:
    """Verify a library module importing the CLI fails `tach check` with a layer error."""
    copy_dir = _prepare_throwaway(repo_root, base_tmp / "lib-imports-cli")
    init_path = copy_dir / "src" / "pachinko_client" / "__init__.py"
    init_path.write_text(
        f"import pachinko_client.cli\n{init_path.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    rc, output = _run_tach(tach_bin, copy_dir, "check")
    if (
        rc != EXPECTED_FAILURE_EXIT
        or "pachinko_client.cli" not in output
        or "client" not in output
    ):
        msg = (
            "boundaries: positive control (library -> cli) did not fail as expected "
            f"(exit={rc}):\n{output.strip()}"
        )
        return [msg]
    return []


def _control_type_checking_import(tach_bin: str, repo_root: Path, base_tmp: Path) -> list[str]:
    """Verify TYPE_CHECKING-guarded library -> CLI imports still fail `tach check`."""
    copy_dir = _prepare_throwaway(repo_root, base_tmp / "type-checking-cli")
    (copy_dir / "src" / "pachinko_client" / "_probe_tc.py").write_text(
        "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    import pachinko_client.cli\n",
        encoding="utf-8",
    )
    rc, output = _run_tach(tach_bin, copy_dir, "check")
    if rc != EXPECTED_FAILURE_EXIT or "pachinko_client.cli" not in output:
        msg = (
            "boundaries: positive control (TYPE_CHECKING library -> cli) did not fail as expected "
            f"(exit={rc}):\n{output.strip()}"
        )
        return [msg]
    return []


def _control_interface_enforcement(tach_bin: str, repo_root: Path, base_tmp: Path) -> list[str]:
    """Verify private library symbol access and unexposed CLI imports fail `tach check`."""
    errors: list[str] = []

    priv_copy = _prepare_throwaway(repo_root, base_tmp / "interface-private")
    priv_cli = priv_copy / "src" / "pachinko_client" / "cli.py"
    priv_cli.write_text(
        f"from pachinko_client import _version\n{priv_cli.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    rc_priv, out_priv = _run_tach(tach_bin, priv_copy, "check")
    if rc_priv != EXPECTED_FAILURE_EXIT or "pachinko_client._version" not in out_priv:
        errors.append(
            "boundaries: positive control (private symbol import) did not fail as expected "
            f"(exit={rc_priv}):\n{out_priv.strip()}"
        )

    expose_copy = _prepare_throwaway(repo_root, base_tmp / "interface-expose-required")
    cfg_text = (expose_copy / "tach.toml").read_text(encoding="utf-8")
    try:
        emptied_cfg = replace_interface_expose(cfg_text, [], require_version=True)
    except ValueError as exc:
        errors.append(str(exc))
    else:
        (expose_copy / "tach.toml").write_text(emptied_cfg, encoding="utf-8")
        rc_exp, out_exp = _run_tach(tach_bin, expose_copy, "check")
        if rc_exp != EXPECTED_FAILURE_EXIT or "pachinko_client.__version__" not in out_exp:
            errors.append(
                "boundaries: positive control (unexposed __version__ in CLI) did not fail "
                f"(exit={rc_exp}):\n{out_exp.strip()}"
            )

    return errors


def _control_cli_qualified_private_access(repo_root: Path, base_tmp: Path) -> list[str]:
    """Verify qualified private access via `import pachinko_client` in CLI fails."""
    copy_dir = _prepare_throwaway(repo_root, base_tmp / "cli-qualified-private")
    cli_path = copy_dir / "src" / "pachinko_client" / "cli.py"
    cli_path.write_text(
        "import pachinko_client\n\n"
        'def probe() -> str:\n    return str(pachinko_client._version("pachinko-client"))\n\n'
        f"{cli_path.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    found = check_cli_explicit_imports(copy_dir)
    if not found:
        msg = (
            "boundaries: positive control (CLI qualified private access via whole-package "
            "import) did not fail as expected"
        )
        return [msg]
    return []


def _control_root_module_forbid(tach_bin: str, repo_root: Path, base_tmp: Path) -> list[str]:
    """Verify an undeclared root file importing `pachinko_client` fails `tach check`."""
    copy_dir = _prepare_throwaway(repo_root, base_tmp / "root-module-forbid")
    (copy_dir / "src" / "stray.py").write_text("import pachinko_client\n", encoding="utf-8")
    rc, output = _run_tach(tach_bin, copy_dir, "check")
    if rc != EXPECTED_FAILURE_EXIT or "<root>" not in output:
        msg = (
            "boundaries: positive control (root_module forbid) did not fail as expected "
            f"(exit={rc}):\n{output.strip()}"
        )
        return [msg]
    return []


def _control_undeclared_source_file(repo_root: Path, base_tmp: Path) -> list[str]:
    """Verify an undeclared file containing only a constant/stdlib import fails membership."""
    copy_dir = _prepare_throwaway(repo_root, base_tmp / "undeclared-source-file")
    (copy_dir / "src" / "undeclared_const.py").write_text(
        "import os\n\nVALUE = os.name\n",
        encoding="utf-8",
    )
    found = check_source_membership(copy_dir)
    if not found or not any("src/undeclared_const.py" in item for item in found):
        msg = (
            "boundaries: positive control (undeclared constant/stdlib source file) did not fail "
            "as expected"
        )
        return [msg]
    return []


def _control_undeclared_external(tach_bin: str, repo_root: Path, base_tmp: Path) -> list[str]:
    """Verify an undeclared third-party import fails `tach check-external`."""
    copy_dir = _prepare_throwaway(repo_root, base_tmp / "undeclared-external")
    init_path = copy_dir / "src" / "pachinko_client" / "__init__.py"
    init_path.write_text(
        f"import requests\n{init_path.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    rc, output = _run_tach(tach_bin, copy_dir, "check-external")
    if rc != EXPECTED_FAILURE_EXIT or "requests" not in output:
        msg = (
            "boundaries: positive control (undeclared external import) did not fail as expected "
            f"(exit={rc}):\n{output.strip()}"
        )
        return [msg]
    return []


def _control_unused_external(tach_bin: str, repo_root: Path, base_tmp: Path) -> list[str]:
    """Verify an unused declared runtime dependency fails `tach check-external`."""
    copy_dir = _prepare_throwaway(repo_root, base_tmp / "unused-external")
    pyproject_path = copy_dir / "pyproject.toml"
    original = pyproject_path.read_text(encoding="utf-8")
    mutated = original.replace("dependencies = [", 'dependencies = [\n  "urllib3>=2.0",', 1)
    if mutated == original:
        return [
            "boundaries: positive control could not locate dependencies list in pyproject.toml"
        ]
    pyproject_path.write_text(mutated, encoding="utf-8")
    rc, output = _run_tach(tach_bin, copy_dir, "check-external")
    if rc != EXPECTED_FAILURE_EXIT or "urllib3" not in output:
        msg = (
            "boundaries: positive control (unused declared external dependency) did not fail as "
            f"expected (exit={rc}):\n{output.strip()}"
        )
        return [msg]
    return []


def _control_ignore_directives(tach_bin: str, repo_root: Path, base_tmp: Path) -> list[str]:
    """Verify missing-reason and unused `tach-ignore` directives fail `tach check`."""
    errors: list[str] = []

    no_reason_dir = _prepare_throwaway(repo_root, base_tmp / "ignore-no-reason")
    no_reason_init = no_reason_dir / "src" / "pachinko_client" / "__init__.py"
    no_reason_init.write_text(
        f"# tach-ignore\nimport pachinko_client.cli\n{no_reason_init.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    rc_missing, out_missing = _run_tach(tach_bin, no_reason_dir, "check")
    if rc_missing != EXPECTED_FAILURE_EXIT or "missing a reason" not in out_missing.lower():
        errors.append(
            "boundaries: positive control (tach-ignore without reason) did not fail as expected "
            f"(exit={rc_missing}):\n{out_missing.strip()}"
        )

    unused_dir = _prepare_throwaway(repo_root, base_tmp / "ignore-unused")
    (unused_dir / "src" / "pachinko_client" / "_probe_unused_ignore.py").write_text(
        "# tach-ignore(stale suppression)\nVALUE = 1\n",
        encoding="utf-8",
    )
    rc_unused, out_unused = _run_tach(tach_bin, unused_dir, "check")
    if rc_unused != EXPECTED_FAILURE_EXIT or "unused" not in out_unused.lower():
        errors.append(
            "boundaries: positive control (unused tach-ignore) did not fail as expected "
            f"(exit={rc_unused}):\n{out_unused.strip()}"
        )

    return errors


def check_positive_controls(tach_bin: str, repo_root: Path) -> list[str]:
    """Run all tach positive controls on throwaway copies without touching real `src`."""
    missing = _check_required_files(repo_root)
    if missing:
        return missing

    with tempfile.TemporaryDirectory(prefix="pachinko-tach-controls-") as tmp_str:
        base_tmp = Path(tmp_str)
        return [
            *_control_library_imports_cli(tach_bin, repo_root, base_tmp),
            *_control_type_checking_import(tach_bin, repo_root, base_tmp),
            *_control_interface_enforcement(tach_bin, repo_root, base_tmp),
            *_control_cli_qualified_private_access(repo_root, base_tmp),
            *_control_root_module_forbid(tach_bin, repo_root, base_tmp),
            *_control_undeclared_source_file(repo_root, base_tmp),
            *_control_undeclared_external(tach_bin, repo_root, base_tmp),
            *_control_unused_external(tach_bin, repo_root, base_tmp),
            *_control_ignore_directives(tach_bin, repo_root, base_tmp),
        ]


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify tach source membership, CLI imports, and positive controls.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run boundary checks and positive controls, exiting non-zero on any failure."""
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    repo_root: Path = args.repo_root.resolve()
    try:
        tach_bin = _require_tach()
    except RuntimeError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2

    errors = [
        *check_source_membership(repo_root),
        *check_cli_explicit_imports(repo_root),
        *check_positive_controls(tach_bin, repo_root),
    ]
    if errors:
        for line in errors:
            sys.stderr.write(f"{line}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
