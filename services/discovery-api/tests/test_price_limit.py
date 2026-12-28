"""Price limits written in a query, read as a filter. Routes against the fake cluster from test_catalog_api."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.test_catalog_api import FakeCluster, FakeEmbedder, _sign_up, cluster, model  # noqa: F401 - fixtures

from app.merchandising import RewriteBody
from app.query.price import price_limit
from app.routes import catalog, merchandising


@pytest.mark.parametrize(("query", "rest", "bounds"), [
    ("red sofa under $500", "red sofa", {"lt": 500}),
    ("under $500 red sofa", "red sofa", {"lt": 500}),
    ("Sofa UNDER US$ 1,299.50!", "Sofa", {"lt": 1299.5}),
    ("sofa for less than 500 dollars", "sofa", {"lt": 500}),
    ("lamp below 50€ for kitchen", "lamp for kitchen", {"lt": 50}),
    ("lamp over £50", "lamp", {"gt": 50}),
    ("lamp above 50", "lamp", {"gt": 50}),
    ("desk at least 100", "desk", {"gte": 100}),
    ("sofa between 200 and 400", "sofa", {"gte": 200, "lte": 400}),
    ("sofa between $400 and $200", "sofa", {"gte": 200, "lte": 400}),
    ("wool rug from $50 to $80", "wool rug", {"gte": 50, "lte": 80}),
    ("rug $100-200", "rug", {"gte": 100, "lte": 200}),
    ("lamp over $50 and under $100", "lamp", {"gt": 50, "lt": 100}),
    ("lamp over 50 under 100", "lamp", {"gt": 50, "lt": 100}),
    ("iphone 12 under $300", "iphone 12", {"lt": 300}),
])
def test_a_limit_is_read_and_its_words_removed(query: str, rest: str, bounds: dict[str, float]) -> None:
    found = price_limit(query)
    assert found is not None and (found.query, dict(found.bounds)) == (rest, bounds)


@pytest.mark.parametrize("query", [
    "sofa", "rug under 8 feet", 'tv stand under 60"', "bed under 5000lbs", "shelf under 12 x 30",  # sizes
    "pictures to hang over fireplace", "under bed storage", "underlay $50", "toys ages 3 to 5", "sofa to 400",
    "lamp under $1.000", "lamp under $1k",  # an amount cut short would be wrong
    "sofa over $500 under $100", "sofa under $5 under $6",  # limits that contradict or repeat
    "under $500",  # nothing left to search
])
def test_other_text_is_left_alone(query: str) -> None:
    assert price_limit(query) is None


def test_a_long_query_is_read_quickly() -> None:
    assert price_limit("for " * 5000 + "1" * 5000) is None


# Routes --------------------------------------------------------------------------------------------------------------


@pytest.fixture
def api(cluster: FakeCluster, backend, monkeypatch) -> TestClient:  # noqa: F811
    monkeypatch.setattr(catalog, "merchandising", backend.merchandising())
    app = FastAPI()
    app.include_router(catalog.router)
    app.include_router(merchandising.router)
    return TestClient(app)


def _shop(api: TestClient, products: list[tuple[str, str, object]]) -> dict:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    loaded = api.put("/v1/catalog/products", headers=key, json={"products": [
        {"product_id": i, "locale": "us", "title": title, "attributes": {} if price is None else {"price": price}}
        for i, title, price in products
    ]})
    assert loaded.status_code == 200 and loaded.json()["failed"] == [], loaded.text
    return key


@pytest.fixture
def shop(api: TestClient) -> dict:
    return _shop(api, [
        ("S1", "Velvet sofa", 300.0), ("S2", "Linen sofa", 500.0), ("S3", "Oak sofa", 900.0), ("S4", "Old sofa", None),
        ("L1", "Desk lamp", 40.0),
    ])


def _search(api: TestClient, key: dict, query: str, **more: object) -> dict:
    response = api.post("/v1/catalog/search", headers=key, json={"query": query, **more})
    assert response.status_code == 200 and response.json()["error"] is None, response.text
    return response.json()


def _ids(found: dict) -> set[str]:
    return {result["product_id"] for result in found["results"]}


def _bounds(found: dict) -> dict:
    return {k: v for k, v in (found["price_limit"] or {}).items() if v is not None}


def test_only_products_within_the_limit_are_found(api, shop) -> None:
    found = _search(api, shop, "sofa under $500")
    assert (_ids(found), found["total_matches"], _bounds(found)) == ({"S1"}, 1, {"lt": 500.0})
    assert _ids(_search(api, shop, "sofa between 300 and 500")) == {"S1", "S2"}
    assert _search(api, shop, "sofa")["price_limit"] is None


def test_it_combines_with_spelling_and_the_price_facet_shows_every_price(api, shop) -> None:
    found = _search(api, shop, "velvt sofa under $500", facets=["price"])
    assert (found["corrected_query"], _ids(found)) == ("velvet sofa", {"S1"})
    assert _search(api, shop, "sofa under $500", facets=["price"])["facets"]["price"]["max"] == 900.0


def test_a_price_filter_in_the_request_wins(api, shop) -> None:
    found = _search(api, shop, "sofa under $400", filters={"price": {"gte": 600.0}})
    assert (_ids(found), found["price_limit"]) == ({"S3"}, None)


def test_it_can_be_turned_off_per_request(api, shop) -> None:
    found = _search(api, shop, "sofa under $500", read_price_limits=False)
    assert found["price_limit"] is None and "S3" in _ids(found)


@pytest.mark.parametrize("price", [None, "300"])
def test_without_a_numeric_price_the_words_are_searched(api, price) -> None:
    key = _shop(api, [("S1", "Velvet sofa", price)])
    found = _search(api, key, "sofa under $5")
    assert found["price_limit"] is None and _ids(found) == {"S1"}


def test_an_account_without_products_finds_nothing(api) -> None:
    assert _search(api, {"X-API-Key": _sign_up(api, "Empty")["api_key"]}, "sofa under $5")["total_matches"] == 0


def test_hybrid_search_keeps_the_limit_and_embeds_the_rest(api, model: FakeEmbedder, monkeypatch) -> None:  # noqa: F811
    key = _shop(api, [("S1", "Velvet sofa", 300.0), ("S3", "Oak sofa", 900.0)])
    asked: list[str] = []
    embed = model.embed
    monkeypatch.setattr(model, "embed", lambda text: asked.append(text) or embed(text))
    found = _search(api, key, "sofa under $500")
    assert (found["retrieval"], _ids(found), asked) == ("hybrid", {"S1"}, ["sofa"])


def _rule(api: TestClient, key: dict, query: str, match: str) -> str:
    made = api.post("/v1/merchandising/rules", headers=key, json={
        "name": query, "condition": {"match": match, "query": query}, "pins": [{"product_id": "S1", "position": 1}],
    })
    assert made.status_code == 201, made.text
    return made.json()["rule_id"]


def test_rules_match_the_text_with_and_without_the_limit(api, shop) -> None:
    rules = {_rule(api, shop, "sofa", "is"), _rule(api, shop, "under $500", "contains")}
    assert set(_search(api, shop, "sofa under $500")["applied_rules"]) == rules


def _rewrite(key: dict, query: str, rewrite: str) -> None:
    account = catalog._store().authenticate(key["X-API-Key"])
    catalog.merchandising.add_rewrite(
        account.account_id, RewriteBody(query=query, rewrite=rewrite), status="approved", source="manual",
        products_found=1, sample_product_ids=(),
    )


def test_a_rewrite_of_the_rest_keeps_the_limit(api, shop) -> None:
    _rewrite(shop, "couch", "sofa")
    found = _search(api, shop, "couch under $500")
    assert (found["rewritten_query"], _ids(found), _bounds(found)) == ("sofa", {"S1"}, {"lt": 500.0})


def test_a_rewrite_of_the_whole_text_comes_first(api, shop) -> None:
    _rewrite(shop, "xqzt under $50", "sofa")
    found = _search(api, shop, "xqzt under $50")
    assert (found["rewritten_query"], found["price_limit"], len(_ids(found))) == ("sofa", None, 4)


def test_the_preview_reads_it_on_both_sides_and_the_jobs_never_do(api, shop) -> None:
    both = api.post("/v1/merchandising/preview", headers=shop, json={"query": "sofa under $500"}).json()
    assert [_bounds(side) for side in both.values()] == [{"lt": 500.0}] * 2
    account = catalog._store().authenticate(shop["X-API-Key"])
    plain = catalog.run_search(account, catalog.ProductSearchRequest(query="sofa under $500"))
    assert plain.price_limit is None and plain.total_matches > 1


def test_the_log_keeps_the_text_as_typed(api, shop, backend, monkeypatch) -> None:
    seen = []
    log = backend.query_log()
    record = log.record
    monkeypatch.setattr(log, "record", lambda event: seen.append(event.user_query) or record(event))
    monkeypatch.setattr(catalog, "query_log", log)
    _search(api, shop, "sofa under $500")
    assert seen == ["sofa under $500"]
