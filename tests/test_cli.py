# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""The `pachinko-client` command: output, exit codes and input."""

import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import httpx2
import pytest
import respx2
from inline_snapshot import snapshot
from typer import rich_utils
from typer.testing import CliRunner, Result

from contract import BY_DESCRIPTION, build_pact
from pachinko_client.cli import app
from routes import BASE_URL, BY_NAME, LEASE_ID, REFUSALS, ROUTES, Route
from snapshot_views import HELP_WIDTH, case_name, cli_transcript

VERSION = importlib.metadata.version("pachinko-client")
ROW = b'{"pocket_key": "a/b", "record_key": "k", "rank": 7, "payload": "/wA="}'
PUBLISH = ("publish", "a", "k", "--rank", "1")
COLOUR = (
    "FORCE_COLOR",
    "PY_COLORS",
    "GITHUB_ACTIONS",
    "NO_COLOR",
    "_TYPER_FORCE_DISABLE_TERMINAL",
)
STDIN = {"publish": b"\xff\x00", "publish-batch": ROW + b"\n\r\n" + ROW}
needs_posix = pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX descriptors")


@pytest.fixture(autouse=True)
def _plain_surroundings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide the caller's settings, and render help as the snapshots expect."""
    monkeypatch.setattr(rich_utils, "MAX_WIDTH", HELP_WIDTH)
    monkeypatch.setattr(rich_utils, "FORCE_TERMINAL", False)
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)


def run(*args: str, stdin: bytes = b"", base_url: str = BASE_URL) -> Result:
    """Run the command in this process."""
    return CliRunner().invoke(
        app, args, input=stdin, prog_name="pachinko-client", env={"PACHINKO_BASE_URL": base_url}
    )


def run_installed(
    *args: str, env: dict[str, str] | None = None, stdin: int = subprocess.DEVNULL
) -> subprocess.CompletedProcess[str]:
    """Run the installed console script with no colour setting but those in `env`."""
    script = shutil.which("pachinko-client", path=str(Path(sys.executable).parent))
    assert script is not None
    clean = {name: value for name, value in os.environ.items() if name not in COLOUR}
    return subprocess.run(
        [script, *args],
        env=clean | (env or {}),
        stdin=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def error_of(result: Result, exit_code: int) -> dict[str, object]:
    """Return the one JSON object that a failed command printed, on standard error alone."""
    assert result.exit_code == exit_code, result.output
    assert result.stdout == ""
    (line,) = result.stderr.splitlines()
    error: dict[str, object] = json.loads(line)
    return error


# ------------------------------------------------------------------ routes ---


@pytest.mark.parametrize("route", ROUTES, ids=lambda route: route.name)
def test_command_sends_its_request_and_prints_the_answer(
    route: Route, respx2_router: respx2.MockRouter, request: pytest.FixtureRequest
) -> None:
    """Each command is its library call: same request, one line of JSON on standard output."""
    respx2_router.route().respond(route.status, content=route.reply_bytes)
    stdin = STDIN.get(route.name, b"")

    result = run(*route.command, stdin=stdin)

    (sent,) = respx2_router.calls
    assert sent.request.method == route.method
    assert sent.request.url.raw_path.decode() == route.path
    assert (json.loads(sent.request.content) if sent.request.content else None) == route.body
    assert result.stderr == ""
    assert len(result.stdout.splitlines()) == 1
    printed = json.loads(result.stdout)
    if route.name == "healthz":
        assert printed == {"ok": True}
    elif route.name == "readyz":
        assert printed == {"ready": True}
    else:
        assert printed == ({"lease": route.reply} if route.name == "lease" else route.reply)
    assert result.exit_code == (6 if route.name == "publish-batch" else 0)
    assert (
        cli_transcript(route.command, result, stdin=stdin or None)
        == snapshot(
            {
                "healthz": """\
$ pachinko-client healthz
out| {"ok": true}
exit 0
""",
                "readyz": """\
$ pachinko-client readyz
out| {"ready": true}
exit 0
""",
                "publish": """\
$ pachinko-client publish 'a//./é' 'k/ ?' --rank -7
stdin| b'\\xff\\x00'
out| {"outcome": "superseded"}
exit 0
""",
                "publish-batch": """\
$ pachinko-client publish-batch
stdin| b'{"pocket_key": "a/b", "record_key": "k", "rank": 7, "payload":
...|  "/wA="}\\n\\r\\n{"pocket_key": "a/b", "record_key": "k", "rank": 7, "payload": "/wA="}'
out| {"outcomes": ["created", "equal_rank"]}
exit 6
""",
                "pull": """\
$ pachinko-client pull c/1 --limit 1267650600228229401496703205376
out| {"outcome": "batch", "lease_id": "0197c2f0-0000-7000-8000-000000000001", "pocket_key":
...|  "a/b", "expires_at": 9, "records": [{"record_key": "k", "rank": 7, "payload": "/wA="}]}
exit 0
""",
                "lease": """\
$ pachinko-client lease ..
out| {"lease": {"lease_id": "0197c2f0-0000-7000-8000-000000000001", "pocket_key": "a/b",
...|  "expires_at": 9, "records": [{"record_key": "k", "rank": 7, "payload": "/wA=", "mark":
...|  "nacked"}]}}
exit 0
""",
                "ack": """\
$ pachinko-client ack 0197c2f0-0000-7000-8000-000000000001 c/1 a/b ''
out| {"expires_at": 9}
exit 0
""",
                "nack": """\
$ pachinko-client nack 0197c2f0-0000-7000-8000-000000000001 c/1 a/b ''
out| {"expires_at": 9}
exit 0
""",
                "renew": """\
$ pachinko-client renew 0197c2f0-0000-7000-8000-000000000001 c/1
out| {"expires_at": 0}
exit 0
""",
                "release": """\
$ pachinko-client release 0197c2f0-0000-7000-8000-000000000001 c/1
out| {"pocket": "idle", "lease_id": "0197c2f0-0000-7000-8000-000000000001"}
exit 0
""",
            }
        )[case_name(request)]
    )


@pytest.mark.parametrize(
    ("name", "status", "reply", "printed", "exit_code"),
    [
        (
            "readyz",
            503,
            b'{"error": "not_ready", "message": "why"}',
            {"ready": False, "message": "why"},
            3,
        ),
        ("pull", 200, b'{"outcome": "no_pocket"}', {"outcome": "no_pocket"}, 4),
        ("pull", 200, b'{"outcome": "nothing_claimed"}', {"outcome": "nothing_claimed"}, 7),
        ("lease", 204, b"", {"lease": None}, 5),
        (
            "publish-batch",
            200,
            b'{"outcomes": ["stale", "created"]}',
            {"outcomes": ["stale", "created"]},
            0,
        ),
    ],
)
def test_answer_that_is_data_has_its_own_exit_code(  # noqa: PLR0913 -- one row of a table.
    *,
    name: str,
    status: int,
    reply: bytes,
    printed: object,
    exit_code: int,
    respx2_router: respx2.MockRouter,
) -> None:
    """These are answers, so they go to standard output."""
    respx2_router.route().respond(status, content=reply)

    result = run(*BY_NAME[name].command, stdin=STDIN.get(name, b""))

    assert (result.exit_code, result.stderr) == (exit_code, "")
    assert json.loads(result.stdout) == printed


@pytest.mark.parametrize(
    ("code", "status", "_error", "exit_code"), REFUSALS, ids=[row[0] for row in REFUSALS]
)
def test_refusal_has_its_own_exit_code(
    code: str, status: int, _error: str, exit_code: int, respx2_router: respx2.MockRouter
) -> None:
    """The service's words are printed as they came; a pull that timed out names its consumer."""
    respx2_router.route().respond(status, json={"error": code, "message": "why: é"})
    printed = {"error": code, "status_code": status, "message": "why: é"}

    assert error_of(run("healthz"), exit_code) == printed
    if code == "request_timeout":
        assert error_of(run("pull", "c"), 31) == {**printed, "consumer_id": "c"}


def test_output_is_utf_8_even_with_a_lone_surrogate(respx2_router: respx2.MockRouter) -> None:
    """Text that UTF-8 cannot carry is printed as the JSON escape it came in."""
    respx2_router.route().respond(
        400, content=b'{"error": "bad_request", "message": "\\ud800 \xc3\xa9"}'
    )

    result = run("healthz")

    assert error_of(result, 20)["message"] == "\ud800 é"
    assert "\\ud800 é" in result.stderr


@pytest.mark.parametrize(
    ("raised", "error", "exit_code"),
    [
        (httpx2.ConnectError("x"), "transport_error", 10),
        (httpx2.ReadTimeout("x"), "transport_timeout", 11),
        (httpx2.InvalidURL("x"), "invalid_argument", 2),
        (KeyError("x"), "internal_error", 1),
    ],
)
def test_failure_has_its_own_exit_code(
    raised: Exception, error: str, exit_code: int, respx2_router: respx2.MockRouter
) -> None:
    """Whatever goes wrong is one JSON object on standard error."""
    respx2_router.route().side_effect = raised

    printed = error_of(run("healthz"), exit_code)

    assert printed["error"] == error
    assert printed.keys() == {"error", "message"}


def test_protocol_error_has_its_own_exit_code(respx2_router: respx2.MockRouter) -> None:
    """The status is all that is known of a reply outside the contract."""
    respx2_router.route().respond(502, content=b"Bad gateway")

    result = run("healthz")

    printed = error_of(result, 12)
    assert (printed["error"], printed["status_code"]) == ("protocol_error", 502)
    assert cli_transcript(["healthz"], result) == snapshot("""\
$ pachinko-client healthz
err| {"error": "protocol_error", "status_code": 502, "message": "Unexpected HTTP 502 reply: the
...|  body is not UTF-8 JSON"}
exit 12
""")


# ------------------------------------------------------------ root options ---


@pytest.mark.parametrize(
    "args", [("healthz",), PUBLISH, ("publish-batch",), ("--base-url", "", "healthz")]
)
def test_base_url_is_needed_before_any_input_is_read(args: tuple[str, ...]) -> None:
    """A missing base URL is reported without waiting on standard input."""
    if "publish" in args[0]:
        args = (*args, "--payload-file" if args[0] == "publish" else "--input", "/nonexistent")

    printed = error_of(run(*args, base_url=""), 2)

    assert printed == {
        "error": "invalid_argument",
        "message": "Missing --base-url option or PACHINKO_BASE_URL.",
    }


def test_root_options_reach_the_client(respx2_router: respx2.MockRouter) -> None:
    """The option wins over the variable, and one timeout stands for all phases."""
    respx2_router.route().respond(200, content=b"ok")

    run("healthz")
    run("--base-url", "http://option.invalid/x", "--timeout", "60", "healthz")

    first, second = (call.request for call in respx2_router.calls)
    assert first.extensions["timeout"]["read"] == 35.0  # noqa: PLR2004 -- the default.
    assert str(second.url) == "http://option.invalid/x/healthz"
    assert set(second.extensions["timeout"].values()) == {60.0}


def test_environment_is_trusted_only_on_request(
    monkeypatch: pytest.MonkeyPatch, respx2_router: respx2.MockRouter
) -> None:
    """A bad proxy setting is an invalid argument with `--trust-env`, and nothing without."""
    respx2_router.route().respond(200, content=b"ok")
    monkeypatch.setenv("HTTP_PROXY", "ftp://proxy.invalid")

    assert run("healthz").exit_code == 0
    assert run("--no-trust-env", "healthz").exit_code == 0
    assert error_of(run("--trust-env", "healthz"), 2)["error"] == "invalid_argument"


@pytest.mark.parametrize(
    "args",
    [
        ("--timeout", "0", "healthz"),
        ("--base-url", "ftp://h", "healthz"),
        ("pull", ""),
        ("pull", "c", "--limit", "-1"),
        ("renew", "odd", "c"),
        ("publish", "a", "", "--rank", "1"),
        ("publish", "a", "k", "--rank", str(2**63)),
    ],
)
def test_bad_argument_sends_nothing(
    args: tuple[str, ...], respx2_router: respx2.MockRouter
) -> None:
    """What the library refuses exits 2 with JSON."""
    assert error_of(run(*args), 2)["error"] == "invalid_argument"
    assert respx2_router.calls.call_count == 0


# ------------------------------------------------------------------- input ---


def test_payload_file_is_sent_byte_for_byte(
    tmp_path: Path, respx2_router: respx2.MockRouter
) -> None:
    """A payload is bytes, not text."""
    respx2_router.route().respond(200, json={"outcome": "created"})
    payload = tmp_path / "payload"
    payload.write_bytes(b"\xff\x00\r\n")

    assert run(*PUBLISH, "--payload-file", str(payload)).exit_code == 0

    assert json.loads(respx2_router.calls.last.request.content)["payload"] == "/wANCg=="


@pytest.mark.parametrize(
    "command",
    [(*PUBLISH, "--payload-file"), ("publish-batch", "--input")],
    ids=["publish", "batch"],
)
@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("./no//file", "No such file or directory"),
        ("", "Is a directory"),
        ("bad\0path", "embedded null byte"),
    ],
    ids=["missing", "directory", "nul"],
)
def test_unreadable_file_is_named_as_given(
    command: tuple[str, ...], path: str, reason: str
) -> None:
    """The message has the path as it was typed, and why it cannot be read."""
    message = error_of(run(*command, path), 2)["message"]

    assert isinstance(message, str)
    assert repr(path) in message
    assert reason in message


@needs_posix
@pytest.mark.parametrize("command", [PUBLISH, ("publish-batch",)], ids=["publish", "batch"])
@pytest.mark.parametrize("state", ["closed", "write-only", "non-blocking"])
def test_unreadable_standard_input_is_refused(
    command: tuple[str, ...], state: str, tmp_path: Path
) -> None:
    """A closed, unreadable or non-blocking standard input never becomes a cut payload."""
    args = ("--base-url", "http://127.0.0.1:1", *command)
    if state == "closed":
        closing = "import os, sys; os.close(0); os.execv(sys.argv[1], sys.argv[1:])"
        script = shutil.which("pachinko-client", path=str(Path(sys.executable).parent))
        assert script is not None
        result = subprocess.run(
            [sys.executable, "-c", closing, script, *args],
            capture_output=True,
            text=True,
            check=False,
        )
    elif state == "write-only":
        with (tmp_path / "out").open("wb") as stream:
            result = run_installed(*args, stdin=stream.fileno())
    else:
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as stream, os.fdopen(writer, "wb"):
            os.set_blocking(reader, False)
            os.write(writer, b"part")
            result = run_installed(*args, stdin=reader)
            assert stream.read() == b"part"

    assert (result.returncode, result.stdout) == (2, "")
    printed = json.loads(result.stderr)
    assert printed["error"] == "invalid_argument"
    assert "Cannot read '-'" in printed["message"]


@needs_posix
def test_named_pipe_is_read_whole(tmp_path: Path, respx2_router: respx2.MockRouter) -> None:
    """A blocking pipe is read to its end, across a pause."""
    respx2_router.route().respond(200, json={"outcome": "created"})
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    write = (
        "import sys, time; pipe = open(sys.argv[1], 'wb', 0);"
        "pipe.write(b'a'); time.sleep(0.05); pipe.write(b'b')"
    )

    with subprocess.Popen([sys.executable, "-c", write, str(pipe)]):
        assert run(*PUBLISH, "--payload-file", str(pipe)).exit_code == 0

    assert json.loads(respx2_router.calls.last.request.content)["payload"] == "YWI="


# ------------------------------------------------------------- batch input ---


def test_batch_lines_end_only_at_a_line_feed(respx2_router: respx2.MockRouter) -> None:
    """Blank lines are skipped, and other line separators belong to the row."""
    respx2_router.route().respond(200, json={"outcomes": ["created", "created"]})
    row = ROW.replace(b"a/b", "a\u2028\u0085b".encode()).replace(b", ", b",\r")

    assert run("publish-batch", stdin=b"\n \t\r\n" + row + b"\r\n" + ROW).exit_code == 0

    sent = json.loads(respx2_router.calls.last.request.content)["records"]
    assert [record["pocket_key"] for record in sent] == ["a\u2028\u0085b", "a/b"]


BAD_ROWS = {
    "utf-8": b'{"pocket_key": "\xff"}',
    "json": b"{",
    "bom": b"\xef\xbb\xbf" + ROW,
    "vertical-tab": b"\x0b",
    "no-break-space": "\u00a0".encode(),
    "deep": b"[" * 200_000,
    "long-integer": ROW.replace(b"7", b"7" * 5000),
    "constant": ROW.replace(b"7", b"NaN"),
    "repeated-key": ROW.replace(b"{", b'{"rank": 1, '),
    "array": b"[1]",
    "missing-key": b'{"pocket_key": "a"}',
    "extra-key": ROW.replace(b"{", b'{"new": 1, '),
    "rank-bool": ROW.replace(b"7", b"true"),
    "rank-range": ROW.replace(b"7", str(2**63).encode()),
    "key-type": ROW.replace(b'"k"', b"1"),
    "empty-key": ROW.replace(b'"k"', b'""'),
    "surrogate": ROW.replace(b'"k"', b'"\\ud800"'),
    "payload-type": ROW.replace(b'"/wA="', b"null"),
    "payload-base64": ROW.replace(b"/wA=", b"/wB="),
}


@pytest.mark.parametrize("name", BAD_ROWS)
def test_first_bad_row_is_named_and_nothing_is_sent(
    name: str, respx2_router: respx2.MockRouter, request: pytest.FixtureRequest
) -> None:
    """The message counts blank lines, and does not depend on the Python version."""
    result = run("publish-batch", stdin=b"\n".join([ROW, b"", BAD_ROWS[name], b"\xff"]))

    printed = error_of(result, 2)
    message = printed["message"]
    assert isinstance(message, str)
    assert printed["error"] == "invalid_argument"
    assert message.startswith("Line 3: ")
    assert name != "repeated-key" or "'rank'" in message
    assert respx2_router.calls.call_count == 0
    expected = snapshot(
        {
            "utf-8": "Line 3: not valid UTF-8.",
            "json": "Line 3: not valid JSON.",
            "bom": "Line 3: not valid JSON.",
            "vertical-tab": "Line 3: not valid JSON.",
            "no-break-space": "Line 3: not valid JSON.",
            "deep": "Line 3: not valid JSON.",
            "long-integer": "Line 3: not valid JSON.",
            "constant": "Line 3: NaN is not JSON.",
            "repeated-key": "Line 3: repeated key 'rank'.",
            "array": "Line 3: expected a JSON object.",
            "missing-key": "Line 3: expected exactly pocket_key, record_key, rank and payload.",
            "extra-key": "Line 3: expected exactly pocket_key, record_key, rank and payload.",
            "rank-bool": "Line 3: rank must be int, not bool.",
            "rank-range": "Line 3: rank must fit a signed 64-bit integer.",
            "key-type": "Line 3: record_key must be str, not int.",
            "empty-key": "Line 3: record_key must not be empty.",
            "surrogate": "Line 3: record_key must be valid UTF-8 without lone surrogates.",
            "payload-type": "Line 3: payload must be str, not NoneType.",
            "payload-base64": "Line 3: payload is not canonical base64.",
        }
    )
    assert message == expected[case_name(request)]


@pytest.mark.parametrize("stdin", [b"", b"\n \t\r\n"])
def test_batch_without_rows_is_refused(stdin: bytes) -> None:
    """There is nothing to send."""
    assert error_of(run("publish-batch", stdin=stdin), 2)["error"] == "invalid_argument"


# -------------------------------------------------------- help and version ---


@pytest.mark.parametrize("arg", ["--version", "version"])
def test_version_needs_no_base_url_and_no_colour(arg: str) -> None:
    """The version is plain text wherever it is printed."""
    result = run_installed(arg, env={"FORCE_COLOR": "1"})

    assert (result.returncode, result.stdout) == (0, f"pachinko-client {VERSION}\n")
    assert result.stderr == ""


def test_module_runs_like_the_script() -> None:
    """`python -m pachinko_client` is the same command."""
    command = [sys.executable, "-I", "-m", "pachinko_client", "--version"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)

    assert (result.returncode, result.stdout) == (0, f"pachinko-client {VERSION}\n")


@pytest.mark.parametrize(("args", "exit_code"), [((), 2), (("--help",), 0)])
def test_help_lists_every_option_and_command(args: tuple[str, ...], exit_code: int) -> None:
    """With no arguments the help is printed too."""
    result = run(*args)

    assert (result.exit_code, result.stderr) == (exit_code, "")
    assert "Usage: pachinko-client" in result.stdout
    for option in (
        "--version",
        "--help",
        "--base-url",
        "--timeout",
        "--trust-env",
        "--no-trust-env",
    ):
        assert option in result.stdout
    for command in ("version", *BY_NAME):
        assert re.search(rf"^│ {command} ", result.stdout, re.MULTILINE), command
    if args:
        assert cli_transcript(args, result) == snapshot("""\
$ pachinko-client --help
out|
out|  Usage: pachinko-client [OPTIONS] COMMAND [ARGS]...
out|
out|  Pure-Python client CLI for the pachinko work queue.
out|
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --version                        <bool>   Print the version and exit.                │
out| │ --base-url                       <str>    Base URL of the pachinko service.          │
out| │                                           [env var: PACHINKO_BASE_URL]               │
out| │ --timeout                        <float>  Seconds allowed for each phase of a        │
out| │                                           request, a whole upload included. By       │
out| │                                           default 35 to read, 10 to write, and 5 to  │
out| │                                           connect.                                   │
out| │ --trust-env    --no-trust-env    <bool>   Honour proxy and certificate environment   │
out| │                                           variables.                                 │
out| │                                           [default: no-trust-env]                    │
out| │ --help                           <bool>   Show this message and exit.                │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Commands ───────────────────────────────────────────────────────────────────────────╮
out| │ version        Print the version.                                                    │
out| │ healthz        Check that the service process is alive.                              │
out| │ readyz         Ask whether the service takes requests. Exits 3 if it does not.       │
out| │ publish        Publish one record.                                                   │
out| │ publish-batch  Publish many records. Exits 6 if any row has an equal rank.           │
out| │ pull           Take records under the consumer's lease.                              │
out| │ lease          Read the consumer's active lease, without extending it. Exits 5 if it │
out| │                has none.                                                             │
out| │ ack            Mark a held record as done.                                           │
out| │ nack           Mark a held record as not done.                                       │
out| │ renew          Extend a lease.                                                       │
out| │ release        End a lease and settle what it held.                                  │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""")


@pytest.mark.parametrize("command", ["publish", "publish-batch", "pull", "ack"])
def test_command_help(command: str) -> None:
    """The help of the commands with something to warn about."""
    result = run(command, "--help")

    assert result.exit_code == 0
    assert "Usage: pachinko-client " + command in result.stdout
    assert (
        cli_transcript([command, "--help"], result)
        == snapshot(
            {
                "publish": """\
$ pachinko-client publish --help
out|
out|  Usage: pachinko-client publish [OPTIONS] {POCKET_KEY} {RECORD_KEY}
out|
out|  Publish one record.
out|
out|  For a large payload on a slow link, raise the time allowed for the upload before the
out|  command:
out|  `pachinko-client --timeout 60 publish ...`.
out|
out| ╭─ Arguments ──────────────────────────────────────────────────────────────────────────╮
out| │ *    POCKET_KEY      <str>  Pocket key. [required]                                   │
out| │ *    RECORD_KEY      <str>  Record key in the pocket. [required]                     │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ *  --rank                INT     Signed 64-bit rank. [required]                      │
out| │    --payload-file        PATH    File holding the payload, or - for stdin.           │
out| │                                  [default: -]                                        │
out| │    --help                <bool>  Show this message and exit.                         │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""",
                "publish-batch": """\
$ pachinko-client publish-batch --help
out|
out|  Usage: pachinko-client publish-batch [OPTIONS]
out|
out|  Publish many records. Exits 6 if any row has an equal rank.
out|
out|  Each line is an object with exactly `pocket_key`, `record_key`, `rank` and `payload`
out|  (base64).
out|  For a large batch on a slow link, raise the time allowed for the upload before the
out|  command:
out|  `pachinko-client --timeout 60 publish-batch ...`.
out|
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --input        PATH    JSON Lines file, or - for stdin. [default: -]                 │
out| │ --help         <bool>  Show this message and exit.                                   │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""",
                "pull": """\
$ pachinko-client pull --help
out|
out|  Usage: pachinko-client pull [OPTIONS] {CONSUMER_ID}
out|
out|  Take records under the consumer's lease.
out|
out|  Exits 4 if no pocket is queued, and 7 if `--limit 0` found no lease to extend. After a
out|  timeout
out|  or a transport or protocol error, run `lease` before pulling again: the pull may have
out|  worked.
out|
out| ╭─ Arguments ──────────────────────────────────────────────────────────────────────────╮
out| │ *    CONSUMER_ID      <str>  Consumer id. [required]                                 │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --limit        INT     Most records to take. [default: 1]                            │
out| │ --help         <bool>  Show this message and exit.                                   │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""",
                "ack": """\
$ pachinko-client ack --help
out|
out|  Usage: pachinko-client ack [OPTIONS] {LEASE_ID} {CONSUMER_ID} {POCKET_KEY}
out|                             {RECORD_KEY}
out|
out|  Mark a held record as done.
out|
out|  Put `--` before the arguments if one of them starts with `-`.
out|
out| ╭─ Arguments ──────────────────────────────────────────────────────────────────────────╮
out| │ *    LEASE_ID         <str>  Id of an active lease. [required]                       │
out| │ *    CONSUMER_ID      <str>  Consumer id. [required]                                 │
out| │ *    POCKET_KEY       <str>  Pocket key. [required]                                  │
out| │ *    RECORD_KEY       <str>  Record key in the pocket. [required]                    │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out| ╭─ Options ────────────────────────────────────────────────────────────────────────────╮
out| │ --help        <bool>  Show this message and exit.                                    │
out| ╰──────────────────────────────────────────────────────────────────────────────────────╯
out|
exit 0
""",
            }
        )[command]
    )


@pytest.mark.parametrize(
    "args",
    [
        ("no-such-command",),
        ("publish", "a", "k"),
        ("healthz", "x"),
        *(("pull", "c", "--limit", text) for text in ("x", "1.0", "1_0", " 1 ", "٣")),
        *(("publish", "a", "k", "--rank", text) for text in ("1.0", "1_000", "", "9" * 5000)),
    ],
)
def test_usage_error_is_typers_own(args: tuple[str, ...]) -> None:
    """A command line that does not parse exits 2 with text, not JSON."""
    result = run(*args)

    assert (result.exit_code, result.stdout) == (2, "")
    assert "Usage: pachinko-client" in result.stderr
    if args == ("no-such-command",):
        assert "No such command 'no-such-command'." in result.stderr


@pytest.mark.parametrize(
    ("env", "coloured"),
    [
        ({}, False),
        ({"NO_COLOR": "1"}, False),
        ({"FORCE_COLOR": "1", "_TYPER_FORCE_DISABLE_TERMINAL": "1"}, False),
        ({"FORCE_COLOR": "1"}, True),
        ({"PY_COLORS": "1"}, True),
        ({"GITHUB_ACTIONS": "true"}, True),
    ],
)
def test_help_and_errors_follow_the_colour_settings(
    env: dict[str, str], *, coloured: bool
) -> None:
    """Colour is for terminals and for who asks for it."""
    helped, failed = run_installed("--help", env=env), run_installed("no-such-command", env=env)

    assert (helped.returncode, helped.stderr) == (0, "")
    assert (failed.returncode, failed.stdout) == (2, "")
    for text in (helped.stdout, failed.stderr):
        assert ("\x1b[" in text) is coloured
        assert "Usage: pachinko-client" in re.sub(r"\x1b\[[0-9;]*m", "", text)


def test_values_that_start_with_a_dash_follow_two(respx2_router: respx2.MockRouter) -> None:
    """`--` ends the options."""
    respx2_router.route().respond(200, json={"expires_at": 1})

    assert run("ack", "--", LEASE_ID, "-c", "-a", "-k").exit_code == 0

    assert json.loads(respx2_router.calls.last.request.content)["record_key"] == "-k"


@needs_posix
@pytest.mark.parametrize("unbuffered", ["", "1"], ids=["buffered", "unbuffered"])
@pytest.mark.parametrize("state", ["read-only", "broken-pipe"])
def test_cli_reports_an_answer_it_cannot_print(state: str, unbuffered: str) -> None:
    """The request was made, but losing its answer is an error like any other.

    Buffered, the write fails again when Python exits, which must not change what is reported.
    """
    script = Path(sys.executable).with_name("pachinko-client")
    with build_pact((BY_DESCRIPTION["healthz answers ok"],)).serve(verbose=False) as server:
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as read_end, os.fdopen(writer, "wb") as write_end:
            if state == "broken-pipe":
                read_end.close()
            done = subprocess.run(
                [script, "--base-url", str(server.url), "healthz"],
                stdout=read_end if state == "read-only" else write_end,
                stderr=subprocess.PIPE,
                env={**os.environ, "PYTHONUNBUFFERED": unbuffered},
                check=False,
            )

    assert done.returncode == 1
    assert json.loads(done.stderr)["error"] == "internal_error"
