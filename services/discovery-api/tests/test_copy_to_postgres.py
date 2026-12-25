"""The SQLite-to-Postgres copy command. The Postgres cases need DISCOVERY_TEST_POSTGRES_URL (tests/conftest.py)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pytest
from tests.conftest import POSTGRES_URL, Backend, needs_postgres

from app.accounts import copy_to_postgres
from app.accounts.copy_to_postgres import main
from app.accounts.syncs import Change
from app.analytics import EventInput, SearchEvent
from app.merchandising import QuerySuggestion, RewriteBody, RuleBody, SuggestionBlockBody, SynonymBody
from app.merchandising.models import Condition
from app.storage.stores import SqliteStorage

PASSWORD = "s3cret-not-real"


@dataclass
class Source:
    path: Path
    secret_key: str
    public_key: str
    key_hashes: dict[str, str]  # key hint -> (key_hash) as SQLite holds it
    account_id: str
    other_account_id: str


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@pytest.fixture
def source(tmp_path: Path) -> Source:
    """A SQLite file with rows in every table, made through the real stores."""
    path = tmp_path / "accounts.db"
    storage = SqliteStorage(path)
    accounts = storage.accounts()
    first = accounts.create_account("Shop One")
    second = accounts.create_account("Shop Two", owner_subject="user-2")
    public = accounts.create_public_key(first.account.account_id, ["https://a.example", "https://b.example"])
    aid, other = first.account.account_id, second.account.account_id
    accounts.set_searchable_attributes(aid, ["supplier", "category"])

    log = storage.query_log()
    events = [
        SearchEvent(account_id=aid, user_query="sofa", page=1, total_matches=2, result_count=2, retrieval="hybrid",
                    match="all", latency_ms=12.5, hit_ids=("P1", "P2"), locale="en", page_size=10)
        for _ in range(3)
    ]
    for event in events:
        log.record(event)
    log.record(SearchEvent(account_id=other, user_query="x\x00y", page=1, total_matches=0, result_count=0,
                           retrieval="lexical", match="all", latency_ms=1.0))
    result = log.record_events(
        aid, [EventInput("click", _now(), event.query_id, "P1") for event in events]
        + [EventInput("click", _now(), events[0].query_id, "P2")]
    )
    assert result.accepted == 4

    merch = storage.merchandising()
    merch.create_rule(aid, RuleBody(name="r", condition=Condition(match="always"), hide=("P1",)))
    merch.create_rule(aid, RuleBody(name="r2", condition=Condition(match="always"), hide=("P2",)))
    merch.create_synonyms(aid, SynonymBody(kind="two_way", terms=("sofa", "couch")))
    merch.create_synonyms(aid, SynonymBody(kind="one_way", input="tv", synonyms=("television",), enabled=False))
    merch.add_rewrite(
        aid, RewriteBody(query="couch", rewrite="sofa"), status="approved", source="test", products_found=3,
        sample_product_ids=("P1",),
    )
    merch.replace_suggestions(aid, [QuerySuggestion("sofa", 5, False)], datetime.now(timezone.utc))
    merch.add_suggestion_block(aid, SuggestionBlockBody(term="badword"))
    merch.set_rewrite_suggestions(aid, True)
    usage = storage.usage()
    usage.record_search(aid)
    usage.record_events(aid, 4)

    rebuilds = storage.rebuilds()
    rebuilds.touch_owner("owner-1", "host-1")
    job = rebuilds.create(aid, "accurate", "owner-1")
    rebuilds.mark_running(job.job_id)
    rebuilds.finish(job.job_id, ok=True, documents=5, reused_vectors=True)
    rebuilds.create(aid, "fast", "owner-1")
    assert rebuilds.acquire(other, "holder-1", "write", 3600.0)

    syncs = storage.syncs()
    sync = syncs.create(aid, "discovery-products-v2-staging")
    syncs.record(aid, sync.sync_id, [Change("P1", "full"), Change("P2", "keys", ("price",))])

    # Scheduled job runs (app/jobs) are copied like any table: the last run's counts and when the job is next due.
    runs = storage.job_runs()
    assert runs.claim("suggestion-mining", aid, "holder-2", 300.0, trigger="schedule")
    assert runs.finish("suggestion-mining", aid, "holder-2", ok=True, next_due_in=86400.0, output_count=1,
                       result={"stored": 1})
    storage.close()

    connection = sqlite3.connect(path)
    hashes = {row[0]: row[1] for row in connection.execute("SELECT key_hint, key_hash || '|' || created_at FROM api_keys")}
    connection.close()
    return Source(path, first.api_key, public.api_key, hashes, aid, other)


def _sqlite_counts(path: Path) -> dict[str, int]:
    connection = sqlite3.connect(path)
    try:
        names = [r[0] for r in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        return {name: connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in names}
    finally:
        connection.close()


def _pg_counts(postgres: Backend) -> dict[str, int]:
    tables = [r[0] for r in postgres.query(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() "
        "AND table_type = 'BASE TABLE' AND table_name <> 'discovery_migrations'")]
    return {name: postgres.query(f'SELECT COUNT(*) FROM "{name}"')[0][0] for name in sorted(tables)}


def _run(postgres: Backend, monkeypatch: pytest.MonkeyPatch, *args: str) -> int:
    postgres.setenv(monkeypatch)
    return main(list(args))


# No Postgres needed --------------------------------------------------------------------------------------------


def test_missing_sqlite_file_exits_2(tmp_path, capsys):
    assert main(["--sqlite", str(tmp_path / "nope.db"), "--postgres-url", f"postgresql://u:{PASSWORD}@h/d"]) == 2
    out = capsys.readouterr().out
    assert "no SQLite file" in out
    assert PASSWORD not in out


def test_no_url_exits_2(source, monkeypatch, capsys):
    monkeypatch.delenv("DISCOVERY_DATABASE_URL", raising=False)
    assert main(["--sqlite", str(source.path), "--schema", "x"]) == 2
    assert "DISCOVERY_DATABASE_URL" in capsys.readouterr().out


def test_arguments_are_required(capsys):
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2


def test_a_bad_url_is_reported_without_the_password(source, capsys):
    pytest.importorskip("psycopg")
    code = main(["--sqlite", str(source.path), "--schema", "x", "--postgres-url", f"postgresql://u:{PASSWORD}@[bad/d"])
    assert code == 1
    assert PASSWORD not in capsys.readouterr().out


def test_a_file_that_is_not_sqlite_exits_2(tmp_path, capsys):
    path = tmp_path / "junk.db"
    path.write_bytes(b"this is not a database" * 100)
    pytest.importorskip("psycopg")
    assert main(["--sqlite", str(path), "--schema", "x", "--postgres-url", "postgresql://u:p@h/d"]) == 2
    assert "SQLite" in capsys.readouterr().out


def test_tables_are_ordered_by_foreign_key_then_name():
    order = copy_to_postgres._order(
        ["api_keys", "accounts", "zeta", "alpha", "api_key_origins"], [("api_keys", "accounts")]
    )
    assert order == ["accounts", "alpha", "api_key_origins", "api_keys", "zeta"]
    assert copy_to_postgres._order(["b", "a"], [("a", "b")]) == ["b", "a"]
    assert copy_to_postgres._order(["a", "b"], [("a", "b"), ("b", "a")]) == ["a", "b"]  # a cycle still ends


# Postgres ------------------------------------------------------------------------------------------------------


@needs_postgres
def test_copy_matches_counts_and_tables(source, postgres, monkeypatch, capsys):
    expected = _sqlite_counts(source.path)
    assert all(expected.values())  # every table of the file has data
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path)) == 0
    out = capsys.readouterr().out

    after = _pg_counts(postgres)
    assert set(after) == set(expected)
    assert after == expected
    assert f"copied {sum(expected.values())} rows in {len(expected)} tables" in out
    assert "table" in out and "| sqlite | postgres" in out
    for name, count in expected.items():
        assert any(line.startswith(name) and f"| {count:>6} | {count:>8}" in line for line in out.splitlines())
    # a NUL in a search query becomes U+FFFD, as the store does
    assert postgres.query("SELECT user_query FROM query_log WHERE account_id = ?", (source.other_account_id,)) == [
        ("x�y",)
    ]
    # the enabled flag lives in the body, so a disabled synonym set is copied still disabled
    copied = {(s.kind, s.enabled) for s in postgres.storage.merchandising().list_synonyms(source.account_id)}
    assert copied == {("two_way", True), ("one_way", False)}


@needs_postgres
def test_keys_authenticate_with_unchanged_hashes(source, postgres, monkeypatch):
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path)) == 0
    store = postgres.storage.accounts()
    secret = store.authenticate_key(source.secret_key)
    public = store.authenticate_key(source.public_key)
    assert secret is not None and secret.kind == "secret" and secret.account.account_id == source.account_id
    assert public is not None and public.kind == "public"
    assert set(public.allowed_origins) == {"https://a.example", "https://b.example"}
    assert secret.account.searchable_attributes == ("supplier", "category")
    assert store.get(source.other_account_id).searchable_attributes is None
    copied = {
        row[0]: row[1] for row in postgres.query("SELECT key_hint, key_hash || '|' || created_at FROM api_keys")
    }
    assert copied == source.key_hashes


@needs_postgres
def test_a_second_run_refuses_and_changes_nothing(source, postgres, monkeypatch, capsys):
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path)) == 0
    first = _pg_counts(postgres)
    capsys.readouterr()
    assert main(["--sqlite", str(source.path)]) == 2
    out = capsys.readouterr().out
    assert "not empty" in out and "accounts (2 rows)" in out
    assert _pg_counts(postgres) == first


@needs_postgres
def test_a_failure_mid_copy_leaves_every_table_empty(source, postgres, monkeypatch, capsys):
    calls = []
    real = copy_to_postgres._insert

    def flaky(session, table, rows):  # type: ignore[no-untyped-def]
        calls.append(table.name)
        if len(calls) == 4:
            raise RuntimeError("disk on fire")
        real(session, table, rows)

    monkeypatch.setattr(copy_to_postgres, "_insert", flaky)
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path)) == 1
    assert "disk on fire" in capsys.readouterr().out
    assert len(calls) == 4
    assert set(_pg_counts(postgres).values()) == {0}


@needs_postgres
def test_a_constraint_violation_rolls_back_the_tables_already_copied(source, postgres, monkeypatch, capsys):
    connection = sqlite3.connect(source.path)  # foreign keys are off by default here, so this row can exist
    connection.execute(
        "INSERT INTO api_keys (key_hash, account_id, key_hint, created_at) VALUES ('h', 'acct-ghost', 'hint', 'now')"
    )
    connection.commit()
    connection.close()
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path)) == 1
    assert "foreign key" in capsys.readouterr().out
    assert set(_pg_counts(postgres).values()) == {0}


@needs_postgres
def test_rows_dropped_by_the_account_guard_roll_back(source, postgres, monkeypatch, capsys):
    connection = sqlite3.connect(source.path)
    connection.execute(
        "INSERT INTO merch_rules (rule_id, account_id, body, created_at, updated_at) "
        "VALUES ('rule-orphan', 'acct-ghost', '{}', 'now', 'now')"
    )
    connection.commit()
    connection.close()
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path)) == 1
    out = capsys.readouterr().out
    assert "merch_rules" in out and "do not exist" in out
    assert set(_pg_counts(postgres).values()) == {0}


@needs_postgres
def test_batches_cover_every_row(source, postgres, monkeypatch):
    monkeypatch.setattr(copy_to_postgres, "BATCH_SIZE", 1)
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path)) == 0
    assert _pg_counts(postgres) == _sqlite_counts(source.path)


@needs_postgres
def test_sequences_continue_after_the_copied_rows(source, postgres, monkeypatch):
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path)) == 0
    event_ids = [r[0] for r in postgres.query("SELECT event_id FROM ubi_events ORDER BY event_id")]
    jobs_before = postgres.query("SELECT MAX(seq) FROM rebuild_jobs")[0][0]

    log = postgres.storage.query_log()
    event = SearchEvent(account_id=source.account_id, user_query="chair", page=1, total_matches=1, result_count=1,
                        retrieval="hybrid", match="all", latency_ms=1.0, hit_ids=("P9",))
    log.record(event)
    assert log.record_events(source.account_id, [EventInput("click", _now(), event.query_id, "P9")]).accepted == 1
    new_id = postgres.query("SELECT MAX(event_id) FROM ubi_events")[0][0]
    assert new_id > max(event_ids)

    rebuilds = postgres.storage.rebuilds()
    rebuilds.create(source.other_account_id, "accurate")
    assert postgres.query("SELECT MAX(seq) FROM rebuild_jobs")[0][0] > jobs_before
    postgres.storage.accounts().create_key(source.account_id)  # api_keys.seq


@needs_postgres
def test_rows_keep_their_original_order(source, postgres, monkeypatch):
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path)) == 0
    connection = sqlite3.connect(source.path)
    original = [r[0] for r in connection.execute("SELECT rule_id FROM merch_rules ORDER BY rowid")]
    connection.close()
    assert [r[0] for r in postgres.query("SELECT rule_id FROM merch_rules ORDER BY seq")] == original


@needs_postgres
def test_dry_run_creates_nothing(source, postgres, capsys):
    assert POSTGRES_URL is not None
    schema = "test_dry_" + postgres.env["DISCOVERY_DATABASE_SCHEMA"][5:]
    assert main(["--sqlite", str(source.path), "--postgres-url", POSTGRES_URL, "--schema", schema, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "dry run: nothing written" in out
    assert "copied" not in out
    assert "would create" in out
    assert any(line.startswith("accounts") and line.rstrip().endswith("-") for line in out.splitlines())
    assert postgres.query("SELECT to_regnamespace(?)", (schema,)) == [(None,)]


@needs_postgres
def test_dry_run_on_an_existing_empty_schema_checks_but_writes_nothing(source, postgres, monkeypatch, capsys):
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path), "--dry-run") == 0
    assert "dry run: nothing written" in capsys.readouterr().out
    assert set(_pg_counts(postgres).values()) == {0}


@needs_postgres
def test_dry_run_refuses_a_filled_target(source, postgres, monkeypatch, capsys):
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path)) == 0
    capsys.readouterr()
    assert main(["--sqlite", str(source.path), "--dry-run"]) == 2
    assert "not empty" in capsys.readouterr().out


@needs_postgres
def test_a_sqlite_table_without_a_postgres_table_exits_2(source, postgres, monkeypatch, capsys):
    connection = sqlite3.connect(source.path)
    connection.execute("CREATE TABLE stray (id INTEGER)")
    connection.commit()
    connection.close()
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path)) == 2
    assert "stray" in capsys.readouterr().out
    assert set(_pg_counts(postgres).values()) == {0}


@needs_postgres
def test_a_sqlite_column_without_a_postgres_column_exits_2(source, postgres, monkeypatch, capsys):
    connection = sqlite3.connect(source.path)
    connection.execute("ALTER TABLE accounts ADD COLUMN nickname TEXT")
    connection.commit()
    connection.close()
    assert _run(postgres, monkeypatch, "--sqlite", str(source.path)) == 2
    assert "accounts.nickname" in capsys.readouterr().out
    assert set(_pg_counts(postgres).values()) == {0}


@needs_postgres
def test_an_old_file_without_some_tables_copies_zero_for_them(tmp_path, postgres, monkeypatch, capsys):
    path = tmp_path / "old.db"
    storage = SqliteStorage(path)
    storage.accounts().create_account("Old Shop")
    storage.close()
    assert _run(postgres, monkeypatch, "--sqlite", str(path)) == 0
    counts = _pg_counts(postgres)
    assert counts["accounts"] == 1 and counts["ubi_events"] == 0
    assert "copied 2 rows in 3 tables" in capsys.readouterr().out


@needs_postgres
def test_the_url_never_appears_in_the_output(source, postgres, monkeypatch, capsys):
    from psycopg.conninfo import conninfo_to_dict  # noqa: PLC0415

    assert POSTGRES_URL is not None
    password = conninfo_to_dict(POSTGRES_URL).get("password")
    schema = postgres.env["DISCOVERY_DATABASE_SCHEMA"]
    monkeypatch.delenv("DISCOVERY_DATABASE_URL", raising=False)
    args = ["--sqlite", str(source.path), "--postgres-url", POSTGRES_URL, "--schema", schema]
    codes = [main([*args, "--dry-run"]), main(args), main(args)]  # dry run, copy, refusal
    assert codes == [0, 0, 2]
    out = capsys.readouterr().out
    assert POSTGRES_URL not in out
    if password:
        assert password not in out
