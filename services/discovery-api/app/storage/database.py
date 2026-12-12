"""What a store needs from a database. The stores' SQL is written once, for both SQLite and Postgres, with ``?``
placeholders; what cannot be portable is behind this interface.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from contextlib import AbstractContextManager
from typing import Any, NamedTuple, Protocol


class StorageUnavailable(RuntimeError):
    """The database could not be opened. The message never holds the connection string."""


class Result(NamedTuple):
    rows: list[tuple[Any, ...]]
    rowcount: int  # rows changed by an INSERT, UPDATE or DELETE

    @property
    def first(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None


class Session(Protocol):
    """One connection, for statements that belong together."""

    def execute(self, sql: str, params: Sequence[object] = ()) -> Result: ...

    def now(self) -> float:
        """Epoch seconds on the clock every process using this database shares."""
        ...


class Database(Protocol):
    IntegrityError: type[Exception]
    row_order: str  # a column that grows with each insert: breaks ties between equal timestamps
    for_update: str  # appended to a SELECT to lock its rows until the transaction ends

    def execute(self, sql: str, params: Sequence[object] = ()) -> Result:
        """One statement, committed at once."""
        ...

    def session(self) -> AbstractContextManager[Session]:
        """Several statements on one connection, each committed at once."""
        ...

    def transaction(self, lock: str | None = None) -> AbstractContextManager[Session]:
        """All or nothing. Transactions with the same ``lock`` name run one at a time, across processes, so a check
        and the write after it are atomic. Do not call the database itself inside the block, only the session."""
        ...

    def snapshot(self) -> AbstractContextManager[Session]:
        """Reads that all see the same moment."""
        ...

    def now(self) -> float: ...

    def account_tables(self, session: Session) -> list[str]:
        """Every table with an ``account_id`` column, so a table added later is covered without changing code."""
        ...

    def guard_tables(self, tables: Iterable[str]) -> None:
        """Make inserts into ``tables`` for an account that does not exist do nothing, silently."""
        ...

    def close(self) -> None: ...


class SqlStore:
    """Base of the stores. ``owns_db``: closing the store closes its database (not so for a shared pool)."""

    def __init__(self, db: Database, *, owns_db: bool = False) -> None:
        self._db = db
        self._owns_db = owns_db

    def close(self) -> None:
        if self._owns_db:
            self._db.close()
