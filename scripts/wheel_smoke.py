# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Build and smoke-test the pachinko-client wheel and source distribution offline.

By default, builds the sdist and wheel into a fresh temporary directory outside
the repository worktree so stale artifacts can never be picked up and nothing
is written to the worktree. Pre-built distributions can also be validated via
`--dist-dir DIR` or `--wheel PATH [--sdist PATH]`.
"""

import argparse
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

CLI_TRANSPORT_ERROR_EXIT = 10
_LEASE_ID = "0197c2f0-0000-7000-8000-000000000001"
# Every route command, with arguments that take it as far as the transport.
OFFLINE_PROBES: tuple[tuple[str, ...], ...] = (
    ("healthz",),
    ("readyz",),
    ("publish", "pocket", "record", "--rank", "1", "--payload-file", "record.json"),
    ("publish-batch", "--input", "record.json"),
    ("pull", "consumer"),
    ("lease", "consumer"),
    ("ack", _LEASE_ID, "consumer", "pocket", "record"),
    ("nack", _LEASE_ID, "consumer", "pocket", "record"),
    ("renew", _LEASE_ID, "consumer"),
    ("release", _LEASE_ID, "consumer"),
)
EXPECTED_PUBLIC_ALL: list[str] = [
    "DEFAULT_LEASE_HOLD_POLICY",
    "DEFAULT_TIMEOUT",
    "BadRequestError",
    "Batch",
    "BatchPublishOutcome",
    "BatchPublishResult",
    "BodyTooLargeError",
    "ClientClosedError",
    "ClientTimeout",
    "EqualRankError",
    "HealthStatus",
    "HeldLease",
    "HeldRecord",
    "InvalidArgumentError",
    "Lease",
    "LeaseHoldPolicy",
    "LeaseId",
    "LeaseLostError",
    "LeaseNotActiveError",
    "LeaseNotYoursError",
    "LeaseReleaseError",
    "Mark",
    "MarkConflictError",
    "MarkResult",
    "NoPocket",
    "NotReadyError",
    "NothingClaimed",
    "PachinkoClient",
    "PachinkoError",
    "PayloadTooLargeError",
    "PocketFate",
    "ProtocolError",
    "PublishOutcome",
    "PublishRecord",
    "PullResult",
    "PullTimeoutError",
    "PulledRecord",
    "ReadinessStatus",
    "RecordNotHeldError",
    "RefusalError",
    "ReleaseResult",
    "RenewResult",
    "RequestTimeoutError",
    "TooManyRowsError",
    "TransportError",
    "TransportTimeoutError",
    "__version__",
    "decode_payload",
    "encode_payload",
]
REQUIRED_SDIST_FILES = frozenset(
    {
        "PKG-INFO",
        "pyproject.toml",
        "README.md",
        "LICENSE",
        "src/pachinko_client/__init__.py",
        "src/pachinko_client/__main__.py",
        "src/pachinko_client/_client.py",
        "src/pachinko_client/_errors.py",
        "src/pachinko_client/_hold.py",
        "src/pachinko_client/_wire.py",
        "src/pachinko_client/cli.py",
        "src/pachinko_client/py.typed",
    }
)
ALLOWED_SDIST_TOP_LEVEL = frozenset(
    {
        ".gitignore",
        "PKG-INFO",
        "pyproject.toml",
        "README.md",
        "LICENSE",
        "src",
        "tests",
    }
)
FORBIDDEN_SDIST_PARTS = frozenset(
    {
        ".scratch",
        "ai_tmp",
        "tickets",
        "fixtures",
        ".github",
        ".git",
        ".venv",
        "__pycache__",
        ".DS_Store",
    }
)
REQUIRED_PACKAGE_FILES = frozenset(
    {
        "pachinko_client/__init__.py",
        "pachinko_client/__main__.py",
        "pachinko_client/_client.py",
        "pachinko_client/_errors.py",
        "pachinko_client/_hold.py",
        "pachinko_client/_wire.py",
        "pachinko_client/cli.py",
        "pachinko_client/py.typed",
    }
)
CLI_ONLY_MODULES = frozenset({"typer", "click", "rich"})
DEV_ONLY_MODULES = (
    "pytest",
    "inline_snapshot",
    "mypy",
    "ruff",
    "coverage",
    "trio",
    "respx2",
    "pact",
    "alliumpy",
    "tach",
)
EXPECTED_RUNTIME_DEPS = frozenset({"anyio", "httpx2", "typer"})
STRIPPED_ENV_VARS = frozenset(
    {
        "VIRTUAL_ENV",
        "UV_PROJECT_ENVIRONMENT",
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "PYTHONUSERBASE",
        "COVERAGE_FILE",
        "COVERAGE_RCFILE",
        "COVERAGE_PROCESS_START",
        "COVERAGE_PROCESS_CONFIG",
        "PACHINKO_BASE_URL",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
)


class _SmokeError(Exception):
    """Raised when a packaging or clean-environment smoke assertion fails."""


@dataclass(frozen=True)
class _SmokeContext:
    """Shared offline runtime settings for one smoke-test run."""

    uv_bin: str
    base_python: str
    repo_root: Path
    tmp_dir: Path
    env: dict[str, str]


def _fail(message: str) -> int:
    sys.stderr.write(f"wheel_smoke: {message}\n")
    return 1


def _base_python() -> str:
    """Return the base Python interpreter matching the active environment."""
    resolved = Path(sys.executable).resolve()
    prefix = Path(sys.prefix).resolve()
    if not resolved.is_relative_to(prefix):
        return str(resolved)
    candidate = (
        Path(sys.base_prefix) / "bin" / f"python{sys.version_info.major}.{sys.version_info.minor}"
    )
    if candidate.is_file():
        return str(candidate)
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def _clean_env(*, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return an offline subprocess environment free of ambient path overrides."""
    env = {k: v for k, v in os.environ.items() if k not in STRIPPED_ENV_VARS}
    env["UV_OFFLINE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONSAFEPATH"] = "1"
    if extra:
        env.update(extra)
    return env


def _run(
    cmd: Sequence[str],
    *,
    cwd: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(cmd),
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _format_cmd_failure(label: str, proc: subprocess.CompletedProcess[str]) -> str:
    detail = (proc.stderr or proc.stdout).strip()
    return f"{label} failed (exit {proc.returncode}): {detail}"


def _read_sdist_members(sdist_path: Path) -> tuple[set[str], set[str]]:
    """Read an sdist archive and return its top-level prefixes and relative member paths."""
    if not sdist_path.is_file() or not sdist_path.name.endswith(".tar.gz"):
        msg = f"invalid sdist path: {sdist_path}"
        raise _SmokeError(msg)

    try:
        with tarfile.open(sdist_path, "r:gz") as archive:
            members = archive.getmembers()
    except (OSError, tarfile.TarError) as exc:
        msg = f"cannot read sdist {sdist_path}: {exc}"
        raise _SmokeError(msg) from exc

    if not members:
        msg = f"sdist is empty: {sdist_path}"
        raise _SmokeError(msg)

    prefixes: set[str] = set()
    rel_paths: set[str] = set()
    for member in members:
        raw = member.name.strip("/")
        if not raw:
            continue
        parts = Path(raw).parts
        if member.name.startswith("/") or ".." in parts:
            msg = f"sdist contains unsafe path: {member.name!r}"
            raise _SmokeError(msg)
        prefixes.add(parts[0])
        if len(parts) > 1:
            rel_paths.add("/".join(parts[1:]))
    return prefixes, rel_paths


def _validate_sdist(sdist_path: Path) -> None:
    """Validate that the sdist archive contains required files and omits forbidden ones."""
    prefixes, rel_paths = _read_sdist_members(sdist_path)
    if len(prefixes) != 1 or not next(iter(prefixes)).startswith("pachinko_client-"):
        msg = (
            "sdist top-level directory must be 'pachinko_client-<version>', "
            f"found: {sorted(prefixes)}"
        )
        raise _SmokeError(msg)

    missing = sorted(REQUIRED_SDIST_FILES - rel_paths)
    if missing:
        msg = f"sdist is missing required files: {missing}"
        raise _SmokeError(msg)

    unexpected: list[str] = []
    forbidden: list[str] = []
    for rel in sorted(rel_paths):
        parts = Path(rel).parts
        if parts[0] not in ALLOWED_SDIST_TOP_LEVEL:
            unexpected.append(rel)
        if (
            any(part in FORBIDDEN_SDIST_PARTS for part in parts)
            or any(part == ".coverage" or part.startswith(".coverage.") for part in parts)
            or rel.endswith((".pyc", ".pyo"))
        ):
            forbidden.append(rel)

    if forbidden:
        msg = f"sdist contains forbidden files: {forbidden}"
        raise _SmokeError(msg)
    if unexpected:
        msg = f"sdist contains unexpected files outside allowlist: {unexpected}"
        raise _SmokeError(msg)


def _check_package_location(package_file: str | None, venv_dir: Path, repo_root: Path) -> None:
    """Confirm `pachinko_client` was imported from the clean venv, not the source tree."""
    if package_file is None:
        msg = "pachinko_client.__file__ is None"
        raise _SmokeError(msg)
    resolved = Path(package_file).resolve()
    venv_resolved = venv_dir.resolve()
    repo_resolved = repo_root.resolve()
    if resolved.is_relative_to(repo_resolved):
        msg = f"pachinko_client imported from source tree: {resolved}"
        raise _SmokeError(msg)
    if not resolved.is_relative_to(venv_resolved):
        msg = f"pachinko_client imported from outside clean venv ({venv_resolved}): {resolved}"
        raise _SmokeError(msg)


def _check_no_repo_pth(venv_dir: Path, repo_root: Path) -> None:
    """Ensure no .pth file in the clean venv points back into the repository."""
    repo_paths = {str(repo_root), str(repo_root.resolve())}
    for pth in venv_dir.rglob("*.pth"):
        content = pth.read_text(encoding="utf-8", errors="replace")
        if any(target in content for target in repo_paths):
            msg = f"clean venv .pth file {pth} references repository root {repo_root}"
            raise _SmokeError(msg)


def _check_no_dev_modules() -> None:
    """Verify dev-only packages did not leak into the clean runtime environment."""
    leaked_dev = [mod for mod in DEV_ONLY_MODULES if importlib.util.find_spec(mod) is not None]
    if leaked_dev:
        msg = f"dev-only modules leaked into clean runtime venv: {leaked_dev}"
        raise _SmokeError(msg)


def _classify_installed_files(
    version: str,
    expected_script: Path,
) -> tuple[bool, bool, set[str], list[str]]:
    """Partition installed distribution files into script, license, package, and stray entries."""
    recorded = importlib.metadata.files("pachinko-client")
    if not recorded:
        msg = "no installed files recorded for pachinko-client"
        raise _SmokeError(msg)

    dist_info = f"pachinko_client-{version}.dist-info/"
    script_found = False
    license_found = False
    package_files: set[str] = set()
    stray_files: list[str] = []

    for entry in recorded:
        posix = entry.as_posix()
        if Path(str(entry.locate())).resolve() == expected_script:
            script_found = True
        elif posix.startswith(dist_info):
            if posix == f"{dist_info}licenses/LICENSE":
                license_found = True
        elif posix.startswith("pachinko_client/"):
            package_files.add(posix)
        else:
            stray_files.append(posix)

    return script_found, license_found, package_files, stray_files


def _check_installed_files(version: str) -> None:
    """Verify the wheel installed the package files, license, and console script only."""
    expected_script = (Path(sys.executable).parent / "pachinko-client").resolve()
    script_found, license_found, package_files, stray_files = _classify_installed_files(
        version, expected_script
    )
    if not script_found:
        msg = f"console script {expected_script} is not recorded in distribution files"
        raise _SmokeError(msg)
    if not license_found:
        msg = f"missing license file pachinko_client-{version}.dist-info/licenses/LICENSE in wheel"
        raise _SmokeError(msg)
    missing_pkg = sorted(REQUIRED_PACKAGE_FILES - package_files)
    if missing_pkg:
        msg = f"wheel is missing required package files: {missing_pkg}"
        raise _SmokeError(msg)
    if stray_files:
        msg = f"wheel installed unexpected files outside pachinko_client/: {sorted(stray_files)}"
        raise _SmokeError(msg)


def _check_installed_metadata() -> None:
    """Verify core metadata, runtime dependencies, and console script entry point."""
    metadata = importlib.metadata.metadata("pachinko-client")
    if metadata["Requires-Python"] != ">=3.11":
        msg = f"Requires-Python is {metadata['Requires-Python']!r}, expected '>=3.11'"
        raise _SmokeError(msg)
    if metadata["License-Expression"] != "Apache-2.0":
        msg = f"License-Expression is {metadata['License-Expression']!r}, expected 'Apache-2.0'"
        raise _SmokeError(msg)
    classifiers = metadata.get_all("Classifier") or []
    if "Typing :: Typed" not in classifiers:
        msg = "classifier 'Typing :: Typed' is missing from wheel metadata"
        raise _SmokeError(msg)
    requires = importlib.metadata.requires("pachinko-client") or []
    req_names = {
        re.split(r"[<>=!~;\[\s]", req, maxsplit=1)[0].lower().replace("_", "-") for req in requires
    }
    if req_names != EXPECTED_RUNTIME_DEPS:
        msg = (
            f"runtime dependencies are {sorted(req_names)!r}, "
            f"expected {sorted(EXPECTED_RUNTIME_DEPS)!r}"
        )
        raise _SmokeError(msg)
    entry_points = sorted(
        (ep.group, ep.name, ep.value)
        for ep in importlib.metadata.distribution("pachinko-client").entry_points
    )
    if entry_points != [("console_scripts", "pachinko-client", "pachinko_client.cli:app")]:
        msg = f"unexpected entry points: {entry_points!r}"
        raise _SmokeError(msg)


def _run_api_checks(venv_dir: Path, repo_root: Path) -> str:
    """Run clean-environment API assertions with locked dependencies installed."""
    _check_no_repo_pth(venv_dir, repo_root)
    _check_no_dev_modules()

    preloaded_cli = sorted(
        name for name in sys.modules if name.partition(".")[0] in CLI_ONLY_MODULES
    )
    if preloaded_cli:
        msg = f"CLI modules preloaded before import pachinko_client: {preloaded_cli}"
        raise _SmokeError(msg)

    try:
        import pachinko_client  # noqa: PLC0415  Check happens in clean probe after guards.
    except Exception as exc:
        msg = f"import pachinko_client failed ({exc})"
        raise _SmokeError(msg) from exc

    loaded_cli = sorted(name for name in sys.modules if name.partition(".")[0] in CLI_ONLY_MODULES)
    if loaded_cli:
        msg = f"import pachinko_client loaded CLI stack modules: {loaded_cli}"
        raise _SmokeError(msg)

    _check_package_location(pachinko_client.__file__, venv_dir, repo_root)

    expected_version = importlib.metadata.version("pachinko-client")
    if not expected_version or pachinko_client.__version__ != expected_version:
        msg = (
            f"pachinko_client.__version__ is {pachinko_client.__version__!r}, "
            f"metadata says {expected_version!r}"
        )
        raise _SmokeError(msg)
    if getattr(pachinko_client, "__all__", None) != EXPECTED_PUBLIC_ALL:
        msg = f"pachinko_client.__all__ is {getattr(pachinko_client, '__all__', None)!r}"
        raise _SmokeError(msg)

    _check_installed_files(expected_version)
    _check_installed_metadata()
    return expected_version


def _probe_api(venv_dir: Path, repo_root: Path) -> int:
    """Verify `import pachinko_client` works in clean env and leaves CLI stack unloaded."""
    try:
        version = _run_api_checks(venv_dir, repo_root)
    except _SmokeError as exc:
        return _fail(str(exc))

    sys.stdout.write(
        f"wheel_smoke api: pachinko_client {version} imported from clean venv "
        "with typer/click/rich unloaded and valid metadata\n"
    )
    return 0


def _assert_cli_exact(
    cmd: Sequence[str],
    *,
    label: str,
    expected_stdout: str,
    cwd: Path,
    env: dict[str, str],
) -> None:
    proc = _run(cmd, cwd=cwd, env=env)
    if proc.returncode != 0:
        raise _SmokeError(_format_cmd_failure(label, proc))
    if proc.stdout != expected_stdout or proc.stderr != "":
        msg = (
            f"{label} gave stdout={proc.stdout!r}, stderr={proc.stderr!r}, "
            f"expected {expected_stdout!r}"
        )
        raise _SmokeError(msg)


def _closed_loopback_port() -> int:
    """Bind an ephemeral loopback port and immediately close it for offline probe testing."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        address: tuple[str, int] = sock.getsockname()
        return address[1]


def _assert_offline_probe(
    script: Path, command: Sequence[str], *, cwd: Path, env: dict[str, str]
) -> None:
    """Verify that an installed command fails cleanly against a closed loopback port."""
    label = f"pachinko-client {command[0]} offline probe"
    closed_port = _closed_loopback_port()
    probe_proc = _run(
        [str(script), "--base-url", f"http://127.0.0.1:{closed_port}", *command],
        cwd=cwd,
        env=env,
    )
    if probe_proc.returncode != CLI_TRANSPORT_ERROR_EXIT:
        msg = (
            f"{label} exited {probe_proc.returncode}, "
            f"expected {CLI_TRANSPORT_ERROR_EXIT} (stdout={probe_proc.stdout!r}, "
            f"stderr={probe_proc.stderr!r})"
        )
        raise _SmokeError(msg)
    if probe_proc.stdout != "":
        msg = f"{label} wrote to stdout: {probe_proc.stdout!r}"
        raise _SmokeError(msg)
    lines = probe_proc.stderr.splitlines()
    if len(lines) != 1:
        msg = f"{label} expected one JSON stderr line, got {probe_proc.stderr!r}"
        raise _SmokeError(msg)
    try:
        parsed: object = json.loads(lines[0])
    except ValueError as exc:
        msg = f"{label} emitted non-JSON stderr: {lines[0]!r}"
        raise _SmokeError(msg) from exc
    if (
        not isinstance(parsed, dict)
        or parsed.get("error") != "transport_error"
        or not isinstance(parsed.get("message"), str)
    ):
        msg = f"{label} emitted unexpected JSON stderr: {parsed!r}"
        raise _SmokeError(msg)


def _run_cli_checks(venv_dir: Path, repo_root: Path) -> str:
    """Run all CLI assertions in the clean runtime venv and return the version line."""
    try:
        import pachinko_client  # noqa: PLC0415  Probes the installed wheel in this clean venv.
    except Exception as exc:
        msg = f"import pachinko_client failed before CLI check: {exc}"
        raise _SmokeError(msg) from exc

    _check_package_location(pachinko_client.__file__, venv_dir, repo_root)
    _check_no_repo_pth(venv_dir, repo_root)
    _check_no_dev_modules()

    expected_line = f"pachinko-client {importlib.metadata.version('pachinko-client')}\n"
    cwd = Path.cwd()
    env = _clean_env(
        extra={
            "NO_COLOR": "1",
            "_TYPER_FORCE_DISABLE_TERMINAL": "1",
            "COLUMNS": "200",
            "TERMINAL_WIDTH": "200",
        }
    )
    for color_var in ("GITHUB_ACTIONS", "FORCE_COLOR", "CLICOLOR_FORCE", "PY_COLORS"):
        env.pop(color_var, None)

    _assert_cli_exact(
        [sys.executable, "-I", "-m", "pachinko_client", "--version"],
        label="python -I -m pachinko_client --version",
        expected_stdout=expected_line,
        cwd=cwd,
        env=env,
    )

    script = Path(sys.executable).with_name("pachinko-client")
    if not script.is_file():
        msg = f"console script not found beside interpreter: {script}"
        raise _SmokeError(msg)

    for sub_args in (["--version"], ["version"]):
        _assert_cli_exact(
            [str(script), *sub_args],
            label=f"pachinko-client {' '.join(sub_args)}",
            expected_stdout=expected_line,
            cwd=cwd,
            env=env,
        )

    help_proc = _run([str(script), "--help"], cwd=cwd, env=env)
    if help_proc.returncode != 0:
        raise _SmokeError(_format_cmd_failure("pachinko-client --help", help_proc))
    required_help_tokens = (
        "--version",
        "--base-url",
        "--timeout",
        "--trust-env",
        "healthz",
        "publish",
        "publish-batch",
        "readyz",
        "pull",
        "lease",
        "ack",
        "nack",
        "renew",
        "release",
    )
    missing_tokens = [
        tok
        for tok in required_help_tokens
        if re.search(rf"(?<![\w-]){re.escape(tok)}(?![\w-])", help_proc.stdout) is None
    ]
    if missing_tokens or help_proc.stderr != "":
        msg = (
            f"pachinko-client --help output missing {missing_tokens!r} "
            f"or had stderr: {help_proc.stderr!r}"
        )
        raise _SmokeError(msg)

    row = {"pocket_key": "pocket", "record_key": "record", "rank": 1, "payload": ""}
    (cwd / "record.json").write_text(json.dumps(row), encoding="utf-8")
    for command in OFFLINE_PROBES:
        _assert_offline_probe(script, command, cwd=cwd, env=env)

    return expected_line.strip()


def _probe_cli(venv_dir: Path, repo_root: Path) -> int:
    """Verify the installed console script and `python -m pachinko_client` in clean venv."""
    try:
        version_text = _run_cli_checks(venv_dir, repo_root)
    except _SmokeError as exc:
        return _fail(str(exc))

    sys.stdout.write(
        f"wheel_smoke cli: {version_text} verified via console script and python -m\n"
    )
    return 0


def _resolve_single_artifact(directory: Path, pattern: str, kind: str) -> Path:
    matches = sorted(directory.glob(pattern))
    if len(matches) != 1:
        names = [path.name for path in matches]
        msg = f"expected one {kind} in {directory}, found {len(matches)}: {names}"
        raise _SmokeError(msg)
    return matches[0]


def _resolve_artifacts(
    args: argparse.Namespace,
    ctx: _SmokeContext,
) -> tuple[Path, Path | None]:
    """Build fresh artifacts into a temp dir or resolve already-built files."""
    if args.dist_dir is not None:
        dist_dir = Path(args.dist_dir).resolve()
        if not dist_dir.is_dir():
            msg = f"dist directory does not exist: {dist_dir}"
            raise _SmokeError(msg)
        wheel = _resolve_single_artifact(dist_dir, "*.whl", "wheel")
        sdist = _resolve_single_artifact(dist_dir, "*.tar.gz", "sdist")
        return wheel, sdist

    if args.wheel is not None:
        wheel = Path(args.wheel).resolve()
        if not wheel.is_file() or wheel.suffix != ".whl":
            msg = f"wheel file does not exist or is not a .whl: {wheel}"
            raise _SmokeError(msg)
        sdist_path = Path(args.sdist).resolve() if args.sdist is not None else None
        return wheel, sdist_path

    build_dir = ctx.tmp_dir / "dist"
    build_dir.mkdir()
    build_proc = _run(
        [
            ctx.uv_bin,
            "build",
            "--offline",
            "--no-python-downloads",
            "--no-create-gitignore",
            "--python",
            ctx.base_python,
            "--out-dir",
            str(build_dir),
        ],
        cwd=ctx.repo_root,
        env=ctx.env,
    )
    if build_proc.returncode != 0:
        raise _SmokeError(_format_cmd_failure("uv build --offline", build_proc))
    wheel = _resolve_single_artifact(build_dir, "*.whl", "wheel")
    sdist = _resolve_single_artifact(build_dir, "*.tar.gz", "sdist")
    return wheel, sdist


def _run_probe_step(
    probe: str,
    *,
    venv_dir: Path,
    work_dir: Path,
    ctx: _SmokeContext,
) -> int:
    """Execute one isolated in-venv probe and forward its output."""
    venv_python = venv_dir / "bin" / "python"
    proc = _run(
        [
            str(venv_python),
            "-I",
            str(Path(__file__).resolve()),
            "--probe",
            probe,
            "--venv",
            str(venv_dir),
            "--repo-root",
            str(ctx.repo_root),
        ],
        cwd=work_dir,
        env=ctx.env,
    )
    if proc.stdout:
        sys.stdout.write(proc.stdout)
    if proc.returncode != 0 and proc.stderr:
        sys.stderr.write(proc.stderr)
    return proc.returncode


def _smoke_wheel(wheel_path: Path, ctx: _SmokeContext) -> int:
    """Install wheel + locked runtime deps into a fresh clean venv and run probes."""
    work_dir = ctx.tmp_dir / "work"
    work_dir.mkdir()
    venv_dir = ctx.tmp_dir / "venv"

    venv_proc = _run(
        [
            ctx.uv_bin,
            "venv",
            "--offline",
            "--no-python-downloads",
            "--quiet",
            "--python",
            ctx.base_python,
            str(venv_dir),
        ],
        cwd=work_dir,
        env=ctx.env,
    )
    if venv_proc.returncode != 0:
        return _fail(_format_cmd_failure("uv venv", venv_proc))

    sync_env = ctx.env.copy()
    sync_env["UV_PROJECT_ENVIRONMENT"] = str(venv_dir)
    sync_proc = _run(
        [
            ctx.uv_bin,
            "sync",
            "--frozen",
            "--offline",
            "--no-python-downloads",
            "--no-default-groups",
            "--no-install-project",
            "--quiet",
            "--python",
            ctx.base_python,
        ],
        cwd=ctx.repo_root,
        env=sync_env,
    )
    if sync_proc.returncode != 0:
        return _fail(_format_cmd_failure("uv sync (locked runtime dependencies)", sync_proc))

    install_proc = _run(
        [
            ctx.uv_bin,
            "pip",
            "install",
            "--python",
            str(venv_dir),
            "--offline",
            "--no-index",
            "--no-deps",
            "--quiet",
            str(wheel_path),
        ],
        cwd=work_dir,
        env=ctx.env,
    )
    if install_proc.returncode != 0:
        return _fail(_format_cmd_failure("uv pip install (wheel)", install_proc))

    api_rc = _run_probe_step("api", venv_dir=venv_dir, work_dir=work_dir, ctx=ctx)
    if api_rc != 0:
        return api_rc

    return _run_probe_step("cli", venv_dir=venv_dir, work_dir=work_dir, ctx=ctx)


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Build wheel and sdist into a fresh temp dir and smoke-test them offline, "
            "or smoke-test already-built artifacts."
        ),
    )
    parser.add_argument(
        "--dist-dir",
        help="Directory containing one already-built .whl and one .tar.gz to smoke-test.",
    )
    parser.add_argument(
        "--wheel",
        help="Path to an already-built .whl file to smoke-test without rebuilding.",
    )
    parser.add_argument(
        "--sdist",
        help="Optional path to an already-built .tar.gz sdist to validate alongside --wheel.",
    )
    parser.add_argument("--probe", choices=("api", "cli"), help=argparse.SUPPRESS)
    parser.add_argument("--venv", help=argparse.SUPPRESS)
    parser.add_argument("--repo-root", help=argparse.SUPPRESS)

    args = parser.parse_args(list(argv))
    if args.probe is not None:
        if args.venv is None or args.repo_root is None:
            parser.error("--probe requires --venv and --repo-root")
        return args
    if args.dist_dir is not None and (args.wheel is not None or args.sdist is not None):
        parser.error("--dist-dir cannot be combined with --wheel or --sdist")
    if args.sdist is not None and args.wheel is None:
        parser.error("--sdist requires --wheel")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    """Run the wheel/sdist smoke test or an internal clean-venv probe."""
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    if args.probe == "api":
        return _probe_api(Path(args.venv), Path(args.repo_root))
    if args.probe == "cli":
        return _probe_cli(Path(args.venv), Path(args.repo_root))

    uv_bin = shutil.which("uv")
    if uv_bin is None:
        return _fail("executable not found: uv")

    with tempfile.TemporaryDirectory(prefix="pachinko-client-smoke-") as tmp:
        ctx = _SmokeContext(
            uv_bin=uv_bin,
            base_python=_base_python(),
            repo_root=Path(__file__).resolve().parent.parent,
            tmp_dir=Path(tmp),
            env=_clean_env(),
        )
        try:
            wheel_path, sdist_path = _resolve_artifacts(args, ctx)
            if sdist_path is not None:
                _validate_sdist(sdist_path)
                sys.stdout.write(f"wheel_smoke sdist: {sdist_path.name} passed contents check\n")
        except _SmokeError as exc:
            return _fail(str(exc))

        return _smoke_wheel(wheel_path, ctx)


if __name__ == "__main__":
    raise SystemExit(main())
