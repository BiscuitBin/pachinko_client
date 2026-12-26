# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Run the pachinko-client CLI via `python -m pachinko_client`."""

if __name__ == "__main__":
    from pachinko_client.cli import app

    app(prog_name="pachinko-client")
