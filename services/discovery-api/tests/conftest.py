"""Shared fixtures."""

from __future__ import annotations

import pytest

from app.security import rate_limit


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    """Default limits and empty counters for every test, so rate limits never leak between tests."""
    rate_limit.configure(signup="5/hour", key_create="20/hour", storage_uri="memory://")
    yield
    rate_limit.configure(signup="5/hour", key_create="20/hour", storage_uri="memory://")
