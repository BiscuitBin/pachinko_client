# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for prek hook configuration, worktree-safe installation, and text hygiene."""

import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import respx2

from git_helpers import isolated_git_env

if TYPE_CHECKING:
    from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECK_TOML_SCRIPT = REPO_ROOT / "scripts" / "check_toml.py"
INSTALL_HOOKS_SCRIPT = REPO_ROOT / "scripts" / "install_hooks.py"
SECRET_SCAN_SCRIPT = REPO_ROOT / "scripts" / "secret_scan.py"
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REV_WITH_COMMENT_RE = re.compile(r"^\s*rev:\s*([0-9a-f]{40})\s+#\s*v\d+(?:\.\d+)+\s*$")
THIRD_PARTY_REPO_RE = re.compile(r"^\s*-\s*repo:\s*(https?://\S+)\s*$")

MUTATING_BUILTIN_IDS = frozenset(
    {
        "end-of-file-fixer",
        "fix-byte-order-marker",
        "mixed-line-ending",
        "trailing-whitespace",
    }
)


def _load_install_hooks_module() -> "ModuleType":
    """Load scripts/install_hooks.py as a module without mutating sys.path."""
    spec = importlib.util.spec_from_file_location("install_hooks", INSTALL_HOOKS_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return an isolated environment without ambient Git config/hooks or virtualenv leakage."""
    env = isolated_git_env(extra, strip_virtual_env=True)
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    venv_bin = Path(sys.executable).parent.resolve()
    path_entries = [
        entry
        for entry in env.get("PATH", "").split(os.pathsep)
        if entry and Path(entry).resolve() != venv_bin
    ]
    env["PATH"] = os.pathsep.join(path_entries)
    if extra is not None and "PATH" in extra:
        env["PATH"] = extra["PATH"]
    return env


def _require_bin(name: str) -> str:
    resolved = shutil.which(name)
    assert resolved is not None, f"{name} executable not found on PATH"
    return resolved


def _just_bin() -> str:
    search_path = os.pathsep.join(
        part for part in (os.environ.get("PATH", ""), str(Path.home() / ".local" / "bin")) if part
    )
    resolved = shutil.which("just", path=search_path)
    assert resolved is not None, "just executable not found on PATH or in ~/.local/bin"
    return resolved


def _prek_bin() -> Path:
    candidate = Path(sys.executable).parent / "prek"
    assert candidate.is_file(), f"prek not found beside {sys.executable}"
    return candidate


def _taplo_bin() -> Path:
    candidate = Path(sys.executable).parent / "taplo"
    assert candidate.is_file(), f"taplo not found beside {sys.executable}"
    return candidate


def _run_git(
    cwd: Path,
    *args: str,
    check_ok: bool = True,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [_require_bin("git"), *args],
        cwd=cwd,
        env=_clean_env(extra_env),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    if check_ok:
        assert proc.returncode == 0, f"git {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}"
    return proc


def _provision_worktree_venv(worktree: Path, *, include_runtime_tools: bool = False) -> None:
    """Create a per-worktree .venv containing prek (and optionally project tools) offline."""
    if include_runtime_tools:
        proc = subprocess.run(
            [_require_bin("uv"), "sync", "--locked", "--offline", "--quiet"],
            cwd=worktree,
            env=_clean_env({"UV_PROJECT_ENVIRONMENT": str(worktree / ".venv")}),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        return
    proc = subprocess.run(
        [
            _require_bin("uv"),
            "venv",
            "--offline",
            "--no-python-downloads",
            "--quiet",
            "--python",
            sys.executable,
            ".venv",
        ],
        cwd=worktree,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    (worktree / ".venv" / "bin" / "prek").symlink_to(_prek_bin())


def _init_hook_test_repo(repo: Path, config_yaml: str | None) -> Path:
    """Initialize a temporary git repo suitable for offline prek hook tests."""
    repo.mkdir(parents=True, exist_ok=True)
    _run_git(repo, "init")
    (repo / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "hook-test"\nversion = "0.0.0"\nrequires-python = ">=3.11"\n',
        encoding="utf-8",
    )
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    files_to_add = [".gitignore", "pyproject.toml", "uv.lock"]
    if config_yaml is not None:
        (repo / ".pre-commit-config.yaml").write_text(config_yaml, encoding="utf-8")
        files_to_add.append(".pre-commit-config.yaml")
    _run_git(repo, "add", *files_to_add)
    _run_git(repo, "commit", "-m", "initial")
    return repo


def _init_full_repo_for_gate(repo: Path) -> Path:
    """Copy the full repo gate files into a temporary git repository sharing .venv offline."""
    repo.mkdir(parents=True, exist_ok=True)
    _run_git(repo, "init")
    for rel in (
        ".coveragerc",
        ".editorconfig",
        ".gitignore",
        ".markdownlint-cli2.jsonc",
        ".pre-commit-config.yaml",
        ".pre-commit-fix.yaml",
        ".python-version",
        "Justfile",
        "LICENSE",
        "README.md",
        "_typos.toml",
        "lychee.toml",
        "mypy.ini",
        "pyproject.toml",
        "pytest.ini",
        "ruff.toml",
        "tach.toml",
        "taplo.toml",
        "uv.lock",
    ):
        (repo / rel).write_bytes((REPO_ROOT / rel).read_bytes())
    for folder in ("src", "scripts", "docs"):
        shutil.copytree(REPO_ROOT / folder, repo / folder)
    shutil.copytree(
        REPO_ROOT / "tests",
        repo / "tests",
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"),
    )
    _provision_worktree_venv(repo, include_runtime_tools=True)
    _run_git(repo, "add", "-A")
    _run_git(repo, "commit", "--no-verify", "-m", "initial")
    return repo


def _build_lychee_tarball(target: str, binary_bytes: bytes) -> bytes:
    """Build an in-memory .tar.gz matching upstream lychee release layout."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo(name=f"lychee-{target}/lychee")
        info.size = len(binary_bytes)
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(binary_bytes))
    return buf.getvalue()


@pytest.mark.parametrize("filename", [".pre-commit-config.yaml", ".pre-commit-fix.yaml"])
def test_third_party_hooks_are_pinned_to_commit_shas(filename: str) -> None:
    """Every third-party hook repo in prek configs uses a 40-hex SHA and # vX.Y.Z comment."""
    lines = (REPO_ROOT / filename).read_text(encoding="utf-8").splitlines()
    found_repos = 0
    for idx, line in enumerate(lines):
        repo_match = THIRD_PARTY_REPO_RE.match(line)
        if repo_match is None:
            continue
        found_repos += 1
        assert idx + 1 < len(lines), f"missing rev after {repo_match.group(1)}"
        rev_match = REV_WITH_COMMENT_RE.match(lines[idx + 1])
        assert rev_match is not None, (
            f"expected 40-hex rev with `# vX.Y.Z` comment after {repo_match.group(1)}, "
            f"got: {lines[idx + 1]!r}"
        )
        assert COMMIT_SHA_RE.match(rev_match.group(1))
    assert found_repos > 0


def test_check_config_ordering_fail_fast_and_taplo_verbatim() -> None:
    """Check config fails fast, runs secret scanning first, and keeps taplo.toml verbatim."""
    raw_lines = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8").splitlines()
    non_comment_lines = [line for line in raw_lines if not line.lstrip().startswith("#")]
    text = "\n".join(non_comment_lines)

    assert "fail_fast: true" in text
    for excluded in (r"\.git/", r"\.venv/", "ai_tmp/", "build/", "dist/", r"uv\.lock$"):
        assert excluded in text
    for hook_id in MUTATING_BUILTIN_IDS:
        assert f"id: {hook_id}" not in text
    assert "--write-changes" not in text
    assert "args: [--force-exclude]" in text
    for required_id in ("gitleaks", "detect-private-key", "verify-lychee", "lychee", "toml-check"):
        assert f"id: {required_id}" in text

    # Secret scans must run before source-printing hooks and verify-lychee before lychee.
    assert text.index("id: gitleaks") < text.index("id: py-lint")
    assert text.index("id: detect-private-key") < text.index("id: py-lint")
    assert text.index("id: gitleaks") < text.index("id: typos")
    assert text.index("id: verify-lychee") < text.index("id: lychee")

    # taplo.toml must remain verbatim without a [schema] section; lychee.toml keeps plain excludes.
    taplo_text = (REPO_ROOT / "taplo.toml").read_text(encoding="utf-8")
    assert "[schema]" not in taplo_text
    assert "scripts/check_toml.py" in (REPO_ROOT / "Justfile").read_text(encoding="utf-8")
    assert "RUFF_OUTPUT_FORMAT=concise" in text
    assert "scripts/check_links.py" in text
    lychee_text = (REPO_ROOT / "lychee.toml").read_text(encoding="utf-8")
    assert 'exclude_path = [".git", ".venv", "ai_tmp", "build", "dist"]' in lychee_text

    fix_text = (REPO_ROOT / ".pre-commit-fix.yaml").read_text(encoding="utf-8")
    for repair_id in (
        "end-of-file-fixer",
        "mixed-line-ending",
        "trailing-whitespace",
        "markdownlint-cli2",
    ):
        assert f"id: {repair_id}" in fix_text


def test_parse_lychee_pin_matches_repo_config() -> None:
    """parse_lychee_pin validates the real .pre-commit-config.yaml pin and # vX.Y.Z comment."""
    mod = _load_install_hooks_module()
    rev, version = mod.parse_lychee_pin(REPO_ROOT / ".pre-commit-config.yaml")
    assert COMMIT_SHA_RE.match(rev)
    assert re.match(r"^[0-9]+\.[0-9]+\.[0-9]+$", version)


@pytest.mark.parametrize(
    ("rev_comment", "arg_version", "expected_match"),
    [
        ("# v0.24.2", "0.25.0", "must match"),
        ("# lychee-v0.24.2", "0.24.2", "expected 40-hex rev with `# vX.Y.Z`"),
    ],
)
def test_parse_lychee_pin_rejects_invalid_comment_or_mismatch(
    tmp_path: Path,
    rev_comment: str,
    arg_version: str,
    expected_match: str,
) -> None:
    """parse_lychee_pin enforces `# vX.Y.Z` format and exact version match."""
    mod = _load_install_hooks_module()
    bad_config = tmp_path / ".pre-commit-config.yaml"
    bad_config.write_text(
        "repos:\n"
        "  - repo: https://github.com/lycheeverse/lychee\n"
        f"    rev: 2bba271688c1abb1503097a064e6c3bc1d1b6a9b {rev_comment}\n"
        "    hooks:\n"
        "      - id: lychee\n"
        f"        args: [LYCHEE_VERSION={arg_version}, --offline]\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match=expected_match):
        mod.parse_lychee_pin(bad_config)


def test_find_and_verify_warmed_lychee_binary(tmp_path: Path) -> None:
    """Binary verification checks existence, executable bit, and exact SHA-256 digest."""
    mod = _load_install_hooks_module()
    rev = "2bba271688c1abb1503097a064e6c3bc1d1b6a9b"
    version = "0.24.2"

    repo_dir = tmp_path / "repos" / "abc123"
    bin_dir = repo_dir / ".cargo" / "bin"
    bin_dir.mkdir(parents=True)
    (repo_dir / ".prek-repo.json").write_text(
        json.dumps({"repo": "https://github.com/lycheeverse/lychee", "rev": rev}),
        encoding="utf-8",
    )
    binary = bin_dir / f"lychee-{version}"
    payload = b"#!/bin/sh\necho lychee\n"
    expected_digest = hashlib.sha256(payload).hexdigest()

    # Missing binary fails verification.
    with pytest.raises(RuntimeError, match="missing"):
        mod.verify_lychee_binary(tmp_path, rev, version, expected_sha256=expected_digest)

    binary.write_bytes(payload)
    # Not executable yet.
    assert mod.find_warmed_lychee_binary(tmp_path, rev, version) is None
    with pytest.raises(RuntimeError, match="missing"):
        mod.verify_lychee_binary(tmp_path, rev, version, expected_sha256=expected_digest)

    binary.chmod(0o755)
    assert mod.find_warmed_lychee_binary(tmp_path, rev, version) == binary
    assert (
        mod.verify_lychee_binary(tmp_path, rev, version, expected_sha256=expected_digest) == binary
    )

    # Tampered binary fails digest check.
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        mod.verify_lychee_binary(tmp_path, rev, version, expected_sha256="0" * 64)


def test_warm_lychee_strips_credentials_and_verifies_checksums(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    respx2_router: respx2.MockRouter,
) -> None:
    """warm_lychee provisions via HTTPS via respx2 without tokens and verifies all digests."""
    mod = _load_install_hooks_module()
    install_text = INSTALL_HOOKS_SCRIPT.read_text(encoding="utf-8")
    assert "cargo-binstall" not in install_text
    assert "curl" not in install_text

    monkeypatch.setenv("GITHUB_TOKEN", "ghs_secret_do_not_send")
    monkeypatch.setenv("GH_TOKEN", "ghp_secret_do_not_send")
    clean_env = mod._env_without_tokens()  # noqa: SLF001  testing internal credential strip helper
    assert "GITHUB_TOKEN" not in clean_env
    assert "GH_TOKEN" not in clean_env

    target = "test-target"
    binary_bytes = b"#!/bin/sh\necho lychee-test\n"
    tar_bytes = _build_lychee_tarball(target, binary_bytes)
    good_asset = mod.LycheeReleaseAsset(
        target=target,
        archive_sha256=hashlib.sha256(tar_bytes).hexdigest(),
        binary_sha256=hashlib.sha256(binary_bytes).hexdigest(),
    )

    repo_dir = tmp_path / "cache" / "repos" / "lychee-repo"
    repo_dir.mkdir(parents=True)
    rev, version = mod.parse_lychee_pin(REPO_ROOT / ".pre-commit-config.yaml")
    (repo_dir / ".prek-repo.json").write_text(
        json.dumps({"repo": "https://github.com/lycheeverse/lychee", "rev": rev}),
        encoding="utf-8",
    )

    dest = repo_dir / ".cargo" / "bin" / f"lychee-{version}"
    url = f"https://github.com/lycheeverse/lychee/releases/download/lychee-v{version}/lychee-{target}.tar.gz"
    route = respx2_router.get(url).respond(HTTPStatus.OK, content=tar_bytes)

    # Non-HTTPS download URLs must be rejected immediately before any request is attempted.
    with pytest.raises(RuntimeError, match="unsupported download URL scheme"):
        mod.provision_lychee_from_url(
            "http://github.com/lycheeverse/lychee/releases/download/lychee.tar.gz",
            dest,
            good_asset,
        )
    assert respx2_router.calls.call_count == 0

    # Wrong archive digest fails before writing binary.
    bad_archive_asset = mod.LycheeReleaseAsset(
        target=target,
        archive_sha256="0" * 64,
        binary_sha256=good_asset.binary_sha256,
    )
    with pytest.raises(RuntimeError, match="archive SHA-256 mismatch"):
        mod.provision_lychee_from_url(url, dest, bad_archive_asset)
    assert not dest.exists()

    # Wrong binary digest fails before writing binary.
    bad_binary_asset = mod.LycheeReleaseAsset(
        target=target,
        archive_sha256=good_asset.archive_sha256,
        binary_sha256="f" * 64,
    )
    with pytest.raises(RuntimeError, match="binary SHA-256 mismatch"):
        mod.provision_lychee_from_url(url, dest, bad_binary_asset)
    assert not dest.exists()

    # Valid digests succeed through warm_lychee using the real installer path.
    monkeypatch.setenv("PREK_HOME", str(tmp_path / "cache"))
    installed = mod.warm_lychee(REPO_ROOT, str(_prek_bin()), download_url=url, asset=good_asset)
    assert installed == dest
    assert dest.read_bytes() == binary_bytes
    assert os.access(dest, os.X_OK)
    expected_downloads = 3
    assert route.call_count == expected_downloads
    for call in respx2_router.calls:
        hdrs = {k.lower(): v for k, v in call.request.headers.items()}
        assert "authorization" not in hdrs
        assert "ghs_secret_do_not_send" not in json.dumps(hdrs)
        assert "ghp_secret_do_not_send" not in json.dumps(hdrs)


def test_verify_lychee_cli_fails_when_binary_missing_in_cache(tmp_path: Path) -> None:
    """--verify-lychee and verify-lychee hook fail closed when the verified binary is missing."""
    empty_cache = tmp_path / "empty-prek-cache"
    empty_cache.mkdir()
    proc = subprocess.run(
        [sys.executable, str(INSTALL_HOOKS_SCRIPT), "--verify-lychee"],
        cwd=REPO_ROOT,
        env=_clean_env({"PREK_HOME": str(empty_cache)}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "missing verified lychee" in (proc.stdout + proc.stderr).lower()

    # Even if a bogus lychee binary exists at the cache path, checksum verification fails.
    mod = _load_install_hooks_module()
    rev, version = mod.parse_lychee_pin(REPO_ROOT / ".pre-commit-config.yaml")
    repo_dir = empty_cache / "repos" / "fake-lychee"
    bin_dir = repo_dir / ".cargo" / "bin"
    bin_dir.mkdir(parents=True)
    (repo_dir / ".prek-repo.json").write_text(
        json.dumps({"repo": "https://github.com/lycheeverse/lychee", "rev": rev}),
        encoding="utf-8",
    )
    bogus = bin_dir / f"lychee-{version}"
    bogus.write_text("#!/bin/sh\necho bogus\n", encoding="utf-8")
    bogus.chmod(0o755)

    mismatch_proc = subprocess.run(
        [sys.executable, str(INSTALL_HOOKS_SCRIPT), "--verify-lychee"],
        cwd=REPO_ROOT,
        env=_clean_env({"PREK_HOME": str(empty_cache)}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert mismatch_proc.returncode == 1
    assert "sha-256 mismatch" in (mismatch_proc.stdout + mismatch_proc.stderr).lower()

    # In a repo configured with fail_fast + verify-lychee before lychee, missing binary stops prek
    # before upstream's hook script can execute.
    marker = tmp_path / "upstream_ran"
    mini_cfg = (
        "fail_fast: true\n"
        "repos:\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: verify-lychee\n"
        "        name: verify lychee binary\n"
        '        entry: sh -c \'cd "$1" && exec "$2" "$3" --verify-lychee\' -- '
        f'"{REPO_ROOT}" "{sys.executable}" "{INSTALL_HOOKS_SCRIPT}"\n'
        "        language: system\n"
        "        pass_filenames: false\n"
        "      - id: lychee\n"
        "        name: lychee sentinel\n"
        f'        entry: sh -c "touch {marker}"\n'
        "        language: system\n"
        "        pass_filenames: false\n"
    )
    mini_repo = _init_hook_test_repo(tmp_path / "mini-repo", mini_cfg)
    (mini_repo / "README.md").write_text("# Hi\n", encoding="utf-8")
    _run_git(mini_repo, "add", "README.md")
    _run_git(mini_repo, "commit", "--no-verify", "-m", "readme")
    hook_proc = subprocess.run(
        [str(_prek_bin()), "run", "--all-files"],
        cwd=mini_repo,
        env=_clean_env({"PREK_HOME": str(empty_cache), "UV_OFFLINE": "1"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert hook_proc.returncode != 0
    assert "sha-256 mismatch" in (hook_proc.stdout + hook_proc.stderr).lower()
    assert not marker.exists()


def test_install_hooks_prepares_before_installing_and_refuses_foreign_hooks(
    tmp_path: Path,
) -> None:
    """Failed prepare leaves git hooks untouched, and foreign hooks are never clobbered."""
    # 1. Failed preparation must not install the git hook.
    repo_prep_fail = _init_hook_test_repo(
        tmp_path / "prep-fail",
        (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"),
    )
    _provision_worktree_venv(repo_prep_fail)
    # Use an invalid URL repo in config so prepare-hooks fails offline before installing hook.
    bad_cfg = (
        "repos:\n"
        "  - repo: https://127.0.0.1:1/nonexistent/hook\n"
        "    rev: " + ("a" * 40) + " # v0.0.1\n"
        "    hooks:\n"
        "      - id: noop\n"
    )
    (repo_prep_fail / ".pre-commit-config.yaml").write_text(bad_cfg, encoding="utf-8")
    prep_fail_proc = subprocess.run(
        [sys.executable, str(INSTALL_HOOKS_SCRIPT)],
        cwd=repo_prep_fail,
        env=_clean_env({"PREK_HOME": str(tmp_path / "isolated-prek-home")}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert prep_fail_proc.returncode != 0
    assert "prek" not in (repo_prep_fail / ".git" / "config").read_text(encoding="utf-8")
    assert not (repo_prep_fail / ".git" / "hooks" / "pre-commit").exists()

    # 2. Foreign .git/hooks/pre-commit script must not be overwritten or moved to .legacy.
    repo_foreign_script = _init_hook_test_repo(tmp_path / "foreign-script", "repos: []\n")
    _provision_worktree_venv(repo_foreign_script)
    foreign_hook = repo_foreign_script / ".git" / "hooks" / "pre-commit"
    foreign_body = "#!/bin/sh\necho custom-foreign-hook\nexit 0\n"
    foreign_hook.write_text(foreign_body, encoding="utf-8")
    foreign_hook.chmod(0o755)
    proc_script = subprocess.run(
        [sys.executable, str(INSTALL_HOOKS_SCRIPT), "--skip-prepare"],
        cwd=repo_foreign_script,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_script.returncode != 0
    assert "foreign" in (proc_script.stdout + proc_script.stderr).lower()
    assert foreign_hook.read_text(encoding="utf-8") == foreign_body
    assert not (repo_foreign_script / ".git" / "hooks" / "pre-commit.legacy").exists()
    assert "prek" not in (repo_foreign_script / ".git" / "config").read_text(encoding="utf-8")

    # 3. Foreign --git-dir shim hook must not be clobbered either.
    shim_dir = tmp_path / "foreign-shim-dir"
    (shim_dir / "hooks").mkdir(parents=True)
    shim_foreign = shim_dir / "hooks" / "pre-commit"
    shim_foreign.write_text(foreign_body, encoding="utf-8")
    shim_foreign.chmod(0o755)
    proc_shim = subprocess.run(
        [sys.executable, str(INSTALL_HOOKS_SCRIPT), "--skip-prepare", "--git-dir", str(shim_dir)],
        cwd=repo_foreign_script,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_shim.returncode != 0
    assert shim_foreign.read_text(encoding="utf-8") == foreign_body
    assert not (shim_dir / "hooks" / "pre-commit.legacy").exists()

    # 4. Foreign Git 2.54+ hook config or core.hooksPath must not be overridden.
    repo_foreign_cfg = _init_hook_test_repo(tmp_path / "foreign-cfg", "repos: []\n")
    _provision_worktree_venv(repo_foreign_cfg)
    _run_git(repo_foreign_cfg, "config", "--local", "hook.custom.event", "pre-commit")
    _run_git(repo_foreign_cfg, "config", "--local", "hook.custom.command", "true")
    proc_cfg = subprocess.run(
        [sys.executable, str(INSTALL_HOOKS_SCRIPT), "--skip-prepare"],
        cwd=repo_foreign_cfg,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_cfg.returncode != 0
    assert "prek" not in (repo_foreign_cfg / ".git" / "config").read_text(encoding="utf-8")

    repo_hooks_path = _init_hook_test_repo(tmp_path / "foreign-hooks-path", "repos: []\n")
    _provision_worktree_venv(repo_hooks_path)
    _run_git(repo_hooks_path, "config", "--local", "core.hooksPath", ".custom-hooks")
    proc_hp = subprocess.run(
        [sys.executable, str(INSTALL_HOOKS_SCRIPT), "--skip-prepare"],
        cwd=repo_hooks_path,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_hp.returncode != 0
    assert "core.hooksPath" in (proc_hp.stdout + proc_hp.stderr)


def _make_pre_254_git_env(wrapper_dir: Path) -> dict[str, str]:
    """Build a clean environment whose `git --version` reports Git 2.50.1 (< 2.54)."""
    wrapper_dir.mkdir(parents=True, exist_ok=True)
    real_git = _require_bin("git")
    wrapper = wrapper_dir / "git"
    wrapper.write_text(
        "#!/bin/sh\n"
        'for arg in "$@"; do\n'
        '  if [ "$arg" = "--version" ] || [ "$arg" = "version" ]; then\n'
        '    echo "git version 2.50.1"\n'
        "    exit 0\n"
        "  fi\n"
        "done\n"
        f'exec "{real_git}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    base_path = _clean_env().get("PATH", "")
    return {"PATH": f"{wrapper_dir}{os.pathsep}{base_path}"}


def _git_version_tuple(git_bin: str) -> tuple[int, int]:
    """Return the host git (major, minor) version tuple."""
    proc = subprocess.run([git_bin, "--version"], capture_output=True, text=True, check=True)
    match = re.search(r"(\d+)\.(\d+)", proc.stdout)
    assert match is not None, proc.stdout
    return (int(match.group(1)), int(match.group(2)))


def _setup_worktrees_and_install(
    tmp_path: Path,
    *,
    force_pre_254_shim: bool,
) -> tuple[Path, Path, Path, Path, dict[str, str] | None]:
    """Create primary, two initialized worktrees, and an uninitialized worktree, then install."""
    mod = _load_install_hooks_module()
    extra_env = _make_pre_254_git_env(tmp_path / "pre-254-git") if force_pre_254_shim else None
    expected_mode = (
        "shim"
        if force_pre_254_shim or _git_version_tuple(_require_bin("git")) < (2, 54)
        else "config"
    )
    builtin_config = (
        "repos:\n"
        "  - repo: builtin\n"
        "    hooks:\n"
        "      - id: check-yaml\n"
        "      - id: check-merge-conflict\n"
        "        args: [--assume-in-merge]\n"
    )
    primary = _init_hook_test_repo(tmp_path / "primary", config_yaml=None)
    wt1 = tmp_path / "wt1"
    wt2 = tmp_path / "wt2"
    wt_uninit = tmp_path / "wt-uninitialized"
    _run_git(primary, "worktree", "add", "-b", "branch-wt1", str(wt1))
    _run_git(primary, "worktree", "add", "-b", "branch-wt2", str(wt2))
    _run_git(primary, "worktree", "add", "-b", "branch-uninit", str(wt_uninit))

    for worktree in (wt1, wt2, wt_uninit):
        (worktree / ".pre-commit-config.yaml").write_text(builtin_config, encoding="utf-8")
        _run_git(worktree, "add", ".pre-commit-config.yaml")
        _run_git(worktree, "commit", "--no-verify", "-m", "add prek config")

    for worktree in (wt1, wt2):
        _provision_worktree_venv(worktree)

    for _ in range(2):
        install_proc = subprocess.run(
            [sys.executable, str(INSTALL_HOOKS_SCRIPT), "--skip-prepare"],
            cwd=wt1,
            env=_clean_env(extra_env),
            capture_output=True,
            text=True,
            check=False,
        )
        assert install_proc.returncode == 0, install_proc.stdout + install_proc.stderr

    git_for_check = str(
        (tmp_path / "pre-254-git" / "git") if force_pre_254_shim else _require_bin("git")
    )
    common_git_dir = primary / ".git"
    installed = mod.inspect_installed_hook(git_for_check, wt1)
    assert installed.mode == expected_mode
    config_text = (common_git_dir / "config").read_text(encoding="utf-8")
    shim_file = common_git_dir / "hooks" / "pre-commit"
    if expected_mode == "config":
        assert installed.location == common_git_dir / "config"
        assert "prek" in config_text
        assert not shim_file.exists()
    else:
        assert installed.location == shim_file
        assert shim_file.is_file()
        assert os.access(shim_file, os.X_OK)
        assert "prek-managed-pre-commit" not in config_text
    assert mod.HOOK_COMMAND in installed.content
    assert "prek" in installed.content
    assert ".venv" not in installed.content
    assert str(wt1) not in installed.content
    assert str(primary) not in installed.content
    return primary, wt1, wt2, wt_uninit, extra_env


def _exercise_shared_hook_across_worktrees(
    tmp_path: Path,
    *,
    force_pre_254_shim: bool,
) -> None:
    """Exercise two initialized worktrees, post-deletion hooks, and a pre-ticket sibling."""
    primary, wt1, wt2, wt_uninit, extra_env = _setup_worktrees_and_install(
        tmp_path,
        force_pre_254_shim=force_pre_254_shim,
    )

    # Pre-ticket sibling commits gracefully when both HEAD and index lack .pre-commit-config.yaml.
    (primary / "pre_ticket.txt").write_text("main before ticket 05\n", encoding="utf-8")
    _run_git(primary, "add", "pre_ticket.txt", extra_env=extra_env)
    pre_proc = _run_git(primary, "commit", "-m", "pre-ticket commit", extra_env=extra_env)
    assert pre_proc.returncode == 0

    # Worktree WITH .pre-commit-config.yaml but WITHOUT .venv fails closed instead of skipping.
    (wt_uninit / "note.yaml").write_text("ok: true\n", encoding="utf-8")
    _run_git(wt_uninit, "add", "note.yaml", extra_env=extra_env)
    uninit_commit = _run_git(
        wt_uninit,
        "commit",
        "-m",
        "uninit",
        check_ok=False,
        extra_env=extra_env,
    )
    assert uninit_commit.returncode != 0

    # Both initialized worktrees (wt1 and wt2) enforce hooks.
    for worktree, label in ((wt1, "wt1"), (wt2, "wt2")):
        bad_yaml = worktree / f"{label}-bad.yaml"
        bad_yaml.write_text("key: [unclosed\n", encoding="utf-8")
        _run_git(worktree, "add", bad_yaml.name, extra_env=extra_env)
        bad_proc = _run_git(
            worktree,
            "commit",
            "-m",
            "block",
            check_ok=False,
            extra_env=extra_env,
        )
        assert bad_proc.returncode != 0

        bad_yaml.write_text("key: valid\n", encoding="utf-8")
        _run_git(worktree, "add", bad_yaml.name, extra_env=extra_env)
        good_proc = _run_git(worktree, "commit", "-m", f"pass {label}", extra_env=extra_env)
        assert good_proc.returncode == 0

    # Remove wt1 (the worktree that installed the hook).
    _run_git(primary, "worktree", "remove", "--force", str(wt1), extra_env=extra_env)
    assert not wt1.exists()

    # After wt1 deletion: wt2 enforces hooks even with stale env vars, and primary still commits.
    stale_env = dict(extra_env) if extra_env is not None else {}
    stale_env.update(
        {
            "VIRTUAL_ENV": str(wt1 / ".venv"),
            "UV_PROJECT_ENVIRONMENT": str(wt1 / ".venv"),
        }
    )
    bad_after = wt2 / "wt2-after-bad.yaml"
    bad_after.write_text("key: [still-unclosed\n", encoding="utf-8")
    _run_git(wt2, "add", bad_after.name, extra_env=stale_env)
    assert (
        _run_git(
            wt2,
            "commit",
            "-m",
            "block after deletion",
            check_ok=False,
            extra_env=stale_env,
        ).returncode
        != 0
    )

    bad_after.write_text("key: valid-after\n", encoding="utf-8")
    _run_git(wt2, "add", bad_after.name, extra_env=stale_env)
    assert _run_git(wt2, "commit", "-m", "pass after", extra_env=stale_env).returncode == 0

    (primary / "pre_ticket_after.txt").write_text("still commits\n", encoding="utf-8")
    _run_git(primary, "add", "pre_ticket_after.txt", extra_env=stale_env)
    after_proc = _run_git(primary, "commit", "-m", "pre-ticket after", extra_env=stale_env)
    assert after_proc.returncode == 0


def test_shared_hook_two_worktrees_and_sibling_on_pre_ticket_branch(tmp_path: Path) -> None:
    """Two initialized worktrees enforce hooks across deletion under the host Git mode."""
    _exercise_shared_hook_across_worktrees(tmp_path, force_pre_254_shim=False)


def test_shared_hook_two_worktrees_shim_mode_under_pre_254_git(tmp_path: Path) -> None:
    """Git < 2.54 shim installation enforces identical multi-worktree and sibling semantics."""
    _exercise_shared_hook_across_worktrees(tmp_path, force_pre_254_shim=True)


@pytest.mark.parametrize("force_pre_254_shim", [False, True])
def test_shared_hook_fails_on_missing_config_when_in_head_or_index(
    tmp_path: Path,
    *,
    force_pre_254_shim: bool,
) -> None:
    """Unstaged or staged deletion of .pre-commit-config.yaml fails closed instead of passing."""
    extra_env = _make_pre_254_git_env(tmp_path / "pre-254-git") if force_pre_254_shim else None
    builtin_config = "repos:\n  - repo: builtin\n    hooks:\n      - id: check-yaml\n"
    repo = _init_hook_test_repo(tmp_path / "repo", config_yaml=builtin_config)
    _provision_worktree_venv(repo)

    install_proc = subprocess.run(
        [sys.executable, str(INSTALL_HOOKS_SCRIPT), "--skip-prepare"],
        cwd=repo,
        env=_clean_env(extra_env),
        capture_output=True,
        text=True,
        check=False,
    )
    assert install_proc.returncode == 0, install_proc.stdout + install_proc.stderr

    # Remove .pre-commit-config.yaml from working tree ONLY (unstaged deletion).
    cfg = repo / ".pre-commit-config.yaml"
    cfg.unlink()

    note = repo / "other.yaml"
    note.write_text("ok: true\n", encoding="utf-8")
    _run_git(repo, "add", note.name, extra_env=extra_env)

    # Committing another staged file with unstaged deletion must fail closed.
    unstaged_proc = _run_git(
        repo,
        "commit",
        "-m",
        "bypass attempt",
        check_ok=False,
        extra_env=extra_env,
    )
    assert unstaged_proc.returncode != 0
    assert "missing from the working tree" in (unstaged_proc.stdout + unstaged_proc.stderr)

    # Committing with -a while HEAD still has .pre-commit-config.yaml must also fail closed.
    commit_a_proc = _run_git(
        repo,
        "commit",
        "-a",
        "-m",
        "bypass via -a",
        check_ok=False,
        extra_env=extra_env,
    )
    assert commit_a_proc.returncode != 0
    assert "missing from the working tree" in (commit_a_proc.stdout + commit_a_proc.stderr)

    # Staging deletion (`git rm`) while HEAD still has it must also fail closed.
    _run_git(repo, "rm", "--quiet", ".pre-commit-config.yaml", extra_env=extra_env)
    staged_del_proc = _run_git(
        repo,
        "commit",
        "-m",
        "bypass via git rm",
        check_ok=False,
        extra_env=extra_env,
    )
    assert staged_del_proc.returncode != 0
    assert "missing from the working tree" in (staged_del_proc.stdout + staged_del_proc.stderr)

    # Restoring the config re-enables normal hook checks.
    _run_git(repo, "reset", "HEAD", "--", ".pre-commit-config.yaml", extra_env=extra_env)
    _run_git(repo, "checkout", "--", ".pre-commit-config.yaml", extra_env=extra_env)
    restored_proc = _run_git(
        repo,
        "commit",
        "-m",
        "commit with restored config",
        extra_env=extra_env,
    )
    assert restored_proc.returncode == 0


def test_shim_hook_contains_no_worktree_venv_path_and_passes_without_config(
    tmp_path: Path,
) -> None:
    """Legacy .git/hooks/pre-commit shim embeds no .venv path and passes through without config."""
    repo = _init_hook_test_repo(tmp_path / "repo", config_yaml=None)
    shim_git_dir = tmp_path / "shim-git-dir"
    shim_git_dir.mkdir()

    proc = subprocess.run(
        [
            sys.executable,
            str(INSTALL_HOOKS_SCRIPT),
            "--skip-prepare",
            "--git-dir",
            str(shim_git_dir),
        ],
        cwd=repo,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    shim = shim_git_dir / "hooks" / "pre-commit"
    assert shim.is_file()
    assert os.access(shim, os.X_OK)
    content = shim.read_text(encoding="utf-8")
    assert "prek" in content
    assert "hook-impl" in content
    assert ".venv" not in content
    assert str(repo) not in content

    # Running the shim directly in a checkout without .pre-commit-config.yaml exits 0.
    pass_through = subprocess.run(
        [str(shim)],
        cwd=repo,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert pass_through.returncode == 0, pass_through.stdout + pass_through.stderr


def test_secret_scan_stops_before_ruff_prints_source_excerpts(tmp_path: Path) -> None:
    """A token in a Python file with a ruff lint error never prints in commit or check output."""
    repo = _init_full_repo_for_gate(tmp_path / "gate-repo")
    install_proc = subprocess.run(
        [sys.executable, str(repo / "scripts" / "install_hooks.py"), "--skip-prepare"],
        cwd=repo,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert install_proc.returncode == 0, install_proc.stdout + install_proc.stderr

    token_parts = ["7Q4m", "K9xW", "2pL6", "nR8v", "T5bY", "3cZ1", "dF0h", "J4sK", "8uM2"]
    token_body = "".join(token_parts)
    fake_token = "gh" + "p_" + token_body

    leak_py = repo / "src" / "pachinko_client" / "leak.py"
    leak_py.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Module with both a lint error and a fake token."""\n\n'
        "import sys\n\n"
        f'API_TOKEN = "{fake_token}"\n',
        encoding="utf-8",
    )

    # 1. `just check` with untracked leak.py must catch secret first before ruff prints F401 line.
    just_bin = _just_bin()
    path_env = {"PATH": f"{Path(just_bin).parent}{os.pathsep}{os.environ.get('PATH', '')}"}
    check_untracked = subprocess.run(
        [just_bin, "check"],
        cwd=repo,
        env=_clean_env(path_env),
        capture_output=True,
        text=True,
        check=False,
    )
    untracked_out = check_untracked.stdout + check_untracked.stderr
    assert check_untracked.returncode != 0
    assert "REDACTED" in untracked_out
    assert fake_token not in untracked_out
    assert token_body not in untracked_out
    assert "F401" not in untracked_out

    # 2. `git commit` with staged leak.py must catch secret first before ruff prints F401 line.
    _run_git(repo, "add", "src/pachinko_client/leak.py")
    commit_proc = _run_git(
        repo,
        "commit",
        "-m",
        "blocked leak",
        check_ok=False,
        extra_env=path_env,
    )
    commit_out = commit_proc.stdout + commit_proc.stderr
    assert commit_proc.returncode != 0
    assert "REDACTED" in commit_out
    assert fake_token not in commit_out
    assert token_body not in commit_out
    assert "F401" not in commit_out

    # 3. `just check` with staged leak.py must also block before ruff prints F401 line.
    check_staged = subprocess.run(
        [just_bin, "check"],
        cwd=repo,
        env=_clean_env(path_env),
        capture_output=True,
        text=True,
        check=False,
    )
    staged_out = check_staged.stdout + check_staged.stderr
    assert check_staged.returncode != 0
    assert "REDACTED" in staged_out
    assert fake_token not in staged_out
    assert token_body not in staged_out
    assert "F401" not in staged_out


def test_gitleaks_blocks_secret_without_printing_value_or_scanning_ignored(
    tmp_path: Path,
) -> None:
    """The gitleaks hook rejects a fake token, redacts it, and ignores gitignored secrets."""
    repo = _init_hook_test_repo(
        tmp_path / "secret-repo",
        (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"),
    )
    (repo / ".gitignore").write_text(".venv/\n.env\n", encoding="utf-8")
    _run_git(repo, "add", ".gitignore")
    _run_git(repo, "commit", "-m", "ignore env")

    staged_parts = ["9X7k", "Q2mW", "4pL8", "nR5v", "T3bY", "6cZ1", "dF0h", "J8sK", "2uM4"]
    staged_body = "".join(staged_parts)
    staged_token = "gh" + "p_" + staged_body
    ignored_parts = ["4mP2", "zK9w", "7qL3", "vN8x", "B5tR", "1yH6", "cW0j", "M4sD", "8eF2"]
    ignored_body = "".join(ignored_parts)
    ignored_token = "gh" + "p_" + ignored_body

    clean = repo / "clean.txt"
    clean.write_text("nothing secret here\n", encoding="utf-8")
    candidate = repo / "leaked.txt"
    candidate.write_text(f'API_TOKEN = "{staged_token}"\n', encoding="utf-8")
    ignored = repo / ".env"
    ignored.write_text(f'IGNORED_TOKEN = "{ignored_token}"\n', encoding="utf-8")

    # Pass multiple files: gitleaks 8.30.1 only scopes to a single path per call,
    # so the hook loop must pass one path at a time to avoid scanning `.env`.
    proc = subprocess.run(
        [str(_prek_bin()), "run", "gitleaks", "--files", clean.name, candidate.name],
        cwd=repo,
        env=_clean_env({"UV_OFFLINE": "1"}),
        capture_output=True,
        text=True,
        check=False,
    )
    combined = proc.stdout + proc.stderr
    assert proc.returncode != 0, combined
    assert "REDACTED" in combined
    assert staged_token not in combined
    assert staged_body not in combined
    assert ".env" not in combined
    assert ignored_token not in combined
    assert ignored_body not in combined


def test_detect_private_key_blocks_without_printing_body(tmp_path: Path) -> None:
    """The builtin detect-private-key hook rejects PEM keys without printing key contents."""
    repo = _init_hook_test_repo(
        tmp_path / "key-repo",
        (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"),
    )
    sentinel_body = "synthetic-private-key-body-never-print"
    header = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
    footer = "-----END " + "OPENSSH PRIVATE KEY-----"
    candidate = repo / "key.txt"
    candidate.write_text(f"{header}\n{sentinel_body}\n{footer}\n", encoding="utf-8")

    proc = subprocess.run(
        [str(_prek_bin()), "run", "detect-private-key", "--files", candidate.name],
        cwd=repo,
        env=_clean_env({"UV_OFFLINE": "1"}),
        capture_output=True,
        text=True,
        check=False,
    )
    combined = proc.stdout + proc.stderr
    assert proc.returncode != 0, combined
    assert sentinel_body not in combined


def test_typos_reports_without_modifying_file(tmp_path: Path) -> None:
    """The typos hook reports spelling mistakes in read-only mode without rewriting files."""
    repo = _init_hook_test_repo(
        tmp_path / "typos-repo",
        (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"),
    )
    misspelling = "sen" + "tance"
    original = f"This {misspelling} has a spelling error.\n"
    candidate = repo / "prose.txt"
    candidate.write_text(original, encoding="utf-8")

    proc = subprocess.run(
        [str(_prek_bin()), "run", "typos", "--files", candidate.name],
        cwd=repo,
        env=_clean_env({"UV_OFFLINE": "1"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert candidate.read_text(encoding="utf-8") == original


def test_taplo_rejects_bad_formatting_and_duplicate_keys(tmp_path: Path) -> None:
    """check_toml.py ignores document schemas offline while catching format and key errors."""
    (tmp_path / "taplo.toml").write_text(
        (REPO_ROOT / "taplo.toml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    # 1. Valid TOML carrying unreachable `#:schema` and `$schema` directives must pass offline.
    directive_toml = tmp_path / "with_directive.toml"
    directive_toml.write_text(
        '#:schema https://127.0.0.1:1/unreachable-schema.json\nitems = ["a", "b"]\nkey = 1\n',
        encoding="utf-8",
    )
    field_toml = tmp_path / "with_schema_field.toml"
    field_toml.write_text(
        '"$schema" = "https://127.0.0.1:1/unreachable-schema-field.json"\nkey = 2\n',
        encoding="utf-8",
    )
    ok_proc = subprocess.run(
        [sys.executable, str(CHECK_TOML_SCRIPT), "--cwd", str(tmp_path)],
        cwd=REPO_ROOT,
        env=_clean_env({"PATH": f"{_taplo_bin().parent}{os.pathsep}{_clean_env()['PATH']}"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stdout + ok_proc.stderr

    # 2. Badly formatted schema-bearing TOML is still rejected.
    directive_toml.write_text(
        '#:schema https://127.0.0.1:1/unreachable-schema.json\nitems = ["a", "b"]\nkey   =   1\n',
        encoding="utf-8",
    )
    fmt_bad = subprocess.run(
        [sys.executable, str(CHECK_TOML_SCRIPT), "--cwd", str(tmp_path)],
        cwd=REPO_ROOT,
        env=_clean_env({"PATH": f"{_taplo_bin().parent}{os.pathsep}{_clean_env()['PATH']}"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert fmt_bad.returncode != 0, fmt_bad.stdout + fmt_bad.stderr

    # 3. Duplicate keys in schema-bearing TOML are still rejected by semantic lint.
    directive_toml.write_text(
        "#:schema https://127.0.0.1:1/unreachable-schema.json\nkey = 1\nkey = 2\n",
        encoding="utf-8",
    )
    dup_bad = subprocess.run(
        [sys.executable, str(CHECK_TOML_SCRIPT), "--cwd", str(tmp_path)],
        cwd=REPO_ROOT,
        env=_clean_env({"PATH": f"{_taplo_bin().parent}{os.pathsep}{_clean_env()['PATH']}"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert dup_bad.returncode != 0, dup_bad.stdout + dup_bad.stderr
    assert "conflicting keys" in (dup_bad.stdout + dup_bad.stderr).lower()

    # 4. Syntax errors in schema-bearing TOML are still rejected.
    directive_toml.write_text(
        "#:schema https://127.0.0.1:1/unreachable-schema.json\n[unclosed\n",
        encoding="utf-8",
    )
    syn_bad = subprocess.run(
        [sys.executable, str(CHECK_TOML_SCRIPT), "--cwd", str(tmp_path)],
        cwd=REPO_ROOT,
        env=_clean_env({"PATH": f"{_taplo_bin().parent}{os.pathsep}{_clean_env()['PATH']}"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert syn_bad.returncode != 0, syn_bad.stdout + syn_bad.stderr


def test_fix_config_repairs_text_hygiene(tmp_path: Path) -> None:
    """Running .pre-commit-fix.yaml repairs trailing whitespace, CRLF, and missing EOF newline."""
    repo = _init_hook_test_repo(
        tmp_path / "fix-repo",
        (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"),
    )
    fix_config = repo / ".pre-commit-fix.yaml"
    fix_config.write_text(
        (REPO_ROOT / ".pre-commit-fix.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    candidate = repo / "messy.txt"
    candidate.write_bytes(b"hello   \r\nworld")
    markdown = repo / "note.md"
    markdown.write_bytes(b"# Note\n\nline one  \nline two\n")
    _run_git(repo, "add", ".pre-commit-fix.yaml", candidate.name, markdown.name)

    first = subprocess.run(
        [str(_prek_bin()), "run", "--all-files", "--config", str(fix_config)],
        cwd=repo,
        env=_clean_env({"UV_OFFLINE": "1"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert first.returncode != 0  # Fixed files in place on pass 1.
    assert candidate.read_bytes() == b"hello\nworld\n"
    assert markdown.read_bytes() == b"# Note\n\nline one  \nline two\n"

    second = subprocess.run(
        [str(_prek_bin()), "run", "--all-files", "--config", str(fix_config)],
        cwd=repo,
        env=_clean_env({"UV_OFFLINE": "1"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert second.returncode == 0, second.stdout + second.stderr


def _run_installed_commit(
    checkout: Path,
    message: str,
    *,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run `git commit` with just and clean PATH available to production hooks."""
    just_bin = _just_bin()
    base_path = _clean_env().get("PATH", "")
    env_override = dict(extra_env) if extra_env is not None else {}
    env_override["PATH"] = f"{Path(just_bin).parent}{os.pathsep}{base_path}"
    return _run_git(
        checkout,
        "commit",
        "-m",
        message,
        check_ok=False,
        extra_env=env_override,
    )


def _assert_lint_gate_on_commit(
    checkout: Path,
    label: str,
    *,
    extra_env: dict[str, str] | None,
) -> None:
    """Assert a Python lint error fails via py-lint on git commit and passes once fixed."""
    lint_py = checkout / "tests" / f"demo_{label}_lint.py"
    lint_py.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Production commit hook lint test module."""\n\n'
        "import sys\n",
        encoding="utf-8",
    )
    _run_git(checkout, "add", str(lint_py.relative_to(checkout)))
    lint_bad = _run_installed_commit(checkout, f"{label}: lint error", extra_env=extra_env)
    lint_out = lint_bad.stdout + lint_bad.stderr
    assert lint_bad.returncode != 0
    assert "hook id: py-lint" in lint_out, lint_out

    lint_py.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Production commit hook lint test module."""\n',
        encoding="utf-8",
    )
    _run_git(checkout, "add", str(lint_py.relative_to(checkout)))
    lint_ok = _run_installed_commit(checkout, f"{label}: lint fixed", extra_env=extra_env)
    assert lint_ok.returncode == 0, lint_ok.stdout + lint_ok.stderr


def _assert_secret_gate_on_commit(
    checkout: Path,
    label: str,
    *,
    extra_env: dict[str, str] | None,
) -> None:
    """Assert gitleaks rejects multi-file staged secret while ignoring .env decoy."""
    env_file = checkout / ".env"
    if not env_file.exists():
        (checkout / ".gitignore").write_text(
            (checkout / ".gitignore").read_text(encoding="utf-8") + ".env\n",
            encoding="utf-8",
        )
        _run_git(checkout, "add", ".gitignore")
        ign_commit = _run_installed_commit(checkout, f"{label}: ignore env", extra_env=extra_env)
        assert ign_commit.returncode == 0, ign_commit.stdout + ign_commit.stderr

    staged_body = "8QmZ2pKx9wLn4vRt" + "6bYc1zDf3hJs7kUm5nPq"
    staged_tok = "gh" + "p_" + staged_body
    ignored_body = "3mNx7wQp5kRt2bYv" + "8cZf4dHj6sKl9uMn1pWq"
    ignored_tok = "gh" + "p_" + ignored_body

    env_file.write_text(f'IGNORED_SECRET = "{ignored_tok}"\n', encoding="utf-8")
    clean_file = checkout / f"demo_{label}_clean.txt"
    note_file = checkout / f"demo_{label}_note.md"
    secret_file = checkout / f"demo_{label}_secret.txt"
    clean_file.write_text("clean line one.\n", encoding="utf-8")
    note_file.write_text("# Demo Note\n\nRelative [README](README.md) link.\n", encoding="utf-8")
    secret_file.write_text(f'STAGED_SECRET = "{staged_tok}"\n', encoding="utf-8")
    _run_git(checkout, "add", clean_file.name, note_file.name, secret_file.name)

    sec_bad = _run_installed_commit(checkout, f"{label}: staged secret", extra_env=extra_env)
    sec_out = sec_bad.stdout + sec_bad.stderr
    assert sec_bad.returncode != 0
    assert "hook id: gitleaks" in sec_out, sec_out
    assert "REDACTED" in sec_out
    assert staged_tok not in sec_out
    assert staged_body not in sec_out
    assert ".env" not in sec_out
    assert ignored_tok not in sec_out
    assert ignored_body not in sec_out

    secret_file.write_text("placeholder = value\n", encoding="utf-8")
    _run_git(checkout, "add", secret_file.name)
    sec_ok = _run_installed_commit(checkout, f"{label}: staged secret fixed", extra_env=extra_env)
    assert sec_ok.returncode == 0, sec_ok.stdout + sec_ok.stderr


def _assert_toml_gate_on_commit(
    checkout: Path,
    label: str,
    *,
    extra_env: dict[str, str] | None,
) -> None:
    """Assert bad TOML fails via toml-check on git commit and passes once formatted."""
    bad_toml = checkout / f"demo_{label}_bad.toml"
    bad_toml.write_text('items = ["a", "b"]\nkey   =   1\n', encoding="utf-8")
    _run_git(checkout, "add", bad_toml.name)
    toml_bad = _run_installed_commit(checkout, f"{label}: bad toml", extra_env=extra_env)
    toml_out = toml_bad.stdout + toml_bad.stderr
    assert toml_bad.returncode != 0
    assert "hook id: toml-check" in toml_out, toml_out

    bad_toml.write_text('items = ["a", "b"]\nkey = 1\n', encoding="utf-8")
    _run_git(checkout, "add", bad_toml.name)
    toml_ok = _run_installed_commit(checkout, f"{label}: fixed toml", extra_env=extra_env)
    assert toml_ok.returncode == 0, toml_ok.stdout + toml_ok.stderr


def _assert_commit_cycle_in_checkout(
    checkout: Path,
    label: str,
    *,
    extra_env: dict[str, str] | None = None,
) -> None:
    """Assert lint, staged+ignored secret, and bad-TOML rejections and fixes via git commit."""
    _assert_lint_gate_on_commit(checkout, label, extra_env=extra_env)
    _assert_secret_gate_on_commit(checkout, label, extra_env=extra_env)
    _assert_toml_gate_on_commit(checkout, label, extra_env=extra_env)


def test_production_commit_gates_across_primary_and_worktrees(tmp_path: Path) -> None:
    """Real git commits enforce all production report gates in primary, worktree, and post-rm."""
    primary = _init_full_repo_for_gate(tmp_path / "primary")
    wt1 = tmp_path / "wt1"
    wt2 = tmp_path / "wt2"
    _run_git(primary, "worktree", "add", "-b", "branch-wt1", str(wt1))
    _run_git(primary, "worktree", "add", "-b", "branch-wt2", str(wt2))
    for worktree in (wt1, wt2):
        _provision_worktree_venv(worktree, include_runtime_tools=True)

    install_proc = subprocess.run(
        [sys.executable, str(wt1 / "scripts" / "install_hooks.py"), "--skip-prepare"],
        cwd=wt1,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert install_proc.returncode == 0, install_proc.stdout + install_proc.stderr

    # Exercise primary checkout AND first linked worktree wt1.
    _assert_commit_cycle_in_checkout(primary, "primary")
    _assert_commit_cycle_in_checkout(wt1, "wt1")

    # Delete wt1 and verify surviving linked worktree wt2 still enforces every hook even with
    # stale virtualenv pointers referencing deleted wt1/.venv.
    _run_git(primary, "worktree", "remove", "--force", str(wt1))
    assert not wt1.exists()
    stale_env = {
        "VIRTUAL_ENV": str(wt1 / ".venv"),
        "UV_PROJECT_ENVIRONMENT": str(wt1 / ".venv"),
    }
    _assert_commit_cycle_in_checkout(wt2, "wt2", extra_env=stale_env)


def test_commit_with_clean_staged_py_never_leaks_untracked_py_token(tmp_path: Path) -> None:
    """Committing a clean .py must never print source excerpts from untracked .py files."""
    repo = _init_full_repo_for_gate(tmp_path / "untracked-leak-repo")
    install_proc = subprocess.run(
        [sys.executable, str(repo / "scripts" / "install_hooks.py"), "--skip-prepare"],
        cwd=repo,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert install_proc.returncode == 0, install_proc.stdout + install_proc.stderr

    token_parts = ["4KxR", "9pQm", "2wLn", "7vZt", "6bYc", "1xDf", "3hJs", "8kUm", "5nPq"]
    token_body = "".join(token_parts)
    fake_token = "gh" + "p_" + token_body

    clean_py = repo / "src" / "pachinko_client" / "clean_staged.py"
    clean_py.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Clean staged Python module."""\n\n'
        "CLEAN_VALUE = 1\n",
        encoding="utf-8",
    )
    _run_git(repo, "add", str(clean_py.relative_to(repo)))

    # Non-ignored untracked .py holds a synthetic token directly on an E501/S105 flagged line.
    untracked_py = repo / "src" / "pachinko_client" / "untracked_work.py"
    untracked_py.write_text(
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Untracked module holding a flagged token."""\n\n'
        f'LONG_SECRET = "{fake_token}"  # {"padding " * 10}end\n',
        encoding="utf-8",
    )

    commit_proc = _run_installed_commit(repo, "commit clean file beside untracked leak")
    combined = commit_proc.stdout + commit_proc.stderr
    assert commit_proc.returncode != 0
    assert "hook id: py-lint" in combined, combined
    assert fake_token not in combined
    assert token_body not in combined
    assert "LONG_SECRET =" not in combined
    assert "untracked_work.py:" in combined


def test_secret_scan_catches_index_only_secrets_with_clean_worktree(tmp_path: Path) -> None:
    """scripts/secret_scan.py catches index-only tokens and keys without mutating repo state."""
    repo = _init_full_repo_for_gate(tmp_path / "index-only-repo")
    script = repo / "scripts" / "secret_scan.py"
    path_env = {"PATH": f"{_prek_bin().parent}{os.pathsep}{_clean_env()['PATH']}"}

    # 1. Stage a synthetic token, then overwrite the working-tree copy with benign text.
    token_parts = ["6ZpL", "3mKx", "8wRn", "2vQt", "9bYc", "4xDf", "7hJs", "5kUm", "1nPq"]
    token_body = "".join(token_parts)
    index_token = "gh" + "p_" + token_body
    target = repo / "index_only_secret.txt"
    target.write_text(f'API_TOKEN = "{index_token}"\n', encoding="utf-8")
    _run_git(repo, "add", target.name)
    clean_worktree_text = "completely clean working copy\n"
    target.write_text(clean_worktree_text, encoding="utf-8")

    staged_before = _run_git(repo, "ls-files", "--stage", target.name).stdout
    head_before = _run_git(repo, "rev-parse", "HEAD").stdout

    scan_proc = subprocess.run(
        [sys.executable, str(script)],
        cwd=repo,
        env=_clean_env(path_env),
        capture_output=True,
        text=True,
        check=False,
    )
    combined = scan_proc.stdout + scan_proc.stderr
    assert scan_proc.returncode != 0
    assert "REDACTED" in combined
    assert index_token not in combined
    assert token_body not in combined
    assert target.read_text(encoding="utf-8") == clean_worktree_text
    assert _run_git(repo, "ls-files", "--stage", target.name).stdout == staged_before
    assert _run_git(repo, "rev-parse", "HEAD").stdout == head_before

    # 2. Index-only PEM private key hidden under a clean working tree file is also caught.
    _run_git(repo, "reset", "HEAD", "--", target.name)
    target.unlink()

    key_file = repo / "staged_key.txt"
    sentinel_body = "synthetic-index-only-private-key-body"
    header = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
    footer = "-----END " + "OPENSSH PRIVATE KEY-----"
    key_file.write_text(f"{header}\n{sentinel_body}\n{footer}\n", encoding="utf-8")
    _run_git(repo, "add", key_file.name)
    key_file.write_text(clean_worktree_text, encoding="utf-8")

    key_scan = subprocess.run(
        [sys.executable, str(script)],
        cwd=repo,
        env=_clean_env(path_env),
        capture_output=True,
        text=True,
        check=False,
    )
    key_out = key_scan.stdout + key_scan.stderr
    assert key_scan.returncode != 0
    assert sentinel_body not in key_out
    assert key_file.read_text(encoding="utf-8") == clean_worktree_text


def test_check_links_anchors_exclusions_and_checks_dash_github_paths(tmp_path: Path) -> None:
    """check_links.py keeps lychee.toml verbatim while checking -git / -github markdown files."""
    # Verbatim check on repository lychee.toml.
    raw_lychee = (REPO_ROOT / "lychee.toml").read_text(encoding="utf-8")
    assert 'exclude_path = [".git", ".venv", "ai_tmp", "build", "dist"]' in raw_lychee

    repo = _init_full_repo_for_gate(tmp_path / "lychee-repo")
    # Also verify the real repository's 08-create-the-github-repository.md runs cleanly (no WARN).
    real_check = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "check_links.py"),
            "LYCHEE_VERSION=0.24.2",
            "--offline",
            "--config",
            "lychee.toml",
            "--no-progress",
            "--root-dir",
            ".",
            ".scratch/bootstrap/issues/08-create-the-github-repository.md",
        ],
        cwd=REPO_ROOT,
        env=_clean_env({"PATH": f"{_prek_bin().parent}{os.pathsep}{_clean_env()['PATH']}"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert real_check.returncode == 0, real_check.stdout + real_check.stderr
    assert "No files found" not in (real_check.stdout + real_check.stderr)

    # Control: a markdown path containing `-github` must have broken local links reported.
    dash_github_dir = repo / "notes-github"
    dash_github_dir.mkdir()
    dash_github_md = dash_github_dir / "guide-github.md"
    dash_github_md.write_text(
        "# Control\n\nBroken link: [missing](does-not-exist.md).\n",
        encoding="utf-8",
    )
    # Files under true `.venv/` directory exclusions must remain ignored.
    excluded_md = repo / ".venv" / "ignored-broken.md"
    excluded_md.write_text("[ignored](never-exists.md)\n", encoding="utf-8")

    check_links = repo / "scripts" / "check_links.py"
    env = _clean_env({"PATH": f"{_prek_bin().parent}{os.pathsep}{_clean_env()['PATH']}"})
    broken_proc = subprocess.run(
        [
            sys.executable,
            str(check_links),
            "LYCHEE_VERSION=0.24.2",
            "--offline",
            "--config",
            "lychee.toml",
            "--no-progress",
            "--root-dir",
            ".",
            "notes-github/guide-github.md",
            ".venv/ignored-broken.md",
        ],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    broken_out = broken_proc.stdout + broken_proc.stderr
    assert broken_proc.returncode != 0
    assert "does-not-exist.md" in broken_out
    assert "never-exists.md" not in broken_out
    assert "notes-github/guide-github.md: No files found" not in broken_out

    # Fixing the `-github` markdown link passes while `.venv/ignored-broken.md` stays excluded.
    (dash_github_dir / "does-not-exist.md").write_text("# Target\n", encoding="utf-8")
    fixed_proc = subprocess.run(
        [
            sys.executable,
            str(check_links),
            "LYCHEE_VERSION=0.24.2",
            "--offline",
            "--config",
            "lychee.toml",
            "--no-progress",
            "--root-dir",
            ".",
            "notes-github/guide-github.md",
            ".venv/ignored-broken.md",
        ],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    fixed_out = fixed_proc.stdout + fixed_proc.stderr
    assert fixed_proc.returncode == 0, fixed_out
    assert "never-exists.md" not in fixed_out
    assert "notes-github/guide-github.md: No files found" not in fixed_out
