"""SQLite behind the ``Database`` interface: one connection guarded by a lock. Instances on the same file (other
processes, or other stores in this one) coordinate through SQLite's own write lock, so this holds on one host only."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from app.storage.database import Result, Session


class _SqliteSession:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def execute(self, sql: str, params: Sequence[object] = ()) -> Result:
        cursor = self._connection.execute(sql, tuple(params))
        rows = cursor.fetchall()
        return Result(rows, cursor.rowcount)

    def now(self) -> float:
        return time.time()


class SqliteDatabase:
    IntegrityError: type[Exception] = sqlite3.IntegrityError
    row_order = "rowid"
    for_update = ""  # a write transaction already holds the whole file

    def __init__(self, path: str | Path) -> None:
        self._connection = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=10.0)
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._session = _SqliteSession(self._connection)
        self._lock = threading.Lock()

    def close(self) -> None:
        self._connection.close()

    def script(self, sql: str) -> None:
        with self._lock:
            self._connection.executescript(sql)

    def columns(self, table: str) -> set[str]:
        return {row[1] for row in self.execute(f'PRAGMA table_info("{table}")').rows}

    def execute(self, sql: str, params: Sequence[object] = ()) -> Result:
        with self._lock:
            return self._session.execute(sql, params)

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self._lock:
            yield self._session

    @contextmanager
    def _begin(self, statement: str) -> Iterator[Session]:
        with self._lock:
            self._connection.execute(statement)
            try:
                yield self._session
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
            self._connection.execute("COMMIT")

    def transaction(self, lock: str | None = None):  # type: ignore[no-untyped-def]
        # IMMEDIATE takes the file's write lock up front, so every transaction is exclusive whatever ``lock`` names.
        return self._begin("BEGIN IMMEDIATE")

    def snapshot(self):  # type: ignore[no-untyped-def]
        return self._begin("BEGIN")

    def now(self) -> float:
        return self._session.now()

    def account_tables(self, session: Session) -> list[str]:
        names = [
            row[0] for row in session.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).rows
        ]
        return sorted(
            name for name in names
            if any(column[1] == "account_id" for column in session.execute(f'PRAGMA table_info("{name}")').rows)
        )

    def guard_tables(self, tables: Iterable[str]) -> None:
        for name in tables:
            self.execute(
                f'CREATE TRIGGER IF NOT EXISTS "{name}_needs_account" BEFORE INSERT ON "{name}" '
                "WHEN NOT EXISTS (SELECT 1 FROM accounts WHERE account_id = NEW.account_id) "
                "BEGIN SELECT RAISE(IGNORE); END"
            )
