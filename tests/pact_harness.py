# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Shared Pact consumer contract harness helpers."""

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from pact import Pact
from pact.pact import PactServer
from pact.types import URL

CONSUMER_NAME = "pachinko-client"
PROVIDER_NAME = "pachinko"


class PactHarness:
    """Per-test Pact contract builder owning the mock server lifecycle."""

    def __init__(self, pact: Pact, stack: ExitStack) -> None:
        """Initialise the harness for one test's Pact contract and ExitStack."""
        self._pact = pact
        self._stack = stack
        self._server: PactServer | None = None

    @property
    def pact(self) -> Pact:
        """Return the Pact instance for defining expected interactions."""
        return self._pact

    @property
    def server(self) -> PactServer | None:
        """Return the active Pact mock server if started, otherwise None."""
        return self._server

    def start(self) -> URL:
        """Start the mock server after interactions are defined and return its URL."""
        if self._server is not None:
            msg = "Pact mock server has already been started for this test."
            raise RuntimeError(msg)
        self._server = self._stack.enter_context(self._pact.serve())
        return self._server.url

    def clear_server(self) -> None:
        """Drop the server reference so the FFI handle can clean up on teardown."""
        self._server = None


@contextmanager
def managed_pact_harness(
    output_dir: Path,
    *,
    should_publish: Callable[[], bool] | None = None,
) -> Iterator[PactHarness]:
    """Set up a Pact contract, run the mock server, and write matched contracts."""
    pact = Pact(CONSUMER_NAME, PROVIDER_NAME).with_specification("V4")
    stack = ExitStack()
    harness = PactHarness(pact, stack)
    try:
        # Pact 4.x freezes interactions when `pact.serve()` starts, so tests define
        # interactions before calling `harness.start()`, while this context owns
        # stopping, mismatch verification, and writing matched pacts on exit.
        with stack:
            yield harness
            server = harness.server
            if server is None:
                msg = "Pact mock server was never started; call harness.start()."
                raise RuntimeError(msg)
            if server.matched and (should_publish is None or should_publish()):
                server.write_file(output_dir, overwrite=False)
    finally:
        harness.clear_server()
