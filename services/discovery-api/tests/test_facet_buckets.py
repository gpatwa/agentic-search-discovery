"""Bucket counts for numeric facets (``facet_buckets``): request validation, the OpenSearch aggregations for plain
keyword search, Python counting for hybrid results, the 50-bucket cap and the unchanged response without buckets.
Routes run against the fake cluster from test_catalog_api, which answers ``range`` and ``histogram`` aggregations."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from tests.test_catalog_api import _sign_up, cluster, model  # noqa: F401 - fixtures
from tests.test_facets import _hit, _load, _p, _search

from app.engine.errors import BucketLimitExceeded
from app.engine.opensearch import OpenSearchEngine
from app.engine.types import BucketSpec, Facet, FacetBucket, interval_bucket_count
from app.opensearch.client import OpenSearchClient
from app.opensearch.products import (
    bucket_aggregations,
    facet_aggregations,
    numeric_bucket_specs,
    with_buckets_from_aggregations,
    with_buckets_from_hits,
)
from app.routes import catalog, merchandising
from app.routes.products import ProductSearchRequest


@pytest.fixture
def api() -> TestClient:
    app = FastAPI()
    app.include_router(catalog.router)
    app.include_router(merchandising.router)
    return TestClient(app)


def _shop(api: TestClient) -> dict:
    """Prices 10, 99, 100, 499, 1299.5 and 2000 on sofas; one sofa has no price; one has a text-only attribute."""
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _load(
        api, key,
        _p("P1", "sofa a", "Acme", category="Sofas", price=10),
        _p("P2", "sofa b", "Acme", category="Sofas", price=99),
        _p("P3", "sofa c", "Zed", category="Sofas", price=100),
        _p("P4", "sofa d", "Zed", category="Sofas", price=499),
        _p("P5", "sofa e", "Zed", category="Sofas", price=1299.5),
        _p("P6", "sofa f", "Zed", category="Tables", price=2000),
        _p("P7", "sofa g", "Zed", category="Tables"),
    )
    return key


def _spans(facet: dict) -> list[tuple]:
    return [(b["from"], b["to"], b["count"]) for b in facet["buckets"]]


def _request(**extra):  # type: ignore[no-untyped-def]
    return ProductSearchRequest.model_validate({"query": "sofa", "facets": ["price"], **extra})


# Request validation -----------------------------------------------------------------------------------------------

def test_valid_bucket_requests() -> None:
    assert _request().facet_buckets == {}
    edges = _request(facet_buckets={"price": {"edges": [0, 100.5, 1000]}}).facet_buckets["price"]
    assert edges.spec() == BucketSpec(edges=(0.0, 100.5, 1000.0))
    assert _request(facet_buckets={"price": {"interval": 0.5}}).facet_buckets["price"].spec() == BucketSpec(interval=0.5)
    assert _request(facet_buckets={"price": {"edges": list(range(20))}})  # twenty edges is the most
    keys = [f"k{i}" for i in range(5)]
    assert len(_request(facets=keys, facet_buckets={k: {"interval": 1} for k in keys}).facet_buckets) == 5


@pytest.mark.parametrize("extra", [
    {"facet_buckets": {"price": {}}},
    {"facet_buckets": {"price": {"edges": [1], "interval": 5}}},
    {"facet_buckets": {"price": {"edges": []}}},
    {"facet_buckets": {"price": {"edges": list(range(21))}}},
    {"facet_buckets": {"price": {"edges": [0, 100, 100]}}},
    {"facet_buckets": {"price": {"edges": [100, 0]}}},
    {"facet_buckets": {"price": {"edges": [0, float("inf")]}}},
    {"facet_buckets": {"price": {"interval": 0}}},
    {"facet_buckets": {"price": {"interval": -5}}},
    {"facet_buckets": {"price": {"interval": float("nan")}}},
    {"facet_buckets": {"price": {"interval": "5"}}},
    {"facet_buckets": {"price": {"width": 5}}},
    {"facet_buckets": {"weight": {"interval": 5}}},  # not in facets
    {"facets": [f"k{i}" for i in range(6)], "facet_buckets": {f"k{i}": {"interval": 1} for i in range(6)}},
    {"facet_buckets": ["price"]},
])
def test_bucket_request_rejections(extra) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValidationError):
        _request(**extra)


def test_a_bucket_key_missing_from_facets_is_a_422_over_http(cluster, api) -> None:  # noqa: F811
    key = _shop(api)
    response = api.post("/v1/catalog/search", headers=key, json={
        "query": "sofa", "facets": ["category"], "facet_buckets": {"price": {"edges": [0]}},
    })
    assert response.status_code == 422 and "must also be in facets" in response.text


# Plain keyword search: aggregations -------------------------------------------------------------------------------

def test_edges_give_ranges_with_an_open_ended_last_bucket_and_empty_buckets(cluster, api) -> None:  # noqa: F811
    key = _shop(api)
    found = _search(api, key, facets=["price"], facet_buckets={"price": {"edges": [0, 100, 500, 1000, 5000, 9000]}})
    price = found["facets"]["price"]
    assert (price["min"], price["max"], price["count"]) == (10.0, 2000.0, 6)  # as without buckets
    assert _spans(price) == [
        (0, 100, 2), (100, 500, 2), (500, 1000, 0), (1000, 5000, 2), (5000, 9000, 0), (9000, None, 0),
    ]


def test_edges_above_every_value_and_values_below_the_first_edge(cluster, api) -> None:  # noqa: F811
    key = _shop(api)
    price = _search(api, key, facets=["price"], facet_buckets={"price": {"edges": [50]}})["facets"]["price"]
    assert _spans(price) == [(50, None, 5)]  # 10 is below the first edge, in no bucket
    assert price["count"] == 6


def test_interval_gives_fixed_buckets_with_empty_ones_between(cluster, api) -> None:  # noqa: F811
    key = _shop(api)
    price = _search(api, key, facets=["price"], facet_buckets={"price": {"interval": 500}})["facets"]["price"]
    assert _spans(price) == [(0, 500, 4), (500, 1000, 0), (1000, 1500, 1), (1500, 2000, 0), (2000, 2500, 1)]
    assert sum(b["count"] for b in price["buckets"]) == price["count"] == 6


def test_the_request_sends_a_range_or_histogram_beside_the_stats(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _shop(api)
    bodies: list[dict] = []
    real = cluster.__call__

    def spy(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/_search"):
            bodies.append(json.loads(request.content))
        return real(request)

    monkeypatch.setattr(catalog, "engine", OpenSearchEngine(OpenSearchClient(
        "http://fake:9200", transport=httpx.MockTransport(spy))))
    _search(api, key, facets=["price"], facet_buckets={"price": {"edges": [0, 100]}})
    assert bodies[-1]["aggs"] == {
        "facet_price": {"stats": {"field": "attributes.price"}},
        "facet_price__buckets": {"filter": {"match_all": {}}, "aggs": {"facet_buckets": {"range": {
            "field": "attributes.price", "ranges": [{"from": 0, "to": 100}, {"from": 100}],
        }}}},
    }
    bodies.clear()
    _search(api, key, facets=["price"], facet_buckets={"price": {"interval": 500}})
    _, bounds, results = bodies  # the product-type vote comes first
    assert bounds["size"] == 0 and set(bounds["aggs"]) == {"facet_price"}  # the bounds pass: stats only
    assert results["aggs"]["facet_price__buckets"]["aggs"]["facet_buckets"] == {"histogram": {
        "field": "attributes.price", "interval": 500, "min_doc_count": 0,
        "extended_bounds": {"min": 10.0, "max": 2000.0},
    }}


def test_an_interval_that_would_exceed_fifty_buckets_is_a_422_with_a_message(cluster, api) -> None:  # noqa: F811
    key = _shop(api)
    over = api.post("/v1/catalog/search", headers=key, json={
        "query": "sofa", "facets": ["price"], "facet_buckets": {"price": {"interval": 10}},  # 10..2000: 200 buckets
    })
    assert over.status_code == 422
    assert "'price'" in over.json()["detail"] and "200 buckets" in over.json()["detail"] and "at most 50" in over.json()["detail"]
    refused = api.post("/v1/catalog/search", headers=key, json={
        "query": "sofa", "facets": ["price"], "facet_buckets": {"price": {"interval": 40}},  # 0..2000: 51 buckets
    })
    assert refused.status_code == 422
    exactly = _search(api, key, facets=["price"], facet_buckets={"price": {"interval": 40.8}})  # 0..2000: 50 buckets
    assert len(exactly["facets"]["price"]["buckets"]) == 50


def test_fractional_intervals_read_as_typed(cluster, api) -> None:  # noqa: F811
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _load(api, key, _p("P1", "sofa a", price=0.1), _p("P2", "sofa b", price=0.45))
    price = _search(api, key, facets=["price"], facet_buckets={"price": {"interval": 0.1}})["facets"]["price"]
    assert _spans(price) == [(0.1, 0.2, 1), (0.2, 0.3, 0), (0.3, 0.4, 0), (0.4, 0.5, 1)]


def test_buckets_only_for_numeric_keys_others_are_answered_as_without(cluster, api) -> None:  # noqa: F811
    key = _shop(api)
    found = _search(api, key, facets=["category", "brand", "gone"], facet_buckets={
        "category": {"edges": [0]}, "brand": {"interval": 5}, "gone": {"edges": [1, 2]},
    })
    without = _search(api, key, facets=["category", "brand", "gone"])
    assert found["facets"] == without["facets"]
    assert all("buckets" not in facet for facet in found["facets"].values())


def test_a_numeric_key_nobody_has_a_value_for_gets_empty_buckets_for_edges_none_for_interval(cluster, api) -> None:  # noqa: F811
    key = _shop(api)
    found = _search(
        api, key, query="g", facets=["price"], facet_buckets={"price": {"edges": [0, 100]}},
    )  # "g" is only in the title of the product without a price, and one word never widens
    assert found["total_matches"] == 1
    assert _spans(found["facets"]["price"]) == [(0, 100, 0), (100, None, 0)]  # the x-axis stays
    interval = _search(
        api, key, query="g", facets=["price"], facet_buckets={"price": {"interval": 50}},
    )["facets"]["price"]
    assert interval["buckets"] == [] and interval["count"] == 0


def test_buckets_ride_in_the_filtered_request_so_they_count_the_filtered_set(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _shop(api)
    bodies: list[dict] = []
    real = cluster.__call__

    def spy(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/_search"):
            bodies.append(json.loads(request.content))
        return real(request)

    monkeypatch.setattr(catalog, "engine", OpenSearchEngine(OpenSearchClient(
        "http://fake:9200", transport=httpx.MockTransport(spy))))
    _search(api, key, facets=["price"], filters={"category": "Tables"}, facet_buckets={"price": {"edges": [0]}})
    body = bodies[-1]
    assert "Tables" in json.dumps(body["query"]) and "facet_price__buckets" in body["aggs"]


# Without buckets: unchanged ---------------------------------------------------------------------------------------

def test_without_facet_buckets_the_response_is_unchanged(cluster, api) -> None:  # noqa: F811
    key = _shop(api)
    plain = api.post("/v1/catalog/search", headers=key, json={"query": "sofa", "facets": ["price", "category"]})
    empty = api.post("/v1/catalog/search", headers=key, json={
        "query": "sofa", "facets": ["price", "category"], "facet_buckets": {},
    })
    assert plain.content == empty.content
    assert "buckets" not in plain.text
    assert plain.json()["facets"]["price"] == {
        "type": "range", "values": [], "min": 10.0, "max": 2000.0, "count": 6,
    }


def test_only_the_keys_asked_for_get_buckets(cluster, api) -> None:  # noqa: F811
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _load(api, key, _p("P1", "sofa a", price=10, width=3), _p("P2", "sofa b", price=20, width=5))
    facets = _search(api, key, facets=["price", "width"], facet_buckets={"price": {"edges": [0]}})["facets"]
    assert "buckets" in facets["price"] and "buckets" not in facets["width"]


# Hybrid search: counted in Python over the fused list --------------------------------------------------------------

def test_hybrid_buckets_count_the_fused_list(cluster, model, api) -> None:  # noqa: F811
    key = _shop(api)
    found = _search(api, key, facets=["price", "category"], facet_buckets={
        "price": {"edges": [0, 100, 500, 1000]},
    })
    assert found["retrieval"] == "hybrid"
    price = found["facets"]["price"]
    assert [(b["from"], b["to"]) for b in price["buckets"]] == [(0, 100), (100, 500), (500, 1000), (1000, None)]
    assert sum(b["count"] for b in price["buckets"]) == price["count"]  # every price is 0 or more
    assert "buckets" not in found["facets"]["category"]
    interval = _search(api, key, facets=["price"], facet_buckets={"price": {"interval": 500}})["facets"]["price"]
    assert interval["buckets"][0]["from"] == 0 and interval["buckets"][-1]["count"] >= 1
    assert sum(b["count"] for b in interval["buckets"]) == interval["count"]


def test_hybrid_refuses_an_interval_over_the_cap_too(cluster, model, api) -> None:  # noqa: F811
    key = _shop(api)
    response = api.post("/v1/catalog/search", headers=key, json={
        "query": "sofa", "facets": ["price"], "facet_buckets": {"price": {"interval": 10}},
    })
    assert response.status_code == 422 and "at most 50" in response.json()["detail"]


# Pure functions ---------------------------------------------------------------------------------------------------

def test_bucket_aggregation_bodies() -> None:
    kinds = {"price": "double", "category": "keyword", "gone": None}
    specs = numeric_bucket_specs(kinds, {
        "price": BucketSpec(edges=(0, 100)), "category": BucketSpec(interval=5), "gone": BucketSpec(edges=(1,)),
    })
    assert list(specs) == ["price"]
    ranges = {"range": {"field": "attributes.price", "ranges": [{"from": 0, "to": 100}, {"from": 100}]}}
    assert bucket_aggregations(specs, {}, kinds, {}) == {
        "facet_price__buckets": {"filter": {"match_all": {}}, "aggs": {"facet_buckets": ranges}},
    }
    assert bucket_aggregations({"price": BucketSpec(edges=(7,))}, {}, kinds, None)[
        "facet_price__buckets"]["aggs"]["facet_buckets"] == {
        "range": {"field": "attributes.price", "ranges": [{"from": 7}]},
    }
    assert bucket_aggregations({"price": BucketSpec(interval=5)}, {"price": None}, kinds, None) == {}


def test_a_bucket_is_filtered_like_its_facet_by_every_disjunctive_filter_but_its_own() -> None:
    kinds = {"price": "double", "category": "keyword"}
    filters = {"price": {"gte": 100}, "category": "Sofas", "colour": "red"}  # colour is not a facet: a query filter
    aggs = bucket_aggregations({"price": BucketSpec(edges=(0,))}, {}, kinds, filters)
    clauses = aggs["facet_price__buckets"]["filter"]["bool"]["filter"]
    assert len(clauses) == 1 and "category" in json.dumps(clauses) and "price" not in json.dumps(clauses)
    stats = facet_aggregations(kinds, 1, filters)["facet_price"]
    assert stats["filter"] == aggs["facet_price__buckets"]["filter"]  # the same set as the key's stats


def test_parsing_bucket_responses_leaves_other_facets_alone() -> None:
    facets = {"price": Facet(type="range", min=1, max=9, count=3), "other": Facet()}

    def wrapped(buckets: list) -> dict:
        return {"facet_price__buckets": {"doc_count": 3, "facet_buckets": {"buckets": buckets}}}

    parsed = with_buckets_from_aggregations(facets, {"price": BucketSpec(edges=(0, 5))}, wrapped([
        {"from": 0.0, "to": 5.0, "doc_count": 2}, {"from": 5.0, "doc_count": 1},
    ]))
    assert parsed["price"].buckets == (FacetBucket(0.0, 5.0, 2), FacetBucket(5.0, None, 1))
    assert parsed["price"].min == 1 and parsed["other"] is facets["other"] and facets["price"].buckets is None
    interval = with_buckets_from_aggregations(
        facets, {"price": BucketSpec(interval=0.1)}, wrapped([{"key": 0.30000000000000004, "doc_count": 1}])
    )
    assert interval["price"].buckets == (FacetBucket(0.3, 0.4, 1),)
    # A result that holds other keys, even one called "facet", is not mistaken for the wrapper: only the name counts.
    odd = {"facet_price__buckets": {"facet": {"buckets": [{"from": 0, "doc_count": 9}]}, "buckets": []}}
    assert with_buckets_from_aggregations(facets, {"price": BucketSpec(edges=(0,))}, odd)["price"].buckets == ()


# Disjunctive: a filter on the key does not narrow its own buckets ----------------------------------------------------

EDGES = {"price": {"edges": [0, 100, 500, 1000]}}
ALL_PRICES = [(0, 100, 2), (100, 500, 2), (500, 1000, 0), (1000, None, 2)]  # 10, 99 | 100, 499 | - | 1299.5, 2000


def test_a_price_filter_does_not_shrink_the_price_histogram(cluster, api) -> None:  # noqa: F811
    key = _shop(api)
    found = _search(api, key, facets=["price"], filters={"price": {"gte": 100}}, facet_buckets=EDGES)
    assert found["total_matches"] == 4  # the results do apply the filter
    assert _spans(found["facets"]["price"]) == ALL_PRICES
    assert found["facets"]["price"]["count"] == 6  # as does the facet's own min, max and count
    interval = _search(api, key, facets=["price"], filters={"price": {"gte": 100}}, facet_buckets={"price": {"interval": 500}})
    assert _spans(interval["facets"]["price"]) == [
        (0, 500, 4), (500, 1000, 0), (1000, 1500, 1), (1500, 2000, 0), (2000, 2500, 1),
    ]


def test_a_category_filter_narrows_the_price_histogram(cluster, api) -> None:  # noqa: F811
    key = _shop(api)
    found = _search(api, key, facets=["price", "category"], filters={"category": "Tables"}, facet_buckets=EDGES)
    assert _spans(found["facets"]["price"]) == [(0, 100, 0), (100, 500, 0), (500, 1000, 0), (1000, None, 1)]
    both = _search(
        api, key, facets=["price", "category"], filters={"category": "Sofas", "price": {"gte": 500}}, facet_buckets=EDGES,
    )
    assert _spans(both["facets"]["price"]) == [(0, 100, 2), (100, 500, 2), (500, 1000, 0), (1000, None, 1)]  # Sofas only


def test_the_interval_bounds_follow_the_same_rule(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _shop(api)
    bodies: list[dict] = []
    real = cluster.__call__

    def spy(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/_search"):
            bodies.append(json.loads(request.content))
        return real(request)

    monkeypatch.setattr(catalog, "engine", OpenSearchEngine(OpenSearchClient(
        "http://fake:9200", transport=httpx.MockTransport(spy))))
    # The bounds pass counts what the key's facet counts: Tables only (price 2000), with the price filter ignored.
    response = api.post("/v1/catalog/search", headers=key, json={
        "query": "sofa", "facets": ["price", "category"], "filters": {"price": {"gte": 1000}, "category": "Tables"},
        "facet_buckets": {"price": {"interval": 100}},
    })
    assert response.status_code == 200, response.text
    assert _spans(response.json()["facets"]["price"]) == [(2000, 2100, 1)]
    stats_pass = bodies[1]  # after the product-type vote
    assert stats_pass["size"] == 0 and "post_filter" in stats_pass  # the price filter is a post filter here
    assert "price" not in json.dumps(stats_pass["aggs"]["facet_price"]["filter"])  # not in this key's own aggregation
    assert "Tables" in json.dumps(stats_pass["aggs"]["facet_price"]["filter"])  # the category filter is


def _hide(api: TestClient, key: dict, *product_ids: str) -> None:
    rule = api.post("/v1/merchandising/rules", headers=key, json={
        "name": "hide", "condition": {"match": "always"}, "hide": list(product_ids),
    })
    assert rule.status_code == 201, rule.text


def test_rules_mode_counts_buckets_over_the_list_retrieved_without_the_key_s_filter(cluster, api) -> None:  # noqa: F811
    key = _shop(api)
    _hide(api, key, "P1")  # price 10; rules rank the results here, in Python
    found = _search(api, key, facets=["price"], filters={"price": {"gte": 100}}, facet_buckets=EDGES)
    assert found["applied_rules"] and found["total_matches"] == 4
    assert _spans(found["facets"]["price"]) == [(0, 100, 1), (100, 500, 2), (500, 1000, 0), (1000, None, 2)]
    assert found["facets"]["price"]["count"] == 5
    narrowed = _search(
        api, key, facets=["price", "category"], filters={"price": {"gte": 100}, "category": "Tables"}, facet_buckets=EDGES,
    )
    assert _spans(narrowed["facets"]["price"]) == [(0, 100, 0), (100, 500, 0), (500, 1000, 0), (1000, None, 1)]


def test_rules_mode_falls_back_to_the_results_when_the_recount_fails(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _shop(api)
    _hide(api, key, "P1")
    real = cluster.__call__
    seen = {"searches": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/_search"):
            seen["searches"] += 1
            if seen["searches"] > 2:  # the vote and the main search worked; the recount does not
                return httpx.Response(500, json={"error": "boom"})
        return real(request)

    monkeypatch.setattr(catalog, "engine", OpenSearchEngine(OpenSearchClient(
        "http://fake:9200", transport=httpx.MockTransport(flaky))))
    found = _search(api, key, facets=["price"], filters={"price": {"gte": 100}}, facet_buckets=EDGES)
    assert _spans(found["facets"]["price"]) == [(0, 100, 0), (100, 500, 2), (500, 1000, 0), (1000, None, 2)]


def test_hybrid_buckets_follow_the_same_rule(cluster, model, api) -> None:  # noqa: F811
    key = _shop(api)
    unfiltered = _search(api, key, facets=["price"], facet_buckets=EDGES)
    assert unfiltered["retrieval"] == "hybrid"
    price_filtered = _search(api, key, facets=["price"], filters={"price": {"gte": 100}}, facet_buckets=EDGES)
    assert price_filtered["total_matches"] < unfiltered["total_matches"]
    assert price_filtered["facets"]["price"]["buckets"] == unfiltered["facets"]["price"]["buckets"]
    category = _search(
        api, key, facets=["price", "category"], filters={"category": "Tables"}, facet_buckets=EDGES,
    )
    assert sum(b["count"] for b in category["facets"]["price"]["buckets"]) < sum(
        b["count"] for b in unfiltered["facets"]["price"]["buckets"]
    )


def test_counting_buckets_over_hits() -> None:
    hits = [_hit("a", price=10), _hit("b", price=100), _hit("c", price=250.5), _hit("d", price=True), _hit("e", price="9"),
            _hit("f"), _hit("g", price=-5)]
    facets = {"price": Facet(type="range", min=-5, max=250.5, count=4)}
    edges = with_buckets_from_hits(facets, hits, {"price": BucketSpec(edges=(0, 100, 200))})["price"].buckets
    assert edges == (FacetBucket(0, 100, 1), FacetBucket(100, 200, 1), FacetBucket(200, None, 1))  # -5 is below 0
    interval = with_buckets_from_hits(facets, hits, {"price": BucketSpec(interval=100)})["price"].buckets
    assert interval == (
        FacetBucket(-100, 0, 1), FacetBucket(0, 100, 1), FacetBucket(100, 200, 1), FacetBucket(200, 300, 1),
    )
    assert with_buckets_from_hits(facets, [], {"price": BucketSpec(interval=100)})["price"].buckets == ()
    assert with_buckets_from_hits(facets, [], {"price": BucketSpec(edges=(1,))})["price"].buckets == (FacetBucket(1, None, 0),)
    with pytest.raises(BucketLimitExceeded, match="at most 50"):
        with_buckets_from_hits(facets, hits, {"price": BucketSpec(interval=1)})


def test_interval_bucket_count() -> None:
    assert interval_bucket_count(10, 10, 50) == 1
    assert interval_bucket_count(0, 49.9, 50) == 1 and interval_bucket_count(0, 50, 50) == 2
    assert interval_bucket_count(-1, 1, 50) == 2  # [-50, 0) and [0, 50)
