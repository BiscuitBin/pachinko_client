# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests verifying ruff's CPY001 copyright and SPDX header enforcement."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RUFF_CONFIG = REPO_ROOT / "ruff.toml"


def _ruff_bin() -> str:
    ruff = shutil.which("ruff", path=str(Path(sys.executable).parent))
    assert ruff is not None, f"ruff executable not found beside {sys.executable}"
    return ruff


def _check_temp_file(tmp_path: Path, filename: str, content: str, *, mode: int = 0o644) -> str:
    pkg = tmp_path / "pkg"
    pkg.mkdir(exist_ok=True)
    init = pkg / "__init__.py"
    if not init.exists():
        init.write_text(
            '# Copyright 2026 Steven Cutting\n# SPDX-License-Identifier: Apache-2.0\n"""Pkg."""\n',
            encoding="utf-8",
        )
    target = pkg / filename
    target.write_text(content, encoding="utf-8")
    target.chmod(mode)
    result = subprocess.run(
        [_ruff_bin(), "check", "--no-cache", "--config", str(RUFF_CONFIG), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    return f"rc={result.returncode}\n{result.stdout}{result.stderr}"


def test_copyright_header_passes_with_and_without_shebang(tmp_path: Path) -> None:
    """Valid two-line headers pass with or without a leading shebang."""
    plain = _check_temp_file(
        tmp_path,
        "plain.py",
        '# Copyright 2026 Steven Cutting\n# SPDX-License-Identifier: Apache-2.0\n"""Ok."""\n',
    )
    assert plain.startswith("rc=0\n"), plain

    shebang = _check_temp_file(
        tmp_path,
        "with_shebang.py",
        "#!/usr/bin/env python3\n"
        "# Copyright 2026 Steven Cutting\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        '"""Ok."""\n',
        mode=0o755,
    )
    assert shebang.startswith("rc=0\n"), shebang


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("missing_notice.py", '"""Missing notice."""\n'),
        ("missing_spdx.py", '# Copyright 2026 Steven Cutting\n"""Missing SPDX."""\n'),
        (
            "wrong_holder.py",
            (
                "# Copyright 2026 Other Person\n"
                "# SPDX-License-Identifier: Apache-2.0\n"
                '"""Wrong holder."""\n'
            ),
        ),
        (
            "in_docstring.py",
            (
                '"""Notice inside docstring.\n\n'
                "# Copyright 2026 Steven Cutting\n"
                "# SPDX-License-Identifier: Apache-2.0\n"
                '"""\n'
            ),
        ),
    ],
)
def test_copyright_header_rejects_invalid_headers(
    tmp_path: Path,
    name: str,
    content: str,
) -> None:
    """Missing notice, missing SPDX, wrong holder, and docstring-placed headers fail CPY001."""
    output = _check_temp_file(tmp_path, name, content)
    assert not output.startswith("rc=0\n"), output
    assert "CPY001" in output, output
