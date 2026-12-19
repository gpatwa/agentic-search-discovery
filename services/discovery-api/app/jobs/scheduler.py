"""Runs offline jobs per account in the background of an API process on the control plane, never the data plane.

A ``Job`` names the accounts it may run for, how to run it for one account, and when it is next due after a run. The
scheduler's loop wakes every ``tick_seconds``, asks the run store which accounts are due, and runs at most
``accounts_per_tick`` of them, one at a time, on its own single worker thread: a tick never runs two jobs at once, and
nothing it does is on a request's path. ``request_now`` runs one account's job at once (a merchant's "Refresh now"),
on the same worker, and does nothing while a run already holds the account.

Each run claims the account's row in the run store first (``app/jobs/runs.py``), so with several control-plane hosts
only one runs a given account per period, and renews that lease while it works through ``keep_alive``. A run that
loses its lease stops (``LeaseLost``) without writing. Any exception ends the run as failed and is logged by type only:
a job's own data (query text, for example) never reaches the log. A job with ``interval_seconds == 0`` is never
scheduled, though ``request_now`` still runs it.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from dataclasses import dataclass, field

from app.jobs.runs import JobRunStore

logger = logging.getLogger(__name__)

KeepAlive = Callable[[], None]


class LeaseLost(RuntimeError):
    """Another run took the account over (ours had expired), so this one must stop without writing."""


@dataclass(frozen=True)
class Outcome:
    output_count: int  # what the run produced (stored completions, say); 0 marks the account as having nothing yet
    result: Mapping[str, int] = field(default_factory=dict)  # counts only


@dataclass(frozen=True)
class Job:
    name: str
    interval_seconds: float  # how often each account runs; 0 turns the schedule off
    accounts: Callable[[], Sequence[str]]  # the accounts a tick considers
    run: Callable[[str, KeepAlive], Outcome]  # one account; calls keep_alive often
    lease_seconds: float = 300.0
    retry_seconds: float = 3600.0  # after a failure
    empty_seconds: float = 3600.0  # after a run that produced nothing: check again sooner, so a new account is fresh

    def next_due_in(self, outcome: Outcome | None) -> float:
        """Seconds until the account is due again: the interval after a run with output, else the shorter wait."""
        interval = self.interval_seconds or 86400.0
        if outcome is None:
            return min(interval, self.retry_seconds)
        return interval if outcome.output_count > 0 else min(interval, self.empty_seconds)


class _Lease:
    """Renews the run's lease every third of its length, from inside the run's own calls to ``keep_alive``."""

    def __init__(self, store: JobRunStore, job: Job, account_id: str, holder: str, clock: Callable[[], float]) -> None:
        self._store, self._job, self._account, self._holder, self._clock = store, job, account_id, holder, clock
        self._renewed = clock()

    def __call__(self) -> None:
        if self._clock() - self._renewed < self._job.lease_seconds / 3:
            return
        if not self._store.renew(self._job.name, self._account, self._holder, self._job.lease_seconds):
            raise LeaseLost(self._job.name)
        self._renewed = self._clock()


class JobScheduler:
    def __init__(
        self,
        store: JobRunStore,
        jobs: Sequence[Job],
        *,
        tick_seconds: float = 60.0,
        accounts_per_tick: int = 20,
        executor: Executor | None = None,
        clock: Callable[[], float] = time.monotonic,
        holder_prefix: str | None = None,
    ) -> None:
        self._store = store
        self.jobs = {job.name: job for job in jobs}
        self._tick = tick_seconds
        self._per_tick = accounts_per_tick
        self._executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="jobs")
        self._clock = clock
        self._prefix = holder_prefix or secrets.token_hex(6)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pending: Future[None] | None = None

    @property
    def scheduled(self) -> bool:
        """Some job runs on a schedule (else the loop is not started)."""
        return any(job.interval_seconds > 0 for job in self.jobs.values())

    def _holder(self) -> str:
        return f"{self._prefix}-{secrets.token_hex(4)}"

    # One run ----------------------------------------------------------------------------------------------------

    def _run_claimed(self, job: Job, account_id: str, holder: str) -> bool:
        """Run a job we hold the claim for and record how it ended. True when it succeeded."""
        keep_alive = _Lease(self._store, job, account_id, holder, self._clock)
        try:
            outcome = job.run(account_id, keep_alive)
        except Exception as exc:  # noqa: BLE001 - a run must always end in a recorded state; log the type only
            logger.warning("job %s failed for account %s: %s", job.name, account_id, type(exc).__name__)
            try:
                self._store.finish(
                    job.name, account_id, holder, ok=False, next_due_in=job.next_due_in(None),
                    error=type(exc).__name__,
                )
            except Exception as record_exc:  # noqa: BLE001 - the lease expires and the next claim takes over
                logger.warning("job %s could not record a failure: %s", job.name, type(record_exc).__name__)
            return False
        try:
            self._store.finish(
                job.name, account_id, holder, ok=True, next_due_in=job.next_due_in(outcome),
                output_count=outcome.output_count, result=outcome.result,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("job %s could not record a success: %s", job.name, type(exc).__name__)
        return True

    def run_account(self, name: str, account_id: str, *, trigger: str, force: bool = False) -> bool | None:
        """Claim and run one account's job here, now. None when it was not claimed (running elsewhere, not due)."""
        job = self.jobs[name]
        holder = self._holder()
        if not self._store.claim(name, account_id, holder, job.lease_seconds, trigger=trigger, force=force):
            return None
        return self._run_claimed(job, account_id, holder)

    def request_now(self, name: str, account_id: str) -> bool:
        """Run the account's job soon on the worker, whether due or not. False when a run already holds it."""
        job = self.jobs[name]
        holder = self._holder()
        if not self._store.claim(name, account_id, holder, job.lease_seconds, trigger="manual", force=True):
            return False
        self._executor.submit(self._run_claimed, job, account_id, holder)
        return True

    # The schedule -----------------------------------------------------------------------------------------------

    def tick(self) -> int:
        """Run each scheduled job for up to ``accounts_per_tick`` due accounts, one at a time. Returns runs made."""
        runs = 0
        for job in self.jobs.values():
            if job.interval_seconds <= 0 or self._stop.is_set():
                continue
            try:
                due = self._store.due(job.name, job.accounts(), self._per_tick)
            except Exception as exc:  # noqa: BLE001 - the database may be away; try again next tick
                logger.warning("job %s could not list due accounts: %s", job.name, type(exc).__name__)
                continue
            for account_id in due:
                if self._stop.is_set():
                    break
                try:
                    if self.run_account(job.name, account_id, trigger="schedule") is not None:
                        runs += 1
                except Exception as exc:  # noqa: BLE001 - the claim itself failed; try again next tick
                    logger.warning("job %s could not claim an account: %s", job.name, type(exc).__name__)
        return runs

    def _loop(self) -> None:
        while not self._stop.wait(self._tick):
            if self._pending is not None and not self._pending.done():
                continue  # the last tick (or a manual run) is still working
            try:
                self._pending = self._executor.submit(self.tick)
            except RuntimeError:  # the executor was shut down
                return

    def start(self) -> None:
        """Start the loop (the first tick comes one ``tick_seconds`` after start, not during start-up)."""
        if self._thread is not None or not self.scheduled:
            return
        self._thread = threading.Thread(target=self._loop, name="job-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop scheduling. A run in progress is not waited for: its lease expires and the next claim takes over."""
        self._stop.set()
        self._executor.shutdown(wait=False, cancel_futures=True)
        if self._thread is not None:
            self._thread.join(timeout=5)
