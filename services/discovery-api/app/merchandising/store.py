"""Per-account rules, synonym sets and query rewrites behind a protocol, in SQLite or
Postgres like the account store.

Each row holds the validated JSON body; it is validated again on read, so a row edited by hand cannot reach search
in a shape the engine does not expect.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from app.analytics import normalize_query
from app.merchandising.models import (
    MAX_SAMPLE_PRODUCTS,
    QueryRewrite,
    QuerySuggestion,
    RewriteBody,
    RewriteStatus,
    Rule,
    RuleBody,
    SuggestionBlock,
    SuggestionBlockBody,
    SynonymBody,
    SynonymSet,
)
from app.storage import SqliteDatabase, SqlStore
from app.storage.database import Session

MAX_RULES = 500
MAX_SYNONYM_SETS = 2000
MAX_REWRITES = 2000
MAX_SUGGESTIONS = 1000
MAX_SUGGESTION_BLOCKS = 1000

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
CREATE TABLE IF NOT EXISTS config_versions (account_id TEXT PRIMARY KEY, version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS query_suggestions (
    account_id TEXT NOT NULL,
    query TEXT NOT NULL,
    searches INTEGER NOT NULL,
    via_synonyms INTEGER NOT NULL,
    mined_at TEXT NOT NULL,
    PRIMARY KEY (account_id, query)
);
CREATE TABLE IF NOT EXISTS merch_settings (
    account_id TEXT PRIMARY KEY,
    rewrite_suggestions INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS suggestion_blocks (
    block_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    term TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (account_id, term)
);
"""


class LimitReached(ValueError):
    pass


class DuplicateRewrite(ValueError):
    pass


class DuplicateBlock(ValueError):
    pass


@dataclass(frozen=True)
class AccountConfig:
    """What search reads for one account, at one ``version`` (the data plane's snapshot, app/dataplane)."""

    version: int
    rules: tuple[Rule, ...]
    synonyms: tuple[SynonymSet, ...]
    rewrites: dict[str, QueryRewrite]  # approved rewrites by normalised query: the one ``approved_rewrite`` returns
    suggestions: tuple[QuerySuggestion, ...] = ()  # mined query completions, most searched first
    suggestions_mined_at: datetime | None = None
    suggestion_blocks: tuple[SuggestionBlock, ...] = ()  # terms no completion may contain, oldest first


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

    def replace_suggestions(
        self, account_id: str, suggestions: Sequence[QuerySuggestion], mined_at: datetime
    ) -> int: ...

    def list_suggestions(self, account_id: str) -> tuple[tuple[QuerySuggestion, ...], datetime | None]: ...

    def list_suggestion_blocks(self, account_id: str) -> list[SuggestionBlock]: ...

    def add_suggestion_block(self, account_id: str, body: SuggestionBlockBody) -> SuggestionBlock: ...

    def delete_suggestion_block(self, account_id: str, block_id: str) -> bool: ...

    def rewrite_suggestions_enabled(self, account_id: str) -> bool: ...

    def set_rewrite_suggestions(self, account_id: str, enabled: bool) -> None: ...

    def rewrite_suggestion_accounts(self) -> list[str]: ...

    def config_versions(self, account_ids: Sequence[str]) -> dict[str, int]: ...

    def load_config(self, account_id: str) -> AccountConfig: ...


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
            _bump(db, account_id)
        return _rule(rule_id, body.model_dump_json(), now, now)

    def replace_rule(self, account_id: str, rule_id: str, body: RuleBody) -> Rule | None:
        now = _now()
        with self._db.transaction(lock=f"merchandising:{account_id}") as db:
            changed = db.execute(
                "UPDATE merch_rules SET body = ?, updated_at = ? WHERE account_id = ? AND rule_id = ?",
                (body.model_dump_json(), now, account_id, rule_id),
            ).rowcount
            if changed:
                _bump(db, account_id)
        return self.get_rule(account_id, rule_id) if changed else None

    def delete_rule(self, account_id: str, rule_id: str) -> bool:
        with self._db.transaction(lock=f"merchandising:{account_id}") as db:
            changed = db.execute(
                "DELETE FROM merch_rules WHERE account_id = ? AND rule_id = ?", (account_id, rule_id)
            ).rowcount
            if changed:
                _bump(db, account_id)
        return changed > 0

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
            _bump(db, account_id)
        return _synonyms(synonym_id, body.model_dump_json(), now)

    def replace_synonyms(self, account_id: str, synonym_id: str, body: SynonymBody) -> SynonymSet | None:
        with self._db.transaction(lock=f"merchandising:{account_id}") as db:
            changed = db.execute(
                "UPDATE synonym_sets SET body = ? WHERE account_id = ? AND synonym_id = ?",
                (body.model_dump_json(), account_id, synonym_id),
            ).rowcount
            if changed:
                _bump(db, account_id)
        return self.get_synonyms(account_id, synonym_id) if changed else None

    def delete_synonyms(self, account_id: str, synonym_id: str) -> bool:
        with self._db.transaction(lock=f"merchandising:{account_id}") as db:
            changed = db.execute(
                "DELETE FROM synonym_sets WHERE account_id = ? AND synonym_id = ?", (account_id, synonym_id)
            ).rowcount
            if changed:
                _bump(db, account_id)
        return changed > 0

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
            _bump(db, account_id)
        return _rewrite(rewrite_id, body.query, body.rewrite, status, source, products_found, samples, now, now)

    def set_rewrite_status(self, account_id: str, rewrite_id: str, status: RewriteStatus) -> QueryRewrite | None:
        with self._db.transaction(lock=f"merchandising:{account_id}") as db:
            changed = db.execute(
                "UPDATE query_rewrites SET status = ?, updated_at = ? WHERE account_id = ? AND rewrite_id = ?",
                (status, _now(), account_id, rewrite_id),
            ).rowcount
            if changed:
                _bump(db, account_id)
        return self.get_rewrite(account_id, rewrite_id) if changed else None

    def delete_rewrite(self, account_id: str, rewrite_id: str) -> bool:
        with self._db.transaction(lock=f"merchandising:{account_id}") as db:
            changed = db.execute(
                "DELETE FROM query_rewrites WHERE account_id = ? AND rewrite_id = ?", (account_id, rewrite_id)
            ).rowcount
            if changed:
                _bump(db, account_id)
        return changed > 0

    def approved_rewrite(self, account_id: str, query: str) -> QueryRewrite | None:
        """The approved rewrite for ``query`` (compared normalised) that found the most products, then the newest."""
        row = self._db.execute(
            f"SELECT {_REWRITE_COLUMNS} FROM query_rewrites WHERE account_id = ? AND query = ? "
            f"AND status = 'approved' ORDER BY products_found DESC, created_at DESC, {self._db.row_order} DESC LIMIT 1",
            (account_id, normalize_query(query)),
        ).first
        return _rewrite(*row) if row else None

    # Query completions (mined offline, app/suggestions) ----------------------------------------------------------

    def replace_suggestions(
        self, account_id: str, suggestions: Sequence[QuerySuggestion], mined_at: datetime
    ) -> int:
        """Replace the account's completions with ``suggestions`` (at most ``MAX_SUGGESTIONS``) in one transaction
        and count a config change, so the data plane reloads. Returns how many were stored."""
        kept = list(suggestions)[:MAX_SUGGESTIONS]
        stamp = mined_at.astimezone(timezone.utc).replace(microsecond=0).isoformat()
        with self._db.transaction(lock=f"merchandising:{account_id}") as db:
            db.execute("DELETE FROM query_suggestions WHERE account_id = ?", (account_id,))
            for item in kept:
                db.execute(
                    "INSERT INTO query_suggestions (account_id, query, searches, via_synonyms, mined_at) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT (account_id, query) DO NOTHING",
                    (account_id, item.text, item.searches, 1 if item.via_synonyms else 0, stamp),
                )
            _bump(db, account_id)
        return len(kept)

    def list_suggestions(self, account_id: str) -> tuple[tuple[QuerySuggestion, ...], datetime | None]:
        return _suggestions(self._db.execute(_SUGGESTION_SELECT, (account_id,)).rows)

    def list_suggestion_blocks(self, account_id: str) -> list[SuggestionBlock]:
        return [_block(*row) for row in self._db.execute(_BLOCK_SELECT, (account_id,)).rows]

    def add_suggestion_block(self, account_id: str, body: SuggestionBlockBody) -> SuggestionBlock:
        now = _now()
        block_id = f"blk-{secrets.token_hex(6)}"
        with self._db.transaction(lock=f"merchandising:{account_id}") as db:
            ((count,),) = db.execute(
                "SELECT COUNT(*) FROM suggestion_blocks WHERE account_id = ?", (account_id,)
            ).rows
            if count >= MAX_SUGGESTION_BLOCKS:
                raise LimitReached(f"an account can have at most {MAX_SUGGESTION_BLOCKS} blocked terms")
            inserted = db.execute(
                "INSERT INTO suggestion_blocks (block_id, account_id, term, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (account_id, term) DO NOTHING",
                (block_id, account_id, body.term, now),
            ).rowcount
            if not inserted:
                raise DuplicateBlock("that term is already blocked")
            _bump(db, account_id)
        return _block(block_id, body.term, now)

    def delete_suggestion_block(self, account_id: str, block_id: str) -> bool:
        with self._db.transaction(lock=f"merchandising:{account_id}") as db:
            changed = db.execute(
                "DELETE FROM suggestion_blocks WHERE account_id = ? AND block_id = ?", (account_id, block_id)
            ).rowcount
            if changed:
                _bump(db, account_id)
        return changed > 0

    # Settings (control plane only: no config version bump) ----------------------------------------------------

    def rewrite_suggestions_enabled(self, account_id: str) -> bool:
        """Whether the account opted in to model-proposed rewrites for its zero-result searches. Off by default."""
        row = self._db.execute(
            "SELECT rewrite_suggestions FROM merch_settings WHERE account_id = ?", (account_id,)
        ).first
        return bool(row and row[0])

    def set_rewrite_suggestions(self, account_id: str, enabled: bool) -> None:
        self._db.execute(
            "INSERT INTO merch_settings (account_id, rewrite_suggestions, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (account_id) DO UPDATE SET rewrite_suggestions = excluded.rewrite_suggestions, "
            "updated_at = excluded.updated_at",
            (account_id, 1 if enabled else 0, _now()),
        )

    def rewrite_suggestion_accounts(self) -> list[str]:
        return [row[0] for row in self._db.execute(
            "SELECT account_id FROM merch_settings WHERE rewrite_suggestions = 1 ORDER BY account_id"
        ).rows]

    # Versions and snapshots (the data plane) --------------------------------------------------------------------

    def config_versions(self, account_ids: Sequence[str]) -> dict[str, int]:
        """Each account's config version; 0 for an account with no change recorded."""
        versions = {account_id: 0 for account_id in account_ids}
        ids = list(versions)
        for start in range(0, len(ids), _VERSION_CHUNK):
            chunk = ids[start:start + _VERSION_CHUNK]
            marks = ", ".join("?" for _ in chunk)
            rows = self._db.execute(
                f"SELECT account_id, version FROM config_versions WHERE account_id IN ({marks})", tuple(chunk)
            ).rows
            for account_id, version in rows:
                versions[account_id] = int(version)
        return versions

    def load_config(self, account_id: str) -> AccountConfig:
        """Everything search reads for the account, from one consistent read."""
        with self._db.snapshot() as db:
            row = db.execute("SELECT version FROM config_versions WHERE account_id = ?", (account_id,)).first
            rules = db.execute(
                "SELECT rule_id, body, created_at, updated_at FROM merch_rules WHERE account_id = ? "
                f"ORDER BY created_at, {self._db.row_order}",
                (account_id,),
            ).rows
            synonyms = db.execute(
                "SELECT synonym_id, body, created_at FROM synonym_sets WHERE account_id = ? "
                f"ORDER BY created_at, {self._db.row_order}",
                (account_id,),
            ).rows
            rewrites = db.execute(
                f"SELECT {_REWRITE_COLUMNS} FROM query_rewrites WHERE account_id = ? AND status = 'approved' "
                f"ORDER BY products_found DESC, created_at DESC, {self._db.row_order} DESC",
                (account_id,),
            ).rows
            mined = db.execute(_SUGGESTION_SELECT, (account_id,)).rows
            blocks = db.execute(_BLOCK_SELECT, (account_id,)).rows
        found = _suggestions(mined)
        best: dict[str, QueryRewrite] = {}
        for rewrite_row in rewrites:
            best.setdefault(rewrite_row[1], _rewrite(*rewrite_row))
        return AccountConfig(
            version=int(row[0]) if row else 0,
            rules=tuple(_rule(*r) for r in rules),
            synonyms=tuple(_synonyms(*r) for r in synonyms),
            rewrites=best,
            suggestions=found[0],
            suggestions_mined_at=found[1],
            suggestion_blocks=tuple(_block(*row) for row in blocks),
        )


class SqliteMerchandisingStore(SqlMerchandisingStore):
    def __init__(self, path: str | Path) -> None:
        db = SqliteDatabase(path)
        db.script(_SCHEMA)
        super().__init__(db, owns_db=True)


_VERSION_CHUNK = 500
_REWRITE_VALUES = "query, rewrite, status, source, products_found, sample_product_ids, created_at, updated_at"
_REWRITE_COLUMNS = f"rewrite_id, {_REWRITE_VALUES}"
_SUGGESTION_SELECT = (
    "SELECT query, searches, via_synonyms, mined_at FROM query_suggestions WHERE account_id = ? "
    "ORDER BY searches DESC, query ASC"
)

_BLOCK_SELECT = (
    "SELECT block_id, term, created_at FROM suggestion_blocks WHERE account_id = ? ORDER BY created_at, block_id"
)


def _block(block_id: str, term: str, created_at: str) -> SuggestionBlock:
    return SuggestionBlock.model_validate({"block_id": block_id, "term": term, "created_at": created_at})


def _suggestions(rows: Sequence[Sequence[object]]) -> tuple[tuple[QuerySuggestion, ...], datetime | None]:
    items = tuple(QuerySuggestion(str(r[0]), int(r[1]), bool(r[2])) for r in rows)  # type: ignore[call-overload]
    mined = max((datetime.fromisoformat(str(r[3])) for r in rows), default=None)
    return items, mined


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


def _bump(session: Session, account_id: str) -> None:
    """Count one change to the account's search configuration, in the transaction that made it."""
    session.execute(
        "INSERT INTO config_versions (account_id, version) VALUES (?, 1) "
        "ON CONFLICT (account_id) DO UPDATE SET version = config_versions.version + 1",
        (account_id,),
    )


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()
