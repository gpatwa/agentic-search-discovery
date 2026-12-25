"""The keyword matching rule (most words, else any word), plural analysis and product-type understanding. No cluster:
request shapes and counts against stubs, and routes against the fake cluster from test_catalog_api."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.test_catalog_api import FakeCluster, _job, _sign_up, cluster  # noqa: F401 - fixtures

from app.engine.opensearch import OpenSearchEngine
from app.engine.types import TypeShare, Understanding
from app.opensearch.client import OpenSearchClient
from app.opensearch.products import product_mapping, search_page
from app.query.product_type import type_attribute, understand
from app.routes import catalog, merchandising


class Stub:
    """Answers every strict request with ``strict`` matches and every widened one with 40."""

    def __init__(self, strict: int, hits: list[dict] | None = None) -> None:
        self.strict, self.hits = strict, hits or []
        self.bodies: list[dict] = []

    def search(self, index: str, body: dict) -> dict:
        self.bodies.append(body)
        total = self.strict if _is_strict(body) else 40
        return {"hits": {"total": {"value": total}, "hits": self.hits}}


def _is_strict(body: dict) -> bool:
    return '"minimum_should_match": "2<75%"' in json.dumps(body["query"])


def _sent(stub: Stub) -> list[tuple[str, int]]:
    return [("all" if _is_strict(b) else "any", b["size"]) for b in stub.bodies]


@pytest.fixture
def api() -> TestClient:
    app = FastAPI()
    app.include_router(catalog.router)
    app.include_router(merchandising.router)
    return TestClient(app)


@pytest.fixture
def bodies(cluster: FakeCluster, monkeypatch) -> list[dict]:  # noqa: F811
    """Every search body sent from now on."""
    seen: list[dict] = []

    def spy(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/_search"):
            seen.append(json.loads(request.content))
        return cluster(request)

    monkeypatch.setattr(
        catalog, "engine", OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(spy)))
    )
    return seen


def _shop(api: TestClient, *products: tuple[str, str, object]) -> dict:
    """An account holding (title, category, price) products P00, P01, ..."""
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    loaded = api.put("/v1/catalog/products", headers=key, json={"products": [
        {"product_id": f"P{i:02d}", "locale": "us", "title": title,
         "attributes": {k: v for k, v in (("category", category), ("price", price)) if v is not None}}
        for i, (title, category, price) in enumerate(products)
    ]})
    assert loaded.status_code == 200 and loaded.json()["failed"] == [], loaded.text
    return key


def _search(api: TestClient, key: dict, query: str, **extra) -> dict:  # type: ignore[no-untyped-def]
    answer = api.post("/v1/catalog/search", headers=key, json={"query": query, **extra})
    assert answer.status_code == 200 and answer.json()["error"] is None, answer.text
    return answer.json()


# Plurals ----------------------------------------------------------------------------------------------------------

def test_the_analyzer_folds_plurals_and_keeps_the_word_as_typed() -> None:
    mapping = product_mapping()
    analysis = mapping["settings"]["analysis"]
    assert analysis["analyzer"]["product_text"]["filter"] == [
        "cjk_width", "lowercase", "cjk_bigram", "keyword_repeat", "plural_stem", "remove_duplicates",
    ]
    assert analysis["filter"]["plural_stem"] == {"type": "stemmer", "language": "minimal_english"}
    assert mapping["mappings"]["_meta"] == {"mapping_version": "v2", "text_version": 2}


@pytest.mark.parametrize("version", [None, 1])
def test_an_older_text_analysis_asks_for_a_reindex(cluster, api, version) -> None:  # noqa: F811
    key = _shop(api, ("grey sofa", "Sofas", None))
    assert api.get("/v1/account", headers=key).json()["reindex_needed"] is False
    (index,) = cluster.indexes
    meta = {"mapping_version": "v2", **({} if version is None else {"text_version": version})}
    cluster.mappings[index]["_meta"] = meta
    catalog._attribute_types.clear()  # as after the cache ages
    assert api.get("/v1/account", headers=key).json()["reindex_needed"] is True
    assert _search(api, key, "sofa")["total_matches"] == 1  # it still works meanwhile

    _job(api, key, api.post("/v1/catalog/reindex", headers=key))
    assert api.get("/v1/account", headers=key).json()["reindex_needed"] is False


def test_rebuilds_and_sync_staging_get_the_new_analyzer() -> None:
    fake = FakeCluster()
    created: list[dict] = []

    def spy(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT" and "/_mapping" not in request.url.path:
            created.append(json.loads(request.content))
        return fake(request)

    engine = OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(spy)))
    engine.create_index("shop", None)
    engine.rebuild("shop", None, poll_seconds=0)
    engine.create_staging_index("shop", None)
    assert len(created) == 3
    for body in created:
        assert "keyword_repeat" in body["settings"]["analysis"]["analyzer"]["product_text"]["filter"]
        assert body["mappings"]["_meta"]["text_version"] == 2


# The matching rule ------------------------------------------------------------------------------------------------

def test_variants_are_alternatives_that_each_get_the_rule_and_do_not_add_up() -> None:
    stub = Stub(strict=50)
    search_page(stub, "grey couch", variants=("grey sofa",), locale="us")  # type: ignore[arg-type]
    (body,) = stub.bodies
    assert body["query"]["bool"]["filter"] == [{"term": {"locale": "us"}}]
    (matched,) = body["query"]["bool"]["must"]
    first, second = matched["dis_max"]["queries"]
    for alternative, text in ((first, "grey couch"), (second, "grey sofa")):
        (ranking,) = alternative["bool"]["must"]
        assert (ranking["multi_match"]["query"], ranking["multi_match"]["type"]) == (text, "most_fields")
        assert alternative["bool"]["should"][0]["constant_score"]["boost"] == 5.0
        (rule,) = alternative["bool"]["filter"]
        assert rule["multi_match"]["query"] == text and rule["multi_match"]["minimum_should_match"] == "2<75%"
        assert not any("^" in field for field in rule["multi_match"]["fields"])


@pytest.mark.parametrize("strict, match, requests", [(10, "all", 1), (9, "any", 2), (0, "any", 2)])
def test_widening_happens_below_ten_products(strict, match, requests) -> None:
    stub = Stub(strict)
    page = search_page(stub, "grey chair")  # type: ignore[arg-type]
    assert page.match == match and len(stub.bodies) == requests


@pytest.mark.parametrize("query", ["chair", "赤いランニングシューズ"])
def test_a_query_without_spaces_is_one_word_and_never_widens(query) -> None:
    stub = Stub(strict=0)
    page = search_page(stub, query, filters={"color": "red"})  # type: ignore[arg-type]
    assert page.match == "all" and len(stub.bodies) == 1


def test_japanese_words_separated_by_spaces_widen_like_any_query() -> None:
    stub = Stub(strict=3)
    assert search_page(stub, "赤い　靴").match == "any"  # type: ignore[arg-type]  # an ideographic space separates


def test_the_rule_is_decided_without_the_shoppers_filters() -> None:
    enough = Stub(strict=12)
    assert search_page(enough, "grey chair", filters={"color": "red"}).match == "all"  # type: ignore[arg-type]
    assert _sent(enough) == [("all", 10)]  # the filtered results settle it

    class Narrow(Stub):
        def search(self, index: str, body: dict) -> dict:
            answer = super().search(index, body)
            if "red" in json.dumps(body["query"]):
                answer["hits"]["total"]["value"] = 2
            return answer

    narrow = Narrow(strict=12)
    page = search_page(narrow, "grey chair", locale="us", filters={"color": "red"})  # type: ignore[arg-type]
    assert page.match == "all" and page.total == 2
    assert _sent(narrow) == [("all", 10), ("all", 0)]
    count = narrow.bodies[1]["query"]["bool"]
    assert count["filter"] == [{"term": {"locale": "us"}}]  # the locale stays

    widened = Stub(strict=4)
    assert search_page(widened, "grey chair", filters={"color": "red"}).match == "any"  # type: ignore[arg-type]
    assert _sent(widened) == [("all", 10), ("all", 0), ("any", 10)]


def test_a_filter_never_raises_the_count_and_may_leave_nothing(cluster, api) -> None:  # noqa: F811
    key = _shop(
        api, *[("grey chair", None, 1)] * 12, ("grey lamp", None, 99), ("oak chair", None, 99),
    )
    every = _search(api, key, "grey chair")
    assert (every["match"], every["total_matches"]) == ("all", 12)
    dear = _search(api, key, "grey chair", filters={"price": {"gte": 50}})
    assert (dear["match"], dear["total_matches"]) == ("all", 0)  # not widened to the lamp and the oak chair


def test_pages_facets_and_buckets_are_about_the_widened_set(cluster, api) -> None:  # noqa: F811
    key = _shop(api, *[("grey chair", "Chairs", 10)] * 3, *[("grey lamp", "Lamps", 30)] * 9)
    pages = [
        _search(api, key, "grey chair", page=page, page_size=5, facets=["category", "price"],
                facet_buckets={"price": {"interval": 10}})
        for page in (1, 2, 3, 4)
    ]
    assert {(p["match"], p["total_matches"]) for p in pages} == {("any", 12)}
    assert [len(p["results"]) for p in pages] == [5, 5, 2, 0]
    for page in pages:
        assert sum(v["count"] for v in page["facets"]["category"]["values"]) == 12
        assert sum(b["count"] for b in page["facets"]["price"]["buckets"]) == 12


# Product type -----------------------------------------------------------------------------------------------------

def test_the_type_attribute_is_the_most_specific_one_searched() -> None:
    assert type_attribute(("category", "color", "product_type")) == "product_type"
    assert type_attribute(("categories", "type")) == "type"
    assert type_attribute(("color", "sku")) is None


def test_votes_count_by_rank_and_become_shares() -> None:
    found = understand("cheap seat", "category", ["Sofas", "Chairs", None, "Sofas"])
    assert found is not None and found.attribute == "category"
    sofas, chairs = 1 / 3 + 1 / 6, 1 / 4
    assert [(t.value, t.share) for t in found.types] == [
        ("Sofas", pytest.approx(sofas / (sofas + chairs))), ("Chairs", pytest.approx(chairs / (sofas + chairs))),
    ]
    assert understand("sofa", "category", [None, 3, "", []]) is None


def test_a_value_named_in_the_query_counts_more_and_most_for_the_last_word() -> None:
    # "sofa table": both named once among two words (x2); "table" is the last word (+2 more).
    found = understand("sofas tables", "category", ["Sofa", "Table"])
    assert found is not None
    sofa, table = (1 / 3) * (1 + 2 * 1 / 2), (1 / 4) * (1 + 2 * 1 / 2 + 2)
    assert [(t.value, t.share) for t in found.types] == [
        ("Table", pytest.approx(table / (sofa + table))), ("Sofa", pytest.approx(sofa / (sofa + table))),
    ]
    glass = understand("glasses", "category", ["Wine Glass", "Mugs"])  # "ss" is not a plural ending
    assert glass is not None and glass.types[0].share == pytest.approx(1 / 3 / (1 / 3 + 1 / 4))  # not named


def test_list_values_each_get_the_vote_up_to_five_and_three_types_are_kept() -> None:
    found = understand("thing", "tags", [["g", "f", "e", "d", "c", "b", "a"]])
    assert found is not None
    # The first five vote (b and a do not), equally; ties go by name, and shares are of all five.
    assert found.types == (TypeShare("c", 0.2), TypeShare("d", 0.2), TypeShare("e", 0.2))


def test_type_boosts_follow_the_vote_and_only_reorder() -> None:
    stub = Stub(strict=20, hits=[{"_id": "P1", "_score": 1.0, "_source": {"attributes": {"category": "Sofas"}}}])
    page = search_page(stub, "sofa", searchable=("category",), filters={"color": "red"})  # type: ignore[arg-type]
    vote, results = stub.bodies
    assert (vote["size"], vote["_source"]) == (30, ["attributes.category"])
    assert "'red'" not in str(vote["query"]) and "'red'" in str(results["query"])
    assert page.understood == Understanding("category", (TypeShare("Sofas", 1.0),))
    boost = results["query"]["bool"]["must"][0]["bool"]["should"][1]
    assert boost == {"constant_score": {"filter": {"term": {"attributes.category": "Sofas"}}, "boost": 10.0}}
    assert "attributes.category\": \"Sofas" not in json.dumps(results["query"]["bool"]["must"][0]["bool"]["filter"])


@pytest.mark.parametrize("strict, sent", [
    (20, [("all", 30), ("all", 10)]),
    (4, [("all", 30), ("any", 30), ("any", 10)]),  # decided once, by the vote
])
def test_understanding_costs_one_vote_request_and_one_more_when_widened(strict, sent) -> None:
    stub = Stub(strict)
    search_page(stub, "grey chair", searchable=("category",), filters={"color": "red"})  # type: ignore[arg-type]
    assert _sent(stub) == sent


def test_without_a_type_attribute_there_is_no_extra_request() -> None:
    stub = Stub(strict=20)
    assert search_page(stub, "sofa", searchable=("color",)).understood is None  # type: ignore[arg-type]
    assert len(stub.bodies) == 1


def test_the_response_and_the_preview_say_what_was_understood(cluster, api, bodies) -> None:  # noqa: F811
    key = _shop(api, ("sofa cover", "Covers", None), ("sofa", "Sofas", None), ("big sofa", "Sofas", None))
    found = _search(api, key, "sofas sofa")
    assert found["understood"]["attribute"] == "category"
    types = found["understood"]["types"]
    assert [t["value"] for t in types] == ["Sofas", "Covers"]
    assert all(t["share"] == round(t["share"], 2) for t in types)
    assert [r["product_id"] for r in found["results"]] == ["P01", "P02", "P00"]  # reordered; nothing added or hidden
    preview = api.post("/v1/merchandising/preview", headers=key, json={"query": "sofa"}).json()
    for side in ("with_merchandising", "without_merchandising"):
        assert preview[side]["understood"]["types"][0]["value"] == "Sofas"
    public = api.post(
        "/v1/account/keys", headers=key, json={"kind": "public", "allowed_origins": ["https://a.example"]}
    ).json()["api_key"]
    shown = _search(api, {"X-API-Key": public, "Origin": "https://a.example"}, "sofa")
    assert shown["understood"]["attribute"] == "category"


def test_a_catalogue_without_types_is_not_understood(cluster, api, bodies) -> None:  # noqa: F811
    key = _shop(api, ("sofa", None, 3))
    del bodies[:]
    assert _search(api, key, "sofa")["understood"] is None and len(bodies) == 1
