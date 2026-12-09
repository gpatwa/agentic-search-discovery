"""Per-account rules and synonym sets in SQLite, behind a protocol so Postgres can replace it like the account store.

Each row holds the validated JSON body; it is validated again on read, so a row edited by hand cannot reach search
in a shape the engine does not expect.
"""

from __future__ import annotations

import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from app.merchandising.models import Rule, RuleBody, SynonymBody, SynonymSet

MAX_RULES = 500
MAX_SYNONYM_SETS = 2000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS merch_rules (
    rule_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS merch_rules_account ON merch_rules(account_id);
CREATE TABLE IF NOT EXISTS synonym_sets (
    synonym_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS synonym_sets_account ON synonym_sets(account_id);
"""


class LimitReached(ValueError):
    pass


class MerchandisingStore(Protocol):
    def list_rules(self, account_id: str) -> list[Rule]: ...

    def get_rule(self, account_id: str, rule_id: str) -> Rule | None: ...

    def create_rule(self, account_id: str, body: RuleBody) -> Rule: ...

    def replace_rule(self, account_id: str, rule_id: str, body: RuleBody) -> Rule | None: ...

    def delete_rule(self, account_id: str, rule_id: str) -> bool: ...

    def list_synonyms(self, account_id: str) -> list[SynonymSet]: ...

    def create_synonyms(self, account_id: str, body: SynonymBody) -> SynonymSet: ...

    def delete_synonyms(self, account_id: str, synonym_id: str) -> bool: ...


class SqliteMerchandisingStore:
    def __init__(self, path: str | Path) -> None:
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.executescript(_SCHEMA)
        self._lock = threading.Lock()

    def close(self) -> None:
        self._db.close()

    # Rules -------------------------------------------------------------------------------------------------------

    def list_rules(self, account_id: str) -> list[Rule]:
        with self._lock:
            rows = self._db.execute(
                "SELECT rule_id, body, created_at, updated_at FROM merch_rules WHERE account_id = ? "
                "ORDER BY created_at, rule_id",
                (account_id,),
            ).fetchall()
        return [_rule(*row) for row in rows]

    def get_rule(self, account_id: str, rule_id: str) -> Rule | None:
        with self._lock:
            row = self._db.execute(
                "SELECT rule_id, body, created_at, updated_at FROM merch_rules WHERE account_id = ? AND rule_id = ?",
                (account_id, rule_id),
            ).fetchone()
        return _rule(*row) if row else None

    def create_rule(self, account_id: str, body: RuleBody) -> Rule:
        now = _now()
        rule_id = f"rule-{secrets.token_hex(6)}"
        with self._lock:
            (count,) = self._db.execute("SELECT COUNT(*) FROM merch_rules WHERE account_id = ?", (account_id,)).fetchone()
            if count >= MAX_RULES:
                raise LimitReached(f"an account can have at most {MAX_RULES} rules")
            self._db.execute(
                "INSERT INTO merch_rules VALUES (?, ?, ?, ?, ?)", (rule_id, account_id, body.model_dump_json(), now, now)
            )
        return _rule(rule_id, body.model_dump_json(), now, now)

    def replace_rule(self, account_id: str, rule_id: str, body: RuleBody) -> Rule | None:
        now = _now()
        with self._lock:
            changed = self._db.execute(
                "UPDATE merch_rules SET body = ?, updated_at = ? WHERE account_id = ? AND rule_id = ?",
                (body.model_dump_json(), now, account_id, rule_id),
            ).rowcount
        return self.get_rule(account_id, rule_id) if changed else None

    def delete_rule(self, account_id: str, rule_id: str) -> bool:
        with self._lock:
            return self._db.execute(
                "DELETE FROM merch_rules WHERE account_id = ? AND rule_id = ?", (account_id, rule_id)
            ).rowcount > 0

    # Synonyms ----------------------------------------------------------------------------------------------------

    def list_synonyms(self, account_id: str) -> list[SynonymSet]:
        with self._lock:
            rows = self._db.execute(
                "SELECT synonym_id, body, created_at FROM synonym_sets WHERE account_id = ? ORDER BY created_at, synonym_id",
                (account_id,),
            ).fetchall()
        return [_synonyms(*row) for row in rows]

    def create_synonyms(self, account_id: str, body: SynonymBody) -> SynonymSet:
        now = _now()
        synonym_id = f"syn-{secrets.token_hex(6)}"
        with self._lock:
            (count,) = self._db.execute(
                "SELECT COUNT(*) FROM synonym_sets WHERE account_id = ?", (account_id,)
            ).fetchone()
            if count >= MAX_SYNONYM_SETS:
                raise LimitReached(f"an account can have at most {MAX_SYNONYM_SETS} synonym sets")
            self._db.execute(
                "INSERT INTO synonym_sets VALUES (?, ?, ?, ?)", (synonym_id, account_id, body.model_dump_json(), now)
            )
        return _synonyms(synonym_id, body.model_dump_json(), now)

    def delete_synonyms(self, account_id: str, synonym_id: str) -> bool:
        with self._lock:
            return self._db.execute(
                "DELETE FROM synonym_sets WHERE account_id = ? AND synonym_id = ?", (account_id, synonym_id)
            ).rowcount > 0


def _rule(rule_id: str, body: str, created_at: str, updated_at: str) -> Rule:
    return Rule.model_validate({
        **RuleBody.model_validate_json(body).model_dump(), "rule_id": rule_id,
        "created_at": created_at, "updated_at": updated_at,
    })


def _synonyms(synonym_id: str, body: str, created_at: str) -> SynonymSet:
    return SynonymSet.model_validate({
        **SynonymBody.model_validate_json(body).model_dump(), "synonym_id": synonym_id, "created_at": created_at,
    })


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()
