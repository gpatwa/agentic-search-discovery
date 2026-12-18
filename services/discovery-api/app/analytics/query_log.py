"""Per-account log of catalogue searches, and the reports built from it.

One record per search: the normalised query, what came back and how long it took. Nothing identifies the person who
searched: the API has no end-user identity, and no IP address or header is stored. Field names follow OpenSearch User
Behavior Insights (``query_id``, ``user_query``, ``query_response_hit_ids``) where they overlap, so the log can later be
exported in that shape. Records older than the retention period are deleted.

In SQLite, or in Postgres for several hosts, behind the ``QueryLog`` protocol like the account store.
Reports count first pages only, so paging through results does not inflate a query's count.

Click and conversion events (``ubi_events``) follow the UBI 1.3.0 event shape, restricted to ``click``,
``add_to_cart`` and ``purchase`` on a product the search returned. An event is accepted only for a ``query_id`` of the
same account whose stored results contain the product, and its position is the server's own rank for that product, not
what the client sent. Events carry no identity: ``client_id``, ``session_id``, ``user_id``, ``message``,
``message_type``, ``application``, ``user_query`` and any IP address are accepted in the request (UBI clients send
them) and dropped, never stored. Events are deleted with the same retention as searches.
"""

from __future__ import annotations

import json
import re
import threading
import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from app.storage import Database, Session, SqliteDatabase, SqlStore

MAX_HIT_IDS = 50  # the largest page the search request allows, so every result of a page is stored
EVENT_ACTIONS = ("click", "add_to_cart", "purchase")
CLOCK_SKEW = timedelta(minutes=5)
APPLICATION = "agentic-search-discovery"
DEFAULT_RETENTION_DAYS = 90
PURGE_EVERY = 1000  # writes between retention sweeps
_SPACE = re.compile(r"\s+")

# SQLite's schema. Postgres has its own in app/storage/migrations; change both together.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS query_log (
    query_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    user_query TEXT NOT NULL,
    locale TEXT,
    page INTEGER NOT NULL,
    total_matches INTEGER NOT NULL,
    result_count INTEGER NOT NULL,
    retrieval TEXT NOT NULL,
    match TEXT NOT NULL,
    query_response_hit_ids TEXT NOT NULL,
    latency_ms REAL NOT NULL,
    rewritten_query TEXT,
    page_size INTEGER
);
CREATE INDEX IF NOT EXISTS query_log_account_time ON query_log(account_id, timestamp);
CREATE TABLE IF NOT EXISTS ubi_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    query_id TEXT NOT NULL,
    action_name TEXT NOT NULL,
    object_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    timestamp TEXT NOT NULL,
    received_at TEXT NOT NULL,
    UNIQUE(account_id, query_id, action_name, object_id, timestamp)
);
CREATE INDEX IF NOT EXISTS ubi_events_account_time ON ubi_events(account_id, timestamp);
CREATE INDEX IF NOT EXISTS ubi_events_query ON ubi_events(query_id);
"""


def normalize_query(text: str) -> str:
    """Group spellings that search treats the same: NFKC (full-width to half-width), case-folded, spaces collapsed."""
    return _SPACE.sub(" ", unicodedata.normalize("NFKC", text)).strip().casefold()


def new_query_id() -> str:
    return str(uuid.uuid4())


@dataclass(frozen=True)
class SearchEvent:
    account_id: str
    user_query: str
    page: int
    total_matches: int
    result_count: int
    retrieval: str
    match: str
    latency_ms: float
    locale: str | None = None
    hit_ids: tuple[str, ...] = ()
    query_id: str = field(default_factory=new_query_id)
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    rewritten_query: str | None = None  # the approved rewrite that was searched instead, when the query found nothing
    page_size: int | None = None  # lets an event's position be the rank across pages


@dataclass(frozen=True)
class QueryCount:
    query: str
    searches: int
    zero_result_searches: int
    average_results: float
    last_searched: datetime


@dataclass(frozen=True)
class Summary:
    searches: int
    unique_queries: int
    zero_result_searches: int
    keyword_only_searches: int  # searches that ran without the model (none configured, old index, or model down)
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    rescued_searches: int = 0  # searches answered by an approved rewrite after the query itself found nothing
    clicked_searches: int = 0  # searches with at least one click event
    add_to_cart_searches: int = 0
    purchase_searches: int = 0
    mean_click_position: float | None = None
    rescued_clicked_searches: int = 0

    @property
    def zero_result_rate(self) -> float:
        return round(self.zero_result_searches / self.searches, 4) if self.searches else 0.0

    @property
    def click_through_rate(self) -> float:
        return round(self.clicked_searches / self.searches, 4) if self.searches else 0.0

    @property
    def conversion_rate(self) -> float:
        return round(self.purchase_searches / self.searches, 4) if self.searches else 0.0


@dataclass(frozen=True)
class EngagementCount:
    query: str
    searches: int
    clicked_searches: int
    click_through_rate: float


@dataclass(frozen=True)
class EventInput:
    """One event as the log needs it. ``object_id`` and ``query_id`` may be missing; they are then rejected."""

    action_name: str
    timestamp: str
    query_id: str | None = None
    object_id: str | None = None


@dataclass(frozen=True)
class RejectedEvent:
    index: int
    reason: str  # unsupported_action, unknown_query, not_in_results or bad_timestamp


@dataclass(frozen=True)
class EventResult:
    accepted: int = 0
    duplicates: int = 0
    rejected: tuple[RejectedEvent, ...] = ()


class QueryLog(Protocol):
    def record(self, event: SearchEvent) -> None: ...

    def summary(self, account_id: str, since: datetime) -> Summary: ...

    def top_queries(self, account_id: str, since: datetime, limit: int) -> list[QueryCount]: ...

    def zero_result_queries(self, account_id: str, since: datetime, limit: int) -> list[QueryCount]: ...

    def low_engagement_queries(
        self, account_id: str, since: datetime, limit: int, min_searches: int
    ) -> list[EngagementCount]: ...

    def popular_queries(
        self, account_id: str, since: datetime, min_searches: int, min_days: int, limit: int
    ) -> list[tuple[str, int]]: ...

    def accounts_with_searches(self, since: datetime) -> list[str]: ...

    def record_events(self, account_id: str, events: Sequence[EventInput]) -> EventResult: ...

    def export_queries(self, account_id: str, since: datetime, limit: int) -> list[dict]: ...

    def export_events(self, account_id: str, since: datetime, limit: int) -> list[dict]: ...

    def purge(self, before: datetime) -> int: ...


_ZERO = "COUNT(CASE WHEN total_matches = 0 THEN 1 END)"  # searches that found nothing


class SqlQueryLog(SqlStore):
    """The log's queries, for any ``Database``."""

    def __init__(
        self, db: Database, *, retention_days: int = DEFAULT_RETENTION_DAYS, owns_db: bool = False
    ) -> None:
        _check_retention(retention_days)
        super().__init__(db, owns_db=owns_db)
        self._count_lock = threading.Lock()
        self._retention = timedelta(days=retention_days)
        self._writes = 0
        self.purge(datetime.now(timezone.utc) - self._retention)

    def record(self, event: SearchEvent) -> None:
        self._db.execute(
            "INSERT INTO query_log (query_id, account_id, timestamp, user_query, locale, page, total_matches, "
            "result_count, retrieval, match, query_response_hit_ids, latency_ms, rewritten_query, page_size) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event.query_id, event.account_id, _iso(event.timestamp), normalize_query(event.user_query),
                event.locale, event.page, event.total_matches, event.result_count, event.retrieval, event.match,
                json.dumps(list(event.hit_ids[:MAX_HIT_IDS])), round(event.latency_ms, 2), event.rewritten_query,
                event.page_size,
            ),
        )
        with self._count_lock:
            self._writes += 1
            sweep = self._writes % PURGE_EVERY == 0
        if sweep:
            self.purge(datetime.now(timezone.utc) - self._retention)

    def summary(self, account_id: str, since: datetime) -> Summary:
        where = "account_id = ? AND timestamp >= ? AND page = 1"
        args = (account_id, _iso(since))
        with self._db.snapshot() as db:
            ((searches, unique, zero, keyword, rescued),) = db.execute(
                f"SELECT COUNT(*), COUNT(DISTINCT user_query), {_ZERO}, "
                "COUNT(CASE WHEN retrieval = 'lexical' THEN 1 END), COUNT(rewritten_query) "
                f"FROM query_log WHERE {where}",
                args,
            ).rows
            p50 = self._percentile(db, where, args, searches, 0.50)
            p95 = self._percentile(db, where, args, searches, 0.95)
            clicked = self._searches_with(db, where, args, "click")
            carted = self._searches_with(db, where, args, "add_to_cart")
            bought = self._searches_with(db, where, args, "purchase")
            ((mean_position,),) = db.execute(
                "SELECT AVG(CAST(e.position AS DOUBLE PRECISION)) FROM ubi_events e JOIN query_log q "
                "ON e.query_id = q.query_id AND e.account_id = q.account_id "
                "WHERE q.account_id = ? AND q.timestamp >= ? AND q.page = 1 AND e.action_name = 'click'",
                args,
            ).rows
            rescued_clicked = self._searches_with(db, where + " AND rewritten_query IS NOT NULL", args, "click")
        return Summary(
            searches=searches, unique_queries=unique, zero_result_searches=zero, keyword_only_searches=keyword,
            latency_p50_ms=p50, latency_p95_ms=p95, rescued_searches=rescued, clicked_searches=clicked,
            add_to_cart_searches=carted, purchase_searches=bought,
            mean_click_position=round(mean_position, 2) if mean_position is not None else None,
            rescued_clicked_searches=rescued_clicked,
        )

    def _searches_with(self, db: Session, where: str, args: tuple[str, str], action: str) -> int:
        ((count,),) = db.execute(
            f"SELECT COUNT(*) FROM query_log WHERE {where} AND EXISTS (SELECT 1 FROM ubi_events e "
            "WHERE e.query_id = query_log.query_id AND e.account_id = query_log.account_id AND e.action_name = ?)",
            (*args, action),
        ).rows
        return count

    def _percentile(
        self, db: Session, where: str, args: tuple[str, str], count: int, q: float
    ) -> float | None:
        if count == 0:
            return None
        ((latency,),) = db.execute(
            f"SELECT latency_ms FROM query_log WHERE {where} ORDER BY latency_ms LIMIT 1 OFFSET ?",
            (*args, min(count - 1, int(q * count))),
        ).rows
        return float(latency)

    def top_queries(self, account_id: str, since: datetime, limit: int) -> list[QueryCount]:
        return self._grouped(account_id, since, limit, zero_only=False)

    def zero_result_queries(self, account_id: str, since: datetime, limit: int) -> list[QueryCount]:
        return self._grouped(account_id, since, limit, zero_only=True)

    def _grouped(self, account_id: str, since: datetime, limit: int, *, zero_only: bool) -> list[QueryCount]:
        having = f"HAVING {_ZERO} > 0" if zero_only else ""
        order = f"{_ZERO} DESC," if zero_only else ""
        rows = self._db.execute(
            f"SELECT user_query, COUNT(*), {_ZERO}, AVG(CAST(total_matches AS DOUBLE PRECISION)), MAX(timestamp) "
            "FROM query_log WHERE account_id = ? AND timestamp >= ? AND page = 1 "
            f"GROUP BY user_query {having} ORDER BY {order} COUNT(*) DESC, user_query LIMIT ?",
            (account_id, _iso(since), limit),
        ).rows
        return [
            QueryCount(
                query=row[0], searches=row[1], zero_result_searches=row[2], average_results=round(row[3], 2),
                last_searched=datetime.fromisoformat(row[4]),
            )
            for row in rows
        ]

    def low_engagement_queries(
        self, account_id: str, since: datetime, limit: int, min_searches: int
    ) -> list[EngagementCount]:
        """Queries that returned results but are rarely clicked, lowest click-through first."""
        rows = self._db.execute(
            "SELECT user_query, searches, clicked FROM (SELECT user_query, COUNT(*) AS searches, "
            "COUNT(CASE WHEN EXISTS (SELECT 1 FROM ubi_events e WHERE e.query_id = query_log.query_id "
            "AND e.account_id = query_log.account_id AND e.action_name = 'click') THEN 1 END) AS clicked "
            "FROM query_log WHERE account_id = ? AND timestamp >= ? AND page = 1 AND total_matches > 0 "
            "GROUP BY user_query HAVING COUNT(*) >= ?) AS grouped "
            "ORDER BY CAST(clicked AS DOUBLE PRECISION) / searches, searches DESC, user_query LIMIT ?",
            (account_id, _iso(since), min_searches, limit),
        ).rows
        return [
            EngagementCount(
                query=row[0], searches=row[1], clicked_searches=row[2], click_through_rate=round(row[2] / row[1], 4)
            )
            for row in rows
        ]

    def popular_queries(
        self, account_id: str, since: datetime, min_searches: int, min_days: int, limit: int
    ) -> list[tuple[str, int]]:
        """Queries that found products as typed (first page, no approved rewrite), searched at least ``min_searches``
        times on at least ``min_days`` distinct UTC days, most searched first. Counts, never per-search rows."""
        rows = self._db.execute(
            "SELECT user_query, COUNT(*) FROM query_log WHERE account_id = ? AND timestamp >= ? AND page = 1 "
            "AND total_matches > 0 AND rewritten_query IS NULL GROUP BY user_query "
            "HAVING COUNT(*) >= ? AND COUNT(DISTINCT substr(timestamp, 1, 10)) >= ? "
            "ORDER BY COUNT(*) DESC, user_query LIMIT ?",
            (account_id, _iso(since), min_searches, min_days, limit),
        ).rows
        return [(row[0], int(row[1])) for row in rows]

    def accounts_with_searches(self, since: datetime) -> list[str]:
        rows = self._db.execute(
            "SELECT DISTINCT account_id FROM query_log WHERE timestamp >= ? ORDER BY account_id", (_iso(since),)
        ).rows
        return [row[0] for row in rows]

    def record_events(self, account_id: str, events: Sequence[EventInput]) -> EventResult:
        accepted = duplicates = 0
        rejected: list[RejectedEvent] = []
        received = _iso(datetime.now(timezone.utc))
        with self._db.session() as db:
            for index, event in enumerate(events):
                reason = self._insert_event(db, account_id, event, received)
                if reason is None:
                    accepted += 1
                elif reason == "duplicate":
                    duplicates += 1
                else:
                    rejected.append(RejectedEvent(index, reason))
        return EventResult(accepted=accepted, duplicates=duplicates, rejected=tuple(rejected))

    def _insert_event(self, db: Session, account_id: str, event: EventInput, received: str) -> str | None:
        if event.action_name not in EVENT_ACTIONS:
            return "unsupported_action"
        row = (
            db.execute(
                "SELECT timestamp, page, page_size, query_response_hit_ids FROM query_log "
                "WHERE query_id = ? AND account_id = ?",
                (event.query_id, account_id),
            ).first
            if event.query_id
            else None
        )
        if row is None:
            return "unknown_query"
        searched_at, page, page_size, hit_json = row
        hits = json.loads(hit_json)
        if event.object_id is None or event.object_id not in hits:
            return "not_in_results"
        moment = _parse_aware(event.timestamp)
        if moment is None:
            return "bad_timestamp"
        if moment > datetime.now(timezone.utc) + CLOCK_SKEW or moment < datetime.fromisoformat(searched_at) - CLOCK_SKEW:
            return "bad_timestamp"
        index = hits.index(event.object_id)
        position = ((page - 1) * page_size if page_size else 0) + index + 1
        inserted = db.execute(
            "INSERT INTO ubi_events (account_id, query_id, action_name, object_id, position, timestamp, "
            "received_at) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (account_id, event.query_id, event.action_name, event.object_id, position, _iso(moment), received),
        ).rowcount
        return None if inserted else "duplicate"

    def export_queries(self, account_id: str, since: datetime, limit: int) -> list[dict]:
        """Searches as UBI 1.3.0 query objects, oldest first (the newest ``limit`` of the window)."""
        rows = self._db.execute(
            "SELECT query_id, user_query, timestamp, query_response_hit_ids, locale, page, page_size, "
            "total_matches, retrieval, match, rewritten_query FROM query_log "
            "WHERE account_id = ? AND timestamp >= ? ORDER BY timestamp DESC, query_id DESC LIMIT ?",
            (account_id, _iso(since), limit),
        ).rows
        out = []
        for qid, text, when, hits, locale, page, page_size, total, retrieval, match, rewritten in reversed(rows):
            attributes = {
                "locale": locale, "page": page, "page_size": page_size, "total_matches": total,
                "retrieval": retrieval, "match": match, "rewritten_query": rewritten,
            }
            out.append({
                "query_id": qid, "user_query": text, "timestamp": when, "query_response_hit_ids": json.loads(hits),
                "object_id_field": "product_id", "application": APPLICATION,
                "query_attributes": {k: v for k, v in attributes.items() if v is not None},
            })
        return out

    def export_events(self, account_id: str, since: datetime, limit: int) -> list[dict]:
        """Events as UBI 1.3.0 event objects, oldest first (the newest ``limit`` of the window)."""
        rows = self._db.execute(
            "SELECT action_name, query_id, timestamp, object_id, position FROM ubi_events "
            "WHERE account_id = ? AND timestamp >= ? ORDER BY timestamp DESC, event_id DESC LIMIT ?",
            (account_id, _iso(since), limit),
        ).rows
        return [
            {
                "action_name": action, "query_id": qid, "timestamp": when, "application": APPLICATION,
                "event_attributes": {
                    "object": {"object_id": oid, "object_id_field": "product_id", "object_id_type": "product"},
                    "position": {"ordinal": position},
                },
            }
            for action, qid, when, oid, position in reversed(rows)
        ]

    def purge(self, before: datetime) -> int:
        self._db.execute("DELETE FROM ubi_events WHERE timestamp < ?", (_iso(before),))
        return self._db.execute("DELETE FROM query_log WHERE timestamp < ?", (_iso(before),)).rowcount


class SqliteQueryLog(SqlQueryLog):
    def __init__(self, path: str | Path, *, retention_days: int = DEFAULT_RETENTION_DAYS) -> None:
        _check_retention(retention_days)
        db = SqliteDatabase(path)
        db.execute("PRAGMA journal_mode = WAL")  # searches write while reports read
        db.script(_SCHEMA)
        columns = db.columns("query_log")
        if "rewritten_query" not in columns:  # a log created before rewrites existed
            db.execute("ALTER TABLE query_log ADD COLUMN rewritten_query TEXT")
        if "page_size" not in columns:  # a log created before event positions existed
            db.execute("ALTER TABLE query_log ADD COLUMN page_size INTEGER")
        super().__init__(db, retention_days=retention_days, owns_db=True)


def _check_retention(days: int) -> None:
    if not 1 <= days <= 365:
        raise ValueError("retention must be 1 to 365 days")


def _iso(moment: datetime) -> str:
    """UTC with fixed width, so text comparison orders like time."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def _parse_aware(text: str) -> datetime | None:
    text = text.strip()
    try:
        moment = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return None
    return moment if moment.utcoffset() is not None else None
