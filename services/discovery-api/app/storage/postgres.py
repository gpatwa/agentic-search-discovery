"""Postgres behind the ``Database`` interface, with ``psycopg`` 3 and its connection pool. For several API hosts.

The tables live in their own schema, so account deletion (which purges every table with an ``account_id`` column) can
never touch another application's tables. Connection settings are per session: a PgBouncer in front must use session
pooling. Nothing here logs or raises the connection string, which may hold a password.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg_pool import ConnectionPool, PoolTimeout

from app.storage.database import Result, Session, StorageUnavailable

logger = logging.getLogger(__name__)

DEFAULT_SCHEMA = "discovery"
MIGRATIONS = Path(__file__).parent / "migrations"
_SCHEMA_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
# A host that loses its network must not hold a row lock for long, nor block the others forever.
_SESSION_SETTINGS = {
    "lock_timeout": "10s",
    "idle_in_transaction_session_timeout": "60s",
    "default_transaction_isolation": "read committed",
}
_CONNECTION_DEFAULTS = {
    "connect_timeout": "10",
    "application_name": "discovery-api",
    "keepalives_idle": "30",
    "keepalives_interval": "10",
    "keepalives_count": "3",
}


@lru_cache(maxsize=512)
def _translate(sql: str) -> str:
    """``?`` placeholders to psycopg's ``%s``. The stores' SQL holds no ``?`` in literals."""
    return sql.replace("%", "%%").replace("?", "%s")


def _parameter(value: object) -> object:
    # Postgres text cannot hold NUL. SQLite can, and a search query may contain one.
    return value.replace("\x00", "�") if isinstance(value, str) else value


class _PostgresSession:
    def __init__(self, connection: psycopg.Connection) -> None:
        self._connection = connection

    def execute(self, sql: str, params: Sequence[object] = ()) -> Result:
        cursor = self._connection.execute(_translate(sql), [_parameter(p) for p in params])
        return Result(cursor.fetchall() if cursor.description else [], cursor.rowcount)

    def now(self) -> float:
        row = self.execute("SELECT CAST(EXTRACT(EPOCH FROM clock_timestamp()) AS DOUBLE PRECISION)").first
        assert row is not None
        return float(row[0])


class PostgresDatabase:
    IntegrityError: type[Exception] = psycopg.IntegrityError
    row_order = "seq"
    for_update = " FOR UPDATE"

    def __init__(
        self, url: str, *, schema: str = DEFAULT_SCHEMA, pool_size: int = 10, connect_seconds: float = 30.0
    ) -> None:
        if not _SCHEMA_NAME.match(schema):
            raise ValueError("the Postgres schema name must be lower-case letters, digits and underscores")
        self._schema = schema
        try:
            options = {**_CONNECTION_DEFAULTS, **conninfo_to_dict(url)}
        except psycopg.Error:  # its message can quote the URL, password included
            raise StorageUnavailable("DISCOVERY_DATABASE_URL is not a valid Postgres URL") from None
        self._pool = ConnectionPool(
            make_conninfo(**options), min_size=1, max_size=pool_size, timeout=10.0, open=False, name="discovery",
            kwargs={"autocommit": True}, configure=self._configure, check=ConnectionPool.check_connection,
        )
        try:
            self._pool.open(wait=True, timeout=connect_seconds)
        except PoolTimeout:
            self._pool.close()
            raise StorageUnavailable("could not connect to the Postgres database in DISCOVERY_DATABASE_URL") from None

    def _configure(self, connection: psycopg.Connection) -> None:
        for name, value in {"search_path": self._schema, **_SESSION_SETTINGS}.items():
            connection.execute("SELECT set_config(%s, %s, false)", (name, value))

    def close(self) -> None:
        self._pool.close()

    def execute(self, sql: str, params: Sequence[object] = ()) -> Result:
        with self.session() as session:
            return session.execute(sql, params)

    @contextmanager
    def session(self) -> Iterator[Session]:
        with self._pool.connection() as connection:
            yield _PostgresSession(connection)

    @contextmanager
    def transaction(self, lock: str | None = None, *, lock_timeout: str | None = None) -> Iterator[Session]:
        """``lock_timeout`` (a Postgres interval, e.g. ``'15min'``) replaces the session's 10 seconds for this
        transaction, for a lock held by work that takes longer, such as the start-up copy from SQLite."""
        with self._pool.connection() as connection, connection.transaction():
            if lock_timeout is not None:
                connection.execute("SELECT set_config('lock_timeout', %s, true)", (lock_timeout,))
            if lock is not None:
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{self._schema}:{lock}",)
                )
            yield _PostgresSession(connection)

    @contextmanager
    def snapshot(self) -> Iterator[Session]:
        with self._pool.connection() as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            yield _PostgresSession(connection)

    def now(self) -> float:
        with self.session() as session:
            return session.now()

    def migrate(self) -> list[str]:
        """Apply the missing migrations, in order, in one transaction. Returns their names. Safe to run from several
        hosts at once, and runs no DDL when there is nothing to apply."""
        files = sorted(MIGRATIONS.glob("[0-9]*.sql"))
        with self._pool.connection() as connection, connection.transaction():
            connection.execute("SET LOCAL lock_timeout = '60s'")
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{self._schema}:migrate",))
            exists = connection.execute("SELECT to_regclass(%s)", (f"{self._schema}.discovery_migrations",)).fetchone()
            if exists is None or exists[0] is None:
                if connection.execute("SELECT to_regnamespace(%s)", (self._schema,)).fetchone() == (None,):
                    connection.execute(f'CREATE SCHEMA "{self._schema}"')
                connection.execute(
                    "CREATE TABLE discovery_migrations (name TEXT PRIMARY KEY, "
                    "applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
                )
            done = {row[0] for row in connection.execute("SELECT name FROM discovery_migrations")}
            applied = []
            for file in files:
                if file.stem in done:
                    continue
                connection.execute(file.read_bytes())
                connection.execute("INSERT INTO discovery_migrations (name) VALUES (%s)", (file.stem,))
                applied.append(file.stem)
        if applied:
            logger.info("applied Postgres migrations: %s", ", ".join(applied))
        return applied

    def account_tables(self, session: Session) -> list[str]:
        rows = session.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = ? AND c.relkind IN ('r', 'p') "
            "AND NOT c.relispartition AND a.attname = 'account_id' AND NOT a.attisdropped",
            (self._schema,),
        ).rows
        return sorted(row[0] for row in rows)

    def guard_tables(self, tables: Iterable[str]) -> None:
        with self.transaction(lock="migrate") as session:
            guarded = {
                row[0] for row in session.execute(
                    "SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = ? AND t.tgname = 'needs_account'",
                    (self._schema,),
                ).rows
            }
            for name in tables:
                if name not in guarded:
                    session.execute(
                        f'CREATE TRIGGER needs_account BEFORE INSERT ON "{name}" '
                        "FOR EACH ROW EXECUTE FUNCTION drop_insert_without_account()"
                    )
