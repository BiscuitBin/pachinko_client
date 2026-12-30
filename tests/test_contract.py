# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""The Pact contract: every row through the library and the CLI, plus controls."""

import json
import os
import re
from http import HTTPStatus

import httpx2
import pytest
from typer.testing import CliRunner

from contract import (
    BY_DESCRIPTION,
    CONTRACT_PATH,
    INTERACTIONS,
    REPO_ROOT,
    UUID_PATTERN,
    Interaction,
    build_pact,
    render_contract,
)
from pachinko_client import PachinkoClient, ProtocolError
from pachinko_client.cli import app
from routes import LEASE_ID, OTHER_LEASE_ID, ROUTES

PACTS_README = CONTRACT_PATH.parent / "README.md"


def _documented_states() -> dict[str, tuple[frozenset[str], frozenset[str], frozenset[str]]]:
    """Parse `pacts/README.md`'s state table into required params, optional params, and returns."""
    text = PACTS_README.read_text(encoding="utf-8")
    body = text.split("| State | Parameters |", 1)[1].split("\n\n", 1)[0]
    states: dict[str, tuple[frozenset[str], frozenset[str], frozenset[str]]] = {}
    for line in body.splitlines():
        if not line.startswith("| `"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        name = cells[0].strip("`")
        required: set[str] = set()
        optional: set[str] = set()
        for part in cells[1].split(","):
            found = re.search(r"`([^`]+)`", part)
            if found is None:
                continue
            if "(optional)" in part:
                optional.add(found.group(1))
            else:
                required.add(found.group(1))
        returns = frozenset(re.findall(r"`([^`]+)`", cells[3]))
        states[name] = (frozenset(required), frozenset(optional), returns)
    return states


def test_pact_telemetry_is_disabled() -> None:
    """Pact must never report usage over the network."""
    assert os.environ.get("PACT_DO_NOT_TRACK") == "true"


@pytest.mark.parametrize("row", INTERACTIONS, ids=lambda row: row.description)
async def test_library_honours_contract_row(row: Interaction) -> None:
    """Each row's library call matches Pact's mock server on both backends."""
    with build_pact((row,)).serve(verbose=False) as server:
        async with PachinkoClient(str(server.url)) as client:
            if row.answer.error is not None:
                with pytest.raises(row.answer.error) as caught:
                    await row.request.call(client)
                assert (
                    caught.value.code,
                    caught.value.status_code,
                    caught.value.message,
                ) == (
                    row.answer.printed["error"],
                    row.answer.printed["status_code"],
                    row.answer.printed["message"],
                )
            else:
                got = await row.request.call(client)
                assert got == row.answer.result
                assert type(got) is type(row.answer.result)


@pytest.mark.parametrize("row", INTERACTIONS, ids=lambda row: row.description)
def test_cli_honours_contract_row(row: Interaction, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each row's CLI command matches Pact's mock server in process."""
    monkeypatch.delenv("PACHINKO_BASE_URL", raising=False)
    with build_pact((row,)).serve(verbose=False) as server:
        result = CliRunner().invoke(
            app,
            row.request.command,
            input=row.request.stdin,
            prog_name="pachinko-client",
            env={"PACHINKO_BASE_URL": str(server.url)},
        )

    assert result.exit_code == row.answer.exit_code, result.output
    if row.answer.error is not None:
        assert result.stdout == ""
        (line,) = result.stderr.splitlines()
    else:
        assert result.stderr == ""
        (line,) = result.stdout.splitlines()
    assert json.loads(line) == row.answer.printed


def test_tracked_contract_is_up_to_date() -> None:
    """The committed Pact file is byte for byte what the table writes, in any order."""
    expected = render_contract()
    assert render_contract(tuple(reversed(INTERACTIONS))) == expected
    assert CONTRACT_PATH.is_file(), f"Missing {CONTRACT_PATH}: run `just pact`"
    actual = CONTRACT_PATH.read_bytes()
    assert actual == expected, (
        f"{CONTRACT_PATH.relative_to(REPO_ROOT)} does not match tests/contract.py: run `just pact`"
    )
    parsed = json.loads(actual)
    assert len(parsed["interactions"]) == len(INTERACTIONS)
    assert "pactRust" not in parsed["metadata"]


def test_duplicate_description_is_refused() -> None:
    """Two rows sharing a description fail instead of silently collapsing in Pact."""
    row = INTERACTIONS[0]
    with pytest.raises(ValueError, match="Duplicate interaction description"):
        render_contract((row, row))


def test_every_route_has_a_non_refusal_row() -> None:
    """Every route in `routes.ROUTES` is covered by at least one non-refusal interaction."""
    covered = {
        (row.request.method, row.request.command[0])
        for row in INTERACTIONS
        if row.answer.error is None
    }
    expected = {(route.method, route.command[0]) for route in ROUTES}
    assert expected <= covered, f"Routes missing non-refusal contract rows: {expected - covered}"


def test_every_json_request_fixes_content_type() -> None:
    """Every row with a JSON request body pins `Content-Type: application/json`."""
    parsed = json.loads(render_contract())
    by_description = {item["description"]: item for item in parsed["interactions"]}
    for row in INTERACTIONS:
        if row.request.body is not None:
            headers = by_description[row.description]["request"].get("headers", {})
            assert headers.get("Content-Type") == ["application/json"], row.description


def test_rendered_lease_paths_match_provider_states() -> None:
    """Leased rows get `/leases/${lease_id}/<action>` + regex; all other rows stay literal."""
    parsed = json.loads(render_contract())
    for interaction in parsed["interactions"]:
        desc = interaction["description"]
        states = [state["name"] for state in interaction["providerStates"]]
        request = interaction["request"]
        path: str = request["path"]
        generators = request.get("generators")
        matching_rules = request.get("matchingRules", {})
        assert path == BY_DESCRIPTION[desc].request.path, desc
        if path.startswith("/leases/") and "a consumer holds a lease" in states:
            action = BY_DESCRIPTION[desc].request.command[0]
            assert generators == {
                "path": {
                    "type": "ProviderState",
                    "expression": f"/leases/${{lease_id}}/{action}",
                }
            }, desc
            assert matching_rules.get("path") == {
                "combine": "AND",
                "matchers": [{"match": "regex", "regex": rf"^/leases/{UUID_PATTERN}/{action}$"}],
            }, desc
        else:
            assert not generators, desc
            assert "path" not in matching_rules, desc


@pytest.mark.parametrize(
    "raw_path",
    [b"/consumers/c/1/pull", b"/consumers/c%2f1/pull"],
    ids=["unencoded-slash", "lowercase-escape"],
)
async def test_mismatch_control_path_encoding(raw_path: bytes) -> None:
    """Changing the raw percent-encoding of a path fails the mock server."""
    row = BY_DESCRIPTION["pull returns a batch for a consumer id with a slash"]
    with build_pact((row,)).serve(raises=False, verbose=False) as server:
        async with httpx2.AsyncClient(trust_env=False) as http:
            url = httpx2.URL(str(server.url)).copy_with(raw_path=raw_path)
            response = await http.post(url, json={"limit": 10})
        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        assert not server.matched


async def test_mismatch_control_body() -> None:
    """Changing a request body field fails the mock server."""
    row = BY_DESCRIPTION["pull returns a batch of two records"]
    with build_pact((row,)).serve(raises=False, verbose=False) as server:
        async with PachinkoClient(str(server.url)) as client:
            with pytest.raises(ProtocolError) as caught:
                await client.acquire_lease("consumer-1", 11)
        assert caught.value.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        assert not server.matched


async def test_published_lease_path_takes_any_lease_id() -> None:
    """The contract's lease-path pattern matches the id of whichever lease a service grants."""
    row = BY_DESCRIPTION["ack marks a held record"]
    with build_pact((row,), for_contract=True).serve(verbose=False) as server:
        async with PachinkoClient(str(server.url)) as client:
            await client.ack(OTHER_LEASE_ID, "consumer-1", "invoices/eu", "7")


async def test_mismatch_control_lease_action() -> None:
    """Sending a different lease action fails the contract's lease-path regex matcher."""
    row = BY_DESCRIPTION["ack marks a held record"]
    with build_pact((row,), for_contract=True).serve(raises=False, verbose=False) as server:
        async with PachinkoClient(str(server.url)) as client:
            with pytest.raises(ProtocolError) as caught:
                await client.nack(LEASE_ID, "consumer-1", "invoices/eu", "7")
        assert caught.value.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        assert not server.matched


async def test_mismatch_control_lease_id() -> None:
    """Sending a different well-formed lease id fails the served mock server."""
    row = BY_DESCRIPTION["ack marks a held record"]
    with build_pact((row,)).serve(raises=False, verbose=False) as server:
        async with PachinkoClient(str(server.url)) as client:
            with pytest.raises(ProtocolError) as caught:
                await client.ack(OTHER_LEASE_ID, "consumer-1", "invoices/eu", "7")
        assert caught.value.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        assert not server.matched


async def test_mismatch_control_content_type() -> None:
    """Sending the same JSON bytes with `text/plain` fails the mock server."""
    row = BY_DESCRIPTION["pull returns a batch of two records"]
    with build_pact((row,)).serve(raises=False, verbose=False) as server:
        async with httpx2.AsyncClient(trust_env=False) as http:
            response = await http.post(
                f"{server.url}/consumers/consumer-1/pull",
                content=b'{"limit":10}',
                headers={"Content-Type": "text/plain"},
            )
        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        assert not server.matched


def test_every_interaction_starts_from_an_empty_queue() -> None:
    """Every interaction resets the queue first so no record leaks between interactions."""
    for row in INTERACTIONS:
        assert row.states, row.description
        assert row.states[0][0] == "the queue is empty", row.description
    parsed = json.loads(render_contract())
    for interaction in parsed["interactions"]:
        assert interaction["providerStates"][0]["name"] == "the queue is empty"


def test_provider_states_match_pacts_readme() -> None:
    """The states, parameters, and returns used match `pacts/README.md` in both directions."""
    documented = _documented_states()
    assert documented
    used_params: dict[str, set[str]] = {}
    used_without_optional: set[str] = set()
    for row in INTERACTIONS:
        for name, params in row.states:
            assert name in documented, f"Undocumented state {name!r} in {row.description!r}"
            required, optional, _ = documented[name]
            keys = frozenset(params or {})
            assert required <= keys <= (required | optional), (
                f"State {name!r} in {row.description!r} has params {sorted(keys)}, "
                f"expected required {sorted(required)} and optional {sorted(optional)}"
            )
            used_params.setdefault(name, set()).update(keys)
            if optional and not (keys & optional):
                used_without_optional.add(name)

    assert set(used_params) == set(documented), (
        f"Unused documented states: {sorted(set(documented) - set(used_params))}"
    )
    for name, (required, optional, _) in documented.items():
        expected_params = required | optional
        assert used_params[name] == expected_params, (
            f"State {name!r} unused documented params: "
            f"{sorted(expected_params - used_params[name])}"
        )
        if optional:
            assert name in used_without_optional, (
                f"State {name!r} always passes optional params {sorted(optional)}"
            )

    parsed = json.loads(render_contract())
    used_returns: set[str] = set()
    for interaction in parsed["interactions"]:
        referenced = set(re.findall(r"\$\{(\w+)\}", json.dumps(interaction)))
        available: set[str] = set()
        for state in interaction["providerStates"]:
            available.update(documented[state["name"]][2])
        assert referenced <= available, (
            f"Interaction {interaction['description']!r} references {sorted(referenced)}, "
            f"but its states return {sorted(available)}"
        )
        used_returns.update(referenced)
    documented_returns = {var for _, _, returns in documented.values() for var in returns}
    assert used_returns == documented_returns, (
        f"Returns mismatch: contract uses {sorted(used_returns)}, "
        f"pacts/README.md lists {sorted(documented_returns)}"
    )
