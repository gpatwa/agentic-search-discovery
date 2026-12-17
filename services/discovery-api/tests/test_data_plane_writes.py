# ruff: noqa: F811
"""Write-behind on the data plane: query-log and event writes never slow or fail search (app/dataplane/writer.py)."""

from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient
from tests.test_catalog_api import (  # noqa: F401 - fixtures
    FakeEmbedder,
    _event,
    _product,
    _sign_up,
    _sofa_catalogue,
    api,
    cluster,
    query_log,
)
from tests.test_planes import role_app  # noqa: F401 - fixture

from app.analytics import EventInput, EventResult, RejectedEvent, SearchEvent
from app.dataplane.writer import BackgroundWriter
from app.routes import catalog

QUERY_LOG_COLUMNS = 14  # the columns of the query_log schema; none holds an IP address or an identity


def _search_event(query: str = "sofa") -> SearchEvent:
    return SearchEvent(
        account_id="a", user_query=query, page=1, total_matches=0, result_count=0, retrieval="lexical", match="all",
        latency_ms=1.0,
    )


class Stub:
    """A query log that records calls, can raise, and can block until released."""

    def __init__(self, *, raises: int = 0, block: bool = False) -> None:
        self.calls: list[object] = []
        self.raises = raises
        self.gate = threading.Event()
        if not block:
            self.gate.set()

    def record(self, event):  # type: ignore[no-untyped-def]
        self.gate.wait(10)
        self.calls.append(event)
        if self.raises:
            self.raises -= 1
            raise RuntimeError("postgresql://user:secret@db unreachable")

    def record_events(self, account_id, events):  # type: ignore[no-untyped-def]
        self.gate.wait(10)
        self.calls.append((account_id, tuple(events)))
        if self.raises:
            self.raises -= 1
            raise RuntimeError("postgresql://user:secret@db unreachable")
        return EventResult(accepted=len(events))


def _wait(condition, seconds: float = 5.0) -> None:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.005)


def _data_role(monkeypatch, log, usage=None, capacity: int = 100) -> BackgroundWriter:  # type: ignore[no-untyped-def]
    writer = BackgroundWriter(log, usage, capacity=capacity, sleep=lambda _: None)
    monkeypatch.setattr(catalog, "query_log", log)
    monkeypatch.setattr(catalog, "writer", writer)
    writer.start()
    return writer


# a. writer unit ------------------------------------------------------------------------------------------------------

def test_the_writer_keeps_order_and_drains_on_close() -> None:
    stub = Stub()
    writer = BackgroundWriter(stub, None, capacity=10, sleep=lambda _: None)
    events = (EventInput(action_name="click", timestamp="t", query_id="q", object_id="p"),)
    first = _search_event()
    assert writer.submit_search(first) and writer.submit_events("a", events) and writer.submit_search(_search_event("b"))
    writer.start()
    writer.close()
    assert stub.calls[0] is first and stub.calls[1] == ("a", events) and len(stub.calls) == 3
    assert writer.stats() == {"queued": 0, "dropped": 0, "failed": 0, "written": 3, "rejected": 0}
    assert writer.submit_search(first) is False  # closed: refused and counted
    assert writer.stats()["dropped"] == 1


def test_a_full_queue_drops_and_counts_without_blocking() -> None:
    stub = Stub(block=True)
    writer = BackgroundWriter(stub, None, capacity=1, sleep=lambda _: None)
    writer.start()
    try:
        assert writer.submit_search(_search_event())
        _wait(lambda: stub.calls == [] and writer.stats()["queued"] == 0)  # the thread holds it, blocked
        assert writer.submit_search(_search_event())  # fills the queue
        began = time.perf_counter()
        assert writer.submit_search(_search_event()) is False
        batch = [EventInput(action_name="click", timestamp="t", query_id="q", object_id="p")] * 3
        assert writer.submit_events("a", batch) is False
        assert time.perf_counter() - began < 0.5
        assert writer.stats()["dropped"] == 4  # one search and a batch of three
    finally:
        stub.gate.set()
        writer.close()


def test_a_failing_write_is_retried_then_counted_as_failed() -> None:
    sleeps: list[float] = []
    stub = Stub(raises=3)
    writer = BackgroundWriter(stub, None, capacity=10, backoff=0.5, sleep=sleeps.append)
    writer.submit_search(_search_event())
    writer.submit_events("a", [EventInput(action_name="click", timestamp="t", query_id="q", object_id="p")] * 2)
    writer.start()
    writer.close()
    assert sleeps == [0.5, 1.0]
    assert writer.stats()["failed"] == 1 and writer.stats()["written"] == 2  # the batch worked first time
    stub = Stub(raises=1)
    writer = BackgroundWriter(stub, None, capacity=10, sleep=lambda _: None)
    writer.submit_search(_search_event())
    writer.start()
    writer.close()
    assert len(stub.calls) == 2 and writer.stats()["written"] == 1 and writer.stats()["failed"] == 0


def test_rejections_and_usage_come_from_the_store_result() -> None:
    class Log(Stub):
        def record_events(self, account_id, events):  # type: ignore[no-untyped-def]
            return EventResult(accepted=2, duplicates=1, rejected=(RejectedEvent(3, "not_in_results"),))

    counted: list[tuple[str, int]] = []

    class Usage:
        def record_events(self, account_id: str, count: int) -> None:
            counted.append((account_id, count))

    writer = BackgroundWriter(Log(), Usage(), capacity=10)
    writer.submit_events("a", [EventInput(action_name="click", timestamp="t", query_id="q", object_id="p")] * 4)
    writer.start()
    writer.close()
    assert counted == [("a", 2)] and writer.stats()["rejected"] == 2 and writer.stats()["written"] == 4


# b. search through the data role -------------------------------------------------------------------------------------

def test_a_search_is_written_in_the_background_with_its_query_id(cluster, query_log, api, backend, monkeypatch) -> None:
    writer = _data_role(monkeypatch, query_log)
    key = {"X-API-Key": _sign_up(api, "A")["api_key"]}
    _sofa_catalogue(api, key)
    found = api.post("/v1/catalog/search", headers=key, json={"query": "  SOFA "}).json()
    assert found["query_id"]
    writer.close()
    rows = backend.query("SELECT * FROM query_log")
    assert len(rows) == 1 and len(rows[0]) == QUERY_LOG_COLUMNS
    stored = backend.query(
        "SELECT query_id, user_query, query_response_hit_ids FROM query_log WHERE query_id = ?", (found["query_id"],)
    )
    assert stored[0][0] == found["query_id"] and stored[0][1] == "sofa"
    for product in found["results"]:
        assert product["product_id"] in stored[0][2]
    assert not any("testclient" in str(value) or "127.0.0.1" in str(value) for value in rows[0])
    assert writer.stats()["written"] == 1


# c. search with a full queue -----------------------------------------------------------------------------------------

def test_search_with_a_full_queue_returns_the_same_results_without_a_query_id(cluster, api, monkeypatch) -> None:
    key = {"X-API-Key": _sign_up(api, "A")["api_key"]}
    _sofa_catalogue(api, key)
    monkeypatch.setattr(catalog, "query_log", None)
    plain = api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}).json()
    stub = Stub(block=True)
    writer = _data_role(monkeypatch, stub, capacity=1)
    try:
        api.post("/v1/catalog/search", headers=key, json={"query": "sofa"})
        _wait(lambda: writer.stats()["queued"] == 0)  # the thread holds the first, blocked
        api.post("/v1/catalog/search", headers=key, json={"query": "sofa"})  # fills the queue
        began = time.perf_counter()
        dropped = api.post("/v1/catalog/search", headers=key, json={"query": "sofa"})
        assert time.perf_counter() - began < 2
    finally:
        stub.gate.set()
        writer.close()
    assert dropped.status_code == 200
    body = dropped.json()
    assert not body.get("query_id") and body["results"] == plain["results"]
    assert writer.stats()["dropped"] == 1


# d. events through the data role -------------------------------------------------------------------------------------

def test_events_are_queued_and_the_store_rules_still_apply(cluster, query_log, api, backend, monkeypatch) -> None:
    usage = backend.usage()
    monkeypatch.setattr(catalog, "usage", usage)
    writer = _data_role(monkeypatch, query_log, usage)
    account = _sign_up(api, "A")
    key = {"X-API-Key": account["api_key"]}
    _sofa_catalogue(api, key)
    found = api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}).json()
    first = found["results"][0]["product_id"]
    batch = [
        _event(found["query_id"], first),
        _event(found["query_id"], first, "view"),
        {**_event(found["query_id"], first), "query_id": None},
        _event("no-such-query", first),
        _event(found["query_id"], first, "purchase"),
    ]
    response = api.post("/v1/catalog/events", headers=key, json={"events": batch})
    assert response.status_code == 200, response.text
    assert response.json() == {"accepted": 3, "duplicates": 0, "queued": True, "rejected": [
        {"index": 1, "reason": "unsupported_action"}, {"index": 2, "reason": "unknown_query"},
    ]}
    writer.close()  # the search is written first, then the events that depend on it
    rows = backend.query("SELECT action_name, object_id, position FROM ubi_events ORDER BY action_name")
    assert rows == [("click", first, 1), ("purchase", first, 1)]
    assert writer.stats()["rejected"] == 1 and writer.stats()["written"] == 4
    assert usage.get(account["account_id"]).events == 2


# e. events with a full queue -----------------------------------------------------------------------------------------

def test_events_with_a_full_queue_answer_503_with_retry_after(cluster, api, monkeypatch) -> None:
    key = {"X-API-Key": _sign_up(api, "A")["api_key"]}
    stub = Stub(block=True)
    writer = _data_role(monkeypatch, stub, capacity=1)
    body = {"events": [_event("q", "P1")]}
    try:
        assert api.post("/v1/catalog/events", headers=key, json=body).status_code == 200
        _wait(lambda: writer.stats()["queued"] == 0)
        assert api.post("/v1/catalog/events", headers=key, json=body).status_code == 200
        full = api.post("/v1/catalog/events", headers=key, json=body)
    finally:
        stub.gate.set()
        writer.close()
    assert full.status_code == 503 and full.headers["Retry-After"] == "1"
    assert full.json()["code"] == "events_overloaded"
    assert writer.stats()["dropped"] == 1


# f. the all role is unchanged ----------------------------------------------------------------------------------------

def test_without_a_writer_events_and_searches_are_synchronous(cluster, query_log, api, backend) -> None:
    assert catalog.writer is None
    key = {"X-API-Key": _sign_up(api, "A")["api_key"]}
    _sofa_catalogue(api, key)
    found = api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}).json()
    assert len(backend.query("SELECT query_id FROM query_log")) == 1  # written before the response
    first = found["results"][0]["product_id"]
    response = api.post("/v1/catalog/events", headers=key, json={"events": [
        _event(found["query_id"], first), _event(found["query_id"], first, "view")]})
    assert response.json() == {"accepted": 1, "duplicates": 0, "rejected": [{"index": 1, "reason": "unsupported_action"}]}
    assert len(backend.query("SELECT event_id FROM ubi_events")) == 1


# g. retention is the store's ------------------------------------------------------------------------------------------

def test_the_writer_goes_through_the_stores_own_record(cluster, query_log, api, monkeypatch) -> None:
    calls: list[SearchEvent] = []
    original = query_log.record
    monkeypatch.setattr(query_log, "record", lambda event: (calls.append(event), original(event))[1])
    writer = _data_role(monkeypatch, query_log)
    key = {"X-API-Key": _sign_up(api, "A")["api_key"]}
    api.post("/v1/catalog/search", headers=key, json={"query": "sofa"})
    writer.close()
    assert len(calls) == 1  # purge sweeps and retention live in record(), unchanged


# h. create_app -------------------------------------------------------------------------------------------------------

def test_the_data_role_builds_a_writer_reports_it_and_closes_it(role_app, monkeypatch) -> None:
    monkeypatch.setenv("DISCOVERY_QUERY_LOG_ENABLED", "true")
    application = role_app("data")
    writer = catalog.writer
    assert isinstance(writer, BackgroundWriter)
    with TestClient(application) as client:
        names = {thread.name for thread in threading.enumerate()}
        assert "write-behind" in names
        ready = client.get("/ready").json()
        assert set(ready["writes"]) == {"queued", "dropped", "failed", "written", "rejected"}
    assert writer.submit_search(_search_event()) is False  # closed at shutdown
    _wait(lambda: not any(t.name == "write-behind" and t.is_alive() for t in threading.enumerate()))


@pytest.mark.parametrize("role", [None, "control"])
def test_other_roles_have_no_writer(role_app, monkeypatch, role) -> None:
    monkeypatch.setenv("DISCOVERY_QUERY_LOG_ENABLED", "true")
    role_app(role)
    assert catalog.writer is None
