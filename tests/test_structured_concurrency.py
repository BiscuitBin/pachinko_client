# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Structured concurrency enforcement tests (AST anyio.run, backends, warnings)."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = (REPO_ROOT / "src").resolve()
TESTS_DIR = REPO_ROOT / "tests"
PYTEST_INI = REPO_ROOT / "pytest.ini"
CLI_MODULE = (REPO_ROOT / "src" / "pachinko_client" / "cli.py").resolve()
HOLD_LEASE_MODULE = (REPO_ROOT / "src" / "pachinko_client" / "_hold_lease.py").resolve()


def _collect_anyio_aliases(tree: ast.AST) -> tuple[set[str], set[str], set[str]]:
    anyio_aliases: set[str] = set()
    run_aliases: set[str] = set()
    tg_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            anyio_aliases.update(
                alias.asname or "anyio"
                for alias in node.names
                if alias.name == "anyio"
                or (alias.name.startswith("anyio.") and alias.asname is None)
            )
        elif isinstance(node, ast.ImportFrom) and (
            node.module == "anyio"
            or (node.module is not None and node.module.startswith("anyio."))
        ):
            run_aliases.update(
                alias.asname or "run" for alias in node.names if alias.name == "run"
            )
            tg_aliases.update(
                alias.asname or "create_task_group"
                for alias in node.names
                if alias.name == "create_task_group"
            )
    return anyio_aliases, run_aliases, tg_aliases


def _scan_file_for_anyio_run(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    anyio_aliases, run_aliases, _ = _collect_anyio_aliases(tree)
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


def _find_create_task_group_nodes(path: Path) -> tuple[list[ast.Call], set[int]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    anyio_aliases, _, tg_aliases = _collect_anyio_aliases(tree)
    async_with_expr_ids = {
        id(item.context_expr)
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncWith)
        for item in node.items
    }
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        is_attr_call = (
            isinstance(func, ast.Attribute)
            and func.attr == "create_task_group"
            and isinstance(func.value, ast.Name)
            and func.value.id in anyio_aliases
        )
        is_direct_call = isinstance(func, ast.Name) and func.id in tg_aliases
        if is_attr_call or is_direct_call:
            calls.append(node)
    calls.sort(key=lambda call: (call.lineno, call.col_offset))
    return calls, async_with_expr_ids


def _scan_file_for_create_task_group(
    path: Path,
    *,
    forbid_all: bool,
    allowed_library_count: int | None = None,
) -> list[str]:
    calls, async_with_expr_ids = _find_create_task_group_nodes(path)
    violations: list[str] = []
    if allowed_library_count is not None:
        if len(calls) != allowed_library_count:
            violations.append(
                f"{path}: expected exactly {allowed_library_count} anyio.create_task_group "
                f"call site(s) in allowed hold module, found {len(calls)}",
            )
        return violations
    for node in calls:
        if forbid_all:
            violations.append(
                f"{path}:{node.lineno}: disallowed anyio.create_task_group call in library code",
            )
        elif id(node) not in async_with_expr_ids:
            violations.append(
                f"{path}:{node.lineno}: anyio.create_task_group call outside async with",
            )
    return violations


def find_disallowed_create_task_group_calls(
    paths: list[Path],
    *,
    forbidden_roots: tuple[Path, ...] = (SRC_ROOT,),
    allowed_library_paths: frozenset[Path] = frozenset({HOLD_LEASE_MODULE}),
) -> list[str]:
    """Allow one `create_task_group` in `_hold_lease.py`, 0 in other `src/`, `async with` rest."""
    resolved_forbidden = tuple(root.resolve() for root in forbidden_roots)
    resolved_allowed = frozenset(p.resolve() for p in allowed_library_paths)
    violations: list[str] = []
    for path in sorted(paths):
        resolved = path.resolve()
        if resolved in resolved_allowed:
            violations.extend(
                _scan_file_for_create_task_group(
                    path,
                    forbid_all=False,
                    allowed_library_count=1,
                ),
            )
            continue
        forbid_all = any(resolved.is_relative_to(root) for root in resolved_forbidden)
        violations.extend(_scan_file_for_create_task_group(path, forbid_all=forbid_all))
    return violations


def _repo_python_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Return every Python file in src, tests, and scripts (excluding lint-control fixtures)."""
    roots = (repo_root / "src", repo_root / "tests", repo_root / "scripts")
    lint_fixtures_root = (repo_root / "tests" / "fixtures" / "py-lint-violation").resolve()
    files: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        files.extend(
            path
            for path in sorted(root.rglob("*.py"))
            if lint_fixtures_root not in path.resolve().parents
        )
    return files


def _write_proxy_conftest(directory: Path) -> None:
    """Create a conftest.py delegating to the repository's real tests/conftest.py."""
    tests_dir = repr(str(TESTS_DIR))
    conftest_path = repr(str(TESTS_DIR / "conftest.py"))
    (directory / "conftest.py").write_text(
        "import importlib.util\n"
        "import sys\n"
        f"sys.path.insert(0, {tests_dir})\n"
        f"spec = importlib.util.spec_from_file_location('repo_conftest', {conftest_path})\n"
        "assert spec is not None and spec.loader is not None\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "pytest_generate_tests = mod.pytest_generate_tests\n"
        "pytest_collection_finish = mod.pytest_collection_finish\n"
        "pytest_deselected = mod.pytest_deselected\n"
        "pytest_fixture_setup = mod.pytest_fixture_setup\n"
        "if hasattr(mod, 'pytest_pyfunc_call'):\n"
        "    pytest_pyfunc_call = mod.pytest_pyfunc_call\n"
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


def test_cli_module_has_single_anyio_run_call_site() -> None:
    """`src/pachinko_client/cli.py` routes async CLI execution through one `anyio.run` call."""
    calls = _scan_file_for_anyio_run(CLI_MODULE)
    assert len(calls) == 1, calls


@pytest.mark.parametrize(
    "snippet",
    [
        "import anyio\nanyio.run(main)\n",
        "import anyio as aio\naio.run(main)\n",
        "import anyio.lowlevel\nanyio.run(main)\n",
        "import anyio.abc\nanyio.run(main)\n",
        "from anyio import run\nrun(main)\n",
        "from anyio import run as run_loop\nrun_loop(main)\n",
        "from anyio._core._eventloop import run\nrun(main)\n",
    ],
)
def test_anyio_run_ast_scan_catches_direct_and_aliased_calls(
    tmp_path: Path,
    snippet: str,
) -> None:
    """Positive control: AST scan catches direct, dotted, and aliased `anyio.run`."""
    offending = tmp_path / "test_bad.py"
    offending.write_text(snippet, encoding="utf-8")
    violations = find_disallowed_anyio_run_calls([offending], allowed_paths=frozenset())
    assert len(violations) == 1
    assert "disallowed anyio.run call" in violations[0]


def test_anyio_run_ast_scan_allows_aliased_submodule_and_cli_module(tmp_path: Path) -> None:
    """Aliased submodule calls (`al.checkpoint()`) and cli.py `anyio.run` are allowed."""
    cli = tmp_path / "cli.py"
    cli.write_text("import anyio\nanyio.run(main)\n", encoding="utf-8")
    assert find_disallowed_anyio_run_calls([cli], allowed_paths=frozenset({cli.resolve()})) == []

    sub = tmp_path / "helper.py"
    sub.write_text("import anyio.lowlevel as al\nal.checkpoint()\n", encoding="utf-8")
    assert find_disallowed_anyio_run_calls([sub], allowed_paths=frozenset()) == []


def test_ast_scan_covers_non_lint_fixtures_while_skipping_lint_controls(tmp_path: Path) -> None:
    """Only `tests/fixtures/py-lint-violation` is skipped; other fixture dirs are scanned."""
    lint_dir = tmp_path / "tests" / "fixtures" / "py-lint-violation"
    other_dir = tmp_path / "tests" / "fixtures" / "other"
    lint_dir.mkdir(parents=True)
    other_dir.mkdir(parents=True)

    (lint_dir / "ruff.py").write_text("import anyio\nanyio.run(main)\n", encoding="utf-8")
    other_fixture = other_dir / "bad_fixture.py"
    other_fixture.write_text("import anyio.lowlevel\nanyio.run(main)\n", encoding="utf-8")

    files = _repo_python_files(tmp_path)
    assert other_fixture in files
    assert (lint_dir / "ruff.py") not in files

    violations = find_disallowed_anyio_run_calls(files, allowed_paths=frozenset())
    assert len(violations) == 1
    assert "bad_fixture.py" in violations[0]


def test_suite_enforces_both_anyio_backends_pass_when_both_run(tmp_path: Path) -> None:
    """Suite enforcement passes when async tests (including methods) execute on both backends."""
    _write_proxy_conftest(tmp_path)
    (tmp_path / "test_good.py").write_text(
        "async def test_ok(anyio_backend_name: str) -> None:\n"
        "    assert anyio_backend_name in {'asyncio', 'trio'}\n\n"
        "class TestGroup:\n"
        "    async def test_method(self, anyio_backend_name: str) -> None:\n"
        "        assert anyio_backend_name in {'asyncio', 'trio'}\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"


def test_suite_fails_when_module_scoped_async_gen_runs_trio_case_on_asyncio(
    tmp_path: Path,
) -> None:
    """A module-scoped async gen without `anyio_backend` pinning trio onto asyncio fails."""
    _write_proxy_conftest(tmp_path)
    (tmp_path / "test_mod_gen.py").write_text(
        "import anyio.lowlevel\n"
        "import pytest\n\n"
        "@pytest.fixture(scope='module')\n"
        "async def mod_gen():\n"
        "    yield anyio.lowlevel.current_token().backend_class.__name__\n\n"
        "async def test_uses_mod_gen(mod_gen: str) -> None:\n"
        "    assert mod_gen == 'AsyncIOBackend'\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode != 0
    output = proc.stdout + proc.stderr
    assert "trio" in output
    assert "asyncio" in output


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


def test_suite_handles_parametrized_async_tests_across_both_backends(tmp_path: Path) -> None:
    """Parametrized async tests pass when both backends run and fail if one row skips trio."""
    _write_proxy_conftest(tmp_path)
    good = tmp_path / "test_param_good.py"
    good.write_text(
        "import pytest\n\n"
        "@pytest.mark.parametrize('val', [1, 2])\n"
        "async def test_param(val: int, anyio_backend_name: str) -> None:\n"
        "    assert val in {1, 2}\n"
        "    assert anyio_backend_name in {'asyncio', 'trio'}\n",
        encoding="utf-8",
    )
    proc_good = _run_pytest_on(good)
    assert proc_good.returncode == 0, f"{proc_good.stdout}\n{proc_good.stderr}"

    bad = tmp_path / "test_param_skip.py"
    bad.write_text(
        "import pytest\n\n"
        "@pytest.mark.parametrize('val', [1, 2])\n"
        "async def test_param_skip(val: int, anyio_backend_name: str) -> None:\n"
        "    if val == 2 and anyio_backend_name == 'trio':\n"
        "        pytest.skip('skipping trio on row 2')\n",
        encoding="utf-8",
    )
    proc_bad = _run_pytest_on(bad)
    assert proc_bad.returncode != 0
    assert "trio" in proc_bad.stdout + proc_bad.stderr


def test_suite_fails_when_equal_repr_parametrized_row_skips_one_backend(tmp_path: Path) -> None:
    """Two parametrized rows with identical repr() keep distinct keys so skipping one fails."""
    _write_proxy_conftest(tmp_path)
    bad = tmp_path / "test_same_repr.py"
    bad.write_text(
        "import pytest\n\n"
        "class SameRepr:\n"
        "    def __init__(self, val: int) -> None:\n"
        "        self.val = val\n"
        "    def __repr__(self) -> str:\n"
        "        return 'SAME'\n\n"
        "@pytest.mark.parametrize('obj', [SameRepr(1), SameRepr(2)])\n"
        "async def test_equal_repr(obj: SameRepr, anyio_backend_name: str) -> None:\n"
        "    if obj.val == 2 and anyio_backend_name == 'trio':\n"
        "        pytest.skip('skipping trio on second equal-repr row')\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(bad)
    assert proc.returncode != 0
    assert "trio" in proc.stdout + proc.stderr


def test_suite_fails_on_ambiguous_hyphen_and_asyncio_prefixed_param_ids(tmp_path: Path) -> None:
    """Hyphen collisions (`('a-b','c')` vs `('a','b-c')`) and `asyncio-` IDs cannot mask skips."""
    _write_proxy_conftest(tmp_path)

    hyphen_dir = tmp_path / "hyphen"
    hyphen_dir.mkdir()
    _write_proxy_conftest(hyphen_dir)
    (hyphen_dir / "test_hyphen.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.parametrize(('left', 'right'), [('a-b', 'c'), ('a', 'b-c')])\n"
        "async def test_hyphen(left: str, right: str, anyio_backend_name: str) -> None:\n"
        "    if left == 'a' and right == 'b-c' and anyio_backend_name == 'trio':\n"
        "        pytest.skip('skipping colliding hyphen row on trio')\n",
        encoding="utf-8",
    )
    proc_hyphen = _run_pytest_on(hyphen_dir)
    assert proc_hyphen.returncode != 0
    assert "trio" in proc_hyphen.stdout + proc_hyphen.stderr

    prefix_dir = tmp_path / "prefix"
    prefix_dir.mkdir()
    _write_proxy_conftest(prefix_dir)
    (prefix_dir / "test_prefix.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.parametrize('label', ['asyncio-x', 'x'])\n"
        "async def test_prefix(label: str, anyio_backend_name: str) -> None:\n"
        "    if label == 'asyncio-x' and anyio_backend_name == 'asyncio':\n"
        "        pytest.skip('skipping asyncio-prefixed row on asyncio')\n",
        encoding="utf-8",
    )
    proc_prefix = _run_pytest_on(prefix_dir)
    assert proc_prefix.returncode != 0
    assert "asyncio" in proc_prefix.stdout + proc_prefix.stderr

    good_dir = tmp_path / "both_good"
    good_dir.mkdir()
    _write_proxy_conftest(good_dir)
    (good_dir / "test_both_good.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.parametrize(('left', 'right'), [('a-b', 'c'), ('a', 'b-c')])\n"
        "async def test_hyphen_ok(left: str, right: str) -> None:\n"
        "    assert left and right\n\n"
        "@pytest.mark.parametrize('label', ['asyncio-x', 'x'])\n"
        "async def test_prefix_ok(label: str) -> None:\n"
        "    assert label\n",
        encoding="utf-8",
    )
    proc_good = _run_pytest_on(good_dir)
    assert proc_good.returncode == 0, f"{proc_good.stdout}\n{proc_good.stderr}"

    unbalanced_dir = tmp_path / "unbalanced"
    unbalanced_dir.mkdir()
    _write_proxy_conftest(unbalanced_dir)
    conftest_path = unbalanced_dir / "conftest.py"
    conftest_path.write_text(
        conftest_path.read_text(encoding="utf-8")
        + "\n"
        + "def pytest_collection_modifyitems(items):\n"
        + "    items[:] = [it for it in items if '[trio' not in it.nodeid]\n",
        encoding="utf-8",
    )
    (unbalanced_dir / "test_unbalanced.py").write_text(
        "async def test_only_asyncio_collected() -> None:\n    assert True\n",
        encoding="utf-8",
    )
    proc_unbalanced = _run_pytest_on(unbalanced_dir)
    assert proc_unbalanced.returncode != 0
    assert "unbalanced backend counts" in proc_unbalanced.stdout + proc_unbalanced.stderr

    mismatched_dir = tmp_path / "mismatched_rows"
    mismatched_dir.mkdir()
    _write_proxy_conftest(mismatched_dir)
    mismatch_conftest = mismatched_dir / "conftest.py"
    mismatch_conftest.write_text(
        mismatch_conftest.read_text(encoding="utf-8")
        + "\n"
        + "def pytest_collection_modifyitems(items):\n"
        + "    items[:] = [\n"
        + "        it for it in items\n"
        + "        if it.nodeid.endswith('[asyncio-1]') or it.nodeid.endswith('[trio-2]')\n"
        + "    ]\n",
        encoding="utf-8",
    )
    (mismatched_dir / "test_mismatched.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.parametrize('val', [1, 2])\n"
        "async def test_skewed(val: int) -> None:\n"
        "    assert val in {1, 2}\n",
        encoding="utf-8",
    )
    proc_mismatched = _run_pytest_on(mismatched_dir)
    assert proc_mismatched.returncode != 0
    assert "mismatched backend rows" in proc_mismatched.stdout + proc_mismatched.stderr


def test_equal_value_param_rows_and_stacked_ids_are_distinguished_by_index(
    tmp_path: Path,
) -> None:
    """Rows sharing a value (cold/warm) and unrecorded callspecs are caught by generation index."""
    skewed_dir = tmp_path / "cold_warm_skewed"
    skewed_dir.mkdir()
    _write_proxy_conftest(skewed_dir)
    skewed_conftest = skewed_dir / "conftest.py"
    skewed_conftest.write_text(
        skewed_conftest.read_text(encoding="utf-8")
        + "\n"
        + "def pytest_collection_modifyitems(items):\n"
        + "    items[:] = [\n"
        + "        it for it in items\n"
        + "        if it.nodeid.endswith('[asyncio-cold]') or it.nodeid.endswith('[trio-warm]')\n"
        + "    ]\n",
        encoding="utf-8",
    )
    (skewed_dir / "test_cold_warm.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.parametrize(\n"
        "    'val',\n"
        "    [pytest.param(1, id='cold'), pytest.param(1, id='warm')],\n"
        ")\n"
        "async def test_equal_val(val: int) -> None:\n"
        "    assert val == 1\n",
        encoding="utf-8",
    )
    proc_skewed = _run_pytest_on(skewed_dir)
    assert proc_skewed.returncode != 0
    assert "mismatched backend rows" in proc_skewed.stdout + proc_skewed.stderr

    stacked_dir = tmp_path / "stacked_ok"
    stacked_dir.mkdir()
    _write_proxy_conftest(stacked_dir)
    (stacked_dir / "test_stacked.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.parametrize('a', [pytest.param(1, id='cold'), pytest.param(1, id='warm')])\n"
        "@pytest.mark.parametrize(\n"
        "    'b',\n"
        "    [\n"
        "        pytest.param('t', id='trio'),\n"
        "        pytest.param('ax', id='asyncio-x'),\n"
        "        pytest.param('c', id='cold'),\n"
        "        pytest.param('w', id='warm'),\n"
        "    ],\n"
        ")\n"
        "async def test_stacked(a: int, b: str) -> None:\n"
        "    assert a == 1 and b\n",
        encoding="utf-8",
    )
    proc_stacked = _run_pytest_on(stacked_dir)
    assert proc_stacked.returncode == 0, f"{proc_stacked.stdout}\n{proc_stacked.stderr}"

    unrecorded_dir = tmp_path / "unrecorded_callspec"
    unrecorded_dir.mkdir()
    _write_proxy_conftest(unrecorded_dir)
    unrecorded_conftest = unrecorded_dir / "conftest.py"
    unrecorded_conftest.write_text(
        unrecorded_conftest.read_text(encoding="utf-8")
        + "\n"
        + "import copy\n\n"
        + "def pytest_itemcollected(item):\n"
        + "    if hasattr(item, 'callspec'):\n"
        + "        item.callspec = copy.copy(item.callspec)\n",
        encoding="utf-8",
    )
    (unrecorded_dir / "test_unrecorded.py").write_text(
        "async def test_copied_callspec() -> None:\n    assert True\n",
        encoding="utf-8",
    )
    proc_unrecorded = _run_pytest_on(unrecorded_dir)
    unrecorded_output = proc_unrecorded.stdout + proc_unrecorded.stderr
    assert proc_unrecorded.returncode != 0
    assert "INTERNALERROR" not in unrecorded_output
    assert "has no parameter rows recorded at generation" in unrecorded_output


_SESSION_FIXTURES_AC = (
    "import pytest\n\n"
    "@pytest.fixture(scope='session', params=['asyncio', 'cold'])\n"
    "def first(request: pytest.FixtureRequest) -> str:\n"
    "    return str(request.param)\n\n"
    "@pytest.fixture(scope='session', params=['cold', 'asyncio'])\n"
    "def second(request: pytest.FixtureRequest) -> str:\n"
    "    return str(request.param)\n\n"
    "async def test_pair(first: str, second: str) -> None:\n"
    "    assert first and second\n"
)


def test_session_fixtures_asyncio_cold_valid_product_passes(tmp_path: Path) -> None:
    """Valid full product first=[asyncio, cold], second=[cold, asyncio] passes."""
    _write_proxy_conftest(tmp_path)
    (tmp_path / "test_valid_ac.py").write_text(_SESSION_FIXTURES_AC, encoding="utf-8")
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"


def test_session_fixtures_asyncio_cold_skewed_subset_fails_mismatched_rows(
    tmp_path: Path,
) -> None:
    """Keeping only [asyncio-cold-asyncio] and [cold-asyncio-trio] fails with mismatched rows."""
    _write_proxy_conftest(tmp_path)
    conftest_path = tmp_path / "conftest.py"
    conftest_path.write_text(
        conftest_path.read_text(encoding="utf-8")
        + "\n"
        + "def pytest_collection_modifyitems(items):\n"
        + "    items[:] = [\n"
        + "        it for it in items\n"
        + "        if it.nodeid.endswith('[asyncio-cold-asyncio]')\n"
        + "        or it.nodeid.endswith('[cold-asyncio-trio]')\n"
        + "    ]\n",
        encoding="utf-8",
    )
    (tmp_path / "test_skewed_ac.py").write_text(_SESSION_FIXTURES_AC, encoding="utf-8")
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode != 0, f"{proc.stdout}\n{proc.stderr}"
    assert "mismatched backend rows" in proc.stdout + proc.stderr


def test_session_fixtures_asyncio_trio_valid_product_passes(tmp_path: Path) -> None:
    """Valid full product first=[asyncio, trio], second=[trio, asyncio] passes."""
    _write_proxy_conftest(tmp_path)
    (tmp_path / "test_valid_at.py").write_text(
        "import pytest\n\n"
        "@pytest.fixture(scope='session', params=['asyncio', 'trio'])\n"
        "def first(request: pytest.FixtureRequest) -> str:\n"
        "    return str(request.param)\n\n"
        "@pytest.fixture(scope='session', params=['trio', 'asyncio'])\n"
        "def second(request: pytest.FixtureRequest) -> str:\n"
        "    return str(request.param)\n\n"
        "async def test_pair(first: str, second: str) -> None:\n"
        "    assert first and second\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"


def test_session_fixtures_backend_matching_skewed_subset_fails_mismatched_rows(
    tmp_path: Path,
) -> None:
    """Keeping only [asyncio-a-asyncio] and [trio-a-trio] fails with mismatched backend rows."""
    _write_proxy_conftest(tmp_path)
    conftest_path = tmp_path / "conftest.py"
    conftest_path.write_text(
        conftest_path.read_text(encoding="utf-8")
        + "\n"
        + "def pytest_collection_modifyitems(items):\n"
        + "    items[:] = [\n"
        + "        it for it in items\n"
        + "        if it.nodeid.endswith('[asyncio-a-asyncio]')\n"
        + "        or it.nodeid.endswith('[trio-a-trio]')\n"
        + "    ]\n",
        encoding="utf-8",
    )
    (tmp_path / "test_skewed_at.py").write_text(
        "import pytest\n\n"
        "@pytest.fixture(scope='session', params=['asyncio', 'trio'])\n"
        "def first(request: pytest.FixtureRequest) -> str:\n"
        "    return str(request.param)\n\n"
        "@pytest.fixture(scope='session', params=['a', 'b'])\n"
        "def second(request: pytest.FixtureRequest) -> str:\n"
        "    return str(request.param)\n\n"
        "async def test_pair(first: str, second: str) -> None:\n"
        "    assert first and second\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode != 0, f"{proc.stdout}\n{proc.stderr}"
    assert "mismatched backend rows" in proc.stdout + proc.stderr


def test_hidden_param_session_and_function_skew_fails_mismatched_rows(tmp_path: Path) -> None:
    """Skew across session fixture + function parametrize with HIDDEN_PARAM fails."""
    _write_proxy_conftest(tmp_path)
    conftest_path = tmp_path / "conftest.py"
    conftest_path.write_text(
        conftest_path.read_text(encoding="utf-8")
        + "\n"
        + "def pytest_collection_modifyitems(items):\n"
        + "    keep = {('asyncio', 'show', 'hide'), ('trio', 'hide', 'show')}\n"
        + "    items[:] = [\n"
        + "        it for it in items\n"
        + "        if (\n"
        + "            it.callspec.params['anyio_backend'],\n"
        + "            it.callspec.params['first'],\n"
        + "            it.callspec.params['second'],\n"
        + "        ) in keep\n"
        + "    ]\n",
        encoding="utf-8",
    )
    (tmp_path / "test_hidden_skew_1.py").write_text(
        "import pytest\n\n"
        "@pytest.fixture(\n"
        "    scope='session',\n"
        "    params=[\n"
        "        pytest.param('show', id='asyncio'),\n"
        "        pytest.param('hide', id=pytest.HIDDEN_PARAM),\n"
        "    ],\n"
        ")\n"
        "def first(request: pytest.FixtureRequest) -> str:\n"
        "    return str(request.param)\n\n"
        "@pytest.mark.parametrize(\n"
        "    'second',\n"
        "    [\n"
        "        pytest.param('show', id='asyncio'),\n"
        "        pytest.param('hide', id=pytest.HIDDEN_PARAM),\n"
        "    ],\n"
        ")\n"
        "async def test_pair(first: str, second: str) -> None:\n"
        "    assert first and second\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode != 0, f"{proc.stdout}\n{proc.stderr}"
    assert "mismatched backend rows" in proc.stdout + proc.stderr


def test_hidden_param_stacked_parametrize_skew_fails_mismatched_rows(tmp_path: Path) -> None:
    """Skew across two stacked parametrize marks with HIDDEN_PARAM fails."""
    _write_proxy_conftest(tmp_path)
    conftest_path = tmp_path / "conftest.py"
    conftest_path.write_text(
        conftest_path.read_text(encoding="utf-8")
        + "\n"
        + "def pytest_collection_modifyitems(items):\n"
        + "    keep = {('asyncio', 1, 10), ('trio', 2, 20)}\n"
        + "    items[:] = [\n"
        + "        it for it in items\n"
        + "        if (\n"
        + "            it.callspec.params['anyio_backend'],\n"
        + "            it.callspec.params['a'],\n"
        + "            it.callspec.params['b'],\n"
        + "        ) in keep\n"
        + "    ]\n",
        encoding="utf-8",
    )
    (tmp_path / "test_hidden_skew_2.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.parametrize(\n"
        "    'a',\n"
        "    [pytest.param(1, id=pytest.HIDDEN_PARAM), pytest.param(2, id='same')],\n"
        ")\n"
        "@pytest.mark.parametrize(\n"
        "    'b',\n"
        "    [pytest.param(10, id='same'), pytest.param(20, id=pytest.HIDDEN_PARAM)],\n"
        ")\n"
        "async def test_stacked_hidden(a: int, b: int) -> None:\n"
        "    assert a and b\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode != 0, f"{proc.stdout}\n{proc.stderr}"
    assert "mismatched backend rows" in proc.stdout + proc.stderr


def test_hidden_param_valid_parametrize_and_session_fixture_pass(tmp_path: Path) -> None:
    """Valid parametrize and session fixture rows using pytest.HIDDEN_PARAM pass."""
    param_dir = tmp_path / "hidden_param_ok"
    param_dir.mkdir()
    _write_proxy_conftest(param_dir)
    (param_dir / "test_hidden_param_ok.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.parametrize(\n"
        "    'v',\n"
        "    [pytest.param(0, id=pytest.HIDDEN_PARAM), pytest.param(1, id='visible')],\n"
        ")\n"
        "async def test_hidden_param(v: int) -> None:\n"
        "    assert v in {0, 1}\n",
        encoding="utf-8",
    )
    proc_param = _run_pytest_on(param_dir)
    assert proc_param.returncode == 0, f"{proc_param.stdout}\n{proc_param.stderr}"

    fixture_dir = tmp_path / "hidden_fixture_ok"
    fixture_dir.mkdir()
    _write_proxy_conftest(fixture_dir)
    (fixture_dir / "test_hidden_fixture_ok.py").write_text(
        "import pytest\n\n"
        "@pytest.fixture(\n"
        "    scope='session',\n"
        "    params=[\n"
        "        pytest.param('h', id=pytest.HIDDEN_PARAM),\n"
        "        pytest.param('v', id='visible'),\n"
        "    ],\n"
        ")\n"
        "def mode(request: pytest.FixtureRequest) -> str:\n"
        "    return str(request.param)\n\n"
        "async def test_hidden_fixture(mode: str) -> None:\n"
        "    assert mode in {'h', 'v'}\n",
        encoding="utf-8",
    )
    proc_fixture = _run_pytest_on(fixture_dir)
    assert proc_fixture.returncode == 0, f"{proc_fixture.stdout}\n{proc_fixture.stderr}"


def test_module_pytest_generate_tests_valid_passes_and_skewed_fails(tmp_path: Path) -> None:
    """Module-level pytest_generate_tests with duplicate values passes full and fails skewed."""
    gen_test_source = (
        "import pytest\n\n"
        "def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:\n"
        "    if 'v' in metafunc.fixturenames:\n"
        "        metafunc.parametrize('v', [1, 1, 2])\n\n"
        "async def test_generated(v: int) -> None:\n"
        "    assert v in {1, 2}\n"
    )

    valid_dir = tmp_path / "gen_valid"
    valid_dir.mkdir()
    _write_proxy_conftest(valid_dir)
    (valid_dir / "test_gen_valid.py").write_text(gen_test_source, encoding="utf-8")
    proc_valid = _run_pytest_on(valid_dir)
    assert proc_valid.returncode == 0, f"{proc_valid.stdout}\n{proc_valid.stderr}"

    skewed_dir = tmp_path / "gen_skewed"
    skewed_dir.mkdir()
    _write_proxy_conftest(skewed_dir)
    skewed_conftest = skewed_dir / "conftest.py"
    skewed_conftest.write_text(
        skewed_conftest.read_text(encoding="utf-8")
        + "\n"
        + "def pytest_collection_modifyitems(items):\n"
        + "    items[:] = [\n"
        + "        it for it in items\n"
        + "        if it.nodeid.endswith('[1_0-asyncio]') or it.nodeid.endswith('[1_1-trio]')\n"
        + "    ]\n",
        encoding="utf-8",
    )
    (skewed_dir / "test_gen_skewed.py").write_text(gen_test_source, encoding="utf-8")
    proc_skewed = _run_pytest_on(skewed_dir)
    assert proc_skewed.returncode != 0, f"{proc_skewed.stdout}\n{proc_skewed.stderr}"
    assert "mismatched backend rows" in proc_skewed.stdout + proc_skewed.stderr


def test_separate_generations_with_keep_duplicates_are_balanced_independently(
    tmp_path: Path,
) -> None:
    """Duplicate collections of one file balance each pytest_generate_tests generation alone."""
    dup_source = (
        "import itertools\n"
        "import pytest\n\n"
        "_COUNTER = itertools.count(1)\n\n"
        "def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:\n"
        "    if 'value' in metafunc.fixturenames:\n"
        "        metafunc.parametrize('value', [next(_COUNTER)])\n\n"
        "async def test_gen_counter(value: int) -> None:\n"
        "    assert value >= 1\n"
    )

    valid_dir = tmp_path / "dup_valid"
    valid_dir.mkdir()
    _write_proxy_conftest(valid_dir)
    valid_file = valid_dir / "test_dup.py"
    valid_file.write_text(dup_source, encoding="utf-8")
    proc_valid = _run_pytest_on(valid_file, "--keep-duplicates", str(valid_file))
    assert proc_valid.returncode == 0, f"{proc_valid.stdout}\n{proc_valid.stderr}"
    assert "4 passed" in proc_valid.stdout

    skewed_dir = tmp_path / "dup_skewed"
    skewed_dir.mkdir()
    _write_proxy_conftest(skewed_dir)
    skewed_conftest = skewed_dir / "conftest.py"
    skewed_conftest.write_text(
        skewed_conftest.read_text(encoding="utf-8")
        + "\n"
        + "def pytest_collection_modifyitems(items):\n"
        + "    keep = {('asyncio', 1), ('trio', 2)}\n"
        + "    items[:] = [\n"
        + "        it for it in items\n"
        + "        if (\n"
        + "            it.callspec.params['anyio_backend'],\n"
        + "            it.callspec.params['value'],\n"
        + "        ) in keep\n"
        + "    ]\n",
        encoding="utf-8",
    )
    skewed_file = skewed_dir / "test_dup.py"
    skewed_file.write_text(dup_source, encoding="utf-8")
    proc_skewed = _run_pytest_on(skewed_file, "--keep-duplicates", str(skewed_file))
    assert proc_skewed.returncode != 0, f"{proc_skewed.stdout}\n{proc_skewed.stderr}"
    assert "unbalanced backend counts" in proc_skewed.stdout + proc_skewed.stderr


def test_metafunc_parametrize_anyio_backend_name_skew_fails_mismatched_rows(
    tmp_path: Path,
) -> None:
    """Parametrizing anyio_backend_name indirectly cannot hide a backend row skew."""
    _write_proxy_conftest(tmp_path)
    conftest_path = tmp_path / "conftest.py"
    conftest_path.write_text(
        conftest_path.read_text(encoding="utf-8")
        + "\n"
        + "def pytest_collection_modifyitems(items):\n"
        + "    items[:] = [\n"
        + "        it for it in items\n"
        + "        if it.nodeid.endswith('[a-asyncio]') or it.nodeid.endswith('[b-trio]')\n"
        + "    ]\n",
        encoding="utf-8",
    )
    (tmp_path / "test_backend_name_param.py").write_text(
        "import pytest\n\n"
        "def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:\n"
        "    if 'anyio_backend_name' in metafunc.fixturenames:\n"
        "        metafunc.parametrize('anyio_backend_name', ['a', 'b'], indirect=True)\n\n"
        "async def test_uses_name(anyio_backend_name: str) -> None:\n"
        "    assert anyio_backend_name in {'asyncio', 'trio'}\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode != 0, f"{proc.stdout}\n{proc.stderr}"
    assert "mismatched backend rows" in proc.stdout + proc.stderr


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


def test_module_retained_unawaited_coroutine_fails_suite(tmp_path: Path) -> None:
    """An un-awaited coroutine retained in module state still fails the pytest session."""
    _write_proxy_conftest(tmp_path)
    (tmp_path / "test_leaked_coro.py").write_text(
        "LEAKED: list[object] = []\n\n"
        "async def _retained_coro() -> int:\n"
        "    return 1\n\n"
        "def test_retains_coroutine() -> None:\n"
        "    LEAKED.append(_retained_coro())\n",
        encoding="utf-8",
    )
    proc = _run_pytest_on(tmp_path)
    assert proc.returncode != 0
    output = proc.stdout + proc.stderr
    assert "_retained_coro" in output
    assert "un-awaited coroutine" in output


def test_create_task_group_allowed_only_in_hold_lease_site() -> None:
    """Only `_hold_lease.py` owns one `create_task_group`; other `src/` has 0."""
    violations = find_disallowed_create_task_group_calls(_repo_python_files())
    assert violations == []
    calls, _ = _find_create_task_group_nodes(HOLD_LEASE_MODULE)
    assert len(calls) == 1, calls


def test_create_task_group_ast_scan_positive_and_negative_controls(tmp_path: Path) -> None:
    """Positive and negative controls (N9, N9(4)) for the narrowed `create_task_group` AST rule."""
    src_dir = tmp_path / "src" / "pkg"
    tests_dir = tmp_path / "tests"
    src_dir.mkdir(parents=True)
    tests_dir.mkdir(parents=True)
    forbidden_roots = (tmp_path / "src",)
    allowed_hold = src_dir / "_hold_lease.py"
    allowed_paths = frozenset({allowed_hold.resolve()})

    # Allowed hold module: exactly one site passes.
    allowed_hold.write_text(
        "import anyio\n\nasync def enter() -> object:\n    return anyio.create_task_group()\n",
        encoding="utf-8",
    )
    assert (
        find_disallowed_create_task_group_calls(
            [allowed_hold],
            forbidden_roots=forbidden_roots,
            allowed_library_paths=allowed_paths,
        )
        == []
    )

    # Positive controls inside allowed hold module (N9(4)): 0 calls, a second direct call,
    # or a second aliased call must all fail.
    hold_bad_snippets = (
        "import anyio\n\ndef empty() -> None:\n    pass\n",
        (
            "import anyio\n\n"
            "def two_direct() -> tuple[object, object]:\n"
            "    return anyio.create_task_group(), anyio.create_task_group()\n"
        ),
        (
            "import anyio\n"
            "from anyio import create_task_group as make_tg\n\n"
            "def direct_plus_aliased() -> tuple[object, object]:\n"
            "    return anyio.create_task_group(), make_tg()\n"
        ),
        (
            "import anyio\n"
            "import anyio as aio\n\n"
            "def direct_plus_module_alias() -> tuple[object, object]:\n"
            "    return anyio.create_task_group(), aio.create_task_group()\n"
        ),
    )
    for snippet in hold_bad_snippets:
        allowed_hold.write_text(snippet, encoding="utf-8")
        violations = find_disallowed_create_task_group_calls(
            [allowed_hold],
            forbidden_roots=forbidden_roots,
            allowed_library_paths=allowed_paths,
        )
        assert len(violations) == 1, (snippet, violations)
        assert "expected exactly 1 anyio.create_task_group call site(s)" in violations[0]

    # Positive controls in other src/ modules: every form (including `async with`) is forbidden.
    src_snippets = (
        "import anyio\nanyio.create_task_group()\n",
        (
            "import anyio\n"
            "async def f() -> None:\n"
            "    async with anyio.create_task_group():\n"
            "        pass\n"
        ),
        "import anyio.abc\nanyio.create_task_group()\n",
        "import anyio as aio\naio.create_task_group()\n",
        "from anyio import create_task_group as make_tg\nmake_tg()\n",
        "from anyio._core._tasks import create_task_group\ncreate_task_group()\n",
    )
    for index, snippet in enumerate(src_snippets):
        candidate = src_dir / f"bad_src_{index}.py"
        candidate.write_text(snippet, encoding="utf-8")
        violations = find_disallowed_create_task_group_calls(
            [candidate],
            forbidden_roots=forbidden_roots,
            allowed_library_paths=allowed_paths,
        )
        assert len(violations) == 1, (snippet, violations)
        assert "disallowed anyio.create_task_group call in library code" in violations[0]

    # Positive controls in tests/: calls outside `async with` are forbidden.
    test_bad_snippets = (
        "import anyio\ntg = anyio.create_task_group()\n",
        "from anyio import create_task_group as make_tg\ntg = make_tg()\n",
        "import anyio\nwith anyio.create_task_group():\n    pass\n",
        (
            "import anyio\n"
            "async def f(stack: object) -> None:\n"
            "    await stack.enter_async_context(anyio.create_task_group())\n"
        ),
    )
    for index, snippet in enumerate(test_bad_snippets):
        candidate = tests_dir / f"test_bad_{index}.py"
        candidate.write_text(snippet, encoding="utf-8")
        violations = find_disallowed_create_task_group_calls(
            [candidate],
            forbidden_roots=forbidden_roots,
            allowed_library_paths=allowed_paths,
        )
        assert len(violations) == 1, (snippet, violations)
        assert "anyio.create_task_group call outside async with" in violations[0]

    # Negative controls in tests/: plain and multi-context `async with` pass.
    test_good = tests_dir / "test_good.py"
    test_good.write_text(
        "import anyio\n\n"
        "async def f(client: object) -> None:\n"
        "    async with anyio.create_task_group() as tg:\n"
        "        assert tg is not None\n"
        "    async with client, anyio.create_task_group() as tg2:\n"
        "        assert tg2 is not None\n",
        encoding="utf-8",
    )
    assert (
        find_disallowed_create_task_group_calls(
            [test_good],
            forbidden_roots=forbidden_roots,
            allowed_library_paths=allowed_paths,
        )
        == []
    )
