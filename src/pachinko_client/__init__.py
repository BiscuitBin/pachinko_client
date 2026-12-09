# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""pachinko_client: pure-Python anyio client for the pachinko work queue."""

from importlib.metadata import version as _version

__version__: str = _version("pachinko-client")

__all__ = ["__version__"]
