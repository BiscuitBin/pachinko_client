# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
import os
import subprocess
from collections.abc import Iterator

import pytest


@pytest.fixture
def server_url() -> Iterator[str]:
    """The URL of a fresh, empty pachinko server."""
    binary = os.environ.get("PACHINKO_BIN")
    if not binary:
        pytest.skip("PACHINKO_BIN does not name a pachinko server binary")
    command = [binary, "--listen", "127.0.0.1:0"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as server:
        try:
            assert server.stdout
            _, url = server.stdout.readline().split("listening on ")
            yield url.strip()
        finally:
            server.terminate()
