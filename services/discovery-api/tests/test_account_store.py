"""Account store: keys are shown once, stored hashed, and revocable."""

from __future__ import annotations

import pytest

from app.accounts import KEY_PREFIX, product_index_for


def test_create_account_returns_a_working_key_stored_only_as_a_hash(backend) -> None:
    store = backend.accounts()
    created = store.create_account("  Acme   Outdoor ")

    assert created.account.name == "Acme Outdoor"
    assert created.api_key.startswith(KEY_PREFIX) and created.key_hint == created.api_key[-6:]
    assert store.authenticate(created.api_key) == created.account
    raw = backend.query("SELECT key_hash FROM api_keys")
    assert raw and all(created.api_key not in row[0] for row in raw)


def test_unknown_malformed_and_revoked_keys_are_refused(backend) -> None:
    store = backend.accounts()
    first = store.create_account("Acme")
    second = store.create_key(first.account.account_id)

    assert store.authenticate(KEY_PREFIX + "nope") is None
    assert store.authenticate("not-a-key") is None
    assert store.authenticate(KEY_PREFIX + "x" * 200) is None
    assert store.revoke_key(first.account.account_id, first.key_hint)
    assert store.authenticate(first.api_key) is None
    assert store.authenticate(second.api_key) == first.account
    assert not store.revoke_key(first.account.account_id, first.key_hint)


def test_accounts_cannot_revoke_each_others_keys(backend) -> None:
    store = backend.accounts()
    a, b = store.create_account("A"), store.create_account("B")

    assert not store.revoke_key(a.account.account_id, b.key_hint)
    assert store.authenticate(b.api_key) == b.account


def test_accounts_survive_reopening_and_get_their_own_index(backend) -> None:
    created = backend.accounts().create_account("Acme")
    reopened = backend.another().accounts()

    assert reopened.authenticate(created.api_key) == created.account
    assert created.account.product_index == product_index_for(created.account.account_id)
    assert created.account.product_index == created.account.product_index.lower()


def test_blank_or_long_names_are_rejected(backend) -> None:
    store = backend.accounts()
    for name in ("   ", "x" * 121):
        with pytest.raises(ValueError):
            store.create_account(name)


def test_vector_profile_defaults_changes_and_survives_an_old_database(tmp_path) -> None:
    import sqlite3

    import pytest as _pytest

    from app.accounts import SqliteAccountStore

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)  # the schema before vector profiles
    old.executescript(
        "CREATE TABLE accounts (account_id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL);"
        "INSERT INTO accounts VALUES ('acct-old', 'Old', '2026-12-01T00:00:00+00:00');"
    )
    old.commit()
    old.close()

    store = SqliteAccountStore(path)
    assert store.get("acct-old").vector_profile == "accurate"
    created = store.create_account("New", "compact")
    assert store.authenticate(created.api_key).vector_profile == "compact"
    assert store.set_vector_profile("acct-old", "exact").vector_profile == "exact"
    with _pytest.raises(ValueError):
        store.set_vector_profile("acct-old", "faiss")  # type: ignore[arg-type]
