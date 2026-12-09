# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for scripts/check.py step orchestration and worktree mutation detection."""

import itertools
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from git_helpers import git_bin, isolated_git_env, run_git

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECK_SCRIPT = REPO_ROOT / "scripts" / "check.py"
STEP_FAILURE_EXIT_CODE = 7
_LAUNCHER_IDS = itertools.count(1)


def _just_bin() -> str:
    """Resolve `just` on PATH or in `~/.local/bin`."""
    search_path = os.pathsep.join(
        part for part in (os.environ.get("PATH", ""), str(Path.home() / ".local" / "bin")) if part
    )
    resolved = shutil.which("just", path=search_path)
    assert resolved is not None, "just executable not found on PATH or in ~/.local/bin"
    return resolved


def _init_repo(repo: Path) -> Path:
    """Create a minimal git repository with one commit and a .gitignore."""
    repo.mkdir(parents=True, exist_ok=True)
    run_git(repo, "init")
    (repo / ".gitignore").write_text(".cache/\n", encoding="utf-8")
    (repo / "tracked.txt").write_text("alpha\n", encoding="utf-8")
    (repo / "link.txt").symlink_to("tracked.txt")
    run_git(repo, "add", ".gitignore", "tracked.txt", "link.txt")
    run_git(repo, "commit", "-m", "initial")
    return repo


def _make_fake_just(directory: Path, body: str) -> Path:
    """Write an executable launcher invoking Python with quoted paths for `just <step>`."""
    directory.mkdir(parents=True, exist_ok=True)
    idx = next(_LAUNCHER_IDS)
    py_script = directory / f"fake-just-{idx}.py"
    py_script.write_text(body, encoding="utf-8")
    launcher = directory / f"fake-just-{idx}"
    launcher.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(py_script))} "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    return launcher


def _run_check(
    repo: Path,
    fake_just: Path,
    *steps: str,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECK_SCRIPT), "--just", str(fake_just), *steps],
        cwd=repo,
        env=isolated_git_env(extra_env),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )


def test_runs_steps_in_order_with_uv_offline(tmp_path: Path) -> None:
    """All steps run in order with UV_OFFLINE=1 and no inherited VIRTUAL_ENV."""
    repo = _init_repo(tmp_path / "repo")
    log_file = tmp_path / "steps.log"
    fake_just = _make_fake_just(
        tmp_path,
        f"""
import os, sys
from pathlib import Path
with Path({str(log_file)!r}).open("a", encoding="utf-8") as fh:
    fh.write(f"{{sys.argv[1]}}:{{os.environ.get('UV_OFFLINE')}}:{{os.environ.get('VIRTUAL_ENV')}}\\n")
""",
    )
    env = isolated_git_env({"VIRTUAL_ENV": str(tmp_path / "other-venv")})

    result = subprocess.run(
        [sys.executable, str(CHECK_SCRIPT), "--just", str(fake_just), "step-one", "step-two"],
        cwd=repo,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert log_file.read_text(encoding="utf-8").splitlines() == [
        "step-one:1:None",
        "step-two:1:None",
    ]


def test_stops_at_first_failing_step(tmp_path: Path) -> None:
    """A non-zero step halts immediately and later steps do not run."""
    repo = _init_repo(tmp_path / "repo")
    log_file = tmp_path / "steps.log"
    fake_just = _make_fake_just(
        tmp_path,
        f"""
import sys
from pathlib import Path
step = sys.argv[1]
with Path({str(log_file)!r}).open("a", encoding="utf-8") as fh:
    fh.write(step + "\\n")
if step == "bad":
    sys.exit({STEP_FAILURE_EXIT_CODE})
""",
    )

    result = _run_check(repo, fake_just, "ok", "bad", "never")

    assert result.returncode == STEP_FAILURE_EXIT_CODE
    assert log_file.read_text(encoding="utf-8").splitlines() == ["ok", "bad"]


def test_passes_with_preexisting_uncommitted_and_untracked_changes(tmp_path: Path) -> None:
    """Pre-existing staged, unstaged, and untracked changes are allowed if untouched."""
    repo = _init_repo(tmp_path / "repo")
    (repo / "tracked.txt").write_text("staged-content\n", encoding="utf-8")
    run_git(repo, "add", "tracked.txt")
    (repo / "tracked.txt").write_text("unstaged-content\n", encoding="utf-8")
    (repo / "notes.txt").write_text("untracked\n", encoding="utf-8")
    fake_just = _make_fake_just(tmp_path, "import sys; sys.exit(0)\n")

    result = _run_check(repo, fake_just, "noop")

    assert result.returncode == 0, result.stderr


def test_ignores_gitignored_files_written_by_step(tmp_path: Path) -> None:
    """Writing into gitignored cache directories does not fail the worktree check."""
    repo = _init_repo(tmp_path / "repo")
    fake_just = _make_fake_just(
        tmp_path,
        """
from pathlib import Path
cache = Path(".cache")
cache.mkdir(exist_ok=True)
(cache / "tool.dat").write_text("cached\\n", encoding="utf-8")
""",
    )

    result = _run_check(repo, fake_just, "cache-writer")

    assert result.returncode == 0, result.stderr


def test_fails_when_step_creates_untracked_file_and_stops(tmp_path: Path) -> None:
    """A new non-ignored file fails the step and prevents subsequent steps from running."""
    repo = _init_repo(tmp_path / "repo")
    log_file = tmp_path / "steps.log"
    fake_just = _make_fake_just(
        tmp_path,
        f"""
import sys
from pathlib import Path
step = sys.argv[1]
with Path({str(log_file)!r}).open("a", encoding="utf-8") as fh:
    fh.write(step + "\\n")
if step == "dirty":
    Path("leftover.txt").write_text("oops\\n", encoding="utf-8")
""",
    )

    result = _run_check(repo, fake_just, "dirty", "never")

    assert result.returncode != 0
    assert "leftover.txt" in result.stderr
    assert log_file.read_text(encoding="utf-8").splitlines() == ["dirty"]


def test_fails_when_step_modifies_already_modified_tracked_file(tmp_path: Path) -> None:
    """Content changes to an already-modified tracked file are detected."""
    repo = _init_repo(tmp_path / "repo")
    (repo / "tracked.txt").write_text("dirty-1\n", encoding="utf-8")
    fake_just = _make_fake_just(
        tmp_path,
        """
from pathlib import Path
Path("tracked.txt").write_text("dirty-2\\n", encoding="utf-8")
""",
    )

    result = _run_check(repo, fake_just, "mutate-dirty-tracked")

    assert result.returncode != 0
    assert "tracked.txt" in result.stderr


def test_fails_when_step_modifies_already_untracked_file(tmp_path: Path) -> None:
    """Content changes to an already-untracked file are detected."""
    repo = _init_repo(tmp_path / "repo")
    (repo / "scratch.txt").write_text("draft-1\n", encoding="utf-8")
    fake_just = _make_fake_just(
        tmp_path,
        """
from pathlib import Path
Path("scratch.txt").write_text("draft-2\\n", encoding="utf-8")
""",
    )

    result = _run_check(repo, fake_just, "mutate-untracked")

    assert result.returncode != 0
    assert "scratch.txt" in result.stderr


def test_fails_when_step_deletes_tracked_file(tmp_path: Path) -> None:
    """Deleting a tracked file during a step is detected."""
    repo = _init_repo(tmp_path / "repo")
    fake_just = _make_fake_just(
        tmp_path,
        """
from pathlib import Path
Path("tracked.txt").unlink()
""",
    )

    result = _run_check(repo, fake_just, "delete-tracked")

    assert result.returncode != 0
    assert "tracked.txt" in result.stderr


def test_fails_when_step_deletes_untracked_file(tmp_path: Path) -> None:
    """Deleting an already-untracked file during a step is detected."""
    repo = _init_repo(tmp_path / "repo")
    (repo / "scratch.txt").write_text("keep-me\n", encoding="utf-8")
    fake_just = _make_fake_just(
        tmp_path,
        """
from pathlib import Path
Path("scratch.txt").unlink()
""",
    )

    result = _run_check(repo, fake_just, "delete-untracked")

    assert result.returncode != 0
    assert "scratch.txt" in result.stderr


def test_fails_when_step_changes_file_mode(tmp_path: Path) -> None:
    """Changing file permission bits during a step is detected."""
    repo = _init_repo(tmp_path / "repo")
    initial_mode = stat.S_IMODE((repo / "tracked.txt").stat().st_mode)
    new_mode = initial_mode | stat.S_IXUSR
    fake_just = _make_fake_just(
        tmp_path,
        f"""
from pathlib import Path
Path("tracked.txt").chmod({new_mode:#o})
""",
    )

    result = _run_check(repo, fake_just, "chmod-tracked")

    assert result.returncode != 0
    assert "tracked.txt" in result.stderr


def test_fails_when_step_mutates_symlink_target(tmp_path: Path) -> None:
    """Changing a symlink target during a step is detected."""
    repo = _init_repo(tmp_path / "repo")
    fake_just = _make_fake_just(
        tmp_path,
        """
from pathlib import Path
link = Path("link.txt")
link.unlink()
link.symlink_to(".gitignore")
""",
    )

    result = _run_check(repo, fake_just, "repoint-link")

    assert result.returncode != 0
    assert "link.txt" in result.stderr


def test_fails_when_step_stages_existing_modification(tmp_path: Path) -> None:
    """Mutating the Git index without changing worktree bytes is detected."""
    repo = _init_repo(tmp_path / "repo")
    (repo / "tracked.txt").write_text("edited\n", encoding="utf-8")
    fake_just = _make_fake_just(
        tmp_path,
        f"""
import subprocess
subprocess.run([{git_bin()!r}, "add", "tracked.txt"], stdin=subprocess.DEVNULL, check=True)
""",
    )

    result = _run_check(repo, fake_just, "stage-change")

    assert result.returncode != 0
    assert "index" in result.stderr.lower()


def test_works_in_secondary_git_worktree(tmp_path: Path) -> None:
    """Snapshot checks operate cleanly inside a secondary git worktree."""
    primary = _init_repo(tmp_path / "primary")
    secondary = tmp_path / "secondary"
    run_git(primary, "worktree", "add", "-b", "wt-branch", str(secondary))

    noop_just = _make_fake_just(tmp_path, "import sys; sys.exit(0)\n")
    ok_result = _run_check(secondary, noop_just, "noop")
    assert ok_result.returncode == 0, ok_result.stderr

    dirty_just = _make_fake_just(
        tmp_path,
        """
from pathlib import Path
Path("tracked.txt").write_text("changed-in-wt\\n", encoding="utf-8")
""",
    )
    bad_result = _run_check(secondary, dirty_just, "dirty")
    assert bad_result.returncode != 0
    assert "tracked.txt" in bad_result.stderr


def test_ignores_inherited_git_hook_env_vars(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Temporary repo tests stay isolated when GIT_DIR and GIT_INDEX_FILE are inherited."""
    monkeypatch.setenv("GIT_DIR", str(REPO_ROOT / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(REPO_ROOT / ".git" / "index"))
    monkeypatch.setenv("GIT_WORK_TREE", str(REPO_ROOT))

    repo = _init_repo(tmp_path / "isolated-repo")
    noop_just = _make_fake_just(tmp_path, "import sys; sys.exit(0)\n")
    result = _run_check(repo, noop_just, "noop")

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_fails_when_step_flips_index_flag(tmp_path: Path, flag: str) -> None:
    """Flipping assume-unchanged or skip-worktree index flags during a step fails."""
    repo = _init_repo(tmp_path / "repo")
    fake_just = _make_fake_just(
        tmp_path,
        f"""
import subprocess
subprocess.run([{git_bin()!r}, "update-index", {flag!r}, "tracked.txt"],
               stdin=subprocess.DEVNULL, check=True)
""",
    )

    result = _run_check(repo, fake_just, f"flip-{flag.lstrip('-')}")

    assert result.returncode != 0
    assert "index" in result.stderr.lower()


def test_fails_when_step_writes_file_excluded_only_by_git_info_exclude(tmp_path: Path) -> None:
    """Files matched only by `.git/info/exclude` are not treated as repo-ignored."""
    repo = _init_repo(tmp_path / "repo")
    (repo / ".git" / "info" / "exclude").write_text("*.localonly\n", encoding="utf-8")
    fake_just = _make_fake_just(
        tmp_path,
        """
from pathlib import Path
Path("leak.localonly").write_text("leaked\\n", encoding="utf-8")
""",
    )

    result = _run_check(repo, fake_just, "local-exclude-leak")

    assert result.returncode != 0
    assert "leak.localonly" in result.stderr


def test_fails_when_step_writes_file_excluded_only_by_global_excludes(tmp_path: Path) -> None:
    """Files matched only by `core.excludesFile` are not treated as repo-ignored."""
    repo = _init_repo(tmp_path / "repo")
    global_excludes = tmp_path / "global_excludes"
    global_excludes.write_text("*.globalonly\n", encoding="utf-8")
    global_gitconfig = tmp_path / "global_gitconfig"
    global_gitconfig.write_text(
        f"[core]\n\texcludesFile = {global_excludes}\n",
        encoding="utf-8",
    )
    fake_just = _make_fake_just(
        tmp_path,
        """
from pathlib import Path
Path("leak.globalonly").write_text("leaked\\n", encoding="utf-8")
""",
    )

    result = _run_check(
        repo,
        fake_just,
        "global-exclude-leak",
        extra_env={"GIT_CONFIG_GLOBAL": str(global_gitconfig)},
    )

    assert result.returncode != 0
    assert "leak.globalonly" in result.stderr


def test_works_when_repo_and_launcher_paths_contain_spaces(tmp_path: Path) -> None:
    """Check runner and fake-just launcher work when paths contain spaces."""
    repo = _init_repo(tmp_path / "repo with spaces")
    launcher_dir = tmp_path / "tools with spaces"
    noop_just = _make_fake_just(launcher_dir, "import sys; sys.exit(0)\n")
    ok_result = _run_check(repo, noop_just, "noop")
    assert ok_result.returncode == 0, ok_result.stderr

    dirty_just = _make_fake_just(
        launcher_dir,
        """
from pathlib import Path
Path("tracked.txt").write_text("space-edit\\n", encoding="utf-8")
""",
    )
    bad_result = _run_check(repo, dirty_just, "dirty")
    assert bad_result.returncode != 0
    assert "tracked.txt" in bad_result.stderr


def test_overrides_inherited_uv_project_environment(tmp_path: Path) -> None:
    """Both `scripts/check.py` and `Justfile` pin `UV_PROJECT_ENVIRONMENT` to worktree `.venv`."""
    repo = _init_repo(tmp_path / "repo with spaces")
    env_log = tmp_path / "env.log"
    fake_just = _make_fake_just(
        tmp_path,
        f"""
import os
from pathlib import Path
Path({str(env_log)!r}).write_text(
    f"{{os.environ.get('UV_PROJECT_ENVIRONMENT')}}|{{os.environ.get('VIRTUAL_ENV')}}",
    encoding="utf-8",
)
""",
    )
    override_venv = str((tmp_path / "inherited-override-venv").resolve())
    override_active = str((tmp_path / "inherited-active-venv").resolve())

    result = _run_check(
        repo,
        fake_just,
        "check-env",
        extra_env={
            "UV_PROJECT_ENVIRONMENT": override_venv,
            "VIRTUAL_ENV": override_active,
        },
    )
    assert result.returncode == 0, result.stderr
    assert env_log.read_text(encoding="utf-8") == f"{repo.resolve() / '.venv'}|None"

    just_env = os.environ.copy()
    just_env["UV_PROJECT_ENVIRONMENT"] = override_venv
    just_env["VIRTUAL_ENV"] = override_active
    just_eval = subprocess.run(
        [_just_bin(), "--evaluate", "UV_PROJECT_ENVIRONMENT"],
        cwd=REPO_ROOT,
        env=just_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert just_eval.returncode == 0, just_eval.stderr
    assert Path(just_eval.stdout.strip()).resolve() == (REPO_ROOT / ".venv").resolve()

    just_py = subprocess.run(
        [_just_bin(), "py-test", "--version"],
        cwd=REPO_ROOT,
        env=just_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert just_py.returncode == 0, just_py.stderr
    assert not Path(override_venv).exists()
