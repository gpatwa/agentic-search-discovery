"""Facet counts on catalogue search: request validation, OpenSearch aggregations, Python
counting as the fallback for results ranked here (hybrid fusion, merchandising rules), the pages past those results, the rewrite fallback and the type cache.
Routes run against the fake cluster from test_catalog_api, which answers ``terms`` and ``stats`` aggregations."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from tests.test_catalog_api import (  # noqa: F401 - fixtures
    FakeEmbedder,
    _job,
    _product,
    _sign_up,
    cluster,
    is_search,
    model,
    searches,
)

from app.engine.opensearch import OpenSearchEngine
from app.opensearch.client import OpenSearchClient
from app.opensearch.products import (
    Facet,
    FacetValue,
    ProductHit,
    disjunctive_keys,
    facet_aggregations,
    facet_kinds,
    facets_from_aggregations,
    facets_from_hits,
    fold,
)
from app.routes import catalog, merchandising
from app.routes.products import ProductSearchRequest


@pytest.fixture
def api() -> TestClient:
    app = FastAPI()
    app.include_router(catalog.router)
    app.include_router(merchandising.router)
    return TestClient(app)


def _p(pid: str, title: str, brand: str = "", locale: str = "us", **attributes):  # type: ignore[no-untyped-def]
    return {"product_id": pid, "locale": locale, "title": title, "brand": brand, "attributes": attributes}


def _load(api: TestClient, key: dict, *products: dict) -> None:
    response = api.put("/v1/catalog/products", headers=key, json={"products": list(products)})
    assert response.status_code == 200 and response.json()["failed"] == [], response.text


def _search(api: TestClient, key: dict, query: str = "sofa", **extra) -> dict:  # type: ignore[no-untyped-def]
    response = api.post("/v1/catalog/search", headers=key, json={"query": query, **extra})
    assert response.status_code == 200, response.text
    return response.json()


def _values(facet: dict) -> list[tuple]:
    return [(v["value"], v["count"]) for v in facet["values"]]


def _catalogue(api: TestClient) -> dict:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _load(
        api, key,
        _p("P1", "grey sofa", "Acme", category="Sofas", in_stock=True, price=499, tags=["a", "b"]),
        _p("P2", "blue sofa", "Acme", category="Sofas", in_stock=False, price=1299.5, tags=["a"]),
        _p("P3", "green sofa", "Zed", category="Sofas", in_stock=True, price=99, tags=["b"]),
        _p("P4", "sofa table", "Zed", category="Tables", in_stock=True),
        _p("P5", "sofa mat", "", category="sofas"),
        _p("P6", "office chair", "Acme", category="Chairs", in_stock=True, price=10),
    )
    return key


# Request validation -----------------------------------------------------------------------------------------------

def _request(**extra):  # type: ignore[no-untyped-def]
    return ProductSearchRequest.model_validate({"query": "sofa", **extra})


def test_facet_request_defaults_and_valid_keys() -> None:
    assert _request().facets == [] and _request().facet_size == 10
    request = _request(facets=["brand", "category", "price"], facet_size=50)
    assert request.facets == ["brand", "category", "price"] and request.facet_size == 50
    assert _request(facets=[f"k{i}" for i in range(10)]).facets


@pytest.mark.parametrize("extra", [
    {"facets": [f"k{i}" for i in range(11)]},
    {"facets": ["a", "a"]},
    {"facets": ["Bad-Key"]},
    {"facets": [""]},
    {"facets": ["1st"]},
    {"facets": [3]},
    {"facets": "brand"},
    {"facet_size": 0},
    {"facet_size": 51},
    {"facet_size": "10"},
])
def test_facet_request_rejections(extra) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValidationError):
        _request(**extra)


def test_a_bad_facet_is_a_422_over_http(cluster, api) -> None:  # noqa: F811
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    response = api.post("/v1/catalog/search", headers=key, json={"query": "sofa", "facets": ["a", "a"]})
    assert response.status_code == 422


# Plain keyword search: aggregations -------------------------------------------------------------------------------

def test_no_facets_requested_means_none_and_no_aggs_are_sent(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _catalogue(api)
    bodies: list[dict] = []
    original = cluster.__call__

    def spy(request: httpx.Request) -> httpx.Response:
        bodies.extend(searches(request))
        return original(request)

    monkeypatch.setattr(
        catalog, "engine", OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(spy)))
    )
    found = _search(api, key)
    assert found["facets"] == {} and found["total_matches"] == 5
    assert bodies and all("aggs" not in body for body in bodies)


def test_text_boolean_numeric_and_brand_facets(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    found = _search(api, key, facets=["category", "in_stock", "price", "brand"])
    assert list(found["facets"]) == ["category", "in_stock", "price", "brand"]
    assert found["total_matches"] == 5
    # P5's "sofas" counts with the others, under the commonest spelling.
    assert found["facets"]["category"] == {
        "type": "values", "values": [
            {"value": "Sofas", "count": 4}, {"value": "Tables", "count": 1},
        ], "min": None, "max": None, "count": 0,
    }
    assert _values(found["facets"]["in_stock"]) == [(True, 3), (False, 1)]
    assert all(isinstance(v["value"], bool) for v in found["facets"]["in_stock"]["values"])
    assert found["facets"]["price"] == {"type": "range", "values": [], "min": 99.0, "max": 1299.5, "count": 3}
    assert _values(found["facets"]["brand"]) == [("Acme", 2), ("Zed", 2)]  # the product without a brand is not a value


def test_the_facets_count_all_matches_not_just_the_page(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    found = _search(api, key, facets=["category"], page_size=1)
    assert len(found["results"]) == 1 and sum(v["count"] for v in found["facets"]["category"]["values"]) == 5


def test_list_attributes_count_each_product_once_per_value(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    assert _values(_search(api, key, facets=["tags"])["facets"]["tags"]) == [("a", 2), ("b", 2)]


def test_unknown_key_is_empty_and_sends_no_aggregation(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _catalogue(api)
    bodies: list[dict] = []
    original = cluster.__call__

    def spy(request: httpx.Request) -> httpx.Response:
        bodies.extend(searches(request))
        return original(request)

    monkeypatch.setattr(
        catalog, "engine", OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(spy)))
    )
    found = _search(api, key, facets=["nothing", "category"])
    assert found["facets"]["nothing"] == {"type": "values", "values": [], "min": None, "max": None, "count": 0}
    assert _values(found["facets"]["category"])[0] == ("Sofas", 4)
    assert set(bodies[-1]["aggs"]) == {"facet_category"}


def test_facet_size_caps_values_and_ties_break_by_value(cluster, api) -> None:  # noqa: F811
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _load(api, key, *[_p(f"P{i}", "sofa", color=c) for i, c in enumerate("dbacbd", start=1)])
    full = _values(_search(api, key, facets=["color"])["facets"]["color"])
    assert full == [("b", 2), ("d", 2), ("a", 1), ("c", 1)]  # count desc, then value asc
    assert _values(_search(api, key, facets=["color"], facet_size=3)["facets"]["color"]) == full[:3]
    assert _values(_search(api, key, facets=["color"], facet_size=1)["facets"]["color"]) == [("b", 2)]


def test_aggregations_come_from_the_widened_run(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _catalogue(api)
    seen: list[tuple[str, dict]] = []
    original = cluster.__call__

    def spy(request: httpx.Request) -> httpx.Response:
        response = original(request)
        if is_search(request):
            body = json.loads(request.content)
            seen.append((_rule(body), body, response.json()))
        return response

    monkeypatch.setattr(
        catalog, "engine", OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(spy)))
    )
    found = _search(api, key, "grey chair", facets=["category"])  # no product has both words: widen to any word
    assert found["match"] == "any" and found["total_matches"] == 2
    assert [rule for rule, _, _ in seen] == ["all", "any", "any"]  # the type vote, widened, then the results
    assert [("aggs" in body) for _, body, _ in seen] == [False, False, True]
    assert seen[0][2]["hits"]["total"]["value"] == 0
    assert _values(found["facets"]["category"]) == [("Chairs", 1), ("Sofas", 1)]


def test_filters_narrow_the_other_keys_and_a_filtered_key_drops_only_its_own(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    found = _search(api, key, facets=["category", "brand", "in_stock"], filters={"category": "Sofas", "in_stock": True})
    assert found["total_matches"] == 2 and {r["product_id"] for r in found["results"]} == {"P1", "P3"}
    # category: in_stock still applies (P1, P3, P4); in_stock: category still applies, ignoring case (P1, P2, P3; P5 has
    # no in_stock); brand has no filter, so it counts the results.
    assert _values(found["facets"]["category"]) == [("Sofas", 2), ("Tables", 1)]
    assert _values(found["facets"]["in_stock"]) == [(True, 2), (False, 1)]
    assert _values(found["facets"]["brand"]) == [("Acme", 1), ("Zed", 1)]
    assert _values(_search(api, key, facets=["category"], locale="de")["facets"]["category"]) == []


# Disjunctive facets -----------------------------------------------------------------------------------------------

def _bodies(cluster, monkeypatch) -> list[dict]:  # type: ignore[no-untyped-def]  # noqa: F811
    """Every search body sent from now on."""
    bodies: list[dict] = []
    original = cluster.__call__

    def spy(request: httpx.Request) -> httpx.Response:
        bodies.extend(searches(request))
        return original(request)

    monkeypatch.setattr(
        catalog, "engine", OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(spy)))
    )
    return bodies


def test_one_filtered_key_keeps_its_other_values(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _catalogue(api)
    bodies = _bodies(cluster, monkeypatch)
    found = _search(api, key, facets=["category", "brand"], filters={"category": "Sofas"})
    assert found["total_matches"] == 4  # P1, P2, P3 and P5 ("sofas"): the filter ignores case
    assert _values(found["facets"]["category"]) == [("Sofas", 4), ("Tables", 1)]
    assert _values(found["facets"]["brand"]) == [("Acme", 2), ("Zed", 1)]  # no filter on brand: the results
    _, body = bodies  # after the type vote, one request: the hits are post-filtered, the category aggregation is not
    assert body["post_filter"] == {"bool": {"should": [
        {"term": {"attributes.category": {"value": "Sofas", "case_insensitive": True}}},
        {"term": {"attributes.category.lower": "Sofas"}},
    ], "minimum_should_match": 1}}
    assert "Sofas" not in json.dumps(body["query"]["bool"]["filter"])  # nothing is left to filter in the query itself
    assert body["aggs"]["facet_category"] == {"terms": {
        "field": "attributes.category.lower", "size": 10, "order": [{"_count": "desc"}, {"_key": "asc"}],
    }, "aggs": body["aggs"]["facet_category"]["aggs"]}
    assert body["aggs"]["facet_brand"]["filter"] == {"bool": {"filter": [body["post_filter"]]}}


def test_a_list_filter_is_or_within_its_key(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    unfiltered = _search(api, key, facets=["category"])
    found = _search(api, key, facets=["category"], filters={"category": ["Sofas", "Tables"]})
    assert found["total_matches"] == 5
    assert found["facets"]["category"] == unfiltered["facets"]["category"]


def test_a_numeric_facet_with_a_range_filter_keeps_its_full_range(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    found = _search(api, key, facets=["price", "category"], filters={"price": {"gte": 100}})
    assert found["total_matches"] == 2  # P1 (499) and P2 (1299.5)
    assert found["facets"]["price"] == {"type": "range", "values": [], "min": 99.0, "max": 1299.5, "count": 3}
    assert _values(found["facets"]["category"]) == [("Sofas", 2)]


def test_a_filter_on_a_key_not_faceted_sends_no_post_filter(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _catalogue(api)
    bodies = _bodies(cluster, monkeypatch)
    found = _search(api, key, facets=["category"], filters={"in_stock": True})
    assert found["total_matches"] == 3 and _values(found["facets"]["category"]) == [("Sofas", 2), ("Tables", 1)]
    assert "post_filter" not in bodies[-1] and "filter" not in bodies[-1]["aggs"]["facet_category"]


def test_the_brand_facet_is_never_disjunctive(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    # "brand" as a filter is an attribute that no product has, so it matches nothing; the brand facet (the brand
    # field) counts the results and is not counted without that filter.
    found = _search(api, key, facets=["brand"], filters={"brand": "Acme"})
    assert found["total_matches"] == 0 and _values(found["facets"]["brand"]) == []


def test_a_filtered_key_with_rules_counts_the_reranked_list_without_its_filter(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    rule = api.post("/v1/merchandising/rules", headers=key, json={
        "name": "hide", "condition": {"match": "always"}, "hide": ["P1"],
    })
    assert rule.status_code == 201, rule.text
    found = _search(api, key, facets=["category", "in_stock"], filters={"category": "Sofas", "in_stock": True})
    assert found["applied_rules"] and [r["product_id"] for r in found["results"]] == ["P3"]
    # Hidden P1 is counted nowhere. category without its filter: P3, P4 (in stock); in_stock without its: P2, P3.
    assert _values(found["facets"]["category"]) == [("Sofas", 1), ("Tables", 1)]
    assert _values(found["facets"]["in_stock"]) == [(False, 1), (True, 1)]


def test_hybrid_disjunctive_counts_match_the_unfiltered_fused_list(cluster, model, api) -> None:  # noqa: F811
    key = _catalogue(api)
    unfiltered = _search(api, key, facets=["category", "brand"])
    found = _search(api, key, facets=["category", "brand"], filters={"category": "Tables"})
    assert found["retrieval"] == "hybrid" and [r["product_id"] for r in found["results"]] == ["P4"]
    # One filter, so its own facet is the fused list with no filter at all; brand counts the one result.
    assert found["facets"]["category"] == unfiltered["facets"]["category"]
    assert dict(_values(found["facets"]["category"]))["Sofas"] >= 3
    assert _values(found["facets"]["brand"]) == [("Zed", 1)]


def test_the_word_rule_of_the_results_is_kept_for_the_recount(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _catalogue(api)
    rule = api.post("/v1/merchandising/rules", headers=key, json={
        "name": "hide", "condition": {"match": "always"}, "hide": ["P2"],
    })
    assert rule.status_code == 201, rule.text
    bodies = _bodies(cluster, monkeypatch)
    found = _search(api, key, "grey chair", facets=["category"], filters={"category": "Chairs"})
    assert found["match"] == "any" and [r["product_id"] for r in found["results"]] == ["P6"]
    assert _values(found["facets"]["category"]) == [("Chairs", 1), ("Sofas", 1)]  # P6 and P1 (grey sofa)
    rules = [_rule(b) for b in bodies if "multi_match" in json.dumps(b["query"])]
    # The type vote, strict then widened; the results and the recount are widened without trying strict again.
    assert rules == ["all", "any", "any", "any"]


def _rule(body: dict) -> str:
    """The word rule a keyword request used: the strict one has the ``2<75%`` clause."""
    return "all" if "minimum_should_match\": \"2<75%" in json.dumps(body["query"]) else "any"


def _failing_on(cluster, monkeypatch, failing: int, *, once: bool = False) -> list[dict]:  # type: ignore[no-untyped-def]  # noqa: F811
    """Search bodies sent from now on; the request holding the ``failing``-th search (1-based) answers 503, and so do
    the ones after it unless ``once``."""
    failed = False
    bodies: list[dict] = []
    original = cluster.__call__

    def spy(request: httpx.Request) -> httpx.Response:
        nonlocal failed
        sent = searches(request)
        bodies.extend(sent)
        if sent and len(bodies) >= failing and not (once and failed):
            failed = True
            return httpx.Response(503)
        return original(request)

    monkeypatch.setattr(
        catalog, "engine", OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(spy)))
    )
    return bodies


def _hide(api: TestClient, key: dict, *product_ids: str, pins: list | None = None) -> None:
    rule = api.post("/v1/merchandising/rules", headers=key, json={
        "name": "rule", "condition": {"match": "always"}, "hide": list(product_ids), "pins": pins or [],
    })
    assert rule.status_code == 201, rule.text


@pytest.mark.parametrize("hybrid", [False, True])
def test_a_failed_count_falls_back_to_counting_the_ranked_results(
    cluster, api, monkeypatch, caplog, request, hybrid  # noqa: F811
) -> None:
    if hybrid:
        request.getfixturevalue("model")  # before the load, so the index holds vectors
    key = _catalogue(api)
    if not hybrid:
        _hide(api, key, "P2")  # rules rank the results here
    # Keyword with rules: the type vote, the results, then the count. Hybrid: the vote, keyword results, vector results,
    # the vector search without the filter, then the count.
    failing = 5 if hybrid else 3
    bodies = _failing_on(cluster, monkeypatch, failing, once=True)
    with caplog.at_level("WARNING", logger="app.opensearch.products"):
        found = _search(api, key, facets=["category", "brand"], filters={"category": "Sofas"})
    assert found.get("error") is None and found["retrieval"] == ("hybrid" if hybrid else "lexical")
    # The failed request held the count and the page's products; the ranked products are then read by ID.
    assert len(bodies) == failing + 2
    assert found["total_matches"] >= 3 and all(r["attributes"]["category"].lower() == "sofas" for r in found["results"])
    assert _values(found["facets"]["category"]) == [("Sofas", found["total_matches"])]
    (record,) = [r for r in caplog.records if "failed" in r.getMessage()]
    # The error type only, never the query or the response.
    assert record.getMessage() == "counting every match failed, counting the ranked results instead: OpenSearchUnavailable"


def test_a_failed_vector_search_for_a_filter_leaves_only_its_products_out(  # noqa: F811
    cluster, model, api, monkeypatch, caplog  # noqa: F811
) -> None:
    key = _catalogue(api)
    asked = {"facets": ["category", "brand"], "filters": {"category": "Sofas"}}
    original = cluster.__call__

    def spy(request: httpx.Request) -> httpx.Response:
        nearest = any("knn" in body["query"] for body in searches(request))
        return httpx.Response(503) if nearest and request.url.path.endswith("/_msearch") else original(request)

    monkeypatch.setattr(
        catalog, "engine", OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(spy)))
    )
    with caplog.at_level("WARNING", logger="app.opensearch.products"):
        found = _search(api, key, **asked)
    assert found["retrieval"] == "hybrid" and dict(_values(found["facets"]["category"]))["Tables"] == 1  # a keyword match
    assert [r.getMessage() for r in caplog.records if "failed" in r.getMessage()] == [
        "vector search for a filter's counts failed, leaving it out: OpenSearchUnavailable"
    ]


@pytest.mark.parametrize("hybrid", [False, True])
def test_one_request_counts_every_filter(cluster, api, monkeypatch, request, hybrid) -> None:  # noqa: F811
    if hybrid:
        request.getfixturevalue("model")
    key = _catalogue(api)
    if not hybrid:
        _hide(api, key, "P2")
    sent: list[list[dict]] = []
    original = cluster.__call__

    def spy(request: httpx.Request) -> httpx.Response:
        sent.append(searches(request))
        return original(request)

    monkeypatch.setattr(
        catalog, "engine", OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(spy)))
    )
    filters = {"category": "Sofas", "in_stock": True, "price": {"gte": 1}}
    _search(api, key, facets=["category", "in_stock", "price"], filters=filters)
    sent = [bodies for bodies in sent if bodies]
    # The type vote and the results; for hybrid the vector results and, together, one vector search per filter.
    # Last, together, the count and the texts of the products on the page.
    assert [len(bodies) for bodies in sent] == ([1, 1, 1, 3, 2] if hybrid else [1, 1, 2])
    assert list(sent[-1][0]["aggs"]) == ["facet_category", "facet_in_stock", "facet_price"]


def test_a_pin_from_outside_the_matches_counts_where_choosing_a_value_would_show_it(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    _hide(api, key, pins=[{"product_id": "P6", "position": 1}])  # P6 "office chair" (Chairs) never matches "sofa"
    found = _search(api, key, facets=["category"], filters={"category": "Sofas"})
    assert "P6" not in [r["product_id"] for r in found["results"]]  # fails the filter, so it is not shown
    assert found["total_matches"] == 4
    assert _values(found["facets"]["category"]) == [("Sofas", 4), ("Chairs", 1), ("Tables", 1)]
    chairs = _search(api, key, filters={"category": "Chairs"})
    assert [r["product_id"] for r in chairs["results"]] == ["P6"] and chairs["total_matches"] == 1


def test_a_ranked_search_that_fits_and_wants_no_facets_counts_nothing(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _catalogue(api)
    _hide(api, key, "P1")
    bodies = _bodies(cluster, monkeypatch)
    found = _search(api, key, filters={"in_stock": True})
    assert found["applied_rules"] and found["total_matches"] == 2  # P3, P4: P1 is hidden
    assert len(bodies) == 3 and "aggs" not in bodies[2]  # the type vote, the results and the page's texts


@pytest.mark.parametrize("hybrid", [False, True])
def test_texts_are_read_only_for_the_products_on_the_page(cluster, api, monkeypatch, request, hybrid) -> None:  # noqa: F811
    if hybrid:
        request.getfixturevalue("model")
    key = _catalogue(api)
    if not hybrid:
        _hide(api, key, "P2")
    bodies = _bodies(cluster, monkeypatch)
    found = _search(api, key, facets=["category"], page_size=2)
    assert [r["title"] for r in found["results"]] == [cluster.docs(next(iter(cluster.aliases)))[r["product_id"]]["title"] for r in found["results"]]
    assert all(r["title"] and r["attributes"] for r in found["results"])
    with_texts = [body for body in bodies if "description" in (body.get("_source") or [])]
    assert sum(body["size"] for body in with_texts) == 2


# Past the ranked results ------------------------------------------------------------------------------------------

def _pages(api: TestClient, key: dict, size: int, **extra) -> tuple[list[dict], set[int]]:  # type: ignore[no-untyped-def]
    results: list[dict] = []
    totals: set[int] = set()
    for page in range(1, 20):
        found = _search(api, key, page=page, page_size=size, **extra)
        totals.add(found["total_matches"])
        results += found["results"]
        if len(found["results"]) < size:
            break
    return results, totals


@pytest.mark.parametrize("size", [1, 2, 3, 5])
@pytest.mark.parametrize("ranking", ["rules", "hybrid", "both"])
def test_the_other_matches_follow_the_ranked_ones(cluster, api, monkeypatch, request, ranking, size) -> None:  # noqa: F811
    monkeypatch.setattr("app.opensearch.products.HYBRID_DEPTH", 3)
    if ranking != "rules":
        request.getfixturevalue("model")
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _load(api, key, *[_p(f"S{i:02}", "grey sofa", "Acme", category="Sofas" if i % 2 else "Beds") for i in range(12)],
          _p("X1", "office chair", category="Chairs"))
    hidden = [] if ranking == "hybrid" else ["S01", "S09"]  # one ranked, one past the ranked
    if hidden:
        _hide(api, key, *hidden, pins=[{"product_id": "S11", "position": 1}, {"product_id": "X1", "position": 2}])
    results, totals = _pages(api, key, size)
    ids = [r["product_id"] for r in results]
    assert totals == {len(ids)} and len(ids) == len(set(ids))  # the same total on every page, nothing twice
    assert {f"S{i:02}" for i in range(12)} - set(hidden) <= set(ids) and not set(hidden) & set(ids)
    assert [r["rank"] for r in results] == list(range(1, len(ids) + 1))
    if hidden:
        assert ids[:2] == ["S11", "X1"]
    if ranking == "hybrid":
        assert [r["score"] for r in results] == sorted((r["score"] for r in results), reverse=True)
    counted = _search(api, key, facets=["category"], page_size=size)
    assert counted["total_matches"] == len(ids)
    assert sum(count for _, count in _values(counted["facets"]["category"])) == len(ids)
    if ranking != "hybrid":
        for value, count in _values(counted["facets"]["category"]):
            assert _search(api, key, filters={"category": value})["total_matches"] == count


def test_a_page_past_the_ranked_results_fails_when_it_cannot_be_read(cluster, api, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr("app.opensearch.products.HYBRID_DEPTH", 3)
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _load(api, key, *[_p(f"S{i:02}", "grey sofa") for i in range(12)])
    _hide(api, key, "NONE")
    # No product has a category, so there is no type vote: the results, then the request for the rest.
    _failing_on(cluster, monkeypatch, 2, once=True)
    first = _search(api, key, page_size=2)  # the ranked results answer it
    assert first["error"] is None and len(first["results"]) == 2 and first["total_matches"] == 3
    _failing_on(cluster, monkeypatch, 2)
    assert _search(api, key, page=3, page_size=2)["error"]["code"] == "search_unavailable"


def test_the_demo_route_has_disjunctive_facets(cluster, api, monkeypatch) -> None:  # noqa: F811
    from app.accounts.store import product_index_for
    from app.routes import products

    account = _sign_up(api, "Demo")
    key = {"X-API-Key": account["api_key"]}
    _load(api, key, _p("D1", "red sofa", category="Sofas"), _p("D2", "sofa table", category="Tables"))
    monkeypatch.setattr(products, "service", products.ProductSearchService(
        catalog.engine, product_index_for(account["account_id"]), attribute_types={"category": "keyword"},
    ))
    demo = FastAPI()
    demo.include_router(products.router)
    response = TestClient(demo).post("/v1/products/search", json={
        "query": "sofa", "facets": ["category"], "filters": {"category": "Sofas"},
    })
    assert response.status_code == 200, response.text
    found = response.json()
    assert found["total_matches"] == 1 and _values(found["facets"]["category"]) == [("Sofas", 1), ("Tables", 1)]


# Results ranked here: Python counting ------------------------------------------------------------------------------

def test_hybrid_facets_are_counted_in_python_with_the_same_shapes(cluster, model, api) -> None:  # noqa: F811
    key = _catalogue(api)
    found = _search(api, key, facets=["category", "in_stock", "price", "brand", "tags", "nothing"])
    assert found["retrieval"] == "hybrid"
    facets = found["facets"]
    total = found["total_matches"]
    assert total >= 5
    # Every keyword match is in the fused list, so the shapes and the counts for those products agree with the
    # aggregations; the vector side may add products, so compare against what came back.
    assert facets["nothing"] == {"type": "values", "values": [], "min": None, "max": None, "count": 0}
    assert facets["price"]["type"] == "range" and facets["price"]["count"] >= 3
    assert facets["price"]["min"] <= 99.0 and facets["price"]["max"] >= 1299.5
    for name in ("category", "in_stock", "brand", "tags"):
        assert facets[name]["type"] == "values" and facets[name]["min"] is None and facets[name]["count"] == 0
        counts = [v["count"] for v in facets[name]["values"]]
        assert counts == sorted(counts, reverse=True) and all(c <= total for c in counts)
    assert all(isinstance(v["value"], bool) for v in facets["in_stock"]["values"])
    assert dict(_values(facets["category"]))["Sofas"] >= 3


def test_rules_rerank_counts_the_ranked_list_hidden_out_pinned_in(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    before = _search(api, key, facets=["category", "brand"])
    assert _values(before["facets"]["category"])[0] == ("Sofas", 4)
    rule = api.post("/v1/merchandising/rules", headers=key, json={
        "name": "hide and pin", "condition": {"match": "always"}, "hide": ["P1", "P2"],
        "pins": [{"product_id": "P6", "position": 1}],
    })
    assert rule.status_code == 201, rule.text
    found = _search(api, key, facets=["category", "brand"], page_size=1)  # counted before paging
    assert found["total_matches"] == 4 and found["applied_rules"]
    assert [r["product_id"] for r in found["results"]] == ["P6"]
    assert _values(found["facets"]["category"]) == [
        ("Sofas", 2), ("Chairs", 1), ("Tables", 1),
    ]  # P1 and P2 are gone, the pinned chair is counted
    assert dict(_values(found["facets"]["brand"])) == {"Acme": 1, "Zed": 2}
    # The preview's two sides each count their own results.
    preview = api.post("/v1/merchandising/preview", headers=key, json={"query": "sofa", "facets": ["category"]}).json()
    assert dict(_values(preview["with_merchandising"]["facets"]["category"])) == {
        "Chairs": 1, "Sofas": 2, "Tables": 1,
    }
    assert dict(_values(preview["without_merchandising"]["facets"]["category"])) == {
        "Sofas": 4, "Tables": 1,
    }


def test_a_rewrite_that_answers_returns_its_own_facets(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    created = api.post("/v1/merchandising/rewrites", headers=key, json={"query": "couch", "rewrite": "chair"})
    assert created.status_code == 201, created.text
    found = _search(api, key, "couch", facets=["category"])
    assert found["rewritten_query"] == "chair" and found["total_matches"] == 1
    assert _values(found["facets"]["category"]) == [("Chairs", 1)]
    nothing = _search(api, key, "zeppelin", facets=["category"])
    assert nothing["total_matches"] == 0 and nothing["facets"]["category"]["values"] == []


# The attribute type cache --------------------------------------------------------------------------------------------

def test_the_type_cache_is_dropped_by_a_load_that_adds_a_key(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    assert _search(api, key, facets=["warranty"])["facets"]["warranty"]["values"] == []
    assert catalog._attribute_types  # read once and kept
    _load(api, key, _p("P7", "sofa bed", warranty=2, material="oak"))
    found = _search(api, key, facets=["warranty", "material"])
    assert found["facets"]["warranty"] == {"type": "range", "values": [], "min": 2.0, "max": 2.0, "count": 1}
    assert _values(found["facets"]["material"]) == [("oak", 1)]


def test_the_types_are_read_once_per_index_until_a_load(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _catalogue(api)
    reads: list[str] = []
    real = catalog.engine.attribute_mapping
    monkeypatch.setattr(catalog.engine, "attribute_mapping", lambda i: reads.append(i) or real(i))
    for _ in range(3):
        _search(api, key, facets=["category"])
    assert len(reads) == 1
    _search(api, key)  # no facets: the searchable attributes come from the same cached read
    _load(api, key, _p("P8", "sofa", extra=1))
    _search(api, key, facets=["category"])
    assert len(reads) == 2


# Pure functions ---------------------------------------------------------------------------------------------------

def _hit(pid: str, brand: str = "", **attributes) -> ProductHit:  # type: ignore[no-untyped-def]
    return ProductHit(product_id=pid, title=pid, brand=brand, color="", snippet="", score=1.0, attributes=attributes)


def test_attribute_types_reads_the_mapping(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    index = next(iter(cluster.indexes))
    assert catalog._engine().attribute_types(index) == {
        "category": "keyword", "in_stock": "boolean", "price": "double", "tags": "keyword",
    }
    assert key  # the account owns the index above


def test_facet_kinds_and_aggregation_bodies() -> None:
    kinds = facet_kinds(["brand", "category", "in_stock", "price", "gone"], {
        "category": "keyword", "in_stock": "boolean", "price": "double",
    })
    assert kinds == {"brand": "brand", "category": "keyword", "in_stock": "boolean", "price": "double", "gone": None}
    order = [{"_count": "desc"}, {"_key": "asc"}]
    assert facet_aggregations(kinds, 5) == {
        "facet_brand": {"terms": {"field": "brand.raw", "size": 6, "order": order}},
        "facet_category": {"terms": {"field": "attributes.category", "size": 5, "order": order}},
        "facet_in_stock": {"terms": {"field": "attributes.in_stock", "size": 5, "order": order}},
        "facet_price": {"stats": {"field": "attributes.price"}},
    }
    assert facet_aggregations({}, 5) == {}
    # Filters on two faceted keys: each aggregation applies the other's clause; brand and gone are not disjunctive.
    filters = {"category": ["Sofas", "Tables"], "price": {"gte": 1}, "brand": "Acme", "gone": "x"}
    wrapped = facet_aggregations(kinds, 5, filters)
    category = {"bool": {"should": [
        term for v in ("Sofas", "Tables") for term in (
            {"term": {"attributes.category": {"value": v, "case_insensitive": True}}},
            {"term": {"attributes.category.lower": v}},
        )
    ], "minimum_should_match": 1}}
    price = {"range": {"attributes.price": {"gte": 1}}}
    assert wrapped["facet_category"] == {
        "filter": {"bool": {"filter": [price]}}, "aggs": {"facet": facet_aggregations(kinds, 5)["facet_category"]},
    }
    assert wrapped["facet_price"]["filter"] == {"bool": {"filter": [category]}}
    assert wrapped["facet_brand"]["filter"] == {"bool": {"filter": [category, price]}}
    assert wrapped["facet_in_stock"]["filter"] == {"bool": {"filter": [category, price]}}
    assert disjunctive_keys(kinds, filters) == ("category", "price")
    assert disjunctive_keys(kinds, None) == ()


def test_folded_text_is_counted_on_the_lowercase_copy_and_labelled_with_its_commonest_spelling() -> None:
    kinds = facet_kinds(["brand", "tags", "price"], {"tags": "keyword", "price": "double"}, folded=True)
    assert kinds == {"brand": "folded", "tags": "folded", "price": "double"}
    assert disjunctive_keys(kinds, {"brand": "Acme", "tags": "x"}) == ("tags",)  # brand still counts the brand field
    order = [{"_count": "desc"}, {"_key": "asc"}]
    aggs = facet_aggregations(kinds, 5)
    assert aggs["facet_brand"] == {
        "terms": {"field": "brand.lower", "size": 6, "order": order},
        "aggs": {"spellings": {"terms": {"field": "brand.raw", "size": 20, "order": order}}},
    }
    assert aggs["facet_tags"]["terms"] == {"field": "attributes.tags.lower", "size": 5, "order": order}

    def bucket(key: str, count: int, *spellings: str) -> dict:
        return {"key": key, "doc_count": count, "spellings": {"buckets": [{"key": s, "doc_count": 1} for s in spellings]}}

    parsed = facets_from_aggregations({
        "facet_brand": {"buckets": [bucket("", 9, ""), bucket("ikea", 3, "IKEA", "Ikea")]},
        # A list's other values come mixed in, and may be commoner; without any spelling the lowercase value is shown.
        "facet_tags": {"buckets": [bucket("oak", 4, "New", "Oak", "OAK"), bucket("new", 4, "New"), bucket("pine", 1, "New")]},
    }, kinds, 5)
    assert parsed["brand"].values == (FacetValue("IKEA", 3),)
    assert parsed["tags"].values == (FacetValue("Oak", 4), FacetValue("New", 4), FacetValue("pine", 1))


def test_lowercase_matches_the_engine_letter_by_letter() -> None:
    assert [fold(v) for v in ("IKEA", "STÜHLE", "\u0130stanbul", "ΟΔΟΣ")] == ["ikea", "stühle", "istanbul", "οδοσ"]


def _spelled(api: TestClient) -> dict:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _load(
        api, key,
        _p("P1", "sofa one", "Acme", category="STÜHLE", tags=["Oak", "oak", "New"]),
        _p("P2", "sofa two", "ACME", category="Stühle", tags=["OAK"]),
        _p("P3", "sofa three", "ACME", category="Stühle", tags=["OAK", "New"]),
        _p("P4", "sofa four", "Zed", category="Tables"),
    )
    return key


@pytest.mark.parametrize("ranking", ["keyword", "rules", "hybrid"])
def test_a_count_is_what_choosing_the_value_finds_however_it_is_spelled(cluster, api, request, ranking) -> None:  # noqa: F811
    if ranking == "hybrid":
        request.getfixturevalue("model")
    key = _spelled(api)
    if ranking == "rules":
        _hide(api, key, "NONE")
    found = _search(api, key, facets=["brand", "category", "tags"])
    assert _values(found["facets"]["brand"]) == [("ACME", 3), ("Zed", 1)]
    assert _values(found["facets"]["category"]) == [("Stühle", 3), ("Tables", 1)]
    assert _values(found["facets"]["tags"]) == [("OAK", 3), ("New", 2)]  # P1 has two spellings and counts once
    for field in ("category", "tags"):
        for value, count in _values(found["facets"][field]):
            for spelling in (value, value.upper(), value.lower()):
                assert _search(api, key, filters={field: spelling})["total_matches"] == count


def test_an_index_without_the_lowercase_copy_counts_as_stored_until_a_rebuild(cluster, api) -> None:  # noqa: F811
    key = _spelled(api)
    (index,) = cluster.indexes
    cluster.mappings[index]["_meta"] = {"mapping_version": "v2", "text_version": 2}
    catalog._attribute_types.clear()  # as after the cache ages
    assert _values(_search(api, key, facets=["brand"])["facets"]["brand"]) == [("ACME", 2), ("Acme", 1), ("Zed", 1)]
    assert api.get("/v1/account", headers=key).json()["reindex_needed"] is True
    _job(api, key, api.post("/v1/catalog/reindex", headers=key))
    assert api.get("/v1/account", headers=key).json()["reindex_needed"] is False
    assert _values(_search(api, key, facets=["brand"])["facets"]["brand"]) == [("ACME", 3), ("Zed", 1)]


def test_parsing_an_aggregation_response() -> None:
    kinds = {"brand": "brand", "category": "keyword", "in_stock": "boolean", "price": "double", "gone": None, "bare": "double"}
    parsed = facets_from_aggregations({
        "facet_brand": {"buckets": [{"key": "", "doc_count": 9}, {"key": "Zed", "doc_count": 2}, {"key": "Acme", "doc_count": 2}]},
        "facet_category": {"buckets": [{"key": "b", "doc_count": 1}, {"key": "a", "doc_count": 1}, {"key": "c", "doc_count": 4}]},
        "facet_in_stock": {"buckets": [
            {"key": 0, "key_as_string": "false", "doc_count": 1}, {"key": 1, "key_as_string": "true", "doc_count": 3},
        ]},
        "facet_price": {"count": 2, "min": 1.0, "max": 4.0, "avg": 2.5, "sum": 5.0},
        "facet_bare": {"count": 0, "min": None, "max": None, "avg": None, "sum": 0.0},
    }, kinds, 2)
    assert list(parsed) == list(kinds)
    assert parsed["brand"].values == (FacetValue("Acme", 2), FacetValue("Zed", 2))
    assert parsed["category"].values == (FacetValue("c", 4), FacetValue("a", 1))  # capped at 2, ties by value
    assert parsed["in_stock"].values == (FacetValue(True, 3), FacetValue(False, 1))
    assert parsed["price"] == Facet(type="range", min=1.0, max=4.0, count=2)
    assert parsed["bare"] == Facet(type="range")
    assert parsed["gone"] == Facet()
    assert facets_from_aggregations({}, {"category": "keyword"}, 5) == {"category": Facet()}
    # A facet wrapped in a filter aggregation (disjunctive facets) is read from inside it.
    wrapped = {"facet_category": {"doc_count": 5, "facet": {"buckets": [{"key": "a", "doc_count": 5}]}},
               "facet_price": {"doc_count": 2, "facet": {"count": 2, "min": 3.0, "max": 7.0}}}
    assert facets_from_aggregations(wrapped, {"category": "keyword", "price": "double"}, 5) == {
        "category": Facet(values=(FacetValue("a", 5),)), "price": Facet(type="range", min=3.0, max=7.0, count=2),
    }


def test_counting_over_hits() -> None:
    hits = [
        _hit("1", "Acme", category="Sofas", in_stock=True, price=10, tags=["a", "b"]),
        _hit("2", "Acme", category="sofas", in_stock=False, price=2.5, tags=["a"]),
        _hit("3", "", category="Sofas", in_stock=True, price="cheap", tags="a"),  # wrong types are ignored
        _hit("4", "Zed", in_stock="yes", price=True),
    ]
    kinds = {"brand": "brand", "category": "keyword", "in_stock": "boolean", "price": "double", "tags": "keyword", "x": None}
    result = facets_from_hits(hits, kinds, 10)
    assert result["brand"].values == (FacetValue("Acme", 2), FacetValue("Zed", 1))
    assert result["category"].values == (FacetValue("Sofas", 3),)
    assert result["in_stock"].values == (FacetValue(True, 2), FacetValue(False, 1))
    assert result["price"] == Facet(type="range", min=2.5, max=10.0, count=2)  # a bool is not a number
    assert result["tags"].values == (FacetValue("a", 3), FacetValue("b", 1))
    assert result["x"] == Facet()
    assert facets_from_hits(hits, {"category": "keyword"}, 1)["category"].values == (FacetValue("Sofas", 3),)
    assert facets_from_hits([], {"price": "double", "category": "keyword"}, 5) == {
        "price": Facet(type="range"), "category": Facet(),
    }
    assert facets_from_hits(hits, {}, 5) == {}


def test_a_key_added_by_another_process_is_found(cluster, api) -> None:  # noqa: F811
    key = _catalogue_for_new_key(api)
    catalog._attribute_types.clear()
    assert _facet_search(api, key, ["category"])["facets"]["category"]["values"] != []
    catalog._attribute_types[next(iter(catalog._attribute_types))] = {}  # as if cached before another worker's load
    assert _facet_search(api, key, ["category"])["facets"]["category"]["values"] != []


def _catalogue_for_new_key(api) -> dict:  # type: ignore[no-untyped-def]
    account = _sign_up(api, "Worker")
    headers = {"X-API-Key": account["api_key"]}
    api.put("/v1/catalog/products", headers=headers, json={"products": [
        {**_product("W1", "grey sofa"), "attributes": {"category": "Sofas"}}]})
    return headers


def _facet_search(api, headers, facets):  # type: ignore[no-untyped-def]
    return api.post("/v1/catalog/search", headers=headers, json={"query": "sofa", "facets": facets}).json()
