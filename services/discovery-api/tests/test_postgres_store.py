"""What only Postgres has to get right: several hosts at once. Needs DISCOVERY_TEST_POSTGRES_URL (tests/conftest.py)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError
from tests.conftest import POSTGRES_URL, needs_postgres

from app.accounts import RebuildActive
from app.accounts.store import AccountExists
from app.analytics import EventInput, SearchEvent
from app.config import DiscoverySettings, settings_from_env
from app.merchandising import LimitReached, SynonymBody
from app.merchandising import store as merchandising_store
from app.storage import StorageUnavailable, migrate
from app.storage.postgres import PostgresDatabase
from app.storage.stores import PostgresStorage, SqliteStorage, open_storage

SYNONYMS = SynonymBody(kind="two_way", terms=("sofa", "couch"))
SECRET = "hunter2-not-real"


def _together(count: int, work) -> list:  # type: ignore[no-untyped-def]
    """Run ``work(i)`` in ``count`` threads that start at the same moment; exceptions are returned, not raised."""
    barrier = threading.Barrier(count)

    def run(index: int):  # type: ignore[no-untyped-def]
        barrier.wait()
        try:
            return work(index)
        except Exception as exc:  # noqa: BLE001
            return exc

    with ThreadPoolExecutor(count) as pool:
        return list(pool.map(run, range(count)))


def _blocked_backends(postgres) -> int:
    return postgres.query(
        "SELECT COUNT(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
        "WHERE NOT l.granted AND a.datname = current_database()"
    )[0][0]


def _wait_until_blocked(postgres) -> None:
    deadline = time.monotonic() + 5
    while not _blocked_backends(postgres):
        assert time.monotonic() < deadline, "the other connection never waited for the lock"
        time.sleep(0.01)


# Leases and jobs -------------------------------------------------------------------------------------------------

@needs_postgres
def test_only_one_of_many_hosts_gets_the_lease(postgres) -> None:
    stores = [postgres.another().rebuilds() for _ in range(6)]
    for round_ in range(10):
        account = f"acct-{round_}"
        won = _together(6, lambda i: stores[i].acquire(account, f"h{i}", "write", 60))
        assert sorted(won) == [False] * 5 + [True]
        winner = won.index(True)
        stores[winner].release(account, f"h{winner}")
        assert stores[(winner + 1) % 6].acquire(account, "next", "rebuild", 60)


@needs_postgres
def test_an_uncommitted_lease_makes_the_second_connection_wait_then_lose(postgres) -> None:
    second = postgres.another().rebuilds()
    with ThreadPoolExecutor(1) as pool:
        with postgres.database().transaction() as tx:
            tx.execute(
                "INSERT INTO account_leases VALUES (?, ?, ?, ?)", ("acct", "h1", "rebuild", tx.now() + 60)
            )
            attempt = pool.submit(second.acquire, "acct", "h2", "write", 60)
            _wait_until_blocked(postgres)
            assert not attempt.done()
        assert attempt.result(5) is False
    assert second.holder_purpose("acct") == "rebuild"


@needs_postgres
def test_expiry_uses_the_databases_clock_not_the_hosts(postgres, monkeypatch) -> None:
    store = postgres.rebuilds()
    assert store.acquire("acct", "h1", "rebuild", 60)
    job = store.create("acct", "accurate")
    assert store.mark_running(job.job_id)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 86_400)  # this host's clock is a day fast
    assert not postgres.another().rebuilds().acquire("acct", "h2", "write", 60)
    assert store.fail_stale(60) == 0
    assert abs(store.get("acct", job.job_id).created_at.timestamp() - real()) < 60


@needs_postgres
def test_another_host_takes_over_a_dead_hosts_job_and_lease(postgres) -> None:
    dead, alive = postgres.rebuilds(), postgres.another().rebuilds()
    job = dead.create("acct", "accurate")
    assert dead.mark_running(job.job_id) and dead.acquire("acct", "dead", "rebuild", 0.2)
    with pytest.raises(RebuildActive):
        alive.create("acct", "exact")
    time.sleep(0.3)  # no heartbeat and no renewal
    assert alive.fail_stale(0.2, "acct") == 1
    successor = alive.create("acct", "exact")
    assert alive.acquire("acct", "alive", "rebuild", 60)
    # The dead host comes back: it must learn it lost, and cannot change either job.
    assert not dead.renew("acct", "dead", 60)
    dead.progress(job.job_id, 5, 10)
    dead.finish(job.job_id, ok=True, documents=10)
    ended = dead.get("acct", job.job_id)
    assert (ended.status, ended.error, ended.documents_done) == ("failed", "interrupted", 0)
    assert dead.active("acct").job_id == successor.job_id


@needs_postgres
def test_a_sweep_on_another_host_leaves_a_job_whose_owner_is_beating(postgres) -> None:
    a, b = postgres.rebuilds(), postgres.another().rebuilds()
    a.touch_owner("owner-a", "host-a")
    b.touch_owner("owner-b", "host-b")
    job = a.create("acct", "accurate", "owner-a")
    time.sleep(0.5)  # the job is now older than the cutoff, by the database's clock
    a.touch_owner("owner-a", "host-a")
    assert b.fail_stale(0.3) == 0  # host B starting up leaves A's long-queued job alone
    assert b.get("acct", job.job_id).status == "queued"
    time.sleep(0.5)  # A stops beating
    assert b.fail_stale(0.3) == 1
    ended = b.get("acct", job.job_id)
    assert (ended.status, ended.error) == ("failed", "interrupted")


@needs_postgres
def test_hosts_creating_a_job_at_once_leave_exactly_one(postgres) -> None:
    stores = [postgres.another().rebuilds() for _ in range(6)]
    results = _together(6, lambda i: stores[i].create("acct", "accurate"))
    assert sum(isinstance(r, RebuildActive) for r in results) == 5
    assert postgres.query("SELECT COUNT(*) FROM rebuild_jobs") == [(1,)]


# Accounts, limits and counters -----------------------------------------------------------------------------------

@needs_postgres
def test_concurrent_key_creation_gives_every_caller_a_working_key(postgres) -> None:
    stores = [postgres.another().accounts() for _ in range(4)]
    account = stores[0].create_account("Acme").account
    keys = _together(24, lambda i: (
        stores[i % 4].create_key(account.account_id) if i % 2
        else stores[i % 4].create_public_key(account.account_id, ["https://a.example.com", "https://b.example.com"])
    ))
    assert len({key.api_key for key in keys}) == 24
    for key in keys:
        found = stores[0].authenticate_key(key.api_key)
        assert (found.kind, found.allowed_origins) == (key.kind, key.allowed_origins)
    assert len(stores[0].list_keys(account.account_id)) == 25


@needs_postgres
def test_one_sign_in_gets_one_account_when_two_hosts_race(postgres) -> None:
    stores = [postgres.another().accounts() for _ in range(4)]
    results = _together(4, lambda i: stores[i].create_account("Acme", owner_subject="iss|1"))
    assert sum(isinstance(r, AccountExists) for r in results) == 3
    assert postgres.query("SELECT COUNT(*) FROM accounts") == [(1,)]


@needs_postgres
def test_caps_are_exact_across_hosts(postgres, monkeypatch) -> None:
    storages = [postgres.another() for _ in range(4)]
    usage = [s.usage() for s in storages]
    assert _together(20, lambda i: usage[i % 4].record_search("acct", 7)).count(True) == 7
    assert usage[0].get("acct").searches == 7
    monkeypatch.setattr(merchandising_store, "MAX_SYNONYM_SETS", 3)
    merch = [s.merchandising() for s in storages]
    results = _together(8, lambda i: merch[i % 4].create_synonyms("acct", SYNONYMS))
    assert sum(isinstance(r, LimitReached) for r in results) == 5
    assert len(merch[0].list_synonyms("acct")) == 3


# Deletion with requests still running ----------------------------------------------------------------------------

@needs_postgres
def test_an_insert_in_progress_is_purged_with_the_account(postgres) -> None:
    aid = postgres.accounts().create_account("Acme").account.account_id
    postgres.storage.guard()
    other = postgres.another()
    with ThreadPoolExecutor(1) as pool:
        with postgres.database().transaction() as tx:
            tx.execute("INSERT INTO synonym_sets (synonym_id, account_id, body, created_at) VALUES ('s', ?, '{}', '')", (aid,))
            purge = pool.submit(other.purge_account, aid)
            _wait_until_blocked(postgres)  # the deletion waits for the insert instead of missing it
        assert purge.result(5)["synonym_sets"] == 1
    assert set(postgres.counts(aid).values()) == {0}


@needs_postgres
def test_an_insert_during_the_purge_waits_and_is_dropped(postgres) -> None:
    aid = postgres.accounts().create_account("Acme").account.account_id
    postgres.storage.guard()
    other = postgres.another().merchandising()
    with ThreadPoolExecutor(1) as pool:
        with postgres.database().transaction() as tx:
            tx.execute("SELECT 1 FROM accounts WHERE account_id = ? FOR UPDATE", (aid,))
            tx.execute("DELETE FROM synonym_sets WHERE account_id = ?", (aid,))
            late = pool.submit(other.create_synonyms, aid, SYNONYMS)
            _wait_until_blocked(postgres)
            tx.execute("DELETE FROM api_keys WHERE account_id = ?", (aid,))
            tx.execute("DELETE FROM accounts WHERE account_id = ?", (aid,))
        late.result(5)  # silent, as on SQLite
    assert set(postgres.counts(aid).values()) == {0}


@needs_postgres
def test_writers_on_other_hosts_leave_nothing_behind_a_deletion(postgres) -> None:
    postgres.storage.guard()
    storages = [postgres.another() for _ in range(3)]
    logs, merch = [s.query_log() for s in storages], [s.merchandising() for s in storages]
    for _ in range(5):
        aid = postgres.accounts().create_account("Acme").account.account_id
        purged = threading.Event()

        def write(index: int) -> int:
            written = 0
            while not purged.is_set() or written < 5:
                event = SearchEvent(
                    account_id=aid, user_query="sofa", page=1, total_matches=1, result_count=1, retrieval="lexical",
                    match="all", latency_ms=1.0, hit_ids=("P1",),
                )
                logs[index].record(event)
                logs[index].record_events(aid, [EventInput("click", event.timestamp.isoformat(), event.query_id, "P1")])
                merch[index].create_synonyms(aid, SYNONYMS)
                written += 1
            return written

        with ThreadPoolExecutor(3) as pool:
            writers = [pool.submit(write, i) for i in range(3)]
            time.sleep(0.05)
            rows = storages[0].purge_account(aid)
            purged.set()
            assert all(w.result(10) for w in writers)
        assert rows["accounts"] == 1 and rows["query_log"] > 0
        assert set(postgres.counts(aid).values()) == {0}


# Migrations, text and the connection ------------------------------------------------------------------------------

@needs_postgres
def test_hosts_starting_together_migrate_once(postgres) -> None:
    schema = postgres.env["DISCOVERY_DATABASE_SCHEMA"]
    postgres.query(f'DROP SCHEMA "{schema}" CASCADE')

    def start(_: int) -> list[str]:
        storage = PostgresStorage(POSTGRES_URL, schema=schema, pool_size=2)
        storage.guard()
        storage.close()
        return storage.applied

    results = _together(4, start)
    assert sorted(results, key=len) == [[], [], [], ["0001_catalogue_stores", "0002_rebuild_owners", "0003_config_versions", "0004_query_suggestions", "0005_job_runs", "0006_merch_settings", "0007_rebuild_cancel", "0008_catalog_syncs", "0009_searchable_attributes"]]
    assert postgres.storage.db.migrate() == []


@needs_postgres
def test_a_role_without_ddl_rights_can_run_once_migrated(postgres) -> None:
    postgres.storage.guard()
    schema = postgres.env["DISCOVERY_DATABASE_SCHEMA"]
    role = f"{schema}_app"
    postgres.query(f'CREATE ROLE "{role}"')
    try:
        postgres.query(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"')
        postgres.query(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{schema}" TO "{role}"')
        separator = "&" if "?" in POSTGRES_URL else "?"
        limited = PostgresStorage(f"{POSTGRES_URL}{separator}options=-crole%3D{role}", schema=schema, pool_size=2)
        try:
            assert limited.applied == [] and limited.guard()
            assert limited.db.execute("SELECT current_user").rows == [(role,)]
            created = limited.accounts().create_account("Acme")
            limited.usage().record_search(created.account.account_id)
            assert limited.purge_account(created.account.account_id)["accounts"] == 1
        finally:
            limited.close()
    finally:
        postgres.query(f'DROP OWNED BY "{role}"')
        postgres.query(f'DROP ROLE "{role}"')


@needs_postgres
def test_other_schemas_tables_are_never_purged_or_guarded(postgres) -> None:
    schema = f"{postgres.env['DISCOVERY_DATABASE_SCHEMA']}_crm"
    postgres.query(f'CREATE SCHEMA "{schema}"')
    try:
        postgres.query(f'CREATE TABLE "{schema}".invoices (account_id TEXT)')
        postgres.query(f'INSERT INTO "{schema}".invoices VALUES (?)', ("acct",))
        assert "invoices" not in postgres.storage.guard()
        assert "invoices" not in postgres.storage.purge_account("acct")
        assert postgres.query(f'SELECT COUNT(*) FROM "{schema}".invoices') == [(1,)]
    finally:
        postgres.query(f'DROP SCHEMA "{schema}" CASCADE')


def test_a_nul_in_a_query_is_logged_and_text_sorts_by_bytes(backend) -> None:
    log = backend.query_log()
    for text in ("a\x00b", "zebra", "Ärger", "apple"):
        log.record(SearchEvent(
            account_id="a", user_query=text, page=1, total_matches=0, result_count=0, retrieval="lexical", match="all",
            latency_ms=1.0,
        ))
    found = [q.query for q in log.top_queries("a", datetime.now(timezone.utc) - timedelta(days=1), 10)]
    assert len(found) == 4 and [q for q in found if not q.startswith("a") or q == "apple"] == ["apple", "zebra", "ärger"]
    assert backend.rebuilds().get("a", "x\x00y") is None


@needs_postgres
def test_connections_dropped_by_the_server_are_replaced(postgres) -> None:
    store = postgres.accounts()
    created = store.create_account("Acme")
    with postgres.another().db.session() as admin:
        admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid <> pg_backend_pid() "
            "AND datname = current_database() AND query LIKE ?", ("%INSERT INTO api_keys%",),
        )
    assert store.authenticate(created.api_key) == created.account


def test_an_unreachable_or_malformed_database_fails_without_the_password() -> None:
    for url in (f"postgresql://u:{SECRET}@127.0.0.1:1/x", f"postgresql://u:{SECRET}%zz@127.0.0.1/x"):
        with pytest.raises(StorageUnavailable) as failed:
            PostgresDatabase(url, connect_seconds=0.2)
        assert SECRET not in str(failed.value) and failed.value.__suppress_context__


# Settings ---------------------------------------------------------------------------------------------------------

def test_the_backend_is_chosen_by_the_settings(tmp_path) -> None:
    assert open_storage(settings_from_env({})) is None
    env = {"DISCOVERY_ACCOUNTS_DB": str(tmp_path / "a.db"), "DISCOVERY_DATABASE_URL": ""}
    assert isinstance(open_storage(settings_from_env(env)), SqliteStorage)  # empty means unset
    settings = settings_from_env({"DISCOVERY_DATABASE_URL": "postgresql://h/d", "DISCOVERY_DATABASE_POOL_SIZE": "3"})
    assert (settings.has_accounts_database, settings.database_schema, settings.database_pool_size) == (True, "discovery", 3)


@needs_postgres
def test_the_url_wins_and_the_migrate_command_is_repeatable(postgres, monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setenv("DISCOVERY_ACCOUNTS_DB", str(tmp_path / "a.db"))
    for name, value in postgres.env.items():
        monkeypatch.setenv(name, value)
    storage = open_storage(settings_from_env())
    assert isinstance(storage, PostgresStorage) and not (tmp_path / "a.db").exists()
    storage.close()
    assert migrate.main() == 0 and "nothing" in capsys.readouterr().out
    monkeypatch.delenv("DISCOVERY_DATABASE_URL")
    assert migrate.main() == 2


def test_the_database_url_is_never_shown() -> None:
    settings = DiscoverySettings(database_url=f"postgresql://u:{SECRET}@h/d")
    assert SECRET not in repr(settings) and SECRET not in str(settings.redacted_dump())
    assert settings.redacted_dump()["database_url_set"] is True
    for url in (f"mysql://u:{SECRET}@h/d", f"postgresql://u:{SECRET}%zz@h/d"):
        with pytest.raises(ValidationError) as refused:
            DiscoverySettings(database_url=url)
        assert SECRET not in str(refused.value)


def test_staging_and_production_need_tls_to_the_database() -> None:
    from app.config import Environment, _check_database_url  # noqa: PLC0415

    url = "postgresql://h/d"
    _check_database_url(url, Environment.LOCAL)
    _check_database_url("postgresql:///d?host=/var/run/postgresql", Environment.PRODUCTION)
    _check_database_url(f"{url}?sslmode=require", Environment.STAGING)
    _check_database_url(f"{url}?sslmode=verify-full", Environment.PRODUCTION)
    for bad, environment in ((url, Environment.STAGING), (f"{url}?sslmode=require", Environment.PRODUCTION)):
        with pytest.raises(ValueError, match="sslmode"):
            _check_database_url(bad, environment)
