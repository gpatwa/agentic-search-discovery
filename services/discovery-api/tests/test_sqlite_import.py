"""The start-up copy from SQLite to Postgres (app.accounts.sqlite_import). The Postgres cases need
DISCOVERY_TEST_POSTGRES_URL (tests/conftest.py); CI runs them."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.conftest import POSTGRES_URL, Backend, needs_postgres
from tests.test_copy_to_postgres import _pg_counts, _sqlite_counts, source  # noqa: F401 - source is a fixture

from app.accounts import copy_to_postgres, sqlite_import
from app.accounts.sqlite_import import SqliteCopyFailed, copy_once
from app.config import settings_from_env

PASSWORD = "s3cret-not-real"
# The module globals create_app sets; restored after each test that calls it.
CATALOG_STATE = (
    "storage", "store", "client", "signup_mode", "signup_verifier", "embedder", "vector_weight", "cjk_vector_weight",
    "query_log", "merchandising", "rebuilds", "rebuild_runner", "usage", "writer",
)


class Untouchable:
    """A storage that fails the test if the copy looks at it."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"the copy touched the storage ({name})")


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _settings(postgres: Backend, sqlite: Path, **extra: str):  # type: ignore[no-untyped-def]
    return settings_from_env({**postgres.env, "DISCOVERY_ACCOUNTS_DB": str(sqlite), **extra})


def _marker(postgres: Backend) -> list[tuple]:
    return postgres.query("SELECT name FROM discovery_migrations WHERE name = ?", (copy_to_postgres.COPIED_MARKER,))


def _keep_app_state(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routes import catalog, home, products, search  # noqa: PLC0415

    for module in (search, products, home):
        monkeypatch.setattr(module, "service", module.service)
    for name in CATALOG_STATE:
        monkeypatch.setattr(catalog, name, getattr(catalog, name))


# No Postgres needed --------------------------------------------------------------------------------------------


def _plain(**values: object) -> SimpleNamespace:
    """Settings without validation, which would need the Postgres driver to check the URL."""
    base = {"role": "all", "database_url": None, "accounts_db_path": None, "database_schema": "discovery"}
    return SimpleNamespace(**{**base, **values})


def test_the_data_role_never_copies(tmp_path):
    settings = _plain(
        database_url=f"postgresql://u:{PASSWORD}@h/d", accounts_db_path=str(tmp_path / "a.db"), role="data"
    )
    assert copy_once(Untouchable(), settings) == sqlite_import.DATA_ROLE  # type: ignore[arg-type]


def test_nothing_happens_without_both_settings(tmp_path):
    only_url = _plain(database_url="postgresql://h/d")
    assert copy_once(Untouchable(), only_url) == sqlite_import.NOT_CONFIGURED  # type: ignore[arg-type]
    only_file = _plain(accounts_db_path=str(tmp_path / "a.db"))
    assert copy_once(Untouchable(), only_file) == sqlite_import.NOT_CONFIGURED  # type: ignore[arg-type]


# Postgres ------------------------------------------------------------------------------------------------------


@needs_postgres
def test_an_empty_target_is_copied_once_and_the_file_is_unchanged(source, postgres, caplog):  # noqa: F811
    before = _digest(source.path)
    expected = _sqlite_counts(source.path)
    settings = _settings(postgres, source.path)
    with caplog.at_level(logging.INFO, logger="app.accounts.sqlite_import"):
        assert copy_once(postgres.storage, settings) == sqlite_import.COPIED
    assert _pg_counts(postgres) == expected
    assert _marker(postgres)
    assert "remove it and unset DISCOVERY_ACCOUNTS_DB" in caplog.text
    store = postgres.storage.accounts()
    key = store.authenticate_key(source.secret_key)
    assert key is not None and key.account.account_id == source.account_id
    assert _digest(source.path) == before  # read-only: never changed
    assert source.path.exists()


@needs_postgres
def test_a_second_start_does_not_copy_even_after_the_tables_are_emptied(source, postgres, caplog):  # noqa: F811
    settings = _settings(postgres, source.path)
    assert copy_once(postgres.storage, settings) == sqlite_import.COPIED
    first = _pg_counts(postgres)
    assert copy_once(postgres.another(), settings) == sqlite_import.ALREADY_COPIED
    assert _pg_counts(postgres) == first
    postgres.storage.purge_account(source.account_id)
    postgres.storage.purge_account(source.other_account_id)
    with caplog.at_level(logging.INFO, logger="app.accounts.sqlite_import"):
        assert copy_once(postgres.storage, settings) == sqlite_import.ALREADY_COPIED
    assert "can be removed" in caplog.text
    assert postgres.query("SELECT COUNT(*) FROM accounts") == [(0,)]


@needs_postgres
def test_a_target_with_data_is_left_alone(source, postgres, caplog):  # noqa: F811
    existing = postgres.storage.accounts().create_account("Already here")
    before = _pg_counts(postgres)
    with caplog.at_level(logging.WARNING, logger="app.accounts.sqlite_import"):
        assert copy_once(postgres.storage, _settings(postgres, source.path)) == sqlite_import.NOT_EMPTY
    assert "accounts (1 rows)" in caplog.text and "never merges" in caplog.text
    assert _pg_counts(postgres) == before
    assert not _marker(postgres)
    assert postgres.storage.accounts().authenticate_key(existing.api_key) is not None


@needs_postgres
def test_a_missing_or_empty_file_copies_nothing(tmp_path, postgres):
    settings = _settings(postgres, tmp_path / "nope.db")
    assert copy_once(postgres.storage, settings) == sqlite_import.NO_FILE
    empty = tmp_path / "empty.db"
    import sqlite3  # noqa: PLC0415

    sqlite3.connect(empty).execute("CREATE TABLE accounts (account_id TEXT)").connection.close()
    assert copy_once(postgres.storage, _settings(postgres, empty)) == sqlite_import.EMPTY_FILE
    assert not _marker(postgres) and set(_pg_counts(postgres).values()) == {0}


@needs_postgres
def test_a_failure_rolls_back_and_blocks_start_up(source, postgres, monkeypatch):  # noqa: F811
    real = copy_to_postgres._insert
    calls = []

    def flaky(session, table, rows):  # type: ignore[no-untyped-def]
        calls.append(table.name)
        if len(calls) >= 3:  # every later run fails too, so the start-up below fails the same way
            raise RuntimeError("disk on fire")
        real(session, table, rows)

    monkeypatch.setattr(copy_to_postgres, "_insert", flaky)
    with pytest.raises(SqliteCopyFailed) as failed:
        copy_once(postgres.storage, _settings(postgres, source.path))
    message = str(failed.value)
    assert "disk on fire" in message and str(source.path) in message and "does not start" in message
    assert failed.value.__suppress_context__
    assert set(_pg_counts(postgres).values()) == {0}
    assert not _marker(postgres)

    # The API itself refuses to start, and says why without the URL.
    _keep_app_state(monkeypatch)
    postgres.setenv(monkeypatch)
    monkeypatch.setenv("DISCOVERY_ACCOUNTS_DB", str(source.path))
    from app.main import create_app  # noqa: PLC0415

    with pytest.raises(SqliteCopyFailed) as at_start:
        create_app()
    assert POSTGRES_URL is not None and POSTGRES_URL not in str(at_start.value)
    assert set(_pg_counts(postgres).values()) == {0}


@needs_postgres
def test_a_schema_mismatch_blocks_start_up(source, postgres):  # noqa: F811
    import sqlite3  # noqa: PLC0415

    connection = sqlite3.connect(source.path)
    connection.execute("ALTER TABLE accounts ADD COLUMN from_the_future TEXT")
    connection.commit()
    connection.close()
    with pytest.raises(SqliteCopyFailed, match="from_the_future"):
        copy_once(postgres.storage, _settings(postgres, source.path))
    assert set(_pg_counts(postgres).values()) == {0}


@needs_postgres
def test_the_api_copies_at_start_up_and_serves_the_copy(source, postgres, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from app.main import create_app  # noqa: PLC0415

    _keep_app_state(monkeypatch)
    postgres.setenv(monkeypatch)
    monkeypatch.setenv("DISCOVERY_ACCOUNTS_DB", str(source.path))
    app = create_app()
    from app.routes import catalog  # noqa: PLC0415

    try:
        assert _marker(postgres)
        with TestClient(app) as client:  # leaving it stops the rebuild runner
            assert client.get("/health").status_code == 200
            # The catalogue routes also need OpenSearch (503 here), so ask the store the app serves from.
            key = catalog.store.authenticate_key(source.secret_key)
            assert key is not None and key.account.account_id == source.account_id
    finally:
        catalog.storage.close()
    assert postgres.query("SELECT COUNT(*) FROM accounts") == [(2,)]


@needs_postgres
def test_the_data_role_starts_without_copying(source, postgres, monkeypatch):  # noqa: F811
    from app.main import create_app  # noqa: PLC0415

    _keep_app_state(monkeypatch)
    postgres.setenv(monkeypatch)
    monkeypatch.setenv("DISCOVERY_ACCOUNTS_DB", str(source.path))
    monkeypatch.setenv("DISCOVERY_ROLE", "data")
    create_app()
    from app.routes import catalog  # noqa: PLC0415

    catalog.storage.close()
    assert postgres.query("SELECT COUNT(*) FROM accounts") == [(0,)]
    assert not _marker(postgres)


@needs_postgres
def test_two_hosts_starting_at_once_copy_exactly_once(source, postgres, monkeypatch):  # noqa: F811
    real = copy_to_postgres._insert

    def slow(session, table, rows):  # type: ignore[no-untyped-def]
        time.sleep(0.05)  # hold the lock long enough for the other host to arrive and wait
        real(session, table, rows)

    monkeypatch.setattr(copy_to_postgres, "_insert", slow)
    settings = _settings(postgres, source.path)
    hosts = [postgres.another(), postgres.another()]
    start = threading.Barrier(len(hosts))
    outcomes: list[str] = []
    errors: list[BaseException] = []

    def run(storage):  # type: ignore[no-untyped-def]
        start.wait()
        try:
            outcomes.append(copy_once(storage, settings))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(host,)) for host in hosts]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not errors
    assert sorted(outcomes) == sorted([sqlite_import.COPIED, sqlite_import.ALREADY_COPIED])
    assert _pg_counts(postgres) == _sqlite_counts(source.path)
    assert len(_marker(postgres)) == 1


@needs_postgres
def test_the_command_records_the_copy_so_start_up_does_not_repeat_it(source, postgres, monkeypatch):  # noqa: F811
    postgres.setenv(monkeypatch)
    assert copy_to_postgres.main(["--sqlite", str(source.path)]) == 0
    assert _marker(postgres)
    assert copy_once(postgres.storage, _settings(postgres, source.path)) == sqlite_import.ALREADY_COPIED
