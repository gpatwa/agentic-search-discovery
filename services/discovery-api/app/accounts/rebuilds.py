"""Background index rebuild jobs and the per-account lease, in the accounts SQLite file.

Two things live here because they must agree across processes on one host: the job table (at most one queued or
running rebuild per account) and the account lease (who may change the account's index right now: one rebuild, or
one write at a time). Both rely on SQLite write transactions (``BEGIN IMMEDIATE``), so two processes sharing the file
cannot both win. Several hosts need a shared database instead; the protocol is here so Postgres can replace this.
"""

from __future__ import annotations

import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Protocol

JobStatus = Literal["queued", "running", "succeeded", "failed"]
LeasePurpose = Literal["rebuild", "write", "delete"]

KEEP_JOBS_PER_ACCOUNT = 50
INTERRUPTED = "interrupted"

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
    heartbeat_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS rebuild_jobs_account ON rebuild_jobs(account_id, created_at);
CREATE TABLE IF NOT EXISTS account_leases (
    account_id TEXT PRIMARY KEY,
    holder TEXT NOT NULL,
    purpose TEXT NOT NULL,
    expires_at REAL NOT NULL
);
"""

_COLUMNS = (
    "job_id, account_id, vector_profile, status, documents_total, documents_done, reused_vectors, error, "
    "created_at, started_at, finished_at"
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

    @property
    def active(self) -> bool:
        return self.status in ("queued", "running")


class RebuildActive(Exception):
    """The account already has a queued or running rebuild."""

    def __init__(self, job: RebuildJob) -> None:
        super().__init__(f"rebuild {job.job_id} is {job.status}")
        self.job = job


class RebuildStore(Protocol):
    def create(self, account_id: str, vector_profile: str) -> RebuildJob: ...

    def get(self, account_id: str, job_id: str) -> RebuildJob | None: ...

    def active(self, account_id: str) -> RebuildJob | None: ...

    def list(self, account_id: str, limit: int = 10) -> list[RebuildJob]: ...

    def last_swap(self, account_id: str) -> float: ...

    def mark_running(self, job_id: str) -> bool: ...

    def progress(self, job_id: str, done: int, total: int | None) -> None: ...

    def heartbeat(self, job_id: str) -> None: ...

    def finish(
        self, job_id: str, *, ok: bool, error: str | None = None, documents: int | None = None,
        reused_vectors: bool | None = None,
    ) -> None: ...

    def fail_stale(self, older_than_seconds: float, account_id: str | None = None) -> int: ...

    def acquire(self, account_id: str, holder: str, purpose: LeasePurpose, ttl_seconds: float) -> bool: ...

    def renew(self, account_id: str, holder: str, ttl_seconds: float) -> bool: ...

    def release(self, account_id: str, holder: str) -> None: ...

    def holder_purpose(self, account_id: str) -> str | None: ...


def new_holder() -> str:
    """A fresh lease holder token; one per acquisition, so a token is never shared between threads."""
    return secrets.token_hex(8)


def _at(value: float | None) -> datetime | None:
    return None if value is None else datetime.fromtimestamp(value, timezone.utc)


def _job(row: tuple) -> RebuildJob:  # type: ignore[type-arg]
    (job_id, account_id, profile, status, total, done, reused, error, created, started, finished) = row
    created_at = _at(created)
    assert created_at is not None
    return RebuildJob(
        job_id=job_id, account_id=account_id, vector_profile=profile, status=status, documents_total=total,
        documents_done=done, reused_vectors=None if reused is None else bool(reused), error=error,
        created_at=created_at, started_at=_at(started), finished_at=_at(finished),
    )


class SqliteRebuildStore:
    """Jobs and leases in SQLite. Each instance has one connection guarded by a lock; instances on the same file
    (other processes, or in tests a second instance) coordinate through SQLite's own write lock."""

    def __init__(self, path: str | Path, *, clock: Callable[[], float] = time.time) -> None:
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=10.0)
        self._db.executescript(_SCHEMA)
        self._lock = threading.Lock()
        self._clock = clock

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """A write transaction that takes SQLite's write lock up front, so a check and the write after it are atomic."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    # Jobs --------------------------------------------------------------------------------------------------------

    def create(self, account_id: str, vector_profile: str) -> RebuildJob:
        now = self._clock()
        job_id = f"rb-{secrets.token_hex(6)}"
        with self._write() as db:
            row = db.execute(
                f"SELECT {_COLUMNS} FROM rebuild_jobs WHERE account_id = ? AND status IN ('queued', 'running') "
                "ORDER BY created_at DESC LIMIT 1",
                (account_id,),
            ).fetchone()
            if row is not None:
                raise RebuildActive(_job(row))
            db.execute(
                "INSERT INTO rebuild_jobs (job_id, account_id, vector_profile, status, created_at, heartbeat_at) "
                "VALUES (?, ?, ?, 'queued', ?, ?)",
                (job_id, account_id, vector_profile, now, now),
            )
            db.execute(
                "DELETE FROM rebuild_jobs WHERE account_id = ? AND status IN ('succeeded', 'failed') AND job_id NOT IN "
                "(SELECT job_id FROM rebuild_jobs WHERE account_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?)",
                (account_id, account_id, KEEP_JOBS_PER_ACCOUNT),
            )
        created = self.get(account_id, job_id)
        if created is None:  # the insert was dropped: the account was deleted (see accounts.deletion)
            raise LookupError(f"account {account_id} no longer exists")
        return created

    def get(self, account_id: str, job_id: str) -> RebuildJob | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_COLUMNS} FROM rebuild_jobs WHERE account_id = ? AND job_id = ?", (account_id, job_id)
            ).fetchone()
        return None if row is None else _job(row)

    def active(self, account_id: str) -> RebuildJob | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_COLUMNS} FROM rebuild_jobs WHERE account_id = ? AND status IN ('queued', 'running') "
                "ORDER BY created_at DESC LIMIT 1",
                (account_id,),
            ).fetchone()
        return None if row is None else _job(row)

    def last_swap(self, account_id: str) -> float:
        """When the account's latest successful rebuild finished (epoch seconds), or 0. Every API process compares
        this with when it cached facts about the index, so a rebuild in one process reaches the others."""
        with self._lock:
            row = self._db.execute(
                "SELECT MAX(finished_at) FROM rebuild_jobs WHERE account_id = ? AND status = 'succeeded'", (account_id,)
            ).fetchone()
        return float(row[0]) if row and row[0] is not None else 0.0

    def list(self, account_id: str, limit: int = 10) -> list[RebuildJob]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_COLUMNS} FROM rebuild_jobs WHERE account_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (account_id, limit),
            ).fetchall()
        return [_job(row) for row in rows]

    def mark_running(self, job_id: str) -> bool:
        """True if the job was queued and is now running; False if it was already ended (for example interrupted)."""
        now = self._clock()
        with self._write() as db:
            changed = db.execute(
                "UPDATE rebuild_jobs SET status = 'running', started_at = ?, heartbeat_at = ? "
                "WHERE job_id = ? AND status = 'queued'",
                (now, now, job_id),
            ).rowcount
        return changed == 1

    def progress(self, job_id: str, done: int, total: int | None) -> None:
        with self._write() as db:
            db.execute(
                "UPDATE rebuild_jobs SET documents_done = ?, documents_total = COALESCE(?, documents_total), "
                "heartbeat_at = ? WHERE job_id = ? AND status = 'running'",
                (done, total, self._clock(), job_id),
            )

    def heartbeat(self, job_id: str) -> None:
        with self._write() as db:
            db.execute(
                "UPDATE rebuild_jobs SET heartbeat_at = ? WHERE job_id = ? AND status = 'running'",
                (self._clock(), job_id),
            )

    def finish(
        self, job_id: str, *, ok: bool, error: str | None = None, documents: int | None = None,
        reused_vectors: bool | None = None,
    ) -> None:
        now = self._clock()
        with self._write() as db:
            db.execute(
                "UPDATE rebuild_jobs SET status = ?, error = ?, finished_at = ?, heartbeat_at = ?, "
                "documents_done = COALESCE(?, documents_done), "
                "documents_total = CASE WHEN ? IS NULL THEN documents_total ELSE ? END, "
                "reused_vectors = ? WHERE job_id = ? AND status IN ('queued', 'running')",
                ("succeeded" if ok else "failed", error, now, now, documents, documents, documents,
                 None if reused_vectors is None else int(reused_vectors), job_id),
            )

    def fail_stale(self, older_than_seconds: float, account_id: str | None = None) -> int:
        """Fail running jobs whose heartbeat, and queued jobs whose creation, is older than the cutoff: their
        process is gone. Only ``account_id``'s jobs when given. Returns how many were failed."""
        now = self._clock()
        cutoff = now - older_than_seconds
        scope, args = ("", ()) if account_id is None else (" AND account_id = ?", (account_id,))
        with self._write() as db:
            return db.execute(
                "UPDATE rebuild_jobs SET status = 'failed', error = ?, finished_at = ? WHERE "
                f"((status = 'running' AND heartbeat_at < ?) OR (status = 'queued' AND created_at < ?)){scope}",
                (INTERRUPTED, now, cutoff, cutoff, *args),
            ).rowcount

    # Leases ------------------------------------------------------------------------------------------------------

    def acquire(self, account_id: str, holder: str, purpose: LeasePurpose, ttl_seconds: float) -> bool:
        """Take the account's lease if it is free, expired or already ours. Atomic across processes."""
        now = self._clock()
        with self._write() as db:
            row = db.execute(
                "SELECT holder, expires_at FROM account_leases WHERE account_id = ?", (account_id,)
            ).fetchone()
            if row is not None and row[0] != holder and row[1] > now:
                return False
            db.execute(
                "INSERT INTO account_leases (account_id, holder, purpose, expires_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(account_id) DO UPDATE SET holder = excluded.holder, purpose = excluded.purpose, "
                "expires_at = excluded.expires_at",
                (account_id, holder, purpose, now + ttl_seconds),
            )
        return True

    def renew(self, account_id: str, holder: str, ttl_seconds: float) -> bool:
        """Extend a lease we still hold. False if another holder has taken over."""
        with self._write() as db:
            return db.execute(
                "UPDATE account_leases SET expires_at = ? WHERE account_id = ? AND holder = ?",
                (self._clock() + ttl_seconds, account_id, holder),
            ).rowcount == 1

    def release(self, account_id: str, holder: str) -> None:
        with self._write() as db:
            db.execute("DELETE FROM account_leases WHERE account_id = ? AND holder = ?", (account_id, holder))

    def holder_purpose(self, account_id: str) -> str | None:
        with self._lock:
            row = self._db.execute(
                "SELECT purpose FROM account_leases WHERE account_id = ? AND expires_at > ?",
                (account_id, self._clock()),
            ).fetchone()
        return None if row is None else str(row[0])
