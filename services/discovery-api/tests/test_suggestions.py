"""Autocomplete: the privacy filter, the query-log thresholds, mining, the catalogue and demo routes, and the data plane."""

# ruff: noqa: F811 - pytest fixtures are imported, then used as arguments
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from tests.test_catalog_api import FakeCluster, _sign_up, cluster, query_log  # noqa: F401 - fixtures
from tests.test_data_plane_snapshot import plane  # noqa: F401 - fixture
from tests.test_public_keys import SHOP, _preflight, _public, _secret
from tests.test_usage_quotas import _search, clock, metered  # noqa: F401 - fixtures

from app.analytics import SearchEvent
from app.engine.opensearch import OpenSearchEngine
from app.merchandising import RuleBody, SynonymBody
from app.merchandising.models import QuerySuggestion
from app.merchandising.store import MAX_SUGGESTIONS
from app.opensearch.client import OpenSearchClient
from app.routes import catalog, merchandising, products
from app.security import public_keys, rate_limit
from app.suggestions.mine import mine_suggestions
from app.suggestions.privacy import looks_private
from app.suggestions.serve import complete

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


# Privacy ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, private", [
    ("rtx 4090", False), ("iphone 15 pro", False), ("90210 sofa", False), ("sofa", False), ("sony wh-1000xm5", False),
    ("a@b.com", True), ("sofa @home", True), ("http://x.example", True), ("https shoes", True), ("www.shop.com", True),
    ("555-123-4567", True), ("+1 (555) 123 4567", True), ("555.123.4567", True), ("4111 1111 1111 1111", True),
    ("4111111111111111", True), ("123456", True), ("12345", False), ("order 123456 sofa", True),
    ("123 456", False), ("123 4567", True), ("a" * 65, True), ("a" * 64, False),
    ("one two three four five six seven eight", False), ("one two three four five six seven eight nine", True),
])
def test_privacy_filter(text: str, private: bool) -> None:
    assert looks_private(text) is private


# Query log thresholds --------------------------------------------------------------------------------------------

def _record(log, account_id, text, *, days_ago=1.0, total=3, page=1, rewritten=None, hours=0) -> None:
    log.record(SearchEvent(
        account_id=account_id, user_query=text, page=page, total_matches=total, result_count=min(total, 3),
        retrieval="lexical", match="all", latency_ms=1.0, rewritten_query=rewritten,
        timestamp=datetime.now(timezone.utc) - timedelta(days=days_ago, hours=hours),
    ))


def _popular(log, account_id, **kwargs):
    since = datetime.now(timezone.utc) - timedelta(days=30)
    return log.popular_queries(account_id, since, kwargs.get("min_searches", 5), kwargs.get("min_days", 2),
                               kwargs.get("limit", 100))


def test_popular_queries_need_enough_searches_on_enough_days(backend) -> None:
    log = backend.query_log()
    for days in (1, 2, 3, 4, 5):
        _record(log, "acc", "sofa", days_ago=days)  # 5 searches, 5 days
    for _ in range(5):
        _record(log, "acc", "one day only", days_ago=2.0)  # 5 searches on one day
    for days in (1, 2, 3, 4):
        _record(log, "acc", "too few", days_ago=days)
    for days in (1, 2, 3, 4, 5, 6):
        _record(log, "acc", "bed", days_ago=days)
    assert _popular(log, "acc") == [("bed", 6), ("sofa", 5)]
    assert _popular(log, "acc", min_days=1) == [("bed", 6), ("one day only", 5), ("sofa", 5)]
    assert _popular(log, "acc", min_searches=6) == [("bed", 6)]
    assert _popular(log, "acc", limit=1) == [("bed", 6)]


def test_popular_queries_leave_out_zero_result_rescued_paged_and_old_searches_and_other_accounts(backend) -> None:
    log = backend.query_log()
    for days in (1, 2, 3, 4, 5):
        _record(log, "acc", "zero", days_ago=days, total=0)
        _record(log, "acc", "rescued", days_ago=days, rewritten="sofa")
        _record(log, "acc", "paged", days_ago=days, page=2)
        _record(log, "acc", "ancient", days_ago=days + 40)
        _record(log, "other", "theirs", days_ago=days)
        _record(log, "acc", "ok", days_ago=days)
    for days in (1, 2, 3):  # three counted searches plus three that found nothing: still only 3 count
        _record(log, "acc", "mixed", days_ago=days)
        _record(log, "acc", "mixed", days_ago=days, total=0)
    assert _popular(log, "acc") == [("ok", 5)]
    assert _popular(log, "other") == [("theirs", 5)]
    assert log.accounts_with_searches(datetime.now(timezone.utc) - timedelta(days=30)) == ["acc", "other"]
    assert log.accounts_with_searches(datetime.now(timezone.utc) + timedelta(days=1)) == []


# Mining ----------------------------------------------------------------------------------------------------------

def _account(backend):
    return backend.accounts().create_account("Acme").account


def _popular_log(backend, account, *texts: str):
    log = backend.query_log()
    for text in texts:
        for days in (1, 2, 3, 4, 5):
            _record(log, account.account_id, text, days_ago=days)
    return log


def _mine(backend, account, log, verify, **kwargs):
    store = backend.merchandising()
    report = mine_suggestions(account=account, query_log=log, store=store, verify=verify, **kwargs)
    return report, store.list_suggestions(account.account_id)


def test_mining_keeps_verified_queries_and_flags_those_found_only_through_synonyms(backend) -> None:
    account = _account(backend)
    log = _popular_log(backend, account, "sofa", "couch", "gone", "a@b.com", "boom")
    seen: list[str] = []

    def verify(text: str) -> tuple[int, int]:
        seen.append(text)
        if text == "boom":
            raise RuntimeError("secret query text must not be logged")
        return {"sofa": (4, 4), "couch": (4, 0), "gone": (0, 0)}[text]

    report, (stored, mined_at) = _mine(backend, account, log, verify)
    assert report.candidates == 5 and report.private_dropped == 1 and report.zero_now == 1
    assert report.search_failures == 1 and report.stored == 2
    assert "a@b.com" not in seen
    assert [(s.text, s.searches, s.via_synonyms) for s in stored] == [("couch", 5, True), ("sofa", 5, False)]
    assert mined_at is not None


def test_mining_replaces_the_set_and_bumps_the_version(backend) -> None:
    account = _account(backend)
    aid = account.account_id
    log = _popular_log(backend, account, "sofa")
    store = backend.merchandising()
    store.replace_suggestions(aid, [QuerySuggestion("stale", 9, False)], NOW)
    before = store.config_versions([aid])[aid]
    report, (stored, _) = _mine(backend, account, log, lambda text: (1, 1))
    assert [s.text for s in stored] == ["sofa"] and report.stored == 1
    assert store.config_versions([aid])[aid] == before + 1
    # Nothing qualifies any more: the stale set is still cleared.
    report, (stored, mined_at) = _mine(backend, account, log, lambda text: (0, 0))
    assert report.stored == 0 and report.zero_now == 1 and stored == () and mined_at is None
    assert store.config_versions([aid])[aid] == before + 2
    assert store.load_config(aid).suggestions == ()


def test_the_store_caps_the_set_and_isolates_accounts(backend) -> None:
    a, b = _account(backend), _account(backend)
    store = backend.merchandising()
    many = [QuerySuggestion(f"q{i:04d}", i, False) for i in range(MAX_SUGGESTIONS + 5)]
    assert store.replace_suggestions(a.account_id, many, NOW) == MAX_SUGGESTIONS
    store.replace_suggestions(b.account_id, [QuerySuggestion("mine", 1, True)], NOW)
    assert len(store.list_suggestions(a.account_id)[0]) == MAX_SUGGESTIONS
    assert store.list_suggestions(b.account_id)[0] == (QuerySuggestion("mine", 1, True),)
    config = store.load_config(b.account_id)
    assert config.suggestions == (QuerySuggestion("mine", 1, True),) and config.suggestions_mined_at == NOW


def test_complete_orders_prefix_then_word_matches_and_drops_stale_synonym_completions() -> None:
    stored = [
        QuerySuggestion("grey sofa", 9, False), QuerySuggestion("sofa", 8, False), QuerySuggestion("sofa bed", 8, False),
        QuerySuggestion("couch", 7, True), QuerySuggestion("solar lamp", 3, False),
    ]
    assert complete(stored, "SO", [], 10) == ["sofa", "sofa bed", "solar lamp", "grey sofa"]
    assert complete(stored, "so", [], 2) == ["sofa", "sofa bed"]
    assert complete(stored, "co", [], 5) == []  # found only through synonyms, and there are none now
    from app.merchandising import SynonymSet  # noqa: PLC0415

    synonyms = [SynonymSet(**SynonymBody(kind="two_way", terms=("sofa", "couch")).model_dump(), synonym_id="s",
                           created_at=NOW)]
    assert complete(stored, "co", synonyms, 5) == ["couch"]
    assert complete(stored, "", synonyms, 5) == []


# The catalogue route ---------------------------------------------------------------------------------------------

@pytest.fixture
def api() -> TestClient:
    """The catalogue API as tests/test_catalog_api.py builds it, plus the merchandising routes (block list)."""
    app = FastAPI(dependencies=[Depends(public_keys.key_scope)])
    app.include_router(catalog.router)
    app.include_router(merchandising.router)
    rate_limit.install(app)
    public_keys.install(
        app,
        origin_known=lambda origin: catalog.store is not None and catalog.store.public_origin_known(origin),
        routers=(catalog.router, merchandising.router),
    )
    return TestClient(app)


def _p(pid: str, title: str, brand: str, category: str, locale: str = "us") -> dict:
    return {"product_id": pid, "locale": locale, "title": title, "brand": brand, "attributes": {"category": category}}


PRODUCTS = [
    _p("P1", "Grey sofa", "Sofa Co", "Sofas"), _p("P2", "Sofa bed", "Acme", "Sofas"),
    _p("P3", "Red running shoes", "Runwell", "Shoes"), _p("P4", "Soft blanket", "Sofia Home", "Bedding", "de"),
]


@pytest.fixture(autouse=True)
def _suggest_in_the_fake_cluster(monkeypatch) -> None:
    """Teach the fake cluster the suggest body: bool_prefix over title and brand, category prefix, locale, must_not."""
    original = FakeCluster._search

    def search(cls, docs, body):  # type: ignore[no-untyped-def]
        if "brands" not in body.get("aggs", {}):
            return original(docs, body)
        query = body["query"]["bool"]
        hidden = {v for clause in query.get("must_not", []) for v in clause["ids"]["values"]}
        locales = [c["term"]["locale"] for c in query.get("filter", [])]

        def matches(doc: dict) -> bool:
            for clause in query["should"]:
                if "multi_match" in clause:
                    spec = clause["multi_match"]
                    assert spec["type"] == "bool_prefix" and spec["fields"] == ["title", "brand"]
                    typed = spec["query"].lower().split()
                    words = (doc["title"] + " " + doc.get("brand", "")).lower().split()
                    if all(t in words for t in typed[:-1]) and any(w.startswith(typed[-1]) for w in words):
                        return True
                else:
                    spec = clause["prefix"]["attributes.category"]
                    assert spec["case_insensitive"] is True
                    value = doc.get("attributes", {}).get("category", "")
                    if isinstance(value, str) and value.lower().startswith(spec["value"].lower()):
                        return True
            return False

        found = [
            (pid, doc) for pid, doc in sorted(docs.items())
            if pid not in hidden and all(doc["locale"] == loc for loc in locales) and matches(doc)
        ]
        hits = [{"_id": pid, "_score": 1.0, "_source": doc} for pid, doc in found][: body["size"]]
        aggs = {name: cls._aggregate(spec["terms"] and spec, [doc for _, doc in found]) for name, spec in body["aggs"].items()}
        return httpx.Response(200, json={"hits": {"total": {"value": len(found)}, "hits": hits}, "aggregations": aggs})

    monkeypatch.setattr(FakeCluster, "_search", classmethod(search))


def _shop(api, backend, *, suggestions=(("sofa", 10), ("sofa bed", 8), ("grey sofa", 7), ("solar lamp", 6), ("shoes", 5))):
    account = _sign_up(api, "Acme")
    key = {"X-API-Key": account["api_key"]}
    assert api.put("/v1/catalog/products", headers=key, json={"products": PRODUCTS}).status_code == 200
    if suggestions:
        catalog.merchandising.replace_suggestions(
            account["account_id"], [QuerySuggestion(t, n, False) for t, n in suggestions], datetime.now(timezone.utc)
        )
    return account, key


def _suggest(api, key, query="so", **body):
    return api.post("/v1/catalog/suggest", headers=key, json={"query": query, **body})


def test_suggest_with_a_secret_key_returns_queries_then_brands_then_categories_and_products(cluster, api, backend) -> None:
    _, key = _shop(api, backend)
    response = _suggest(api, key, limit=10)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "query": "so",
        "suggestions": [
            {"text": "sofa", "kind": "query"}, {"text": "sofa bed", "kind": "query"},
            {"text": "solar lamp", "kind": "query"}, {"text": "grey sofa", "kind": "query"},
            {"text": "Sofa Co", "kind": "brand"}, {"text": "Sofia Home", "kind": "brand"},
            {"text": "Sofas", "kind": "category"},
        ],
        "products": [
            {"product_id": "P1", "title": "Grey sofa", "brand": "Sofa Co"},
            {"product_id": "P2", "title": "Sofa bed", "brand": "Acme"},
            {"product_id": "P4", "title": "Soft blanket", "brand": "Sofia Home"},
        ],
    }


def test_suggest_limit_and_validation(cluster, api, backend) -> None:
    _, key = _shop(api, backend)
    body = _suggest(api, key, limit=2).json()
    assert [s["text"] for s in body["suggestions"]] == ["sofa", "sofa bed"] and len(body["products"]) == 2
    for bad in ({"limit": 0}, {"limit": 11}, {"query": ""}, {"query": "x" * 101}, {"locale": "!"}, {"extra": 1}):
        assert _suggest(api, key, **bad).status_code == 422
    assert api.post("/v1/catalog/suggest", headers=key, json={"query": 5}).status_code == 422


def test_suggest_normalises_the_typed_text_and_needs_two_characters_for_products(cluster, api, backend) -> None:
    _, key = _shop(api, backend)
    assert [s["text"] for s in _suggest(api, key, "  SOFA  ").json()["suggestions"]][:1] == ["sofa"]
    one = _suggest(api, key, "s").json()
    assert one["products"] == [] and [s["kind"] for s in one["suggestions"]] == ["query"] * 5
    assert [s["text"] for s in one["suggestions"]] == ["sofa", "sofa bed", "solar lamp", "shoes", "grey sofa"]


def test_suggest_without_mined_completions_or_products(cluster, api, backend) -> None:
    account = _sign_up(api, "New")
    key = {"X-API-Key": account["api_key"]}
    assert _suggest(api, key).json() == {"query": "so", "suggestions": [], "products": []}  # no index yet
    api.put("/v1/catalog/products", headers=key, json={"products": PRODUCTS})
    body = _suggest(api, key).json()  # a new account with no logs gets products, brands and categories only
    assert {s["kind"] for s in body["suggestions"]} == {"brand", "category"} and len(body["products"]) == 3


def test_suggest_locale_filters_products_and_brands(cluster, api, backend) -> None:
    _, key = _shop(api, backend)
    body = _suggest(api, key, locale="us").json()
    assert [p["product_id"] for p in body["products"]] == ["P1", "P2"]
    assert "Sofia Home" not in [s["text"] for s in body["suggestions"]]
    assert [p["product_id"] for p in _suggest(api, key, locale="de").json()["products"]] == ["P4"]


def test_suggest_category_match_is_case_insensitive_and_needs_a_keyword_category(cluster, api, backend) -> None:
    _, key = _shop(api, backend)
    body = _suggest(api, key, "BED").json()
    assert {"text": "Bedding", "kind": "category"} in body["suggestions"]
    other = _sign_up(api, "Plain")
    plain = {"X-API-Key": other["api_key"]}
    api.put("/v1/catalog/products", headers=plain, json={"products": [
        {"product_id": "Q1", "locale": "us", "title": "Sofa", "attributes": {"category": 3}},
    ]})
    body = _suggest(api, plain, "so").json()  # category is numeric here: no category clause, no category values
    assert [p["product_id"] for p in body["products"]] == ["Q1"]
    assert all(s["kind"] != "category" for s in body["suggestions"])


def test_suggest_hides_products_of_enabled_matching_rules_only(cluster, api, backend) -> None:
    account, key = _shop(api, backend)
    aid = account["account_id"]
    rule = catalog.merchandising.create_rule(
        aid, RuleBody(name="hide", condition={"match": "contains", "query": "sofa"}, hide=["P1"])
    )
    assert [p["product_id"] for p in _suggest(api, key, "sofa").json()["products"]] == ["P2"]
    assert [p["product_id"] for p in _suggest(api, key, "so").json()["products"]] == ["P1", "P2", "P4"]  # rule not matched
    catalog.merchandising.replace_rule(aid, rule.rule_id, RuleBody(
        name="hide", enabled=False, condition={"match": "contains", "query": "sofa"}, hide=["P1"]
    ))
    assert [p["product_id"] for p in _suggest(api, key, "sofa").json()["products"]] == ["P1", "P2"]


def test_a_completion_found_only_through_synonyms_goes_when_its_set_is_disabled(cluster, api, backend) -> None:
    account, key = _shop(api, backend, suggestions=())
    aid = account["account_id"]
    catalog.merchandising.replace_suggestions(
        aid, [QuerySuggestion("couch", 5, True), QuerySuggestion("cot", 4, False)], datetime.now(timezone.utc)
    )
    body = SynonymBody(kind="two_way", terms=("sofa", "couch"))
    synonyms = catalog.merchandising.create_synonyms(aid, body)
    assert [s["text"] for s in _suggest(api, key, "co").json()["suggestions"]] == ["couch", "cot", "Sofa Co"]
    catalog.merchandising.replace_synonyms(aid, synonyms.synonym_id, SynonymBody(**{**body.model_dump(), "enabled": False}))
    assert [s["text"] for s in _suggest(api, key, "co").json()["suggestions"]] == ["cot", "Sofa Co"]


def test_a_set_older_than_the_log_retention_is_ignored(cluster, api, backend, monkeypatch) -> None:
    account, key = _shop(api, backend, suggestions=())
    old = datetime.now(timezone.utc) - timedelta(days=91)
    catalog.merchandising.replace_suggestions(account["account_id"], [QuerySuggestion("sofa", 5, False)], old)
    assert [s["kind"] for s in _suggest(api, key).json()["suggestions"]] == ["brand", "brand", "category"]
    monkeypatch.setattr(catalog, "suggestion_max_age_days", 120)
    assert _suggest(api, key).json()["suggestions"][0] == {"text": "sofa", "kind": "query"}


def test_suggestions_never_cross_accounts(cluster, api, backend) -> None:
    _shop(api, backend)
    other = _sign_up(api, "Other")
    body = _suggest(api, {"X-API-Key": other["api_key"]}).json()
    assert body == {"query": "so", "suggestions": [], "products": []}


def test_suggest_needs_a_valid_key_and_reports_a_cluster_failure(cluster, api, backend) -> None:
    _, key = _shop(api, backend)
    assert api.post("/v1/catalog/suggest", json={"query": "so"}).status_code == 401
    cluster.fail = True
    assert _suggest(api, key).status_code == 503


def test_suggest_is_not_logged_and_not_counted(metered, query_log, api, backend, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "free_max_searches_per_month", 2)
    _, key = _shop(api, backend)
    for _ in range(5):
        assert _suggest(api, key).status_code == 200
    assert api.get("/v1/usage", headers=key).json()["searches"] == 0
    assert query_log.summary(_aid(api, key), datetime.now(timezone.utc) - timedelta(days=1)).searches == 0
    assert _search(api, key).status_code == 200


def _aid(api, key) -> str:
    return api.get("/v1/account", headers=key).json()["account_id"]


def test_suggest_answers_429_when_the_free_search_cap_is_reached(metered, api, backend, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "free_max_searches_per_month", 2)
    _, key = _shop(api, backend)
    assert _search(api, key).status_code == 200
    assert _suggest(api, key).status_code == 200
    assert _search(api, key).status_code == 200
    refused = _suggest(api, key)
    assert refused.status_code == 429
    assert refused.json()["code"] == "quota_exceeded" and refused.json()["limit"] == 2
    assert api.get("/v1/usage", headers=key).json()["searches"] == 2  # the refusal counted nothing


def test_suggest_allows_the_request_when_the_counter_cannot_be_read(metered, api, backend, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "free_max_searches_per_month", 1)
    _, key = _shop(api, backend)
    _search(api, key)

    def broken(account_id):  # type: ignore[no-untyped-def]
        raise RuntimeError("database down")

    monkeypatch.setattr(metered, "get", broken)
    assert _suggest(api, key).status_code == 200


# Public keys -----------------------------------------------------------------------------------------------------

def test_a_public_key_with_an_allowed_origin_can_suggest_and_gets_cors_headers(cluster, api, backend) -> None:
    secret = _secret(api)
    api.put("/v1/catalog/products", headers=secret, json={"products": PRODUCTS})
    public = _public(api, secret)["api_key"]
    response = api.post("/v1/catalog/suggest", headers={"X-API-Key": public, "Origin": SHOP}, json={"query": "so"})
    assert response.status_code == 200 and response.headers["access-control-allow-origin"] == SHOP
    preflight = _preflight(api, path="/v1/catalog/suggest")
    assert preflight.status_code == 204 and preflight.headers["access-control-allow-origin"] == SHOP
    assert preflight.headers["access-control-allow-methods"] == "POST"


def test_a_public_key_without_an_allowed_origin_is_refused(cluster, api, backend) -> None:
    secret = _secret(api)
    public = _public(api, secret)["api_key"]
    for headers in ({"X-API-Key": public}, {"X-API-Key": public, "Origin": "https://evil.example.com"}):
        refused = api.post("/v1/catalog/suggest", headers=headers, json={"query": "so"})
        assert refused.status_code == 403 and refused.json()["code"] == "origin_not_allowed"


# The data plane --------------------------------------------------------------------------------------------------

def test_the_snapshot_serves_suggestions_in_the_data_role(plane, api, backend) -> None:
    account, key = _shop(api, backend)
    aid = account["account_id"]
    plane.install()
    assert [s["text"] for s in _suggest(api, key).json()["suggestions"]][:2] == ["sofa", "sofa bed"]
    assert len(plane.snapshot.list_suggestions(aid)[0]) == 5
    # A new mining run reaches the snapshot through the version, like any other configuration change.
    plane.inner_merch.replace_suggestions(aid, [QuerySuggestion("sofabed", 3, False)], datetime.now(timezone.utc))
    plane.poller.tick()
    assert [s["text"] for s in _suggest(api, key).json()["suggestions"]][:1] == ["sofabed"]


# The demo route --------------------------------------------------------------------------------------------------

@pytest.fixture
def demo(cluster, monkeypatch) -> TestClient:
    from app.opensearch.products import DEFAULT_PRODUCT_INDEX  # noqa: PLC0415

    client = OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(cluster))
    cluster.indexes[DEFAULT_PRODUCT_INDEX] = {
        p["product_id"]: {k: v for k, v in p.items()} for p in PRODUCTS
    }
    cluster.mappings[DEFAULT_PRODUCT_INDEX] = {"properties": {"attributes": {"properties": {"category": {"type": "keyword"}}}}}
    cluster.attribute_types[DEFAULT_PRODUCT_INDEX] = {"category": "keyword"}
    monkeypatch.setattr(products, "suggest_engine", OpenSearchEngine(client))
    app = FastAPI()
    app.include_router(products.router)
    rate_limit.install(app)
    return TestClient(app)


def test_the_demo_route_suggests_products_brands_and_categories_without_completions(demo) -> None:
    response = demo.post("/v1/products/suggest", json={"query": "so", "limit": 3})
    assert response.status_code == 200, response.text
    body = response.json()
    assert [(s["text"], s["kind"]) for s in body["suggestions"]] == [
        ("Sofa Co", "brand"), ("Sofia Home", "brand"), ("Sofas", "category"),
    ]
    assert [p["product_id"] for p in body["products"]] == ["P1", "P2", "P4"]


def test_the_demo_route_answers_503_without_the_opensearch_backend(demo, monkeypatch) -> None:
    monkeypatch.setattr(products, "suggest_engine", None)
    assert demo.post("/v1/products/suggest", json={"query": "so"}).status_code == 503


# The merchant's block list -----------------------------------------------------------------------------------------

def _block(api, key, term):
    return api.post("/v1/merchandising/suggestion-blocks", headers=key, json={"term": term})


def test_a_blocked_term_removes_every_completion_that_contains_it_until_unblocked(cluster, api, backend) -> None:
    account, key = _shop(api, backend, suggestions=(("sofa", 9), ("jane doe sofa", 8), ("sofa jane", 7), ("janet", 6)))
    assert [s["text"] for s in _suggest(api, key, "ja").json()["suggestions"] if s["kind"] == "query"] == [
        "jane doe sofa", "janet", "sofa jane",
    ]
    created = _block(api, key, "  Jane ")
    assert created.status_code == 201 and created.json()["term"] == "jane"
    assert _block(api, key, "JANE").status_code == 409  # already blocked, after normalisation
    texts = [s["text"] for s in _suggest(api, key, "ja").json()["suggestions"] if s["kind"] == "query"]
    assert texts == ["janet"]  # whole words only: "janet" is not "jane"
    assert [s["text"] for s in _suggest(api, key, "sofa").json()["suggestions"] if s["kind"] == "query"] == ["sofa"]
    listed = api.get("/v1/merchandising/suggestion-blocks", headers=key).json()["blocks"]
    assert [b["term"] for b in listed] == ["jane"]
    assert api.delete(f"/v1/merchandising/suggestion-blocks/{listed[0]['block_id']}", headers=key).status_code == 204
    assert api.delete(f"/v1/merchandising/suggestion-blocks/{listed[0]['block_id']}", headers=key).status_code == 404
    assert "jane doe sofa" in [s["text"] for s in _suggest(api, key, "ja").json()["suggestions"]]


def test_block_terms_are_per_account_need_a_secret_key_and_are_validated(cluster, api, backend) -> None:
    _, key = _shop(api, backend, suggestions=(("jane sofa", 5),))
    _, other = _shop(api, backend, suggestions=(("jane sofa", 5),))
    assert _block(api, key, "jane").status_code == 201
    assert [s["text"] for s in _suggest(api, other, "ja").json()["suggestions"]] == ["jane sofa"]
    assert api.get("/v1/merchandising/suggestion-blocks", headers=other).json()["blocks"] == []
    assert _block(api, key, "   ").status_code == 422
    assert _block(api, key, "x" * 101).status_code == 422
    public = _public(api, _secret(api))["api_key"]
    refused = api.get("/v1/merchandising/suggestion-blocks", headers={"X-API-Key": public, "Origin": SHOP})
    assert refused.status_code == 403 and refused.json()["code"] == "key_scope"


def test_mining_skips_blocked_terms(backend) -> None:
    from app.merchandising import SuggestionBlockBody  # noqa: PLC0415

    account = _account(backend)
    log = _popular_log(backend, account, "sofa", "jane sofa")
    backend.merchandising().add_suggestion_block(account.account_id, SuggestionBlockBody(term="jane"))
    report, (stored, _) = _mine(backend, account, log, lambda text: (3, 3))
    assert report.blocked == 1 and report.stored == 1
    assert [s.text for s in stored] == ["sofa"]


def test_the_data_plane_applies_a_new_block_after_one_poll(plane, api, backend) -> None:
    from app.merchandising import SuggestionBlockBody  # noqa: PLC0415

    account, key = _shop(api, backend, suggestions=(("sofa", 9), ("sofa jane", 8)))
    plane.install()
    assert [s["text"] for s in _suggest(api, key, "sofa").json()["suggestions"]][:2] == ["sofa", "sofa jane"]
    version = plane.inner_merch.config_versions([account["account_id"]])[account["account_id"]]
    plane.inner_merch.add_suggestion_block(account["account_id"], SuggestionBlockBody(term="jane"))
    assert plane.inner_merch.config_versions([account["account_id"]])[account["account_id"]] == version + 1
    plane.poller.tick()
    assert "sofa jane" not in [s["text"] for s in _suggest(api, key, "sofa").json()["suggestions"]]
