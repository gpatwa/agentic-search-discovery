"""Operator command: copy a SQLite accounts file into an empty Postgres schema, once, when moving to Postgres.

    python -m app.accounts.copy_to_postgres --sqlite PATH [--postgres-url URL] [--schema NAME] [--dry-run]

The URL is ``--postgres-url``, else DISCOVERY_DATABASE_URL; the schema is ``--schema``, else DISCOVERY_DATABASE_SCHEMA
(default ``discovery``). The URL is never printed. The SQLite file is opened read-only.

Tables are discovered, not listed: every SQLite table must exist in the Postgres schema (else exit 2), and a SQLite
column the Postgres table lacks is a mismatch (exit 2). Postgres-only columns (the ``seq`` identity) are left to
Postgres; rows are read ``ORDER BY rowid`` so ``seq`` follows the original order. Values, timestamps and key hashes
included, are copied as they are, except that NUL becomes U+FFFD, as the store does on every write.

The copy refuses to run (exit 2) when any target table already has rows: it never merges. It runs in one transaction:
any error, or any table whose row count differs afterwards (the ``needs_account`` guard silently drops rows whose
account does not exist), rolls back everything and exits 1. Last, every identity sequence is moved past the copied
rows, so the next insert does not collide. (A sequence move is not undone by a rollback in Postgres, but it happens
only after every check has passed and does no harm to an empty table.)

``--dry-run`` writes nothing and does not migrate. It prints the SQLite counts. If the Postgres schema already holds the
tables, it also runs the checks above (tables, columns, empty target); if not, it says the schema would be created.

Exit 0 on success, 1 on failure (rolled back), 2 for a refusal: no URL, no SQLite file, a table or column the target
lacks, or a target that is not empty.

The API now does the same copy by itself when it starts on an empty Postgres with ``DISCOVERY_ACCOUNTS_DB`` still set
(``app.accounts.sqlite_import``), so this command is no longer needed for a move. It stays for ``--dry-run`` and for a
copy by hand. Both record the copy in the migrations table and take the same lock, so neither runs after the other.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from app.storage.database import Session, StorageUnavailable

BATCH_SIZE = 1000
POOL_SIZE = 2
MIGRATIONS_TABLE = "discovery_migrations"
COPIED_MARKER = "copied_from_sqlite"  # a row in MIGRATIONS_TABLE once a copy has committed
LOCK = "copy_to_postgres"  # the command and the start-up copy (app.accounts.sqlite_import) take the same lock


class _Refusal(Exception):
    """Nothing was written, and running again will not help until the operator changes something."""


@dataclass
class _Table:
    name: str
    columns: list[str] = field(default_factory=list)  # the SQLite columns that Postgres has, in SQLite's order
    sqlite_rows: int = 0


@dataclass
class _Plan:
    tables: list[_Table]  # in foreign-key order
    identities: list[tuple[str, str]]  # (table, column)


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _parameter(value: object) -> object:
    from app.storage.postgres import _parameter as parameter  # noqa: PLC0415 - SQLite installs do not load the driver

    return parameter(value)


def _order(tables: Sequence[str], references: Sequence[tuple[str, str]]) -> list[str]:
    """Tables with the ones they reference first; ties alphabetical. ``references`` holds (table, referenced table)."""
    depends = {name: {other for table, other in references if table == name and other != name} for name in tables}
    ordered: list[str] = []
    remaining = set(tables)
    while remaining:
        ready = sorted(name for name in remaining if not (depends[name] & remaining))
        if not ready:  # a cycle: Postgres would have refused to insert in any order, so just be deterministic
            ready = sorted(remaining)
        ordered.append(ready[0])
        remaining.discard(ready[0])
    return ordered


# SQLite ---------------------------------------------------------------------------------------------------------


def _open_sqlite(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def _sqlite_tables(source: sqlite3.Connection) -> dict[str, list[str]]:
    names = [
        row[0] for row in source.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    return {name: [row[1] for row in source.execute(f"PRAGMA table_info({_quote(name)})")] for name in names}


# Postgres -------------------------------------------------------------------------------------------------------


def _pg_tables(session: Session, schema: str) -> list[str]:
    return [
        row[0] for row in session.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = ? AND table_type = 'BASE TABLE' "
            "AND table_name <> ? ORDER BY table_name",
            (schema, MIGRATIONS_TABLE),
        ).rows
    ]


def _filled(session: Session, tables: Sequence[str]) -> list[str]:
    """``table (N rows)`` for every table in ``tables`` that holds rows."""
    filled = []
    for table in tables:
        ((count,),) = session.execute(f"SELECT COUNT(*) FROM {_quote(table)}").rows
        if count:
            filled.append(f"{table} ({count} rows)")
    return filled


def _copied_at(session: Session) -> object | None:
    """When a copy from SQLite was committed into this schema, or None. The marker is a row in the migrations table,
    which ``migrate`` reads only for names of migration files, so it needs no table of its own."""
    row = session.execute(f"SELECT applied_at FROM {MIGRATIONS_TABLE} WHERE name = ?", (COPIED_MARKER,)).first
    return row[0] if row else None


def _record(session: Session) -> None:
    session.execute(f"INSERT INTO {MIGRATIONS_TABLE} (name) VALUES (?)", (COPIED_MARKER,))


def _analyse(session: Session, schema: str, source: sqlite3.Connection) -> _Plan:
    """Match the SQLite tables to the Postgres ones and refuse when the target cannot take the copy."""
    sqlite_tables = _sqlite_tables(source)
    pg_columns: dict[str, dict[str, bool]] = {}  # table -> column -> is identity
    for table, column, identity in session.execute(
        "SELECT c.table_name, c.column_name, c.is_identity FROM information_schema.columns c "
        "JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name "
        "WHERE c.table_schema = ? AND t.table_type = 'BASE TABLE' AND c.table_name <> ? "
        "ORDER BY c.table_name, c.ordinal_position",
        (schema, MIGRATIONS_TABLE),
    ).rows:
        pg_columns.setdefault(table, {})[column] = identity == "YES"

    missing = sorted(set(sqlite_tables) - set(pg_columns))
    if missing:
        raise _Refusal(f"the SQLite file has tables the Postgres schema lacks: {', '.join(missing)}")
    unknown = [
        f"{table}.{column}" for table, columns in sorted(sqlite_tables.items()) for column in columns
        if column not in pg_columns[table]
    ]
    if unknown:
        raise _Refusal(f"the SQLite file has columns the Postgres schema lacks: {', '.join(unknown)}")

    filled = _filled(session, sorted(pg_columns))
    if filled:
        raise _Refusal(f"the Postgres schema is not empty, and this command never merges: {', '.join(filled)}")

    references = session.execute(
        "SELECT a.relname, b.relname FROM pg_constraint k JOIN pg_class a ON a.oid = k.conrelid "
        "JOIN pg_class b ON b.oid = k.confrelid JOIN pg_namespace n ON n.oid = a.relnamespace "
        "WHERE k.contype = 'f' AND n.nspname = ?",
        (schema,),
    ).rows
    tables = []
    for name in _order(sorted(pg_columns), [(row[0], row[1]) for row in references]):
        wanted = sqlite_tables.get(name, [])
        count = source.execute(f"SELECT COUNT(*) FROM {_quote(name)}").fetchone()[0] if wanted else 0
        tables.append(_Table(name, [column for column in wanted if column in pg_columns[name]], count))
    identities = [(table, column) for table in sorted(pg_columns) for column, flag in pg_columns[table].items() if flag]
    return _Plan(tables, identities)


def _read(source: sqlite3.Connection, table: _Table):  # type: ignore[no-untyped-def]
    columns = ", ".join(_quote(column) for column in table.columns)
    try:
        return source.execute(f"SELECT {columns} FROM {_quote(table.name)} ORDER BY rowid")
    except sqlite3.OperationalError:  # a WITHOUT ROWID table has no rowid
        return source.execute(f"SELECT {columns} FROM {_quote(table.name)}")


def _insert(session: Session, table: _Table, rows: list[tuple]) -> None:
    marks = "(" + ", ".join("?" for _ in table.columns) + ")"
    columns = ", ".join(_quote(column) for column in table.columns)
    # OVERRIDING SYSTEM VALUE lets an identity column declared GENERATED ALWAYS (ubi_events.event_id) keep its value.
    session.execute(
        f"INSERT INTO {_quote(table.name)} ({columns}) OVERRIDING SYSTEM VALUE VALUES "
        + ", ".join([marks] * len(rows)),
        [_parameter(value) for row in rows for value in row],
    )


def _copy(session: Session, schema: str, source: sqlite3.Connection, plan: _Plan) -> dict[str, int]:
    for table in plan.tables:
        if not table.columns:
            continue
        cursor = _read(source, table)
        while rows := cursor.fetchmany(BATCH_SIZE):
            _insert(session, table, rows)

    counts: dict[str, int] = {}
    dropped = []
    for table in plan.tables:
        ((counts[table.name],),) = session.execute(f"SELECT COUNT(*) FROM {_quote(table.name)}").rows
        if counts[table.name] != table.sqlite_rows:
            dropped.append(f"{table.name} (SQLite {table.sqlite_rows}, Postgres {counts[table.name]})")
    if dropped:
        raise RuntimeError(
            "rows were dropped for accounts that do not exist, or not inserted: " + ", ".join(dropped)
        )

    for name, column in plan.identities:
        session.execute(
            f"SELECT setval(pg_get_serial_sequence(?, ?), COALESCE(MAX({_quote(column)}), 0) + 1, false) "
            f"FROM {_quote(name)}",
            (f"{_quote(schema)}.{_quote(name)}", column),
        )
    return counts


# Command --------------------------------------------------------------------------------------------------------


def _print_counts(plan: _Plan, postgres: dict[str, int] | None) -> None:
    width = max([len("table"), *(len(table.name) for table in plan.tables)])
    print(f"{'table':<{width}} | sqlite | postgres")
    for table in plan.tables:
        target = "-" if postgres is None else str(postgres[table.name])
        print(f"{table.name:<{width}} | {table.sqlite_rows:>6} | {target:>8}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.accounts.copy_to_postgres", description=__doc__.split("\n")[0])
    parser.add_argument("--sqlite", required=True, type=Path, help="the SQLite accounts file to copy from")
    parser.add_argument("--postgres-url", help="default: DISCOVERY_DATABASE_URL")
    parser.add_argument("--schema", help="default: DISCOVERY_DATABASE_SCHEMA, else discovery")
    parser.add_argument("--dry-run", action="store_true", help="check and count; write nothing")
    return parser


def _settings(args: argparse.Namespace) -> tuple[str | None, str]:
    url, schema = args.postgres_url, args.schema
    if url and schema:
        return url, schema
    from app.config import settings_from_env  # noqa: PLC0415

    try:
        settings = settings_from_env()
    except Exception:  # noqa: BLE001 - a validation error can quote the URL
        raise _Refusal("the settings in the environment are not valid; pass --postgres-url and --schema") from None
    return url or settings.database_url, schema or settings.database_schema


def _dry_run(url: str, schema: str, source: sqlite3.Connection) -> int:
    from app.storage.postgres import PostgresDatabase  # noqa: PLC0415

    db = PostgresDatabase(url, schema=schema, pool_size=POOL_SIZE)
    try:
        with db.snapshot() as session:
            present = session.execute(
                "SELECT to_regclass(?)", (f"{_quote(schema)}.{MIGRATIONS_TABLE}",)
            ).rows[0][0] is not None
            if present:
                plan = _analyse(session, schema, source)
    finally:
        db.close()
    if not present:
        names = _sqlite_tables(source)
        plan = _Plan([_Table(name, columns, source.execute(f"SELECT COUNT(*) FROM {_quote(name)}").fetchone()[0])
                      for name, columns in names.items()], [])
        print(f"the schema {schema} has no tables yet, so a real run would create them (would create, not checked now)")
    _print_counts(plan, None)
    print("dry run: nothing written")
    return 0


def _run(url: str, schema: str, source: sqlite3.Connection) -> int:
    from app.storage.stores import PostgresStorage  # noqa: PLC0415

    storage = PostgresStorage(url, schema=schema, pool_size=POOL_SIZE)  # applies the migrations
    try:
        storage.guard()
        try:
            with storage.db.transaction(lock=LOCK) as session:
                plan = _analyse(session, schema, source)
                counts = _copy(session, schema, source, plan)
                _record(session)
        except _Refusal:
            raise
        except Exception as exc:  # noqa: BLE001 - the transaction rolled back; say why, without data or the URL
            lines = str(exc).strip().splitlines()
            print(f"copy failed, nothing was written: {type(exc).__name__}: {lines[0] if lines else ''}")
            return 1
    finally:
        storage.close()
    _print_counts(plan, counts)
    print(f"copied {sum(counts.values())} rows in {sum(1 for table in plan.tables if table.columns)} tables")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if not args.sqlite.is_file():
        print(f"no SQLite file at {args.sqlite}")
        return 2
    try:
        url, schema = _settings(args)
        if not url:
            print("needs --postgres-url or DISCOVERY_DATABASE_URL")
            return 2
        try:
            source = _open_sqlite(args.sqlite)
        except sqlite3.Error:
            print(f"cannot open {args.sqlite} as a SQLite file")
            return 2
        try:
            _sqlite_tables(source)
            return _dry_run(url, schema, source) if args.dry_run else _run(url, schema, source)
        except sqlite3.DatabaseError as exc:
            print(f"cannot read {args.sqlite} as a SQLite file: {exc}")
            return 2
        finally:
            source.close()
    except _Refusal as refusal:
        print(f"refused: {refusal}")
        return 2
    except StorageUnavailable as exc:
        print(str(exc))
        return 1
    except ValueError as exc:  # a schema name Postgres cannot take
        print(str(exc))
        return 2
    except Exception as exc:  # noqa: BLE001 - e.g. the migration failed; the first line holds no URL
        lines = str(exc).strip().splitlines()
        print(f"failed: {type(exc).__name__}: {lines[0] if lines else ''}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
