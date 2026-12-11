"""Customer accounts and API keys for the self-serve catalogue API.

Stored in SQLite with Python's built-in ``sqlite3``, behind the ``AccountStore`` protocol so a Postgres store can
replace it later. API keys are random (256 bits) and only their SHA-256 digest is stored: a key is shown once, when
it is created, and cannot be read back. Each account's products live in their own OpenSearch index, named from the
account ID, so one account can never search or change another's catalogue. Each account also chooses a vector
profile (``accurate``, ``compact`` or ``exact``), which decides how its product vectors are indexed.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Protocol, get_args

from app.opensearch.products import (
    DEFAULT_VECTOR_PROFILE,
    PRODUCT_INDEX_PREFIX,
    PRODUCT_MAPPING_VERSION,
    VECTOR_PROFILES,
    VectorProfile,
)

KEY_PREFIX = "dsk_"
Plan = Literal["free", "usage"]
PLANS: tuple[str, ...] = get_args(Plan)
DEFAULT_PLAN: Plan = "free"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    vector_profile TEXT NOT NULL DEFAULT 'accurate',
    owner_subject TEXT,
    plan TEXT NOT NULL DEFAULT 'free'
);
CREATE TABLE IF NOT EXISTS api_keys (
    key_hash TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(account_id),
    key_hint TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS api_keys_account ON api_keys(account_id);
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

    @property
    def product_index(self) -> str:
        return product_index_for(self.account_id)


@dataclass(frozen=True)
class NewKey:
    account: Account
    api_key: str  # the only time the plain key exists outside the caller's hands
    key_hint: str


def product_index_for(account_id: str) -> str:
    return f"{PRODUCT_INDEX_PREFIX}-{PRODUCT_MAPPING_VERSION}-{account_id}"


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


class AccountStore(Protocol):
    def create_account(
        self, name: str, vector_profile: VectorProfile = DEFAULT_VECTOR_PROFILE, owner_subject: str | None = None
    ) -> NewKey: ...

    def authenticate(self, api_key: str) -> Account | None: ...

    def get(self, account_id: str) -> Account | None: ...

    def create_key(self, account_id: str) -> NewKey: ...

    def revoke_key(self, account_id: str, key_hint: str) -> bool: ...

    def set_vector_profile(self, account_id: str, vector_profile: VectorProfile) -> Account | None: ...

    def set_plan(self, account_id: str, plan: Plan) -> Account | None: ...


class SqliteAccountStore:
    def __init__(self, path: str | Path) -> None:
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(_SCHEMA)
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(accounts)")}
        if "vector_profile" not in columns:  # a database created before vector profiles existed
            self._db.execute("ALTER TABLE accounts ADD COLUMN vector_profile TEXT NOT NULL DEFAULT 'accurate'")
        if "owner_subject" not in columns:  # a database created before sign-up protection existed
            self._db.execute("ALTER TABLE accounts ADD COLUMN owner_subject TEXT")
        if "plan" not in columns:  # a database created before plans existed
            self._db.execute("ALTER TABLE accounts ADD COLUMN plan TEXT NOT NULL DEFAULT 'free'")
        self._db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS accounts_owner ON accounts(owner_subject) WHERE owner_subject IS NOT NULL"
        )
        self._lock = threading.Lock()

    def close(self) -> None:
        self._db.close()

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
        with self._lock:
            try:
                self._db.execute(
                    "INSERT INTO accounts (account_id, name, created_at, vector_profile, owner_subject) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (account.account_id, account.name, account.created_at.isoformat(), account.vector_profile,
                     owner_subject),
                )
            except sqlite3.IntegrityError:
                raise AccountExists("an account already exists for this owner") from None
        return self.create_key(account.account_id)

    def create_key(self, account_id: str) -> NewKey:
        account = self.get(account_id)
        if account is None:
            raise KeyError(account_id)
        api_key = KEY_PREFIX + secrets.token_urlsafe(32)
        hint = api_key[-6:]
        with self._lock:
            self._db.execute(
                "INSERT INTO api_keys (key_hash, account_id, key_hint, created_at) VALUES (?, ?, ?, ?)",
                (hash_key(api_key), account_id, hint, _now().isoformat()),
            )
        return NewKey(account=account, api_key=api_key, key_hint=hint)

    def authenticate(self, api_key: str) -> Account | None:
        if not api_key.startswith(KEY_PREFIX) or len(api_key) > 128:
            return None
        digest = hash_key(api_key)
        with self._lock:
            row = self._db.execute(
                "SELECT k.key_hash, a.account_id, a.name, a.created_at, a.vector_profile, a.plan FROM api_keys k "
                "JOIN accounts a ON a.account_id = k.account_id WHERE k.key_hash = ? AND k.revoked_at IS NULL",
                (digest,),
            ).fetchone()
        if row is None or not hmac.compare_digest(row[0], digest):
            return None
        return _account(row[1:])

    def get(self, account_id: str) -> Account | None:
        with self._lock:
            row = self._db.execute(
                "SELECT account_id, name, created_at, vector_profile, plan FROM accounts WHERE account_id = ?", (account_id,)
            ).fetchone()
        return None if row is None else _account(row)

    def revoke_key(self, account_id: str, key_hint: str) -> bool:
        with self._lock:
            cursor = self._db.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE account_id = ? AND key_hint = ? AND revoked_at IS NULL",
                (_now().isoformat(), account_id, key_hint),
            )
        return cursor.rowcount > 0

    def set_vector_profile(self, account_id: str, vector_profile: VectorProfile) -> Account | None:
        _check_profile(vector_profile)
        with self._lock:
            self._db.execute("UPDATE accounts SET vector_profile = ? WHERE account_id = ?", (vector_profile, account_id))
        return self.get(account_id)

    def set_plan(self, account_id: str, plan: Plan) -> Account | None:
        if plan not in PLANS:
            raise ValueError(f"plan must be one of {', '.join(PLANS)}")
        with self._lock:
            self._db.execute("UPDATE accounts SET plan = ? WHERE account_id = ?", (plan, account_id))
        return self.get(account_id)


def _check_profile(vector_profile: str) -> None:
    if vector_profile not in VECTOR_PROFILES:
        raise ValueError(f"vector profile must be one of {', '.join(VECTOR_PROFILES)}")


def _account(row: tuple) -> Account:  # type: ignore[type-arg]
    profile = row[3] if row[3] in VECTOR_PROFILES else DEFAULT_VECTOR_PROFILE
    plan: Plan = row[4] if row[4] in PLANS else DEFAULT_PLAN
    return Account(
        account_id=row[0], name=row[1], created_at=datetime.fromisoformat(row[2]), vector_profile=profile, plan=plan
    )


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)
