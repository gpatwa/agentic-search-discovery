"""Full catalogue syncs, in the accounts database, and the two ways an open sync ends on its own.

A sync fills a second (staging) index and swaps the account's alias to it when committed (``app.routes.catalog``,
``app.routes.sync_commit``). Stored statuses are ``open``, ``succeeded``, ``cancelled`` and ``expired``. A commit in
progress is not stored: it is an active rebuild job carrying the sync's ID, so a commit whose process died is open
again as soon as its job goes stale. ``catalog_sync_changes`` remembers what was written directly to the live
catalogue while the sync was open, so the commit can carry it over to staging.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Protocol

from app.accounts.rebuilds import RebuildStore, new_holder
from app.accounts.store import product_index_for
from app.engine import SearchEngine
from app.storage import Database, Session, SqliteDatabase, SqlStore

SyncStatus = Literal["open", "succeeded", "cancelled", "expired"]
# ``full``: put or deleted directly. ``keys``: some attributes patched. ``keep``: the sync's own version was refused.
# ``keys_keep``: patched, and the sync's version refused. ``kept``: a commit already copied the live version.
ChangeKind = Literal["full", "keys", "keep", "keys_keep", "kept"]

KEEP_SYNCS_PER_ACCOUNT = 50
IDLE_EXPIRY_SECONDS = 24 * 3600.0
SYNC_LEASE_SECONDS = 300.0  # one batch with its embedding; a commit renews it as it goes

# SQLite's schema. Postgres has its own in app/storage/migrations; change both together.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_syncs (
    sync_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    status TEXT NOT NULL,
    index_name TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_activity_at REAL NOT NULL,
    finished_at REAL,
    confirm_large_removal INTEGER NOT NULL DEFAULT 0,
    problem_code TEXT,
    problem_detail TEXT,
    would_remove INTEGER,
    live_products INTEGER,
    products INTEGER,
    removed INTEGER,
    kept_live INTEGER,
    changes_applied INTEGER,
    changes_refused INTEGER
);
CREATE INDEX IF NOT EXISTS catalog_syncs_account ON catalog_syncs(account_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS catalog_syncs_one_open ON catalog_syncs(account_id) WHERE status = 'open';
CREATE TABLE IF NOT EXISTS catalog_sync_changes (
    account_id TEXT NOT NULL,
    sync_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    keys TEXT,
    PRIMARY KEY (sync_id, product_id)
);
"""

_COLUMNS = (
    "sync_id, account_id, status, index_name, created_at, last_activity_at, finished_at, confirm_large_removal, "
    "problem_code, problem_detail, would_remove, live_products, products, removed, kept_live, changes_applied, "
    "changes_refused"
)


@dataclass(frozen=True)
class SyncProblem:
    """Why the latest commit attempt stopped."""

    code: str
    detail: str
    would_remove: int | None = None
    live_products: int | None = None


@dataclass(frozen=True)
class SyncResult:
    products: int
    removed: int
    kept_live: int
    changes_applied: int
    changes_refused: int


@dataclass(frozen=True)
class Sync:
    sync_id: str
    account_id: str
    status: SyncStatus
    index_name: str
    created_at: datetime
    last_activity_at: datetime
    finished_at: datetime | None
    confirm_large_removal: bool
    problem: SyncProblem | None
    result: SyncResult | None  # saved just before the swap, so only meaningful once succeeded
    idle_seconds: float  # since the last activity, by the store's clock


@dataclass(frozen=True)
class Change:
    product_id: str
    kind: ChangeKind
    keys: tuple[str, ...] = ()


class SyncOpen(Exception):
    """The account already has an open sync."""

    def __init__(self, sync: Sync) -> None:
        super().__init__(f"sync {sync.sync_id} is open")
        self.sync = sync


def sync_lease_key(account_id: str) -> str:
    """The sync's own lease row in ``account_leases``, so a slow batch does not block price updates."""
    return f"{account_id}:sync"


def merge_change(old: Change | None, new: Change) -> Change:
    """One record per product. ``full`` beats everything; a direct change over a refused product becomes ``full``."""
    if old is None:
        return new
    if "full" in (old.kind, new.kind):
        return Change(new.product_id, "full")
    keys = tuple(sorted({*old.keys, *new.keys}))
    if new.kind == "keys":
        if old.kind in ("keep", "kept"):
            return Change(new.product_id, "full")
        return Change(new.product_id, old.kind, keys)
    # ``new`` is a refusal. A patched product must still keep its live version if the sync never put it in staging.
    if old.kind in ("keys", "keys_keep"):
        return Change(new.product_id, "keys_keep", keys)
    return old


class SyncStore(Protocol):
    def create(self, account_id: str, index_name: str) -> Sync: ...

    def get(self, account_id: str, sync_id: str) -> Sync | None: ...

    def open_sync(self, account_id: str) -> Sync | None: ...

    def list(self, account_id: str, limit: int = 10) -> list[Sync]: ...

    def touch(self, sync_id: str) -> None: ...

    def start_commit(self, sync_id: str, confirm_large_removal: bool) -> None: ...

    def set_problem(self, sync_id: str, problem: SyncProblem) -> None: ...

    def save_result(self, sync_id: str, result: SyncResult) -> None: ...

    def finish(self, sync_id: str, status: SyncStatus) -> bool: ...

    def record(self, account_id: str, sync_id: str, changes: Sequence[Change]) -> None: ...

    def accepted(self, sync_id: str, product_ids: Sequence[str]) -> None: ...

    def mark_kept(self, sync_id: str, product_ids: Sequence[str]) -> None: ...

    def changes(self, sync_id: str, after: str = "", limit: int = 500) -> list[Change]: ...

    def change_count(self, sync_id: str) -> int: ...


def _at(value: float | None) -> datetime | None:
    return None if value is None else datetime.fromtimestamp(value, timezone.utc)


def _sync(row: tuple, now: float) -> Sync:  # type: ignore[type-arg]
    (sync_id, account_id, status, index_name, created, active, finished, confirm, code, detail, would_remove, live,
     products, removed, kept_live, applied, refused) = row
    created_at, active_at = _at(created), _at(active)
    assert created_at is not None and active_at is not None
    return Sync(
        sync_id=sync_id, account_id=account_id, status=status, index_name=index_name, created_at=created_at,
        last_activity_at=active_at, finished_at=_at(finished), confirm_large_removal=bool(confirm),
        problem=None if code is None else SyncProblem(code, detail, would_remove, live),
        result=None if products is None else SyncResult(products, removed, kept_live, applied, refused),
        idle_seconds=max(0.0, now - active),
    )


def _marks(values: Sequence[object]) -> str:
    return ", ".join("?" for _ in values)


class SqlSyncStore(SqlStore):
    """The store's queries, for any ``Database``. Without a ``clock``, the database's own."""

    def __init__(self, db: Database, *, clock: Callable[[], float] | None = None, owns_db: bool = False) -> None:
        super().__init__(db, owns_db=owns_db)
        self._clock = clock

    def _now(self, session: Session) -> float:
        return session.now() if self._clock is None else self._clock()

    def _select(self, where: str, params: tuple[object, ...]) -> list[Sync]:
        with self._db.session() as db:
            rows = db.execute(f"SELECT {_COLUMNS} FROM catalog_syncs WHERE {where}", params).rows
            now = self._now(db)
        return [_sync(row, now) for row in rows]

    def create(self, account_id: str, index_name: str) -> Sync:
        """A new open sync. Raises ``SyncOpen`` if the account has one, ``LookupError`` if the account is gone."""
        sync_id = f"sy-{secrets.token_hex(6)}"
        with self._db.transaction(lock=f"sync:{account_id}") as db:
            now = self._now(db)
            row = db.execute(
                f"SELECT {_COLUMNS} FROM catalog_syncs WHERE account_id = ? AND status = 'open'", (account_id,)
            ).first
            if row is not None:
                raise SyncOpen(_sync(row, now))
            db.execute(
                "INSERT INTO catalog_syncs (sync_id, account_id, status, index_name, created_at, last_activity_at) "
                "VALUES (?, ?, 'open', ?, ?, ?)",
                (sync_id, account_id, index_name, now, now),
            )
            db.execute(
                "DELETE FROM catalog_syncs WHERE account_id = ? AND status <> 'open' AND sync_id NOT IN "
                "(SELECT sync_id FROM catalog_syncs WHERE account_id = ? "
                f"ORDER BY created_at DESC, {self._db.row_order} DESC LIMIT ?)",
                (account_id, account_id, KEEP_SYNCS_PER_ACCOUNT),
            )
        created = self.get(account_id, sync_id)
        if created is None:  # the insert was dropped: the account was deleted (see accounts.deletion)
            raise LookupError(f"account {account_id} no longer exists")
        return created

    def get(self, account_id: str, sync_id: str) -> Sync | None:
        found = self._select("account_id = ? AND sync_id = ?", (account_id, sync_id))
        return found[0] if found else None

    def open_sync(self, account_id: str) -> Sync | None:
        found = self._select("account_id = ? AND status = 'open'", (account_id,))
        return found[0] if found else None

    def list(self, account_id: str, limit: int = 10) -> list[Sync]:
        return self._select(
            f"account_id = ? ORDER BY created_at DESC, {self._db.row_order} DESC LIMIT ?", (account_id, limit)
        )

    def _update(self, assignments: str, params: tuple[object, ...], sync_id: str) -> None:
        with self._db.session() as db:
            db.execute(f"UPDATE catalog_syncs SET {assignments} WHERE sync_id = ? AND status = 'open'",
                       (*params, sync_id))

    def touch(self, sync_id: str) -> None:
        with self._db.session() as db:
            db.execute(
                "UPDATE catalog_syncs SET last_activity_at = ? WHERE sync_id = ? AND status = 'open'",
                (self._now(db), sync_id),
            )

    def start_commit(self, sync_id: str, confirm_large_removal: bool) -> None:
        self.touch(sync_id)
        self._update(
            "confirm_large_removal = ?, problem_code = NULL, problem_detail = NULL, would_remove = NULL, "
            "live_products = NULL", (int(confirm_large_removal),), sync_id,
        )

    def set_problem(self, sync_id: str, problem: SyncProblem) -> None:
        self._update(
            "problem_code = ?, problem_detail = ?, would_remove = ?, live_products = ?",
            (problem.code, problem.detail, problem.would_remove, problem.live_products), sync_id,
        )

    def save_result(self, sync_id: str, result: SyncResult) -> None:
        self._update(
            "products = ?, removed = ?, kept_live = ?, changes_applied = ?, changes_refused = ?",
            (result.products, result.removed, result.kept_live, result.changes_applied, result.changes_refused),
            sync_id,
        )

    def finish(self, sync_id: str, status: SyncStatus) -> bool:
        """End an open sync and drop its changes. False if it had already ended."""
        with self._db.transaction() as db:
            ended = db.execute(
                "UPDATE catalog_syncs SET status = ?, finished_at = ? WHERE sync_id = ? AND status = 'open'",
                (status, self._now(db), sync_id),
            ).rowcount == 1
            if ended:
                db.execute("DELETE FROM catalog_sync_changes WHERE sync_id = ?", (sync_id,))
        return ended

    # Changes -----------------------------------------------------------------------------------------------------

    def record(self, account_id: str, sync_id: str, changes: Sequence[Change]) -> None:
        """Merge ``changes`` into the sync's record, if it is still open."""
        if not changes:
            return
        with self._db.transaction(lock=f"sync:{account_id}") as db:
            if db.execute(
                "SELECT 1 FROM catalog_syncs WHERE sync_id = ? AND status = 'open'", (sync_id,)
            ).first is None:
                return
            held = self._held(db, sync_id, [change.product_id for change in changes])
            for change in changes:
                merged = held[change.product_id] = merge_change(held.get(change.product_id), change)
                db.execute(
                    "INSERT INTO catalog_sync_changes (account_id, sync_id, product_id, kind, keys) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(sync_id, product_id) "
                    "DO UPDATE SET kind = excluded.kind, keys = excluded.keys",
                    (account_id, sync_id, merged.product_id, merged.kind, json.dumps(merged.keys)),
                )

    @staticmethod
    def _held(db: Session, sync_id: str, product_ids: Sequence[str]) -> dict[str, Change]:
        rows = db.execute(
            "SELECT product_id, kind, keys FROM catalog_sync_changes "
            f"WHERE sync_id = ? AND product_id IN ({_marks(product_ids)})",
            (sync_id, *product_ids),
        ).rows
        return {row[0]: Change(row[0], row[1], tuple(json.loads(row[2] or "[]"))) for row in rows}

    def accepted(self, sync_id: str, product_ids: Sequence[str]) -> None:
        """Staging took the sync's version of these, so an earlier refusal no longer applies."""
        if not product_ids:
            return
        where = f"WHERE sync_id = ? AND product_id IN ({_marks(product_ids)}) AND kind"
        with self._db.session() as db:
            db.execute(f"DELETE FROM catalog_sync_changes {where} IN ('keep', 'kept')", (sync_id, *product_ids))
            db.execute(f"UPDATE catalog_sync_changes SET kind = 'keys' {where} = 'keys_keep'", (sync_id, *product_ids))

    def mark_kept(self, sync_id: str, product_ids: Sequence[str]) -> None:
        if not product_ids:
            return
        with self._db.session() as db:
            db.execute(
                "UPDATE catalog_sync_changes SET kind = 'kept', keys = NULL "
                f"WHERE sync_id = ? AND product_id IN ({_marks(product_ids)})",
                (sync_id, *product_ids),
            )

    def changes(self, sync_id: str, after: str = "", limit: int = 500) -> list[Change]:
        """The sync's recorded changes in ``product_id`` order, a page at a time."""
        rows = self._db.execute(
            "SELECT product_id, kind, keys FROM catalog_sync_changes WHERE sync_id = ? AND product_id > ? "
            "ORDER BY product_id LIMIT ?",
            (sync_id, after, limit),
        ).rows
        return [Change(row[0], row[1], tuple(json.loads(row[2] or "[]"))) for row in rows]

    def change_count(self, sync_id: str) -> int:
        rows = self._db.execute("SELECT COUNT(*) FROM catalog_sync_changes WHERE sync_id = ?", (sync_id,)).rows
        return int(rows[0][0])


class SqliteSyncStore(SqlSyncStore):
    def __init__(self, path: str | Path, *, clock: Callable[[], float] = time.time) -> None:
        db = SqliteDatabase(path)
        db.script(_SCHEMA)
        super().__init__(db, clock=clock, owns_db=True)


# Ending a sync without the caller ---------------------------------------------------------------------------------


def settle(sync: Sync, *, syncs: SyncStore, rebuilds: RebuildStore, engine: SearchEngine) -> bool:
    """A commit's process died after the swap and before it recorded the success: searches already use the staging
    index, so record it now. Call only for an open sync with no active commit. True if the sync had been swapped in."""
    if not engine.uses_index(product_index_for(sync.account_id), sync.index_name):
        return False
    syncs.finish(sync.sync_id, "succeeded")
    rebuilds.confirm_swapped(sync.account_id, sync.sync_id)  # so other processes drop what they cached
    return True


def discard_staging(sync: Sync, engine: SearchEngine) -> None:
    """Delete the sync's staging index, never one that searches use."""
    if not engine.uses_index(product_index_for(sync.account_id), sync.index_name):
        engine.delete_index(sync.index_name)


def expire_if_idle(
    account_id: str, *, syncs: SyncStore, rebuilds: RebuildStore, engine: SearchEngine,
) -> bool:
    """Expire the account's open sync if it has been idle too long, deleting its staging index. The caller holds the
    account lease. The sync lease is taken here and idleness checked again under it, so a live batch or commit wins.
    True if it was expired."""
    holder, key = new_holder(), sync_lease_key(account_id)
    if not rebuilds.acquire(key, holder, "sync", SYNC_LEASE_SECONDS):
        return False
    try:
        sync = syncs.open_sync(account_id)
        if sync is None or sync.idle_seconds <= IDLE_EXPIRY_SECONDS or rebuilds.active(account_id) is not None:
            return False
        if settle(sync, syncs=syncs, rebuilds=rebuilds, engine=engine):
            return False
        discard_staging(sync, engine)
        return syncs.finish(sync.sync_id, "expired")
    finally:
        rebuilds.release(key, holder)
