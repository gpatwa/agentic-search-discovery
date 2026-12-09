"""Per-account search log and its reports. SQLite in a temporary directory; no network."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.analytics import SearchEvent, SqliteQueryLog, normalize_query

NOW = datetime.now(timezone.utc)
SINCE = NOW - timedelta(days=7)


def _event(query: str, total: int = 3, *, account: str = "acct-a", page: int = 1, retrieval: str = "hybrid",
           latency: float = 10.0, when: datetime | None = None, hits: tuple[str, ...] = ()) -> SearchEvent:
    return SearchEvent(
        account_id=account, user_query=query, page=page, total_matches=total, result_count=min(total, 10),
        retrieval=retrieval, match="all", latency_ms=latency, hit_ids=hits, timestamp=when or NOW,
    )


@pytest.fixture
def log(tmp_path) -> SqliteQueryLog:
    return SqliteQueryLog(tmp_path / "q.db")


def test_normalisation_groups_case_width_and_spacing() -> None:
    assert normalize_query("  Red   SOFA ") == "red sofa"
    assert normalize_query("ＳＯＦＡ　ベッド") == "sofa ベッド"


def test_summary_counts_first_pages_and_reports_latency(log) -> None:
    for i, query in enumerate(["sofa", "Sofa", "lamp", "zzz"]):
        log.record(_event(query, total=0 if query == "zzz" else 5, latency=float(10 * (i + 1)),
                          retrieval="lexical" if query == "lamp" else "hybrid"))
    log.record(_event("sofa", page=2))  # paging does not count as another search
    summary = log.summary("acct-a", SINCE)
    assert (summary.searches, summary.unique_queries, summary.zero_result_searches) == (4, 3, 1)
    assert summary.zero_result_rate == 0.25 and summary.keyword_only_searches == 1
    assert (summary.latency_p50_ms, summary.latency_p95_ms) == (30.0, 40.0)


def test_top_and_zero_result_queries(log) -> None:
    for query, total in [("sofa", 5), ("SOFA", 5), ("sofa", 0), ("couch", 0), ("couch", 0), ("lamp", 2)]:
        log.record(_event(query, total=total))
    top = log.top_queries("acct-a", SINCE, 10)
    assert [(row.query, row.searches) for row in top] == [("sofa", 3), ("couch", 2), ("lamp", 1)]
    assert top[0].zero_result_searches == 1 and top[0].average_results == round(10 / 3, 2)
    zero = log.zero_result_queries("acct-a", SINCE, 10)
    assert [(row.query, row.zero_result_searches) for row in zero] == [("couch", 2), ("sofa", 1)]
    assert len(log.top_queries("acct-a", SINCE, 1)) == 1


def test_accounts_and_time_windows_are_separate(log) -> None:
    log.record(_event("sofa"))
    log.record(_event("secret", account="acct-b"))
    log.record(_event("old", when=NOW - timedelta(days=10)))
    assert [row.query for row in log.top_queries("acct-a", SINCE, 10)] == ["sofa"]
    assert [row.query for row in log.top_queries("acct-b", SINCE, 10)] == ["secret"]
    assert log.summary("acct-c", SINCE).searches == 0 and log.summary("acct-c", SINCE).latency_p50_ms is None


def test_retention_removes_old_records_on_open_and_on_purge(tmp_path) -> None:
    path = tmp_path / "q.db"
    first = SqliteQueryLog(path, retention_days=30)
    first.record(_event("ancient", when=NOW - timedelta(days=40)))
    first.record(_event("recent", when=NOW - timedelta(days=2)))
    first.close()
    reopened = SqliteQueryLog(path, retention_days=30)
    assert [row.query for row in reopened.top_queries("acct-a", NOW - timedelta(days=365), 10)] == ["recent"]
    assert reopened.purge(NOW) == 1
    with pytest.raises(ValueError):
        SqliteQueryLog(path, retention_days=0)


def test_hit_ids_are_capped(log) -> None:
    import json
    import sqlite3

    log.record(_event("sofa", hits=tuple(f"P{i}" for i in range(25))))
    db = sqlite3.connect(log._db.execute("PRAGMA database_list").fetchone()[2])  # type: ignore[attr-defined]
    (stored,) = db.execute("SELECT query_response_hit_ids FROM query_log").fetchone()
    assert len(json.loads(stored)) == 10
