# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for scripts/wheel_smoke.py packaging and clean-environment smoke checks."""

import base64
import hashlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from git_helpers import run_git

if TYPE_CHECKING:
    from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parent.parent
SMOKE_SCRIPT = REPO_ROOT / "scripts" / "wheel_smoke.py"


def _load_wheel_smoke() -> "ModuleType":
    """Load scripts/wheel_smoke.py by path without mutating sys.path."""
    spec = importlib.util.spec_from_file_location("wheel_smoke", SMOKE_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _uv_bin() -> str:
    uv = shutil.which("uv")
    assert uv is not None, "uv executable not found on PATH"
    return uv


def _clean_env(*, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of the environment without ambient venv or git hook overrides."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("GIT_")
        and k
        not in {
            "VIRTUAL_ENV",
            "UV_PROJECT_ENVIRONMENT",
            "PYTHONPATH",
            "PYTHONUSERBASE",
            "COVERAGE_PROCESS_START",
            "COVERAGE_PROCESS_CONFIG",
            "COVERAGE_FILE",
            "COVERAGE_RCFILE",
            "PACHINKO_BASE_URL",
        }
    }
    env["UV_OFFLINE"] = "1"
    if extra:
        env.update(extra)
    return env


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


def _run_smoke(
    *args: str,
    script: Path = SMOKE_SCRIPT,
    cwd: Path = REPO_ROOT,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=cwd,
        env=_clean_env(extra=extra_env),
        capture_output=True,
        text=True,
        check=False,
    )


def _read_wheel_member(source_wheel: Path, member: str) -> bytes:
    """Read one raw file member out of a built wheel archive."""
    with zipfile.ZipFile(source_wheel, "r") as src:
        return src.read(member)


def _repack_wheel(
    source_wheel: Path,
    dest_wheel: Path,
    *,
    replace: dict[str, bytes] | None = None,
    remove: set[str] | None = None,
    add: dict[str, bytes] | None = None,
) -> Path:
    """Copy a wheel while modifying entries and recomputing its RECORD hashes."""
    replace = replace or {}
    remove = remove or set()
    add = add or {}

    record_name: str | None = None
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(source_wheel, "r") as src:
        for info in src.infolist():
            if info.filename.endswith(".dist-info/RECORD"):
                record_name = info.filename
                continue
            if info.filename in remove:
                continue
            entries[info.filename] = replace.get(info.filename, src.read(info.filename))

    assert record_name is not None, f"no RECORD file in {source_wheel}"
    entries.update(add)

    record_lines: list[str] = []
    with zipfile.ZipFile(dest_wheel, "w", compression=zipfile.ZIP_DEFLATED) as dst:
        for name, data in sorted(entries.items()):
            dst.writestr(name, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            record_lines.append(f"{name},sha256={digest},{len(data)}")
        record_lines.append(f"{record_name},,")
        dst.writestr(record_name, ("\n".join(record_lines) + "\n").encode("utf-8"))

    return dest_wheel


def _repack_sdist(
    source_sdist: Path,
    dest_sdist: Path,
    *,
    extra_files: dict[str, bytes] | None = None,
    remove: set[str] | None = None,
) -> Path:
    """Copy a source distribution tarball while adding or removing archive members."""
    extra_files = extra_files or {}
    remove = remove or set()
    with (
        tarfile.open(source_sdist, "r:gz") as src,
        tarfile.open(dest_sdist, "w:gz") as dst,
    ):
        members = src.getmembers()
        assert members, f"empty sdist: {source_sdist}"
        root_prefix = members[0].name.split("/", 1)[0]
        for member in members:
            rel_name = member.name.split("/", 1)[1] if "/" in member.name else ""
            if rel_name in remove:
                continue
            extracted = src.extractfile(member) if member.isfile() else None
            dst.addfile(member, extracted)
        for rel_path, content in sorted(extra_files.items()):
            info = tarfile.TarInfo(name=f"{root_prefix}/{rel_path}")
            info.size = len(content)
            info.mode = 0o644
            dst.addfile(info, io.BytesIO(content))
    return dest_sdist


@pytest.fixture(scope="module")
def built_dist(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, Path]:
    """Build the wheel and sdist once offline into a temporary directory."""
    dist_dir = tmp_path_factory.mktemp("built-dist")
    proc = subprocess.run(
        [
            _uv_bin(),
            "build",
            "--offline",
            "--no-python-downloads",
            "--no-create-gitignore",
            "--python",
            _base_python(),
            "--out-dir",
            str(dist_dir),
        ],
        cwd=REPO_ROOT,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    wheels = sorted(dist_dir.glob("*.whl"))
    sdists = sorted(dist_dir.glob("*.tar.gz"))
    assert len(wheels) == 1, wheels
    assert len(sdists) == 1, sdists
    return dist_dir, wheels[0], sdists[0]


def test_smoke_builds_into_fresh_temp_dir_and_leaves_worktree_clean() -> None:
    """Default mode builds into a temp dir, runs offline checks, and writes nothing to repo."""
    dist_in_repo = REPO_ROOT / "dist"
    existed_before = dist_in_repo.exists()

    result = _run_smoke(
        extra_env={
            "PYTHONPATH": str(REPO_ROOT / "src"),
            "GITHUB_ACTIONS": "true",
            "FORCE_COLOR": "1",
            "PY_COLORS": "1",
            "CLICOLOR_FORCE": "1",
        }
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert dist_in_repo.exists() == existed_before


def test_smoke_ignores_stale_broken_wheel_in_repo_dist(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
) -> None:
    """Default mode never picks up an old or broken wheel sitting in `<repo>/dist/`."""
    _dist_dir, wheel, _sdist = built_dist
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in ("pyproject.toml", "uv.lock", "README.md", "LICENSE", ".gitignore"):
        shutil.copy2(REPO_ROOT / name, repo / name)
    shutil.copytree(REPO_ROOT / "src", repo / "src")
    shutil.copytree(REPO_ROOT / "tests", repo / "tests")
    (repo / "scripts").mkdir()
    copied_smoke = repo / "scripts" / "wheel_smoke.py"
    shutil.copy2(SMOKE_SCRIPT, copied_smoke)

    stale_dist = repo / "dist"
    stale_dist.mkdir()
    _repack_wheel(
        wheel,
        stale_dist / wheel.name,
        replace={"pachinko_client/__init__.py": b'raise RuntimeError("stale wheel picked up")\n'},
    )

    result = _run_smoke(script=copied_smoke, cwd=repo)

    assert result.returncode == 0, result.stdout + result.stderr


def test_smoke_accepts_prebuilt_dist_dir(built_dist: tuple[Path, Path, Path]) -> None:
    """`--dist-dir` smoke-tests an already-built wheel and sdist without rebuilding."""
    dist_dir, wheel, sdist = built_dist
    before_mtimes = {wheel.name: wheel.stat().st_mtime_ns, sdist.name: sdist.stat().st_mtime_ns}

    result = _run_smoke("--dist-dir", str(dist_dir))

    assert result.returncode == 0, result.stdout + result.stderr
    after_mtimes = {wheel.name: wheel.stat().st_mtime_ns, sdist.name: sdist.stat().st_mtime_ns}
    assert after_mtimes == before_mtimes


def test_smoke_accepts_explicit_wheel_and_sdist(built_dist: tuple[Path, Path, Path]) -> None:
    """`--wheel` works with or without `--sdist`."""
    _dist_dir, wheel, sdist = built_dist

    both = _run_smoke("--wheel", str(wheel), "--sdist", str(sdist))
    assert both.returncode == 0, both.stdout + both.stderr

    wheel_only = _run_smoke("--wheel", str(wheel))
    assert wheel_only.returncode == 0, wheel_only.stdout + wheel_only.stderr


def test_smoke_rejects_multiple_wheels_or_sdists_in_dist_dir(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
) -> None:
    """A pre-built directory with an extra stale wheel or sdist is rejected."""
    _dist_dir, wheel, sdist = built_dist

    two_wheels = tmp_path / "two-wheels"
    two_wheels.mkdir()
    shutil.copy2(wheel, two_wheels / wheel.name)
    shutil.copy2(wheel, two_wheels / "pachinko_client-0.0.0.dev0-py3-none-any.whl")
    shutil.copy2(sdist, two_wheels / sdist.name)
    res_wheels = _run_smoke("--dist-dir", str(two_wheels))
    assert res_wheels.returncode != 0
    assert "wheel_smoke: expected one wheel" in res_wheels.stderr

    two_sdists = tmp_path / "two-sdists"
    two_sdists.mkdir()
    shutil.copy2(wheel, two_sdists / wheel.name)
    shutil.copy2(sdist, two_sdists / sdist.name)
    shutil.copy2(sdist, two_sdists / "pachinko_client-0.0.0.dev0.tar.gz")
    res_sdists = _run_smoke("--dist-dir", str(two_sdists))
    assert res_sdists.returncode != 0
    assert "wheel_smoke: expected one sdist" in res_sdists.stderr

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    res_empty = _run_smoke("--dist-dir", str(empty_dir))
    assert res_empty.returncode != 0
    assert "wheel_smoke: expected one wheel" in res_empty.stderr


def test_sdist_excludes_tickets_ci_config_fixtures_and_scratch_files(tmp_path: Path) -> None:
    """Building an sdist from a repo with tickets, CI config, fixtures, and scratch omits them."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in ("pyproject.toml", "README.md", "LICENSE", ".gitignore"):
        shutil.copy2(REPO_ROOT / name, repo / name)
    shutil.copytree(REPO_ROOT / "src", repo / "src")
    shutil.copytree(REPO_ROOT / "tests", repo / "tests")

    (repo / ".scratch" / "bootstrap" / "issues").mkdir(parents=True)
    (repo / ".scratch" / "bootstrap" / "issues" / "99-demo.md").write_text(
        "# demo\n", encoding="utf-8"
    )
    (repo / "tickets").mkdir()
    (repo / "tickets" / "04-demo.md").write_text("# ticket\n", encoding="utf-8")
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text("name: ci\n", encoding="utf-8")
    (repo / "fixtures").mkdir()
    (repo / "fixtures" / "sample.json").write_text("{}\n", encoding="utf-8")
    (repo / "tests" / "fixtures").mkdir(exist_ok=True)
    (repo / "tests" / "fixtures" / "broken.py").write_text("import asyncio\n", encoding="utf-8")
    (repo / "tests" / "foo" / "fixtures").mkdir(parents=True)
    (repo / "tests" / "foo" / "fixtures" / "nested.py").write_text(
        "import unittest\n", encoding="utf-8"
    )
    (repo / "src" / "pachinko_client" / "fixtures").mkdir(parents=True)
    (repo / "src" / "pachinko_client" / "fixtures" / "nested.json").write_text(
        "{}\n", encoding="utf-8"
    )
    (repo / "ai_tmp").mkdir()
    (repo / "ai_tmp" / "notes.txt").write_text("scratch\n", encoding="utf-8")

    run_git(repo, "init")
    run_git(repo, "add", "-f", ".")
    run_git(repo, "commit", "-m", "initial")

    out_dir = tmp_path / "dist"
    build_proc = subprocess.run(
        [
            _uv_bin(),
            "build",
            "--offline",
            "--no-python-downloads",
            "--sdist",
            "--python",
            _base_python(),
            "--out-dir",
            str(out_dir),
        ],
        cwd=repo,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert build_proc.returncode == 0, build_proc.stdout + build_proc.stderr
    sdists = sorted(out_dir.glob("*.tar.gz"))
    assert len(sdists) == 1

    with tarfile.open(sdists[0], "r:gz") as archive:
        rel_names = [
            member.name.split("/", 1)[1] for member in archive.getmembers() if "/" in member.name
        ]

    assert "pyproject.toml" in rel_names
    assert "README.md" in rel_names
    assert "LICENSE" in rel_names
    assert "src/pachinko_client/__init__.py" in rel_names
    assert "src/pachinko_client/py.typed" in rel_names
    assert "tests/test_api.py" in rel_names
    for forbidden in (".scratch", "tickets", ".github", "fixtures", "ai_tmp"):
        leaked = [name for name in rel_names if forbidden in Path(name).parts]
        assert leaked == [], f"sdist leaked {forbidden}: {leaked}"


@pytest.mark.parametrize(
    "leaked_path",
    [
        ".scratch/bootstrap/issues/04.md",
        "tickets/04-demo.md",
        ".github/workflows/ci.yml",
        "fixtures/sample.json",
        "tests/fixtures/broken.py",
        "tests/foo/fixtures/nested.py",
        "src/pachinko_client/fixtures/nested.json",
        "ai_tmp/scratch.txt",
    ],
)
def test_smoke_rejects_sdist_containing_forbidden_files(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
    leaked_path: str,
) -> None:
    """The smoke script fails if an sdist includes scratch, tickets, fixtures, or CI config."""
    _dist_dir, wheel, sdist = built_dist
    bad_sdist = _repack_sdist(
        sdist,
        tmp_path / sdist.name,
        extra_files={leaked_path: b"leaked\n"},
    )
    result = _run_smoke("--wheel", str(wheel), "--sdist", str(bad_sdist))
    assert result.returncode != 0
    assert leaked_path in result.stderr or Path(leaked_path).parts[0] in result.stderr


def test_smoke_fails_on_broken_wheel_import(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
) -> None:
    """A wheel whose package raises on import fails the smoke test."""
    _dist_dir, wheel, _sdist = built_dist
    broken = _repack_wheel(
        wheel,
        tmp_path / wheel.name,
        replace={"pachinko_client/__init__.py": b'raise RuntimeError("broken wheel")\n'},
    )
    result = _run_smoke("--wheel", str(broken))
    assert result.returncode != 0
    assert "broken wheel" in result.stderr


@pytest.mark.parametrize("cli_dep", ["typer", "click", "rich"])
def test_smoke_fails_on_eager_cli_stack_import(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
    cli_dep: str,
) -> None:
    """A wheel that eagerly imports typer, click, or rich fails the clean API import check."""
    _dist_dir, wheel, _sdist = built_dist
    real_init = _read_wheel_member(wheel, "pachinko_client/__init__.py")
    broken = _repack_wheel(
        wheel,
        tmp_path / wheel.name,
        replace={"pachinko_client/__init__.py": f"import {cli_dep}\n".encode() + real_init},
    )
    result = _run_smoke("--wheel", str(broken))
    assert result.returncode != 0
    assert cli_dep in result.stderr
    if cli_dep == "click":
        assert (
            "import pachinko_client loaded CLI stack modules:" in result.stderr
            or "No module named 'click'" in result.stderr
        )
    else:
        assert "import pachinko_client loaded CLI stack modules:" in result.stderr


def test_smoke_fails_on_missing_py_typed(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
) -> None:
    """A wheel missing its py.typed marker fails the smoke test."""
    _dist_dir, wheel, _sdist = built_dist
    broken = _repack_wheel(
        wheel,
        tmp_path / wheel.name,
        remove={"pachinko_client/py.typed"},
    )
    result = _run_smoke("--wheel", str(broken))
    assert result.returncode != 0
    assert "py.typed" in result.stderr


def test_required_file_lists_match_src_package_files_exactly() -> None:
    """REQUIRED_PACKAGE_FILES and REQUIRED_SDIST_FILES match src/pachinko_client/ exactly."""
    mod = _load_wheel_smoke()
    pkg_root = REPO_ROOT / "src" / "pachinko_client"
    expected_pkg_files = frozenset(
        f"pachinko_client/{path.relative_to(pkg_root).as_posix()}"
        for path in pkg_root.rglob("*")
        if path.is_file()
        and "__pycache__" not in path.parts
        and (path.suffix in {".py", ".pyi"} or path.name == "py.typed")
    )
    expected_sdist_files = frozenset({"PKG-INFO", "pyproject.toml", "README.md", "LICENSE"}) | {
        f"src/{rel}" for rel in expected_pkg_files
    }
    actual_pkg_files: object = mod.REQUIRED_PACKAGE_FILES
    actual_sdist_files: object = mod.REQUIRED_SDIST_FILES
    assert actual_pkg_files == expected_pkg_files
    assert actual_sdist_files == expected_sdist_files


@pytest.mark.parametrize(
    "missing_module",
    ["pachinko_client/cli.py", "pachinko_client/__main__.py"],
)
def test_smoke_fails_on_missing_required_module(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
    missing_module: str,
) -> None:
    """A wheel missing a required package file fails the installed-files check itself."""
    _dist_dir, wheel, _sdist = built_dist
    broken = _repack_wheel(
        wheel,
        tmp_path / wheel.name,
        remove={missing_module},
    )
    result = _run_smoke("--wheel", str(broken))
    assert result.returncode != 0
    assert "wheel is missing required package files:" in result.stderr
    assert missing_module in result.stderr


@pytest.mark.parametrize(
    "missing_sdist_file",
    ["src/pachinko_client/_client.py", "src/pachinko_client/_wire.py"],
)
def test_smoke_fails_on_sdist_missing_required_module(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
    missing_sdist_file: str,
) -> None:
    """An sdist missing a required internal module fails naming that exact file."""
    _dist_dir, wheel, sdist = built_dist
    bad_sdist = _repack_sdist(
        sdist,
        tmp_path / sdist.name,
        remove={missing_sdist_file},
    )
    result = _run_smoke("--wheel", str(wheel), "--sdist", str(bad_sdist))
    assert result.returncode != 0
    assert "sdist is missing required files:" in result.stderr
    assert missing_sdist_file in result.stderr


def test_smoke_fails_on_version_mismatch(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
) -> None:
    """A wheel whose `__version__` disagrees with installed metadata fails with exact message."""
    _dist_dir, wheel, _sdist = built_dist
    real_init = _read_wheel_member(wheel, "pachinko_client/__init__.py").decode("utf-8")
    mutated = real_init.replace(
        '__version__: str = _version("pachinko-client")',
        '__version__: str = "9.9.9"',
        1,
    )
    assert mutated != real_init
    broken = _repack_wheel(
        wheel,
        tmp_path / wheel.name,
        replace={"pachinko_client/__init__.py": mutated.encode("utf-8")},
    )
    result = _run_smoke("--wheel", str(broken))
    assert result.returncode != 0
    assert "pachinko_client.__version__ is '9.9.9', metadata says" in result.stderr


def test_smoke_fails_on_unexpected_public_all(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
) -> None:
    """A wheel with the real `__version__` but shrunken `__all__` fails on `__all__` mismatch."""
    _dist_dir, wheel, _sdist = built_dist
    real_init = _read_wheel_member(wheel, "pachinko_client/__init__.py").decode("utf-8")
    idx = real_init.index("__all__ = [")
    mutated = real_init[:idx] + '__all__ = ["__version__"]\n'
    broken = _repack_wheel(
        wheel,
        tmp_path / wheel.name,
        replace={"pachinko_client/__init__.py": mutated.encode("utf-8")},
    )
    result = _run_smoke("--wheel", str(broken))
    assert result.returncode != 0
    assert "pachinko_client.__all__ is ['__version__']" in result.stderr


def test_smoke_strips_hostile_proxy_env_vars_for_probe(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
) -> None:
    """Smoke strips every proxy var and PACHINKO_BASE_URL before running the CLI probe."""
    _dist_dir, wheel, _sdist = built_dist
    hostile_vars = {
        "HTTP_PROXY": "http://127.0.0.1:1",
        "HTTPS_PROXY": "http://127.0.0.1:1",
        "ALL_PROXY": "http://127.0.0.1:1",
        "NO_PROXY": "127.0.0.1",
        "http_proxy": "http://127.0.0.1:1",
        "https_proxy": "http://127.0.0.1:1",
        "all_proxy": "http://127.0.0.1:1",
        "no_proxy": "127.0.0.1",
        "PACHINKO_BASE_URL": "http://ambient-shell.invalid",
    }
    help_line = (
        "--version --base-url --timeout --trust-env "
        "healthz publish publish-batch readyz pull lease ack nack renew release"
    )
    forbidden_tuple = repr(tuple(hostile_vars))
    canary_cli = (
        "import importlib.metadata\n"
        "import os\n"
        "import sys\n"
        f"FORBIDDEN = {forbidden_tuple}\n"
        "def app(*_args, **_kwargs):\n"
        "    args = sys.argv[1:]\n"
        '    ver = importlib.metadata.version("pachinko-client")\n'
        '    if args in (["--version"], ["version"]):\n'
        '        sys.stdout.write(f"pachinko-client {ver}\\n")\n'
        "        raise SystemExit(0)\n"
        '    if args == ["--help"]:\n'
        f'        sys.stdout.write("{help_line}\\n")\n'
        "        raise SystemExit(0)\n"
        '    if "--base-url" in args:\n'
        "        leaked = [k for k in FORBIDDEN if k in os.environ]\n"
        "        if leaked:\n"
        '            sys.stderr.write(f"leaked env vars: {leaked}\\n")\n'
        "            raise SystemExit(0)\n"
        '        sys.stderr.write(\'{"error": "transport_error", "message": "ok"}\\n\')\n'
        "        raise SystemExit(10)\n"
        "    raise SystemExit(2)\n"
    ).encode()
    canary_wheel = _repack_wheel(
        wheel,
        tmp_path / wheel.name,
        replace={"pachinko_client/cli.py": canary_cli},
    )
    result = _run_smoke("--wheel", str(canary_wheel), extra_env=hostile_vars)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("label", "healthz_body", "expected_error"),
    [
        (
            "exits-zero",
            (
                '        sys.stderr.write(\'{"error": "transport_error", "message": "x"}\\n\')\n'
                "        raise SystemExit(0)\n"
            ),
            "pachinko-client healthz offline probe exited 0, expected 10",
        ),
        (
            "writes-stdout",
            (
                '        sys.stdout.write("unexpected\\n")\n'
                '        sys.stderr.write(\'{"error": "transport_error", "message": "x"}\\n\')\n'
                "        raise SystemExit(10)\n"
            ),
            "pachinko-client healthz offline probe wrote to stdout",
        ),
        (
            "only-healthz-works",
            (
                '        sys.stderr.write(\'{"error": "transport_error", "message": "x"}\\n\')\n'
                "        raise SystemExit(10)\n"
            ),
            "pachinko-client readyz offline probe exited 2, expected 10",
        ),
    ],
)
def test_smoke_fails_when_any_probe_does_not_report_a_transport_error(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
    label: str,
    healthz_body: str,
    expected_error: str,
) -> None:
    """A wheel with a command that exits otherwise or writes to stdout fails the smoke check."""
    _dist_dir, wheel, _sdist = built_dist
    help_line = (
        "--version --base-url --timeout --trust-env "
        "healthz publish publish-batch readyz pull lease ack nack renew release"
    )
    fake_cli = (
        "import importlib.metadata\n"
        "import sys\n"
        "def app(*_args, **_kwargs):\n"
        "    args = sys.argv[1:]\n"
        '    ver = importlib.metadata.version("pachinko-client")\n'
        '    if args in (["--version"], ["version"]):\n'
        '        sys.stdout.write(f"pachinko-client {ver}\\n")\n'
        "        raise SystemExit(0)\n"
        '    if args == ["--help"]:\n'
        f'        sys.stdout.write("{help_line}\\n")\n'
        "        raise SystemExit(0)\n"
        '    if "healthz" in args:\n'
        f"{healthz_body}"
        "    raise SystemExit(2)\n"
    ).encode()
    out_dir = tmp_path / label
    out_dir.mkdir()
    broken = _repack_wheel(
        wheel,
        out_dir / wheel.name,
        replace={"pachinko_client/cli.py": fake_cli},
    )
    result = _run_smoke("--wheel", str(broken))
    assert result.returncode != 0, result.stdout + result.stderr
    assert expected_error in result.stderr, result.stderr


def test_smoke_fails_when_help_lists_nack_without_ack(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
) -> None:
    """A wheel whose `--help` lists `nack` without `ack` fails naming `'ack'` (whole-token)."""
    _dist_dir, wheel, _sdist = built_dist
    help_line = (
        "--version --base-url --timeout --trust-env "
        "healthz publish publish-batch readyz pull lease nack renew release"
    )
    fake_cli = (
        "import importlib.metadata\n"
        "import sys\n"
        "def app(*_args, **_kwargs):\n"
        "    args = sys.argv[1:]\n"
        '    ver = importlib.metadata.version("pachinko-client")\n'
        '    if args in (["--version"], ["version"]):\n'
        '        sys.stdout.write(f"pachinko-client {ver}\\n")\n'
        "        raise SystemExit(0)\n"
        '    if args == ["--help"]:\n'
        f'        sys.stdout.write("{help_line}\\n")\n'
        "        raise SystemExit(0)\n"
        '    if "healthz" in args:\n'
        '        sys.stderr.write(\'{"error": "transport_error", "message": "x"}\\n\')\n'
        "        raise SystemExit(10)\n"
        "    raise SystemExit(2)\n"
    ).encode()
    broken = _repack_wheel(
        wheel,
        tmp_path / wheel.name,
        replace={"pachinko_client/cli.py": fake_cli},
    )
    result = _run_smoke("--wheel", str(broken))
    assert result.returncode != 0, result.stdout + result.stderr
    assert "pachinko-client --help output missing ['ack']" in result.stderr, result.stderr


def test_smoke_fails_on_broken_cli_even_with_source_tree_on_pythonpath(
    built_dist: tuple[Path, Path, Path],
    tmp_path: Path,
) -> None:
    """A broken wheel CLI fails even when PYTHONPATH points at the healthy source tree."""
    _dist_dir, wheel, _sdist = built_dist
    broken = _repack_wheel(
        wheel,
        tmp_path / wheel.name,
        replace={
            "pachinko_client/cli.py": (
                b"import sys\n"
                b"def app(*args, **kwargs):\n"
                b'    sys.stderr.write("deliberately broken cli\\n")\n'
                b"    raise SystemExit(1)\n"
            )
        },
    )
    result = _run_smoke(
        "--wheel",
        str(broken),
        extra_env={"PYTHONPATH": str(REPO_ROOT / "src")},
    )
    assert result.returncode != 0
    assert "deliberately broken cli" in result.stderr
