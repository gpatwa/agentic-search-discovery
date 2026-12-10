"""Per-account rules, synonym sets and query rewrites in SQLite, behind a protocol so Postgres can replace it like the account store.

Each row holds the validated JSON body; it is validated again on read, so a row edited by hand cannot reach search
in a shape the engine does not expect.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from app.analytics import normalize_query
from app.merchandising.models import (
    MAX_SAMPLE_PRODUCTS,
    QueryRewrite,
    RewriteBody,
    RewriteStatus,
    Rule,
    RuleBody,
    SynonymBody,
    SynonymSet,
)

MAX_RULES = 500
MAX_SYNONYM_SETS = 2000
MAX_REWRITES = 2000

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
CREATE TABLE IF NOT EXISTS query_rewrites (
    rewrite_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    query TEXT NOT NULL,
    rewrite TEXT NOT NULL,
    status TEXT NOT NULL,
    source TEXT NOT NULL,
    products_found INTEGER NOT NULL,
    sample_product_ids TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(account_id, query, rewrite)
);
CREATE INDEX IF NOT EXISTS query_rewrites_account ON query_rewrites(account_id);
"""


class LimitReached(ValueError):
    pass


class DuplicateRewrite(ValueError):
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

    def list_rewrites(self, account_id: str, status: RewriteStatus | None = None) -> list[QueryRewrite]: ...

    def get_rewrite(self, account_id: str, rewrite_id: str) -> QueryRewrite | None: ...

    def add_rewrite(
        self, account_id: str, body: RewriteBody, *, status: RewriteStatus, source: str, products_found: int,
        sample_product_ids: tuple[str, ...],
    ) -> QueryRewrite: ...

    def set_rewrite_status(self, account_id: str, rewrite_id: str, status: RewriteStatus) -> QueryRewrite | None: ...

    def delete_rewrite(self, account_id: str, rewrite_id: str) -> bool: ...

    def approved_rewrite(self, account_id: str, query: str) -> QueryRewrite | None: ...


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

    # Rewrites ----------------------------------------------------------------------------------------------------

    def list_rewrites(self, account_id: str, status: RewriteStatus | None = None) -> list[QueryRewrite]:
        where, args = ("AND status = ?", (account_id, status)) if status else ("", (account_id,))
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_REWRITE_COLUMNS} FROM query_rewrites WHERE account_id = ? {where} "
                "ORDER BY created_at, rewrite_id",
                args,
            ).fetchall()
        return [_rewrite(*row) for row in rows]

    def get_rewrite(self, account_id: str, rewrite_id: str) -> QueryRewrite | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_REWRITE_COLUMNS} FROM query_rewrites WHERE account_id = ? AND rewrite_id = ?",
                (account_id, rewrite_id),
            ).fetchone()
        return _rewrite(*row) if row else None

    def add_rewrite(
        self, account_id: str, body: RewriteBody, *, status: RewriteStatus, source: str, products_found: int,
        sample_product_ids: tuple[str, ...],
    ) -> QueryRewrite:
        now = _now()
        rewrite_id = f"rw-{secrets.token_hex(6)}"
        samples = json.dumps(list(sample_product_ids[:MAX_SAMPLE_PRODUCTS]))
        with self._lock:
            (count,) = self._db.execute(
                "SELECT COUNT(*) FROM query_rewrites WHERE account_id = ?", (account_id,)
            ).fetchone()
            if count >= MAX_REWRITES:
                raise LimitReached(f"an account can have at most {MAX_REWRITES} rewrites")
            try:
                self._db.execute(
                    "INSERT INTO query_rewrites VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (rewrite_id, account_id, body.query, body.rewrite, status, source, products_found, samples, now, now),
                )
            except sqlite3.IntegrityError:
                raise DuplicateRewrite("that rewrite already exists for this query") from None
        return _rewrite(rewrite_id, body.query, body.rewrite, status, source, products_found, samples, now, now)

    def set_rewrite_status(self, account_id: str, rewrite_id: str, status: RewriteStatus) -> QueryRewrite | None:
        with self._lock:
            changed = self._db.execute(
                "UPDATE query_rewrites SET status = ?, updated_at = ? WHERE account_id = ? AND rewrite_id = ?",
                (status, _now(), account_id, rewrite_id),
            ).rowcount
        return self.get_rewrite(account_id, rewrite_id) if changed else None

    def delete_rewrite(self, account_id: str, rewrite_id: str) -> bool:
        with self._lock:
            return self._db.execute(
                "DELETE FROM query_rewrites WHERE account_id = ? AND rewrite_id = ?", (account_id, rewrite_id)
            ).rowcount > 0

    def approved_rewrite(self, account_id: str, query: str) -> QueryRewrite | None:
        """The approved rewrite for ``query`` (compared normalised) that found the most products, then the newest."""
        with self._lock:
            row = self._db.execute(
                f"SELECT {_REWRITE_COLUMNS} FROM query_rewrites WHERE account_id = ? AND query = ? "
                "AND status = 'approved' ORDER BY products_found DESC, created_at DESC, rowid DESC LIMIT 1",
                (account_id, normalize_query(query)),
            ).fetchone()
        return _rewrite(*row) if row else None


_REWRITE_COLUMNS = (
    "rewrite_id, query, rewrite, status, source, products_found, sample_product_ids, created_at, updated_at"
)


def _rewrite(
    rewrite_id: str, query: str, rewrite: str, status: str, source: str, products_found: int, samples: str,
    created_at: str, updated_at: str,
) -> QueryRewrite:
    body = RewriteBody.model_validate({"query": query, "rewrite": rewrite})
    return QueryRewrite.model_validate({
        **body.model_dump(), "rewrite_id": rewrite_id, "status": status, "source": source,
        "products_found": products_found, "sample_product_ids": json.loads(samples),
        "created_at": created_at, "updated_at": updated_at,
    })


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
