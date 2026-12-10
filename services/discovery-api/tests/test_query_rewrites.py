"""Approved rewrites for zero-result searches: store, serving fallback, review routes and the offline suggester."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from tests.test_catalog_api import _product, _sign_up, cluster, query_log  # noqa: F401 - fixtures

from app.analytics import SearchEvent, SqliteQueryLog
from app.intelligence.adapter import QueryIntentMiss, ScriptedIntentMode, ScriptedQueryUnderstandingProvider
from app.intelligence.chat_provider import ChatRefused
from app.intelligence.intent import IntentRewrite, RewriteKind, build_intent
from app.merchandising import RewriteBody, SqliteMerchandisingStore
from app.merchandising import store as store_module
from app.merchandising.store import DuplicateRewrite, LimitReached
from app.merchandising.suggest import main as suggest_main
from app.merchandising.suggest import suggest_rewrites
from app.routes import catalog, merchandising

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)


def _body(query: str = "couch", rewrite: str = "sofa") -> RewriteBody:
    return RewriteBody(query=query, rewrite=rewrite)


def _add(store, account="a", query="couch", rewrite="sofa", status="approved", found=1):  # type: ignore[no-untyped-def]
    return store.add_rewrite(account, _body(query, rewrite), status=status, source="manual", products_found=found,
                             sample_product_ids=("P1",))


# Store -----------------------------------------------------------------------------------------------------------

def test_body_is_normalised_and_must_differ() -> None:
    body = RewriteBody(query="  ＣＯＵＣＨ  Grey ", rewrite="Sofa")
    assert (body.query, body.rewrite) == ("couch grey", "sofa")
    for bad in ({"query": "a", "rewrite": "A "}, {"query": "a", "rewrite": " "}, {"query": "a", "rewrite": "x" * 121},
                {"query": "a", "rewrite": "b", "extra": 1}):
        with pytest.raises(ValidationError):
            RewriteBody(**bad)


def test_store_crud_isolation_duplicates_and_limit(tmp_path, monkeypatch) -> None:
    store = SqliteMerchandisingStore(tmp_path / "m.db")
    one = _add(store, status="suggested")
    assert one.rewrite_id.startswith("rw-") and one.status == "suggested" and one.sample_product_ids == ("P1",)
    with pytest.raises(DuplicateRewrite):
        _add(store)
    _add(store, account="b")  # the same pair is fine for another account
    assert [r.rewrite_id for r in store.list_rewrites("a")] == [one.rewrite_id]
    assert store.get_rewrite("b", one.rewrite_id) is None
    assert store.set_rewrite_status("b", one.rewrite_id, "approved") is None and not store.delete_rewrite("b", one.rewrite_id)
    approved = store.set_rewrite_status("a", one.rewrite_id, "approved")
    assert approved is not None and approved.status == "approved"
    assert [r.rewrite_id for r in store.list_rewrites("a", "approved")] == [one.rewrite_id]
    assert store.list_rewrites("a", "rejected") == []
    monkeypatch.setattr(store_module, "MAX_REWRITES", 1)
    with pytest.raises(LimitReached):
        _add(store, rewrite="settee")
    assert store.delete_rewrite("a", one.rewrite_id) and store.get_rewrite("a", one.rewrite_id) is None


def test_approved_rewrite_prefers_most_products_then_newest(tmp_path) -> None:
    store = SqliteMerchandisingStore(tmp_path / "m.db")
    _add(store, rewrite="settee", found=2)
    _add(store, rewrite="sofa", found=5)
    _add(store, rewrite="lounge", found=5)
    _add(store, rewrite="chair", found=9, status="suggested")
    _add(store, rewrite="stool", found=9, status="rejected")
    assert store.approved_rewrite("a", "Couch").rewrite == "lounge"  # type: ignore[union-attr]
    assert store.approved_rewrite("b", "couch") is None and store.approved_rewrite("a", "other") is None


# Serving ---------------------------------------------------------------------------------------------------------

@pytest.fixture
def api() -> TestClient:
    app = FastAPI()
    app.include_router(catalog.router)
    app.include_router(merchandising.router)
    return TestClient(app)


def _catalogue(api: TestClient) -> dict:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    api.put("/v1/catalog/products", headers=key, json={"products": [
        {**_product("P1", "grey sofa"), "attributes": {"size": "large"}}, {**_product("P2", "blue sofa"), "attributes": {"size": "small"}},
        _product("P3", "office chair"),
    ]})
    return key


def _search(api: TestClient, key: dict, query: str, **extra) -> dict:  # type: ignore[no-untyped-def]
    return api.post("/v1/catalog/search", headers=key, json={"query": query, **extra}).json()


def _rewrite(api: TestClient, key: dict, query: str, rewrite: str, action: str | None = None) -> dict:
    created = api.post("/v1/merchandising/rewrites", headers=key, json={"query": query, "rewrite": rewrite})
    assert created.status_code == 201, created.text
    body = created.json()
    if action:
        assert api.post(f"/v1/merchandising/rewrites/{body['rewrite_id']}/{action}", headers=key).status_code == 200
    return body


def test_manual_rewrite_is_checked_and_approved(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    created = _rewrite(api, key, "Couch", "sofa")
    assert created["status"] == "approved" and created["source"] == "manual" and created["query"] == "couch"
    assert created["products_found"] == 2 and set(created["sample_product_ids"]) == {"P1", "P2"}
    none = api.post("/v1/merchandising/rewrites", headers=key, json={"query": "couch", "rewrite": "zeppelin"})
    assert none.status_code == 422 and "no products" in none.json()["detail"]
    assert api.post("/v1/merchandising/rewrites", headers=key, json={"query": "couch", "rewrite": "sofa"}).status_code == 409
    assert api.post("/v1/merchandising/rewrites", headers=key, json={"query": "a", "rewrite": "A"}).status_code == 422


def test_rewrite_is_used_only_when_the_query_finds_nothing(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    _rewrite(api, key, "couch", "sofa")
    rescued = _search(api, key, "couch")
    assert rescued["rewritten_query"] == "sofa" and {r["product_id"] for r in rescued["results"]} == {"P1", "P2"}
    assert rescued["total_matches"] == 2
    _rewrite(api, key, "chair", "sofa")  # "chair" finds a product itself, so the rewrite is not used
    own = _search(api, key, "chair")
    assert own["rewritten_query"] is None and [r["product_id"] for r in own["results"]] == ["P3"]
    assert _search(api, key, "zeppelin")["rewritten_query"] is None
    # filters still apply to the rewrite, and a rewrite that finds nothing under them leaves the original answer
    filtered = _search(api, key, "couch", filters={"size": "large"})
    assert filtered["rewritten_query"] == "sofa" and [r["product_id"] for r in filtered["results"]] == ["P1"]
    assert _search(api, key, "couch", filters={"size": "huge"})["rewritten_query"] is None


def test_only_approved_rewrites_are_used(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    store = catalog.merchandising
    account = catalog.store.authenticate(key["X-API-Key"])  # type: ignore[union-attr]
    suggested = store.add_rewrite(account.account_id, _body(), status="suggested", source="llm:x", products_found=2,  # type: ignore[union-attr]
                                  sample_product_ids=())
    assert _search(api, key, "couch")["rewritten_query"] is None
    assert api.post(f"/v1/merchandising/rewrites/{suggested.rewrite_id}/approve", headers=key).json()["status"] == "approved"
    assert _search(api, key, "couch")["rewritten_query"] == "sofa"
    assert api.post(f"/v1/merchandising/rewrites/{suggested.rewrite_id}/reject", headers=key).json()["status"] == "rejected"
    assert _search(api, key, "couch")["rewritten_query"] is None
    assert api.get("/v1/merchandising/rewrites?status=rejected", headers=key).json()["rewrites"][0]["rewrite_id"] == suggested.rewrite_id
    assert api.get("/v1/merchandising/rewrites?status=bogus", headers=key).status_code == 422
    assert api.delete(f"/v1/merchandising/rewrites/{suggested.rewrite_id}", headers=key).status_code == 204
    assert api.delete(f"/v1/merchandising/rewrites/{suggested.rewrite_id}", headers=key).status_code == 404


def test_review_routes_are_per_account(cluster, api) -> None:  # noqa: F811
    key_a = _catalogue(api)
    key_b = {"X-API-Key": _sign_up(api, "B")["api_key"]}
    rewrite_id = _rewrite(api, key_a, "couch", "sofa")["rewrite_id"]
    assert api.get("/v1/merchandising/rewrites", headers=key_b).json() == {"rewrites": []}
    for action in ("approve", "reject"):
        assert api.post(f"/v1/merchandising/rewrites/{rewrite_id}/{action}", headers=key_b).status_code == 404
    assert api.delete(f"/v1/merchandising/rewrites/{rewrite_id}", headers=key_b).status_code == 404
    assert api.get("/v1/merchandising/rewrites").status_code == 401
    assert _search(api, key_b, "couch")["rewritten_query"] is None


def test_preview_uses_rewrites_only_with_merchandising(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    _rewrite(api, key, "couch", "sofa")
    preview = api.post("/v1/merchandising/preview", headers=key, json={"query": "couch"}).json()
    assert preview["with_merchandising"]["rewritten_query"] == "sofa" and preview["with_merchandising"]["results"]
    assert preview["without_merchandising"]["rewritten_query"] is None and preview["without_merchandising"]["results"] == []


def test_without_a_store_there_is_no_fallback(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _catalogue(api)
    _rewrite(api, key, "couch", "sofa")
    monkeypatch.setattr(catalog, "merchandising", None)
    assert _search(api, key, "couch")["rewritten_query"] is None


# Analytics -------------------------------------------------------------------------------------------------------

def test_rescued_searches_are_logged_with_final_counts(cluster, query_log, api) -> None:  # noqa: F811
    key = _catalogue(api)
    _rewrite(api, key, "couch", "sofa")
    _search(api, key, "couch")
    _search(api, key, "zeppelin")
    summary = api.get("/v1/analytics/summary", headers=key).json()
    assert (summary["searches"], summary["zero_result_searches"], summary["rescued_searches"]) == (2, 1, 1)
    zero = api.get("/v1/analytics/zero-result-queries", headers=key).json()["queries"]
    assert [q["query"] for q in zero] == ["zeppelin"]  # the rescued query left the list
    (row,) = query_log._db.execute(
        "SELECT user_query, total_matches, result_count, rewritten_query FROM query_log WHERE user_query = 'couch'"
    ).fetchall()
    assert row == ("couch", 2, 2, "sofa")


def test_query_log_adds_the_column_to_an_old_database(tmp_path) -> None:
    import sqlite3

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE query_log (query_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, timestamp TEXT NOT NULL, "
                "user_query TEXT NOT NULL, locale TEXT, page INTEGER NOT NULL, total_matches INTEGER NOT NULL, "
                "result_count INTEGER NOT NULL, retrieval TEXT NOT NULL, match TEXT NOT NULL, "
                "query_response_hit_ids TEXT NOT NULL, latency_ms REAL NOT NULL)")
    old.commit()
    old.close()
    log = SqliteQueryLog(path)
    log.record(SearchEvent(account_id="a", user_query="q", page=1, total_matches=1, result_count=1, retrieval="lexical",
                           match="all", latency_ms=1.0, rewritten_query="r"))
    assert log.summary("a", NOW - timedelta(days=1)).rescued_searches == 1


# Suggestions -----------------------------------------------------------------------------------------------------

class _Log:
    def __init__(self, *queries: str) -> None:
        self.queries = queries

    def zero_result_queries(self, account_id, since, limit):  # type: ignore[no-untyped-def]
        from app.analytics import QueryCount

        return [QueryCount(q, 3, 3, 0.0, NOW) for q in self.queries][:limit]


class _Provider:
    def __init__(self, answers: dict[str, object]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def generate(self, raw_query: str) -> object:
        self.asked.append(raw_query)
        answer = self.answers[raw_query]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _intent(*rewrites: str, expansions: tuple[str, ...] = ()) -> object:
    return build_intent("x", expansions=expansions, rewrites=[IntentRewrite(kind=RewriteKind.SYNONYM, text=t) for t in rewrites]).model_dump()


CATALOGUE = {"sofa": ("P1", "P2"), "settee": ("P3",), "lounger": ("P4",), "divan": ("P5",)}


def _search_fake(text: str) -> tuple[int, tuple[str, ...]]:
    ids = CATALOGUE.get(text, ())
    return len(ids), ids


@pytest.fixture
def account_and_store(tmp_path):  # type: ignore[no-untyped-def]
    class A:
        account_id = "a"

    return A(), SqliteMerchandisingStore(tmp_path / "m.db")


def test_suggestions_are_grounded_capped_and_stored_as_suggested(account_and_store) -> None:  # type: ignore[no-untyped-def]
    account, store = account_and_store
    provider = _Provider({"couch": _intent("Sofa", "unicorn", "couch", "settee", "lounger", "divan", expansions=("sofa",))})
    report = suggest_rewrites(account=account, query_log=_Log("couch"), store=store, provider=provider,  # type: ignore[arg-type]
                              search=_search_fake, provider_label="claude_cli:haiku", now=NOW)
    # cap of 3 applies before the catalogue check: sofa, unicorn, settee are tried; couch (the query) and the dup are dropped
    assert (report.candidates, report.suggested) == (3, 2)
    stored = store.list_rewrites("a")
    assert [(r.rewrite, r.status, r.source, r.products_found) for r in stored] == [
        ("sofa", "suggested", "llm:claude_cli:haiku", 2), ("settee", "suggested", "llm:claude_cli:haiku", 1)]
    assert stored[0].sample_product_ids == ("P1", "P2")
    assert store.approved_rewrite("a", "couch") is None  # nothing is approved by the job


def test_existing_rejected_and_now_found_queries_are_skipped(account_and_store) -> None:  # type: ignore[no-untyped-def]
    account, store = account_and_store
    _add(store, query="couch", rewrite="settee", status="rejected")
    _add(store, query="divan", rewrite="sofa", status="approved")
    provider = _Provider({"loveseat": _intent("sofa")})
    report = suggest_rewrites(account=account, query_log=_Log("couch", "divan", "sofa", "loveseat"), store=store,  # type: ignore[arg-type]
                              provider=provider, search=_search_fake, now=NOW)
    assert provider.asked == ["loveseat"]  # "sofa" now finds products; rejected and approved queries are left alone
    assert (report.queries_seen, report.skipped_existing, report.skipped_now_found, report.suggested) == (4, 2, 1, 1)


def test_provider_failures_are_counted_not_raised_or_printed(account_and_store, caplog) -> None:  # type: ignore[no-untyped-def]
    account, store = account_and_store
    secret = "secret-query-text"
    provider = _Provider({
        secret: ChatRefused(f"query not sent {secret}"), "miss": QueryIntentMiss(), "slow": TimeoutError(),
        "bad": {"nonsense": True}, "ok": _intent("sofa"),
    })
    with caplog.at_level("DEBUG"):
        report = suggest_rewrites(account=account, query_log=_Log(secret, "miss", "slow", "bad", "ok"), store=store,  # type: ignore[arg-type]
                                  provider=provider, search=_search_fake, now=NOW)
    assert (report.provider_failures, report.suggested) == (4, 1)
    assert secret not in caplog.text


def test_scripted_provider_and_search_failures(account_and_store) -> None:  # type: ignore[no-untyped-def]
    account, store = account_and_store
    scripted = ScriptedQueryUnderstandingProvider(expansions=("sofa",))
    report = suggest_rewrites(account=account, query_log=_Log("couch"), store=store, provider=scripted,  # type: ignore[arg-type]
                              search=_search_fake, now=NOW)
    assert report.suggested == 1 and scripted.calls == 1
    malformed = ScriptedQueryUnderstandingProvider(ScriptedIntentMode.MALFORMED)
    assert suggest_rewrites(account=account, query_log=_Log("zzz"), store=store, provider=malformed,  # type: ignore[arg-type]
                            search=_search_fake, now=NOW).provider_failures == 1

    def broken(text: str) -> tuple[int, tuple[str, ...]]:
        raise RuntimeError("cluster down")

    assert suggest_rewrites(account=account, query_log=_Log("zzz"), store=store, provider=scripted,  # type: ignore[arg-type]
                            search=broken, now=NOW).search_failures == 1


# CLI -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("provider", ["claude_cli", "azure_openai_chat"])
def test_cli_refuses_live_providers_without_confirmation(provider, capsys) -> None:  # type: ignore[no-untyped-def]
    assert suggest_main(["--account-id", "a", "--provider", provider]) == 2
    assert "--confirm-live" in capsys.readouterr().out


def test_cli_argument_handling(capsys) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(SystemExit):
        suggest_main(["--provider", "scripted"])  # --account-id is required
    with pytest.raises(SystemExit):
        suggest_main(["--account-id", "a", "--provider", "gpt"])
    assert suggest_main(["--account-id", "a", "--provider", "scripted", "--days", "0"]) == 2
    assert suggest_main(["--account-id", "a", "--provider", "claude_cli", "--confirm-live", "--scripted-rewrite", "x"]) == 2


def test_the_batch_stops_at_the_rewrite_limit(account_and_store, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    account, store = account_and_store
    monkeypatch.setattr(store_module, "MAX_REWRITES", 1)
    provider = _Provider({"couch": _intent("sofa", "settee"), "loveseat": _intent("lounger")})
    report = suggest_rewrites(account=account, query_log=_Log("couch", "loveseat"), store=store,  # type: ignore[arg-type]
                              provider=provider, search=_search_fake, now=NOW)
    assert report.suggested == 1 and provider.asked == ["couch"]  # stopped, not skipped to the next query
