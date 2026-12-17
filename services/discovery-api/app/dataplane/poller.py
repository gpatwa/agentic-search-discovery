"""The data plane's background tick: refresh the config snapshot and look for a live control plane."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import Future

from app.accounts.rebuilds import RebuildStore
from app.dataplane.health import DatabaseHealth, DatabaseTimeout
from app.dataplane.snapshot import ConfigSnapshot

logger = logging.getLogger(__name__)


class Poller:
    def __init__(
        self, snapshot: ConfigSnapshot, rebuilds: RebuildStore, health: DatabaseHealth, *, interval: float,
        control_stale_seconds: float,
    ) -> None:
        self._snapshot = snapshot
        self._rebuilds = rebuilds
        self._health = health
        self._interval = interval
        self._control_stale = control_stale_seconds
        self._control_seen: bool | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pending: Future | None = None

    def tick(self) -> None:
        if not self._snapshot.refresh():
            return
        # Also the probe that notices the database coming back when no account is cached yet.
        try:
            self._control_seen = self._rebuilds.control_seen_within(self._control_stale)
        except Exception as exc:  # noqa: BLE001
            self._health.failed(exc)
        else:
            self._health.succeeded()

    def _guarded_tick(self) -> None:
        """One tick on its own daemon thread, waited for up to the database deadline. A database that stops answering
        would otherwise hold the poller forever, and the data plane would never be marked down. While a tick is still
        stuck, no new one starts."""
        if self._pending is not None and not self._pending.done():
            self._health.failed(DatabaseTimeout("the previous poll has not finished"))
            return
        future: Future = Future()
        self._pending = future

        def run() -> None:
            try:
                self.tick()
            except BaseException as exc:  # noqa: BLE001
                future.set_exception(exc)
            else:
                future.set_result(None)

        threading.Thread(target=run, name="config-poll", daemon=True).start()
        try:
            future.result(timeout=max(self._health.deadline_seconds, 0.01))
        except TimeoutError:
            self._health.failed(DatabaseTimeout("the poll did not finish in time"))
        except Exception as exc:  # noqa: BLE001 - the loop must survive anything
            logger.warning("config poll failed: %s", type(exc).__name__)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self._guarded_tick()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._guarded_tick()  # so /ready is truthful from the first request
        self._thread = threading.Thread(target=self._run, name="config-poller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def status(self) -> dict[str, object]:
        database_ok = self._health.up
        control_ok = bool(self._control_seen)
        return {
            "status": "ok" if database_ok and control_ok else "degraded",
            "database": "ok" if database_ok else "unreachable",
            "control_plane": "ok" if control_ok else "not_seen",
            "config_snapshot": self._snapshot.status(),
        }
