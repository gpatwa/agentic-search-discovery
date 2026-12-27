"""Shared fixtures. ``backend`` is the durable stores on SQLite, and again on Postgres.

Postgres runs need ``DISCOVERY_TEST_POSTGRES_URL`` (a database the tests may create schemas in) and are skipped without
it. Each test gets its own schema, dropped afterwards.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from app.routes.rebuild_runner import RebuildRunner
from app.security import rate_limit
from app.storage.stores import PostgresStorage, SqliteStorage

POSTGRES_URL = os.environ.get("DISCOVERY_TEST_POSTGRES_URL")
needs_postgres = pytest.mark.skipif(not POSTGRES_URL, reason="set DISCOVERY_TEST_POSTGRES_URL to run on Postgres")


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    """Default limits and empty counters for every test, so rate limits never leak between tests."""
    rate_limit.configure(signup="5/hour", key_create="20/hour", storage_uri="memory://")
    yield
    rate_limit.configure(signup="5/hour", key_create="20/hour", storage_uri="memory://")


@pytest.fixture(autouse=True)
def _no_heartbeats_left_behind(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Stop the heartbeat thread of every rebuild runner a test makes. Left running, it would write to that test's
    closed database during a later test, and log its warning there."""
    made: list[RebuildRunner] = []
    create = RebuildRunner.__init__

    def recorded(self: RebuildRunner, *args: Any, **kwargs: Any) -> None:
        create(self, *args, **kwargs)
        made.append(self)

    monkeypatch.setattr(RebuildRunner, "__init__", recorded)
    yield
    for runner in made:
        runner._stop_beating.set()
    for runner in made:
        runner._beater.join(timeout=5)


class Backend:
    """One empty database. The store methods share one ``Storage``; ``another()`` opens a second, like another host."""

    def __init__(self, name: str, opener: Callable[[], SqliteStorage | PostgresStorage], env: dict[str, str]) -> None:
        self.name = name
        self.env = env
        self._opener = opener
        self._opened: list[SqliteStorage | PostgresStorage] = []
        self.storage = self.another()
        self.accounts = self.storage.accounts
        self.rebuilds = self.storage.rebuilds
        self.syncs = self.storage.syncs
        self.usage = self.storage.usage
        self.merchandising = self.storage.merchandising
        self.query_log = self.storage.query_log

    def another(self) -> SqliteStorage | PostgresStorage:
        storage = self._opener()
        self._opened.append(storage)
        return storage

    def setenv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Point the app and the operator commands at this database."""
        monkeypatch.delenv("DISCOVERY_ACCOUNTS_DB", raising=False)
        monkeypatch.delenv("DISCOVERY_DATABASE_URL", raising=False)
        for name, value in self.env.items():
            monkeypatch.setenv(name, value)

    def database(self):  # type: ignore[no-untyped-def]
        """The ``Database``, for looking at rows directly."""
        return self.storage.db if isinstance(self.storage, PostgresStorage) else self.storage.accounts()._db

    def query(self, sql: str, params: tuple[object, ...] = ()) -> list[tuple]:
        return self.database().execute(sql, params).rows

    def counts(self, account_id: str) -> dict[str, int]:
        """Rows of the account in every table that has an ``account_id`` column."""
        db = self.database()
        with db.session() as session:
            return {
                table: session.execute(f'SELECT COUNT(*) FROM "{table}" WHERE account_id = ?', (account_id,)).rows[0][0]
                for table in db.account_tables(session)
            }

    def close(self) -> None:
        while self._opened:
            self._opened.pop().close()


def _postgres() -> Iterator[Backend]:
    import psycopg  # noqa: PLC0415

    assert POSTGRES_URL is not None
    schema = f"test_{secrets.token_hex(6)}"
    backend = Backend(
        "postgres", lambda: PostgresStorage(POSTGRES_URL, schema=schema, pool_size=4),
        {"DISCOVERY_DATABASE_URL": POSTGRES_URL, "DISCOVERY_DATABASE_SCHEMA": schema},
    )
    try:
        yield backend
    finally:
        backend.close()
        with psycopg.connect(POSTGRES_URL, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=needs_postgres)])
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Backend]:
    if request.param == "postgres":
        yield from _postgres()
        return
    path = tmp_path / "accounts.db"
    sqlite = Backend("sqlite", lambda: SqliteStorage(path), {"DISCOVERY_ACCOUNTS_DB": str(path)})
    yield sqlite
    sqlite.close()


@pytest.fixture
def postgres() -> Iterator[Backend]:
    """Postgres only. Mark the test with ``needs_postgres``."""
    yield from _postgres()
