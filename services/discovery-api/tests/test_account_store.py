"""SQLite account store: keys are shown once, stored hashed, and revocable."""

from __future__ import annotations

import sqlite3

import pytest

from app.accounts import KEY_PREFIX, SqliteAccountStore, product_index_for


def test_create_account_returns_a_working_key_stored_only_as_a_hash(tmp_path) -> None:
    path = tmp_path / "accounts.db"
    store = SqliteAccountStore(path)
    created = store.create_account("  Acme   Outdoor ")

    assert created.account.name == "Acme Outdoor"
    assert created.api_key.startswith(KEY_PREFIX) and created.key_hint == created.api_key[-6:]
    assert store.authenticate(created.api_key) == created.account
    raw = sqlite3.connect(path).execute("SELECT key_hash FROM api_keys").fetchall()
    assert raw and all(created.api_key not in row[0] for row in raw)


def test_unknown_malformed_and_revoked_keys_are_refused(tmp_path) -> None:
    store = SqliteAccountStore(tmp_path / "a.db")
    first = store.create_account("Acme")
    second = store.create_key(first.account.account_id)

    assert store.authenticate(KEY_PREFIX + "nope") is None
    assert store.authenticate("not-a-key") is None
    assert store.authenticate(KEY_PREFIX + "x" * 200) is None
    assert store.revoke_key(first.account.account_id, first.key_hint)
    assert store.authenticate(first.api_key) is None
    assert store.authenticate(second.api_key) == first.account
    assert not store.revoke_key(first.account.account_id, first.key_hint)


def test_accounts_cannot_revoke_each_others_keys(tmp_path) -> None:
    store = SqliteAccountStore(tmp_path / "a.db")
    a, b = store.create_account("A"), store.create_account("B")

    assert not store.revoke_key(a.account.account_id, b.key_hint)
    assert store.authenticate(b.api_key) == b.account


def test_accounts_survive_reopening_and_get_their_own_index(tmp_path) -> None:
    path = tmp_path / "a.db"
    created = SqliteAccountStore(path).create_account("Acme")
    reopened = SqliteAccountStore(path)

    assert reopened.authenticate(created.api_key) == created.account
    assert created.account.product_index == product_index_for(created.account.account_id)
    assert created.account.product_index == created.account.product_index.lower()


def test_blank_or_long_names_are_rejected(tmp_path) -> None:
    store = SqliteAccountStore(tmp_path / "a.db")
    for name in ("   ", "x" * 121):
        with pytest.raises(ValueError):
            store.create_account(name)
