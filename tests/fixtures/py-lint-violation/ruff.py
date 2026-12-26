# Copyright 2026 Steven Cutting
# SPDX-License-Identifier: Apache-2.0
"""Positive control fixture for ruff lint gates."""

import asyncio
import os
import unittest
from unittest import mock as unittest_mock

import httpx
import mock
import pytest_mock
import respx
import trio

USED_IMPORTS: tuple[object, ...] = (
    asyncio,
    httpx,
    mock,
    pytest_mock,
    respx,
    trio,
    unittest,
    unittest_mock,
)

LONG_LINE = "This positive control deliberately exceeds ninety-nine characters so E501 must report it on every lint run."


def check_pt009(self: object) -> None:
    """Trigger PT009 without triggering unrelated lint rules."""
    self.assertEqual(1, 1)
