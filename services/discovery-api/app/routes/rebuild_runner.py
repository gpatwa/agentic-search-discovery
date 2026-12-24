"""Runs index rebuilds in the background: one job per account, a lease so writes wait for it, progress as it goes.

The runner knows nothing about OpenSearch: it is given ``run(job, progress, before_swap)`` that does the rebuild and
returns the result (or None when there was nothing to rebuild), and optionally ``cleanup(job)`` that removes indexes the
account no longer uses, called under the lease before a run and after one that failed or was cancelled, never once the
lease is lost. A cancel request stops the job at the next ``progress`` or at ``before_swap``. The runner records the
job's life in the store, holds the account's lease while ``run`` works, keeps the lease and the job heartbeat alive from
a timer thread, and turns any other exception into a failed job with a short message. The runner is also an owner: it
records itself in the store at start and again every lease period, and stamps its queued jobs with its id. A job whose
process died is ended by ``RebuildStore.fail_stale``: a running job when its heartbeat stops, a queued job when its owner
has not been seen for the cutoff. The sweep runs for every account when an API process starts, and for one account before
each new rebuild or cancel of it, so a dead job never blocks the account for longer than the stale cutoff, and a job that
waits long behind others in a live process is left alone. ``shutdown`` removes the owner; jobs still queued are left for
the sweep.
"""

from __future__ import annotations

import logging
import secrets
import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import Executor, Future, ThreadPoolExecutor, wait
from typing import Protocol

from app.accounts import RebuildJob, RebuildStore, new_holder

logger = logging.getLogger(__name__)

MAX_ERROR_CHARS = 300
BUSY_WAIT_SECONDS = 30.0
BUSY_POLL_SECONDS = 0.05

Progress = Callable[[int, int], None]
BeforeSwap = Callable[[], None]


class RebuildResult(Protocol):
    documents: int
    reused_vectors: bool | None  # None: not a plain copy (a catalogue sync commit)


class RebuildInterrupted(RuntimeError):
    """The job lost its lease (another holder took over after it expired), so it must stop."""


class RebuildCancelled(RuntimeError):
    """The job was cancelled, so it must stop."""


def safe_error(exc: BaseException) -> str:
    """The exception type and message, bounded. OpenSearch and embedding errors carry no credentials by design."""
    return f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS]


class RebuildRunner:
    def __init__(
        self,
        store: RebuildStore,
        run: Callable[[RebuildJob, Progress, BeforeSwap], RebuildResult | None],
        cleanup: Callable[[RebuildJob], None] | None = None,
        *,
        lease_seconds: float = 60.0,
        workers: int = 1,
        executor: Executor | None = None,
        sleep: Callable[[float], None] = time.sleep,
        busy_wait_seconds: float = BUSY_WAIT_SECONDS,
        busy_poll_seconds: float = BUSY_POLL_SECONDS,
        owner_id: str | None = None,
    ) -> None:
        self._store = store
        self.owner_id = owner_id or secrets.token_hex(8)
        self.host = socket.gethostname()
        self._run = run
        self._cleanup = cleanup
        self._lease = lease_seconds
        self._executor = executor or ThreadPoolExecutor(max_workers=workers, thread_name_prefix="rebuild")
        self._sleep = sleep
        self._busy_wait = busy_wait_seconds
        self._busy_poll = busy_poll_seconds
        self._futures: list[Future[None]] = []
        self._futures_lock = threading.Lock()
        self._stop_beating = threading.Event()
        self.beat()
        self._beater = threading.Thread(target=self._beat_loop, daemon=True, name="rebuild-owner")
        self._beater.start()

    @property
    def stale_after(self) -> float:
        """A running job with no heartbeat for this long, or a queued job whose owner has not been seen for this long,
        belongs to a dead process."""
        return 3 * self._lease

    def submit(self, account_id: str, vector_profile: str, *, sync_id: str | None = None) -> RebuildJob:
        """Queue a rebuild and run it. Raises ``RebuildActive`` (with the running job) if the account has one."""
        job = self.queue(account_id, vector_profile, sync_id=sync_id)
        self.start(job)
        return job

    def queue(self, account_id: str, vector_profile: str, *, sync_id: str | None = None) -> RebuildJob:
        """Record the job without running it yet, so the caller can let go of what the job will need. ``start`` it."""
        self._store.fail_stale(self.stale_after, account_id)
        return self._store.create(account_id, vector_profile, self.owner_id, sync_id=sync_id)

    def start(self, job: RebuildJob) -> None:
        future = self._executor.submit(self._work, job)
        with self._futures_lock:
            self._futures = [f for f in self._futures if not f.done()] + [future]

    def cancel(self, account_id: str, job_id: str) -> RebuildJob | None:
        """Ask for the job to be cancelled and return it as it is afterwards; None if the account has no such job. A
        dead process's job is ended first, so it is not left waiting to stop."""
        self._store.fail_stale(self.stale_after, account_id)
        return self._store.request_cancel(account_id, job_id)

    def wait(self, timeout: float | None = None) -> bool:
        """Block until the jobs submitted so far have ended. True if all did within ``timeout``."""
        with self._futures_lock:
            pending = list(self._futures)
        _, not_done = wait(pending, timeout=timeout)
        return not not_done

    def beat(self) -> None:
        """Tell the store this process is alive (one touch of its owner row)."""
        self._store.touch_owner(self.owner_id, self.host)

    def _beat_loop(self) -> None:
        interval = max(self._lease, 0.01)
        while not self._stop_beating.wait(interval):
            try:
                self.beat()
            except Exception:  # noqa: BLE001 - a transient database error must not kill the owner heartbeat
                logger.warning("rebuild owner heartbeat failed", exc_info=True)

    def shutdown(self, *, wait_for_jobs: bool = False) -> None:
        self._executor.shutdown(wait=wait_for_jobs, cancel_futures=not wait_for_jobs)
        self._stop_beating.set()
        self._beater.join(timeout=5)
        try:
            self._store.remove_owner(self.owner_id)
        except Exception:  # noqa: BLE001
            logger.warning("rebuild owner could not be removed", exc_info=True)

    # The job ----------------------------------------------------------------------------------------------------

    def _work(self, job: RebuildJob) -> None:
        try:
            if not self._store.mark_running(job.job_id):
                return  # already ended, for example interrupted by a restart sweep
            holder = new_holder()
            if not self._lease_when_free(job, holder):
                cancelled = self._store.cancel_requested(job.job_id)
                self._store.finish(job.job_id, ok=False, error=None if cancelled else "account busy", cancelled=cancelled)
                return
            lost = threading.Event()
            stop = threading.Event()
            beat = threading.Thread(target=self._keep_alive, args=(job, holder, stop, lost), daemon=True)
            beat.start()

            def progress(done: int, total: int) -> None:
                if lost.is_set():
                    raise RebuildInterrupted("the account lease was lost")
                if self._store.cancel_requested(job.job_id):
                    raise RebuildCancelled("the rebuild was cancelled")
                self._store.progress(job.job_id, done, total)

            def before_swap() -> None:
                if lost.is_set() or not self._store.renew(job.account_id, holder, self._lease):
                    lost.set()
                    raise RebuildInterrupted("the account lease was lost")
                if not self._store.begin_swap(job.job_id):
                    raise RebuildCancelled("the rebuild was cancelled")

            result: RebuildResult | None = None
            try:
                cancelled = self._store.cancel_requested(job.job_id)  # asked for while waiting for the lease
                if not cancelled:
                    self._clean(job)
                    try:
                        result = self._run(job, progress, before_swap)
                        if lost.is_set():
                            raise RebuildInterrupted("the account lease was lost")
                    except BaseException:
                        # Only under a lease still ours: another holder may own a fresh index by now.
                        # Never once the swap was sent: it may have been applied, so the old index may be unused yet
                        # still be all the account has if the new one is in doubt.
                        if not lost.is_set() and not self._swap_started(job) and self._still_ours(job, holder):
                            self._clean(job)
                        raise
                    cancelled = result is None and self._store.cancel_requested(job.job_id)
            finally:
                stop.set()
                beat.join(timeout=5)
                self._store.release(job.account_id, holder)
            if cancelled:
                self._store.finish(job.job_id, ok=False, cancelled=True)
                return
            self._store.finish(
                job.job_id, ok=True, documents=0 if result is None else result.documents,
                reused_vectors=None if result is None else result.reused_vectors,
            )
        except RebuildCancelled:
            logger.info("rebuild %s cancelled", job.job_id)
            try:
                self._store.finish(job.job_id, ok=False, cancelled=True)
            except Exception:  # noqa: BLE001
                logger.exception("rebuild %s could not be marked cancelled", job.job_id)
        except Exception as exc:  # noqa: BLE001 - a job must always end in a recorded state
            logger.warning("rebuild %s failed: %s", job.job_id, safe_error(exc))
            try:
                self._store.finish(job.job_id, ok=False, error=safe_error(exc))
            except Exception:  # noqa: BLE001
                logger.exception("rebuild %s could not be marked failed", job.job_id)

    def _clean(self, job: RebuildJob) -> None:
        """Best effort: a failure here is logged and never replaces the job's own outcome."""
        if self._cleanup is None:
            return
        try:
            self._cleanup(job)
        except Exception as exc:  # noqa: BLE001 - the scheduled sweep removes what is left
            logger.warning("rebuild %s clean-up failed: %s", job.job_id, safe_error(exc))

    def _swap_started(self, job: RebuildJob) -> bool:
        try:
            current = self._store.get(job.account_id, job.job_id)
        except Exception as exc:  # noqa: BLE001 - if we cannot tell, do not clean up
            logger.warning("rebuild %s state not read: %s", job.job_id, safe_error(exc))
            return True
        return current is None or current.swapping

    def _still_ours(self, job: RebuildJob, holder: str) -> bool:
        try:
            return self._store.renew(job.account_id, holder, self._lease)
        except Exception as exc:  # noqa: BLE001 - if we cannot tell, do not clean up
            logger.warning("rebuild %s lease not renewed: %s", job.job_id, safe_error(exc))
            return False

    def _lease_when_free(self, job: RebuildJob, holder: str) -> bool:
        """Take the account lease, waiting for an in-flight write to finish."""
        waited = 0.0
        while not self._store.acquire(job.account_id, holder, "rebuild", self._lease):
            if waited >= self._busy_wait:
                return False
            self._sleep(self._busy_poll)
            waited += self._busy_poll
        return True

    def _keep_alive(self, job: RebuildJob, holder: str, stop: threading.Event, lost: threading.Event) -> None:
        interval = max(self._lease / 3, 0.01)
        while not stop.wait(interval):
            try:
                if not self._store.renew(job.account_id, holder, self._lease):
                    lost.set()
                    return
                self._store.heartbeat(job.job_id)
            except Exception:  # noqa: BLE001 - a transient database error must not kill the heartbeat
                logger.warning("rebuild %s heartbeat failed", job.job_id, exc_info=True)
