"""Whether the accounts database is reachable, as last observed by any caller in this process."""

from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)


class DatabaseHealth:
    def __init__(self, clock=time.monotonic) -> None:  # type: ignore[no-untyped-def]
        self._clock = clock
        self._lock = threading.Lock()
        self._up = True
        self._last_ok: float | None = None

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
