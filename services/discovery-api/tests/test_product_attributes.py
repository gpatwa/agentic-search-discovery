"""Customer-defined product attributes: validation, mapping, filters on search, boosts, rebuilds and legacy indexes.
Routes run against the fake cluster from test_catalog_api (which models filters, per-document type rejection and
``PUT /{index}/_mapping``)."""

from __future__ import annotations

import math
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from tests.test_catalog_api import FakeEmbedder, _job, _sign_up, cluster, model  # noqa: F401 - fixtures

from app.ingest import ProductRecord
from app.merchandising import Rule, RuleBody, apply_rules
from app.opensearch.products import (
    ATTRIBUTE_DYNAMIC_TEMPLATES,
    ProductHit,
    attribute_filters,
    product_mapping,
    vector_query,
)
from app.routes import catalog, merchandising
from app.routes.products import ProductResult, ProductSearchRequest

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
BASE = {"product_id": "P1", "locale": "us", "title": "grey sofa"}


@pytest.fixture
def api() -> TestClient:
    app = FastAPI()
    app.include_router(catalog.router)
    app.include_router(merchandising.router)
    return TestClient(app)


# Attribute validation ---------------------------------------------------------------------------------------------

def test_attribute_types_are_kept_as_given() -> None:
    record = ProductRecord(**BASE, attributes={
        "in_stock": True, "stock": 3, "price": 19.99, "category": "  Sofas ", "tags": ["a", " b "], "zero": 0,
    })
    assert record.attributes == {
        "in_stock": True, "stock": 3, "price": 19.99, "category": "Sofas", "tags": ["a", "b"], "zero": 0,
    }
    assert {k: type(v) for k, v in record.attributes.items()} == {
        "in_stock": bool, "stock": int, "price": float, "category": str, "tags": list, "zero": int,
    }
    parsed = ProductRecord.model_validate_json(
        '{"product_id":"a","locale":"us","title":"t","attributes":{"ok":true,"n":1,"x":2.5}}'
    )
    assert [type(v) for v in parsed.attributes.values()] == [bool, int, float]
    assert ProductRecord(**BASE).attributes == {}


@pytest.mark.parametrize("attributes, message", [
    ({"Category": "x"}, "must match"),
    ({"1st": "x"}, "must match"),
    ({"has-dash": "x"}, "must match"),
    ({"a" * 41: "x"}, "must match"),
    ({"a": ""}, "1 to 255"),
    ({"a": "   "}, "1 to 255"),
    ({"a": "x" * 256}, "1 to 255"),
    ({"a": []}, "1 to 20"),
    ({"a": ["x"] * 21}, "1 to 20"),
    ({"a": ["x", ""]}, "1 to 255"),
    ({"a": [1, 2]}, "string"),
    ({"a": [["x"]]}, "string"),
    ({"a": {"nested": "x"}}, "list"),
    ({"a": None}, "list"),
    ({"a": math.nan}, "finite"),
    ({"a": math.inf}, "finite"),
    ({f"k{i}": "x" for i in range(51)}, "at most 50"),
])
def test_attribute_validation(attributes, message) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValidationError, match=message):
        ProductRecord(**BASE, attributes=attributes)


def test_fifty_attributes_and_the_longest_key_are_fine() -> None:
    assert len(ProductRecord(**BASE, attributes={f"k{i}": "x" for i in range(50)}).attributes) == 50
    assert ProductRecord(**BASE, attributes={"a" * 40: "x"}).attributes


# Filter validation ------------------------------------------------------------------------------------------------

def _request(**filters):  # type: ignore[no-untyped-def]
    return ProductSearchRequest.model_validate({"query": "sofa", "filters": filters})


def test_each_filter_shape_is_accepted_and_typed() -> None:
    request = _request(category="Sofas", in_stock=True, size=["s", "m"], price={"gte": 10, "lt": 99.5})
    assert request.filter_map() == {
        "category": "Sofas", "in_stock": True, "size": ["s", "m"], "price": {"gte": 10.0, "lt": 99.5},
    }
    assert isinstance(request.filters["in_stock"], bool)
    assert ProductSearchRequest.model_validate({"query": "x"}).filters == {}


@pytest.mark.parametrize("filters", [
    {"Bad-Key": "x"},
    {"a": []},
    {"a": [""]},
    {"a": ["x"] * 51},
    {"a": ""},
    {"a": {}},
    {"a": {"gte": None}},
    {"a": {"gte": 1, "eq": 2}},
    {"a": {"gte": "1"}},
    {"a": {"gte": True}},
    {"a": {"gte": math.nan}},
    {"a": {"nested": {"x": 1}}},
    {"a": 5},
    {"a": None},
    {"a": [1]},
    {"a": [["x"]]},
    {f"k{i}": "x" for i in range(11)},
])
def test_filter_rejections(filters) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValidationError):
        ProductSearchRequest.model_validate({"query": "sofa", "filters": filters})


def test_a_bad_filter_is_a_422_over_http(cluster, api) -> None:  # noqa: F811
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    response = api.post("/v1/catalog/search", headers=key, json={"query": "sofa", "filters": {"a": {}}})
    assert response.status_code == 422


def test_filter_clauses() -> None:
    clauses = attribute_filters({
        "category": "Sofas", "in_stock": False, "size": ["S", "M"], "price": {"gte": 1.0, "lt": 5.0},
    })
    assert clauses == [
        {"bool": {"should": [
            {"term": {"attributes.category": {"value": "Sofas", "case_insensitive": True}}},
            {"term": {"attributes.category.lower": "Sofas"}},
        ], "minimum_should_match": 1}},
        {"term": {"attributes.in_stock": False}},
        {"bool": {"should": [
            {"term": {"attributes.size": {"value": "S", "case_insensitive": True}}},
            {"term": {"attributes.size.lower": "S"}},
            {"term": {"attributes.size": {"value": "M", "case_insensitive": True}}},
            {"term": {"attributes.size.lower": "M"}},
        ], "minimum_should_match": 1}},
        {"range": {"attributes.price": {"gte": 1.0, "lt": 5.0}}},
    ]
    assert attribute_filters(None) == []


def test_vector_queries_combine_locale_and_filters() -> None:
    filters = {"category": "sofas"}
    (term,) = attribute_filters(filters)
    both = [{"term": {"locale": "us"}}, term]
    assert vector_query((1.0,), 5, locale="us", filters=filters)["knn"]["embedding"]["filter"] == {"bool": {"filter": both}}
    assert vector_query((1.0,), 5, filters=filters)["knn"]["embedding"]["filter"] == term
    exact = vector_query((1.0,), 5, profile="exact", locale="us", filters=filters)
    assert exact["script_score"]["query"] == {"bool": {"filter": both}}
    assert vector_query((1.0,), 5, profile="exact")["script_score"]["query"] == {"match_all": {}}


# Mapping ----------------------------------------------------------------------------------------------------------

LOWER = {"type": "keyword", "ignore_above": 255, "normalizer": "lowercase"}


def test_mapping_holds_attributes_and_the_dynamic_templates() -> None:
    mappings = product_mapping()["mappings"]
    assert mappings["dynamic"] == "strict"
    assert mappings["properties"]["attributes"] == {"type": "object", "dynamic": True}
    templates = {name: spec for template in mappings["dynamic_templates"] for name, spec in template.items()}
    assert mappings["dynamic_templates"] == ATTRIBUTE_DYNAMIC_TEMPLATES
    assert all(spec["path_match"] == "attributes.*" for spec in templates.values())
    by_type = {spec["match_mapping_type"]: spec["mapping"] for spec in templates.values()}
    assert by_type == {
        "string": {
            "type": "keyword", "ignore_above": 255,
            "fields": {"text": {"type": "text", "analyzer": "product_text"}, "lower": LOWER},
        },
        "long": {"type": "double"},
        "double": {"type": "double"},
        "boolean": {"type": "boolean"},
    }
    assert mappings["properties"]["brand"]["fields"]["lower"] == LOWER
    # The built-in normalizer: one defined here could not be added to an open index.
    assert "normalizer" not in str(product_mapping()["settings"])


# Loading and searching --------------------------------------------------------------------------------------------

def _p(pid: str, title: str, locale: str = "us", **attributes):  # type: ignore[no-untyped-def]
    return {"product_id": pid, "locale": locale, "title": title, "attributes": attributes}


def _load(api: TestClient, key: dict, *products: dict) -> dict:
    response = api.put("/v1/catalog/products", headers=key, json={"products": list(products)})
    assert response.status_code == 200, response.text
    return response.json()


def _search(api: TestClient, key: dict, query: str = "sofa", **extra) -> dict:  # type: ignore[no-untyped-def]
    response = api.post("/v1/catalog/search", headers=key, json={"query": query, **extra})
    assert response.status_code == 200, response.text
    return response.json()


def _ids(found: dict) -> list[str]:
    return [r["product_id"] for r in found["results"]]


def _catalogue(api: TestClient) -> dict:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _load(
        api, key,
        _p("P1", "grey sofa", category="Sofas", price=499.0, in_stock=True, sizes=["L", "XL"], stock=3),
        _p("P2", "blue sofa", category="Sofas", price=899.5, in_stock=False, sizes=["M"], stock=0),
        _p("P3", "sofa cushion", category="Accessories", price=19, in_stock=True, sizes=["S"], stock=40),
        _p("P4", "office chair", category="Chairs", price=150.0, in_stock=True),
        _p("P5", "plain sofa", locale="de", category="sofas", price=300.0, in_stock=True),
        {"product_id": "P6", "locale": "us", "title": "sofa without attributes"},
    )
    return key


def test_attributes_round_trip_and_are_mapped(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    found = _search(api, key, "grey")
    assert found["results"][0]["attributes"] == {
        "category": "Sofas", "price": 499.0, "in_stock": True, "sizes": ["L", "XL"], "stock": 3,
    }
    assert _search(api, key, "without")["results"][0]["attributes"] == {}
    (index,) = cluster.indexes
    assert "attributes" in cluster.mappings[index]["properties"]
    assert cluster.mappings[index]["dynamic_templates"] == ATTRIBUTE_DYNAMIC_TEMPLATES
    assert "attributes" not in cluster.indexes[index]["P6"]  # nothing indexed for a product with none


@pytest.mark.parametrize("filters, expected", [
    ({"category": "sofas"}, ["P1", "P2", "P5"]),  # case-insensitive, and no locale given
    ({"category": "SOFAS"}, ["P1", "P2", "P5"]),
    ({"category": ["accessories", "Chairs"]}, ["P3"]),
    ({"in_stock": True}, ["P1", "P3", "P5"]),
    ({"in_stock": False}, ["P2"]),
    ({"price": {"gte": 300, "lt": 899.5}}, ["P1", "P5"]),
    ({"price": {"gt": 300}}, ["P1", "P2"]),
    ({"price": {"lte": 19}}, ["P3"]),
    ({"sizes": "xl"}, ["P1"]),  # a list attribute matches when any entry does
    ({"sizes": ["m", "s"]}, ["P2", "P3"]),
    ({"category": "sofas", "in_stock": True, "price": {"lt": 400}}, ["P5"]),  # all filters must hold
    ({"nonexistent": "x"}, []),
    ({"category": ["nothing"]}, []),
])
def test_filter_shapes_lexical(cluster, api, filters, expected) -> None:  # noqa: F811
    key = _catalogue(api)
    found = _search(api, key, "sofa", filters=filters)
    assert sorted(_ids(found)) == expected and found["total_matches"] == len(expected)
    assert found["retrieval"] == "lexical"


@pytest.mark.parametrize("filters, expected", [
    ({"category": "sofas"}, {"P1", "P2", "P5"}),
    ({"in_stock": True, "price": {"lte": 500}}, {"P1", "P3", "P5"}),
    ({"sizes": ["l"]}, {"P1"}),
])
def test_filter_shapes_hybrid(cluster, model, api, filters, expected) -> None:  # noqa: F811
    key = _catalogue(api)
    found = _search(api, key, "couch", filters=filters)
    assert found["retrieval"] == "hybrid" and set(_ids(found)) == expected  # the vector side honours them too
    assert set(_ids(_search(api, key, "sofa", filters=filters))) == expected


@pytest.mark.parametrize("profile", ["compact", "exact"])
def test_filters_apply_to_every_vector_profile(cluster, model, api, profile) -> None:  # noqa: F811
    account = api.post("/v1/accounts", json={"name": "Acme", "vector_profile": profile}).json()
    key = {"X-API-Key": account["api_key"]}
    _load(api, key, _p("P1", "grey sofa", category="a"), _p("P2", "blue sofa", category="b"))
    found = _search(api, key, "couch", filters={"category": "B"})
    assert found["retrieval"] == "hybrid" and _ids(found) == ["P2"]


def test_locale_and_filters_combine(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    assert sorted(_ids(_search(api, key, filters={"category": "sofas"}, locale="us"))) == ["P1", "P2"]
    assert _ids(_search(api, key, filters={"category": "sofas"}, locale="de")) == ["P5"]
    assert _ids(_search(api, key, filters={"in_stock": False}, locale="de")) == []


def test_the_total_counts_only_products_passing_the_filters(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    found = _search(api, key, filters={"in_stock": True}, page_size=2)
    assert found["total_matches"] == 3 and len(found["results"]) == 2


def test_a_pinned_product_must_pass_the_filters_too(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    api.post("/v1/merchandising/rules", headers=key, json={
        "name": "pin", "condition": {"match": "always"}, "pins": [{"product_id": "P4", "position": 1}],
    })
    assert _ids(_search(api, key))[0] == "P4"  # pinned although it is not a sofa
    assert _ids(_search(api, key, filters={"in_stock": True}))[0] == "P4"  # it passes this filter: still pinned
    assert "P4" not in _ids(_search(api, key, filters={"category": "sofas"}))  # it fails this one: not pinned
    assert "P4" not in _ids(_search(api, key, filters={"in_stock": False}))
    # The preview route goes through the same search.
    preview = api.post("/v1/merchandising/preview", headers=key, json={"query": "sofa", "filters": {"in_stock": False}})
    assert [r["product_id"] for r in preview.json()["with_merchandising"]["results"]] == ["P2"]


def test_boost_by_attribute(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    before = _ids(_search(api, key, locale="us"))
    assert before[0] != "P3"
    rule = api.post("/v1/merchandising/rules", headers=key, json={
        "name": "Accessories first", "condition": {"match": "always"},
        "boosts": [{"field": "attributes.category", "values": ["ACCESSORIES"], "factor": 10}],
    })
    assert rule.status_code == 201
    after = _ids(_search(api, key, locale="us"))
    assert after[0] == "P3" and sorted(after) == sorted(before)
    buried = api.post("/v1/merchandising/rules", headers=key, json={
        "name": "Bury out of stock", "condition": {"match": "always"},
        "boosts": [{"field": "attributes.in_stock", "values": ["false"], "factor": 0.01}],
    })
    assert buried.status_code == 201
    assert _ids(_search(api, key, locale="us"))[-1] == "P2"


def test_booleans_survive_serialisation(cluster, api) -> None:  # noqa: F811
    record = ProductRecord(**BASE, attributes={"flag": True, "off": False, "one": 1, "whole": 2.0})
    assert record.model_dump(mode="json")["attributes"] == {"flag": True, "off": False, "one": 1, "whole": 2.0}
    assert '"flag":true' in record.model_dump_json()
    key = _catalogue(api)
    assert _search(api, key, "grey")["results"][0]["attributes"]["in_stock"] is True


def test_load_reports_products_whose_attribute_type_conflicts(cluster, api) -> None:  # noqa: F811
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    first = _load(api, key, _p("P1", "sofa", price="12"))
    assert first["failed"] == []
    second = _load(api, key, _p("P2", "sofa", price=12.0), _p("P3", "sofa", price="13"), _p("P4", "sofa", ok=True))
    assert second["received"] == 3 and second["accepted"] == 2 and second["failed"] == ["P2"]
    assert sorted(_ids(_search(api, key))) == ["P1", "P3", "P4"]


# Merchandising model and engine -----------------------------------------------------------------------------------

@pytest.mark.parametrize("field", ["attributes.", "attributes.Bad", "attributes.a-b", "attribute.x", "title", "attributes"])
def test_boost_field_validation(field) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValidationError, match="field"):
        RuleBody(name="x", condition={"match": "always"}, boosts=[{"field": field, "values": ["a"], "factor": 2}])


def test_boost_fields_still_accept_the_old_names_and_attributes() -> None:
    for field in ("product_id", "brand", "color", "locale", "attributes.category", "attributes.a1_b"):
        RuleBody(name="x", condition={"match": "always"}, boosts=[{"field": field, "values": ["a"], "factor": 2}])


def _hit(pid: str, score: float, **attributes) -> ProductHit:  # type: ignore[no-untyped-def]
    return ProductHit(product_id=pid, title=pid, brand="", color="", snippet="", score=score, locale="us",
                      attributes=attributes)


def _rule(field: str, values: list[str], factor: float) -> Rule:
    body = RuleBody(name="r", condition={"match": "always"}, boosts=[{"field": field, "values": values, "factor": factor}])
    return Rule(**body.model_dump(), rule_id="r", created_at=NOW, updated_at=NOW)


def test_attribute_boosts_match_text_lists_and_booleans_but_not_numbers() -> None:
    hits = [
        _hit("none", 9.0),
        _hit("num", 8.0, price=5),
        _hit("text", 1.0, category="  Sofas "),
        _hit("list", 1.0, sizes=["S", "Large"]),
        _hit("flag", 1.0, in_stock=True),
    ]

    def order(field: str, values: list[str]) -> list[str]:
        return [h.product_id for h in apply_rules(hits, [_rule(field, values, 100)], lambda ids: {})]

    assert order("attributes.category", ["sofas"])[0] == "text"
    assert order("attributes.sizes", ["LARGE"])[0] == "list"
    assert order("attributes.in_stock", ["true"])[0] == "flag"
    assert order("attributes.in_stock", ["false"]) == ["none", "num", "text", "list", "flag"]
    assert order("attributes.price", ["5"]) == ["none", "num", "text", "list", "flag"]  # numbers are not compared


# Rebuilds, legacy indexes, isolation ------------------------------------------------------------------------------

def test_a_rebuild_keeps_attributes(cluster, model, api) -> None:  # noqa: F811
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    _load(api, key, _p("P1", "grey sofa", category="Sofas", price=3, ok=True), _p("P2", "red running shoes", tags=["a"]))
    # Same model, new profile: copied inside the cluster.
    started = api.put("/v1/account/vector-profile", headers=key, json={"vector_profile": "exact"})
    assert _job(api, key, started)["reused_vectors"] is True
    assert _search(api, key, "sofa", filters={"category": "sofas"})["results"][0]["attributes"] == {
        "category": "Sofas", "price": 3, "ok": True,
    }
    # New model: products are scanned out, embedded again and written to the new index.
    other = FakeEmbedder()
    other.model_version = "fake-model-v2-d8"
    catalog.embedder = other
    try:
        assert _job(api, key, api.post("/v1/catalog/reindex", headers=key))["reused_vectors"] is False
        found = _search(api, key, "shoes", filters={"tags": "A"})
        assert _ids(found) == ["P2"] and found["results"][0]["attributes"] == {"tags": ["a"]}
        assert _search(api, key, "sofa", filters={"price": {"lte": 3}})["results"][0]["attributes"]["ok"] is True
    finally:
        catalog.embedder = model


def test_an_index_from_before_attributes_gets_the_mapping_on_the_next_load(cluster, api) -> None:  # noqa: F811
    account = _sign_up(api, "Acme")
    key = {"X-API-Key": account["api_key"]}
    alias = f"discovery-products-v2-{account['account_id']}"
    cluster.indexes[alias] = {"P0": {"product_id": "P0", "locale": "us", "title": "old sofa"}}
    cluster.mappings[alias] = {"_meta": {"mapping_version": "v2"}, "properties": {"title": {"type": "text"}}}

    # A load without attributes sends none, so it works either way; the mapping is still added.
    assert _load(api, key, {"product_id": "P1", "locale": "us", "title": "plain sofa"})["failed"] == []
    assert [index for index, _ in cluster.put_mappings] == [alias]
    (_, body), = cluster.put_mappings
    assert body == {
        "dynamic_templates": ATTRIBUTE_DYNAMIC_TEMPLATES,
        "properties": {"attributes": {"type": "object", "dynamic": True}},
    }
    # Later loads find it there and do not send it again; attributes now index.
    assert _load(api, key, _p("P2", "red sofa", category="x"))["failed"] == []
    assert len(cluster.put_mappings) == 1
    assert _ids(_search(api, key, filters={"category": "X"})) == ["P2"]
    # No model, but the index predates plural folding, so a rebuild is still wanted.
    assert api.get("/v1/account", headers=key).json()["reindex_needed"] is True


def test_a_new_index_needs_no_mapping_update(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    _load(api, key, _p("P9", "another sofa", category="x"))
    assert cluster.put_mappings == []


def test_accounts_do_not_see_each_others_attributes(cluster, api) -> None:  # noqa: F811
    key_a = _catalogue(api)
    key_b = {"X-API-Key": _sign_up(api, "B")["api_key"]}
    _load(api, key_b, _p("B1", "sofa", category="Sofas", secret="b-only"))
    assert sorted(_ids(_search(api, key_b, filters={"category": "sofas"}))) == ["B1"]
    assert _ids(_search(api, key_a, filters={"secret": "b-only"})) == []
    assert all("secret" not in r["attributes"] for r in _search(api, key_a)["results"])


def test_result_attributes_are_typed(cluster, api) -> None:  # noqa: F811
    result = ProductResult(
        product_id="a", title="t", brand="", color="", snippet="", rank=1, score=1.0,
        attributes={"a": True, "b": 1, "c": 1.5, "d": "x", "e": ["y"]},
    )
    assert result.attributes["a"] is True and result.attributes["b"] == 1
