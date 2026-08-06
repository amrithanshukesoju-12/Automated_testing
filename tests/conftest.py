"""Shared pytest fixtures."""
from __future__ import annotations

import os

import pytest

from tests.fixtures.server import serve

# If Playwright browsers were installed into a workspace-local dir (see README),
# point Playwright at it when the env var isn't already set.
_local_browsers = os.path.join(os.getcwd(), ".pw-browsers")
if not os.environ.get("PLAYWRIGHT_BROWSERS_PATH") and os.path.isdir(_local_browsers):
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = _local_browsers


@pytest.fixture(scope="session")
def site_url():
    """Start the fixture site once per test session and yield its base URL."""
    with serve() as base_url:
        yield base_url
