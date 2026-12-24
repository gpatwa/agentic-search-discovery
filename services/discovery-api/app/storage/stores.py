"""Opens every durable store on the configured database: Postgres when ``DISCOVERY_DATABASE_URL`` is set, else the
SQLite file in ``DISCOVERY_ACCOUNTS_DB``, else nothing (the catalogue API is off)."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Protocol

from app.accounts.deletion import guard_account_tables, purge_rows
from app.accounts.rebuilds import RebuildStore, SqliteRebuildStore, SqlRebuildStore
from app.accounts.store import AccountStore, SqlAccountStore, SqliteAccountStore
from app.accounts.syncs import SqliteSyncStore, SqlSyncStore, SyncStore
from app.accounts.usage import SqliteUsageStore, SqlUsageStore, UsageStore, utc_now
from app.analytics.query_log import DEFAULT_RETENTION_DAYS, QueryLog, SqliteQueryLog, SqlQueryLog
from app.config import DiscoverySettings
from app.jobs.runs import JobRunStore, SqliteJobRunStore, SqlJobRunStore
from app.merchandising.store import MerchandisingStore, SqliteMerchandisingStore, SqlMerchandisingStore
from app.storage.database import SqlStore
from app.storage.sqlite import SqliteDatabase


class Storage(Protocol):
    def accounts(self) -> AccountStore: ...

    def rebuilds(self, *, clock: Callable[[], float] | None = None) -> RebuildStore:
        """``clock`` is for tests; by default the database's own clock, which every host shares."""
        ...

    def syncs(self, *, clock: Callable[[], float] | None = None) -> SyncStore:
        """Full catalogue syncs. ``clock`` is for tests, as for ``rebuilds``."""
        ...

    def usage(self, *, clock: Callable[[], datetime] = utc_now) -> UsageStore: ...

    def merchandising(self) -> MerchandisingStore: ...

    def query_log(self, *, retention_days: int = DEFAULT_RETENTION_DAYS) -> QueryLog: ...

    def job_runs(self, *, clock: Callable[[], float] | None = None) -> JobRunStore:
        """The scheduled jobs' runs and leases (``app/jobs``). ``clock`` is for tests, as for ``rebuilds``."""
        ...

    def guard(self) -> list[str]:
        """Drop inserts for accounts that no longer exist (``accounts.deletion``). Call once every store is open."""
        ...

    def purge_account(self, account_id: str) -> dict[str, int]: ...

    def close(self) -> None: ...


class SqliteStorage:
    """Each store has its own connection to the file."""

    def __init__(self, path: str | Path) -> None:
        self._path = path
        self._open: list[SqlStore] = []

    def _track(self, store):  # type: ignore[no-untyped-def]
        self._open.append(store)
        return store

    def accounts(self) -> SqliteAccountStore:
        return self._track(SqliteAccountStore(self._path))

    def rebuilds(self, *, clock: Callable[[], float] | None = None) -> SqliteRebuildStore:
        return self._track(SqliteRebuildStore(self._path, clock=clock or time.time))

    def syncs(self, *, clock: Callable[[], float] | None = None) -> SqliteSyncStore:
        return self._track(SqliteSyncStore(self._path, clock=clock or time.time))

    def usage(self, *, clock: Callable[[], datetime] = utc_now) -> SqliteUsageStore:
        return self._track(SqliteUsageStore(self._path, clock))

    def merchandising(self) -> SqliteMerchandisingStore:
        return self._track(SqliteMerchandisingStore(self._path))

    def query_log(self, *, retention_days: int = DEFAULT_RETENTION_DAYS) -> SqliteQueryLog:
        return self._track(SqliteQueryLog(self._path, retention_days=retention_days))

    def job_runs(self, *, clock: Callable[[], float] | None = None) -> SqliteJobRunStore:
        return self._track(SqliteJobRunStore(self._path, clock=clock or time.time))

    def guard(self) -> list[str]:
        db = SqliteDatabase(self._path)
        try:
            return guard_account_tables(db)
        finally:
            db.close()

    def purge_account(self, account_id: str) -> dict[str, int]:
        db = SqliteDatabase(self._path)
        try:
            return purge_rows(db, account_id)
        finally:
            db.close()

    def close(self) -> None:
        while self._open:
            self._open.pop().close()


class PostgresStorage:
    """Every store shares one connection pool. Opening it applies missing migrations."""

    def __init__(self, url: str, *, schema: str, pool_size: int = 10) -> None:
        from app.storage.postgres import PostgresDatabase  # noqa: PLC0415 - SQLite installs do not load the driver

        self.db = PostgresDatabase(url, schema=schema, pool_size=pool_size)
        try:
            self.applied = self.db.migrate()
        except BaseException:
            self.db.close()
            raise

    def accounts(self) -> SqlAccountStore:
        return SqlAccountStore(self.db)

    def rebuilds(self, *, clock: Callable[[], float] | None = None) -> SqlRebuildStore:
        return SqlRebuildStore(self.db, clock=clock)

    def syncs(self, *, clock: Callable[[], float] | None = None) -> SqlSyncStore:
        return SqlSyncStore(self.db, clock=clock)

    def usage(self, *, clock: Callable[[], datetime] = utc_now) -> SqlUsageStore:
        return SqlUsageStore(self.db, clock)

    def merchandising(self) -> SqlMerchandisingStore:
        return SqlMerchandisingStore(self.db)

    def query_log(self, *, retention_days: int = DEFAULT_RETENTION_DAYS) -> SqlQueryLog:
        return SqlQueryLog(self.db, retention_days=retention_days)

    def job_runs(self, *, clock: Callable[[], float] | None = None) -> SqlJobRunStore:
        return SqlJobRunStore(self.db, clock=clock)

    def guard(self) -> list[str]:
        return guard_account_tables(self.db)

    def purge_account(self, account_id: str) -> dict[str, int]:
        return purge_rows(self.db, account_id)

    def close(self) -> None:
        self.db.close()


def open_postgres(settings: DiscoverySettings) -> PostgresStorage:
    """Open, migrate and guard, so after ``app.storage.migrate`` the API has no DDL left to run."""
    storage = PostgresStorage(
        settings.database_url or "", schema=settings.database_schema, pool_size=settings.database_pool_size
    )
    try:
        storage.guard()
    except BaseException:
        storage.close()
        raise
    return storage


def open_storage(settings: DiscoverySettings) -> Storage | None:
    if settings.database_url:
        return open_postgres(settings)
    return SqliteStorage(settings.accounts_db_path) if settings.accounts_db_path else None
