# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Contract tests for GitHub Actions CI workflow and composite setup action."""

import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from git_helpers import isolated_git_env, run_git

REPO_ROOT = Path(__file__).resolve().parent.parent
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
SETUP_ACTION = REPO_ROOT / ".github" / "actions" / "setup" / "action.yml"
CHECK_SCRIPT = REPO_ROOT / "scripts" / "check.py"

USES_PIN_RE = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)(.*)$")
SHA_USES_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
VERSION_COMMENT_RE = re.compile(r"#\s*v\d+(?:\.\d+)*\b")
RUN_HEADER_RE = re.compile(r"^(?P<indent>\s*)(?:-\s*)?run:\s*(?P<rest>.*)$")
HEX_SHA_LEN = 40
REQUIRED_CHECK_STATUSES = ("'failure'", "'cancelled'", "'skipped'")
EXPECTED_MATRIX = (
    ("ubuntu-latest", "3.11"),
    ("ubuntu-latest", "3.14"),
    ("ubuntu-latest", "3.15"),
    ("macos-latest", "3.14"),
    ("macos-latest", "3.15"),
)
DISALLOWED_DIRECT_CI_TOOLS = (
    "ruff",
    "mypy",
    "pytest",
    "coverage",
    "alliumpy",
    "prek",
    "taplo",
    "gitleaks",
)


def _strip_yaml_comments(text: str) -> str:
    """Return lines without whole-line `#` comments for structural inspection."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _find_run_block_expressions(text: str) -> list[str]:
    """Detect `${{ ... }}` interpolation inside single-line or multiline `run:` blocks."""
    errors: list[str] = []
    lines = text.splitlines()
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if line.lstrip().startswith("#"):
            idx += 1
            continue
        match = RUN_HEADER_RE.match(line)
        if match is None:
            idx += 1
            continue
        rest = match.group("rest").strip()
        if "${{" in rest:
            errors.append(f"line {idx + 1}: run step must not interpolate GitHub expressions")
        if rest.startswith(("|", ">")):
            base_indent = len(match.group("indent"))
            idx += 1
            while idx < len(lines):
                body_line = lines[idx]
                if not body_line.strip():
                    idx += 1
                    continue
                body_indent = len(body_line) - len(body_line.lstrip())
                if body_indent <= base_indent:
                    break
                if "${{" in body_line:
                    errors.append(
                        f"line {idx + 1}: multiline run must not interpolate GitHub expressions"
                    )
                idx += 1
            continue
        idx += 1
    return errors


def _validate_external_action_pins(text: str) -> list[str]:
    """Validate that every external `uses:` is pinned to a 40-hex SHA and version comment."""
    errors: list[str] = []
    targets: list[str] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("#"):
            continue
        match = USES_PIN_RE.match(line)
        if match is None:
            continue
        target, trailing = match.group(1), match.group(2)
        if target.startswith("./"):
            continue
        targets.append(target)
        if not SHA_USES_RE.match(target):
            errors.append(f"line {line_no}: action {target!r} must use a {HEX_SHA_LEN}-hex SHA")
        if not VERSION_COMMENT_RE.search(trailing):
            errors.append(f"line {line_no}: action {target!r} must include a '# vX.Y.Z' comment")
    if not targets:
        errors.append("expected at least one pinned external action")
    return errors


def _validate_ci_triggers_and_security(body: str) -> list[str]:
    """Check CI triggers, permissions, secrets, and concurrency rules."""
    errors: list[str] = []
    checks = (
        (
            bool(re.search(r"^\s*pull_request:\s*$", body, re.MULTILINE)),
            "workflow must trigger on pull_request",
        ),
        (
            bool(
                re.search(
                    r"^\s*push:\s*\n\s*branches:\s*\[['\"]main['\"]\]\s*$",
                    body,
                    re.MULTILINE,
                )
            ),
            "workflow must trigger on push to main",
        ),
        (
            bool(re.search(r"^permissions:\s*\n\s+contents:\s*read\s*$", body, re.MULTILINE)),
            "workflow must declare read-only 'permissions: contents: read'",
        ),
        (
            not re.search(r":\s*write\b", body),
            "workflow must not grant write permissions",
        ),
        (
            "secrets." not in body,
            "workflow must not reference repository secrets",
        ),
        (
            "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in body,
            "concurrency must cancel in-progress runs only on pull_request",
        ),
        (
            "github.event_name == 'pull_request' && github.ref || github.run_id" in body,
            "concurrency group must isolate non-pull-request runs via github.run_id",
        ),
    )
    for ok, msg in checks:
        if not ok:
            errors.append(msg)
    return errors


def _validate_ci_gate_job(body: str) -> list[str]:
    """Check CI `gate` matrix legs, checkout credentials, setup delegation, and check call."""
    errors: list[str] = []
    if "persist-credentials: false" not in body:
        errors.append("checkout must set persist-credentials: false")
    if "fail-fast: false" not in body:
        errors.append("matrix strategy must set fail-fast: false")

    for os_name, py_ver in EXPECTED_MATRIX:
        pair_re = re.compile(
            rf"-\s*os:\s*{re.escape(os_name)}\s*\n\s*python-version:\s*['\"]{re.escape(py_ver)}['\"]",
            re.MULTILINE,
        )
        if not pair_re.search(body):
            errors.append(f"matrix missing {os_name} with Python {py_ver}")

    if "uses: ./.github/actions/setup" not in body:
        errors.append("gate job must use ./.github/actions/setup")
    if not re.search(r"^\s*run:\s*just check\s*$", body, re.MULTILINE):
        errors.append("gate job must run 'just check'")

    errors.extend(
        f"CI workflow must not call {tool!r} directly outside just check"
        for tool in DISALLOWED_DIRECT_CI_TOOLS
        if re.search(rf"\b{re.escape(tool)}\b", body)
    )
    return errors


def _validate_ci_check_job(body: str) -> list[str]:
    """Check the summary `check` job that aggregates all required upstream jobs."""
    errors: list[str] = []
    check_job_re = re.compile(
        r"^\s{2}check:\s*\n"
        r"\s+name:\s*check\s*\n"
        r"\s+needs:\s*\[gate\]\s*\n"
        r"\s+if:\s*always\(\)\s*$",
        re.MULTILINE,
    )
    if not check_job_re.search(body):
        errors.append("workflow must define summary job 'check' with needs: [gate] and always()")
    errors.extend(
        f"check job must fail when needs.*.result contains {status}"
        for status in REQUIRED_CHECK_STATUSES
        if f"contains(needs.*.result, {status})" not in body
    )
    if not re.search(r"if:\s*always\(\)\s*&&", body):
        errors.append("check failure step must evaluate under always()")
    errors.extend(_find_run_block_expressions(body))
    return errors


def _validate_ci_workflow_text(text: str) -> list[str]:
    """Check ticket 09 invariants against a CI workflow YAML document."""
    body = _strip_yaml_comments(text)
    return [
        *_validate_external_action_pins(text),
        *_validate_ci_triggers_and_security(body),
        *_validate_ci_gate_job(body),
        *_validate_ci_check_job(body),
    ]


def _validate_setup_action_text(text: str) -> list[str]:
    """Check ticket 09 invariants against the composite setup action YAML."""
    body = _strip_yaml_comments(text)
    checks = (
        (
            bool(re.search(r"^runs:\s*\n\s+using:\s*composite\s*$", body, re.MULTILINE)),
            "setup action must use 'using: composite'",
        ),
        (
            "secrets." not in body and "GITHUB_TOKEN" not in body,
            "setup action must not use secrets or pass GITHUB_TOKEN to initialize",
        ),
        (
            bool(re.search(r"astral-sh/setup-uv@[0-9a-f]{40}", body)),
            "setup action must invoke pinned astral-sh/setup-uv",
        ),
        (
            bool(re.search(r"version:\s*['\"]\d+\.\d+\.\d+['\"]", body)),
            "setup-uv must pin an exact uv version",
        ),
        (
            "cache-dependency-glob: uv.lock" in body,
            "setup-uv cache must be keyed on uv.lock",
        ),
        (
            bool(re.search(r"uv tool install rust-just==\d+\.\d+\.\d+", body)),
            "setup action must install an exact-pinned rust-just version",
        ),
        (
            'uv tool dir --bin >> "$GITHUB_PATH"' in body,
            "setup action must export uv tool bin dir to GITHUB_PATH",
        ),
        (
            'PREK_HOME=$HOME/.cache/prek" >> "$GITHUB_ENV"' in body,
            "setup action must pin PREK_HOME outside the worktree",
        ),
        (
            "uses: actions/cache/restore@" in body and "uses: actions/cache/save@" in body,
            "setup action must restore and save the prek cache",
        ),
        (
            "path: ~/.cache/prek" in body,
            "prek cache steps must cache ~/.cache/prek",
        ),
        (
            bool(re.search(r"^\s*run:\s*just initialize\s*$", body, re.MULTILINE)),
            "setup action must run 'just initialize'",
        ),
    )
    errors = [*_validate_external_action_pins(text), *_find_run_block_expressions(body)]
    errors.extend(msg for ok, msg in checks if not ok)
    return errors


def test_ci_workflow_exists_and_meets_invariants() -> None:
    """`.github/workflows/ci.yml` exists and satisfies every ticket 09 workflow invariant."""
    assert CI_WORKFLOW.is_file(), f"missing {CI_WORKFLOW}"
    raw = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "\r" not in raw
    assert raw.endswith("\n")
    assert _validate_ci_workflow_text(raw) == []


def test_setup_action_exists_and_meets_invariants() -> None:
    """`.github/actions/setup/action.yml` exists and satisfies composite setup invariants."""
    assert SETUP_ACTION.is_file(), f"missing {SETUP_ACTION}"
    raw = SETUP_ACTION.read_text(encoding="utf-8")
    assert "\r" not in raw
    assert raw.endswith("\n")
    assert _validate_setup_action_text(raw) == []


def test_ci_workflow_validator_catches_regressions() -> None:
    """Negative controls prove workflow invariant checks reject weakened configs."""
    assert CI_WORKFLOW.is_file(), f"missing {CI_WORKFLOW}"
    healthy = CI_WORKFLOW.read_text(encoding="utf-8")

    mutations = (
        healthy.replace(
            "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1",
            "actions/checkout@v7",
        ),
        healthy.replace("persist-credentials: false", "persist-credentials: true"),
        healthy.replace("contents: read", "contents: write"),
        healthy.replace("run: just check", "env:\n          TOK: ${{ secrets.MY_SECRET }}"),
        healthy.replace(
            "cancel-in-progress: ${{ github.event_name == 'pull_request' }}",
            "cancel-in-progress: true",
        ),
        healthy.replace("python-version: '3.11'", "python-version: '3.12'"),
        healthy.replace("os: macos-latest", "os: ubuntu-latest"),
        healthy.replace("    if: always()\n", ""),
        healthy.replace(" || contains(needs.*.result, 'skipped')", ""),
        healthy.replace("run: just check", "run: pytest"),
        healthy.replace(
            '"$NEEDED_RESULTS"',
            "\"${{ join(needs.*.result, ', ') }}\"",
        ),
    )
    for mutated in mutations:
        assert mutated != healthy
        assert _validate_ci_workflow_text(mutated)


def test_setup_action_validator_catches_regressions() -> None:
    """Negative controls prove setup action checks reject unpinned or secret-using changes."""
    assert SETUP_ACTION.is_file(), f"missing {SETUP_ACTION}"
    healthy = SETUP_ACTION.read_text(encoding="utf-8")

    mutations = (
        re.sub(r"rust-just==\d+\.\d+\.\d+", "rust-just", healthy),
        re.sub(r"version:\s*['\"]\d+\.\d+\.\d+['\"]", "version: 'latest'", healthy),
        healthy.replace("cache-dependency-glob: uv.lock", "cache-dependency-glob: pyproject.toml"),
        healthy.replace("PREK_HOME=$HOME/.cache/prek", "PREK_HOME=.prek"),
        healthy.replace(
            "run: just initialize",
            "env:\n        GITHUB_TOKEN: ${{ github.token }}\n      run: just initialize",
        ),
        healthy.replace(
            "run: just initialize",
            "run: UV_PYTHON=${{ inputs.python-version }} just initialize",
        ),
    )
    for mutated in mutations:
        assert mutated != healthy
        assert _validate_setup_action_text(mutated)


@pytest.mark.parametrize("github_actions_val", ["true", None])
def test_check_runner_logs_python_version_and_forwards_github_actions(
    tmp_path: Path,
    github_actions_val: str | None,
) -> None:
    """`scripts/check.py` logs the Python version and forwards `GITHUB_ACTIONS` to recipes."""
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init")
    (repo / "tracked.txt").write_text("ok\n", encoding="utf-8")
    run_git(repo, "add", "tracked.txt")
    run_git(repo, "commit", "-m", "initial")

    env_log = tmp_path / "ga.log"
    fake_just_py = tmp_path / "fake_just.py"
    fake_just_py.write_text(
        f"import os\nfrom pathlib import Path\n"
        f"Path({str(env_log)!r}).write_text("
        "str(os.environ.get('GITHUB_ACTIONS')), encoding='utf-8')\n",
        encoding="utf-8",
    )
    fake_just = tmp_path / "fake-just"
    fake_just.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(fake_just_py))} "$@"\n',
        encoding="utf-8",
    )
    fake_just.chmod(0o755)

    env = isolated_git_env()
    if github_actions_val is not None:
        env["GITHUB_ACTIONS"] = github_actions_val
    else:
        env.pop("GITHUB_ACTIONS", None)

    proc = subprocess.run(
        [sys.executable, str(CHECK_SCRIPT), "--just", str(fake_just), "spec-gate"],
        cwd=repo,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr
    assert re.search(r"^Python \d+\.\d+\.\d+$", proc.stdout, re.MULTILINE)
    assert env_log.read_text(encoding="utf-8") == str(github_actions_val)
