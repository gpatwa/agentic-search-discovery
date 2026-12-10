"""Delete an account and everything the service keeps for it.

Order matters. The account lease (purpose ``delete``) is taken first, so no load, rebuild or second deletion runs
alongside. Then the OpenSearch indexes go, by exact name. Only then are the SQLite rows purged, in one transaction.
If OpenSearch fails, nothing in SQLite has changed, so the account and its key still work and the same request can be
retried; deleting an index that is already gone is not an error. Not removed: OpenSearch query-insights indexes,
server logs, backups.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.accounts.rebuilds import RebuildJob, RebuildStore, new_holder
from app.opensearch.client import OpenSearchClient

logger = logging.getLogger(__name__)

_ACCOUNTS_TABLE = "accounts"


class AccountBusy(Exception):
    """Another holder has the account lease, or a rebuild is queued or running."""

    def __init__(self, purpose: str | None, job: RebuildJob | None = None) -> None:
        super().__init__(f"account is busy ({purpose or 'rebuild'})")
        self.purpose = purpose
        self.job = job


@dataclass(frozen=True)
class DeletionReport:
    account_id: str
    indexes: list[str]
    rows: dict[str, int]


def account_tables(db: sqlite3.Connection) -> list[str]:
    """Every table with an ``account_id`` column, so a table added later is covered without changing this code."""
    names = [
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
    ]
    return sorted(
        name for name in names
        if any(column[1] == "account_id" for column in db.execute(f'PRAGMA table_info("{name}")'))
    )


# Tables left unguarded: ``accounts`` is the reference, ``api_keys`` has a foreign key to it, and a lease must be
# takeable before the caller can check the account (see ``catalog._write_lease``).
_UNGUARDED = {"accounts", "api_keys", "account_leases"}


def guard_account_tables(db_path: str | Path) -> list[str]:
    """Make SQLite drop, silently, any insert for an account that no longer exists, in every account-keyed table.

    A request that authenticated just before its account was deleted can still be running: a search about to log its
    query, a rule being saved. Without this its row would outlive the deletion. Call it once all stores have created
    their tables. Returns the guarded tables.
    """
    with sqlite3.connect(str(db_path), isolation_level=None) as db:
        tables = [name for name in account_tables(db) if name not in _UNGUARDED]
        for name in tables:
            db.execute(
                f'CREATE TRIGGER IF NOT EXISTS "{name}_needs_account" BEFORE INSERT ON "{name}" '
                "WHEN NOT EXISTS (SELECT 1 FROM accounts WHERE account_id = NEW.account_id) "
                "BEGIN SELECT RAISE(IGNORE); END"
            )
    return tables


def purge_rows(db_path: str | Path, account_id: str) -> dict[str, int]:
    """Delete the account's rows from every table, ``accounts`` last. One transaction; returns rows per table."""
    db = sqlite3.connect(str(db_path), isolation_level=None, timeout=10.0)
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")
        try:
            tables = account_tables(db)
            ordered = [t for t in tables if t != _ACCOUNTS_TABLE] + ([_ACCOUNTS_TABLE] if _ACCOUNTS_TABLE in tables else [])
            deleted = {
                table: db.execute(f'DELETE FROM "{table}" WHERE account_id = ?', (account_id,)).rowcount
                for table in ordered
            }
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")
        return deleted
    finally:
        db.close()


def account_indexes(client: OpenSearchClient, alias: str) -> list[str]:
    """The concrete indexes to delete for ``alias``: its targets, a plain index named exactly ``alias`` (an account
    from before aliases), and orphaned dated indexes (``<alias>-`` plus 20 digits) that no alias points at."""
    found = set(client.alias_targets(alias))
    if not found and client.index_exists(alias):
        found.add(alias)
    dated = re.compile(rf"^{re.escape(alias)}-\d{{20}}$")
    found.update(name for name in client.indices_matching(f"{alias}-*") if dated.match(name))
    return sorted(found)


def delete_account(
    account_id: str, *, db_path: str | Path, client: OpenSearchClient, leases: RebuildStore, lease_seconds: float
) -> DeletionReport:
    from app.accounts.store import product_index_for  # noqa: PLC0415 - avoids an import cycle at package load

    holder = new_holder()
    if not leases.acquire(account_id, holder, "delete", lease_seconds):
        raise AccountBusy(leases.holder_purpose(account_id), leases.active(account_id))
    purged = False
    try:
        job = leases.active(account_id)
        if job is not None:
            raise AccountBusy("rebuild", job)
        indexes = account_indexes(client, product_index_for(account_id))
        for name in indexes:
            client.delete_index(name)
        rows = purge_rows(db_path, account_id)
        rows.pop("account_leases", None)  # the lock row, including this deletion's own: not customer data
        purged = True
    finally:
        if not purged:
            leases.release(account_id, holder)
    logger.info("account deleted: %s (%d indexes, %d rows)", account_id, len(indexes), sum(rows.values()))
    return DeletionReport(account_id=account_id, indexes=indexes, rows=rows)
