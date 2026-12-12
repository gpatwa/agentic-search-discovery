"""Delete an account and everything the service keeps for it.

Order matters. The account lease (purpose ``delete``) is taken first, so no load, rebuild or second deletion runs
alongside. Then the OpenSearch indexes go, by exact name. Only then are the database rows purged, in one transaction.
If OpenSearch fails, no row has changed, so the account and its key still work and the same request can be
retried; deleting an index that is already gone is not an error. Not removed: OpenSearch query-insights indexes,
server logs, backups.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

from app.accounts.rebuilds import RebuildJob, RebuildStore, new_holder
from app.opensearch.client import OpenSearchClient
from app.storage import Database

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


# Tables left unguarded: ``accounts`` is the reference, ``api_keys`` has a foreign key to it, and a lease must be
# takeable before the caller can check the account (see ``catalog._write_lease``).
_UNGUARDED = {"accounts", "api_keys", "account_leases"}


def guard_account_tables(db: Database) -> list[str]:
    """Make the database drop, silently, any insert for an account that no longer exists, in every account-keyed table.

    A request that authenticated just before its account was deleted can still be running: a search about to log its
    query, a rule being saved. Without this its row would outlive the deletion. Call it once all stores have created
    their tables. Returns the guarded tables.
    """
    with db.session() as session:
        tables = [name for name in db.account_tables(session) if name not in _UNGUARDED]
    db.guard_tables(tables)
    return tables


def purge_rows(db: Database, account_id: str) -> dict[str, int]:
    """Delete the account's rows from every table, ``accounts`` last. One transaction; returns rows per table."""
    with db.transaction() as tx:
        tables = db.account_tables(tx)
        if _ACCOUNTS_TABLE in tables:
            # Waits for inserts in progress for this account, and makes later ones wait for this transaction
            # (see the guard trigger in app/storage/migrations).
            tx.execute(f"SELECT account_id FROM accounts WHERE account_id = ?{db.for_update}", (account_id,))
        ordered = [t for t in tables if t != _ACCOUNTS_TABLE] + ([_ACCOUNTS_TABLE] if _ACCOUNTS_TABLE in tables else [])
        return {
            table: tx.execute(f'DELETE FROM "{table}" WHERE account_id = ?', (account_id,)).rowcount
            for table in ordered
        }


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
    account_id: str, *, purge: Callable[[str], dict[str, int]], client: OpenSearchClient, leases: RebuildStore,
    lease_seconds: float,
) -> DeletionReport:
    """``purge`` removes the account's rows: ``Storage.purge_account``."""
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
        rows = purge(account_id)
        rows.pop("account_leases", None)  # the lock row, including this deletion's own: not customer data
        purged = True
    finally:
        if not purged:
            leases.release(account_id, holder)
    logger.info("account deleted: %s (%d indexes, %d rows)", account_id, len(indexes), sum(rows.values()))
    return DeletionReport(account_id=account_id, indexes=indexes, rows=rows)
