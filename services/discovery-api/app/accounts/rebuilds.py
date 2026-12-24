"""Background index rebuild jobs and the per-account lease, in the accounts database.

Two things live here because they must agree across processes: the job table (at most one queued or running rebuild
per account) and the account lease (who may change the account's index right now: one rebuild, or one write at a
time). With SQLite they hold across processes on one host, which share the file. With Postgres they hold across hosts,
and times are read from the database's clock, because hosts' clocks may differ (docs/POSTGRES_STORE_DESIGN.md).
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Protocol

from app.storage import Database, Session, SqliteDatabase, SqlStore

JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]
LeasePurpose = Literal["rebuild", "write", "delete", "sync"]

KEEP_JOBS_PER_ACCOUNT = 50
INTERRUPTED = "interrupted"

# SQLite's schema. Postgres has its own in app/storage/migrations; change both together.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS rebuild_jobs (
    job_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    vector_profile TEXT NOT NULL,
    status TEXT NOT NULL,
    documents_total INTEGER,
    documents_done INTEGER NOT NULL DEFAULT 0,
    reused_vectors INTEGER,
    error TEXT,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    heartbeat_at REAL NOT NULL,
    owner_id TEXT,
    cancel_requested_at REAL,
    swap_started_at REAL,
    sync_id TEXT
);
CREATE INDEX IF NOT EXISTS rebuild_jobs_account ON rebuild_jobs(account_id, created_at);
CREATE TABLE IF NOT EXISTS account_leases (
    account_id TEXT PRIMARY KEY,
    holder TEXT NOT NULL,
    purpose TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rebuild_owners (
    owner_id TEXT PRIMARY KEY,
    host TEXT NOT NULL,
    last_seen REAL NOT NULL
);
"""

_COLUMNS = (
    "job_id, account_id, vector_profile, status, documents_total, documents_done, reused_vectors, error, "
    "created_at, started_at, finished_at, cancel_requested_at, swap_started_at, sync_id"
)


@dataclass(frozen=True)
class RebuildJob:
    job_id: str
    account_id: str
    vector_profile: str
    status: JobStatus
    documents_total: int | None
    documents_done: int
    reused_vectors: bool | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    cancel_requested: bool = False  # a cancel was asked for while it ran
    swapping: bool = False  # the swap has started, so it can no longer be cancelled
    sync_id: str | None = None  # set when the job commits a catalogue sync (app.accounts.syncs)

    @property
    def active(self) -> bool:
        return self.status in ("queued", "running")


class RebuildActive(Exception):
    """The account already has a queued or running rebuild."""

    def __init__(self, job: RebuildJob) -> None:
        super().__init__(f"rebuild {job.job_id} is {job.status}")
        self.job = job


class RebuildStore(Protocol):
    def create(
        self, account_id: str, vector_profile: str, owner_id: str | None = None, *, sync_id: str | None = None
    ) -> RebuildJob: ...

    def latest_for_sync(self, account_id: str, sync_id: str) -> RebuildJob | None: ...

    def confirm_swapped(self, account_id: str, sync_id: str) -> None: ...

    def touch_owner(self, owner_id: str, host: str) -> None: ...

    def remove_owner(self, owner_id: str) -> None: ...

    def get(self, account_id: str, job_id: str) -> RebuildJob | None: ...

    def active(self, account_id: str) -> RebuildJob | None: ...

    def list(self, account_id: str, limit: int = 10) -> list[RebuildJob]: ...

    def last_swap(self, account_id: str) -> float: ...

    def mark_running(self, job_id: str) -> bool: ...

    def progress(self, job_id: str, done: int, total: int | None) -> None: ...

    def heartbeat(self, job_id: str) -> None: ...

    def request_cancel(self, account_id: str, job_id: str) -> RebuildJob | None: ...

    def begin_swap(self, job_id: str) -> bool: ...

    def cancel_requested(self, job_id: str) -> bool: ...

    def finish(
        self, job_id: str, *, ok: bool, error: str | None = None, documents: int | None = None,
        reused_vectors: bool | None = None, cancelled: bool = False,
    ) -> None: ...

    def fail_stale(self, older_than_seconds: float, account_id: str | None = None) -> int: ...

    def acquire(self, account_id: str, holder: str, purpose: LeasePurpose, ttl_seconds: float) -> bool: ...

    def renew(self, account_id: str, holder: str, ttl_seconds: float) -> bool: ...

    def release(self, account_id: str, holder: str) -> None: ...

    def holder_purpose(self, account_id: str) -> str | None: ...

    def control_seen_within(self, seconds: float) -> bool: ...


def new_holder() -> str:
    """A fresh lease holder token; one per acquisition, so a token is never shared between threads."""
    return secrets.token_hex(8)


def _at(value: float | None) -> datetime | None:
    return None if value is None else datetime.fromtimestamp(value, timezone.utc)


def _job(row: tuple) -> RebuildJob:  # type: ignore[type-arg]
    (job_id, account_id, profile, status, total, done, reused, error, created, started, finished, cancel, swap,
     sync_id) = row
    created_at = _at(created)
    assert created_at is not None
    return RebuildJob(
        job_id=job_id, account_id=account_id, vector_profile=profile, status=status, documents_total=total,
        documents_done=done, reused_vectors=None if reused is None else bool(reused), error=error,
        created_at=created_at, started_at=_at(started), finished_at=_at(finished),
        cancel_requested=cancel is not None, swapping=swap is not None, sync_id=sync_id,
    )


class SqlRebuildStore(SqlStore):
    """The store's queries, for any ``Database``. Without a ``clock``, the database's own."""

    def __init__(self, db: Database, *, clock: Callable[[], float] | None = None, owns_db: bool = False) -> None:
        super().__init__(db, owns_db=owns_db)
        self._clock = clock

    def _now(self, session: Session) -> float:
        return session.now() if self._clock is None else self._clock()

    # Jobs --------------------------------------------------------------------------------------------------------

    def create(
        self, account_id: str, vector_profile: str, owner_id: str | None = None, *, sync_id: str | None = None
    ) -> RebuildJob:
        job_id = f"rb-{secrets.token_hex(6)}"
        with self._db.transaction(lock=f"rebuild:{account_id}") as db:
            now = self._now(db)
            row = db.execute(
                f"SELECT {_COLUMNS} FROM rebuild_jobs WHERE account_id = ? AND status IN ('queued', 'running') "
                "ORDER BY created_at DESC LIMIT 1",
                (account_id,),
            ).first
            if row is not None:
                raise RebuildActive(_job(row))
            db.execute(
                "INSERT INTO rebuild_jobs (job_id, account_id, vector_profile, status, created_at, heartbeat_at, "
                "owner_id, sync_id) VALUES (?, ?, ?, 'queued', ?, ?, ?, ?)",
                (job_id, account_id, vector_profile, now, now, owner_id, sync_id),
            )
            db.execute(
                "DELETE FROM rebuild_jobs WHERE account_id = ? AND status IN ('succeeded', 'failed', 'cancelled') "
                "AND job_id NOT IN "
                "(SELECT job_id FROM rebuild_jobs WHERE account_id = ? "
                f"ORDER BY created_at DESC, {self._db.row_order} DESC LIMIT ?)",
                (account_id, account_id, KEEP_JOBS_PER_ACCOUNT),
            )
        created = self.get(account_id, job_id)
        if created is None:  # the insert was dropped: the account was deleted (see accounts.deletion)
            raise LookupError(f"account {account_id} no longer exists")
        return created

    def get(self, account_id: str, job_id: str) -> RebuildJob | None:
        row = self._db.execute(
            f"SELECT {_COLUMNS} FROM rebuild_jobs WHERE account_id = ? AND job_id = ?", (account_id, job_id)
        ).first
        return None if row is None else _job(row)

    def active(self, account_id: str) -> RebuildJob | None:
        row = self._db.execute(
            f"SELECT {_COLUMNS} FROM rebuild_jobs WHERE account_id = ? AND status IN ('queued', 'running') "
            "ORDER BY created_at DESC LIMIT 1",
            (account_id,),
        ).first
        return None if row is None else _job(row)

    def latest_for_sync(self, account_id: str, sync_id: str) -> RebuildJob | None:
        row = self._db.execute(
            f"SELECT {_COLUMNS} FROM rebuild_jobs WHERE account_id = ? AND sync_id = ? "
            f"ORDER BY created_at DESC, {self._db.row_order} DESC LIMIT 1",
            (account_id, sync_id),
        ).first
        return None if row is None else _job(row)

    def confirm_swapped(self, account_id: str, sync_id: str) -> None:
        """A commit job that swapped and then failed did in fact succeed. Finishing it now moves ``last_swap``."""
        with self._db.session() as db:
            db.execute(
                "UPDATE rebuild_jobs SET status = 'succeeded', error = NULL, finished_at = ? "
                "WHERE account_id = ? AND sync_id = ? AND status = 'failed' AND swap_started_at IS NOT NULL",
                (self._now(db), account_id, sync_id),
            )

    def last_swap(self, account_id: str) -> float:
        """When the account's latest successful rebuild finished (epoch seconds), or 0. Every API process compares
        this with when it cached facts about the index, so a rebuild in one process reaches the others."""
        row = self._db.execute(
            "SELECT MAX(finished_at) FROM rebuild_jobs WHERE account_id = ? AND status = 'succeeded'", (account_id,)
        ).first
        return float(row[0]) if row and row[0] is not None else 0.0

    def list(self, account_id: str, limit: int = 10) -> list[RebuildJob]:
        rows = self._db.execute(
            f"SELECT {_COLUMNS} FROM rebuild_jobs WHERE account_id = ? "
            f"ORDER BY created_at DESC, {self._db.row_order} DESC LIMIT ?",
            (account_id, limit),
        ).rows
        return [_job(row) for row in rows]

    def mark_running(self, job_id: str) -> bool:
        """True if the job was queued and is now running; False if it was already ended (for example interrupted)."""
        with self._db.session() as db:
            now = self._now(db)
            changed = db.execute(
                "UPDATE rebuild_jobs SET status = 'running', started_at = ?, heartbeat_at = ? "
                "WHERE job_id = ? AND status = 'queued'",
                (now, now, job_id),
            ).rowcount
        return changed == 1

    def progress(self, job_id: str, done: int, total: int | None) -> None:
        with self._db.session() as db:
            db.execute(
                "UPDATE rebuild_jobs SET documents_done = ?, documents_total = COALESCE(?, documents_total), "
                "heartbeat_at = ? WHERE job_id = ? AND status = 'running'",
                (done, total, self._now(db), job_id),
            )

    def heartbeat(self, job_id: str) -> None:
        with self._db.session() as db:
            db.execute(
                "UPDATE rebuild_jobs SET heartbeat_at = ? WHERE job_id = ? AND status = 'running'",
                (self._now(db), job_id),
            )

    def request_cancel(self, account_id: str, job_id: str) -> RebuildJob | None:
        """End a queued job as cancelled; ask a running one that has not started its swap to stop. Returns the job as
        it is afterwards (unchanged when it is past cancelling), or None if the account has no such job."""
        with self._db.session() as db:
            now = self._now(db)
            ended = db.execute(
                "UPDATE rebuild_jobs SET status = 'cancelled', finished_at = ? "
                "WHERE account_id = ? AND job_id = ? AND status = 'queued'",
                (now, account_id, job_id),
            ).rowcount
            if not ended:
                db.execute(
                    "UPDATE rebuild_jobs SET cancel_requested_at = ? "
                    "WHERE account_id = ? AND job_id = ? AND status = 'running' AND swap_started_at IS NULL",
                    (now, account_id, job_id),
                )
        return self.get(account_id, job_id)

    def begin_swap(self, job_id: str) -> bool:
        """True if the running job may swap now; False if a cancel was asked for (or the job has ended)."""
        with self._db.session() as db:
            return db.execute(
                "UPDATE rebuild_jobs SET swap_started_at = ? "
                "WHERE job_id = ? AND status = 'running' AND cancel_requested_at IS NULL",
                (self._now(db), job_id),
            ).rowcount == 1

    def cancel_requested(self, job_id: str) -> bool:
        row = self._db.execute("SELECT cancel_requested_at FROM rebuild_jobs WHERE job_id = ?", (job_id,)).first
        return row is not None and row[0] is not None

    def finish(
        self, job_id: str, *, ok: bool, error: str | None = None, documents: int | None = None,
        reused_vectors: bool | None = None, cancelled: bool = False,
    ) -> None:
        status = "cancelled" if cancelled else "succeeded" if ok else "failed"
        with self._db.session() as db:
            now = self._now(db)
            db.execute(
                "UPDATE rebuild_jobs SET status = ?, error = ?, finished_at = ?, heartbeat_at = ?, "
                "documents_done = COALESCE(?, documents_done), "
                "documents_total = COALESCE(?, documents_total), "
                "reused_vectors = ? WHERE job_id = ? AND status IN ('queued', 'running')",
                (status, error, now, now, documents, documents,
                 None if reused_vectors is None else int(reused_vectors), job_id),
            )

    def touch_owner(self, owner_id: str, host: str) -> None:
        """Record that the process ``owner_id`` on ``host`` is alive now. Its queued jobs are safe from the sweep."""
        with self._db.session() as db:
            db.execute(
                "INSERT INTO rebuild_owners (owner_id, host, last_seen) VALUES (?, ?, ?) "
                "ON CONFLICT(owner_id) DO UPDATE SET host = excluded.host, last_seen = excluded.last_seen",
                (owner_id, host, self._now(db)),
            )

    def remove_owner(self, owner_id: str) -> None:
        with self._db.session() as db:
            db.execute("DELETE FROM rebuild_owners WHERE owner_id = ?", (owner_id,))

    def control_seen_within(self, seconds: float) -> bool:
        """True if any owner process recorded itself in the last ``seconds``: a control plane (or an all-in-one
        process) is alive. The data plane reports this at /ready."""
        with self._db.session() as db:
            cutoff = self._now(db) - seconds
            row = db.execute("SELECT 1 FROM rebuild_owners WHERE last_seen >= ? LIMIT 1", (cutoff,)).first
        return row is not None

    def fail_stale(self, older_than_seconds: float, account_id: str | None = None) -> int:
        """Fail the jobs of a dead process. A running job whose heartbeat is older than the cutoff. A queued job whose
        owner (the process that queued it) has not been seen since the cutoff; one with no owner row (a legacy job, or
        an owner that was removed) is failed once it was created before the cutoff. A queued job's age alone never
        fails it while its owner is fresh. Then owner rows not seen since the cutoff are deleted. Only ``account_id``'s
        jobs when given. A job with a cancel requested ends cancelled instead. Returns how many jobs were ended."""
        scope, args = ("", ()) if account_id is None else (" AND account_id = ?", (account_id,))
        with self._db.session() as db:
            now = self._now(db)
            cutoff = now - older_than_seconds
            failed = db.execute(
                "UPDATE rebuild_jobs SET status = CASE WHEN cancel_requested_at IS NOT NULL THEN 'cancelled' "
                "ELSE 'failed' END, error = CASE WHEN cancel_requested_at IS NOT NULL THEN NULL ELSE CAST(? AS TEXT) END, "
                "finished_at = ? WHERE ("
                "(status = 'running' AND heartbeat_at < ?) OR (status = 'queued' AND ("
                "EXISTS (SELECT 1 FROM rebuild_owners o WHERE o.owner_id = rebuild_jobs.owner_id AND o.last_seen < ?) "
                "OR (created_at < ? AND NOT EXISTS "
                "(SELECT 1 FROM rebuild_owners o WHERE o.owner_id = rebuild_jobs.owner_id))"
                f"))){scope}",
                (INTERRUPTED, now, cutoff, cutoff, cutoff, *args),
            ).rowcount
            db.execute("DELETE FROM rebuild_owners WHERE last_seen < ?", (cutoff,))
            return failed

    # Leases ------------------------------------------------------------------------------------------------------

    def acquire(self, account_id: str, holder: str, purpose: LeasePurpose, ttl_seconds: float) -> bool:
        """Take the account's lease if it is free, expired or already ours. One statement, so it is atomic across
        processes: a second taker waits for the first's row, then finds the condition false and changes nothing."""
        with self._db.session() as db:
            now = self._now(db)
            return db.execute(
                "INSERT INTO account_leases (account_id, holder, purpose, expires_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(account_id) DO UPDATE SET holder = excluded.holder, purpose = excluded.purpose, "
                "expires_at = excluded.expires_at "
                "WHERE account_leases.holder = excluded.holder OR account_leases.expires_at <= ?",
                (account_id, holder, purpose, now + ttl_seconds, now),
            ).rowcount == 1

    def renew(self, account_id: str, holder: str, ttl_seconds: float) -> bool:
        """Extend a lease we still hold. False if another holder has taken over."""
        with self._db.session() as db:
            return db.execute(
                "UPDATE account_leases SET expires_at = ? WHERE account_id = ? AND holder = ?",
                (self._now(db) + ttl_seconds, account_id, holder),
            ).rowcount == 1

    def release(self, account_id: str, holder: str) -> None:
        with self._db.session() as db:
            db.execute("DELETE FROM account_leases WHERE account_id = ? AND holder = ?", (account_id, holder))

    def holder_purpose(self, account_id: str) -> str | None:
        with self._db.session() as db:
            row = db.execute(
                "SELECT purpose FROM account_leases WHERE account_id = ? AND expires_at > ?",
                (account_id, self._now(db)),
            ).first
        return None if row is None else str(row[0])


class SqliteRebuildStore(SqlRebuildStore):
    """Instances on the same file (other processes, or in tests a second instance) coordinate through SQLite's lock."""

    def __init__(self, path: str | Path, *, clock: Callable[[], float] = time.time) -> None:
        db = SqliteDatabase(path)
        db.script(_SCHEMA)
        columns = db.columns("rebuild_jobs")
        if "owner_id" not in columns:  # a database created before owners existed
            db.execute("ALTER TABLE rebuild_jobs ADD COLUMN owner_id TEXT")
        for name in ("cancel_requested_at", "swap_started_at"):  # a database created before cancel existed
            if name not in columns:
                db.execute(f"ALTER TABLE rebuild_jobs ADD COLUMN {name} REAL")
        if "sync_id" not in columns:  # a database created before catalogue syncs existed
            db.execute("ALTER TABLE rebuild_jobs ADD COLUMN sync_id TEXT")
        super().__init__(db, clock=clock, owns_db=True)
