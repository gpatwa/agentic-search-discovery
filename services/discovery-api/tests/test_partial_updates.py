"""PATCH /v1/catalog/products (attributes only) and POST /v1/catalog/products/delete."""

from __future__ import annotations

import pytest
from tests.test_catalog_api import _product, _sign_up, api, cluster, model  # noqa: F401 - fixtures

from app.routes import catalog

PRODUCTS = "/v1/catalog/products"


@pytest.fixture
def key(cluster, api) -> dict:  # noqa: F811
    return {"X-API-Key": _sign_up(api, "Acme")["api_key"]}


def _load(api, key, *products: dict) -> None:  # noqa: F811
    assert api.put(PRODUCTS, headers=key, json={"products": list(products)}).json()["failed"] == []


def _patch(api, key, *updates: tuple[str, dict]):  # noqa: F811
    return api.patch(PRODUCTS, headers=key, json={"updates": [{"product_id": p, "attributes": a} for p, a in updates]})


def _docs(cluster) -> dict:  # noqa: F811
    return next(iter(cluster.indexes.values()))


def _sofa(pid: str = "P1", **attributes) -> dict:
    return {**_product(pid, "red sofa"), "description": "Soft", "attributes": attributes}


def test_an_update_sets_and_removes_only_the_named_attributes(cluster, api, key) -> None:  # noqa: F811
    _load(api, key, _sofa(price=100.0, in_stock=True, sale="yes", category="Sofas"))
    answer = _patch(api, key, ("P1", {"price": 80, "sizes": [" S ", "M"], "sale": None, "never_there": None}))
    assert answer.status_code == 200
    assert answer.json() == {"received": 1, "accepted": 1, "not_found": [], "failed": []}
    doc = _docs(cluster)["P1"]
    assert doc["attributes"] == {"price": 80, "in_stock": True, "category": "Sofas", "sizes": ["S", "M"]}
    assert (doc["title"], doc["description"]) == ("red sofa", "Soft")


def test_an_update_keeps_the_vector_and_embeds_nothing(cluster, model, api, key) -> None:  # noqa: F811
    _load(api, key, _sofa(price=100.0))
    vector = _docs(cluster)["P1"]["embedding"]

    def refuse(texts):
        raise AssertionError("an attribute update must not call the model")

    model.embed_documents = refuse
    assert _patch(api, key, ("P1", {"price": 80})).json()["accepted"] == 1
    assert _docs(cluster)["P1"]["embedding"] == vector


def test_unknown_products_are_listed_and_never_created(cluster, api, key) -> None:  # noqa: F811
    assert _patch(api, key, ("P1", {"price": 1})).json()["not_found"] == ["P1"]  # before any load
    assert cluster.indexes == {}
    _load(api, key, _sofa())
    assert _patch(api, key, ("P9", {"price": 1}), ("P1", {"price": 2})).json() == {
        "received": 2, "accepted": 1, "not_found": ["P9"], "failed": [],
    }
    assert set(_docs(cluster)) == {"P1"}


def test_each_refused_product_says_why_and_stays_as_it_was(cluster, api, key) -> None:  # noqa: F811
    full = {f"a{i}": 1.0 for i in range(50)}
    _load(api, key, _sofa("P1", price=100.0), _sofa("P2", **full), _sofa("P3", price=5.0), _sofa("P4", price=5.0))
    before = {pid: dict(doc) for pid, doc in _docs(cluster).items()}
    cluster.busy_products = {"P3"}
    answer = _patch(
        api, key, ("P1", {"price": "cheap", "colour": "Red"}), ("P2", {"one_more": 1}), ("P3", {"price": 6}),
        ("P4", {"price": 6}),
    ).json()
    assert answer["accepted"] == 1
    assert answer["failed"] == [
        {"product_id": "P1", "reason": "type_conflict"},
        {"product_id": "P2", "reason": "too_many_attributes"},
        {"product_id": "P3", "reason": "busy"},
    ]
    after = _docs(cluster)
    assert {pid: after[pid] for pid in ("P1", "P2", "P3")} == {pid: before[pid] for pid in ("P1", "P2", "P3")}
    # Swapping one attribute for another at the limit is fine.
    assert _patch(api, key, ("P2", {"a0": None, "one_more": 1})).json()["accepted"] == 1


def test_a_new_attribute_can_be_filtered_at_once(cluster, api, key) -> None:  # noqa: F811
    _load(api, key, _sofa("P1", price=1.0), _sofa("P2", price=1.0))
    search = {"query": "sofa", "filters": {"on_sale": True}}
    assert api.post("/v1/catalog/search", headers=key, json=search).json()["results"] == []
    _patch(api, key, ("P2", {"on_sale": True}))
    found = api.post("/v1/catalog/search", headers=key, json=search).json()["results"]
    assert [hit["product_id"] for hit in found] == ["P2"]


@pytest.mark.parametrize("update", [
    {"product_id": "P1", "attributes": {}},
    {"product_id": "P1"},
    {"product_id": "", "attributes": {"price": 1}},
    {"product_id": "P1", "attributes": {"Price": 1}},
    {"product_id": "P1", "attributes": {"Price": None}},
    {"product_id": "P1", "attributes": {"price": " "}},
    {"product_id": "P1", "attributes": {"sizes": []}},
    {"product_id": "P1", "attributes": {f"a{i}": 1 for i in range(51)}},
    {"product_id": "P1", "attributes": {"price": 1}, "title": "not allowed here"},
])
def test_invalid_updates_are_refused_and_change_nothing(cluster, api, key, update) -> None:  # noqa: F811
    _load(api, key, _sofa(price=100.0))
    good = {"product_id": "P2", "attributes": {"price": 1}}
    assert api.patch(PRODUCTS, headers=key, json={"updates": [good, update]}).status_code == 422
    assert _docs(cluster)["P1"]["attributes"] == {"price": 100.0}


def test_batches_are_bounded_and_ids_distinct(cluster, api, key) -> None:  # noqa: F811
    many = [(f"P{i}", {"price": 1}) for i in range(1001)]
    assert _patch(api, key).status_code == 422
    assert _patch(api, key, *many).status_code == 422
    assert _patch(api, key, *many[:1000]).status_code == 200
    assert _patch(api, key, many[0], many[0]).status_code == 422
    for ids in ([], ["P1", "P1"], [""], [f"P{i}" for i in range(1001)]):
        assert api.post(f"{PRODUCTS}/delete", headers=key, json={"product_ids": ids}).status_code == 422


def test_a_large_update_reports_every_batch(cluster, api, key) -> None:  # noqa: F811
    _load(api, key, *[_sofa(f"P{i}", price=1.0) for i in range(700)])
    answer = _patch(api, key, *[(f"P{i}", {"price": 2}) for i in range(710)]).json()
    assert answer["accepted"] == 700 and answer["not_found"] == [f"P{i}" for i in range(700, 710)]


def test_bulk_delete_lists_what_was_not_there(cluster, api, key) -> None:  # noqa: F811
    body = {"product_ids": ["P1", "a/b?c", "P9"]}
    assert api.post(f"{PRODUCTS}/delete", headers=key, json=body).json() == {
        "received": 3, "deleted": 0, "not_found": ["P1", "a/b?c", "P9"],
    }
    _load(api, key, _sofa("P1"), _sofa("a/b?c"), _sofa("P2"))
    assert api.post(f"{PRODUCTS}/delete", headers=key, json=body).json() == {
        "received": 3, "deleted": 2, "not_found": ["P9"],
    }
    assert set(_docs(cluster)) == {"P2"}


def test_accounts_change_only_their_own_products(cluster, api, key) -> None:  # noqa: F811
    _load(api, key, _sofa(price=1.0))
    other = {"X-API-Key": _sign_up(api, "Other")["api_key"]}
    assert _patch(api, other, ("P1", {"price": 2})).json()["not_found"] == ["P1"]
    assert api.post(f"{PRODUCTS}/delete", headers=other, json={"product_ids": ["P1"]}).json()["deleted"] == 0
    assert _docs(cluster)["P1"]["attributes"] == {"price": 1.0}


def test_both_need_a_secret_key(cluster, api, key) -> None:  # noqa: F811
    public = api.post("/v1/account/keys", headers=key, json={"kind": "public", "allowed_origins": ["https://a.example"]})
    browser = {"X-API-Key": public.json()["api_key"], "Origin": "https://a.example"}
    for headers, status in ((browser, 403), ({}, 401)):
        assert _patch(api, headers, ("P1", {"price": 1})).status_code == status
        assert api.post(f"{PRODUCTS}/delete", headers=headers, json={"product_ids": ["P1"]}).status_code == status


def test_both_wait_for_a_rebuild(cluster, api, key) -> None:  # noqa: F811
    _load(api, key, _sofa(price=1.0))
    account_id = api.get("/v1/account", headers=key).json()["account_id"]
    assert catalog.rebuilds.acquire(account_id, "another-process", "rebuild", 60)
    refused = (
        _patch(api, key, ("P1", {"price": 2})),
        api.post(f"{PRODUCTS}/delete", headers=key, json={"product_ids": ["P1"]}),
    )
    assert [(r.status_code, r.headers["Retry-After"]) for r in refused] == [(409, "5")] * 2
    assert _docs(cluster)["P1"]["attributes"] == {"price": 1.0}


def test_a_cluster_failure_is_a_503(cluster, api, key) -> None:  # noqa: F811
    _load(api, key, _sofa(price=1.0))
    cluster.fail = True
    assert _patch(api, key, ("P1", {"price": 2})).status_code == 503
    assert api.post(f"{PRODUCTS}/delete", headers=key, json={"product_ids": ["P1"]}).status_code == 503
