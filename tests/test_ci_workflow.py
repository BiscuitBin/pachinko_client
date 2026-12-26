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
INITIALIZE_SCRIPT = REPO_ROOT / "scripts" / "initialize.sh"
SERVICE_COMMIT = REPO_ROOT / ".service-commit"
WIRE_SPEC = REPO_ROOT / "docs" / "specs" / "wire.allium"

USES_PIN_RE = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)(.*)$")
SHA_USES_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
VERSION_COMMENT_RE = re.compile(r"#\s*v\d+(?:\.\d+)*\b")
RUN_HEADER_RE = re.compile(r"^(?P<indent>\s*)(?:-\s*)?run:\s*(?P<rest>.*)$")
MATRIX_PAIR_RE = re.compile(
    r"^\s*-\s*os:\s*(?P<os>[A-Za-z0-9_.-]+)\s*\n"
    r"\s*python-version:\s*['\"](?P<py>[A-Za-z0-9_.-]+)['\"]\s*$",
    re.MULTILINE,
)
EXPECTED_LEGS_RE = re.compile(
    r"^\s*EXPECTED_LEGS:\s*>-\s*\n(?P<legs>(?:\s+[A-Za-z0-9_.-]+\s*\n)+)",
    re.MULTILINE,
)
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


def _unpin_external_action(text: str, action_repo: str) -> str:
    """Replace the current SHA pin for `action_repo` with an unpinned major version tag."""
    pattern = re.compile(
        rf"(^\s*-?\s*uses:\s*{re.escape(action_repo)})@[0-9a-f]{{40}}\s+#\s*(v\d+)[^\n]*",
        re.MULTILINE,
    )
    mutated, count = pattern.subn(r"\1@\2", text)
    assert count > 0, f"expected SHA-pinned reference to {action_repo!r}"
    return mutated


def _bump_external_action_pins(text: str) -> str:
    """Simulate Renovate bumping every SHA-pinned external `uses:` line to a new SHA and tag."""
    bumped_sha = "f" * HEX_SHA_LEN
    pattern = re.compile(
        r"(^\s*-?\s*uses:\s*[^@\s#]+)@[0-9a-f]{40}(\s+#\s*v)\d+(?:\.\d+)*([^\n]*)",
        re.MULTILINE,
    )
    bumped, count = pattern.subn(rf"\g<1>@{bumped_sha}\g<2>99.0.0\g<3>", text)
    assert count > 0, "expected at least one SHA-pinned external action"
    return bumped


def _parse_gate_matrix_legs(body: str) -> list[str]:
    """Extract `<os>-py<python-version>` identifiers from `gate`'s matrix definition."""
    return [
        f"{match.group('os')}-py{match.group('py')}" for match in MATRIX_PAIR_RE.finditer(body)
    ]


def _parse_expected_legs(body: str) -> list[str]:
    """Extract expected leg identifiers declared in the `check` job's `EXPECTED_LEGS`."""
    match = EXPECTED_LEGS_RE.search(body)
    if match is None:
        return []
    return match.group("legs").split()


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
    """Check CI `gate` matrix legs, setup delegation, `just check`, and leg signal upload."""
    errors: list[str] = []
    if "persist-credentials: false" not in body:
        errors.append("checkout must set persist-credentials: false")
    if "fail-fast: false" not in body:
        errors.append("matrix strategy must set fail-fast: false")

    matrix_legs = _parse_gate_matrix_legs(body)
    if len(matrix_legs) != len(set(matrix_legs)):
        errors.append("matrix contains duplicate os/python-version entries")
    for os_name, py_ver in EXPECTED_MATRIX:
        leg = f"{os_name}-py{py_ver}"
        if leg not in matrix_legs:
            errors.append(f"matrix missing {os_name} with Python {py_ver}")

    if "uses: ./.github/actions/setup" not in body:
        errors.append("gate job must use ./.github/actions/setup")
    if not re.search(r"^\s*run:\s*just check\s*$", body, re.MULTILINE):
        errors.append("gate job must run 'just check'")

    record_re = re.compile(
        r"-\s*name:\s*Record leg success signal\s*\n"
        r"\s+env:\s*\n",
        re.MULTILINE,
    )
    if not record_re.search(body):
        errors.append("gate job must record per-leg signal only when just check passes")

    upload_re = re.compile(
        r"-\s*name:\s*Upload leg success signal\s*\n"
        r"\s+uses:\s*actions/upload-artifact@[0-9a-f]{40}[^\n]*\n"
        r"\s+with:\s*\n"
        r"\s+name:\s*gate-ok-\$\{\{\s*matrix\.os\s*\}\}-py\$\{\{\s*matrix\.python-version\s*\}\}\s*\n"
        r"\s+path:\s*\$\{\{\s*runner\.temp\s*\}\}/"
        r"gate-ok-\$\{\{\s*matrix\.os\s*\}\}-py\$\{\{\s*matrix\.python-version\s*\}\}\s*\n"
        r"\s+if-no-files-found:\s*error\s*\n",
        re.MULTILINE,
    )
    if not upload_re.search(body):
        errors.append("gate job must upload per-leg success artifact after just check passes")

    errors.extend(
        f"CI workflow must not call {tool!r} directly outside just check"
        for tool in DISALLOWED_DIRECT_CI_TOOLS
        if re.search(rf"\b{re.escape(tool)}\b", body)
    )
    return errors


def _validate_ci_check_job(body: str) -> list[str]:
    """Check summary `check` job checks `needs.*.result` and every expected matrix leg."""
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

    download_re = re.compile(
        r"-\s*name:\s*Download gate leg signals\s*\n"
        r"\s+if:\s*always\(\)\s*\n"
        r"\s+uses:\s*actions/download-artifact@[0-9a-f]{40}[^\n]*\n"
        r"\s+with:\s*\n"
        r"\s+pattern:\s*gate-ok-\*\s*\n"
        r"\s+path:\s*\$\{\{\s*runner\.temp\s*\}\}/gate-signals\s*\n"
        r"\s+merge-multiple:\s*true\s*$",
        re.MULTILINE,
    )
    if not download_re.search(body):
        errors.append("check job must download gate-ok-* artifacts under if: always()")

    verify_step_re = re.compile(
        r"-\s*name:\s*Verify every expected job and matrix leg succeeded\s*\n"
        r"\s+if:\s*always\(\)\s*$",
        re.MULTILINE,
    )
    if not verify_step_re.search(body):
        errors.append("check verification step must evaluate under if: always()")

    errors.extend(
        f"check job must fail when needs.*.result contains {status}"
        for status in REQUIRED_CHECK_STATUSES
        if f"contains(needs.*.result, {status})" not in body
    )

    matrix_legs = _parse_gate_matrix_legs(body)
    expected_legs = _parse_expected_legs(body)
    if not expected_legs:
        errors.append("check job must declare EXPECTED_LEGS")
    elif len(expected_legs) != len(set(expected_legs)):
        errors.append("check job EXPECTED_LEGS contains duplicate entries")
    elif sorted(expected_legs) != sorted(matrix_legs):
        errors.append(
            "check job EXPECTED_LEGS does not match gate matrix: "
            f"expected={sorted(expected_legs)} matrix={sorted(matrix_legs)}"
        )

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
    restore_step_re = re.compile(
        r"-\s*name:\s*Restore prek cache\s*\n"
        r"\s+id:\s*prek-cache\s*\n"
        r"\s+if:\s*inputs\.cache == 'true' && inputs\.initialize == 'true'\s*\n"
        r"\s+uses:\s*actions/cache/restore@[0-9a-f]{40}[^\n]*\n"
        r"\s+with:\s*\n"
        r"\s+path:\s*~/\.cache/prek\s*\n"
        r"\s+key:\s*[^\n]*runner\.os[^\n]*runner\.arch[^\n]*inputs\.python-version"
        r"[^\n]*\.pre-commit-\*\.yaml[^\n]*pyproject\.toml[^\n]*uv\.lock"
        r"[^\n]*scripts/install_hooks\.py",
        re.MULTILINE,
    )
    populated_step_re = re.compile(
        r"-\s*name:\s*Check whether prek cache was populated\s*\n"
        r"\s+id:\s*prek-cache-state\s*\n"
        r"\s+if:\s*inputs\.cache == 'true' && inputs\.initialize == 'true'\s*\n"
        r"\s+shell:\s*bash\s*\n",
        re.MULTILINE,
    )
    save_step_re = re.compile(
        r"-\s*name:\s*Save prek cache\s*\n"
        r"\s+if:\s*inputs\.cache == 'true' && inputs\.initialize == 'true' "
        r"&& steps\.prek-cache\.outputs\.cache-hit != 'true' "
        r"&& steps\.prek-cache-state\.outputs\.populated == 'true'\s*\n"
        r"\s+uses:\s*actions/cache/save@[0-9a-f]{40}[^\n]*\n"
        r"\s+with:\s*\n"
        r"\s+path:\s*~/\.cache/prek\s*\n"
        r"\s+key:\s*\$\{\{\s*steps\.prek-cache\.outputs\.cache-primary-key\s*\}\}",
        re.MULTILINE,
    )
    rust_step_re = re.compile(
        r"-\s*name:\s*Install Rust\s*\n"
        r"\s+if:\s*inputs\.initialize == 'true'\s*\n"
        r"\s+shell:\s*bash\s*\n"
        r"\s+run:\s*\|\s*\n"
        r"\s+rustup toolchain install (?P<rust>\d+\.\d+\.\d+) --profile minimal\s*\n"
        r"\s+echo \"RUSTUP_TOOLCHAIN=(?P=rust)\" >> \"\$GITHUB_ENV\"\s*$",
        re.MULTILINE,
    )
    service_restore_re = re.compile(
        r"-\s*name:\s*Restore service cache\s*\n"
        r"\s+id:\s*service-cache\s*\n"
        r"\s+if:\s*inputs\.cache == 'true' && inputs\.initialize == 'true'\s*\n"
        r"\s+uses:\s*actions/cache/restore@[0-9a-f]{40}[^\n]*\n"
        r"\s+with:\s*\n"
        r"\s+path:\s*\.tools\s*\n"
        r"\s+key:\s*[^\n]*runner\.os[^\n]*runner\.arch"
        r"[^\n]*'\.service-commit', '\.github/actions/setup/action\.yml'",
        re.MULTILINE,
    )
    service_save_re = re.compile(
        r"-\s*name:\s*Save service cache\s*\n"
        r"\s+if:\s*inputs\.cache == 'true' && inputs\.initialize == 'true' "
        r"&& steps\.service-cache\.outputs\.cache-hit != 'true'\s*\n"
        r"\s+uses:\s*actions/cache/save@[0-9a-f]{40}[^\n]*\n"
        r"\s+with:\s*\n"
        r"\s+path:\s*\.tools\s*\n"
        r"\s+key:\s*\$\{\{\s*steps\.service-cache\.outputs\.cache-primary-key\s*\}\}",
        re.MULTILINE,
    )
    initialize_re = re.compile(r"^\s*run:\s*just initialize\s*$", re.MULTILINE)
    rust, restore, initialize = (
        pattern.search(body) for pattern in (rust_step_re, service_restore_re, initialize_re)
    )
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
            "enable-cache: ${{ inputs.cache == 'true' }}" in body,
            "setup-uv must enable caching when cache input is true",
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
            bool(restore_step_re.search(body)),
            "setup action must restore the prek cache from ~/.cache/prek",
        ),
        (
            bool(populated_step_re.search(body)),
            "setup action must check whether the prek cache was populated",
        ),
        (
            bool(save_step_re.search(body)),
            "setup action must save the populated prek cache when not a cache hit",
        ),
        (
            initialize is not None,
            "setup action must run 'just initialize'",
        ),
        (
            rust is not None and initialize is not None and rust.start() < initialize.start(),
            "setup action must install and select one exact Rust before 'just initialize'",
        ),
        (
            restore is not None
            and initialize is not None
            and restore.start() < initialize.start(),
            "setup action must restore the service cache before 'just initialize'",
        ),
        (
            bool(service_save_re.search(body)),
            "setup action must save the built service when not a cache hit",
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


def test_check_expected_legs_matches_gate_matrix() -> None:
    """The `check` job's expected leg set equals the exact `gate` strategy matrix."""
    assert CI_WORKFLOW.is_file(), f"missing {CI_WORKFLOW}"
    body = _strip_yaml_comments(CI_WORKFLOW.read_text(encoding="utf-8"))
    matrix_legs = _parse_gate_matrix_legs(body)
    expected_legs = _parse_expected_legs(body)

    assert matrix_legs
    assert len(matrix_legs) == len(set(matrix_legs))
    assert len(expected_legs) == len(set(expected_legs))
    assert set(expected_legs) == set(matrix_legs)
    assert set(matrix_legs) >= {f"{os_name}-py{py_ver}" for os_name, py_ver in EXPECTED_MATRIX}


def test_setup_action_exists_and_meets_invariants() -> None:
    """`.github/actions/setup/action.yml` exists and satisfies composite setup invariants."""
    assert SETUP_ACTION.is_file(), f"missing {SETUP_ACTION}"
    raw = SETUP_ACTION.read_text(encoding="utf-8")
    assert "\r" not in raw
    assert raw.endswith("\n")
    assert _validate_setup_action_text(raw) == []


def test_the_pinned_service_is_the_specified_one_and_is_built_by_initialize() -> None:
    """The one pin of the service names the commit whose wire the specifications describe."""
    pin = SERVICE_COMMIT.read_text(encoding="utf-8")
    assert re.fullmatch(r"[0-9a-f]{40}\n", pin)
    assert f"at commit `{pin.strip()}`" in WIRE_SPEC.read_text(encoding="utf-8")
    assert "just install-service" in INITIALIZE_SCRIPT.read_text(encoding="utf-8")


def _ci_workflow_mutations(healthy: str) -> tuple[str, ...]:
    """Build negative-control mutations derived from an arbitrary healthy CI workflow."""
    return (
        _unpin_external_action(healthy, "actions/checkout"),
        _unpin_external_action(healthy, "actions/upload-artifact"),
        _unpin_external_action(healthy, "actions/download-artifact"),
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
        healthy.replace("if-no-files-found: error", "if-no-files-found: ignore"),
        healthy.replace("merge-multiple: true", "merge-multiple: false"),
        healthy.replace(
            "- name: Record leg success signal\n",
            "- name: Record leg success signal\n        if: always()\n",
        ),
        healthy.replace(
            "- name: Upload leg success signal\n",
            "- name: Upload leg success signal\n        if: always()\n",
        ),
        healthy.replace("            macos-latest-py3.15\n", ""),
        healthy.replace(
            "            macos-latest-py3.15\n",
            "            macos-latest-py3.15\n            ubuntu-latest-py3.13\n",
        ),
        healthy.replace(
            '"$NEEDED_RESULTS"',
            "\"${{ join(needs.*.result, ', ') }}\"",
        ),
    )


def test_ci_workflow_validator_catches_regressions() -> None:
    """Negative controls prove workflow invariant checks reject weakened configs."""
    assert CI_WORKFLOW.is_file(), f"missing {CI_WORKFLOW}"
    healthy = CI_WORKFLOW.read_text(encoding="utf-8")

    for mutated in _ci_workflow_mutations(healthy):
        assert mutated != healthy
        assert _validate_ci_workflow_text(mutated)


def test_ci_workflow_allows_simulated_renovate_pin_bump() -> None:
    """Valid Renovate action pin bumps pass CI validation and unpinned actions still fail."""
    healthy = CI_WORKFLOW.read_text(encoding="utf-8")
    bumped = _bump_external_action_pins(healthy)

    assert bumped != healthy
    assert _validate_ci_workflow_text(bumped) == []

    for repo in ("actions/checkout", "actions/upload-artifact", "actions/download-artifact"):
        unpinned = _unpin_external_action(bumped, repo)
        assert unpinned != bumped
        assert _validate_ci_workflow_text(unpinned)

    for mutated in _ci_workflow_mutations(bumped):
        assert mutated != bumped
        assert _validate_ci_workflow_text(mutated)


def _remove_yaml_step(text: str, step_name: str) -> str:
    """Remove a single `- name: <step_name>` block from a workflow/action YAML string."""
    pattern = re.compile(
        rf"^\s*-\s*name:\s*{re.escape(step_name)}\s*\n(?:(?!\s*-\s*name:).*\n)*",
        re.MULTILINE,
    )
    return pattern.sub("", text)


def _setup_action_mutations(healthy: str) -> tuple[str, ...]:
    """Build negative-control mutations derived from an arbitrary healthy setup action."""
    return (
        re.sub(r"rust-just==\d+\.\d+\.\d+", "rust-just", healthy),
        re.sub(r"version:\s*['\"]\d+\.\d+\.\d+['\"]", "version: 'latest'", healthy),
        healthy.replace(
            "enable-cache: ${{ inputs.cache == 'true' }}",
            "enable-cache: false",
        ),
        healthy.replace("cache-dependency-glob: uv.lock", "cache-dependency-glob: pyproject.toml"),
        healthy.replace("PREK_HOME=$HOME/.cache/prek", "PREK_HOME=.prek"),
        _remove_yaml_step(healthy, "Set PREK_HOME"),
        _remove_yaml_step(healthy, "Restore prek cache"),
        _remove_yaml_step(healthy, "Check whether prek cache was populated"),
        _remove_yaml_step(healthy, "Save prek cache"),
        _remove_yaml_step(healthy, "Install Rust"),
        _remove_yaml_step(healthy, "Restore service cache"),
        _remove_yaml_step(healthy, "Save service cache"),
        re.sub(
            r"rustup toolchain install \d+\.\d+\.\d+", "rustup toolchain install stable", healthy
        ),
        re.sub(r"RUSTUP_TOOLCHAIN=\d+\.\d+\.\d+", "RUSTUP_TOOLCHAIN=1.0.0", healthy),
        healthy.replace("hashFiles('.service-commit', ", "hashFiles("),
        _unpin_external_action(healthy, "astral-sh/setup-uv"),
        _unpin_external_action(healthy, "actions/cache/restore"),
        _unpin_external_action(healthy, "actions/cache/save"),
        healthy.replace(
            "run: just initialize",
            "env:\n        GITHUB_TOKEN: ${{ github.token }}\n      run: just initialize",
        ),
        healthy.replace(
            "run: just initialize",
            "run: UV_PYTHON=${{ inputs.python-version }} just initialize",
        ),
    )


def test_setup_action_validator_catches_regressions() -> None:
    """Negative controls prove setup validation fails when pins, secrets, or cache steps drop."""
    assert SETUP_ACTION.is_file(), f"missing {SETUP_ACTION}"
    healthy = SETUP_ACTION.read_text(encoding="utf-8")

    for mutated in _setup_action_mutations(healthy):
        assert mutated != healthy
        assert _validate_setup_action_text(mutated)


def test_setup_action_allows_simulated_renovate_pin_bump() -> None:
    """Valid Renovate pin bumps in setup/action.yml pass and unpinned actions still fail."""
    healthy = SETUP_ACTION.read_text(encoding="utf-8")
    bumped = _bump_external_action_pins(healthy)
    bumped = re.sub(r"(version:\s*['\"])\d+\.\d+\.\d+(['\"])", r"\g<1>99.0.0\g<2>", bumped)
    bumped = re.sub(r"rust-just==\d+\.\d+\.\d+", "rust-just==99.0.0", bumped)

    assert bumped != healthy
    assert _validate_setup_action_text(bumped) == []

    for repo in ("astral-sh/setup-uv", "actions/cache/restore", "actions/cache/save"):
        unpinned = _unpin_external_action(bumped, repo)
        assert unpinned != bumped
        assert _validate_setup_action_text(unpinned)

    for mutated in _setup_action_mutations(bumped):
        assert mutated != bumped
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
