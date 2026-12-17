"""Per-account rules, synonym sets and query rewrites behind a protocol, in SQLite or
Postgres like the account store.

Each row holds the validated JSON body; it is validated again on read, so a row edited by hand cannot reach search
in a shape the engine does not expect.
"""

from __future__ import annotations

import json
import secrets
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
from app.storage import SqliteDatabase, SqlStore

MAX_RULES = 500
MAX_SYNONYM_SETS = 2000
MAX_REWRITES = 2000

# SQLite's schema. Postgres has its own in app/storage/migrations; change both together.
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

    def get_synonyms(self, account_id: str, synonym_id: str) -> SynonymSet | None: ...

    def create_synonyms(self, account_id: str, body: SynonymBody) -> SynonymSet: ...

    def replace_synonyms(self, account_id: str, synonym_id: str, body: SynonymBody) -> SynonymSet | None: ...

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


class SqlMerchandisingStore(SqlStore):
    """The store's queries, for any ``Database``."""

    # Rules -------------------------------------------------------------------------------------------------------

    def list_rules(self, account_id: str) -> list[Rule]:
        rows = self._db.execute(
            "SELECT rule_id, body, created_at, updated_at FROM merch_rules WHERE account_id = ? "
            f"ORDER BY created_at, {self._db.row_order}",
            (account_id,),
        ).rows
        return [_rule(*row) for row in rows]

    def get_rule(self, account_id: str, rule_id: str) -> Rule | None:
        row = self._db.execute(
            "SELECT rule_id, body, created_at, updated_at FROM merch_rules WHERE account_id = ? AND rule_id = ?",
            (account_id, rule_id),
        ).first
        return _rule(*row) if row else None

    def create_rule(self, account_id: str, body: RuleBody) -> Rule:
        now = _now()
        rule_id = f"rule-{secrets.token_hex(6)}"
        with self._db.transaction(lock=f"merchandising:{account_id}") as db:
            ((count,),) = db.execute("SELECT COUNT(*) FROM merch_rules WHERE account_id = ?", (account_id,)).rows
            if count >= MAX_RULES:
                raise LimitReached(f"an account can have at most {MAX_RULES} rules")
            db.execute(
                "INSERT INTO merch_rules (rule_id, account_id, body, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (rule_id, account_id, body.model_dump_json(), now, now),
            )
        return _rule(rule_id, body.model_dump_json(), now, now)

    def replace_rule(self, account_id: str, rule_id: str, body: RuleBody) -> Rule | None:
        now = _now()
        changed = self._db.execute(
            "UPDATE merch_rules SET body = ?, updated_at = ? WHERE account_id = ? AND rule_id = ?",
            (body.model_dump_json(), now, account_id, rule_id),
        ).rowcount
        return self.get_rule(account_id, rule_id) if changed else None

    def delete_rule(self, account_id: str, rule_id: str) -> bool:
        return self._db.execute(
            "DELETE FROM merch_rules WHERE account_id = ? AND rule_id = ?", (account_id, rule_id)
        ).rowcount > 0

    # Synonyms ----------------------------------------------------------------------------------------------------

    def list_synonyms(self, account_id: str) -> list[SynonymSet]:
        rows = self._db.execute(
            "SELECT synonym_id, body, created_at FROM synonym_sets WHERE account_id = ? "
            f"ORDER BY created_at, {self._db.row_order}",
            (account_id,),
        ).rows
        return [_synonyms(*row) for row in rows]

    def get_synonyms(self, account_id: str, synonym_id: str) -> SynonymSet | None:
        row = self._db.execute(
            "SELECT synonym_id, body, created_at FROM synonym_sets WHERE account_id = ? AND synonym_id = ?",
            (account_id, synonym_id),
        ).first
        return _synonyms(*row) if row else None

    def create_synonyms(self, account_id: str, body: SynonymBody) -> SynonymSet:
        now = _now()
        synonym_id = f"syn-{secrets.token_hex(6)}"
        with self._db.transaction(lock=f"merchandising:{account_id}") as db:
            ((count,),) = db.execute(
                "SELECT COUNT(*) FROM synonym_sets WHERE account_id = ?", (account_id,)
            ).rows
            if count >= MAX_SYNONYM_SETS:
                raise LimitReached(f"an account can have at most {MAX_SYNONYM_SETS} synonym sets")
            db.execute(
                "INSERT INTO synonym_sets (synonym_id, account_id, body, created_at) VALUES (?, ?, ?, ?)",
                (synonym_id, account_id, body.model_dump_json(), now),
            )
        return _synonyms(synonym_id, body.model_dump_json(), now)

    def replace_synonyms(self, account_id: str, synonym_id: str, body: SynonymBody) -> SynonymSet | None:
        changed = self._db.execute(
            "UPDATE synonym_sets SET body = ? WHERE account_id = ? AND synonym_id = ?",
            (body.model_dump_json(), account_id, synonym_id),
        ).rowcount
        return self.get_synonyms(account_id, synonym_id) if changed else None

    def delete_synonyms(self, account_id: str, synonym_id: str) -> bool:
        return self._db.execute(
            "DELETE FROM synonym_sets WHERE account_id = ? AND synonym_id = ?", (account_id, synonym_id)
        ).rowcount > 0

    # Rewrites ----------------------------------------------------------------------------------------------------

    def list_rewrites(self, account_id: str, status: RewriteStatus | None = None) -> list[QueryRewrite]:
        where, args = ("AND status = ?", (account_id, status)) if status else ("", (account_id,))
        rows = self._db.execute(
            f"SELECT {_REWRITE_COLUMNS} FROM query_rewrites WHERE account_id = ? {where} "
            f"ORDER BY created_at, {self._db.row_order}",
            args,
        ).rows
        return [_rewrite(*row) for row in rows]

    def get_rewrite(self, account_id: str, rewrite_id: str) -> QueryRewrite | None:
        row = self._db.execute(
            f"SELECT {_REWRITE_COLUMNS} FROM query_rewrites WHERE account_id = ? AND rewrite_id = ?",
            (account_id, rewrite_id),
        ).first
        return _rewrite(*row) if row else None

    def add_rewrite(
        self, account_id: str, body: RewriteBody, *, status: RewriteStatus, source: str, products_found: int,
        sample_product_ids: tuple[str, ...],
    ) -> QueryRewrite:
        now = _now()
        rewrite_id = f"rw-{secrets.token_hex(6)}"
        samples = json.dumps(list(sample_product_ids[:MAX_SAMPLE_PRODUCTS]))
        with self._db.transaction(lock=f"merchandising:{account_id}") as db:
            ((count,),) = db.execute(
                "SELECT COUNT(*) FROM query_rewrites WHERE account_id = ?", (account_id,)
            ).rows
            if count >= MAX_REWRITES:
                raise LimitReached(f"an account can have at most {MAX_REWRITES} rewrites")
            try:
                db.execute(
                    f"INSERT INTO query_rewrites (rewrite_id, account_id, {_REWRITE_VALUES}) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (rewrite_id, account_id, body.query, body.rewrite, status, source, products_found, samples, now, now),
                )
            except self._db.IntegrityError:
                raise DuplicateRewrite("that rewrite already exists for this query") from None
        return _rewrite(rewrite_id, body.query, body.rewrite, status, source, products_found, samples, now, now)

    def set_rewrite_status(self, account_id: str, rewrite_id: str, status: RewriteStatus) -> QueryRewrite | None:
        changed = self._db.execute(
            "UPDATE query_rewrites SET status = ?, updated_at = ? WHERE account_id = ? AND rewrite_id = ?",
            (status, _now(), account_id, rewrite_id),
        ).rowcount
        return self.get_rewrite(account_id, rewrite_id) if changed else None

    def delete_rewrite(self, account_id: str, rewrite_id: str) -> bool:
        return self._db.execute(
            "DELETE FROM query_rewrites WHERE account_id = ? AND rewrite_id = ?", (account_id, rewrite_id)
        ).rowcount > 0

    def approved_rewrite(self, account_id: str, query: str) -> QueryRewrite | None:
        """The approved rewrite for ``query`` (compared normalised) that found the most products, then the newest."""
        row = self._db.execute(
            f"SELECT {_REWRITE_COLUMNS} FROM query_rewrites WHERE account_id = ? AND query = ? "
            f"AND status = 'approved' ORDER BY products_found DESC, created_at DESC, {self._db.row_order} DESC LIMIT 1",
            (account_id, normalize_query(query)),
        ).first
        return _rewrite(*row) if row else None


class SqliteMerchandisingStore(SqlMerchandisingStore):
    def __init__(self, path: str | Path) -> None:
        db = SqliteDatabase(path)
        db.script(_SCHEMA)
        super().__init__(db, owns_db=True)


_REWRITE_VALUES = "query, rewrite, status, source, products_found, sample_product_ids, created_at, updated_at"
_REWRITE_COLUMNS = f"rewrite_id, {_REWRITE_VALUES}"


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
