# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Scan working-tree files and staged index blobs for secrets before other checks run."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

BATCH_SIZE = 200
GITLEAKS_REPO_URL = "https://github.com/gitleaks/gitleaks"
GITLEAKS_REV_RE = re.compile(r"^\s*rev:\s*([0-9a-f]{40})\b")
SECRET_HOOK_IDS = ("gitleaks", "detect-private-key")


def _require_executable(name: str) -> str:
    """Resolve an executable on PATH or raise RuntimeError."""
    resolved = shutil.which(name)
    if resolved is None:
        msg = f"secret-scan: executable not found: {name}"
        raise RuntimeError(msg)
    return resolved


def _resolve_prek() -> str:
    """Resolve prek from the current Python environment before falling back to PATH."""
    sibling = Path(sys.executable).parent / "prek"
    if sibling.is_file() and os.access(sibling, os.X_OK):
        return str(sibling)
    return _require_executable("prek")


def _repo_root(git_bin: str, cwd: Path) -> Path:
    """Return the top-level directory of the current git worktree."""
    result = subprocess.run(
        [git_bin, "rev-parse", "--show-toplevel"],
        cwd=cwd,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        msg = f"secret-scan: not inside a git worktree: {detail}"
        raise RuntimeError(msg)
    return Path(os.fsdecode(result.stdout.rstrip(b"\r\n")))


def _hook_env(repo_root: Path) -> dict[str, str]:
    """Build subprocess environment isolated from foreign virtualenvs and GitHub tokens."""
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env.pop("GITHUB_TOKEN", None)
    env.pop("GH_TOKEN", None)
    env["UV_PROJECT_ENVIRONMENT"] = str(repo_root / ".venv")
    return env


def _list_candidate_files(git_bin: str, repo_root: Path) -> list[str]:
    """List tracked, staged, and non-ignored untracked regular files relative to repo_root."""
    # Honour only repository-controlled .gitignore files, matching scripts/check.py.
    result = subprocess.run(
        [
            git_bin,
            "-c",
            f"core.excludesFile={os.devnull}",
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-per-directory=.gitignore",
        ],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        msg = f"secret-scan: failed to list repository files: {detail}"
        raise RuntimeError(msg)

    raw_entries = sorted(
        {os.fsdecode(entry) for entry in result.stdout.split(b"\x00") if entry},
    )
    candidates: list[str] = []
    for raw_path in raw_entries:
        full = repo_root / raw_path
        if not full.is_symlink() and full.is_file():
            candidates.append(raw_path)
    return candidates


def _list_nul_paths(git_bin: str, repo_root: Path, *args: str) -> list[str]:
    """Run a git command emitting NUL-delimited repository paths and return decoded strings."""
    result = subprocess.run(
        [git_bin, *args],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        msg = f"secret-scan: git {' '.join(args)} failed: {detail}"
        raise RuntimeError(msg)
    return sorted({os.fsdecode(entry) for entry in result.stdout.split(b"\x00") if entry})


def _parse_gitleaks_rev(config_path: Path) -> str:
    """Return the pinned 40-hex commit SHA for gitleaks from .pre-commit-config.yaml."""
    lines = config_path.read_text(encoding="utf-8").splitlines()
    for idx, line in enumerate(lines):
        if line.strip() == f"- repo: {GITLEAKS_REPO_URL}" and idx + 1 < len(lines):
            match = GITLEAKS_REV_RE.match(lines[idx + 1])
            if match is not None:
                return match.group(1)
    msg = f"secret-scan: could not locate pinned {GITLEAKS_REPO_URL} rev in {config_path.name}"
    raise RuntimeError(msg)


def _resolve_gitleaks_binary(prek_bin: str, repo_root: Path, env: dict[str, str]) -> Path:
    """Locate the cached gitleaks binary matching .pre-commit-config.yaml's pinned revision."""
    rev = _parse_gitleaks_rev(repo_root / ".pre-commit-config.yaml")
    cache_proc = subprocess.run(
        [prek_bin, "cache", "dir"],
        cwd=repo_root,
        env=env,
        capture_output=True,
        check=False,
    )
    if cache_proc.returncode != 0:
        detail = cache_proc.stderr.decode("utf-8", errors="replace").strip()
        msg = f"secret-scan: failed to query prek cache dir: {detail}"
        raise RuntimeError(msg)

    cache_dir = Path(os.fsdecode(cache_proc.stdout.rstrip(b"\r\n")))
    hooks_dir = cache_dir / "hooks"
    if hooks_dir.is_dir():
        for hook_dir in sorted(hooks_dir.iterdir()):
            meta_path = hook_dir / ".prek-hook.json"
            if not meta_path.is_file():
                continue
            try:
                meta: object = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(meta, dict):
                continue
            repo_meta = meta.get("repo")
            if (
                isinstance(repo_meta, dict)
                and repo_meta.get("url") == GITLEAKS_REPO_URL
                and repo_meta.get("rev") == rev
            ):
                exe_name = "gitleaks.exe" if sys.platform == "win32" else "gitleaks"
                candidate = hook_dir / "bin" / exe_name
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return candidate

    msg = "secret-scan: cached gitleaks binary not found; run `just initialize`"
    raise RuntimeError(msg)


def _materialize_staged_blobs(
    git_bin: str,
    repo_root: Path,
    tmp_root: Path,
    diff_paths: list[str],
) -> list[str]:
    """Write staged regular blobs into tmp_root and return their relative POSIX paths."""
    stage_proc = subprocess.run(
        [git_bin, "ls-files", "-z", "--stage", "--", *diff_paths],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if stage_proc.returncode != 0:
        detail = stage_proc.stderr.decode("utf-8", errors="replace").strip()
        msg = f"secret-scan: git ls-files --stage failed: {detail}"
        raise RuntimeError(msg)

    written: list[str] = []
    for raw_entry in stage_proc.stdout.split(b"\x00"):
        if not raw_entry:
            continue
        meta_bytes, _, path_bytes = raw_entry.partition(b"\t")
        mode = meta_bytes.split(b" ", 1)[0]
        if mode not in {b"100644", b"100755"} or not path_bytes:
            continue
        rel_path = os.fsdecode(path_bytes)
        blob_proc = subprocess.run(
            [git_bin, "cat-file", "-p", f":0:{rel_path}"],
            cwd=repo_root,
            capture_output=True,
            check=False,
        )
        if blob_proc.returncode != 0:
            continue
        dest = tmp_root / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob_proc.stdout)
        written.append(rel_path)
    return written


@dataclass(frozen=True)
class _ScanContext:
    """Resolved tools and paths for scanning staged index blobs."""

    git_bin: str
    prek_bin: str
    gitleaks_bin: Path
    repo_root: Path
    env: dict[str, str]


def _scan_differing_index_blobs(ctx: _ScanContext, diff_paths: list[str]) -> int:
    """Materialize index-only or modified staged blobs into a temp dir and scan them."""
    with tempfile.TemporaryDirectory(prefix="pachinko-staged-scan-") as tmp_str:
        tmp_root = Path(tmp_str)
        written_paths = _materialize_staged_blobs(
            ctx.git_bin,
            ctx.repo_root,
            tmp_root,
            diff_paths,
        )
        if not written_paths:
            return 0

        init_proc = subprocess.run(
            [ctx.git_bin, "init", "--quiet"],
            cwd=tmp_root,
            capture_output=True,
            check=False,
        )
        if init_proc.returncode != 0:
            sys.stderr.write("secret-scan: failed to initialize temporary scan directory\n")
            return 2

        gitleaks_ignore = ctx.repo_root / ".gitleaksignore"
        if gitleaks_ignore.is_file():
            shutil.copy2(gitleaks_ignore, tmp_root / ".gitleaksignore")
        (tmp_root / ".pre-commit-config.yaml").write_text(
            "repos:\n  - repo: builtin\n    hooks:\n      - id: detect-private-key\n",
            encoding="utf-8",
        )

        for rel_path in written_paths:
            gl_proc = subprocess.run(
                [
                    str(ctx.gitleaks_bin),
                    "dir",
                    "--redact",
                    "--no-banner",
                    "--no-color",
                    "--log-level",
                    "warn",
                    "--verbose",
                    "--gitleaks-ignore-path",
                    ".",
                    "--",
                    rel_path,
                ],
                cwd=tmp_root,
                env=ctx.env,
                check=False,
            )
            if gl_proc.returncode != 0:
                return gl_proc.returncode

        for start in range(0, len(written_paths), BATCH_SIZE):
            batch = written_paths[start : start + BATCH_SIZE]
            pk_proc = subprocess.run(
                [ctx.prek_bin, "run", "detect-private-key", "--files", *batch],
                cwd=tmp_root,
                env=ctx.env,
                check=False,
            )
            if pk_proc.returncode != 0:
                return pk_proc.returncode

    return 0


def _scan_staged_index(
    git_bin: str,
    prek_bin: str,
    repo_root: Path,
    env: dict[str, str],
) -> int:
    """Scan staged Git index blobs directly without modifying the index or working tree."""
    cached_paths = _list_nul_paths(git_bin, repo_root, "ls-files", "-z", "--cached")
    if not cached_paths:
        return 0

    gitleaks_bin = _resolve_gitleaks_binary(prek_bin, repo_root, env)
    staged_proc = subprocess.run(
        [
            str(gitleaks_bin),
            "git",
            "--staged",
            "--redact",
            "--no-banner",
            "--no-color",
            "--log-level",
            "warn",
            "--verbose",
            "--gitleaks-ignore-path",
            ".",
            ".",
        ],
        cwd=repo_root,
        env=env,
        check=False,
    )
    if staged_proc.returncode != 0:
        return staged_proc.returncode

    diff_paths = _list_nul_paths(git_bin, repo_root, "diff-files", "-z", "--name-only")
    if not diff_paths:
        return 0
    ctx = _ScanContext(
        git_bin=git_bin,
        prek_bin=prek_bin,
        gitleaks_bin=gitleaks_bin,
        repo_root=repo_root,
        env=env,
    )
    return _scan_differing_index_blobs(ctx, diff_paths)


def main() -> int:
    """Run redacted secret and private-key scans over working-tree files and staged blobs."""
    try:
        git_bin = _require_executable("git")
        prek_bin = _resolve_prek()
        repo_root = _repo_root(git_bin, Path.cwd())
        files = _list_candidate_files(git_bin, repo_root)
    except RuntimeError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2

    env = _hook_env(repo_root)

    if files:
        for hook_id in SECRET_HOOK_IDS:
            for start in range(0, len(files), BATCH_SIZE):
                batch = files[start : start + BATCH_SIZE]
                proc = subprocess.run(
                    [prek_bin, "run", hook_id, "--files", *batch],
                    cwd=repo_root,
                    env=env,
                    check=False,
                )
                if proc.returncode != 0:
                    return proc.returncode

    try:
        return _scan_staged_index(git_bin, prek_bin, repo_root, env)
    except RuntimeError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
