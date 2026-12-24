"""Errors every search engine raises, so callers catch them without naming an engine."""

from __future__ import annotations


class EngineError(RuntimeError):
    """The engine rejected a request."""


class EngineUnavailable(EngineError):
    """The engine could not be reached or answered with a server error; callers may degrade."""


class BucketLimitExceeded(EngineError):
    """A fixed-width bucket request would return more buckets than ``app.engine.types.MAX_BUCKETS``; the caller's
    request is wrong, not the engine, so callers report it as a bad request."""


class IndexMissing(EngineError):
    """A write that must not create an index found none."""
