# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for Allium specification gate (`just spec-gate`), prek hook, and in-process checks."""

import importlib.metadata
import importlib.util
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

import alliumpy
import pytest
from packaging.requirements import Requirement
from packaging.version import Version

from git_helpers import isolated_git_env, run_git

if TYPE_CHECKING:
    from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
SPECS_DIR = REPO_ROOT / "docs" / "specs"
DECISIONS_DIR = REPO_ROOT / "docs" / "decisions"

MIN_ALLIUMPY_VERSION = Version("3.6.1.post1")
GATE_EXIT_PASS = 0
GATE_EXIT_FAIL = 1
GATE_EXIT_EMPTY = 2

VALID_SPEC = """\
-- allium: 3

entity Item {
    name: String
}

actor User {
    identified_by: true
}

surface ItemView {
    facing u: User
    context item: Item

    exposes:
        item.name
}
"""

WARNING_SPEC = """\
-- allium: 3

external entity Placeholder {}
"""

FINDING_SPEC = """\
-- allium: 3

entity Item {
    status: pending | done

    transitions status {
        pending -> done
        terminal: done
    }
}

actor Operator {
    identified_by: true
}

surface ItemSurface {
    facing operator: Operator

    exposes:
        Item

    provides:
        CreateItem(operator)
}

rule CreateItem {
    when: CreateItem(operator)
    ensures: Item.created(status: pending)
}

rule FinishItem {
    when: FinishRequested(item)
    requires: item.status = pending
    ensures: item.status = done
}
"""

INFO_ONLY_SPEC = """\
-- allium: 3

entity Item {
    name: String
    extra: String
}

actor User {
    identified_by: true
}

surface ItemView {
    facing u: User
    context item: Item

    exposes:
        item.name
}
"""

SYNTAX_ERROR_SPEC = """\
-- allium: 3

entity Broken {
"""


def _load_spec_gate() -> "ModuleType":
    """Load `scripts/spec_gate.py` without mutating `sys.path`."""
    path = SCRIPTS_DIR / "spec_gate.py"
    assert path.is_file(), f"missing script: {path}"
    spec = importlib.util.spec_from_file_location("spec_gate", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["spec_gate"] = module
    spec.loader.exec_module(module)
    return module


def _just_bin() -> str:
    """Resolve `just` on PATH or in `~/.local/bin`."""
    search_path = os.pathsep.join(
        part for part in (os.environ.get("PATH", ""), str(Path.home() / ".local" / "bin")) if part
    )
    resolved = shutil.which("just", path=search_path)
    assert resolved is not None, "just executable not found on PATH or in ~/.local/bin"
    return resolved


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return an isolated offline environment without ambient virtualenv or CI overrides."""
    env = isolated_git_env(extra, strip_virtual_env=True)
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    env.pop("GITHUB_ACTIONS", None)
    env["UV_OFFLINE"] = "1"
    if extra is not None:
        env.update(extra)
    return env


def _run_just_spec_gate(
    *args: str,
    cwd: Path = REPO_ROOT,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Invoke `just spec-gate` offline without a shell."""
    just_bin = _just_bin()
    base_path = os.environ.get("PATH", "")
    path_env = (
        f"{Path(just_bin).parent}{os.pathsep}{base_path}"
        if base_path
        else str(Path(just_bin).parent)
    )
    merged_extra = {"PATH": path_env}
    if extra_env is not None:
        merged_extra.update(extra_env)
    return subprocess.run(
        [just_bin, "spec-gate", *args],
        cwd=cwd,
        env=_clean_env(merged_extra),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )


def _prek_bin() -> Path:
    candidate = Path(sys.executable).parent / "prek"
    assert candidate.is_file(), f"prek not found beside {sys.executable}"
    return candidate


def _uv_bin() -> str:
    uv = shutil.which("uv")
    assert uv is not None, "uv executable not found on PATH"
    return uv


# ------------------------------------------------------- dependency & layout ---


def test_alliumpy_is_exact_pinned_dev_dep_overlapping_typer() -> None:
    """Ensure alliumpy is exact-pinned at >=3.6.1.post1 in dev only and overlaps typer."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    runtime_reqs = [Requirement(dep) for dep in pyproject["project"]["dependencies"]]
    runtime_by_name = {req.name.lower(): req for req in runtime_reqs}
    assert "alliumpy" not in runtime_by_name
    assert "typer" in runtime_by_name

    dev_reqs = [Requirement(dep) for dep in pyproject["dependency-groups"]["dev"]]
    dev_by_name = {req.name.lower(): req for req in dev_reqs}
    assert "alliumpy" in dev_by_name

    alliumpy_specs = list(dev_by_name["alliumpy"].specifier)
    assert len(alliumpy_specs) == 1
    assert alliumpy_specs[0].operator == "=="
    pinned_ver = Version(alliumpy_specs[0].version)
    assert pinned_ver >= MIN_ALLIUMPY_VERSION
    assert Version(importlib.metadata.version("alliumpy")) == pinned_ver

    alliumpy_requires = importlib.metadata.requires("alliumpy") or []
    typer_from_alliumpy = [
        Requirement(req) for req in alliumpy_requires if Requirement(req).name.lower() == "typer"
    ]
    assert len(typer_from_alliumpy) == 1
    installed_typer = Version(importlib.metadata.version("typer"))
    assert installed_typer in runtime_by_name["typer"].specifier
    assert installed_typer in typer_from_alliumpy[0].specifier


def test_root_spec_exists_and_no_vendored_allium_skills() -> None:
    """The named root spec exists under `docs/specs/` and no Allium skills are vendored."""
    assert SPECS_DIR.is_dir()
    root_spec = SPECS_DIR / "client.allium"
    assert root_spec.is_file()
    assert root_spec.read_text(encoding="utf-8").startswith("-- allium: 3")

    for skill_dir in (
        REPO_ROOT / ".claude" / "skills",
        REPO_ROOT / ".codex" / "skills",
        REPO_ROOT / ".agents" / "skills",
    ):
        if skill_dir.exists():
            assert not any("allium" in p.name.lower() for p in skill_dir.rglob("*"))

    decisions = list(DECISIONS_DIR.glob("*-allium*.md"))
    assert len(decisions) == 1
    decision_text = decisions[0].read_text(encoding="utf-8")
    assert "external entity" in decision_text
    assert "typer" in decision_text.lower()
    assert "exit" in decision_text.lower()


# ---------------------------------------------- shared threshold & Justfile ---


def test_spec_gate_and_in_process_share_single_threshold() -> None:
    """The CLI gate and in-process test share one policy threshold in `scripts/spec_gate.py`."""
    mod = _load_spec_gate()
    assert mod.SPEC_FAIL_ON == "warning"
    assert mod.SPEC_FAIL_ON_FINDINGS is True
    assert mod.failing_severities() == frozenset({"error", "warning"})
    assert mod.failing_severities("error") == frozenset({"error"})
    assert mod.failing_severities("info") == frozenset({"error", "warning", "info"})

    cmd = mod.build_gate_command(["docs/specs"], alliumpy_bin="alliumpy", output_format="text")
    assert cmd == [
        "alliumpy",
        "gate",
        "--fail-on",
        "warning",
        "--fail-on-findings",
        "--format",
        "text",
        "--",
        "docs/specs",
    ]

    justfile_text = (REPO_ROOT / "Justfile").read_text(encoding="utf-8")
    assert "scripts/spec_gate.py" in justfile_text
    assert "--fail-on" not in justfile_text
    assert "spec-gate" in justfile_text
    check_section = justfile_text.split("\ncheck:\n", maxsplit=1)[1]
    assert "spec-gate" in check_section


# ----------------------------------------------------- in-process API tests ---


def test_docs_specs_pass_in_process_gate() -> None:
    """Real `docs/specs/` passes in-process `alliumpy.check` and `alliumpy.analyse`."""
    mod = _load_spec_gate()
    check_report, analyse_report = mod.check_specs_in_process([SPECS_DIR])

    expected_files = {p.absolute() for p in SPECS_DIR.rglob("*.allium")}
    assert expected_files
    assert check_report.status == 0
    assert check_report.stderr == ""
    assert {Path(f.spec_file).absolute() for f in check_report.files} == expected_files
    assert analyse_report.status == 0
    assert analyse_report.stderr == ""
    assert {Path(f.spec_file).absolute() for f in analyse_report.files} == expected_files


def test_in_process_gate_fails_on_empty_folder(tmp_path: Path) -> None:
    """In-process gate fails on an empty spec folder just as `alliumpy gate` does."""
    mod = _load_spec_gate()
    empty_dir = tmp_path / "empty-specs"
    empty_dir.mkdir()

    with pytest.raises(mod.SpecGateError, match=r"no \.allium"):
        mod.check_specs_in_process([empty_dir])

    # Also verify raw alliumpy reports empty input via status=2 and empty files list.
    raw_report = alliumpy.check([str(empty_dir)])
    assert raw_report.status == GATE_EXIT_EMPTY
    assert raw_report.files == []


def test_in_process_gate_fails_on_unreadable_spec_file_and_dir(tmp_path: Path) -> None:
    """In-process gate fails on an unreadable spec file (even beside a valid one) and dir."""
    if os.geteuid() == 0:
        pytest.skip("root bypasses chmod 000 permission checks")

    mod = _load_spec_gate()
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    (specs_dir / "good.allium").write_text(VALID_SPEC, encoding="utf-8")
    secret = specs_dir / "unreadable.allium"
    secret.write_text(VALID_SPEC, encoding="utf-8")
    secret.chmod(0)
    try:
        with pytest.raises(mod.SpecGateError, match=r"status=1|stderr|missing"):
            mod.check_specs_in_process([specs_dir])
    finally:
        secret.chmod(0o644)

    locked_dir = tmp_path / "locked-dir"
    locked_dir.mkdir()
    (locked_dir / "inside.allium").write_text(VALID_SPEC, encoding="utf-8")
    locked_dir.chmod(0)
    try:
        with pytest.raises(mod.SpecGateError, match="cannot search"):
            mod.check_specs_in_process([locked_dir])
    finally:
        locked_dir.chmod(0o755)


def test_in_process_gate_rejects_warning_error_finding_and_allows_info(tmp_path: Path) -> None:
    """Warnings, errors, and analyse findings fail in process; info diagnostics pass."""
    mod = _load_spec_gate()

    warn_spec = tmp_path / "warn.allium"
    warn_spec.write_text(WARNING_SPEC, encoding="utf-8")
    with pytest.raises(mod.SpecGateError):
        mod.check_specs_in_process([warn_spec])

    err_spec = tmp_path / "error.allium"
    err_spec.write_text(SYNTAX_ERROR_SPEC, encoding="utf-8")
    with pytest.raises(mod.SpecGateError):
        mod.check_specs_in_process([err_spec])

    finding_spec = tmp_path / "finding.allium"
    finding_spec.write_text(FINDING_SPEC, encoding="utf-8")
    with pytest.raises(mod.SpecGateError):
        mod.check_specs_in_process([finding_spec])

    info_spec = tmp_path / "info.allium"
    info_spec.write_text(INFO_ONLY_SPEC, encoding="utf-8")
    check_report, analyse_report = mod.check_specs_in_process([info_spec])
    assert check_report.status == 0
    assert analyse_report.status == 0
    assert any(d.severity == "info" for f in check_report.files for d in f.diagnostics)


def test_in_process_gate_fails_on_allium_error(tmp_path: Path) -> None:
    """An `AlliumError` raised by `alliumpy.check` or `alliumpy.analyse` fails the check."""
    mod = _load_spec_gate()
    spec = tmp_path / "valid.allium"
    spec.write_text(VALID_SPEC, encoding="utf-8")

    def _boom_check(paths: list[str]) -> alliumpy.Report:
        del paths
        msg = "synthetic checker panic"
        raise alliumpy.AlliumError(msg)

    def _boom_analyse(paths: list[str]) -> alliumpy.Report:
        del paths
        msg = "synthetic analyser panic"
        raise alliumpy.AlliumError(msg)

    with pytest.raises(alliumpy.AlliumError, match="synthetic checker panic"):
        mod.check_specs_in_process([spec], check_fn=_boom_check)

    with pytest.raises(alliumpy.AlliumError, match="synthetic analyser panic"):
        mod.check_specs_in_process([spec], analyse_fn=_boom_analyse)


def test_evaluate_reports_catches_missing_files_and_report_failures(tmp_path: Path) -> None:
    """`evaluate_reports` inspects stderr, status, and file coverage before diagnostics."""
    mod = _load_spec_gate()
    spec_a = tmp_path / "a.allium"
    spec_b = tmp_path / "b.allium"
    spec_a.write_text(VALID_SPEC, encoding="utf-8")
    spec_b.write_text(VALID_SPEC, encoding="utf-8")

    real_a = alliumpy.check([str(spec_a)])
    real_both = alliumpy.check([str(spec_a), str(spec_b)])

    missing_errors = mod.evaluate_reports({spec_a, spec_b}, real_a, real_both)
    assert any("missing" in err for err in missing_errors)

    assert mod.evaluate_reports({spec_a, spec_b}, real_both, real_both) == []


# ----------------------------------------------------------- CLI `just` tests ---


def test_just_spec_gate_runs_on_default_and_optional_paths(tmp_path: Path) -> None:
    """`just spec-gate` runs offline over `docs/specs/` by default and accepts optional paths."""
    default_proc = _run_just_spec_gate()
    assert default_proc.returncode == GATE_EXIT_PASS, default_proc.stdout + default_proc.stderr
    assert "alliumpy gate:" in default_proc.stdout
    assert "passed" in default_proc.stdout
    assert "::" not in default_proc.stdout

    spec = tmp_path / "dir with spaces" / "good spec.allium"
    spec.parent.mkdir()
    spec.write_text(VALID_SPEC, encoding="utf-8")
    opt_proc = _run_just_spec_gate(str(spec))
    assert opt_proc.returncode == GATE_EXIT_PASS, opt_proc.stdout + opt_proc.stderr
    assert "1 files" in opt_proc.stdout

    mod = _load_spec_gate()
    check_report, analyse_report = mod.check_specs_in_process([spec.parent])
    assert check_report.status == 0
    assert analyse_report.status == 0


def test_just_spec_gate_preserves_exit_2_on_empty_folder(tmp_path: Path) -> None:
    """`just spec-gate` does not mask alliumpy's exit code 2 when no `.allium` files exist."""
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    proc = _run_just_spec_gate(str(empty_dir))
    assert proc.returncode == GATE_EXIT_EMPTY, proc.stdout + proc.stderr
    assert "No .allium files found" in (proc.stdout + proc.stderr)


def test_just_spec_gate_fails_on_warning_finding_unreadable_and_passes_info(
    tmp_path: Path,
) -> None:
    """`just spec-gate` fails on warnings, findings, and unreadable specs, and passes info."""
    warn_spec = tmp_path / "warn.allium"
    warn_spec.write_text(WARNING_SPEC, encoding="utf-8")
    warn_proc = _run_just_spec_gate(str(warn_spec))
    assert warn_proc.returncode == GATE_EXIT_FAIL
    assert "warning:" in warn_proc.stdout
    assert "failed" in warn_proc.stdout

    finding_spec = tmp_path / "finding.allium"
    finding_spec.write_text(FINDING_SPEC, encoding="utf-8")
    finding_proc = _run_just_spec_gate(str(finding_spec))
    assert finding_proc.returncode == GATE_EXIT_FAIL
    assert "finding unreachable_trigger" in finding_proc.stdout
    assert "failed" in finding_proc.stdout

    info_spec = tmp_path / "info.allium"
    info_spec.write_text(INFO_ONLY_SPEC, encoding="utf-8")
    info_proc = _run_just_spec_gate(str(info_spec))
    assert info_proc.returncode == GATE_EXIT_PASS, info_proc.stdout + info_proc.stderr
    assert "info:" in info_proc.stdout
    assert "passed" in info_proc.stdout

    if os.geteuid() != 0:
        unreadable = tmp_path / "secret.allium"
        unreadable.write_text(VALID_SPEC, encoding="utf-8")
        unreadable.chmod(0)
        try:
            unreadable_proc = _run_just_spec_gate(str(unreadable))
            assert unreadable_proc.returncode == GATE_EXIT_FAIL
            assert "1 unreadable: failed" in unreadable_proc.stdout
        finally:
            unreadable.chmod(0o644)


def test_just_spec_gate_uses_github_annotations_when_github_actions_present(
    tmp_path: Path,
) -> None:
    """`GITHUB_ACTIONS` key presence (even false/empty) chooses github format; unset uses text."""
    mod = _load_spec_gate()
    assert mod.gate_format({}) == "text"
    for value in ("true", "false", ""):
        assert mod.gate_format({"GITHUB_ACTIONS": value}) == "github"

    warn_spec = tmp_path / "warn.allium"
    warn_spec.write_text(WARNING_SPEC, encoding="utf-8")

    unset_proc = _run_just_spec_gate(str(warn_spec))
    assert unset_proc.returncode == GATE_EXIT_FAIL
    assert "::warning" not in unset_proc.stdout
    assert "warning:" in unset_proc.stdout

    for value in ("true", "false", ""):
        gh_proc = _run_just_spec_gate(str(warn_spec), extra_env={"GITHUB_ACTIONS": value})
        assert gh_proc.returncode == GATE_EXIT_FAIL
        assert "::warning file=" in gh_proc.stdout

    finding_spec = tmp_path / "finding.allium"
    finding_spec.write_text(FINDING_SPEC, encoding="utf-8")
    gh_finding = _run_just_spec_gate(str(finding_spec), extra_env={"GITHUB_ACTIONS": "true"})
    assert gh_finding.returncode == GATE_EXIT_FAIL
    assert "::notice file=" in gh_finding.stdout
    assert "::error file=" in gh_finding.stdout


# ----------------------------------------------------------- prek hook tests ---


def test_prek_config_defines_spec_gate_hook_with_pass_filenames_false() -> None:
    """`.pre-commit-config.yaml` defines local `spec-gate` hook for `.allium` changes."""
    cfg_text = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert "id: spec-gate" in cfg_text
    assert "entry: just spec-gate" in cfg_text
    assert "pass_filenames: false" in cfg_text
    assert r"files: \.allium$" in cfg_text


def test_prek_spec_gate_hook_fires_on_allium_commit(tmp_path: Path) -> None:
    """Committing a `.allium` edit triggers `spec-gate` via prek and blocks invalid specs."""
    repo = tmp_path / "hook-repo"
    repo.mkdir()
    run_git(repo, "init")
    for rel in (
        ".editorconfig",
        ".gitignore",
        ".pre-commit-config.yaml",
        ".python-version",
        "Justfile",
        "LICENSE",
        "README.md",
        "_typos.toml",
        "pyproject.toml",
        "uv.lock",
    ):
        shutil.copy2(REPO_ROOT / rel, repo / rel)
    for folder in ("src", "scripts", "docs"):
        shutil.copytree(REPO_ROOT / folder, repo / folder)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_stub.py").write_text(
        '# Copyright 2026 Steven Cutting\n# SPDX-License-Identifier: Apache-2.0\n"""Stub."""\n',
        encoding="utf-8",
    )

    sync_env = _clean_env({"UV_PROJECT_ENVIRONMENT": str(repo / ".venv")})
    sync_proc = subprocess.run(
        [_uv_bin(), "sync", "--locked", "--offline", "--quiet"],
        cwd=repo,
        env=sync_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert sync_proc.returncode == 0, sync_proc.stdout + sync_proc.stderr

    run_git(repo, "add", "-A")
    run_git(repo, "commit", "--no-verify", "-m", "initial")

    install_proc = subprocess.run(
        [sys.executable, str(repo / "scripts" / "install_hooks.py"), "--skip-prepare"],
        cwd=repo,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert install_proc.returncode == 0, install_proc.stdout + install_proc.stderr

    just_bin = _just_bin()
    commit_env = {
        "PATH": f"{Path(just_bin).parent}{os.pathsep}{_clean_env()['PATH']}",
        "UV_OFFLINE": "1",
    }

    # 1. Injecting a warning into `client.allium` (while keeping cross-file definitions intact
    # so sibling specs do not fail on broken imports) blocks the commit via `spec-gate`.
    spec_path = repo / "docs" / "specs" / "client.allium"
    original_client = spec_path.read_text(encoding="utf-8")
    warning_body = WARNING_SPEC.removeprefix("-- allium: 3\n").lstrip("\n")
    spec_path.write_text(f"{original_client}\n{warning_body}", encoding="utf-8")
    run_git(repo, "add", "docs/specs/client.allium")
    bad_commit = run_git(
        repo,
        "commit",
        "-m",
        "broken spec",
        check_ok=False,
        extra_env=commit_env,
    )
    bad_out = bad_commit.stdout + bad_commit.stderr
    assert bad_commit.returncode != 0
    assert "spec-gate" in bad_out
    assert "Failed" in bad_out
    assert "Placeholder" in bad_out
    assert "allium.entity.unused" in bad_out

    # 2. Restoring `client.allium` with a valid edit runs `spec-gate` over the full
    # multi-file `docs/specs/` tree and lets the commit succeed.
    spec_path.write_text(
        f"{original_client}\n-- valid hook verification comment\n",
        encoding="utf-8",
    )
    run_git(repo, "add", "docs/specs/client.allium")
    ok_commit = run_git(
        repo,
        "commit",
        "-m",
        "valid spec",
        check_ok=False,
        extra_env=commit_env,
    )
    ok_out = ok_commit.stdout + ok_commit.stderr
    assert ok_commit.returncode == 0, ok_out
    assert "spec-gate" in ok_out
    assert "Passed" in ok_out

    # 3. Committing a non-`.allium` file does not trigger `spec-gate`.
    note = repo / "notes.txt"
    note.write_text("just a note\n", encoding="utf-8")
    run_git(repo, "add", "notes.txt")
    note_commit = run_git(
        repo,
        "commit",
        "-m",
        "non-allium note",
        check_ok=False,
        extra_env=commit_env,
    )
    note_out = note_commit.stdout + note_commit.stderr
    assert note_commit.returncode == 0, note_out
    assert "spec-gate" in note_out
    assert "Skipped" in note_out
