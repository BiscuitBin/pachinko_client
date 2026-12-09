# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Verify tach boundary positive controls on isolated throwaway copies."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_FAILURE_EXIT = 1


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
    (copy_dir / "src" / "pachinko_client" / "__init__.py").write_text(
        "import pachinko_client.cli\n__version__ = '0.0.0'\n",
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
    """Verify `cli` importing a non-exposed private symbol fails `tach check`."""
    copy_dir = _prepare_throwaway(repo_root, base_tmp / "interface-check")
    (copy_dir / "src" / "pachinko_client" / "cli.py").write_text(
        "from pachinko_client import _version\n",
        encoding="utf-8",
    )
    rc, output = _run_tach(tach_bin, copy_dir, "check")
    if rc != EXPECTED_FAILURE_EXIT or "pachinko_client._version" not in output:
        msg = (
            "boundaries: positive control (interface exposure) did not fail as expected "
            f"(exit={rc}):\n{output.strip()}"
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


def _control_undeclared_external(tach_bin: str, repo_root: Path, base_tmp: Path) -> list[str]:
    """Verify an undeclared third-party import fails `tach check-external`."""
    copy_dir = _prepare_throwaway(repo_root, base_tmp / "undeclared-external")
    (copy_dir / "src" / "pachinko_client" / "__init__.py").write_text(
        "import requests\n__version__ = '0.0.0'\n",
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


def _control_ignore_directives(tach_bin: str, repo_root: Path, base_tmp: Path) -> list[str]:
    """Verify missing-reason and unused `tach-ignore` directives fail `tach check`."""
    errors: list[str] = []

    no_reason_dir = _prepare_throwaway(repo_root, base_tmp / "ignore-no-reason")
    (no_reason_dir / "src" / "pachinko_client" / "__init__.py").write_text(
        "# tach-ignore\nimport pachinko_client.cli\n__version__ = '0.0.0'\n",
        encoding="utf-8",
    )
    rc_missing, out_missing = _run_tach(tach_bin, no_reason_dir, "check")
    if rc_missing != EXPECTED_FAILURE_EXIT or "missing a reason" not in out_missing.lower():
        errors.append(
            "boundaries: positive control (tach-ignore without reason) did not fail as expected "
            f"(exit={rc_missing}):\n{out_missing.strip()}"
        )

    unused_dir = _prepare_throwaway(repo_root, base_tmp / "ignore-unused")
    (unused_dir / "src" / "pachinko_client" / "__init__.py").write_text(
        "# tach-ignore(stale suppression)\n__version__ = '0.0.0'\n",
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
            *_control_root_module_forbid(tach_bin, repo_root, base_tmp),
            *_control_undeclared_external(tach_bin, repo_root, base_tmp),
            *_control_ignore_directives(tach_bin, repo_root, base_tmp),
        ]


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify tach boundary positive controls on throwaway copies.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run tach positive controls and exit non-zero on any failure."""
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    repo_root: Path = args.repo_root.resolve()
    try:
        tach_bin = _require_tach()
    except RuntimeError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2

    errors = check_positive_controls(tach_bin, repo_root)
    if errors:
        for line in errors:
            sys.stderr.write(f"{line}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
