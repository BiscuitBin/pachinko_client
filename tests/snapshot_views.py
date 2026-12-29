# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Plain-text views of CLI runs, requests, and errors for inline snapshots.

Every line starts at column 0 with a label naming where it came from, so captured output never
looks like misindented source. A line too long for the source file continues on `...|` lines, and
joining those to it gives the original back. Characters that cannot be printed appear as their
code point, such as `⟨U+0009⟩` for a tab, and a gap too long to wrap as `⟨120 spaces⟩`.

The views hide three things: trailing spaces, which the repository does not allow in files; text
that `replace` turns into a placeholder; and a carriage return before a newline, which `CliRunner`
itself drops.
"""

import re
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
# A shorter gap always shares its line with other text, so wrapping cannot drop it. Help rendered
# at `HELP_WIDTH` has gaps of up to 86 between its borders, and those stay as they are.
_LONG_GAP = re.compile(" {87,}")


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
    """Name what the source file cannot show, marking it with brackets that `text` cannot hold."""
    named = "".join(
        char if char.isprintable() and char not in "⟨⟩" else f"⟨U+{ord(char):04X}⟩"
        for char in text
    )
    return _LONG_GAP.sub(lambda gap: f"⟨{len(gap[0])} spaces⟩", named)


def _replaced(text: str, replace: Mapping[str, str]) -> str:
    for old in sorted(replace, key=len, reverse=True):
        text = text.replace(old, replace[old])
    return text


def _shell_word(text: str, replace: Mapping[str, str]) -> str:
    """Quote `text` for a shell, judging by what is left once placeholders stand in for paths."""
    word = _replaced(text, replace)
    plain = word
    for placeholder in replace.values():
        plain = plain.replace(placeholder, "x")
    return word if shlex.quote(plain) == plain else shlex.quote(word)


def _fitting(text: str, budget: int) -> int:
    """Return how much of `text` fits `budget` source columns, ending before a space if it can."""
    used = 0
    for index, char in enumerate(text):
        # A backslash is written twice in the snapshot's string literal.
        used += 2 if char == "\\" else 1
        if used > budget:
            space = text.rfind(" ", 1, index + 1)
            end = len(text[:space].rstrip()) if space > 0 else 0
            return end or max(index, 1)
    return len(text)


def _labelled(prefix: str, text: str) -> list[str]:
    """Return `text` as lines starting with `prefix`, wrapped to `LINE_WIDTH`."""
    rest = _printable(text.rstrip(" "))
    lines: list[str] = []
    while True:
        end = _fitting(rest, LINE_WIDTH - len(prefix))
        lines.append((prefix + rest[:end]).rstrip())
        rest = rest[end:]
        prefix = _CONTINUED
        if not rest:
            return lines


def _stream(label: str, output: str | bytes, replace: Mapping[str, str]) -> list[str]:
    if not output:
        return []
    try:
        text = output.decode("utf-8") if isinstance(output, bytes) else output
    except UnicodeDecodeError as exc:
        raw = exc.object
        # Before `repr`, which escapes part of a path that is not plain ASCII.
        for old in sorted(replace, key=len, reverse=True):
            raw = raw.replace(old.encode(), replace[old].encode())
        return _labelled(f"{label} bytes| ", repr(raw))
    ended = text.endswith("\n")
    rows = _replaced(text, replace).removesuffix("\n").split("\n")
    lines = [line for row in rows for line in _labelled(f"{label}| ", row)]
    return lines if ended else [*lines, f"({label} has no final newline)"]


def _requests(calls: Iterable[_Call]) -> list[str]:
    lines: list[str] = []
    for call in calls:
        request = call.request
        url = request.url
        target = f"{url.scheme}://{url.netloc.decode('ascii')}{url.raw_path.decode('ascii')}"
        head = f"{request.method} {target}"
        content_type = request.headers.get("content-type")
        if request.content or content_type is not None:
            head += f" ({'no content type' if content_type is None else content_type})"
        lines += _labelled("sent| ", head)
        if request.content:
            try:
                lines += _labelled("sent| ", request.content.decode("utf-8"))
            except UnicodeDecodeError:
                lines += _labelled("sent bytes| ", repr(request.content))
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
    is reported as nothing sent. `replace` maps text in the command and its output that varies
    between runs to a placeholder.
    """
    replace = replace or {}
    words = [f"{name}={_shell_word(value, replace)}" for name, value in (env or {}).items()]
    words += ["pachinko-client", *(_shell_word(arg, replace) for arg in args)]
    if redirect:
        words.append(redirect)
    lines = _labelled("$ ", " ".join(words))
    if stdin is not None:
        lines += _labelled("stdin| ", repr(stdin))
    if calls is not None:
        lines += _requests(calls)
    lines += _stream("out", result.stdout, replace)
    lines += _stream("err", result.stderr, replace)
    if isinstance(result, subprocess.CompletedProcess):
        lines.append(f"exit {result.returncode}")
    else:
        lines.append(f"exit {result.exit_code}")
    return "\n".join(lines) + "\n"


def request_view(calls: Iterable[_Call]) -> str:
    """Render each request's method, encoded target, content type, and body."""
    return "\n".join(_requests(calls)) + "\n"


def error_view(exc: BaseException) -> str:
    """Render an error's class, message, public fields, and the class of its cause."""
    lines = _labelled("raised| ", f"{type(exc).__name__}: {exc}")
    # A refusal's status and code belong to its class, so `vars` alone would leave them out.
    of_class = {name: getattr(exc, name) for name in ("status_code", "code") if hasattr(exc, name)}
    for name, value in (of_class | vars(exc)).items():
        if name.startswith("_") or (name == "detail" and value == str(exc)):
            continue
        # `HTTPStatus` member names differ between Python versions; the number does not.
        shown = int(value) if isinstance(value, HTTPStatus) else value
        lines += _labelled(f"{name}| ", repr(shown))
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
