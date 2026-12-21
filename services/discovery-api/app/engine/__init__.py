"""The search-engine interface for the catalogue API (``SearchEngine``) and its engine-neutral types.

OpenSearch (``app.engine.opensearch.OpenSearchEngine``) is the only implementation. Callers depend on the protocol;
only ``app.main`` and ``create_engine`` pick the implementation. ``tests/test_engine_boundary.py`` keeps engine
modules from being imported anywhere else.
"""

from __future__ import annotations

from app.engine.errors import EngineError, EngineUnavailable
from app.engine.protocol import SearchEngine


def create_engine(settings: object, *, timeout: float | None = None) -> SearchEngine:
    """The engine ``settings`` (``app.config.Settings``) configure, for command-line tools and background jobs that
    run outside ``create_app``. ``timeout`` overrides the request timeout."""
    from app.engine.opensearch import OpenSearchEngine  # noqa: PLC0415 - only the chosen engine is imported

    return OpenSearchEngine.from_settings(settings, timeout=timeout)


__all__ = ["EngineError", "EngineUnavailable", "SearchEngine", "create_engine"]
