# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Run the offline Allium specification gate."""

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

DEFAULT_SPEC_DIR = Path("docs/specs")
SPEC_FAIL_ON = "warning"
SPEC_FAIL_ON_FINDINGS = True
EXIT_TOOL_MISSING = 2


def resolve_alliumpy() -> str:
    """Resolve `alliumpy` beside the active Python interpreter before falling back to PATH."""
    sibling = Path(sys.executable).parent / "alliumpy"
    if sibling.is_file() and os.access(sibling, os.X_OK):
        return str(sibling)
    resolved = shutil.which("alliumpy")
    if resolved is None:
        msg = "spec-gate: executable not found: alliumpy"
        raise RuntimeError(msg)
    return resolved


def gate_format(env: Mapping[str, str] | None = None) -> str:
    """Return `github` when `GITHUB_ACTIONS` is present in the environment, else `text`."""
    source = os.environ if env is None else env
    return "github" if "GITHUB_ACTIONS" in source else "text"


def build_gate_command(
    paths: Sequence[str],
    *,
    alliumpy_bin: str | None = None,
    output_format: str | None = None,
) -> list[str]:
    """Construct the `alliumpy gate` command with the gate policy."""
    binary = alliumpy_bin or resolve_alliumpy()
    fmt = output_format or gate_format()
    targets = list(paths) if paths else [str(DEFAULT_SPEC_DIR)]
    cmd = [
        binary,
        "gate",
        "--fail-on",
        SPEC_FAIL_ON,
    ]
    if SPEC_FAIL_ON_FINDINGS:
        cmd.append("--fail-on-findings")
    cmd.extend(["--format", fmt, "--", *targets])
    return cmd


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run `alliumpy gate` offline over docs/specs or specified paths.",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="Optional spec files or directories (defaults to docs/specs).",
    )
    return parser.parse_args(list(argv))


def main(argv: Sequence[str] | None = None) -> int:
    """Invoke `alliumpy gate` and preserve its exact exit status."""
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    try:
        cmd = build_gate_command(args.paths)
    except RuntimeError as exc:
        sys.stderr.write(f"{exc}\n")
        return EXIT_TOOL_MISSING

    proc = subprocess.run(cmd, check=False)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
