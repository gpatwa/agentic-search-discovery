"""Errors every search engine raises, so callers catch them without naming an engine."""

from __future__ import annotations


class EngineError(RuntimeError):
    """The engine rejected a request."""


class EngineUnavailable(EngineError):
    """The engine could not be reached or answered with a server error; callers may degrade."""
