# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Tests for the snapshot text views in `snapshot_views`."""

import re
import shlex
import subprocess
import tomllib
from http import HTTPStatus
from pathlib import Path

import httpx2
import pytest
import respx2

from pachinko_client import EqualRankError, InvalidArgumentError, ProtocolError
from snapshot_views import (
    LINE_WIDTH,
    case_name,
    cli_transcript,
    error_view,
    request_view,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
URL = "http://pachinko.invalid/pockets/a%2Fb/records/%2E%2E"


def _finished(
    *,
    code: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, stdout, stderr)


def _unwrap(text: str) -> str:
    """Undo the `...|` wrapping of `text`."""
    return text.replace("\n...| ", "")


def test_cli_transcript_labels_every_stream(respx2_router: respx2.MockRouter) -> None:
    """A transcript shows environment, command, stdin, requests, both streams, and exit code."""
    respx2_router.put(URL).respond(HTTPStatus.OK)
    with httpx2.Client() as client:
        client.put(URL, json={"rank": 7})

    text = cli_transcript(
        ["publish", "a b", "--rank", "7"],
        _finished(code=3, stdout='{"ok": true}\n', stderr="one\n\n  two\n"),
        env={"PACHINKO_BASE_URL": "http://pachinko.invalid"},
        stdin=b"\xffhi",
        calls=respx2_router.calls,
    )

    assert text.splitlines() == [
        "$ PACHINKO_BASE_URL=http://pachinko.invalid pachinko-client publish 'a b' --rank 7",
        r"stdin| b'\xffhi'",
        f"sent| PUT {URL} (application/json)",
        'sent| {"rank":7}',
        'out| {"ok": true}',
        "err| one",
        "err|",
        "err|   two",
        "exit 3",
    ]
    assert text.endswith("exit 3\n")


def test_cli_transcript_tells_no_requests_from_unobserved_requests(
    respx2_router: respx2.MockRouter,
) -> None:
    """An empty call list says so; leaving `calls` out claims nothing about requests."""
    observed = cli_transcript(["healthz"], _finished(), calls=respx2_router.calls)
    unobserved = cli_transcript(["healthz"], _finished(), redirect="<&-")

    assert observed == "$ pachinko-client healthz\nsent| nothing\nexit 0\n"
    assert unobserved == "$ pachinko-client healthz <&-\nexit 0\n"


def test_cli_transcript_decodes_bytes_and_marks_a_missing_final_newline() -> None:
    """Subprocess bytes read as UTF-8, and output that stops mid-line is visible."""
    result = subprocess.CompletedProcess([], 0, "é\nend".encode(), b"")

    assert cli_transcript([], result) == (
        "$ pachinko-client\nout| é\nout| end\n(out has no final newline)\nexit 0\n"
    )


@pytest.mark.parametrize("root", ["/scratch", "/scratch/José", '/scratch/it\'s a "root"'])
def test_replacements_apply_to_undecodable_output(root: str) -> None:
    """A path in output that is not UTF-8 becomes the same placeholder, whatever it holds."""
    raw = subprocess.CompletedProcess([], 1, b"", f"no {root}/x".encode() + b"\xff\n")

    text = cli_transcript([], raw, replace={root: "<root>"})

    assert text == "$ pachinko-client\nerr bytes| b'no <root>/x\\xff\\n'\nexit 1\n"


def test_bytes_that_are_not_utf8_are_labelled_as_bytes() -> None:
    """Undecodable output is shown as bytes, not mistaken for text that looks the same."""
    raw = subprocess.CompletedProcess([], 0, b"\xff\n", b"")

    assert cli_transcript([], raw) == ("$ pachinko-client\nout bytes| b'\\xff\\n'\nexit 0\n")


@pytest.mark.parametrize(
    "line",
    [
        "word " * 60,
        "x" * 400,
        "\\" * 200,
        "a" + " " * 10 + "b" * 200,
        "a" + " " * 86 + "b" * 200,
        " ".join("y" * n for n in range(1, 40)),
    ],
    ids=[
        "words",
        "unbroken",
        "backslashes",
        "run-of-spaces",
        "long-run-of-spaces",
        "growing-words",
    ],
)
def test_long_lines_wrap_to_the_source_width_and_unwrap_exactly(line: str) -> None:
    """Wrapped lines fit the limit as source, carry no trailing space, and lose nothing."""
    body = line.rstrip()

    text = cli_transcript([], _finished(stdout=f"{body}\n"))

    for wrapped in text.splitlines():
        assert len(wrapped.replace("\\", "\\\\")) <= LINE_WIDTH
        assert wrapped == wrapped.rstrip()
    assert text.count("\n...| ") > 0
    assert _unwrap(text) == f"$ pachinko-client\nout| {body}\nexit 0\n"


def test_unprintable_characters_are_named_by_code_point() -> None:
    """Control characters, lone surrogates, and very long gaps are visible in the source."""
    text = cli_transcript(
        ["bad\x00\udcffkey"],
        _finished(stdout="a\tb\x1b[0m\n" + "x" + " " * 89 + "y\n"),
    )

    assert text == (
        "$ pachinko-client 'bad⟨U+0000⟩⟨U+DCFF⟩key'\n"
        "out| a⟨U+0009⟩b⟨U+001B⟩[0m\n"
        "out| x⟨89 spaces⟩y\n"
        "exit 0\n"
    )


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("a\tb\n", "a\\tb\n"),
        ("\ud800\n", "\\ud800\n"),
        ("a\tb\n", "a⟨U+0009⟩b\n"),
        ("end", "end\n(out has no final newline)\n"),
        ("a" + " " * 89 + "b\n", "a⟨89 spaces⟩b\n"),
    ],
    ids=["tab", "surrogate", "code-point", "final-newline", "spaces"],
)
def test_different_outputs_never_look_the_same(one: str, other: str) -> None:
    """A change the reader cares about always changes the transcript."""
    assert cli_transcript([], _finished(stdout=one)) != cli_transcript([], _finished(stdout=other))


def test_replacements_apply_everywhere_longest_first_and_before_wrapping() -> None:
    """Varying text becomes a placeholder in the command and the output alike."""
    root = "/scratch/pytest-" + "0" * 90
    replace = {root: "<root>", f"{root}/file": "<file>"}

    text = cli_transcript(
        ["--payload-file", f"{root}/file"],
        _finished(stderr=f"no {root}/file under {root}\n"),
        replace=replace,
    )

    assert text == (
        "$ pachinko-client --payload-file <file>\nerr| no <file> under <root>\nexit 0\n"
    )


def test_a_path_that_needs_quoting_does_not_change_the_command_line() -> None:
    """A placeholder looks the same whatever characters the real path has."""
    args = ["--payload-file", "/scratch/it's a root/file", "a b"]

    text = cli_transcript(args, _finished(), replace={"/scratch/it's a root": "<root>"})

    assert text == "$ pachinko-client --payload-file <root>/file 'a b'\nexit 0\n"


def test_request_view_shows_each_request_without_a_body_line_for_an_empty_body(
    respx2_router: respx2.MockRouter,
) -> None:
    """Requests keep their encoded target, order, and body; a bare GET is one line."""
    respx2_router.route().respond(HTTPStatus.OK)
    with httpx2.Client() as client:
        client.get("http://pachinko.invalid:8080/healthz")
        client.put(URL, content=b"\xff")
        client.put(URL, headers={"content-type": "text/plain"})

    assert request_view(respx2_router.calls) == (
        "sent| GET http://pachinko.invalid:8080/healthz\n"
        f"sent| PUT {URL} (no content type)\n"
        "sent bytes| b'\\xff'\n"
        f"sent| PUT {URL} (text/plain)\n"
    )


def test_request_view_keeps_a_gap_that_starts_a_body(respx2_router: respx2.MockRouter) -> None:
    """Every gap the wrapping could drop is either kept or named, whatever follows it."""
    respx2_router.route().respond(HTTPStatus.OK)
    for size in range(80, 95):
        with httpx2.Client() as client:
            client.put(URL, content=b" " * size + b"\\")

        body = request_view(respx2_router.calls[-1:]).splitlines()[1:]

        assert _unwrap("\n".join(body)) in (
            f"sent| {' ' * size}\\",
            f"sent| ⟨{size} spaces⟩\\",
        )


def test_request_view_tells_an_empty_content_type_from_none(
    respx2_router: respx2.MockRouter,
) -> None:
    """Sending an empty header is not the same request as leaving it out."""
    respx2_router.route().respond(HTTPStatus.OK)
    with httpx2.Client() as client:
        client.put(URL, content=b"x")
        client.put(URL, content=b"x", headers={"content-type": ""})

    without, empty = respx2_router.calls

    assert request_view([without]) != request_view([empty])


def test_error_view_shows_class_message_fields_and_cause() -> None:
    """An error reads as its class and message, then its public fields, then its cause."""
    refusal = EqualRankError("taken")
    chained = InvalidArgumentError("bad url")
    chained.__cause__ = httpx2.InvalidURL("too long")

    assert error_view(refusal) == (
        "raised| EqualRankError: 409 equal_rank: taken\n"
        "status_code| 409\n"
        "code| 'equal_rank'\n"
        "message| 'taken'\n"
        "cause| None\n"
    )
    assert error_view(chained) == "raised| InvalidArgumentError: bad url\ncause| InvalidURL\n"


def test_error_view_shows_a_detail_that_differs_from_the_message() -> None:
    """`detail` normally repeats `str(exc)`; when it stops doing so, the view says so."""
    error = ProtocolError("odd", status_code=HTTPStatus.CONFLICT)
    error.detail = "other"

    assert "detail| 'other'\n" in error_view(error)
    assert "status_code| 409\n" in error_view(error)


@pytest.mark.parametrize("value", [1, 2], ids=["one", "asyncio-two"])
async def test_case_name_leaves_out_the_backend(
    request: pytest.FixtureRequest,
    value: int,
) -> None:
    """Both backends share one key, so one snapshot entry holds them to the same output."""
    assert case_name(request) == {1: "one", 2: "asyncio-two"}[value]


@pytest.mark.parametrize("value", [1], ids=["only-case"])
def test_case_name_of_a_sync_test_is_its_id(request: pytest.FixtureRequest, value: int) -> None:
    """A synchronous test has no backend to leave out."""
    assert value == 1
    assert case_name(request) == "only-case"


def test_only_the_snapshots_recipe_writes_snapshots() -> None:
    """Plain runs only report, in a terminal too, and the coverage gate compares plain values."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    config = pyproject["tool"]["inline-snapshot"]
    justfile_text = (REPO_ROOT / "Justfile").read_text(encoding="utf-8")

    assert config["default-flags"] == ["report"]
    assert config["default-flags-tui"] == ["report"]
    assert re.search(r"coverage run\b[^\n]* --inline-snapshot=disable\n", justfile_text)
    assert justfile_text.count("--inline-snapshot=create,fix") == 1
    # The library lets this variable override `default-flags`.
    assert "\nunexport INLINE_SNAPSHOT_DEFAULT_FLAGS\n" in justfile_text


def test_snapshots_are_formatted_in_a_worktree_whose_path_has_spaces() -> None:
    """The library runs `format-command` in a shell, so the file name has to be quoted."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    command = pyproject["tool"]["inline-snapshot"]["format-command"]

    words = shlex.split(command.format(filename="/a b/test_x.py"))

    assert words == ["ruff", "format", "--stdin-filename", "/a b/test_x.py"]
