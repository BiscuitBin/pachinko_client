# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for coverage configuration, exclusions, floor enforcement, and subprocess tracking."""

import ast
import configparser
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from git_helpers import run_git

REPO_ROOT = Path(__file__).resolve().parent.parent
COVERAGERC = REPO_ROOT / ".coveragerc"
CLI_SOURCE = REPO_ROOT / "src" / "pachinko_client" / "cli.py"
EXPECTED_FLOOR = 95
EXPECTED_EXCLUDE_COUNT = 4
COVERAGE_FLOOR_EXIT_CODE = 2


def _uv_bin() -> str:
    uv = shutil.which("uv")
    assert uv is not None, "uv executable not found on PATH"
    return uv


def _just_bin() -> str:
    search_path = os.pathsep.join(
        part for part in (os.environ.get("PATH", ""), str(Path.home() / ".local" / "bin")) if part
    )
    resolved = shutil.which("just", path=search_path)
    assert resolved is not None, "just executable not found on PATH or in ~/.local/bin"
    return resolved


def _base_python() -> str:
    resolved = Path(sys.executable).resolve()
    prefix = Path(sys.prefix).resolve()
    if not resolved.is_relative_to(prefix):
        return str(resolved)
    candidate = (
        Path(sys.base_prefix) / "bin" / f"python{sys.version_info.major}.{sys.version_info.minor}"
    )
    if candidate.is_file():
        return str(candidate)
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def _clean_coverage_env(
    coverage_file: Path,
    *,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build an isolated subprocess environment pointing coverage at a temp file."""
    env = os.environ.copy()
    for key in (
        "COVERAGE_FILE",
        "COVERAGE_RCFILE",
        "COVERAGE_PROCESS_START",
        "COVERAGE_PROCESS_CONFIG",
        "VIRTUAL_ENV",
        "UV_PROJECT_ENVIRONMENT",
    ):
        env.pop(key, None)
    env["COVERAGE_FILE"] = str(coverage_file)
    if extra:
        env.update(extra)
    return env


def _snapshot_coverage_files(directory: Path) -> dict[str, tuple[int, bytes]]:
    """Capture mtime_ns and content of any `.coverage` or `.coverage.*` files in `directory`."""
    return {
        path.name: (path.stat().st_mtime_ns, path.read_bytes())
        for path in sorted(directory.iterdir())
        if path.name == ".coverage" or path.name.startswith(".coverage.")
    }


def _function_body_lines(source_path: Path, function_name: str) -> set[int]:
    """Return executable statement line numbers inside the named top-level function."""
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == function_name:
            return {
                child.lineno
                for child in ast.walk(node)
                if isinstance(child, (ast.If, ast.Expr, ast.Raise, ast.Return))
                and not (
                    isinstance(child, ast.Expr)
                    and isinstance(child.value, ast.Constant)
                    and isinstance(child.value.value, str)
                )
            }
    msg = f"function {function_name!r} not found in {source_path}"
    raise AssertionError(msg)


def _run_synthetic_coverage(
    tmp_path: Path,
    pkg_name: str,
    module_code: str,
    driver_code: str,
) -> subprocess.CompletedProcess[str]:
    """Run coverage under the repo `.coveragerc` against a temporary package and return report."""
    pkg_dir = tmp_path / pkg_name
    pkg_dir.mkdir(exist_ok=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "mod.py").write_text(module_code, encoding="utf-8")
    driver = tmp_path / f"drive_{pkg_name}.py"
    driver.write_text(driver_code, encoding="utf-8")

    cov_file = tmp_path / f".coverage.{pkg_name}"
    env = _clean_coverage_env(cov_file, extra={"PYTHONPATH": str(tmp_path)})

    erase_proc = subprocess.run(
        [sys.executable, "-m", "coverage", "erase", f"--rcfile={COVERAGERC}"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert erase_proc.returncode == 0, erase_proc.stdout + erase_proc.stderr

    run_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "run",
            f"--rcfile={COVERAGERC}",
            f"--source={pkg_name}",
            str(driver),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_proc.returncode == 0, run_proc.stdout + run_proc.stderr

    combine_proc = subprocess.run(
        [sys.executable, "-m", "coverage", "combine", f"--rcfile={COVERAGERC}", "--quiet"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert combine_proc.returncode == 0, combine_proc.stdout + combine_proc.stderr

    return subprocess.run(
        [sys.executable, "-m", "coverage", "report", f"--rcfile={COVERAGERC}"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _run_subprocess_cli_coverage(
    workdir: Path,
    cov_file: Path,
    cov_json: Path,
    subproc_test: Path,
) -> None:
    """Measure coverage from a pytest subprocess invoking `pachinko-client` and verify lines."""
    subproc_test.write_text(
        "import shutil, subprocess, sys\n"
        "from pathlib import Path\n"
        "\n"
        "def test_installed_command_only() -> None:\n"
        '    script = shutil.which("pachinko-client", path=str(Path(sys.executable).parent))\n'
        "    assert script is not None\n"
        '    assert subprocess.run([script, "--version"], check=False).returncode == 0\n'
        '    assert subprocess.run([script, "version"], check=False).returncode == 0\n',
        encoding="utf-8",
    )
    env = _clean_coverage_env(
        cov_file,
        extra={
            "GIT_DIR": str(REPO_ROOT / ".git"),
            "GIT_INDEX_FILE": str(REPO_ROOT / ".git" / "index"),
        },
    )

    erase_proc = subprocess.run(
        [sys.executable, "-m", "coverage", "erase", f"--rcfile={COVERAGERC}"],
        cwd=workdir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert erase_proc.returncode == 0, erase_proc.stdout + erase_proc.stderr

    run_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "run",
            f"--rcfile={COVERAGERC}",
            "-m",
            "pytest",
            str(subproc_test),
        ],
        cwd=workdir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_proc.returncode == 0, run_proc.stdout + run_proc.stderr

    combine_proc = subprocess.run(
        [sys.executable, "-m", "coverage", "combine", f"--rcfile={COVERAGERC}", "--quiet"],
        cwd=workdir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert combine_proc.returncode == 0, combine_proc.stdout + combine_proc.stderr

    json_proc = subprocess.run(
        [sys.executable, "-m", "coverage", "json", f"--rcfile={COVERAGERC}", "-o", str(cov_json)],
        cwd=workdir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert json_proc.returncode in {0, COVERAGE_FLOOR_EXIT_CODE}, (
        json_proc.stdout + json_proc.stderr
    )
    assert cov_json.is_file(), json_proc.stdout + json_proc.stderr

    report = json.loads(cov_json.read_text(encoding="utf-8"))
    files: dict[str, dict[str, object]] = report["files"]
    cli_entry = next(
        (data for name, data in files.items() if Path(name).resolve() == CLI_SOURCE.resolve()),
        None,
    )
    assert cli_entry is not None, f"cli.py missing from coverage report: {sorted(files)}"

    raw_executed = cli_entry["executed_lines"]
    assert isinstance(raw_executed, list)
    executed = {line for line in raw_executed if isinstance(line, int)}
    print_version_lines = _function_body_lines(CLI_SOURCE, "_print_version")
    assert print_version_lines.issubset(executed), (
        f"subprocess-only lines {sorted(print_version_lines - executed)} were not counted"
    )


def test_coverage_floor_is_95_and_configured_in_one_place() -> None:
    """Combined line and branch coverage floor of 95% is set only in `.coveragerc`."""
    assert COVERAGERC.is_file(), f"missing {COVERAGERC}"

    parser = configparser.ConfigParser(interpolation=None)
    parser.read(COVERAGERC, encoding="utf-8")

    assert parser.getboolean("run", "branch") is True
    assert parser.getboolean("run", "parallel") is True
    assert parser.get("run", "source_pkgs").strip() == "pachinko_client"
    assert "subprocess" in parser.get("run", "patch").split()
    assert parser.getfloat("report", "fail_under") == EXPECTED_FLOOR

    justfile_text = (REPO_ROOT / "Justfile").read_text(encoding="utf-8")
    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "--fail-under" not in justfile_text
    assert "coverage_floor" not in justfile_text
    assert "COVERAGE_RCFILE" in justfile_text
    for subcmd in ("erase", "run", "combine", "report"):
        assert re.search(rf"coverage {subcmd}\b[^\n]*--rcfile=", justfile_text), (
            f"`coverage {subcmd}` in Justfile does not pass --rcfile="
        )
    assert not re.search(r"\bfail_under\b", pyproject_text)


def test_coverage_excludes_only_allowed_patterns(tmp_path: Path) -> None:
    """Only TYPE_CHECKING, __main__, NotImplementedError, and @overload are excluded."""
    assert COVERAGERC.is_file(), f"missing {COVERAGERC}"

    parser = configparser.ConfigParser(interpolation=None)
    parser.read(COVERAGERC, encoding="utf-8")

    assert "exclude_also" not in parser["report"]
    assert "exclude_lines" in parser["report"]
    assert "partial_branches" in parser["report"]
    assert parser.get("report", "partial_branches").strip() == ""

    patterns = [
        line for line in parser.get("report", "exclude_lines").splitlines() if line.strip()
    ]
    assert len(patterns) == EXPECTED_EXCLUDE_COUNT

    allowed_ok = _run_synthetic_coverage(
        tmp_path,
        "allowed_pkg",
        (
            "from typing import TYPE_CHECKING, overload\n"
            "\n"
            "if TYPE_CHECKING:\n"
            "    import pathlib\n"
            "\n"
            "@overload\n"
            "def identity(val: int) -> int: ...\n"
            "@overload\n"
            "def identity(val: str) -> str: ...\n"
            "def identity(val: int | str) -> int | str:\n"
            "    return val\n"
            "\n"
            "def unimplemented() -> None:\n"
            "    raise NotImplementedError\n"
            "\n"
            'if __name__ == "__main__":\n'
            "    print(identity(1))\n"
        ),
        "from allowed_pkg.mod import identity\nassert identity(1) == 1\n",
    )
    assert allowed_ok.returncode == 0, allowed_ok.stdout + allowed_ok.stderr

    pragma_rejected = _run_synthetic_coverage(
        tmp_path,
        "pragma_pkg",
        (
            "def guarded(flag: bool) -> int:\n"
            "    if flag:  # pragma: no branch\n"
            "        return 1\n"
            "    return 2  # pragma: no cover\n"
        ),
        "from pragma_pkg.mod import guarded\nassert guarded(True) == 1\n",
    )
    assert pragma_rejected.returncode == COVERAGE_FLOOR_EXIT_CODE
    assert "fail-under=95" in (pragma_rejected.stdout + pragma_rejected.stderr)


def test_gitignore_excludes_coverage_data_files() -> None:
    """Coverage data files are ignored by Git even if coverage is invoked directly."""
    for candidate in (".coverage", ".coverage.host.12345.abc"):
        result = run_git(REPO_ROOT, "check-ignore", "--quiet", candidate, check_ok=False)
        assert result.returncode == 0, f"{candidate!r} is not ignored by .gitignore"


def test_coverage_erase_removes_stale_parallel_data_files(tmp_path: Path) -> None:
    """`coverage erase` removes stale `.coverage` and `.coverage.*` parallel files."""
    cov_file = tmp_path / ".coverage"
    parallel_file = tmp_path / ".coverage.stalehost.99999.abcdef"
    cov_file.write_text("stale", encoding="utf-8")
    parallel_file.write_text("stale-parallel", encoding="utf-8")

    env = _clean_coverage_env(cov_file)
    proc = subprocess.run(
        [sys.executable, "-m", "coverage", "erase", f"--rcfile={COVERAGERC}"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not cov_file.exists()
    assert not parallel_file.exists()


def test_subprocess_console_script_counts_towards_coverage(tmp_path: Path) -> None:
    """Code run only via the installed `pachinko-client` subprocess counts towards coverage."""
    before = _snapshot_coverage_files(REPO_ROOT)
    _run_subprocess_cli_coverage(
        REPO_ROOT,
        tmp_path / ".coverage",
        tmp_path / "coverage.json",
        tmp_path / "test_subproc_only.py",
    )
    assert _snapshot_coverage_files(REPO_ROOT) == before


def test_subprocess_coverage_preserves_preexisting_data_files(tmp_path: Path) -> None:
    """Pre-existing `.coverage` / `.coverage.*` in the working root stay intact and pass."""
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    (workdir / ".coverage").write_bytes(b"preexisting-main-coverage")
    (workdir / ".coverage.preexisting.12345.abc").write_bytes(b"preexisting-parallel")
    before = _snapshot_coverage_files(workdir)

    cov_dir = tmp_path / "covdata"
    cov_dir.mkdir()
    _run_subprocess_cli_coverage(
        workdir,
        cov_dir / ".coverage",
        tmp_path / "coverage.json",
        tmp_path / "test_subproc_preseeded.py",
    )
    assert _snapshot_coverage_files(workdir) == before


def test_untested_branch_fails_combined_coverage_floor(tmp_path: Path) -> None:
    """With 100% line coverage, an untested branch below 95% combined fails the floor."""
    report_proc = _run_synthetic_coverage(
        tmp_path,
        "sample_pkg",
        (
            "def choose(flag: bool) -> int:\n"
            "    value = 1\n"
            "    if flag:\n"
            "        value = 2\n"
            "    return value\n"
        ),
        "from sample_pkg.mod import choose\nassert choose(True) == 2\n",
    )
    assert report_proc.returncode != 0, report_proc.stdout + report_proc.stderr
    assert "fail-under=95" in (report_proc.stdout + report_proc.stderr)


def test_just_coverage_recipe_rejects_undercoverage_despite_conflicting_coverage_rcfile(
    tmp_path: Path,
) -> None:
    """The real `just coverage` recipe enforces `.coveragerc` even if `COVERAGE_RCFILE` sets 0."""
    repo = tmp_path / "repo with spaces"
    repo.mkdir()
    for name in (
        "Justfile",
        ".coveragerc",
        "pyproject.toml",
        "uv.lock",
        "pytest.ini",
        "README.md",
        "LICENSE",
    ):
        shutil.copy2(REPO_ROOT / name, repo / name)
    pkg = repo / "src" / "pachinko_client"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(
        '__version__ = "0.0.0"\n'
        "def choose(flag: bool) -> int:\n"
        "    value = 1\n"
        "    if flag:\n"
        "        value = 2\n"
        "    return value\n",
        encoding="utf-8",
    )
    tests_dir = repo / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_min.py").write_text(
        (
            "from pachinko_client import choose\n"
            "def test_one_branch() -> None:\n"
            "    assert choose(True) == 2\n"
        ),
        encoding="utf-8",
    )

    py_ver = _base_python()
    sync_env = os.environ.copy()
    for key in (
        "VIRTUAL_ENV",
        "UV_PROJECT_ENVIRONMENT",
        "COVERAGE_FILE",
        "COVERAGE_RCFILE",
        "COVERAGE_PROCESS_START",
        "COVERAGE_PROCESS_CONFIG",
    ):
        sync_env.pop(key, None)
    sync_env["UV_OFFLINE"] = "1"
    sync_env["UV_PYTHON"] = py_ver

    sync_proc = subprocess.run(
        [
            _uv_bin(),
            "sync",
            "--frozen",
            "--offline",
            "--no-python-downloads",
            "--python",
            py_ver,
            "--quiet",
        ],
        cwd=repo,
        env=sync_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert sync_proc.returncode == 0, sync_proc.stdout + sync_proc.stderr

    weak_rc = tmp_path / "weak.coveragerc"
    weak_rc.write_text(
        "[run]\n"
        "branch = True\n"
        "source_pkgs = pachinko_client\n"
        "parallel = True\n"
        "patch = subprocess\n"
        "\n"
        "[report]\n"
        "fail_under = 0\n",
        encoding="utf-8",
    )

    just_env = sync_env.copy()
    just_env["COVERAGE_RCFILE"] = str(weak_rc)
    cov_proc = subprocess.run(
        [_just_bin(), "coverage"],
        cwd=repo,
        env=just_env,
        capture_output=True,
        text=True,
        check=False,
    )
    combined = cov_proc.stdout + cov_proc.stderr
    assert cov_proc.returncode == COVERAGE_FLOOR_EXIT_CODE, combined
    assert "fail-under=95" in combined
