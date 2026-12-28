"""Searchable attributes: which attribute keys keyword search looks in, the account's choice, what the catalogue holds,
and rebuilding without a model. Routes run against the fake cluster from test_catalog_api."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from tests.test_catalog_api import (  # noqa: F401 - fixtures
    FakeCluster,
    FakeEmbedder,
    _job,
    _sign_up,
    cluster,
    is_spelling,
    model,
    searches,
)

from app.accounts.store import SqliteAccountStore, product_index_for
from app.engine.opensearch import OpenSearchEngine
from app.engine.types import DEFAULT_SEARCHABLE_ATTRIBUTES, MAX_DESCRIBED_ATTRIBUTES
from app.opensearch.client import OpenSearchClient
from app.opensearch.products import ATTRIBUTE_DYNAMIC_TEMPLATES, SEARCH_FIELDS, product_mapping
from app.routes import catalog, merchandising
from app.security import public_keys, rate_limit

ROUTE = "/v1/account/searchable-attributes"


@pytest.fixture
def api() -> TestClient:
    app = FastAPI(dependencies=[Depends(public_keys.key_scope)])
    app.include_router(catalog.router)
    app.include_router(merchandising.router)
    rate_limit.install(app)
    public_keys.install(
        app,
        origin_known=lambda origin: catalog.store is not None and catalog.store.public_origin_known(origin),
        routers=(catalog.router,),
    )
    return TestClient(app)


@pytest.fixture
def requests(cluster: FakeCluster, monkeypatch) -> list[tuple[str, str, dict]]:  # noqa: F811
    """Every request to the cluster, as (method, path, body); each search of a batch is listed as its own."""
    seen: list[tuple[str, str, dict]] = []

    def spy(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/_msearch"):
            seen.extend((request.method, path.replace("/_msearch", "/_search"), body) for body in searches(request))
            return cluster(request)
        body = json.loads(request.content) if request.content and path != "/_bulk" else {}
        seen.append((request.method, path, body))
        return cluster(request)

    monkeypatch.setattr(
        catalog, "engine", OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(spy)))
    )
    return seen


def _p(pid: str, title: str = "grey item", **attributes) -> dict:  # type: ignore[no-untyped-def]
    return {"product_id": pid, "locale": "us", "title": title, "attributes": attributes}


def _account(api: TestClient, *products: dict, name: str = "Acme") -> tuple[dict, str]:
    account = _sign_up(api, name)
    key = {"X-API-Key": account["api_key"]}
    if products:
        _load(api, key, *products)
    return key, product_index_for(account["account_id"])


def _load(api: TestClient, key: dict, *products: dict) -> None:
    answer = api.put("/v1/catalog/products", headers=key, json={"products": list(products)})
    assert answer.status_code == 200 and answer.json()["failed"] == [], answer.text


def _ids(api: TestClient, key: dict, query: str, **extra) -> list[str]:  # type: ignore[no-untyped-def]
    answer = api.post("/v1/catalog/search", headers=key, json={"query": query, **extra})
    assert answer.status_code == 200 and answer.json()["error"] is None, answer.text
    return sorted(result["product_id"] for result in answer.json()["results"])


def _get(api: TestClient, key: dict) -> dict:
    answer = api.get(ROUTE, headers=key)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _put(api: TestClient, key: dict, keys: list[str] | None) -> dict:
    answer = api.put(ROUTE, headers=key, json={"keys": keys})
    assert answer.status_code == 200, answer.text
    return answer.json()


def _keyword_fields(requests: list) -> list[list[str]]:
    """The fields of every ranking (``most_fields``) multi_match sent, in order."""
    found: list[list[str]] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if node.get("multi_match", {}).get("type") == "most_fields":
                found.append(node["multi_match"]["fields"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for _, path, body in requests:
        if path.endswith("/_search"):
            walk(body)
    return found


def _with(*keys: str) -> list[str]:
    return [*SEARCH_FIELDS, *(f"attributes.{key}.text^1" for key in keys)]


def _old_index(cluster: FakeCluster, index: str) -> None:  # noqa: F811
    """Make ``index`` one from before searchable attributes: its template gives text keys no sub-field."""
    concrete = cluster.resolve(index)
    cluster.mappings[concrete]["dynamic_templates"] = [
        {"attribute_strings": {"path_match": "attributes.*", "mapping": {"type": "keyword", "ignore_above": 255}}},
        *ATTRIBUTE_DYNAMIC_TEMPLATES[1:],
    ]


# Index and query --------------------------------------------------------------------------------------------------

def test_text_attributes_get_a_text_sub_field_and_keep_the_keyword() -> None:
    (template,) = [t["attribute_strings"] for t in ATTRIBUTE_DYNAMIC_TEMPLATES if "attribute_strings" in t]
    assert template["mapping"]["type"] == "keyword"
    assert template["mapping"]["fields"] == {"text": {"type": "text", "analyzer": "product_text"}}
    assert "product_text" in product_mapping()["settings"]["analysis"]["analyzer"]


def test_a_category_is_found_by_keyword_search_by_default(cluster, requests, api) -> None:  # noqa: F811
    key, _ = _account(api, _p("P1", category="Sofas"), _p("P2", category="Desks", supplier="Sofas"))
    assert _ids(api, key, "sofas") == ["P1"]  # the supplier is not a default
    assert _keyword_fields(requests)[-1] == _with("category")


def test_without_searchable_attributes_only_the_product_fields_are_queried(cluster, requests, api) -> None:  # noqa: F811
    plain, _ = _account(api, _p("P1", "grey sofa", supplier="Acme", price=3), name="Plain")
    none, _ = _account(api, _p("P1", "grey sofa", category="Sofas"), name="None")
    _put(api, none, [])
    for key in (plain, none):
        del requests[:]
        assert _ids(api, key, "sofa") == ["P1"]
        (body,) = [b for _, path, b in requests if path.endswith("/_search") and not is_spelling(b)]
        plain_fields = ["title", "brand", "color", "bullets", "description"]
        across = {"query": "sofa", "fields": plain_fields, "type": "cross_fields"}
        assert body["query"] == {"bool": {
            "must": [{"multi_match": {
                "query": "sofa", "fields": list(SEARCH_FIELDS), "type": "most_fields", "operator": "or",
            }}],
            "should": [{"constant_score": {"filter": {"multi_match": {**across, "operator": "and"}}, "boost": 5.0}}],
            "filter": [{"multi_match": {**across, "minimum_should_match": "2<75%"}}],
        }}


def test_only_text_keys_are_queried(cluster, requests, api) -> None:  # noqa: F811
    key, _ = _account(api, _p("P1", sku=12345, gender=True, tags=["garden", "oak wood"], colour="red"))
    assert _ids(api, key, "oak wood") == ["P1"]
    assert _keyword_fields(requests)[-1] == _with("colour", "tags")


def test_a_custom_list_replaces_the_defaults_from_the_next_search(cluster, requests, api) -> None:  # noqa: F811
    key, _ = _account(api, _p("P1", category="Sofas", supplier="Nordic"))
    assert _ids(api, key, "nordic") == []
    _put(api, key, ["supplier"])
    assert _ids(api, key, "nordic") == ["P1"] and _ids(api, key, "sofas") == []
    _put(api, key, [])
    assert _ids(api, key, "nordic") == [] and _ids(api, key, "sofas") == []
    assert _put(api, key, None)["mode"] == "default"
    assert _ids(api, key, "sofas") == ["P1"] and _ids(api, key, "nordic") == []


def test_the_choice_is_per_account(cluster, api) -> None:  # noqa: F811
    one, _ = _account(api, _p("P1", supplier="Nordic"), name="One")
    two, _ = _account(api, _p("P1", supplier="Nordic"), name="Two")
    _put(api, one, ["supplier"])
    assert _ids(api, one, "nordic") == ["P1"] and _ids(api, two, "nordic") == []
    assert _get(api, two)["mode"] == "default"


@pytest.mark.parametrize("hybrid", [False, True])
def test_every_keyword_search_uses_the_same_fields(cluster, requests, api, monkeypatch, hybrid) -> None:  # noqa: F811
    if hybrid:
        monkeypatch.setattr(catalog, "embedder", FakeEmbedder())
    key, _ = _account(api, _p("P1", category="Sofas", price=3), _p("P2", category="Desks", price=9))
    expected = _with("category")
    # Disjunctive recounts, interval bounds, merchandising preview and rewrite validation.
    for call in (
        lambda: _ids(api, key, "sofas", filters={"category": "Sofas"}, facets=["category"]),
        lambda: _ids(api, key, "sofas", filters={"price": {"gte": 1}}, facets=["price"],
                     facet_buckets={"price": {"interval": 5}}),
        lambda: api.post("/v1/merchandising/preview", headers=key, json={"query": "sofas"}),
        lambda: api.post("/v1/merchandising/rewrites", headers=key, json={"query": "couch", "rewrite": "sofas"}),
    ):
        del requests[:]
        call()
        fields = _keyword_fields(requests)
        assert fields and all(sent == expected for sent in fields), fields
    assert _ids(api, key, "couch") == ["P1"]  # the approved rewrite finds the product through its category


# Older indexes ----------------------------------------------------------------------------------------------------

def test_an_index_with_attributes_is_left_alone_until_a_reindex(cluster, requests, api) -> None:  # noqa: F811
    key, index = _account(api)
    _load(api, key, _p("P0"))
    _old_index(cluster, index)
    _load(api, key, _p("P1", category="Sofas"))
    assert cluster.put_mappings == []
    assert _ids(api, key, "sofas") == []
    assert _keyword_fields(requests)[-1] == list(SEARCH_FIELDS)
    shown = _get(api, key)
    assert (shown["active"], shown["needs_reindex"], shown["keys"]) == ([], ["category"], ["category"])
    assert shown["available"][0]["active"] is False
    assert api.get("/v1/account", headers=key).json()["reindex_needed"] is True
    _put(api, key, [])  # nothing chosen, nothing to rebuild for
    assert api.get("/v1/account", headers=key).json()["reindex_needed"] is False
    _put(api, key, None)

    job = _job(api, key, api.post("/v1/catalog/reindex", headers=key))
    assert (job["status"], job["reused_vectors"]) == ("succeeded", False)
    assert _ids(api, key, "sofas") == ["P1"]
    assert _get(api, key)["needs_reindex"] == []
    assert api.get("/v1/account", headers=key).json()["reindex_needed"] is False


def test_reindex_without_a_model_copies_the_vectors(cluster, requests, api, monkeypatch) -> None:  # noqa: F811
    embedder = FakeEmbedder()
    monkeypatch.setattr(catalog, "embedder", embedder)
    key, index = _account(api, _p("P1", "grey sofa"), _p("P2", "red shoes"))
    assert api.put("/v1/account/vector-profile", headers=key, json={"vector_profile": "compact"}).status_code == 202
    vectors = {pid: doc["embedding"] for pid, doc in cluster.docs(index).items()}
    before = cluster.resolve(index)
    monkeypatch.setattr(catalog, "embedder", None)
    catalog._store().set_vector_profile(index.removeprefix(product_index_for("")), "exact")
    del requests[:]

    job = _job(api, key, api.post("/v1/catalog/reindex", headers=key))

    assert (job["status"], job["reused_vectors"]) == ("succeeded", True)
    assert cluster.resolve(index) != before
    assert {pid: doc["embedding"] for pid, doc in cluster.docs(index).items()} == vectors
    meta = cluster.mappings[cluster.resolve(index)]["_meta"]
    assert (meta["embedding_model_version"], meta["vector_profile"]) == (embedder.model_version, "compact")
    (copy,) = [body for _, path, body in requests if path == "/_reindex"]
    assert "_source" not in copy["source"]  # everything is copied, vectors too


# What the catalogue holds -----------------------------------------------------------------------------------------

def test_the_route_describes_the_text_attributes(cluster, requests, api) -> None:  # noqa: F811
    key, _ = _account(
        api,
        _p("P1", category="Sofas", supplier="Nordic", tags=["a", "b"], price=3),
        _p("P2", category="Sofas", supplier="Nordic"),
        _p("P3", category="Desks", supplier="Baltic", warehouse="w1"),
        _p("P4", category="Beds"),
        _p("P5", category="Chairs"),
    )
    del requests[:]
    shown = _get(api, key)
    assert len([1 for _, path, _ in requests if path.endswith("/_search")]) == 1
    assert shown["mode"] == "default" and shown["products"] == 5
    assert shown["keys"] == shown["active"] == ["category", "tags"]
    assert shown["default_keys"] == list(DEFAULT_SEARCHABLE_ATTRIBUTES)
    # Defaults first, then by how many products have the key, then by name; numbers are not listed.
    assert [a["key"] for a in shown["available"]] == ["category", "tags", "supplier", "warehouse"]
    assert shown["available"][0] == {
        "key": "category", "default": True, "active": True, "products": 5, "values": 4,
        "examples": ["Sofas", "Beds", "Chairs"],
    }
    assert shown["available"][1] == {
        "key": "tags", "default": True, "active": True, "products": 1, "values": 2, "examples": ["a", "b"],
    }  # one product, though it has two values
    assert shown["available"][2]["default"] is False and shown["available"][2]["active"] is False


def test_searching_never_aggregates_the_attributes_or_rereads_the_mapping(cluster, requests, api) -> None:  # noqa: F811
    key, _ = _account(api, _p("P1", category="Sofas"))
    _ids(api, key, "sofas")
    del requests[:]
    for _ in range(3):
        _ids(api, key, "sofas")
    assert not [1 for _, path, _ in requests if path.endswith("/_mapping")]
    assert all("aggs" not in body or is_spelling(body) for _, path, body in requests if path.endswith("/_search"))


def test_a_key_loaded_by_another_process_is_searched_once_the_cache_is_old(cluster, api, monkeypatch) -> None:  # noqa: F811
    key, index = _account(api, _p("P1", colour="red"))
    assert _ids(api, key, "sofas") == []
    # Written behind this process's back, so its cache is not dropped.
    catalog.engine.client.bulk(index, [("P2", {**_p("P2", category="Sofas"), "locale": "us"})])
    assert _ids(api, key, "sofas") == []  # not searched yet, and the search does not fail
    monkeypatch.setattr(catalog, "ATTRIBUTE_CACHE_SECONDS", 0.0)
    assert _ids(api, key, "sofas") == ["P2"]


def test_keys_past_the_cap_are_left_out_but_chosen_ones_stay(cluster, api) -> None:  # noqa: F811
    many = [f"a{i:03d}" for i in range(MAX_DESCRIBED_ATTRIBUTES + 20)]
    key, _ = _account(api, *(
        _p(f"P{i}", **{name: "x" for name in many[i : i + 50]}) for i in range(0, len(many), 50)
    ))
    shown = _put(api, key, [many[-1]])
    listed = [a["key"] for a in shown["available"]]
    assert len(listed) == MAX_DESCRIBED_ATTRIBUTES and many[-1] in listed and many[-2] not in listed


def test_with_no_index_the_lists_are_empty(cluster, api) -> None:  # noqa: F811
    key, _ = _account(api)
    shown = _get(api, key)
    assert (shown["keys"], shown["active"], shown["needs_reindex"], shown["available"], shown["products"]) == (
        [], [], [], [], 0,
    )
    # Keys the catalogue does not have are kept, de-duplicated, for when it does.
    assert _put(api, key, ["finish", "supplier", "finish"])["keys"] == ["finish", "supplier"]
    assert _get(api, key)["mode"] == "custom"


@pytest.mark.parametrize("body", [
    {}, {"keys": "category"}, {"keys": ["Category"]}, {"keys": [""]}, {"keys": [1]},
    {"keys": [f"k{i}" for i in range(21)]}, {"keys": None, "more": 1},
])
def test_bad_choices_are_refused_and_change_nothing(cluster, api, body) -> None:  # noqa: F811
    key, _ = _account(api)
    _put(api, key, ["supplier"])
    assert api.put(ROUTE, headers=key, json=body).status_code == 422
    assert _get(api, key)["keys"] == ["supplier"]


def test_public_and_missing_keys_are_refused(cluster, api) -> None:  # noqa: F811
    key, _ = _account(api)
    made = api.post(
        "/v1/account/keys", headers=key, json={"kind": "public", "allowed_origins": ["https://a.example"]}
    )
    public = {"X-API-Key": made.json()["api_key"], "Origin": "https://a.example"}
    assert api.get(ROUTE, headers=public).status_code == 403
    assert api.put(ROUTE, headers=public, json={"keys": []}).status_code == 403
    assert api.get(ROUTE).status_code == 401


def test_a_cluster_failure_is_a_503(cluster, api) -> None:  # noqa: F811
    key, _ = _account(api, _p("P1", category="Sofas"))
    cluster.fail = True
    assert api.get(ROUTE, headers=key).status_code == 503


# Sync and storage -------------------------------------------------------------------------------------------------

def test_a_sync_stages_an_index_with_the_sub_field(cluster, api) -> None:  # noqa: F811
    key, index = _account(api, _p("P1"))
    _old_index(cluster, index)
    _load(api, key, _p("P2", category="Sofas"))
    sync = api.post("/v1/catalog/syncs", headers=key).json()["sync_id"]
    api.put(f"/v1/catalog/syncs/{sync}/products", headers=key, json={"products": [_p("P1"), _p("P2", category="Sofas")]})
    assert api.post(f"/v1/catalog/syncs/{sync}/commit", headers=key).status_code == 202
    assert api.get(f"/v1/catalog/syncs/{sync}", headers=key).json()["status"] == "succeeded"
    assert _ids(api, key, "sofas") == ["P2"]


def test_an_accounts_database_from_before_gets_the_column(tmp_path) -> None:
    path = tmp_path / "old.db"
    store = SqliteAccountStore(path)
    created = store.create_account("Shop")
    store._db.execute("ALTER TABLE accounts DROP COLUMN searchable_attributes")
    store.close()
    upgraded = SqliteAccountStore(path)
    assert upgraded.authenticate(created.api_key).searchable_attributes is None
    upgraded.set_searchable_attributes(created.account.account_id, [])
    assert upgraded.get(created.account.account_id).searchable_attributes == ()
    upgraded.close()
