# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Run the verified lychee binary offline with directory-anchored exclude_path regexes."""

import json
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

LYCHEE_VERSION_PREFIX = "LYCHEE_VERSION="


def anchor_exclude_pattern(entry: str) -> str:
    """Anchor an unanchored directory name so `-git` or `-github` filenames are never excluded."""
    trimmed = entry.strip("/\\")
    if not trimmed:
        return entry
    return rf"(?:^|[/\\]){re.escape(trimmed)}(?:[/\\]|$)"


def _format_toml_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ", ".join(_format_toml_value(item) for item in value) + "]"
    msg = f"check-links: unsupported lychee config value type: {type(value).__name__}"
    raise TypeError(msg)


def build_anchored_lychee_config(config_path: Path) -> str:
    """Read lychee.toml and emit an equivalent config with anchored exclude_path patterns."""
    with config_path.open("rb") as fh:
        raw = tomllib.load(fh)

    lines: list[str] = []
    for key, value in raw.items():
        if key == "exclude_path" and isinstance(value, list):
            anchored = [anchor_exclude_pattern(str(item)) for item in value]
            lines.append(f"{key} = {_format_toml_value(anchored)}")
        elif isinstance(value, dict):
            lines.append(f"[{key}]")
            for sub_key, sub_val in value.items():
                lines.append(f"{sub_key} = {_format_toml_value(sub_val)}")
        else:
            lines.append(f"{key} = {_format_toml_value(value)}")
    return "\n".join(lines) + "\n"


def _resolve_verified_lychee(repo_root: Path, expected_version: str | None) -> Path:
    """Resolve and verify the pinned lychee executable via install_hooks.py."""
    install_hooks = Path(__file__).with_name("install_hooks.py")
    proc = subprocess.run(
        [sys.executable, str(install_hooks), "--verify-lychee", "--print-path"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(detail or "check-links: failed to verify lychee binary")
    lychee_path = Path(proc.stdout.strip())
    if expected_version is not None and lychee_path.name != f"lychee-{expected_version}":
        msg = (
            f"check-links: expected verified binary lychee-{expected_version}, "
            f"got {lychee_path.name}"
        )
        raise RuntimeError(msg)
    return lychee_path


def _rewrite_args(
    argv: list[str],
    *,
    anchored_config: Path,
) -> tuple[str | None, Path, list[str]]:
    """Strip LYCHEE_VERSION=... and replace --config PATH with the anchored temporary config."""
    remaining = list(argv)
    expected_version: str | None = None
    if remaining and remaining[0].startswith(LYCHEE_VERSION_PREFIX):
        expected_version = remaining.pop(0).removeprefix(LYCHEE_VERSION_PREFIX)

    source_config = Path("lychee.toml")
    rewritten: list[str] = []
    idx = 0
    replaced_config = False
    while idx < len(remaining):
        token = remaining[idx]
        if token in {"--config", "-c"}:
            if idx + 1 >= len(remaining):
                msg = f"check-links: missing value after {token}"
                raise RuntimeError(msg)
            source_config = Path(remaining[idx + 1])
            rewritten.extend([token, str(anchored_config)])
            replaced_config = True
            idx += 2
            continue
        if token.startswith("--config="):
            source_config = Path(token.removeprefix("--config="))
            rewritten.append(f"--config={anchored_config}")
            replaced_config = True
            idx += 1
            continue
        rewritten.append(token)
        idx += 1

    if not replaced_config:
        rewritten = ["--config", str(anchored_config), *rewritten]
    return expected_version, source_config, rewritten


def _run_checked_links(raw_args: list[str], repo_root: Path) -> int:
    """Resolve verified lychee, write anchored config in a temp dir, and run lychee."""
    with tempfile.TemporaryDirectory(prefix="pachinko-lychee-cfg-") as tmp_str:
        tmp_config = Path(tmp_str) / "lychee.toml"
        expected_version, source_config, forward_args = _rewrite_args(
            raw_args,
            anchored_config=tmp_config,
        )
        lychee_bin = _resolve_verified_lychee(repo_root, expected_version)
        resolved_src = (
            source_config if source_config.is_absolute() else (repo_root / source_config)
        )
        if not resolved_src.is_file():
            msg = f"check-links: missing config file {resolved_src}"
            raise RuntimeError(msg)
        tmp_config.write_text(build_anchored_lychee_config(resolved_src), encoding="utf-8")
        proc = subprocess.run([str(lychee_bin), *forward_args], cwd=repo_root, check=False)
        return proc.returncode


def main(argv: list[str] | None = None) -> int:
    """Invoke the verified lychee binary offline with anchored directory exclusions."""
    raw_args = sys.argv[1:] if argv is None else argv
    repo_root = Path.cwd()
    try:
        return _run_checked_links(raw_args, repo_root)
    except (OSError, RuntimeError, tomllib.TOMLDecodeError, TypeError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
