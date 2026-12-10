"""Per-account log of catalogue searches, and the reports built from it.

One record per search: the normalised query, what came back and how long it took. Nothing identifies the person who
searched: the API has no end-user identity, and no IP address or header is stored. Field names follow OpenSearch User
Behavior Insights (``query_id``, ``user_query``, ``query_response_hit_ids``) where they overlap, so the log can later be
exported in that shape. Records older than the retention period are deleted.

SQLite for one API process, behind the ``QueryLog`` protocol so Postgres can replace it, like the account store.
Reports count first pages only, so paging through results does not inflate a query's count.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

MAX_HIT_IDS = 10
PURGE_EVERY = 1000  # writes between retention sweeps
_SPACE = re.compile(r"\s+")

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
    rewritten_query TEXT
);
CREATE INDEX IF NOT EXISTS query_log_account_time ON query_log(account_id, timestamp);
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

    @property
    def zero_result_rate(self) -> float:
        return round(self.zero_result_searches / self.searches, 4) if self.searches else 0.0


class QueryLog(Protocol):
    def record(self, event: SearchEvent) -> None: ...

    def summary(self, account_id: str, since: datetime) -> Summary: ...

    def top_queries(self, account_id: str, since: datetime, limit: int) -> list[QueryCount]: ...

    def zero_result_queries(self, account_id: str, since: datetime, limit: int) -> list[QueryCount]: ...

    def purge(self, before: datetime) -> int: ...


class SqliteQueryLog:
    def __init__(self, path: str | Path, *, retention_days: int = 90) -> None:
        if not 1 <= retention_days <= 365:
            raise ValueError("retention must be 1 to 365 days")
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode = WAL")  # searches write while reports read
        self._db.executescript(_SCHEMA)
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(query_log)")}
        if "rewritten_query" not in columns:  # a log created before rewrites existed
            self._db.execute("ALTER TABLE query_log ADD COLUMN rewritten_query TEXT")
        self._lock = threading.Lock()
        self._retention = timedelta(days=retention_days)
        self._writes = 0
        self.purge(datetime.now(timezone.utc) - self._retention)

    def close(self) -> None:
        self._db.close()

    def record(self, event: SearchEvent) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO query_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event.query_id, event.account_id, _iso(event.timestamp), normalize_query(event.user_query),
                    event.locale, event.page, event.total_matches, event.result_count, event.retrieval, event.match,
                    json.dumps(list(event.hit_ids[:MAX_HIT_IDS])), round(event.latency_ms, 2), event.rewritten_query,
                ),
            )
            self._writes += 1
            sweep = self._writes % PURGE_EVERY == 0
        if sweep:
            self.purge(datetime.now(timezone.utc) - self._retention)

    def summary(self, account_id: str, since: datetime) -> Summary:
        where = "account_id = ? AND timestamp >= ? AND page = 1"
        args = (account_id, _iso(since))
        with self._lock:
            searches, unique, zero, keyword, rescued = self._db.execute(
                f"SELECT COUNT(*), COUNT(DISTINCT user_query), COALESCE(SUM(total_matches = 0), 0), "
                f"COALESCE(SUM(retrieval = 'lexical'), 0), COALESCE(SUM(rewritten_query IS NOT NULL), 0) FROM query_log WHERE {where}",
                args,
            ).fetchone()
            p50 = self._percentile(where, args, searches, 0.50)
            p95 = self._percentile(where, args, searches, 0.95)
        return Summary(
            searches=searches, unique_queries=unique, zero_result_searches=zero, keyword_only_searches=keyword,
            latency_p50_ms=p50, latency_p95_ms=p95, rescued_searches=rescued,
        )

    def _percentile(self, where: str, args: tuple[str, str], count: int, q: float) -> float | None:
        if count == 0:
            return None
        row = self._db.execute(
            f"SELECT latency_ms FROM query_log WHERE {where} ORDER BY latency_ms LIMIT 1 OFFSET ?",
            (*args, min(count - 1, int(q * count))),
        ).fetchone()
        return float(row[0])

    def top_queries(self, account_id: str, since: datetime, limit: int) -> list[QueryCount]:
        return self._grouped(account_id, since, limit, zero_only=False)

    def zero_result_queries(self, account_id: str, since: datetime, limit: int) -> list[QueryCount]:
        return self._grouped(account_id, since, limit, zero_only=True)

    def _grouped(self, account_id: str, since: datetime, limit: int, *, zero_only: bool) -> list[QueryCount]:
        having = "HAVING SUM(total_matches = 0) > 0" if zero_only else ""
        order = "SUM(total_matches = 0) DESC," if zero_only else ""
        with self._lock:
            rows = self._db.execute(
                "SELECT user_query, COUNT(*), SUM(total_matches = 0), AVG(total_matches), MAX(timestamp) "
                "FROM query_log WHERE account_id = ? AND timestamp >= ? AND page = 1 "
                f"GROUP BY user_query {having} ORDER BY {order} COUNT(*) DESC, user_query LIMIT ?",
                (account_id, _iso(since), limit),
            ).fetchall()
        return [
            QueryCount(
                query=row[0], searches=row[1], zero_result_searches=row[2], average_results=round(row[3], 2),
                last_searched=datetime.fromisoformat(row[4]),
            )
            for row in rows
        ]

    def purge(self, before: datetime) -> int:
        with self._lock:
            return self._db.execute("DELETE FROM query_log WHERE timestamp < ?", (_iso(before),)).rowcount


def _iso(moment: datetime) -> str:
    """UTC with fixed width, so text comparison orders like time."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")
