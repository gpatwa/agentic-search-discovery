"""Search analytics for the self-serve catalogue API."""

from app.analytics.query_log import (
    EngagementCount,
    EventInput,
    EventResult,
    QueryCount,
    QueryLog,
    RejectedEvent,
    SearchEvent,
    SqliteQueryLog,
    Summary,
    normalize_query,
)

__all__ = [
    "EngagementCount", "EventInput", "EventResult", "QueryCount", "QueryLog", "RejectedEvent", "SearchEvent",
    "SqliteQueryLog", "Summary", "normalize_query",
]
