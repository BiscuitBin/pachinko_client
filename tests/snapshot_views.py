# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Plain-text views of CLI runs, requests, and errors for inline snapshots.

Every line starts at column 0 with a label naming where it came from, so captured output never
looks like misindented source. A line too long for the source file continues on `...|` lines, and
joining those to it gives the original back. Trailing spaces are dropped, because the repository
allows none, and unprintable characters appear as escapes.
"""

import shlex
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from http import HTTPStatus
from typing import Protocol

import httpx2
import pytest

# Ruff allows 99 columns. This leaves room for the quotes around a one-line snapshot.
LINE_WIDTH = 95
# Help and usage errors are rendered this wide, which fits `LINE_WIDTH` with its label.
HELP_WIDTH = 88
_CONTINUED = "...| "


class _RunnerResult(Protocol):
    """The parts of a `CliRunner` result that a transcript shows."""

    @property
    def exit_code(self) -> int: ...
    @property
    def stdout(self) -> str: ...
    @property
    def stderr(self) -> str: ...


class _Call(Protocol):
    """One call recorded by a `respx2` router or route."""

    @property
    def request(self) -> httpx2.Request: ...


def _printable(text: str) -> str:
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


def _fitting(text: str, budget: int) -> int:
    """Return how much of `text` fits `budget` source columns, ending before a space if it can."""
    used = 0
    for index, char in enumerate(text):
        # A backslash is written twice in the snapshot's string literal.
        used += 2 if char == "\\" else 1
        if used > budget:
            space = text.rfind(" ", 1, index + 1)
            end = len(text[:space].rstrip()) if space > 0 else 0
            return end or index
    return len(text)


def _labelled(prefix: str, text: str, replace: Mapping[str, str]) -> list[str]:
    """Return `text` as lines starting with `prefix`, wrapped to `LINE_WIDTH`."""
    for old in sorted(replace, key=len, reverse=True):
        text = text.replace(old, replace[old])
    rest = _printable(text).rstrip()
    lines: list[str] = []
    while True:
        end = _fitting(rest, LINE_WIDTH - len(prefix))
        lines.append((prefix + rest[:end]).rstrip())
        rest = rest[end:]
        prefix = _CONTINUED
        if not rest:
            return lines


def _stream(label: str, output: str | bytes, replace: Mapping[str, str]) -> list[str]:
    text = output.decode("utf-8") if isinstance(output, bytes) else output
    if not text:
        return []
    rows = text.split("\n")
    if rows[-1] == "":
        rows.pop()
    else:
        rows.append("(no final newline)")
    return [line for row in rows for line in _labelled(f"{label}| ", row, replace)]


def _requests(calls: Iterable[_Call], replace: Mapping[str, str]) -> list[str]:
    lines: list[str] = []
    for call in calls:
        request = call.request
        url = request.url
        target = f"{url.scheme}://{url.netloc.decode('ascii')}{url.raw_path.decode('ascii')}"
        head = f"{request.method} {target}"
        if not request.content:
            lines += _labelled("sent| ", head, replace)
            continue
        content_type = request.headers.get("content-type", "no content type")
        try:
            body = request.content.decode("utf-8")
        except UnicodeDecodeError:
            body = repr(request.content)
        lines += _labelled("sent| ", f"{head} ({content_type})", replace)
        lines += _labelled("sent| ", body, replace)
    return lines or ["sent| nothing"]


def cli_transcript(  # noqa: PLR0913 -- each keyword is one optional part of the transcript.
    args: Sequence[str],
    result: _RunnerResult | subprocess.CompletedProcess[str] | subprocess.CompletedProcess[bytes],
    *,
    env: Mapping[str, str] | None = None,
    stdin: bytes | None = None,
    redirect: str = "",
    calls: Iterable[_Call] | None = None,
    replace: Mapping[str, str] | None = None,
) -> str:
    """Render one `pachinko-client` run like a pasted terminal session.

    Leave `calls` out when the test cannot see the requests, as with a subprocess: an empty list
    is reported as nothing sent. `replace` maps text that varies between runs to a placeholder.
    """
    replace = replace or {}
    words = [f"{name}={shlex.quote(value)}" for name, value in (env or {}).items()]
    words += ["pachinko-client", *(shlex.quote(arg) for arg in args)]
    if redirect:
        words.append(redirect)
    lines = _labelled("$ ", " ".join(words), replace)
    if stdin is not None:
        lines += _labelled("stdin| ", repr(stdin), replace)
    if calls is not None:
        lines += _requests(calls, replace)
    lines += _stream("out", result.stdout, replace)
    lines += _stream("err", result.stderr, replace)
    if isinstance(result, subprocess.CompletedProcess):
        lines.append(f"exit {result.returncode}")
    else:
        lines.append(f"exit {result.exit_code}")
    return "\n".join(lines) + "\n"


def request_view(calls: Iterable[_Call]) -> str:
    """Render each request's method, encoded target, content type, and body."""
    return "\n".join(_requests(calls, {})) + "\n"


def error_view(exc: BaseException) -> str:
    """Render an error's class, message, public fields, and the class of its cause."""
    lines = _labelled("raised| ", f"{type(exc).__name__}: {exc}", {})
    for name, value in vars(exc).items():
        if name.startswith("_") or (name == "detail" and value == str(exc)):
            continue
        # `HTTPStatus` member names differ between Python versions; the number does not.
        shown = int(value) if isinstance(value, HTTPStatus) else value
        lines += _labelled(f"{name}| ", repr(shown), {})
    cause = exc.__cause__
    lines.append(f"cause| {None if cause is None else type(cause).__name__}")
    return "\n".join(lines) + "\n"


def case_name(request: pytest.FixtureRequest) -> str:
    """Return the parametrized case's id without the anyio backend, as a snapshot key."""
    callspec = request.node.callspec
    name: str = callspec.id
    backend = callspec.params.get("anyio_backend")
    if backend is None:
        return name
    prefix = f"{backend}-"
    assert name.startswith(prefix), f"expected {name!r} to start with the backend {backend!r}"
    return name.removeprefix(prefix)
