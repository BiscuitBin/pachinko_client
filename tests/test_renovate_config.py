# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Contract tests for Renovate configuration coverage, schedule, approval, and exclusions."""

import copy
import json
import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RENOVATE_CONFIG = REPO_ROOT / "renovate.json"
PYPROJECT = REPO_ROOT / "pyproject.toml"
UV_LOCK = REPO_ROOT / "uv.lock"
PYTHON_VERSION = REPO_ROOT / ".python-version"
PRE_COMMIT_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
PRE_COMMIT_FIX = REPO_ROOT / ".pre-commit-fix.yaml"
SETUP_ACTION = REPO_ROOT / ".github" / "actions" / "setup" / "action.yml"

EXPECTED_SCHEMA = "https://docs.renovatebot.com/renovate-schema.json"
EARLY_MONDAY_CRON = "* 0-3 * * 1"
EARLY_MONDAY_PRESET = "schedule:earlyMondays"
THIRD_PARTY_REPO_RE = re.compile(r"^\s*-\s*repo:\s*https://github\.com/([^/\s]+/[^/\s]+?)\s*$")
REV_SHA_COMMENT_RE = re.compile(r"^\s*rev:\s*([0-9a-f]{40})\s+#\s*(v\d+(?:\.\d+)+)\s*$")
RE2_UNSUPPORTED_TOKENS = ("(?=", "(?!", "(?<=", "(?<!", "\\1", "\\2")
REGEX_LITERAL_FLAGS_SPLIT_MAX = 2


def _compile_renovate_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a Renovate `/pattern/` regex string into a Python `re.Pattern`."""
    if pattern.startswith("/") and pattern.count("/") >= REGEX_LITERAL_FLAGS_SPLIT_MAX:
        last_slash = pattern.rfind("/")
        raw = pattern[1:last_slash]
        return re.compile(raw)
    return re.compile(pattern)


def _has_early_monday_schedule(obj: dict[str, object]) -> bool:
    """Return True if config object sets an early-Monday schedule via preset or cron."""
    extends = obj.get("extends")
    if isinstance(extends, list) and EARLY_MONDAY_PRESET in extends:
        return True
    schedule = obj.get("schedule")
    return isinstance(schedule, list) and schedule == [EARLY_MONDAY_CRON]


def _extract_expected_prek_pins(config_path: Path) -> list[tuple[str, str, str]]:
    """Parse `(owner/repo, sha, vX.Y.Z)` tuples from a prek config file."""
    lines = config_path.read_text(encoding="utf-8").splitlines()
    pins: list[tuple[str, str, str]] = []
    for idx, line in enumerate(lines):
        repo_match = THIRD_PARTY_REPO_RE.match(line)
        if repo_match is None or idx + 1 >= len(lines):
            continue
        rev_match = REV_SHA_COMMENT_RE.match(lines[idx + 1])
        assert rev_match is not None, (
            f"unexpected rev line in {config_path.name}: {lines[idx + 1]!r}"
        )
        pins.append((repo_match.group(1), rev_match.group(1), rev_match.group(2)))
    return pins


def _check_required_managers_enabled(data: dict[str, object]) -> list[str]:
    """Ensure built-in managers required for pyproject/uv.lock/actions remain enabled."""
    errors: list[str] = []
    disabled = data.get("disabledManagers")
    if isinstance(disabled, list):
        errors.extend(
            f"required manager {mgr!r} must not be disabled"
            for mgr in ("pep621", "github-actions")
            if mgr in disabled
        )
    errors.extend(
        f"required manager {mgr!r} must stay enabled"
        for mgr in ("pep621", "github-actions")
        if isinstance(cfg := data.get(mgr), dict) and cfg.get("enabled") is False
    )
    return errors


def _check_lockfile_maintenance(data: dict[str, object]) -> list[str]:
    """Ensure lockFileMaintenance refreshes uv.lock weekly on Monday with approval."""
    lfm = data.get("lockFileMaintenance")
    if not isinstance(lfm, dict):
        return ["lockFileMaintenance must be configured as an object"]
    errors: list[str] = []
    if lfm.get("enabled") is not True:
        errors.append("lockFileMaintenance.enabled must be true")
    if lfm.get("dependencyDashboardApproval") is not True:
        errors.append("lockFileMaintenance.dependencyDashboardApproval must be true")
    if lfm.get("automerge") is not False:
        errors.append("lockFileMaintenance.automerge must be false")
    if not _has_early_monday_schedule(lfm):
        errors.append("lockFileMaintenance must use early-Monday schedule")
    return errors


def _check_vulnerability_alerts(data: dict[str, object]) -> list[str]:
    """Ensure Renovate vulnerability alerts cannot bypass approval, schedule, or automerge."""
    vuln = data.get("vulnerabilityAlerts")
    if not isinstance(vuln, dict):
        return ["vulnerabilityAlerts must be configured as an object"]
    if vuln.get("enabled") is False:
        return []
    errors: list[str] = []
    if vuln.get("dependencyDashboardApproval") is not True:
        errors.append("vulnerabilityAlerts.dependencyDashboardApproval must be true")
    if vuln.get("automerge") is not False:
        errors.append("vulnerabilityAlerts.automerge must be false")
    if not _has_early_monday_schedule(vuln):
        errors.append("vulnerabilityAlerts must use early-Monday schedule")
    return errors


def _check_top_level_policy(data: dict[str, object]) -> list[str]:
    """Validate schema, approval, schedule, automerge, pyenv, and lockFileMaintenance rules."""
    errors: list[str] = []
    if data.get("$schema") != EXPECTED_SCHEMA:
        errors.append(f"$schema must be {EXPECTED_SCHEMA!r}")

    extends = data.get("extends")
    if not isinstance(extends, list) or "config:recommended" not in extends:
        errors.append("extends must include 'config:recommended'")

    if data.get("dependencyDashboardApproval") is not True:
        errors.append("dependencyDashboardApproval must be true")
    if data.get("automerge") is not False:
        errors.append("automerge must be false")
    if data.get("updateNotScheduled") is not False:
        errors.append("updateNotScheduled must be false")
    if not _has_early_monday_schedule(data):
        errors.append("top-level config must specify early-Monday schedule")

    pyenv_cfg = data.get("pyenv")
    if not isinstance(pyenv_cfg, dict) or pyenv_cfg.get("enabled") is not False:
        errors.append("pyenv manager must be explicitly disabled so .python-version is manual")

    pre_commit_cfg = data.get("pre-commit")
    if not isinstance(pre_commit_cfg, dict) or pre_commit_cfg.get("enabled") is not False:
        errors.append(
            "pre-commit manager must be disabled so prek-hook customManager owns # vX.Y.Z"
        )

    errors.extend(_check_required_managers_enabled(data))
    errors.extend(_check_lockfile_maintenance(data))
    errors.extend(_check_vulnerability_alerts(data))
    return errors


def _as_str_list(value: object) -> list[str]:
    """Return string items when `value` is a list, otherwise an empty list."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _check_package_rules(data: dict[str, object]) -> list[str]:
    """Validate packageRules for `requires-python` exclusion, lychee tags, and grouping."""
    raw_rules = data.get("packageRules")
    if not isinstance(raw_rules, list):
        return ["packageRules must be a list"]

    rules = [rule for rule in raw_rules if isinstance(rule, dict)]
    disabled_dep_types = {
        dep_type
        for rule in rules
        if rule.get("enabled") is False
        for dep_type in _as_str_list(rule.get("matchDepTypes"))
    }

    errors: list[str] = []
    if "requires-python" not in disabled_dep_types:
        errors.append("packageRules must disable 'requires-python' so Python floor is manual")
    errors.extend(
        f"packageRules must not disable {kept_type!r}"
        for kept_type in ("project.dependencies", "dependency-groups", "build-system.requires")
        if kept_type in disabled_dep_types
    )

    if not any(
        "lycheeverse/lychee" in _as_str_list(rule.get("matchPackageNames"))
        and isinstance(rule.get("extractVersion"), str)
        and "lychee-" in str(rule.get("extractVersion"))
        for rule in rules
    ):
        errors.append("packageRules must strip 'lychee-' prefix on lycheeverse/lychee hook tags")

    if not any(
        "lycheeverse/lychee" in _as_str_list(rule.get("matchPackageNames"))
        and rule.get("groupName") == "lychee"
        for rule in rules
    ):
        errors.append("packageRules must group lycheeverse/lychee updates together")

    if not any(
        "DavidAnson/markdownlint-cli2" in _as_str_list(rule.get("matchPackageNames"))
        and rule.get("groupName") == "markdownlint-cli2"
        for rule in rules
    ):
        errors.append(
            "packageRules must group DavidAnson/markdownlint-cli2 updates across configs"
        )
    return errors


def _re2_to_python_regex(pattern: str) -> str:
    """Convert RE2/ECMAScript `(?<name>...)` groups to Python `(?P<name>...)` syntax."""
    return re.sub(r"\(\?<([A-Za-z_][A-Za-z0-9_]*)>", r"(?P<\1>", pattern)


def _validate_custom_manager_shape(manager: dict[str, object]) -> list[str]:
    """Validate RE2 compatibility and basic fields of one custom regex manager."""
    errors: list[str] = []
    if manager.get("customType") != "regex":
        errors.append(f"unsupported customType: {manager.get('customType')!r}")
        return errors
    file_patterns = manager.get("managerFilePatterns")
    match_strings = manager.get("matchStrings")
    if not isinstance(file_patterns, list) or not file_patterns:
        errors.append("customManager must declare non-empty managerFilePatterns")
    if not isinstance(match_strings, list) or not match_strings:
        errors.append("customManager must declare non-empty matchStrings")
    if isinstance(match_strings, list):
        for raw_pat in match_strings:
            if not isinstance(raw_pat, str):
                errors.append("matchStrings entry must be a string")
                continue
            errors.extend(
                f"matchStrings uses non-RE2 construct {token!r}"
                for token in RE2_UNSUPPORTED_TOKENS
                if token in raw_pat
            )
            try:
                re.compile(_re2_to_python_regex(raw_pat))
            except re.error as exc:
                errors.append(f"invalid matchStrings regex {raw_pat!r}: {exc}")
    return errors


def _match_manager_against_file(
    manager: dict[str, object],
    rel_path: str,
    content: str,
) -> list[re.Match[str]]:
    """Return regex matches if `rel_path` matches the custom manager's `managerFilePatterns`."""
    file_patterns = manager.get("managerFilePatterns")
    match_strings = manager.get("matchStrings")
    if not isinstance(file_patterns, list) or not isinstance(match_strings, list):
        return []
    if not any(
        isinstance(pat, str) and _compile_renovate_pattern(pat).search(rel_path)
        for pat in file_patterns
    ):
        return []
    matches: list[re.Match[str]] = []
    for raw_pat in match_strings:
        if isinstance(raw_pat, str):
            matches.extend(re.finditer(_re2_to_python_regex(raw_pat), content))
    return matches


def _collect_prek_matches(
    managers: list[dict[str, object]],
    rel: str,
    content: str,
) -> tuple[list[tuple[str, str, str]], bool]:
    """Collect prek pin matches and check whether autoReplaceStringTemplate keeps `# vX.Y.Z`."""
    found: list[tuple[str, str, str]] = []
    has_template = False
    for mgr in managers:
        if mgr.get("depTypeTemplate") != "prek-hook":
            continue
        template = mgr.get("autoReplaceStringTemplate")
        if (
            isinstance(template, str)
            and "{{{newDigest}}}" in template
            and " # {{{newValue}}}" in template
        ):
            has_template = True
        found.extend(
            (
                match.groupdict().get("depName", ""),
                match.groupdict().get("currentDigest", ""),
                match.groupdict().get("currentValue", ""),
            )
            for match in _match_manager_against_file(mgr, rel, content)
        )
    return found, has_template


def _check_prek_managers(managers: list[dict[str, object]], repo_root: Path) -> list[str]:
    """Verify prek customManagers match all third-party hook pins across both hook configs."""
    errors: list[str] = []
    has_template = False
    for rel in (".pre-commit-config.yaml", ".pre-commit-fix.yaml"):
        content = (repo_root / rel).read_text(encoding="utf-8")
        found, file_has_template = _collect_prek_matches(managers, rel, content)
        has_template = has_template or file_has_template
        expected = _extract_expected_prek_pins(repo_root / rel)
        if sorted(found) != sorted(expected):
            errors.append(
                f"prek customManager matches for {rel} ({found}) do not match {expected}"
            )
    if not has_template:
        errors.append(
            "prek customManager autoReplaceStringTemplate must write newDigest + # vX.Y.Z"
        )
    return errors


def _check_lychee_version_manager(managers: list[dict[str, object]], repo_root: Path) -> list[str]:
    """Verify the LYCHEE_VERSION customManager extracts the version in .pre-commit-config.yaml."""
    precommit_text = (repo_root / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    lychee_matches = [
        (
            match.groupdict().get("currentValue", ""),
            mgr.get("depNameTemplate"),
            mgr.get("extractVersionTemplate"),
        )
        for mgr in managers
        if mgr.get("depTypeTemplate") == "lychee-version"
        for match in _match_manager_against_file(mgr, ".pre-commit-config.yaml", precommit_text)
    ]
    if len(lychee_matches) != 1 or lychee_matches[0][1] != "lycheeverse/lychee":
        return [f"LYCHEE_VERSION customManager did not match cleanly: {lychee_matches!r}"]
    return []


def _check_rust_just_manager(managers: list[dict[str, object]], repo_root: Path) -> list[str]:
    """Verify the rust-just customManager tracks the pinned version in setup/action.yml."""
    setup_text = (repo_root / ".github" / "actions" / "setup" / "action.yml").read_text(
        encoding="utf-8"
    )
    just_matches = [
        (
            match.groupdict().get("currentValue", ""),
            mgr.get("datasourceTemplate"),
            mgr.get("versioningTemplate"),
        )
        for mgr in managers
        if mgr.get("depNameTemplate") == "rust-just"
        for match in _match_manager_against_file(
            mgr, ".github/actions/setup/action.yml", setup_text
        )
    ]
    if len(just_matches) != 1 or just_matches[0][1] != "pypi":
        return [f"rust-just customManager did not match action.yml: {just_matches!r}"]
    return []


def _check_custom_managers(data: dict[str, object], repo_root: Path) -> list[str]:
    """Verify custom regex managers cover prek hooks, LYCHEE_VERSION, and rust-just."""
    raw_managers = data.get("customManagers")
    if not isinstance(raw_managers, list):
        return ["customManagers must be a list"]

    errors: list[str] = []
    managers = [mgr for mgr in raw_managers if isinstance(mgr, dict)]
    for mgr in managers:
        errors.extend(_validate_custom_manager_shape(mgr))
    errors.extend(_check_prek_managers(managers, repo_root))
    errors.extend(_check_lychee_version_manager(managers, repo_root))
    errors.extend(_check_rust_just_manager(managers, repo_root))
    return errors


def _validate_renovate_config_data(data: object, repo_root: Path = REPO_ROOT) -> list[str]:
    """Validate all ticket 11 invariants against parsed `renovate.json` data."""
    if not isinstance(data, dict):
        return ["renovate.json root must be a JSON object"]
    return [
        *_check_top_level_policy(data),
        *_check_package_rules(data),
        *_check_custom_managers(data, repo_root),
    ]


def test_renovate_config_exists_is_strict_json_and_meets_invariants() -> None:
    """`renovate.json` is valid strict JSON and satisfies every ticket 11 requirement."""
    assert RENOVATE_CONFIG.is_file(), f"missing {RENOVATE_CONFIG}"
    raw = RENOVATE_CONFIG.read_text(encoding="utf-8")
    assert "\r" not in raw
    assert raw.endswith("\n")

    data: object = json.loads(raw)
    assert _validate_renovate_config_data(data) == []

    # Verify target files covered by built-in managers exist with expected pins.
    assert UV_LOCK.is_file()
    assert PYTHON_VERSION.is_file()
    assert "astral-sh/setup-uv@" in SETUP_ACTION.read_text(encoding="utf-8")
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    assert pyproject["build-system"]["requires"]
    assert pyproject["project"]["dependencies"]
    assert pyproject["dependency-groups"]["dev"]
    assert pyproject["project"]["requires-python"]


def test_prek_auto_replace_template_preserves_hook_test_format() -> None:
    """Rendered `autoReplaceStringTemplate` matches `test_hooks.py` `# vX.Y.Z` invariants."""
    data = json.loads(RENOVATE_CONFIG.read_text(encoding="utf-8"))
    managers = data["customManagers"]
    prek_mgr = next(mgr for mgr in managers if mgr.get("depTypeTemplate") == "prek-hook")
    template: str = prek_mgr["autoReplaceStringTemplate"]

    for rel in (".pre-commit-config.yaml", ".pre-commit-fix.yaml"):
        content = (REPO_ROOT / rel).read_text(encoding="utf-8")
        matches = _match_manager_against_file(prek_mgr, rel, content)
        assert matches
        for match in matches:
            groups = match.groupdict()
            rendered = (
                template.replace("{{{indentation}}}", groups["indentation"])
                .replace("{{{depName}}}", groups["depName"])
                .replace("{{{newDigest}}}", groups["currentDigest"])
                .replace("{{{newValue}}}", groups["currentValue"])
            )
            assert rendered == match.group(0)
            rev_line = rendered.splitlines()[1]
            assert REV_SHA_COMMENT_RE.match(rev_line), rev_line


def test_renovate_config_validator_catches_regressions() -> None:
    """Negative controls prove Renovate contract checks catch policy or coverage regressions."""
    healthy: dict[str, object] = json.loads(RENOVATE_CONFIG.read_text(encoding="utf-8"))
    assert _validate_renovate_config_data(healthy) == []

    def mutate(fn: object) -> dict[str, object]:
        cloned = copy.deepcopy(healthy)
        assert callable(fn)
        fn(cloned)
        return cloned

    mutations = [
        mutate(lambda d: d.update({"dependencyDashboardApproval": False})),
        mutate(lambda d: d.update({"automerge": True})),
        mutate(lambda d: d.update({"updateNotScheduled": True})),
        mutate(lambda d: d.pop("updateNotScheduled")),
        mutate(lambda d: d.pop("vulnerabilityAlerts")),
        mutate(lambda d: d["vulnerabilityAlerts"].update({"dependencyDashboardApproval": False})),
        mutate(lambda d: d["vulnerabilityAlerts"].update({"automerge": True})),
        mutate(lambda d: d["vulnerabilityAlerts"].update({"schedule": ["* * * * *"]})),
        mutate(lambda d: d.update({"extends": ["config:recommended"]})),
        mutate(lambda d: d.update({"pyenv": {"enabled": True}})),
        mutate(lambda d: d.pop("pyenv")),
        mutate(lambda d: d.update({"pre-commit": {"enabled": True}})),
        mutate(lambda d: d.pop("pre-commit")),
        mutate(lambda d: d["lockFileMaintenance"].update({"enabled": False})),
        mutate(lambda d: d["lockFileMaintenance"].update({"dependencyDashboardApproval": False})),
        mutate(lambda d: d["lockFileMaintenance"].update({"automerge": True})),
        mutate(lambda d: d["lockFileMaintenance"].update({"schedule": ["* * * * *"]})),
        mutate(lambda d: d.update({"disabledManagers": ["pep621"]})),
        mutate(lambda d: d.update({"disabledManagers": ["github-actions"]})),
        mutate(lambda d: d["packageRules"].pop(0)),
        mutate(lambda d: d.update({"customManagers": d["customManagers"][1:]})),
        mutate(
            lambda d: d["customManagers"][0].update(
                {
                    "autoReplaceStringTemplate": (
                        "{{{indentation}}}- repo: https://github.com/{{{depName}}}\n"
                        "{{{indentation}}}  rev: {{{newValue}}}"
                    )
                }
            )
        ),
        mutate(
            lambda d: d.update(
                {
                    "customManagers": [
                        m
                        for m in d["customManagers"]
                        if m.get("depTypeTemplate") != "lychee-version"
                    ]
                }
            )
        ),
        mutate(
            lambda d: d.update(
                {
                    "customManagers": [
                        m for m in d["customManagers"] if m.get("depNameTemplate") != "rust-just"
                    ]
                }
            )
        ),
    ]
    for mutated in mutations:
        assert mutated != healthy
        assert _validate_renovate_config_data(mutated)
