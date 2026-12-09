# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Run the offline Allium specification gate and shared in-process spec verification."""

import argparse
import errno
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import alliumpy

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SPEC_DIR = Path("docs/specs")
SEVERITIES: tuple[str, ...] = ("error", "warning", "info")
SPEC_FAIL_ON = "warning"
SPEC_FAIL_ON_FINDINGS = True
SPEC_SUFFIX = ".allium"
LINK_LIMITS = frozenset({errno.ELOOP, errno.ENAMETOOLONG})
EXIT_TOOL_MISSING = 2

ReportRunner = Callable[[list[str]], alliumpy.Report]


class SpecGateError(RuntimeError):
    """Raised when in-process Allium specification verification fails."""


def failing_severities(fail_on: str = SPEC_FAIL_ON) -> frozenset[str]:
    """Return diagnostic severities at or above `fail_on` (matching `alliumpy gate`)."""
    try:
        threshold_idx = SEVERITIES.index(fail_on)
    except ValueError as exc:
        msg = f"spec-gate: unknown severity threshold: {fail_on!r}"
        raise ValueError(msg) from exc
    return frozenset(SEVERITIES[: threshold_idx + 1])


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
    """Return `github` when `GITHUB_ACTIONS` is set (and not false/0), else `text`."""
    source = os.environ if env is None else env
    raw = source.get("GITHUB_ACTIONS", "").strip()
    if raw and raw.lower() not in {"false", "0"}:
        return "github"
    return "text"


def build_gate_command(
    paths: Sequence[str],
    *,
    alliumpy_bin: str | None = None,
    output_format: str | None = None,
) -> list[str]:
    """Construct the `alliumpy gate` command using the single shared policy threshold."""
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


def _directory_id(directory: Path) -> tuple[int, int] | None:
    """Return `(st_dev, st_ino)` for `directory`, or None if link limits stop traversal."""
    try:
        dir_stat = directory.stat()
    except OSError as exc:
        if exc.errno in LINK_LIMITS:
            return None
        msg = f"spec-gate: cannot search directory {directory}: {exc.strerror or exc}"
        raise SpecGateError(msg) from exc
    return (dir_stat.st_dev, dir_stat.st_ino)


def _list_dir_entries(directory: Path) -> list[os.DirEntry[str]] | None:
    """Return sorted directory entries, or None if a link cycle stops traversal."""
    try:
        with os.scandir(directory) as entries:
            return sorted(entries, key=lambda entry: entry.name)
    except OSError as exc:
        if exc.errno in LINK_LIMITS:
            return None
        msg = f"spec-gate: cannot search directory {directory}: {exc.strerror or exc}"
        raise SpecGateError(msg) from exc


def _walk_spec_directory(
    directory: Path,
    discovered: set[Path],
    visited_dirs: set[tuple[int, int]],
) -> None:
    """Recursively collect `.allium` files, failing on unreadable directories."""
    dir_id = _directory_id(directory)
    if dir_id is None or dir_id in visited_dirs:
        return
    visited_dirs.add(dir_id)

    sorted_entries = _list_dir_entries(directory)
    if sorted_entries is None:
        return

    for entry in sorted_entries:
        entry_path = Path(entry.path)
        try:
            is_dir = entry.is_dir()
        except OSError as exc:
            if exc.errno not in LINK_LIMITS and not entry.name.endswith(SPEC_SUFFIX):
                msg = f"spec-gate: cannot search directory {entry_path}: {exc.strerror or exc}"
                raise SpecGateError(msg) from exc
            if exc.errno not in LINK_LIMITS and entry.name.endswith(SPEC_SUFFIX):
                discovered.add(entry_path.absolute())
            continue

        if is_dir:
            _walk_spec_directory(entry_path, discovered, visited_dirs)
        elif entry.name.endswith(SPEC_SUFFIX):
            discovered.add(entry_path.absolute())


def discover_spec_files(paths: Sequence[str | Path]) -> set[Path]:
    """Return the non-empty set of `.allium` spec files found under `paths`."""
    discovered: set[Path] = set()
    visited_dirs: set[tuple[int, int]] = set()
    targets = [Path(raw) for raw in paths]
    if not targets:
        targets = [DEFAULT_SPEC_DIR]

    for target in targets:
        if not target.exists():
            msg = f"spec-gate: spec path does not exist: {target}"
            raise SpecGateError(msg)
        if target.is_dir():
            _walk_spec_directory(target, discovered, visited_dirs)
        else:
            discovered.add(target.absolute())

    if not discovered:
        msg = "spec-gate: no .allium spec files found"
        raise SpecGateError(msg)
    return discovered


def _evaluate_single_report(
    kind: str,
    report: alliumpy.Report,
    expected_abs: set[Path],
    *,
    blocked_severities: frozenset[str],
    fail_on_findings: bool,
) -> list[str]:
    """Validate one report's stderr, exit status, file set, diagnostics, and findings."""
    errors: list[str] = []

    if report.stderr:
        errors.append(f"spec-gate: {kind} wrote stderr: {report.stderr.strip()}")
    if report.status != 0:
        errors.append(f"spec-gate: {kind} returned status={report.status}")

    reported_abs = {Path(file_report.spec_file).absolute() for file_report in report.files}
    missing = sorted(str(path) for path in expected_abs - reported_abs)
    unexpected = sorted(str(path) for path in reported_abs - expected_abs)
    if missing:
        errors.append(f"spec-gate: {kind} missing file report(s): {missing}")
    if unexpected:
        errors.append(f"spec-gate: {kind} unexpected file report(s): {unexpected}")

    for file_report in report.files:
        for diag in file_report.diagnostics:
            if diag.severity in blocked_severities:
                code_suffix = f" [{diag.code}]" if diag.code else ""
                errors.append(
                    f"{file_report.spec_file}:{diag.line}:{diag.col}: "
                    f"{diag.severity}: {diag.message}{code_suffix}"
                )
        if fail_on_findings:
            errors.extend(
                f"{file_report.spec_file}: finding {finding.type}: {finding.summary}"
                for finding in file_report.findings
            )

    return errors


def evaluate_reports(
    expected_files: set[Path],
    check_report: alliumpy.Report,
    analyse_report: alliumpy.Report,
    *,
    fail_on: str = SPEC_FAIL_ON,
    fail_on_findings: bool = SPEC_FAIL_ON_FINDINGS,
) -> list[str]:
    """Apply the shared gate policy to `alliumpy.check` and `alliumpy.analyse` reports."""
    if not expected_files:
        return ["spec-gate: no .allium spec files expected"]

    expected_abs = {path.absolute() for path in expected_files}
    blocked_severities = failing_severities(fail_on)
    return [
        *_evaluate_single_report(
            "check",
            check_report,
            expected_abs,
            blocked_severities=blocked_severities,
            fail_on_findings=fail_on_findings,
        ),
        *_evaluate_single_report(
            "analyse",
            analyse_report,
            expected_abs,
            blocked_severities=blocked_severities,
            fail_on_findings=fail_on_findings,
        ),
    ]


def check_specs_in_process(
    paths: Sequence[str | Path],
    *,
    check_fn: ReportRunner | None = None,
    analyse_fn: ReportRunner | None = None,
) -> tuple[alliumpy.Report, alliumpy.Report]:
    """Run `alliumpy.check` and `alliumpy.analyse` in process and enforce the gate policy."""
    expected_files = discover_spec_files(paths)
    target_args = [str(raw) for raw in paths] if paths else [str(DEFAULT_SPEC_DIR)]
    run_check = alliumpy.check if check_fn is None else check_fn
    run_analyse = alliumpy.analyse if analyse_fn is None else analyse_fn

    check_report = run_check(target_args)
    analyse_report = run_analyse(target_args)

    errors = evaluate_reports(expected_files, check_report, analyse_report)
    if errors:
        raise SpecGateError("\n".join(errors))
    return check_report, analyse_report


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
    """Invoke `alliumpy gate` with the shared policy and preserve its exact exit status."""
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
