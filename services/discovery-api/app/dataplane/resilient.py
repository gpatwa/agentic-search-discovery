"""Wrappers for the stores search touches on every request, used only in the data role (DISCOVERY_ROLE=data).

While the database is up they pass every call straight through. While it is down, an API key or origin that was
accepted before keeps working for up to ``max_stale_seconds``; search is never counted against a quota it cannot
read; everything else is refused with 503 rather than guessed.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from fastapi import HTTPException

from app.dataplane.health import DatabaseHealth

_CACHE_LIMIT = 10_000


def _degraded() -> HTTPException:
    return HTTPException(status_code=503, detail="Search is degraded; try again shortly.")


class _Delegating:
    def __init__(self, inner: Any, health: DatabaseHealth) -> None:
        self._inner = inner
        self._health = health

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class CachedAccountStore(_Delegating):
    """``authenticate``, ``authenticate_key`` and ``public_origin_known``, remembering positive answers only. While
    the database is up the answer is always the live one, so a revoked key stops working at once."""

    def __init__(
        self, inner: Any, health: DatabaseHealth, max_stale_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        super().__init__(inner, health)
        self._max_stale = max_stale_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, str], tuple[Any, float]] = OrderedDict()

    def authenticate(self, api_key: str) -> Any:
        return self._lookup("account", api_key, lambda: self._inner.authenticate(api_key), on_miss=_degraded)

    def authenticate_key(self, api_key: str) -> Any:
        return self._lookup("key", api_key, lambda: self._inner.authenticate_key(api_key), on_miss=_degraded)

    def public_origin_known(self, origin: str) -> bool:
        return bool(self._lookup("origin", origin, lambda: self._inner.public_origin_known(origin), on_miss=None))

    def _lookup(self, kind: str, secret: str, call: Callable[[], Any], *, on_miss: Callable[[], HTTPException] | None):
        slot = (kind, hashlib.sha256(secret.encode()).hexdigest())
        if self._health.up:
            try:
                value = self._health.call(call)
            except Exception as exc:  # noqa: BLE001
                self._health.failed(exc)
            else:
                with self._lock:
                    if value:
                        self._cache[slot] = (value, self._clock())
                        self._cache.move_to_end(slot)
                        while len(self._cache) > _CACHE_LIMIT:
                            self._cache.popitem(last=False)
                    else:
                        self._cache.pop(slot, None)
                return value
        with self._lock:
            cached = self._cache.get(slot)
        if cached is not None and self._clock() - cached[1] <= self._max_stale:
            return cached[0]
        if on_miss is None:
            return False
        raise on_miss()


class FailOpenUsage(_Delegating):
    """Search is allowed when the counter cannot be reached: an outage must not turn into refused searches."""

    def record_search(self, account_id: str, limit: int = 0) -> bool:
        if not self._health.up:
            return True
        try:
            return bool(self._health.call(lambda: self._inner.record_search(account_id, limit)))
        except Exception as exc:  # noqa: BLE001
            self._health.failed(exc)
            return True


class ResilientRebuilds(_Delegating):
    """``last_swap`` falls back to the last value read, so cached index facts are not dropped by an outage."""

    def __init__(self, inner: Any, health: DatabaseHealth) -> None:
        super().__init__(inner, health)
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}

    def last_swap(self, account_id: str) -> float:
        if self._health.up:
            try:
                value = self._health.call(lambda: self._inner.last_swap(account_id))
            except Exception as exc:  # noqa: BLE001
                self._health.failed(exc)
            else:
                with self._lock:
                    self._last[account_id] = value
                return value
        with self._lock:
            if account_id in self._last:
                return self._last[account_id]
        raise _degraded()
