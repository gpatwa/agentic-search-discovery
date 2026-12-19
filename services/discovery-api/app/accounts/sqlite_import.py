"""Start-up copy: an install moving from SQLite to Postgres keeps its data without an operator step.

When the API starts on Postgres (``DISCOVERY_DATABASE_URL``) with ``DISCOVERY_ACCOUNTS_DB`` still naming the old SQLite
file, it copies that file into the Postgres schema once, after the migrations and before it serves. The copy is the one
``app.accounts.copy_to_postgres`` makes (same checks, one transaction, never merges). Design:
docs/POSTGRES_STORE_DESIGN.md#moving-from-sqlite-at-start-up.

- **Once.** A committed copy leaves a marker row in the migrations table, in the same transaction as the data; with the
  marker, later starts never copy again, even if the tables are emptied later.
- **Only into an empty schema.** A schema that already holds rows is left alone, with a warning that names the tables.
- **One host copies.** The copy holds the command's advisory lock; another host starting at the same moment waits for
  it (up to ``LOCK_WAIT``), then sees the marker and serves. Nobody sees a half-copied schema: it commits all at once.
- **Control and all roles only.** A data-plane process never copies.
- **A failure stops start-up.** The copy rolls back and ``SqliteCopyFailed`` is raised, so the API does not serve an
  empty Postgres as if it were the account data. The message names the file and the cause, never the URL.
- **The SQLite file** is opened read-only and never changed or removed; the log says when it can be removed.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from app.accounts import copy_to_postgres as copier
from app.config import DiscoverySettings

logger = logging.getLogger(__name__)

LOCK_WAIT = "15min"  # how long another starting host waits for a copy in progress

DATA_ROLE = "data role"
NOT_CONFIGURED = "not configured"
ALREADY_COPIED = "already copied"
NO_FILE = "no file"
EMPTY_FILE = "empty file"
NOT_EMPTY = "postgres not empty"
COPIED = "copied"


class SqliteCopyFailed(RuntimeError):
    """The start-up copy failed and was rolled back. The message never holds the connection string."""


def _first_line(exc: BaseException) -> str:
    lines = str(exc).strip().splitlines()
    return f"{type(exc).__name__}: {lines[0] if lines else ''}"


def _failed(path: Path, why: str) -> SqliteCopyFailed:
    return SqliteCopyFailed(
        f"copying the SQLite file {path} into Postgres failed, nothing was written ({why}). The API does not start, so "
        "it does not serve an empty database in place of the accounts. Fix the cause and start again; or, to start "
        "with an empty Postgres instead, unset DISCOVERY_ACCOUNTS_DB. "
        "Check first with: python -m app.accounts.copy_to_postgres --sqlite PATH --dry-run"
    )


def copy_once(storage: object, settings: DiscoverySettings) -> str:
    """Copy the SQLite file into an empty Postgres schema if that has not happened yet. Returns what it did (one of
    the constants above); raises ``SqliteCopyFailed`` when a copy was due and did not commit."""
    from app.storage.stores import PostgresStorage  # noqa: PLC0415

    if settings.role == "data":
        return DATA_ROLE
    if not (settings.database_url and settings.accounts_db_path) or not isinstance(storage, PostgresStorage):
        return NOT_CONFIGURED
    path = Path(settings.accounts_db_path)
    schema = settings.database_schema
    db = storage.db

    with db.session() as session:
        copied_at = copier._copied_at(session)
    if copied_at is not None:
        logger.info(
            "the SQLite file %s was copied into Postgres schema %s at %s; it is no longer read and can be removed, "
            "with DISCOVERY_ACCOUNTS_DB unset", path, schema, copied_at,
        )
        return ALREADY_COPIED
    if not path.is_file():
        logger.info("no SQLite file at %s, so nothing to copy into Postgres", path)
        return NO_FILE

    try:
        source = copier._open_sqlite(path)
    except sqlite3.Error as exc:
        raise _failed(path, f"cannot open it: {_first_line(exc)}") from None
    try:
        try:
            rows = sum(
                source.execute(f"SELECT COUNT(*) FROM {copier._quote(name)}").fetchone()[0]
                for name in copier._sqlite_tables(source)
            )
        except sqlite3.Error as exc:
            raise _failed(path, f"cannot read it as SQLite: {_first_line(exc)}") from None
        if not rows:
            logger.info("the SQLite file %s holds no rows, so nothing to copy into Postgres", path)
            return EMPTY_FILE
        try:
            with db.transaction(lock=copier.LOCK, lock_timeout=LOCK_WAIT) as session:
                if copier._copied_at(session) is not None:  # another host copied while this one waited
                    logger.info("another process copied the SQLite file %s into Postgres schema %s", path, schema)
                    return ALREADY_COPIED
                filled = copier._filled(session, copier._pg_tables(session, schema))
                if filled:
                    logger.warning(
                        "Postgres schema %s already holds data (%s), so the SQLite file %s was not copied: a copy "
                        "never merges. To copy it, empty the schema and start again", schema, ", ".join(filled), path,
                    )
                    return NOT_EMPTY
                plan = copier._analyse(session, schema, source)
                counts = copier._copy(session, schema, source, plan)
                copier._record(session)
        except copier._Refusal as refusal:
            raise _failed(path, f"refused: {refusal}") from None
        except Exception as exc:  # noqa: BLE001 - rolled back; say why without data or the URL
            raise _failed(path, _first_line(exc)) from None
    finally:
        source.close()

    logger.info(
        "copied the SQLite file %s into Postgres schema %s: %d rows in %d tables (%s). The file was not changed; once "
        "you have checked the data, remove it and unset DISCOVERY_ACCOUNTS_DB",
        path, schema, sum(counts.values()), sum(1 for table in plan.tables if table.columns),
        ", ".join(f"{name} {count}" for name, count in counts.items() if count),
    )
    return COPIED
