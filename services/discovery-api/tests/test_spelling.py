"""Correcting misspelled queries. Routes against the fake cluster from test_catalog_api, which answers the spelling
requests from its own products."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.test_catalog_api import FakeCluster, _sign_up, cluster, is_spelling  # noqa: F401 - fixtures

from app.engine.opensearch import OpenSearchEngine
from app.merchandising import RewriteBody
from app.opensearch.client import OpenSearchClient
from app.query import spelling
from app.routes import catalog, merchandising


@pytest.fixture
def api(backend, monkeypatch) -> TestClient:
    monkeypatch.setattr(catalog, "merchandising", backend.merchandising())
    app = FastAPI()
    app.include_router(catalog.router)
    app.include_router(merchandising.router)
    return TestClient(app)


@pytest.fixture
def checks(cluster: FakeCluster, monkeypatch) -> list[dict]:  # noqa: F811
    """Every spelling request sent."""
    seen: list[dict] = []

    def spy(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/_search") and is_spelling(json.loads(request.content)):
            seen.append(json.loads(request.content))
        return cluster(request)

    monkeypatch.setattr(
        catalog, "engine", OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(spy)))
    )
    return seen


PRODUCTS = [
    ("S1", "us", "Velvet sofa", "Sofas"), ("S2", "us", "Linen sofa", "Sofas"), ("F1", "us", "Oak bed frame", "Beds"),
    ("F2", "us", "Farm animal poster", "Art"), ("F3", "us", "Farm sign", "Art"), ("E1", "es", "Mesa redonda", "Mesas"),
]


@pytest.fixture
def shop(api: TestClient, checks: list[dict]) -> dict:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    loaded = api.put("/v1/catalog/products", headers=key, json={"products": [
        {"product_id": i, "locale": where, "title": title, "attributes": {"category": kind}}
        for i, where, title, kind in PRODUCTS
    ]})
    assert loaded.status_code == 200 and loaded.json()["failed"] == [], loaded.text
    return key


def _search(api: TestClient, key: dict, query: str, **more: object) -> dict:
    response = api.post("/v1/catalog/search", headers=key, json={"query": query, **more})
    assert response.status_code == 200, response.text
    return response.json()


def test_words_worth_checking() -> None:
    assert spelling.checkable("Oak SOFAA x123y bed 椅子椅子 sofaa Moen", keep={"moen"}) == ("sofaa",)
    assert len(spelling.checkable(" ".join(f"word{chr(97 + i)}" for i in range(20)))) == spelling.MAX_CHECKED


def test_the_candidate_found_with_the_rest_wins_and_one_never_found_is_refused() -> None:
    assert spelling.choose({"farm": 0, "frame": 2, "flame": 2}) == "flame"  # a tie goes by name, so it is stable
    assert spelling.choose({"farm": 0}) is None
    assert spelling.choose({}) is None


def test_only_whole_words_are_replaced_and_the_rest_stays_as_typed() -> None:
    assert spelling.replace("Grey SFOA, sfoas 3/4", {"sfoa": "sofa"}) == "Grey sofa, sfoas 3/4"


def test_a_misspelled_search_is_corrected_and_says_so(api, shop) -> None:
    found = _search(api, shop, "velvt sofa")
    assert found["corrected_query"] == "velvet sofa"
    assert found["results"][0]["product_id"] == "S1"


def test_the_rest_of_the_query_chooses_between_candidates(api, shop) -> None:
    # "farme" is one edit from farm (two products) and frame (one), but only the frame goes with an oak bed.
    assert _search(api, shop, "farme")["corrected_query"] == "farm"
    assert _search(api, shop, "oak bed farme")["corrected_query"] == "oak bed frame"


def test_a_known_word_costs_one_request_and_is_never_changed(api, shop, checks) -> None:
    for query in ("sofa", "sofas", "velvet sofa"):
        del checks[:]
        assert _search(api, shop, query)["corrected_query"] is None
        assert len(checks) == 1


@pytest.mark.parametrize("query", ["filaret sofa", "farmx bed", "x1234 ab", "kofa", "椅子椅子"])
def test_a_name_a_code_or_a_wrong_first_letter_is_left_alone(api, shop, query) -> None:
    # "farmx" is one edit from farm, but no farm product goes with a bed.
    assert _search(api, shop, query)["corrected_query"] is None


def test_nothing_to_check_sends_nothing(api, shop, checks) -> None:
    _search(api, shop, "bed 90x200")
    assert checks == []


def test_a_candidate_from_another_locale_is_refused(api, shop) -> None:
    assert _search(api, shop, "redondaa")["corrected_query"] == "redonda"
    assert _search(api, shop, "redondaa", locale="us")["corrected_query"] is None


def test_it_can_be_turned_off_per_request(api, shop, checks) -> None:
    found = _search(api, shop, "velvt", correct_spelling=False)
    assert (found["corrected_query"], found["total_matches"], checks) == (None, 0, [])


def test_words_the_merchant_uses_are_left_alone(api, shop) -> None:
    made = api.post("/v1/merchandising/synonyms", headers=shop, json={"kind": "one_way", "input": "velvt", "synonyms": ["linen"]})
    assert made.status_code in (200, 201), made.text
    found = _search(api, shop, "velvt")
    assert found["corrected_query"] is None and [r["product_id"] for r in found["results"]] == ["S2"]


def test_an_approved_rewrite_of_the_text_as_typed_comes_first(api, shop) -> None:
    account = catalog.store.authenticate(shop["X-API-Key"])
    catalog.merchandising.add_rewrite(
        account.account_id, RewriteBody(query="velvt", rewrite="linen sofa"), status="approved", source="manual",
        products_found=1, sample_product_ids=(),
    )
    found = _search(api, shop, "velvt")
    assert (found["corrected_query"], found["rewritten_query"]) == (None, "linen sofa")


def test_synonyms_and_rules_see_the_corrected_text(api, shop) -> None:
    api.post("/v1/merchandising/synonyms", headers=shop, json={"kind": "one_way", "input": "velvet", "synonyms": ["linen"]})
    found = _search(api, shop, "velvte")
    assert found["corrected_query"] == "velvet" and found["expanded_queries"] == ["linen"]


def test_the_preview_corrects_both_sides_and_the_jobs_never_do(api, shop) -> None:
    both = api.post("/v1/merchandising/preview", headers=shop, json={"query": "velvt"}).json()
    assert {side["corrected_query"] for side in both.values()} == {"velvet"}
    account = catalog.store.authenticate(shop["X-API-Key"])
    plain = catalog.run_search(account, catalog.ProductSearchRequest(query="velvt"))
    assert (plain.corrected_query, plain.total_matches) == (None, 0)


def test_a_stem_is_not_offered_unless_some_field_holds_it_as_a_word() -> None:
    fields: dict[str, list[dict]] = {"title": [{"text": "shelve", "freq": 3}, {"text": "shelves", "freq": 3}]}

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked = body["aggs"]["words"]["filters"]["filters"]
        found: dict = {"aggregations": {"words": {"buckets": {k: {"doc_count": 0 if k == "shelvs" else 3} for k in asked}}}}
        if "suggest" in body:
            found["suggest"] = {field: [{"text": "shelvs", "options": options}] for field, options in fields.items()}
        return httpx.Response(200, json=found)

    engine = OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(answer)))
    assert engine.correct("products", "Shelvs") == "shelves"
    fields["description"] = [{"text": "shelve", "freq": 1}]  # "shelve" on its own: a real word after all
    assert engine.correct("products", "Shelvs") == "shelve"


def test_a_failed_check_searches_for_the_text_as_typed(api, shop, cluster, monkeypatch) -> None:  # noqa: F811
    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/_search") and is_spelling(json.loads(request.content)):
            return httpx.Response(500, json={"error": "boom"})
        return cluster(request)

    monkeypatch.setattr(
        catalog, "engine", OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(flaky)))
    )
    found = _search(api, shop, "velvt sofa")
    assert found["corrected_query"] is None and found["results"]
