"""Self-serve catalogue API against an in-process fake cluster: sign-up, load, search, delete, isolation, hybrid."""

from __future__ import annotations

import json
import math

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.accounts import SqliteAccountStore
from app.embedding.azure_openai import EmbeddingError
from app.opensearch.client import OpenSearchClient
from app.routes import catalog

# Words with the same meaning share a dimension, so the fake model finds "couch" for "sofa" with no shared word.
_CONCEPTS = {"sofa": 0, "couch": 0, "shoes": 1, "sneakers": 1, "running": 2, "chair": 3, "red": 4, "blue": 5}


class FakeEmbedder:
    model_version = "fake-model-d8"
    dimensions = 8

    def __init__(self) -> None:
        self.fail = False
        self.documents_embedded = 0

    def embed(self, text: str) -> tuple[float, ...]:
        if self.fail:
            raise EmbeddingError("model server down")
        vector = [0.0] * self.dimensions
        for word in text.lower().split():
            vector[_CONCEPTS.get(word, 6 + len(word) % 2)] += 1.0
        norm = math.sqrt(sum(v * v for v in vector))
        return tuple(v / norm for v in vector)

    def embed_documents(self, texts: list[str]) -> list[tuple[float, ...]]:
        self.documents_embedded += len(texts)
        return [self.embed(text) for text in texts]


class FakeCluster:
    """Per-index documents; search matches any query word in the title, ranked by how many match. A ``knn`` query
    ranks by cosine similarity, reported as Lucene does: (1 + cosine) / 2."""

    def __init__(self) -> None:
        self.indexes: dict[str, dict[str, dict]] = {}
        self.mappings: dict[str, dict] = {}
        self.fail = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            return httpx.Response(503)
        parts = request.url.path.strip("/").split("/")
        if request.method == "HEAD":
            return httpx.Response(200 if parts[0] in self.indexes else 404)
        if request.method == "PUT":
            self.indexes[parts[0]] = {}
            self.mappings[parts[0]] = json.loads(request.content)["mappings"]
            return httpx.Response(200, json={"acknowledged": True})
        if parts[-1] == "_mapping":
            return httpx.Response(200, json={parts[0]: {"mappings": self.mappings[parts[0]]}})
        if request.method == "DELETE":
            found = self.indexes.get(parts[0], {}).pop(parts[2], None)
            return httpx.Response(200 if found is not None else 404, json={})
        if parts == ["_bulk"]:
            lines = request.content.decode().strip().split("\n")
            items = []
            for action, doc in zip(lines[0::2], lines[1::2]):
                meta = json.loads(action)["index"]
                self.indexes[meta["_index"]][meta["_id"]] = json.loads(doc)
                items.append({"index": {"status": 201}})
            return httpx.Response(200, json={"items": items})
        if parts[-1] == "_refresh":
            return httpx.Response(200, json={})
        if parts[-1] == "_count":
            return httpx.Response(200, json={"count": len(self.indexes[parts[0]])})
        if parts[-1] == "_search":
            body = json.loads(request.content)
            docs = self.indexes[parts[0]]
            if "knn" in body["query"]:
                vector = body["query"]["knn"]["embedding"]["vector"]
                scored = sorted(
                    ((sum(a * b for a, b in zip(vector, d["embedding"])), pid) for pid, d in docs.items()
                     if "embedding" in d),
                    key=lambda item: (-item[0], item[1]),
                )
                hits = [{"_id": pid, "_score": (1 + c) / 2, "_source": docs[pid]} for c, pid in scored]
                return httpx.Response(200, json={"hits": {"hits": hits[: body["size"]]}})
            query = body["query"].get("multi_match") or body["query"]["bool"]["must"][0]["multi_match"]
            words = set(query["query"].lower().split())
            scored = sorted(
                ((len(words & set(d["title"].lower().split())), pid) for pid, d in docs.items()),
                key=lambda item: (-item[0], item[1]),
            )
            hits = [{"_id": pid, "_score": float(s), "_source": docs[pid]} for s, pid in scored if s > 0]
            return httpx.Response(200, json={"hits": {"total": {"value": len(hits)}, "hits": hits[: body["size"]]}})
        return httpx.Response(404)


@pytest.fixture
def cluster(tmp_path, monkeypatch) -> FakeCluster:
    fake = FakeCluster()
    monkeypatch.setattr(catalog, "store", SqliteAccountStore(tmp_path / "accounts.db"))
    monkeypatch.setattr(catalog, "client", OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(fake)))
    monkeypatch.setattr(catalog, "signup_enabled", True)
    monkeypatch.setattr(catalog, "embedder", None)
    monkeypatch.setattr(catalog, "_vector_indexes", {})
    return fake


@pytest.fixture
def model(cluster, monkeypatch) -> FakeEmbedder:
    fake = FakeEmbedder()
    monkeypatch.setattr(catalog, "embedder", fake)
    return fake


@pytest.fixture
def api() -> TestClient:
    app = FastAPI()
    app.include_router(catalog.router)
    return TestClient(app)


def _sign_up(api: TestClient, name: str) -> dict:
    response = api.post("/v1/accounts", json={"name": name})
    assert response.status_code == 201
    return response.json()


def _product(pid: str, title: str) -> dict:
    return {"product_id": pid, "locale": "us", "title": title}


def test_sign_up_load_search_and_delete(cluster, api) -> None:
    account = _sign_up(api, "Acme")
    key = {"X-API-Key": account["api_key"]}

    loaded = api.put("/v1/catalog/products", headers=key, json={"products": [
        _product("P1", "red running shoes"), _product("P2", "blue running shoes"), _product("P3", "office chair"),
    ]})
    assert loaded.json() == {"received": 3, "accepted": 3, "failed": [], "vectors": False}
    assert api.get("/v1/account", headers=key).json()["product_count"] == 3

    found = api.post("/v1/catalog/search", headers=key, json={"query": "running shoes"}).json()
    assert [r["product_id"] for r in found["results"]] == ["P1", "P2"]

    assert api.delete("/v1/catalog/products/P1", headers=key).status_code == 204
    assert api.delete("/v1/catalog/products/P1", headers=key).status_code == 404
    found = api.post("/v1/catalog/search", headers=key, json={"query": "running shoes"}).json()
    assert [r["product_id"] for r in found["results"]] == ["P2"]


def test_accounts_only_see_their_own_catalogue(cluster, api) -> None:
    a, b = _sign_up(api, "A"), _sign_up(api, "B")
    api.put("/v1/catalog/products", headers={"X-API-Key": a["api_key"]}, json={"products": [_product("P1", "red shoes")]})

    as_b = {"X-API-Key": b["api_key"]}
    assert api.post("/v1/catalog/search", headers=as_b, json={"query": "red shoes"}).json()["results"] == []
    assert api.delete("/v1/catalog/products/P1", headers=as_b).status_code == 404
    assert api.get("/v1/account", headers=as_b).json()["product_count"] == 0
    assert len(cluster.indexes) == 1 and a["account_id"] in next(iter(cluster.indexes))


def test_missing_wrong_or_revoked_keys_get_401(cluster, api) -> None:
    account = _sign_up(api, "Acme")
    assert api.get("/v1/account").status_code == 401
    assert api.get("/v1/account", headers={"X-API-Key": "dsk_wrong"}).status_code == 401

    new = api.post("/v1/account/keys", headers={"X-API-Key": account["api_key"]}).json()
    revoke = api.delete(f"/v1/account/keys/{account['key_hint']}", headers={"X-API-Key": new["api_key"]})
    assert revoke.status_code == 204
    assert api.get("/v1/account", headers={"X-API-Key": account["api_key"]}).status_code == 401
    assert api.get("/v1/account", headers={"X-API-Key": new["api_key"]}).status_code == 200


def test_body_cannot_choose_the_account_and_batches_are_bounded(cluster, api) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    with_account = {"products": [_product("P1", "shoes")], "account_id": "acct-other"}
    assert api.put("/v1/catalog/products", headers=key, json=with_account).status_code == 422
    too_many = {"products": [_product(f"P{i}", "shoes") for i in range(catalog.MAX_PRODUCTS_PER_REQUEST + 1)]}
    assert api.put("/v1/catalog/products", headers=key, json=too_many).status_code == 422
    assert api.put("/v1/catalog/products", headers=key, json={"products": []}).status_code == 422


def test_search_before_any_load_is_empty_not_an_error(cluster, api) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    body = api.post("/v1/catalog/search", headers=key, json={"query": "shoes"}).json()
    assert body["results"] == [] and body["error"] is None


def test_sign_up_is_off_unless_enabled(cluster, api, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "signup_enabled", False)
    assert api.post("/v1/accounts", json={"name": "Acme"}).status_code == 404


def test_unconfigured_api_and_cluster_failures_return_503(cluster, api, monkeypatch) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    cluster.fail = True
    assert api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "x")]}).status_code == 503
    assert api.get("/v1/account", headers=key).status_code == 503
    monkeypatch.setattr(catalog, "store", None)
    assert api.get("/v1/account", headers=key).status_code == 503


def test_with_a_model_products_are_embedded_and_search_is_hybrid(cluster, model, api) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    loaded = api.put("/v1/catalog/products", headers=key, json={"products": [
        _product("P1", "red running shoes"), _product("P2", "grey sofa"), _product("P3", "office chair"),
    ]}).json()
    assert loaded["vectors"] is True and model.documents_embedded == 3
    (index,) = cluster.indexes
    assert all(len(doc["embedding"]) == 8 for doc in cluster.indexes[index].values())
    assert cluster.mappings[index]["_meta"]["embedding_model_version"] == "fake-model-d8"

    # No product has the word "couch"; the model still finds the sofa.
    found = api.post("/v1/catalog/search", headers=key, json={"query": "couch"}).json()
    assert found["retrieval"] == "hybrid"
    assert found["results"][0]["product_id"] == "P2"

    # A keyword match that the model also agrees with comes first.
    found = api.post("/v1/catalog/search", headers=key, json={"query": "running shoes"}).json()
    assert found["results"][0]["product_id"] == "P1"


def test_an_index_made_without_vectors_stays_lexical(cluster, api, monkeypatch) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "grey sofa")]})
    model = FakeEmbedder()
    monkeypatch.setattr(catalog, "embedder", model)

    loaded = api.put("/v1/catalog/products", headers=key, json={"products": [_product("P2", "blue sofa")]}).json()
    assert loaded["vectors"] is False and model.documents_embedded == 0
    found = api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}).json()
    assert found["retrieval"] == "lexical" and len(found["results"]) == 2


def test_an_index_for_another_model_stays_lexical(cluster, model, api, monkeypatch) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "grey sofa")]})
    other = FakeEmbedder()
    other.model_version = "other-model-d8"
    monkeypatch.setattr(catalog, "embedder", other)

    assert api.put("/v1/catalog/products", headers=key, json={"products": [_product("P2", "sofa")]}).json()["vectors"] is False
    assert api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}).json()["retrieval"] == "lexical"


def test_query_embedding_failure_falls_back_to_keywords(cluster, model, api) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "grey sofa")]})
    model.fail = True
    found = api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}).json()
    assert found["retrieval"] == "lexical" and [r["product_id"] for r in found["results"]] == ["P1"]
    assert found["error"] is None


def test_document_embedding_failure_writes_nothing_and_returns_503(cluster, model, api) -> None:
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    model.fail = True
    assert api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "sofa")]}).status_code == 503
    assert all(not docs for docs in cluster.indexes.values())
