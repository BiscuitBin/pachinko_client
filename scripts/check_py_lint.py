# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Verify ruff file discovery, banned-noqa suppressions, and py-lint positive controls."""

import argparse
import re
import shutil
import subprocess
import sys
import tokenize
from collections.abc import Iterable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

REQUIRED_ROOT_FILES: tuple[str, ...] = (
    "src/pachinko_client/__init__.py",
    "src/pachinko_client/cli.py",
    "tests/test_async.py",
    "scripts/check.py",
)

BANNED_MODULES: tuple[str, ...] = (
    "asyncio",
    "trio",
    "unittest",
    "unittest.mock",
    "mock",
    "pytest_mock",
    "httpx",
    "respx",
)

COPYRIGHT_FIXTURES: tuple[str, ...] = (
    "copyright_missing.py",
    "copyright_wrong_holder.py",
    "copyright_missing_spdx.py",
    "copyright_in_docstring.py",
)

PYTHON_SUFFIXES: frozenset[str] = frozenset({".py", ".pyi", ".pyw"})
BANNED_NOQA_CODES: frozenset[str] = frozenset({"TID", "TID251", "CPY", "CPY001"})
_NOQA_DIRECTIVE_RE = re.compile(
    r"#\s*(?:(?:ruff|flake8)\s*:\s*)?noqa\s*:\s*(?P<rest>[^\r\n#]*)",
    re.IGNORECASE,
)
_CODE_TOKEN_RE = re.compile(r"^(?:[A-Z]{1,8}[0-9]{1,4}|TID|CPY)$", re.IGNORECASE)


def _require_ruff() -> str:
    """Resolve the ruff executable living beside the active Python interpreter."""
    resolved = shutil.which("ruff", path=str(Path(sys.executable).parent))
    if resolved is None:
        resolved = shutil.which("ruff")
    if resolved is None:
        msg = "py-lint: ruff executable not found"
        raise RuntimeError(msg)
    return resolved


def _extract_noqa_codes(comment: str) -> list[str]:
    """Extract rule codes from every `# noqa: ...` directive in a comment."""
    codes: list[str] = []
    for match in _NOQA_DIRECTIVE_RE.finditer(comment):
        rest = match.group("rest").strip()
        for raw_part in rest.replace(",", " ").split():
            part = raw_part.strip()
            if not _CODE_TOKEN_RE.match(part):
                break
            codes.append(part.upper())
    return codes


def check_noqa_suppressions(paths: Iterable[Path], repo_root: Path) -> list[str]:
    """Fail if any Python comment contains a `noqa` suppressing TID251 or CPY001."""
    errors: list[str] = []
    resolved_root = repo_root.resolve()
    for path in paths:
        try:
            display = path.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            display = str(path)
        with tokenize.open(path) as handle:
            for token in tokenize.generate_tokens(handle.readline):
                if token.type != tokenize.COMMENT:
                    continue
                codes = _extract_noqa_codes(token.string)
                forbidden = [code for code in codes if code in BANNED_NOQA_CODES]
                if forbidden:
                    joined = ", ".join(forbidden)
                    line = token.start[0]
                    errors.append(
                        f"{display}:{line}: inline noqa suppression of {joined} is forbidden"
                    )
    return errors


def _discover_ruff_files(ruff_bin: str, repo_root: Path) -> tuple[list[str], set[Path]]:
    """Return any discovery errors and the resolved files returned by `ruff check --show-files`."""
    proc = subprocess.run(
        [ruff_bin, "check", "--show-files", "--config", str(repo_root / "ruff.toml"), "."],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stdout + proc.stderr).strip()
        return [
            f"py-lint: ruff check --show-files failed (exit {proc.returncode}): {detail}"
        ], set()

    discovered = {
        Path(line.strip()).resolve() for line in proc.stdout.splitlines() if line.strip()
    }
    return [], discovered


def check_ruff_discovered_files(ruff_bin: str, repo_root: Path) -> list[str]:
    """Verify `ruff check --show-files .` includes every source root and excludes fixtures."""
    errors, discovered = _discover_ruff_files(ruff_bin, repo_root)
    if errors:
        return errors

    errors.extend(
        f"py-lint: ruff did not discover required root file {rel}"
        for rel in REQUIRED_ROOT_FILES
        if (repo_root / rel).resolve() not in discovered
    )

    fixtures_dir = (repo_root / "tests" / "fixtures" / "py-lint-violation").resolve()
    errors.extend(
        f"py-lint: ruff normal discovery unexpectedly included fixture {path.name}"
        for path in discovered
        if fixtures_dir in path.parents
    )
    return errors


def _run_ruff_on_fixture(ruff_bin: str, repo_root: Path, fixture_path: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [
            ruff_bin,
            "check",
            "--no-cache",
            "--config",
            str(repo_root / "ruff.toml"),
            "--output-format",
            "concise",
            str(fixture_path),
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout + proc.stderr


def _check_ruff_fixture(ruff_bin: str, repo_root: Path, fixtures_dir: Path) -> list[str]:
    ruff_fixture = fixtures_dir / "ruff.py"
    if not ruff_fixture.is_file():
        return [f"py-lint: missing positive-control fixture {ruff_fixture}"]

    rc, output = _run_ruff_on_fixture(ruff_bin, repo_root, ruff_fixture)
    if rc != 1:
        return [f"py-lint: expected ruff exit 1 on ruff.py, got {rc}:\n{output.strip()}"]

    errors: list[str] = []
    if ": CPY001 " in output:
        errors.append("py-lint: positive-control fixture ruff.py must carry a valid copyright")

    errors.extend(
        f"py-lint: positive control ruff.py did not report {code}"
        for code in ("F401", "E501", "PT009")
        if f": {code} " not in output
    )
    errors.extend(
        f"py-lint: positive control ruff.py did not report TID251 for `{banned}`"
        for banned in BANNED_MODULES
        if f": TID251 `{banned}` is banned" not in output
    )
    return errors


def _check_copyright_fixtures(ruff_bin: str, repo_root: Path, fixtures_dir: Path) -> list[str]:
    errors: list[str] = []
    for name in COPYRIGHT_FIXTURES:
        fixture = fixtures_dir / name
        if not fixture.is_file():
            errors.append(f"py-lint: missing copyright positive-control fixture {fixture}")
            continue
        cpy_rc, cpy_out = _run_ruff_on_fixture(ruff_bin, repo_root, fixture)
        if cpy_rc != 1 or ": CPY001 " not in cpy_out:
            errors.append(
                f"py-lint: copyright control {name} failed to report CPY001 with exit 1 "
                f"(exit={cpy_rc}):\n{cpy_out.strip()}"
            )
    return errors


def check_positive_controls(ruff_bin: str, repo_root: Path) -> list[str]:
    """Verify ruff fails with exit 1 and reports every expected control violation."""
    fixtures_dir = repo_root / "tests" / "fixtures" / "py-lint-violation"
    return [
        *_check_ruff_fixture(ruff_bin, repo_root, fixtures_dir),
        *_check_copyright_fixtures(ruff_bin, repo_root, fixtures_dir),
    ]


def _ruff_checked_python_files(discovered: set[Path], repo_root: Path) -> list[Path]:
    """Return every Python/stub file Ruff checks plus the positive-control fixtures."""
    candidates = {path for path in discovered if path.suffix in PYTHON_SUFFIXES}
    fixtures_dir = repo_root / "tests" / "fixtures" / "py-lint-violation"
    if fixtures_dir.is_dir():
        candidates.update(
            path.resolve()
            for path in fixtures_dir.rglob("*")
            if path.is_file() and path.suffix in PYTHON_SUFFIXES
        )
    return sorted(candidates)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Verify py-lint controls and noqa bans.")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root directory.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run all py-lint guards and exit non-zero on any failure."""
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    repo_root: Path = args.repo_root.resolve()
    try:
        ruff_bin = _require_ruff()
    except RuntimeError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2

    discovery_errors, discovered = _discover_ruff_files(ruff_bin, repo_root)
    files_to_scan = _ruff_checked_python_files(discovered, repo_root)
    errors = [
        *discovery_errors,
        *check_noqa_suppressions(files_to_scan, repo_root),
        *check_ruff_discovered_files(ruff_bin, repo_root),
        *check_positive_controls(ruff_bin, repo_root),
    ]
    if errors:
        for line in errors:
            sys.stderr.write(f"{line}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
