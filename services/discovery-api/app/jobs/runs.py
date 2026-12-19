"""The last run of each scheduled job for each account, in SQLite or Postgres like the other stores.

The row is also the lease. ``claim`` is one statement, so it is atomic across processes and hosts: it takes the row
only when no live run holds it (status not 'running', or its lease has expired) and the job is due for the account
(``next_due_at`` has passed) unless ``force``. A run renews its lease while it works; a run whose process died stops
renewing, and the next claim after the expiry takes over, so a crash never blocks an account for longer than a lease.
Only counts are stored (``result`` is a JSON object of integers) and an error is an exception type name.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from app.storage import SqliteDatabase, SqlStore
from app.storage.database import Database, Session

RunStatus = Literal["running", "succeeded", "failed"]

# SQLite's schema. Postgres has its own in app/storage/migrations/0005_job_runs.sql; change both together.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_runs (
    job TEXT NOT NULL,
    account_id TEXT NOT NULL,
    status TEXT NOT NULL,
    holder TEXT,
    lease_expires_at REAL NOT NULL DEFAULT 0,
    started_at REAL,
    finished_at REAL,
    last_success_at REAL,
    next_due_at REAL NOT NULL DEFAULT 0,
    run_trigger TEXT,
    output_count INTEGER NOT NULL DEFAULT 0,
    result TEXT,
    error TEXT,
    PRIMARY KEY (job, account_id)
);
"""

_COLUMNS = (
    "account_id, status, holder, lease_expires_at, started_at, finished_at, last_success_at, next_due_at, "
    "run_trigger, output_count, result, error"
)
_CHUNK = 500


@dataclass(frozen=True)
class JobRun:
    account_id: str
    status: RunStatus
    holder: str | None
    lease_expires_at: float
    started_at: float | None
    finished_at: float | None
    last_success_at: float | None
    next_due_at: float
    trigger: str | None
    output_count: int
    result: Mapping[str, int] | None  # counts of the last successful run
    error: str | None  # exception type of the last failed run

    def live(self, now: float) -> bool:
        """A run holds the row now."""
        return self.status == "running" and self.lease_expires_at > now


class JobRunStore(Protocol):
    def now(self) -> float: ...

    def claim(
        self, job: str, account_id: str, holder: str, lease_seconds: float, *, trigger: str, force: bool = False
    ) -> bool: ...

    def renew(self, job: str, account_id: str, holder: str, lease_seconds: float) -> bool: ...

    def finish(
        self, job: str, account_id: str, holder: str, *, ok: bool, next_due_in: float, output_count: int = 0,
        result: Mapping[str, int] | None = None, error: str | None = None,
    ) -> bool: ...

    def get(self, job: str, account_id: str) -> JobRun | None: ...

    def due(self, job: str, account_ids: Sequence[str], limit: int) -> list[str]: ...

    def accounts_with_output(self, job: str) -> list[str]: ...


def _run(row: Sequence[object]) -> JobRun:
    return JobRun(
        account_id=str(row[0]), status=row[1],  # type: ignore[arg-type]
        holder=None if row[2] is None else str(row[2]), lease_expires_at=float(row[3]),  # type: ignore[arg-type]
        started_at=None if row[4] is None else float(row[4]),  # type: ignore[arg-type]
        finished_at=None if row[5] is None else float(row[5]),  # type: ignore[arg-type]
        last_success_at=None if row[6] is None else float(row[6]),  # type: ignore[arg-type]
        next_due_at=float(row[7]),  # type: ignore[arg-type]
        trigger=None if row[8] is None else str(row[8]), output_count=int(row[9]),  # type: ignore[call-overload]
        result=None if row[10] is None else {str(k): int(v) for k, v in json.loads(str(row[10])).items()},
        error=None if row[11] is None else str(row[11]),
    )


class SqlJobRunStore(SqlStore):
    """The store's queries, for any ``Database``. Without a ``clock``, the database's own (shared by every host)."""

    def __init__(self, db: Database, *, clock: Callable[[], float] | None = None, owns_db: bool = False) -> None:
        super().__init__(db, owns_db=owns_db)
        self._clock = clock

    def _now(self, session: Session) -> float:
        return session.now() if self._clock is None else self._clock()

    def now(self) -> float:
        with self._db.session() as db:
            return self._now(db)

    def claim(
        self, job: str, account_id: str, holder: str, lease_seconds: float, *, trigger: str, force: bool = False
    ) -> bool:
        """Take the row for a run. False when a live run holds it, the job is not due yet (unless ``force``), or the
        account does not exist (the account guard drops the insert)."""
        with self._db.session() as db:
            now = self._now(db)
            return db.execute(
                "INSERT INTO job_runs (job, account_id, status, holder, lease_expires_at, started_at, run_trigger) "
                "VALUES (?, ?, 'running', ?, ?, ?, ?) "
                "ON CONFLICT (job, account_id) DO UPDATE SET status = 'running', holder = excluded.holder, "
                "lease_expires_at = excluded.lease_expires_at, started_at = excluded.started_at, "
                "run_trigger = excluded.run_trigger "
                "WHERE (job_runs.status <> 'running' OR job_runs.lease_expires_at <= ?) "
                "AND (? = 1 OR job_runs.next_due_at <= ?)",
                (job, account_id, holder, now + lease_seconds, now, trigger, now, 1 if force else 0, now),
            ).rowcount == 1

    def renew(self, job: str, account_id: str, holder: str, lease_seconds: float) -> bool:
        """Extend our lease. False when another run has taken the row over (ours had expired)."""
        with self._db.session() as db:
            return db.execute(
                "UPDATE job_runs SET lease_expires_at = ? WHERE job = ? AND account_id = ? AND holder = ? "
                "AND status = 'running'",
                (self._now(db) + lease_seconds, job, account_id, holder),
            ).rowcount == 1

    def finish(
        self, job: str, account_id: str, holder: str, *, ok: bool, next_due_in: float, output_count: int = 0,
        result: Mapping[str, int] | None = None, error: str | None = None,
    ) -> bool:
        """Record the end of our run and when the job is next due. A failure keeps the last success's counts."""
        with self._db.session() as db:
            now = self._now(db)
            if ok:
                return db.execute(
                    "UPDATE job_runs SET status = 'succeeded', holder = NULL, lease_expires_at = 0, finished_at = ?, "
                    "last_success_at = ?, next_due_at = ?, output_count = ?, result = ?, error = NULL "
                    "WHERE job = ? AND account_id = ? AND holder = ? AND status = 'running'",
                    (now, now, now + next_due_in, output_count, json.dumps(dict(result or {}), sort_keys=True),
                     job, account_id, holder),
                ).rowcount == 1
            return db.execute(
                "UPDATE job_runs SET status = 'failed', holder = NULL, lease_expires_at = 0, finished_at = ?, "
                "next_due_at = ?, error = ? WHERE job = ? AND account_id = ? AND holder = ? AND status = 'running'",
                (now, now + next_due_in, (error or "Error")[:100], job, account_id, holder),
            ).rowcount == 1

    def get(self, job: str, account_id: str) -> JobRun | None:
        row = self._db.execute(
            f"SELECT {_COLUMNS} FROM job_runs WHERE job = ? AND account_id = ?", (job, account_id)
        ).first
        return _run(row) if row else None

    def due(self, job: str, account_ids: Sequence[str], limit: int) -> list[str]:
        """Up to ``limit`` of ``account_ids`` the job is due for: never run first, then the longest overdue."""
        ids = list(dict.fromkeys(account_ids))
        with self._db.session() as db:
            now = self._now(db)
            runs: dict[str, JobRun] = {}
            for start in range(0, len(ids), _CHUNK):
                chunk = ids[start:start + _CHUNK]
                marks = ", ".join("?" for _ in chunk)
                for row in db.execute(
                    f"SELECT {_COLUMNS} FROM job_runs WHERE job = ? AND account_id IN ({marks})", (job, *chunk)
                ).rows:
                    run = _run(row)
                    runs[run.account_id] = run
        due = [
            (runs[a].next_due_at if a in runs else float("-inf"), a) for a in ids
            if a not in runs or (not runs[a].live(now) and runs[a].next_due_at <= now)
        ]
        return [account_id for _, account_id in sorted(due)[:limit]]

    def accounts_with_output(self, job: str) -> list[str]:
        """Accounts whose last successful run produced something, so it is kept fresh (or cleared) later."""
        return [row[0] for row in self._db.execute(
            "SELECT account_id FROM job_runs WHERE job = ? AND output_count > 0 ORDER BY account_id", (job,)
        ).rows]


class SqliteJobRunStore(SqlJobRunStore):
    def __init__(self, path: str | Path, *, clock: Callable[[], float] = time.time) -> None:
        db = SqliteDatabase(path)
        db.script(_SCHEMA)
        super().__init__(db, clock=clock, owns_db=True)
