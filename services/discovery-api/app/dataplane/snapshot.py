"""An in-memory copy of each account's rules, synonyms and approved rewrites, with the version it was read at.

Search reads it instead of the database. A poller compares versions (one cheap query for all cached accounts) and
reloads only an account whose version moved. Entries are keyed strictly by account id; a missing or too old entry is
never replaced by another account's or by an empty configuration: search is refused (503) instead.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException

from app.analytics import normalize_query
from app.dataplane.health import DatabaseHealth
from app.merchandising.models import QueryRewrite, QuerySuggestion, Rule, SuggestionBlock, SynonymSet
from app.merchandising.store import AccountConfig, MerchandisingStore


@dataclass
class _Entry:
    config: AccountConfig
    verified_at: float


def unavailable() -> HTTPException:
    return HTTPException(status_code=503, detail="The search configuration is unavailable right now.")


class ConfigSnapshot:
    def __init__(
        self, store: MerchandisingStore, health: DatabaseHealth, *, max_stale_seconds: float,
        clock: Callable[[], float] = time.monotonic, max_accounts: int = 10_000,
    ) -> None:
        self._store = store
        self._health = health
        self._max_stale = max_stale_seconds
        self._clock = clock
        self._max_accounts = max_accounts
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._last_ok: float | None = None

    # What search reads -------------------------------------------------------------------------------------------

    def list_rules(self, account_id: str) -> list[Rule]:
        return list(self._config(account_id).rules)

    def list_synonyms(self, account_id: str) -> list[SynonymSet]:
        return list(self._config(account_id).synonyms)

    def approved_rewrite(self, account_id: str, query: str) -> QueryRewrite | None:
        return self._config(account_id).rewrites.get(normalize_query(query))

    def list_suggestion_blocks(self, account_id: str) -> list[SuggestionBlock]:
        return list(self._config(account_id).suggestion_blocks)

    def list_suggestions(self, account_id: str) -> tuple[tuple[QuerySuggestion, ...], datetime | None]:
        config = self._config(account_id)
        return config.suggestions, config.suggestions_mined_at

    # Entries -----------------------------------------------------------------------------------------------------

    def _config(self, account_id: str) -> AccountConfig:
        with self._lock:
            entry = self._entries.get(account_id)
            if entry is not None and self._clock() - entry.verified_at <= self._max_stale:
                self._entries.move_to_end(account_id)
                return entry.config
        if self._health.up:
            try:
                config = self._health.call(lambda: self._store.load_config(account_id))
            except Exception as exc:  # noqa: BLE001 - any failure to read means the database is not usable now
                self._health.failed(exc)
            else:
                self._health.succeeded()
                self._put(account_id, config)
                return config
        raise unavailable()

    def _put(self, account_id: str, config: AccountConfig) -> None:
        now = self._clock()
        with self._lock:
            current = self._entries.get(account_id)
            if current is not None and current.config.version > config.version:
                return  # a newer read landed first
            self._entries[account_id] = _Entry(config, now)
            self._entries.move_to_end(account_id)
            while len(self._entries) > self._max_accounts:
                self._entries.popitem(last=False)
            self._last_ok = now

    # Polling -----------------------------------------------------------------------------------------------------

    def refresh(self) -> bool:
        """One poll tick: reload the accounts whose version moved, and mark the rest verified now. False if the
        database failed (the entries stay as they are, and age)."""
        with self._lock:
            ids = list(self._entries)
        if not ids:
            return True
        try:
            versions = self._store.config_versions(ids)
        except Exception as exc:  # noqa: BLE001
            self._health.failed(exc)
            return False
        self._health.succeeded()
        for account_id in ids:
            with self._lock:
                entry = self._entries.get(account_id)
            if entry is None:
                continue
            if versions.get(account_id, 0) != entry.config.version:
                try:
                    config = self._store.load_config(account_id)
                except Exception as exc:  # noqa: BLE001
                    self._health.failed(exc)
                    return False
                with self._lock:
                    self._entries[account_id] = _Entry(config, self._clock())
            else:
                with self._lock:
                    entry.verified_at = self._clock()
        with self._lock:
            self._last_ok = self._clock()
        return True

    def status(self) -> dict[str, object]:
        with self._lock:
            last = self._last_ok
            count = len(self._entries)
        return {"accounts": count, "age_seconds": None if last is None else round(self._clock() - last)}
