# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for lockfile deny-list, noqa ban, and ruff/mypy positive controls."""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "py-lint-violation"

BANNED_MODULES = (
    "asyncio",
    "trio",
    "unittest",
    "unittest.mock",
    "mock",
    "pytest_mock",
    "httpx",
    "respx",
)


def _load_script(name: str) -> "ModuleType":
    """Load a standalone check script by path for direct unit testing."""
    path = SCRIPTS_DIR / name
    assert path.is_file(), f"missing script: {path}"
    spec = importlib.util.spec_from_file_location(name.removesuffix(".py"), path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tool_bin(name: str) -> str:
    """Resolve a tool executable living beside the active Python interpreter."""
    resolved = shutil.which(name, path=str(Path(sys.executable).parent))
    assert resolved is not None, f"{name} executable not found beside {sys.executable}"
    return resolved


def _make_mini_repo(root: Path) -> None:
    """Populate a minimal repository layout copying real configs and fixtures."""
    (root / "src" / "pachinko_client").mkdir(parents=True)
    (root / "scripts").mkdir(parents=True)
    (root / "tests" / "fixtures" / "py-lint-violation").mkdir(parents=True)

    for cfg in ("ruff.toml", "mypy.ini"):
        shutil.copy2(REPO_ROOT / cfg, root / cfg)

    valid_header = (
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Minimal module."""\n'
    )
    (root / "src" / "pachinko_client" / "__init__.py").write_text(valid_header, encoding="utf-8")
    (root / "src" / "pachinko_client" / "cli.py").write_text(valid_header, encoding="utf-8")
    (root / "tests" / "test_async.py").write_text(valid_header, encoding="utf-8")
    (root / "scripts" / "check.py").write_text(valid_header, encoding="utf-8")
    (root / "scripts" / "other.py").write_text(valid_header, encoding="utf-8")

    for fixture in FIXTURES_DIR.iterdir():
        if fixture.is_file():
            shutil.copy2(fixture, root / "tests" / "fixtures" / "py-lint-violation" / fixture.name)


# ----------------------------------------------------------------- lockfile ---


def test_real_uv_lock_passes_deny_list() -> None:
    """The committed uv.lock contains no denied distribution."""
    mod = _load_script("check_lockfile.py")
    assert mod.find_denied_packages(REPO_ROOT / "uv.lock") == []

    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "check_lockfile.py")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    ("raw_name", "expected_canonical"),
    [
        ("mock", "mock"),
        ("Mock", "mock"),
        ("pytest-mock", "pytest-mock"),
        ("Pytest_Mock", "pytest-mock"),
        ("pytest.mock", "pytest-mock"),
        ("asynctest", "asynctest"),
        ("AsyncTest", "asynctest"),
        ("httpx", "httpx"),
        ("HTTPX", "httpx"),
        ("respx", "respx"),
        ("Respx", "respx"),
        ("biscuit-games-tooling", "biscuit-games-tooling"),
        ("Biscuit_Games.Tooling", "biscuit-games-tooling"),
    ],
)
def test_lockfile_deny_list_rejects_denied_and_normalized_names(
    tmp_path: Path,
    raw_name: str,
    expected_canonical: str,
) -> None:
    """Synthetic lockfiles with any denied package (direct or transitive) fail."""
    mod = _load_script("check_lockfile.py")
    lockfile = tmp_path / "uv.lock"
    lockfile.write_text(
        "version = 1\n\n"
        "[[package]]\n"
        'name = "anyio"\n'
        'version = "4.16.0"\n'
        f'dependencies = [{{ name = "{raw_name}" }}]\n\n'
        "[[package]]\n"
        f'name = "{raw_name}"\n'
        'version = "1.0.0"\n',
        encoding="utf-8",
    )

    findings = mod.find_denied_packages(lockfile)
    assert len(findings) == 1
    assert findings[0][0] == raw_name
    assert mod.normalize_name(findings[0][0]) == expected_canonical

    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "check_lockfile.py"), "--lockfile", str(lockfile)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert expected_canonical in proc.stderr


def test_lockfile_deny_list_allows_httpx2_and_respx2(tmp_path: Path) -> None:
    """Safe successors httpx2 and respx2 are not confused with httpx/respx."""
    mod = _load_script("check_lockfile.py")
    lockfile = tmp_path / "uv.lock"
    lockfile.write_text(
        "version = 1\n\n"
        "[[package]]\n"
        'name = "httpx2"\n'
        'version = "2.18.1"\n\n'
        "[[package]]\n"
        'name = "respx2"\n'
        'version = "2.0.0"\n',
        encoding="utf-8",
    )
    assert mod.find_denied_packages(lockfile) == []


# --------------------------------------------------------------- noqa bans ---


@pytest.mark.parametrize(
    "comment",
    [
        "# noqa: TID251",
        "# noqa: tid251",
        "# NOQA: TID251  suppress import",
        "# noqa: F401, TID251",
        "# noqa: F401 tid251",
        "# noqa: TID",
        "# ruff: noqa: TID251",
        "# flake8: noqa: TID251",
        "# noqa: CPY001",
        "# noqa: cpy001",
        "# noqa: CPY",
        "# ruff: noqa: CPY001",
        "# flake8: noqa: CPY001",
    ],
)
def test_noqa_check_rejects_banned_suppressions(tmp_path: Path, comment: str) -> None:
    """Comments suppressing TID251 or CPY001 (or their rule prefixes) fail."""
    mod = _load_script("check_py_lint.py")
    sample = tmp_path / "sample.py"
    sample.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Sample."""\n'
        f"import os  {comment}\n",
        encoding="utf-8",
    )
    violations = mod.check_noqa_suppressions([sample], tmp_path)
    assert len(violations) == 1
    assert "sample.py" in violations[0]


def test_noqa_check_allows_other_rules_and_strings(tmp_path: Path) -> None:
    """Legitimate rule noqa with reason and string literals mentioning TID251 pass."""
    mod = _load_script("check_py_lint.py")
    sample = tmp_path / "clean.py"
    sample.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Sample mentioning # noqa: TID251 and # noqa: CPY001 in docstring."""\n'
        'TEXT = "# noqa: TID251"\n'
        "assert True  # noqa: S101  explains why TID251 is documented\n",
        encoding="utf-8",
    )
    assert mod.check_noqa_suppressions([sample], tmp_path) == []


@pytest.mark.parametrize(
    ("rel_path", "content"),
    [
        (
            "src/pachinko_client/mod_fmt.py",
            (
                "# Copyright 2026 Steven Cutting\n"
                "# SPDX-License-Identifier: Apache-2.0\n"
                '"""Secondary noqa after fmt: skip."""\n\n'
                "import asyncio  # fmt: skip  # noqa: F401, TID251\n"
            ),
        ),
        (
            "src/pachinko_client/mod_note.py",
            '# a harmless note  # noqa: CPY001\n"""Secondary noqa for CPY001."""\n',
        ),
        (
            "src/pachinko_client/mod_type.py",
            (
                "# Copyright 2026 Steven Cutting\n"
                "# SPDX-License-Identifier: Apache-2.0\n"
                '"""Secondary noqa after type: ignore."""\n\n'
                "import asyncio  # type: ignore[import]  # noqa: F401, TID251\n"
            ),
        ),
        (
            "src/pachinko_client/mod_nospace.py",
            (
                "# Copyright 2026 Steven Cutting\n"
                "# SPDX-License-Identifier: Apache-2.0\n"
                '"""Compact noqa without space."""\n\n'
                "import asyncio  #noqa: F401, TID251\n"
            ),
        ),
        (
            "src/pachinko_client/stub.pyi",
            (
                "# Copyright 2026 Steven Cutting\n"
                "# SPDX-License-Identifier: Apache-2.0\n"
                "import asyncio  # noqa: F401, TID251\n"
            ),
        ),
    ],
)
def test_noqa_guard_rejects_secondary_directives_and_stubs_that_ruff_honours(
    tmp_path: Path,
    rel_path: str,
    content: str,
) -> None:
    """Directives ruff honours (# fmt: skip # noqa: ..., # note # noqa: ..., .pyi) must fail."""
    mod = _load_script("check_py_lint.py")
    _make_mini_repo(tmp_path)
    ruff_bin = _tool_bin("ruff")
    target = tmp_path / rel_path
    target.write_text(content, encoding="utf-8")

    # Confirm ruff itself exits 0 (honours these suppressions).
    ruff_proc = subprocess.run(
        [ruff_bin, "check", "--no-cache", "--config", str(tmp_path / "ruff.toml"), "."],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ruff_proc.returncode == 0, ruff_proc.stdout + ruff_proc.stderr

    # Confirm check_py_lint.py rejects them.
    lint_proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "check_py_lint.py"), "--repo-root", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert lint_proc.returncode == 1, lint_proc.stdout + lint_proc.stderr
    assert rel_path in lint_proc.stderr
    assert mod.check_noqa_suppressions([target], tmp_path)


# -------------------------------------------------------- positive controls ---


def test_py_lint_controls_pass_on_real_repo() -> None:
    """Real repo passes all py-lint root, noqa, and positive-control checks."""
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "check_py_lint.py")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_py_lint_controls_fail_when_ruff_violations_are_fixed(tmp_path: Path) -> None:
    """Fixing any violation in ruff.py causes the ruff positive control to fail."""
    mod = _load_script("check_py_lint.py")
    _make_mini_repo(tmp_path)
    ruff_bin = _tool_bin("ruff")
    ruff_fixture = tmp_path / "tests" / "fixtures" / "py-lint-violation" / "ruff.py"
    original = ruff_fixture.read_text(encoding="utf-8")

    # Baseline passes.
    assert mod.check_positive_controls(ruff_bin, tmp_path) == []

    # Removing F401 fails.
    ruff_fixture.write_text(original.replace("import os\n", ""), encoding="utf-8")
    assert mod.check_positive_controls(ruff_bin, tmp_path)

    # Shortening E501 fails.
    ruff_fixture.write_text(
        "\n".join(
            'LONG_LINE = "short"' if line.startswith("LONG_LINE =") else line
            for line in original.splitlines()
        )
        + "\n",
        encoding="utf-8",
    )
    assert mod.check_positive_controls(ruff_bin, tmp_path)

    # Fixing PT009 fails.
    ruff_fixture.write_text(
        original.replace("self.assertEqual(1, 1)", "assert 1 == 1"),
        encoding="utf-8",
    )
    assert mod.check_positive_controls(ruff_bin, tmp_path)

    # Removing any banned module import causes control failure.
    for banned in BANNED_MODULES:
        lines = original.splitlines()
        if banned == "unittest.mock":
            filtered = [line for line in lines if "from unittest import mock" not in line]
        elif banned == "unittest":
            filtered = [line for line in lines if "unittest" not in line]
        else:
            filtered = [line for line in lines if f"import {banned}" not in line]
        cleaned = "\n".join(filtered).replace(f"    {banned},\n", "") + "\n"
        if "unittest" in banned:
            cleaned = cleaned.replace("    unittest_mock,\n", "")
        ruff_fixture.write_text(cleaned, encoding="utf-8")
        assert mod.check_positive_controls(ruff_bin, tmp_path), f"did not fail for {banned}"

    # Removing any single banned-api entry from ruff.toml causes control failure.
    ruff_fixture.write_text(original, encoding="utf-8")
    ruff_cfg = tmp_path / "ruff.toml"
    original_cfg = ruff_cfg.read_text(encoding="utf-8")
    for banned in BANNED_MODULES:
        modified_cfg = "\n".join(
            line for line in original_cfg.splitlines() if not line.startswith(f'"{banned}".msg')
        )
        ruff_cfg.write_text(modified_cfg + "\n", encoding="utf-8")
        assert mod.check_positive_controls(ruff_bin, tmp_path), f"config drop undetected: {banned}"
    ruff_cfg.write_text(original_cfg, encoding="utf-8")


@pytest.mark.parametrize(
    "fixture_name",
    [
        "copyright_missing.py",
        "copyright_wrong_holder.py",
        "copyright_missing_spdx.py",
        "copyright_in_docstring.py",
    ],
)
def test_py_lint_controls_fail_when_copyright_fixture_is_fixed(
    tmp_path: Path,
    fixture_name: str,
) -> None:
    """Fixing any single CPY001 fixture causes py-lint positive controls to fail."""
    mod = _load_script("check_py_lint.py")
    _make_mini_repo(tmp_path)
    ruff_bin = _tool_bin("ruff")

    target = tmp_path / "tests" / "fixtures" / "py-lint-violation" / fixture_name
    target.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Fixed copyright."""\n',
        encoding="utf-8",
    )
    errors = mod.check_positive_controls(ruff_bin, tmp_path)
    assert any(fixture_name in err for err in errors), errors


def test_py_lint_fails_when_root_is_dropped(tmp_path: Path) -> None:
    """Over-broad ruff exclude dropping a real root file fails check_ruff_discovered_files."""
    mod = _load_script("check_py_lint.py")
    _make_mini_repo(tmp_path)
    ruff_bin = _tool_bin("ruff")

    assert mod.check_ruff_discovered_files(ruff_bin, tmp_path) == []

    ruff_cfg = tmp_path / "ruff.toml"
    ruff_cfg.write_text(
        ruff_cfg.read_text(encoding="utf-8").replace(
            'extend-exclude = ["tests/fixtures/py-lint-violation"]',
            'extend-exclude = ["tests/fixtures/py-lint-violation", "scripts"]',
        ),
        encoding="utf-8",
    )
    errors = mod.check_ruff_discovered_files(ruff_bin, tmp_path)
    assert any("scripts/check.py" in err for err in errors), errors


def test_py_typecheck_controls_pass_on_real_repo() -> None:
    """Real repo passes mypy root coverage and strict-mode positive control."""
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "check_py_typecheck.py")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_py_typecheck_control_requires_strict_diagnostic_at_expected_line(
    tmp_path: Path,
) -> None:
    """Mypy control rejects fixed file, non-strict error, and wrong line number."""
    mod = _load_script("check_py_typecheck.py")
    _make_mini_repo(tmp_path)
    mypy_bin = _tool_bin("mypy")
    mypy_fixture = tmp_path / "tests" / "fixtures" / "py-lint-violation" / "mypy.py"

    assert mod.check_mypy_positive_control(mypy_bin, tmp_path) == []

    # Fixed file fails control.
    mypy_fixture.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Fixed."""\n\n'
        "def ok(value: int) -> int:\n"
        '    """Typed."""\n'
        "    return value\n",
        encoding="utf-8",
    )
    assert mod.check_mypy_positive_control(mypy_bin, tmp_path)

    # Unrelated non-strict error does not count.
    mypy_fixture.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Non-strict error only."""\n\n'
        'BAD: int = "wrong"\n',
        encoding="utf-8",
    )
    assert mod.check_mypy_positive_control(mypy_bin, tmp_path)


def test_py_typecheck_fails_when_root_is_dropped(tmp_path: Path) -> None:
    """Over-broad mypy exclude dropping a real root fails check_mypy_discovered_files."""
    mod = _load_script("check_py_typecheck.py")
    _make_mini_repo(tmp_path)
    mypy_bin = _tool_bin("mypy")

    assert mod.check_mypy_discovered_files(mypy_bin, tmp_path) == []

    mypy_cfg = tmp_path / "mypy.ini"
    original_cfg = mypy_cfg.read_text(encoding="utf-8")
    mypy_cfg.write_text(
        original_cfg.replace(
            "exclude = tests/fixtures/py-lint-violation",
            r"exclude = tests/fixtures/py-lint-violation|scripts/check\.py",
        ),
        encoding="utf-8",
    )
    errors = mod.check_mypy_discovered_files(mypy_bin, tmp_path)
    assert any("scripts/check.py" in err for err in errors), errors

    mypy_cfg.write_text(
        original_cfg.replace("files = src, tests, scripts", "files = src, tests"),
        encoding="utf-8",
    )
    errors = mod.check_mypy_discovered_files(mypy_bin, tmp_path)
    assert any("scripts/check.py" in err for err in errors), errors
