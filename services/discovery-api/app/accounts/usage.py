"""Per-account usage counters: searches and accepted events per calendar month (UTC).

One row per account and month in ``usage_counters``, in the accounts database but separate from the query log (which
is purged after its retention period). A search is counted, against an optional cap, in one atomic UPSERT, so
concurrent requests cannot pass the cap together. Counters of a deleted account are removed with it (the table has an
``account_id`` column, which account deletion purges).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from app.storage import Database, SqliteDatabase, SqlStore

# SQLite's schema. Postgres has its own in app/storage/migrations; change both together.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_counters (
    account_id TEXT NOT NULL,
    month TEXT NOT NULL,
    searches INTEGER NOT NULL DEFAULT 0,
    events INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, month)
);
"""


@dataclass(frozen=True)
class UsageSnapshot:
    month: str  # "YYYY-MM", UTC
    searches: int
    events: int
    resets_at: datetime  # the first instant of the next month, UTC


class UsageStore(Protocol):
    def record_search(self, account_id: str, limit: int = 0) -> bool: ...

    def record_events(self, account_id: str, count: int) -> None: ...

    def get(self, account_id: str) -> UsageSnapshot: ...


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _month(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m")


def _next_month(moment: datetime) -> datetime:
    utc = moment.astimezone(timezone.utc)
    year, month = (utc.year + 1, 1) if utc.month == 12 else (utc.year, utc.month + 1)
    return datetime(year, month, 1, tzinfo=timezone.utc)


class SqlUsageStore(SqlStore):
    """The store's queries, for any ``Database``."""

    def __init__(self, db: Database, clock: Callable[[], datetime] = utc_now, *, owns_db: bool = False) -> None:
        super().__init__(db, owns_db=owns_db)
        self._clock = clock

    def record_search(self, account_id: str, limit: int = 0) -> bool:
        """Count one search. False, with nothing counted, when ``limit`` (0 = none) searches are already counted."""
        return self._db.execute(
            "INSERT INTO usage_counters (account_id, month, searches, events) VALUES (?, ?, 1, 0) "
            "ON CONFLICT(account_id, month) DO UPDATE SET searches = usage_counters.searches + 1 "
            "WHERE ? = 0 OR usage_counters.searches < ?",
            (account_id, _month(self._clock()), limit, limit),
        ).rowcount > 0

    def record_events(self, account_id: str, count: int) -> None:
        if count <= 0:
            return
        self._db.execute(
            "INSERT INTO usage_counters (account_id, month, searches, events) VALUES (?, ?, 0, ?) "
            "ON CONFLICT(account_id, month) DO UPDATE SET events = usage_counters.events + excluded.events",
            (account_id, _month(self._clock()), count),
        )

    def get(self, account_id: str) -> UsageSnapshot:
        now = self._clock()
        month = _month(now)
        row = self._db.execute(
            "SELECT searches, events FROM usage_counters WHERE account_id = ? AND month = ?", (account_id, month)
        ).first
        searches, events = row if row else (0, 0)
        return UsageSnapshot(month=month, searches=searches, events=events, resets_at=_next_month(now))


class SqliteUsageStore(SqlUsageStore):
    def __init__(self, path: str | Path, clock: Callable[[], datetime] = utc_now) -> None:
        db = SqliteDatabase(path)
        db.script(_SCHEMA)
        super().__init__(db, clock, owns_db=True)
