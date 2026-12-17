"""Write-behind for the data plane: query-log and event writes go through a bounded queue and one background thread.

Search and the events route never wait for the database. When the queue is full (or the writer is closing) a write is
dropped and counted, never blocked on. Log lines carry exception type names only, never messages.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any

from app.analytics import EventInput, SearchEvent

logger = logging.getLogger(__name__)

_POLL = 0.1


class BackgroundWriter:
    def __init__(
        self, query_log: Any, usage: Any, *, capacity: int, retries: int = 3, backoff: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._log = query_log
        self._usage = usage
        self._retries = max(1, retries)
        self._backoff = backoff
        self._sleep = sleep
        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=capacity)
        self._stop = threading.Event()
        self._closing = False
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._counts = {"dropped": 0, "failed": 0, "written": 0, "rejected": 0}

    def _add(self, name: str, amount: int) -> None:
        with self._lock:
            self._counts[name] += amount

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="write-behind", daemon=True)
        self._thread.start()

    def _put(self, item: tuple[str, Any], weight: int) -> bool:
        if self._closing:
            self._add("dropped", weight)
            return False
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            self._add("dropped", weight)
            return False
        return True

    def submit_search(self, event: SearchEvent) -> bool:
        return self._put(("search", event), 1)

    def submit_events(self, account_id: str, events: Sequence[EventInput]) -> bool:
        return self._put(("events", (account_id, tuple(events))), len(events))

    def _run(self) -> None:
        while True:
            try:
                item = self._queue.get(timeout=_POLL)
            except queue.Empty:
                if self._stop.is_set():
                    return
                continue
            try:
                self._handle(item)
            except Exception as exc:  # noqa: BLE001 - the loop must survive anything
                logger.warning("write-behind item failed: %s", type(exc).__name__)

    def _handle(self, item: tuple[str, Any]) -> None:
        kind, payload = item
        weight = 1 if kind == "search" else len(payload[1])
        for attempt in range(self._retries):
            try:
                if kind == "search":
                    self._log.record(payload)
                else:
                    account_id, events = payload
                    result = self._log.record_events(account_id, events)
            except Exception as exc:  # noqa: BLE001
                if attempt + 1 < self._retries:
                    self._sleep(self._backoff * 2**attempt)
                    continue
                self._add("failed", weight)
                logger.warning("write-behind gave up after %d attempts: %s", self._retries, type(exc).__name__)
                return
            self._add("written", weight)
            if kind == "events":
                self._add("rejected", result.duplicates + len(result.rejected))
                if self._usage is not None and result.accepted:
                    try:  # the events are stored: a counter failure must not repeat the batch
                        self._usage.record_events(account_id, result.accepted)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("event usage was not counted: %s", type(exc).__name__)
            return

    def close(self, timeout: float = 5.0) -> None:
        self._closing = True
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
        left = 0
        while True:
            try:
                kind, payload = self._queue.get_nowait()
            except queue.Empty:
                break
            left += 1 if kind == "search" else len(payload[1])
        if left:
            self._add("dropped", left)
            logger.warning("write-behind closed with %d writes unwritten", left)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {"queued": self._queue.qsize(), **self._counts}
