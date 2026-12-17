"""Whether the accounts database is reachable, as last observed by any caller in this process, and a deadline for the
data plane's database calls.

A database that refuses connections fails fast, but one that stops answering (a network partition, a frozen host)
would hold a search for as long as the driver waits. ``call`` runs the database call on a small pool of daemon threads
and gives up after ``deadline_seconds``: the caller then serves from its cache and the database is marked down. A call
that gave up keeps its thread until the database answers; while the database is marked down, no new calls are made
from the request path (only the poller probes), so at most a few threads wait.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_DEADLINE_SECONDS = 2.0
_WORKERS = 16


class DatabaseTimeout(TimeoutError):
    """The database did not answer within the deadline."""


class DatabaseHealth:
    def __init__(self, clock=time.monotonic, *, deadline_seconds: float = DEFAULT_DEADLINE_SECONDS) -> None:  # type: ignore[no-untyped-def]
        self._clock = clock
        self.deadline_seconds = deadline_seconds
        self._lock = threading.Lock()
        self._up = True
        self._last_ok: float | None = None
        self._calls: queue.SimpleQueue[tuple[Callable[[], Any], Future]] = queue.SimpleQueue()
        self._workers: list[threading.Thread] = []

    @property
    def up(self) -> bool:
        with self._lock:
            return self._up

    @property
    def last_ok(self) -> float | None:
        """Monotonic time of the last success, or None before any."""
        with self._lock:
            return self._last_ok

    def failed(self, exc: BaseException) -> None:
        """Mark the database down. Logs once per outage, and only the exception's type: its message may hold
        connection details."""
        with self._lock:
            was_up, self._up = self._up, False
        if was_up:
            logger.warning("database unreachable, serving from the last known configuration: %s", type(exc).__name__)

    def succeeded(self) -> None:
        with self._lock:
            was_down, self._up = not self._up, True
            self._last_ok = self._clock()
        if was_down:
            logger.info("database reachable again")

    def call(self, fn: Callable[[], T]) -> T:
        """``fn()`` with the deadline; raises DatabaseTimeout when it does not finish in time."""
        future: Future = Future()
        self._ensure_workers()
        self._calls.put((fn, future))
        try:
            return future.result(timeout=self.deadline_seconds)
        except FutureTimeout:
            raise DatabaseTimeout(f"no answer within {self.deadline_seconds} s") from None

    def _ensure_workers(self) -> None:
        with self._lock:
            if self._workers:
                return
            for index in range(_WORKERS):
                worker = threading.Thread(target=self._work, name=f"db-deadline-{index}", daemon=True)
                worker.start()
                self._workers.append(worker)

    def _work(self) -> None:
        while True:
            fn, future = self._calls.get()
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(fn())
            except BaseException as exc:  # noqa: BLE001 - handed to the caller
                future.set_exception(exc)
