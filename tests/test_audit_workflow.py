# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Contract tests for `just audit` and the non-required GitHub Actions audit workflow."""

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
JUSTFILE = REPO_ROOT / "Justfile"
AUDIT_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "audit.yml"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"

USES_PIN_RE = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)(.*)$")
SHA_USES_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
VERSION_COMMENT_RE = re.compile(r"#\s*v\d+(?:\.\d+)*\b")
RUN_HEADER_RE = re.compile(r"^(?P<indent>\s*)(?:-\s*)?run:\s*(?P<rest>.*)$")
CRON_RE = re.compile(r"^\s*-\s*cron:\s*(['\"])([^'\"]+)\1\s*$", re.MULTILINE)
RECIPE_HEADER_RE = re.compile(r"^(?P<name>[A-Za-z0-9_-]+)(?:\s+[^:\n]*)?:")

EXPECTED_CRON_FIELDS = 5
MONDAY_DOW_TOKENS = frozenset({"1", "mon"})
DISALLOWED_DIRECT_TOOLS = (
    "uv audit",
    "pip-audit",
    "safety",
    "ruff",
    "mypy",
    "pytest",
    "prek",
)


def _just_bin() -> str:
    """Resolve `just` on PATH or in `~/.local/bin`."""
    search_path = os.pathsep.join(
        part for part in (os.environ.get("PATH", ""), str(Path.home() / ".local" / "bin")) if part
    )
    resolved = shutil.which("just", path=search_path)
    assert resolved is not None, "just executable not found on PATH or in ~/.local/bin"
    return resolved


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
    hex_sha_len = 40
    bumped_sha = "f" * hex_sha_len
    pattern = re.compile(
        r"(^\s*-?\s*uses:\s*[^@\s#]+)@[0-9a-f]{40}(\s+#\s*v)\d+(?:\.\d+)*([^\n]*)",
        re.MULTILINE,
    )
    bumped, count = pattern.subn(rf"\g<1>@{bumped_sha}\g<2>99.0.0\g<3>", text)
    assert count > 0, "expected at least one SHA-pinned external action"
    return bumped


def _extract_recipe_block(justfile_text: str, recipe_name: str) -> str | None:
    """Extract the body of one top-level Justfile recipe, or None if missing."""
    lines = justfile_text.splitlines()
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        match = RECIPE_HEADER_RE.match(line)
        if match is not None and match.group("name") == recipe_name:
            start_idx = idx
            break
    if start_idx is None:
        return None

    collected = [lines[start_idx]]
    for line in lines[start_idx + 1 :]:
        if line and not line[0].isspace():
            break
        collected.append(line)
    return "\n".join(collected)


def _validate_justfile_audit(justfile_text: str) -> list[str]:
    """Verify Justfile defines `audit` with `uv audit --locked` and keeps it out of `check`."""
    errors: list[str] = []
    audit_block = _extract_recipe_block(justfile_text, "audit")
    if audit_block is None:
        errors.append("Justfile must define an 'audit' recipe")
    elif not re.search(r"^\s+uv audit --locked\s*$", audit_block, re.MULTILINE):
        errors.append("Justfile 'audit' recipe must run 'uv audit --locked'")

    check_block = _extract_recipe_block(justfile_text, "check")
    if check_block is None:
        errors.append("Justfile must define a 'check' recipe")
    elif re.search(r"\baudit\b", check_block):
        errors.append("Justfile 'check' recipe must not include 'audit'")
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
            errors.append(f"line {line_no}: action {target!r} must use a 40-hex SHA")
        if not VERSION_COMMENT_RE.search(trailing):
            errors.append(f"line {line_no}: action {target!r} must include a '# vX.Y.Z' comment")
    if not targets:
        errors.append("expected at least one pinned external action")
    return errors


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


def _validate_monday_schedule(body: str) -> list[str]:
    """Verify the workflow declares a quoted weekly Monday cron schedule."""
    if not re.search(r"^\s*schedule:\s*$", body, re.MULTILINE):
        return ["audit workflow must declare a 'schedule:' trigger"]
    crons = [match.group(2).strip() for match in CRON_RE.finditer(body)]
    if not crons:
        return ["audit workflow schedule must declare a quoted cron expression"]
    for expr in crons:
        fields = expr.split()
        if len(fields) != EXPECTED_CRON_FIELDS:
            return [f"invalid cron expression {expr!r}: expected {EXPECTED_CRON_FIELDS} fields"]
        dow = fields[4].lower()
        if dow not in MONDAY_DOW_TOKENS:
            return [f"audit schedule {expr!r} must run weekly on Mondays (dow=1), got {dow!r}"]
    return []


def _validate_audit_workflow_text(text: str, ci_text: str) -> list[str]:
    """Check ticket 11 invariants against `.github/workflows/audit.yml` and `ci.yml`."""
    body = _strip_yaml_comments(text)
    ci_body = _strip_yaml_comments(ci_text)
    errors = [*_validate_external_action_pins(text), *_find_run_block_expressions(body)]
    errors.extend(_validate_monday_schedule(body))

    checks = (
        (
            not re.search(r"^name:\s*CI\s*$", body, re.MULTILINE),
            "audit workflow must not share the 'CI' workflow name",
        ),
        (
            bool(re.search(r"^\s*pull_request:\s*$", body, re.MULTILINE)),
            "audit workflow must trigger on pull_request",
        ),
        (
            bool(re.search(r"^\s*workflow_dispatch:\s*$", body, re.MULTILINE)),
            "audit workflow must trigger on workflow_dispatch",
        ),
        (
            bool(re.search(r"^permissions:\s*\n\s+contents:\s*read\s*$", body, re.MULTILINE)),
            "audit workflow must declare read-only 'permissions: contents: read'",
        ),
        (
            not re.search(r":\s*write\b", body),
            "audit workflow must not grant write permissions",
        ),
        (
            "secrets." not in body,
            "audit workflow must not reference repository secrets",
        ),
        (
            "persist-credentials: false" in body,
            "checkout must set persist-credentials: false",
        ),
        (
            "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in body,
            "concurrency must cancel in-progress runs only on pull_request",
        ),
        (
            "github.event_name == 'pull_request' && github.ref || github.run_id" in body,
            "concurrency group must isolate scheduled and manual runs via github.run_id",
        ),
        (
            bool(re.search(r"^\s{2}audit:\s*$", body, re.MULTILINE)),
            "audit workflow must define non-required job 'audit'",
        ),
        (
            not re.search(r"^\s{2}check:\s*$", body, re.MULTILINE),
            "audit workflow must not define a 'check' job",
        ),
        (
            not re.search(r"^\s*needs:\s*\[[^\]]*\baudit\b", ci_body, re.MULTILINE),
            "CI required 'check' job must not depend on 'audit'",
        ),
        (
            bool(
                re.search(
                    r"uses:\s*\./\.github/actions/setup\s*\n\s+with:\s*\n\s+initialize:\s*'false'",
                    body,
                    re.MULTILINE,
                )
            ),
            "audit job must use ./.github/actions/setup with initialize: 'false'",
        ),
        (
            bool(re.search(r"^\s*run:\s*just audit\s*$", body, re.MULTILINE)),
            "audit job must run 'just audit'",
        ),
    )
    for ok, msg in checks:
        if not ok:
            errors.append(msg)

    errors.extend(
        f"audit workflow must delegate to 'just audit' rather than calling {tool!r} directly"
        for tool in DISALLOWED_DIRECT_TOOLS
        if tool in body
    )
    return errors


def test_justfile_defines_audit_excluded_from_check() -> None:
    """`Justfile` defines `just audit` (`uv audit --locked`) outside `just check`."""
    justfile_text = JUSTFILE.read_text(encoding="utf-8")
    assert _validate_justfile_audit(justfile_text) == []

    just_bin = _just_bin()
    audit_dry = subprocess.run(
        [just_bin, "--dry-run", "audit"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert audit_dry.returncode == 0, audit_dry.stderr
    assert "uv audit --locked" in (audit_dry.stdout + audit_dry.stderr)

    check_dry = subprocess.run(
        [just_bin, "--dry-run", "check"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert check_dry.returncode == 0, check_dry.stderr
    assert "uv audit" not in (check_dry.stdout + check_dry.stderr)


def test_just_audit_invokes_uv_audit_locked_and_propagates_failure(tmp_path: Path) -> None:
    """`just audit` executes `uv audit --locked` and propagates non-zero vulnerability exits."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    log_path = tmp_path / "uv_args.log"
    fake_uv = fake_bin / "uv"
    fake_uv.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" > "{log_path}"\n'
        'if [ "${FAKE_UV_AUDIT_FAIL:-0}" = "1" ]; then\n'
        '  echo "found known vulnerability in fake-pkg" >&2\n'
        "  exit 1\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_uv.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)

    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}{os.pathsep}{env.get('PATH', '')}"

    ok_proc = subprocess.run(
        [_just_bin(), "audit"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    assert log_path.read_text(encoding="utf-8").strip() == "audit --locked"

    fail_env = env.copy()
    fail_env["FAKE_UV_AUDIT_FAIL"] = "1"
    fail_proc = subprocess.run(
        [_just_bin(), "audit"],
        cwd=REPO_ROOT,
        env=fail_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert fail_proc.returncode == 1
    assert "found known vulnerability" in fail_proc.stderr


def test_audit_workflow_exists_and_meets_invariants() -> None:
    """`.github/workflows/audit.yml` satisfies all ticket 11 workflow invariants."""
    assert AUDIT_WORKFLOW.is_file(), f"missing {AUDIT_WORKFLOW}"
    raw = AUDIT_WORKFLOW.read_text(encoding="utf-8")
    assert "\r" not in raw
    assert raw.endswith("\n")
    ci_raw = CI_WORKFLOW.read_text(encoding="utf-8")
    assert _validate_audit_workflow_text(raw, ci_raw) == []


def _audit_workflow_mutations(healthy: str) -> tuple[str, ...]:
    """Build negative-control mutations derived from an arbitrary healthy audit workflow."""
    return (
        healthy.replace("name: Vulnerability Audit", "name: CI"),
        healthy.replace("  pull_request:\n", ""),
        healthy.replace("  workflow_dispatch:\n", ""),
        healthy.replace("  schedule:\n", ""),
        re.sub(r"cron:\s*'[^']+'", "cron: '15 4 * * 2'", healthy),
        re.sub(r"cron:\s*'[^']+'", "cron: '15 4 * * *'", healthy),
        healthy.replace("contents: read", "contents: write"),
        healthy.replace("persist-credentials: false", "persist-credentials: true"),
        healthy.replace("run: just audit", "env:\n          TOK: ${{ secrets.AUDIT_TOK }}"),
        _unpin_external_action(healthy, "actions/checkout"),
        healthy.replace(
            "cancel-in-progress: ${{ github.event_name == 'pull_request' }}",
            "cancel-in-progress: true",
        ),
        healthy.replace("initialize: 'false'", "initialize: 'true'"),
        healthy.replace("run: just audit", "run: uv audit --locked"),
        healthy.replace("  audit:\n", "  check:\n"),
        healthy.replace(
            "run: just audit",
            "run: echo ${{ github.ref }} && just audit",
        ),
    )


def test_audit_workflow_validator_catches_regressions() -> None:
    """Negative controls prove audit workflow checks reject weakened configs."""
    assert AUDIT_WORKFLOW.is_file(), f"missing {AUDIT_WORKFLOW}"
    healthy = AUDIT_WORKFLOW.read_text(encoding="utf-8")
    ci_healthy = CI_WORKFLOW.read_text(encoding="utf-8")

    for mutated in _audit_workflow_mutations(healthy):
        assert mutated != healthy
        assert _validate_audit_workflow_text(mutated, ci_healthy)

    ci_mutated = ci_healthy.replace("needs: [gate]", "needs: [gate, audit]")
    assert _validate_audit_workflow_text(healthy, ci_mutated)


def test_audit_workflow_allows_simulated_renovate_pin_bump() -> None:
    """Valid Renovate action pin bumps pass validation and unpinned mutations still fail."""
    healthy = AUDIT_WORKFLOW.read_text(encoding="utf-8")
    ci_healthy = CI_WORKFLOW.read_text(encoding="utf-8")
    bumped = _bump_external_action_pins(healthy)

    assert bumped != healthy
    assert _validate_audit_workflow_text(bumped, ci_healthy) == []

    unpinned = _unpin_external_action(bumped, "actions/checkout")
    assert unpinned != bumped
    assert _validate_audit_workflow_text(unpinned, ci_healthy)

    for mutated in _audit_workflow_mutations(bumped):
        assert mutated != bumped
        assert _validate_audit_workflow_text(mutated, ci_healthy)


def test_justfile_audit_validator_catches_regressions() -> None:
    """Negative controls prove Justfile audit checks reject missing `--locked` or `check` leak."""
    healthy = JUSTFILE.read_text(encoding="utf-8")
    mutations = (
        healthy.replace("uv audit --locked", "uv audit"),
        healthy.replace("    wheel-smoke\n", "    wheel-smoke \\\n    audit\n"),
        re.sub(r"^audit:\n\s+uv audit --locked\n", "", healthy, flags=re.MULTILINE),
    )
    for mutated in mutations:
        assert mutated != healthy
        assert _validate_justfile_audit(mutated)
