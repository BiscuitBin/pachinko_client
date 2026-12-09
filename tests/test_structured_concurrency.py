# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Structured concurrency enforcement tests (AST anyio.run, backends, warnings)."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = REPO_ROOT / "tests"
PYTEST_INI = REPO_ROOT / "pytest.ini"
CLI_MODULE = (REPO_ROOT / "src" / "pachinko_client" / "cli.py").resolve()


def _collect_anyio_aliases(tree: ast.AST) -> tuple[set[str], set[str]]:
    anyio_aliases: set[str] = set()
    run_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            anyio_aliases.update(
                alias.asname or "anyio" for alias in node.names if alias.name == "anyio"
            )
        elif isinstance(node, ast.ImportFrom) and node.module == "anyio":
            run_aliases.update(
                alias.asname or "run" for alias in node.names if alias.name == "run"
            )
    return anyio_aliases, run_aliases


def _scan_file_for_anyio_run(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    anyio_aliases, run_aliases = _collect_anyio_aliases(tree)
    violations: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        is_attr_call = (
            isinstance(func, ast.Attribute)
            and func.attr == "run"
            and isinstance(func.value, ast.Name)
            and func.value.id in anyio_aliases
        )
        is_direct_call = isinstance(func, ast.Name) and func.id in run_aliases
        if is_attr_call or is_direct_call:
            violations.append(f"{path}:{node.lineno}: disallowed anyio.run call")
    return violations


def find_disallowed_anyio_run_calls(
    paths: list[Path],
    *,
    allowed_paths: frozenset[Path] = frozenset({CLI_MODULE}),
) -> list[str]:
    """Scan Python ASTs for `anyio.run` calls outside `allowed_paths`."""
    violations: list[str] = []
    for path in sorted(paths):
        if path.resolve() not in allowed_paths:
            violations.extend(_scan_file_for_anyio_run(path))
    return violations


def _repo_python_files() -> list[Path]:
    """Return every Python file in src, tests, and scripts (excluding broken fixtures)."""
    roots = (REPO_ROOT / "src", REPO_ROOT / "tests", REPO_ROOT / "scripts")
    fixtures_root = (REPO_ROOT / "tests" / "fixtures").resolve()
    files: list[Path] = []
    for root in roots:
        files.extend(
            path
            for path in sorted(root.rglob("*.py"))
            if fixtures_root not in path.resolve().parents
        )
    return files


def _write_proxy_conftest(directory: Path) -> None:
    """Create a conftest.py delegating to the repository's real tests/conftest.py."""
    conftest_path = repr(str(TESTS_DIR / "conftest.py"))
    (directory / "conftest.py").write_text(
        "import importlib.util\n"
        f"spec = importlib.util.spec_from_file_location('repo_conftest', {conftest_path})\n"
        "assert spec is not None and spec.loader is not None\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "pytest_collection_finish = mod.pytest_collection_finish\n"
        "pytest_deselected = mod.pytest_deselected\n"
        "pytest_fixture_setup = mod.pytest_fixture_setup\n"
        "pytest_runtest_makereport = mod.pytest_runtest_makereport\n"
        "pytest_sessionfinish = mod.pytest_sessionfinish\n",
        encoding="utf-8",
    )


def _run_pytest_on(target: Path, *extra_args: str) -> subprocess.CompletedProcess[str]:
    """Run pytest in an isolated process using the repo's pytest.ini."""
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-c", str(PYTEST_INI), *extra_args, str(target)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_no_anyio_run_outside_cli_module() -> None:
    """AST scan ensures `anyio.run` is never called outside `src/pachinko_client/cli.py`."""
    violations = find_disallowed_anyio_run_calls(_repo_python_files())
    assert violations == []


@pytest.mark.parametrize(
    "snippet",
    [
        "import anyio\nanyio.run(main)\n",
        "import anyio as aio\naio.run(main)\n",
        "from anyio import run\nrun(main)\n",
        "from anyio import run as run_loop\nrun_loop(main)\n",
    ],
)
def test_anyio_run_ast_scan_catches_direct_and_aliased_calls(
    tmp_path: Path,
    snippet: str,
) -> None:
    """Positive control: AST scan catches direct and aliased `anyio.run` outside cli.py."""
    offending = tmp_path / "test_bad.py"
    offending.write_text(snippet, encoding="utf-8")
    violations = find_disallowed_anyio_run_calls([offending], allowed_paths=frozenset())
    assert len(violations) == 1
    assert "disallowed anyio.run call" in violations[0]


def test_anyio_run_ast_scan_allows_cli_module(tmp_path: Path) -> None:
    """Positive control: `anyio.run` is permitted inside the designated CLI module."""
    cli = tmp_path / "cli.py"
    cli.write_text("import anyio\nanyio.run(main)\n", encoding="utf-8")
    assert find_disallowed_anyio_run_calls([cli], allowed_paths=frozenset({cli.resolve()})) == []


def test_suite_enforces_both_anyio_backends_pass_when_both_run(tmp_path: Path) -> None:
    """Suite enforcement passes when async tests execute on both asyncio and trio."""
    _write_proxy_conftest(tmp_path)
    (tmp_path / "test_good.py").write_text(
        "async def test_ok(anyio_backend_name: str) -> None:\n"
        "    assert anyio_backend_name in {'asyncio', 'trio'}\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"


def test_suite_fails_when_only_one_backend_selected(tmp_path: Path) -> None:
    """Filtering out one anyio backend (for example `-k asyncio`) fails the session."""
    _write_proxy_conftest(tmp_path)
    (tmp_path / "test_filtered.py").write_text(
        "async def test_ok() -> None:\n    assert True\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path, "-k", "asyncio")
    assert proc.returncode != 0
    assert "trio" in proc.stdout + proc.stderr


def test_suite_fails_when_one_backend_is_skipped(tmp_path: Path) -> None:
    """Skipping an async test on one backend fails the session."""
    _write_proxy_conftest(tmp_path)
    (tmp_path / "test_skip.py").write_text(
        "import pytest\n\n"
        "async def test_skip_trio(anyio_backend_name: str) -> None:\n"
        "    if anyio_backend_name == 'trio':\n"
        "        pytest.skip('skipping trio')\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode != 0
    assert "trio" in proc.stdout + proc.stderr


@pytest.mark.parametrize(
    "backends",
    [
        "['asyncio']",
        "['asyncio', 'trio']",
    ],
)
def test_suite_fails_on_local_anyio_backend_parametrize(tmp_path: Path, backends: str) -> None:
    """Locally parametrizing `anyio_backend` fails even if both backends are listed."""
    _write_proxy_conftest(tmp_path)
    (tmp_path / "test_param.py").write_text(
        "import pytest\n\n"
        f"@pytest.mark.parametrize('anyio_backend', {backends})\n"
        "async def test_local() -> None:\n"
        "    assert True\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode != 0
    assert "anyio_backend" in proc.stdout + proc.stderr


def test_suite_fails_when_test_module_overrides_anyio_backend(tmp_path: Path) -> None:
    """A test file defining its own `anyio_backend` fixture fails the session."""
    _write_proxy_conftest(tmp_path)
    (tmp_path / "test_override.py").write_text(
        "import pytest\n\n"
        "@pytest.fixture\n"
        "def anyio_backend() -> str:\n"
        "    return 'asyncio'\n\n"
        "async def test_uses_override() -> None:\n"
        "    assert True\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode != 0
    assert "anyio_backend" in proc.stdout + proc.stderr


def test_suite_fails_when_sub_conftest_overrides_anyio_backend(tmp_path: Path) -> None:
    """A nested conftest overriding `anyio_backend` fails even on sync-only runs."""
    _write_proxy_conftest(tmp_path)
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "conftest.py").write_text(
        "import pytest\n\n@pytest.fixture\ndef anyio_backend() -> str:\n    return 'asyncio'\n",
        encoding="utf-8",
    )
    (sub / "test_sync.py").write_text(
        "def test_sync() -> None:\n    assert True\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode != 0
    assert "anyio_backend" in proc.stdout + proc.stderr


def test_collect_only_succeeds_without_running_backends(tmp_path: Path) -> None:
    """`pytest --collect-only` passes when async tests are collected cleanly without execution."""
    _write_proxy_conftest(tmp_path)
    (tmp_path / "test_good.py").write_text(
        "async def test_ok() -> None:\n    assert True\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path, "--collect-only")
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"


def test_unawaited_coroutine_fails_pytest_suite(tmp_path: Path) -> None:
    """`filterwarnings = error` turns an un-awaited coroutine into a test failure."""
    (tmp_path / "test_unawaited.py").write_text(
        "async def _coro() -> int:\n"
        "    return 1\n\n"
        "def test_sync_drops_coro() -> None:\n"
        "    _coro()\n\n"
        "async def test_async_drops_coro() -> None:\n"
        "    _coro()\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path / "test_unawaited.py")
    assert proc.returncode != 0
    output = proc.stdout + proc.stderr
    assert "was never awaited" in output
    assert "3 failed" in output
