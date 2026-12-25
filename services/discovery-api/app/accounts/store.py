"""Customer accounts and API keys for the self-serve catalogue API.

Stored in SQLite, or in Postgres for several hosts (``app.storage``), behind the ``AccountStore`` protocol. API keys are random (256 bits) and only their SHA-256 digest is stored: a key is shown once, when
it is created, and cannot be read back. Each account's products live in their own OpenSearch index, named from the
account ID, so one account can never search or change another's catalogue. Each account also chooses a vector
profile (``accurate``, ``compact`` or ``exact``), which decides how its product vectors are indexed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Protocol, get_args

from app.engine.types import (
    DEFAULT_VECTOR_PROFILE,
    PRODUCT_INDEX_PREFIX,
    PRODUCT_MAPPING_VERSION,
    VECTOR_PROFILES,
    VectorProfile,
)
from app.storage import Session, SqliteDatabase, SqlStore

KEY_PREFIX = "dsk_"  # secret keys: full power, never in a web page
PUBLIC_KEY_PREFIX = "dpk_"  # public keys: search and events only, from allowed origins (app/security/public_keys.py)
KeyKind = Literal["secret", "public"]
MAX_KEY_ORIGINS = 20
Plan = Literal["free", "usage"]
PLANS: tuple[str, ...] = get_args(Plan)
DEFAULT_PLAN: Plan = "free"
# SQLite's schema. Postgres has its own in app/storage/migrations; change both together.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    vector_profile TEXT NOT NULL DEFAULT 'accurate',
    owner_subject TEXT,
    plan TEXT NOT NULL DEFAULT 'free',
    searchable_attributes TEXT
);
CREATE TABLE IF NOT EXISTS api_keys (
    key_hash TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(account_id),
    key_hint TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT,
    kind TEXT NOT NULL DEFAULT 'secret'
);
CREATE INDEX IF NOT EXISTS api_keys_account ON api_keys(account_id);
CREATE TABLE IF NOT EXISTS api_key_origins (
    key_hash TEXT NOT NULL,
    account_id TEXT NOT NULL,
    origin TEXT NOT NULL,
    PRIMARY KEY (key_hash, origin)
);
CREATE INDEX IF NOT EXISTS api_key_origins_origin ON api_key_origins(origin);
"""


class AccountExists(ValueError):
    """The sign-in that owns this account already has one."""


@dataclass(frozen=True)
class Account:
    account_id: str
    name: str
    created_at: datetime
    vector_profile: VectorProfile = DEFAULT_VECTOR_PROFILE
    plan: Plan = DEFAULT_PLAN
    searchable_attributes: tuple[str, ...] | None = None  # None: the defaults; empty: none

    @property
    def product_index(self) -> str:
        return product_index_for(self.account_id)


@dataclass(frozen=True)
class NewKey:
    account: Account
    api_key: str  # the only time the plain key exists outside the caller's hands
    key_hint: str
    kind: KeyKind = "secret"
    allowed_origins: tuple[str, ...] = ()


@dataclass(frozen=True)
class AuthenticatedKey:
    account: Account
    kind: KeyKind
    key_hash: str
    allowed_origins: tuple[str, ...]


@dataclass(frozen=True)
class KeyInfo:
    key_hint: str
    kind: KeyKind
    created_at: datetime
    allowed_origins: tuple[str, ...]


def product_index_for(account_id: str) -> str:
    return f"{PRODUCT_INDEX_PREFIX}-{PRODUCT_MAPPING_VERSION}-{account_id}"


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


class AccountStore(Protocol):
    def create_account(
        self, name: str, vector_profile: VectorProfile = DEFAULT_VECTOR_PROFILE, owner_subject: str | None = None
    ) -> NewKey: ...

    def authenticate(self, api_key: str) -> Account | None: ...

    def authenticate_key(self, api_key: str) -> AuthenticatedKey | None: ...

    def get(self, account_id: str) -> Account | None: ...

    def account_ids(self) -> list[str]: ...

    def create_key(self, account_id: str) -> NewKey: ...

    def create_public_key(self, account_id: str, allowed_origins: Sequence[str]) -> NewKey: ...

    def list_keys(self, account_id: str) -> list[KeyInfo]: ...

    def public_origin_known(self, origin: str) -> bool: ...

    def revoke_key(self, account_id: str, key_hint: str) -> bool: ...

    def set_vector_profile(self, account_id: str, vector_profile: VectorProfile) -> Account | None: ...

    def set_plan(self, account_id: str, plan: Plan) -> Account | None: ...

    def set_searchable_attributes(self, account_id: str, keys: Sequence[str] | None) -> Account | None: ...


class SqlAccountStore(SqlStore):
    """The store's queries, for any ``Database``."""

    def create_account(
        self, name: str, vector_profile: VectorProfile = DEFAULT_VECTOR_PROFILE, owner_subject: str | None = None
    ) -> NewKey:
        clean = " ".join(name.split())
        if not 1 <= len(clean) <= 120:
            raise ValueError("account name must be 1 to 120 characters")
        _check_profile(vector_profile)
        account = Account(
            account_id=f"acct-{secrets.token_hex(8)}", name=clean, created_at=_now(), vector_profile=vector_profile
        )
        try:
            self._db.execute(
                "INSERT INTO accounts (account_id, name, created_at, vector_profile, owner_subject) "
                "VALUES (?, ?, ?, ?, ?)",
                (account.account_id, account.name, account.created_at.isoformat(), account.vector_profile,
                 owner_subject),
            )
        except self._db.IntegrityError:
            raise AccountExists("an account already exists for this owner") from None
        return self.create_key(account.account_id)

    def create_key(self, account_id: str) -> NewKey:
        account = self.get(account_id)
        if account is None:
            raise KeyError(account_id)
        api_key = KEY_PREFIX + secrets.token_urlsafe(32)
        hint = api_key[-6:]
        self._db.execute(
            "INSERT INTO api_keys (key_hash, account_id, key_hint, created_at) VALUES (?, ?, ?, ?)",
            (hash_key(api_key), account_id, hint, _now().isoformat()),
        )
        return NewKey(account=account, api_key=api_key, key_hint=hint)

    def create_public_key(self, account_id: str, allowed_origins: Sequence[str]) -> NewKey:
        origins = tuple(dict.fromkeys(allowed_origins))
        if not 1 <= len(origins) <= MAX_KEY_ORIGINS:
            raise ValueError(f"a public key needs 1 to {MAX_KEY_ORIGINS} allowed origins")
        account = self.get(account_id)
        if account is None:
            raise KeyError(account_id)
        api_key = PUBLIC_KEY_PREFIX + secrets.token_urlsafe(32)
        hint = api_key[-6:]
        digest = hash_key(api_key)
        with self._db.transaction() as tx:
            tx.execute(
                "INSERT INTO api_keys (key_hash, account_id, key_hint, created_at, kind) VALUES (?, ?, ?, ?, 'public')",
                (digest, account_id, hint, _now().isoformat()),
            )
            for origin in origins:
                tx.execute(
                    "INSERT INTO api_key_origins (key_hash, account_id, origin) VALUES (?, ?, ?)",
                    (digest, account_id, origin),
                )
        return NewKey(account=account, api_key=api_key, key_hint=hint, kind="public", allowed_origins=origins)

    def authenticate_key(self, api_key: str) -> AuthenticatedKey | None:
        if len(api_key) > 128:
            return None
        if api_key.startswith(KEY_PREFIX):
            kind: KeyKind = "secret"
        elif api_key.startswith(PUBLIC_KEY_PREFIX):
            kind = "public"
        else:
            return None
        digest = hash_key(api_key)
        with self._db.session() as db:
            row = db.execute(
                "SELECT k.key_hash, k.kind, a.account_id, a.name, a.created_at, a.vector_profile, a.plan, "
                "a.searchable_attributes FROM api_keys k "
                "JOIN accounts a ON a.account_id = k.account_id WHERE k.key_hash = ? AND k.revoked_at IS NULL",
                (digest,),
            ).first
            if row is None or not hmac.compare_digest(row[0], digest) or row[1] != kind:
                return None
            origins: tuple[str, ...] = ()
            if kind == "public":
                origins = self._origins(db, digest)
        return AuthenticatedKey(account=_account(row[2:]), kind=kind, key_hash=digest, allowed_origins=origins)

    def authenticate(self, api_key: str) -> Account | None:
        """The account for a secret key; None for anything else, public keys included (default deny)."""
        key = self.authenticate_key(api_key)
        return key.account if key is not None and key.kind == "secret" else None

    def _origins(self, db: Session, digest: str) -> tuple[str, ...]:
        rows = db.execute(
            f"SELECT origin FROM api_key_origins WHERE key_hash = ? ORDER BY {self._db.row_order}", (digest,)
        ).rows
        return tuple(row[0] for row in rows)

    def list_keys(self, account_id: str) -> list[KeyInfo]:
        with self._db.session() as db:
            rows = db.execute(
                "SELECT key_hash, key_hint, kind, created_at FROM api_keys WHERE account_id = ? AND revoked_at IS NULL "
                f"ORDER BY created_at, {self._db.row_order}",
                (account_id,),
            ).rows
            found = {digest: self._origins(db, digest) for digest, _, kind, _ in rows if kind == "public"}
        return [
            KeyInfo(
                key_hint=hint, kind="public" if kind == "public" else "secret",
                created_at=datetime.fromisoformat(created), allowed_origins=found.get(digest, ()),
            )
            for digest, hint, kind, created in rows
        ]

    def public_origin_known(self, origin: str) -> bool:
        return self._db.execute(
            "SELECT 1 FROM api_key_origins o JOIN api_keys k ON k.key_hash = o.key_hash "
            "WHERE o.origin = ? AND k.revoked_at IS NULL AND k.kind = 'public' LIMIT 1",
            (origin,),
        ).first is not None

    def get(self, account_id: str) -> Account | None:
        row = self._db.execute(
            "SELECT account_id, name, created_at, vector_profile, plan, searchable_attributes FROM accounts "
            "WHERE account_id = ?",
            (account_id,),
        ).first
        return None if row is None else _account(row)

    def account_ids(self) -> list[str]:
        """Every account's ID, for background jobs."""
        return [str(row[0]) for row in self._db.execute("SELECT account_id FROM accounts ORDER BY account_id").rows]

    def revoke_key(self, account_id: str, key_hint: str) -> bool:
        return self._db.execute(
            "UPDATE api_keys SET revoked_at = ? WHERE account_id = ? AND key_hint = ? AND revoked_at IS NULL",
            (_now().isoformat(), account_id, key_hint),
        ).rowcount > 0

    def set_vector_profile(self, account_id: str, vector_profile: VectorProfile) -> Account | None:
        _check_profile(vector_profile)
        self._db.execute("UPDATE accounts SET vector_profile = ? WHERE account_id = ?", (vector_profile, account_id))
        return self.get(account_id)

    def set_plan(self, account_id: str, plan: Plan) -> Account | None:
        if plan not in PLANS:
            raise ValueError(f"plan must be one of {', '.join(PLANS)}")
        self._db.execute("UPDATE accounts SET plan = ? WHERE account_id = ?", (plan, account_id))
        return self.get(account_id)

    def set_searchable_attributes(self, account_id: str, keys: Sequence[str] | None) -> Account | None:
        stored = None if keys is None else json.dumps(list(keys))
        self._db.execute("UPDATE accounts SET searchable_attributes = ? WHERE account_id = ?", (stored, account_id))
        return self.get(account_id)


class SqliteAccountStore(SqlAccountStore):
    def __init__(self, path: str | Path) -> None:
        db = SqliteDatabase(path)
        db.script(_SCHEMA)
        columns = db.columns("accounts")
        if "vector_profile" not in columns:  # a database created before vector profiles existed
            db.execute("ALTER TABLE accounts ADD COLUMN vector_profile TEXT NOT NULL DEFAULT 'accurate'")
        if "owner_subject" not in columns:  # a database created before sign-up protection existed
            db.execute("ALTER TABLE accounts ADD COLUMN owner_subject TEXT")
        if "plan" not in columns:  # a database created before plans existed
            db.execute("ALTER TABLE accounts ADD COLUMN plan TEXT NOT NULL DEFAULT 'free'")
        if "searchable_attributes" not in columns:  # a database created before searchable attributes existed
            db.execute("ALTER TABLE accounts ADD COLUMN searchable_attributes TEXT")
        if "kind" not in db.columns("api_keys"):  # a database created before public keys existed
            db.execute("ALTER TABLE api_keys ADD COLUMN kind TEXT NOT NULL DEFAULT 'secret'")
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS accounts_owner ON accounts(owner_subject) WHERE owner_subject IS NOT NULL"
        )
        super().__init__(db, owns_db=True)


def _check_profile(vector_profile: str) -> None:
    if vector_profile not in VECTOR_PROFILES:
        raise ValueError(f"vector profile must be one of {', '.join(VECTOR_PROFILES)}")


def _account(row: tuple) -> Account:  # type: ignore[type-arg]
    profile = row[3] if row[3] in VECTOR_PROFILES else DEFAULT_VECTOR_PROFILE
    plan: Plan = row[4] if row[4] in PLANS else DEFAULT_PLAN
    searchable = None if row[5] is None else tuple(json.loads(row[5]))
    return Account(
        account_id=row[0], name=row[1], created_at=datetime.fromisoformat(row[2]), vector_profile=profile, plan=plan,
        searchable_attributes=searchable,
    )


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)
