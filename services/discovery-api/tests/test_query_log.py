"""Per-account search log and its reports. SQLite in a temporary directory; no network."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.analytics import EventInput, SearchEvent, SqliteQueryLog, normalize_query

NOW = datetime.now(timezone.utc)
SINCE = NOW - timedelta(days=7)


def _event(query: str, total: int = 3, *, account: str = "acct-a", page: int = 1, retrieval: str = "hybrid",
           latency: float = 10.0, when: datetime | None = None, hits: tuple[str, ...] = (), page_size: int | None = None,
           rewritten: str | None = None) -> SearchEvent:
    return SearchEvent(
        account_id=account, user_query=query, page=page, total_matches=total, result_count=min(total, 10),
        retrieval=retrieval, match="all", latency_ms=latency, hit_ids=hits, timestamp=when or NOW,
        page_size=page_size, rewritten_query=rewritten,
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

    log.record(_event("sofa", hits=tuple(f"P{i}" for i in range(60))))
    db = sqlite3.connect(log._db.execute("PRAGMA database_list").fetchone()[2])  # type: ignore[attr-defined]
    (stored,) = db.execute("SELECT query_response_hit_ids FROM query_log").fetchone()
    assert len(json.loads(stored)) == 50


# ---- click and conversion events --------------------------------------------------------------------------------


def _stamp(offset: timedelta = timedelta(0)) -> str:
    return (NOW + offset).isoformat()


def _searched(log, query: str = "sofa", *, account: str = "acct-a", hits=("P1", "P2", "P3"), **kwargs) -> str:
    event = _event(query, account=account, hits=hits, **kwargs)
    log.record(event)
    return event.query_id


def _ev(qid, object_id="P1", action="click", when=None) -> EventInput:
    return EventInput(action_name=action, timestamp=when or _stamp(), query_id=qid, object_id=object_id)


def test_actions_are_accepted_and_each_rejection_has_a_reason(log) -> None:
    qid = _searched(log)
    other = _searched(log, account="acct-b")
    result = log.record_events("acct-a", [
        _ev(qid), _ev(qid, "P2", "add_to_cart"), _ev(qid, "P3", "purchase"),
        _ev(qid, action="view"),  # 3
        _ev(other),  # 4: another account's query looks the same as a missing one
        _ev("nope"),  # 5
        EventInput("click", _stamp(), None, "P1"),  # 6: no query_id
        _ev(qid, "P9"),  # 7
        EventInput("click", _stamp(), qid, None),  # 8
        _ev(qid, when="not a date"),  # 9
        _ev(qid, when=datetime.now().replace(tzinfo=None).isoformat()),  # 10: no offset
        _ev(qid, when=_stamp(timedelta(minutes=10))),  # 11: future
        _ev(qid, when=_stamp(timedelta(minutes=-10))),  # 12: before the search
    ])
    assert (result.accepted, result.duplicates) == (3, 0)
    assert [(r.index, r.reason) for r in result.rejected] == [
        (3, "unsupported_action"), (4, "unknown_query"), (5, "unknown_query"), (6, "unknown_query"),
        (7, "not_in_results"), (8, "not_in_results"), (9, "bad_timestamp"), (10, "bad_timestamp"),
        (11, "bad_timestamp"), (12, "bad_timestamp"),
    ]


def test_timestamps_accept_z_and_offsets_and_small_skew(log) -> None:
    qid = _searched(log)
    z = NOW.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = log.record_events("acct-a", [
        _ev(qid, when=z), _ev(qid, "P2", when=_stamp(timedelta(minutes=4))), _ev(qid, "P3", when=_stamp(timedelta(minutes=-4))),
    ])
    assert result.accepted == 3 and not result.rejected


def test_duplicates_are_counted_not_rejected(log) -> None:
    qid = _searched(log)
    when = _stamp()
    assert log.record_events("acct-a", [_ev(qid, when=when)]).accepted == 1
    again = log.record_events("acct-a", [_ev(qid, when=when), _ev(qid, "P2", when=when)])
    assert (again.accepted, again.duplicates, again.rejected) == (1, 1, ())


def test_position_is_the_server_rank_across_pages(log) -> None:
    page2 = _searched(log, page=2, page_size=3, hits=("P4", "P5", "P6"))
    legacy = _searched(log, page=1, hits=("A", "B"))  # an old row without a page size
    log.record_events("acct-a", [_ev(page2, "P6"), _ev(legacy, "B")])
    rows = {(e["query_id"], e["event_attributes"]["object"]["object_id"]): e["event_attributes"]["position"]["ordinal"]
            for e in log.export_events("acct-a", SINCE, 10)}
    assert rows == {(page2, "P6"): 6, (legacy, "B"): 2}


def test_summary_reports_engagement(log) -> None:
    a = _searched(log, "sofa", hits=("P1", "P2", "P3"))
    b = _searched(log, "lamp")
    c = _searched(log, "rescued", rewritten="couch")
    _searched(log, "idle")
    paged = _searched(log, "sofa", page=2, page_size=3)  # not a first page: not counted
    log.record_events("acct-a", [
        _ev(a, "P2"), _ev(a, "P3", when=_stamp(timedelta(seconds=1))), _ev(a, "P1", "add_to_cart"), _ev(a, "P1", "purchase"),
        _ev(b, "P3"), _ev(c, "P1"), _ev(paged, "P1"),
    ])
    summary = log.summary("acct-a", SINCE)
    assert (summary.searches, summary.clicked_searches, summary.add_to_cart_searches, summary.purchase_searches) == (4, 3, 1, 1)
    assert summary.click_through_rate == 0.75 and summary.conversion_rate == 0.25
    assert summary.mean_click_position == 2.25  # clicks at 2, 3, 3, 1
    assert summary.rescued_searches == 1 and summary.rescued_clicked_searches == 1
    empty = log.summary("acct-z", SINCE)
    assert (empty.click_through_rate, empty.conversion_rate, empty.mean_click_position) == (0.0, 0.0, None)


def test_low_engagement_orders_by_click_through_and_honours_min_searches(log) -> None:
    for _ in range(4):
        _searched(log, "ignored")
    for i in range(6):
        qid = _searched(log, "Mostly Ignored")
        if i < 2:
            log.record_events("acct-a", [_ev(qid)])
    for i in range(5):
        qid = _searched(log, "loved")
        log.record_events("acct-a", [_ev(qid)])
    for _ in range(9):
        _searched(log, "nothing found", total=0)  # zero results are not an engagement problem
    for _ in range(5):
        _searched(log, "other account", account="acct-b")
    rows = log.low_engagement_queries("acct-a", SINCE, 10, 5)
    assert [(r.query, r.searches, r.clicked_searches, r.click_through_rate) for r in rows] == [
        ("mostly ignored", 6, 2, 0.3333), ("loved", 5, 5, 1.0),
    ]
    assert [r.query for r in log.low_engagement_queries("acct-a", SINCE, 10, 4)] == ["ignored", "mostly ignored", "loved"]
    assert len(log.low_engagement_queries("acct-a", SINCE, 1, 1)) == 1


def test_export_shapes_and_order(log) -> None:
    first = _searched(log, "sofa", page_size=3, when=NOW - timedelta(minutes=2))
    second = _searched(log, "lamp", hits=("L1",), rewritten="light", when=NOW - timedelta(minutes=1))
    log.record_events("acct-a", [_ev(first, "P2", when=_stamp(timedelta(minutes=-1))), _ev(second, "L1", "purchase")])
    queries = log.export_queries("acct-a", SINCE, 10)
    assert [q["query_id"] for q in queries] == [first, second]
    assert queries[0]["query_response_hit_ids"] == ["P1", "P2", "P3"] and queries[0]["object_id_field"] == "product_id"
    assert queries[0]["application"] == "agentic-search-discovery"
    assert queries[0]["query_attributes"] == {
        "page": 1, "page_size": 3, "total_matches": 3, "retrieval": "hybrid", "match": "all",
    }
    assert queries[1]["query_attributes"]["rewritten_query"] == "light"
    assert [q["query_id"] for q in log.export_queries("acct-a", SINCE, 1)] == [second]
    events = log.export_events("acct-a", SINCE, 10)
    assert events[0] == {
        "action_name": "click", "query_id": first, "timestamp": events[0]["timestamp"],
        "application": "agentic-search-discovery",
        "event_attributes": {
            "object": {"object_id": "P2", "object_id_field": "product_id", "object_id_type": "product"},
            "position": {"ordinal": 2},
        },
    }
    assert events[1]["action_name"] == "purchase" and log.export_events("acct-b", SINCE, 10) == []


def test_purge_removes_old_events(log) -> None:
    qid = _searched(log)
    log.record_events("acct-a", [_ev(qid)])
    log.purge(NOW - timedelta(hours=1))
    assert len(log.export_events("acct-a", SINCE, 10)) == 1
    log.purge(NOW + timedelta(hours=1))
    assert log.export_events("acct-a", SINCE, 10) == []


def test_a_log_from_before_events_opens_and_migrates(tmp_path) -> None:
    import sqlite3

    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE query_log (query_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, timestamp TEXT NOT NULL, "
        "user_query TEXT NOT NULL, locale TEXT, page INTEGER NOT NULL, total_matches INTEGER NOT NULL, "
        "result_count INTEGER NOT NULL, retrieval TEXT NOT NULL, match TEXT NOT NULL, "
        "query_response_hit_ids TEXT NOT NULL, latency_ms REAL NOT NULL, rewritten_query TEXT);"
    )
    db.close()
    migrated = SqliteQueryLog(path)
    qid = _searched(migrated, page_size=3)
    assert migrated.record_events("acct-a", [_ev(qid)]).accepted == 1
