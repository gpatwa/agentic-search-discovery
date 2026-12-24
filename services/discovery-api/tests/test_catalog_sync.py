"""Full catalogue sync: a second index filled in batches and swapped in on commit."""

# ruff: noqa: F811 - pytest fixtures are imported, then used as arguments
from __future__ import annotations

import sqlite3

import httpx
import pytest
from tests.test_catalog_api import FakeEmbedder, _product, _sign_up, api, cluster, model  # noqa: F401 - fixtures

from app.accounts.orphans import orphan_sweep_job
from app.accounts.rebuilds import SqliteRebuildStore
from app.accounts.store import product_index_for
from app.accounts.syncs import Change, SyncOpen, merge_change
from app.engine.errors import EngineUnavailable
from app.opensearch.products import product_mapping
from app.routes import catalog

PRODUCTS = "/v1/catalog/products"
SYNCS = "/v1/catalog/syncs"


class Shop:
    """One signed-up account and short names for what the tests do to it."""

    def __init__(self, api, cluster) -> None:
        account = _sign_up(api, "Acme")
        self.api, self.cluster = api, cluster
        self.account_id = account["account_id"]
        self.key = {"X-API-Key": account["api_key"]}
        self.alias = product_index_for(self.account_id)

    def put(self, *products: dict):
        answer = self.api.put(PRODUCTS, headers=self.key, json={"products": list(products)})
        assert answer.status_code == 200, answer.text
        return answer.json()

    def patch(self, pid: str, **attributes):
        body = {"updates": [{"product_id": pid, "attributes": attributes}]}
        return self.api.patch(PRODUCTS, headers=self.key, json=body)

    def delete(self, *ids: str):
        return self.api.post(f"{PRODUCTS}/delete", headers=self.key, json={"product_ids": list(ids)})

    def start(self) -> str:
        answer = self.api.post(SYNCS, headers=self.key)
        assert answer.status_code == 201, answer.text
        return answer.json()["sync_id"]

    def batch(self, sync_id: str, *products: dict) -> httpx.Response:
        return self.api.put(f"{SYNCS}/{sync_id}/products", headers=self.key, json={"products": list(products)})

    def send(self, sync_id: str, *products: dict) -> dict:
        answer = self.batch(sync_id, *products)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def commit(self, sync_id: str, confirm: bool | None = None) -> httpx.Response:
        body = None if confirm is None else {"confirm_large_removal": confirm}
        return self.api.post(f"{SYNCS}/{sync_id}/commit", headers=self.key, json=body)

    def committed(self, sync_id: str, confirm: bool | None = None) -> dict:
        """Commit and return the finished sync (jobs run inline in tests)."""
        answer = self.commit(sync_id, confirm)
        assert answer.status_code == 202, answer.text
        return self.get(sync_id)

    def cancel(self, sync_id: str) -> httpx.Response:
        return self.api.post(f"{SYNCS}/{sync_id}/cancel", headers=self.key)

    def get(self, sync_id: str) -> dict:
        answer = self.api.get(f"{SYNCS}/{sync_id}", headers=self.key)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def live(self) -> dict:
        return self.cluster.docs(self.alias)

    def staging(self, sync_id: str) -> str:
        return catalog.syncs.get(self.account_id, sync_id).index_name

    def found(self, query: str = "sofa") -> list[str]:
        answer = self.api.post("/v1/catalog/search", headers=self.key, json={"query": query, "page_size": 50})
        return sorted(hit["product_id"] for hit in answer.json()["results"])


@pytest.fixture
def shop(cluster, api) -> Shop:
    return Shop(api, cluster)


def _sofa(pid: str, title: str = "red sofa", **attributes) -> dict:
    return {**_product(pid, title), "attributes": attributes}


def _ten(shop: Shop, **attributes) -> list[dict]:
    products = [_sofa(f"P{i}", **attributes) for i in range(10)]
    shop.put(*products)
    return products


def _hold_jobs(monkeypatch) -> None:
    """Commit jobs stay queued, as with a busy worker."""
    monkeypatch.setattr(catalog.rebuild_runner, "start", lambda job: None)


def _sql(backend, sql: str, *params: object) -> None:
    backend.database().execute(sql, params)


def _idle(backend, sync_id: str, seconds: float = 90_000) -> None:
    sql = "UPDATE catalog_syncs SET last_activity_at = last_activity_at - ? WHERE sync_id = ?"
    _sql(backend, sql, seconds, sync_id)


# The whole path ----------------------------------------------------------------------------------------------------

def test_a_sync_replaces_the_catalogue_and_may_change_an_attributes_type(shop, cluster) -> None:
    _ten(shop, price="cheap")
    old = cluster.resolve(shop.alias)
    started = shop.api.post(SYNCS, headers=shop.key).json()
    sync_id = started["sync_id"]
    assert sync_id.startswith("sy-") and len(sync_id) == 15
    assert (started["status"], started["products"], started["job"], started["result"]) == ("open", 0, None, None)
    staging = shop.staging(sync_id)
    assert staging.startswith(shop.alias + "-") and staging not in cluster.aliases.values()

    new = [_sofa(f"P{i}", "blue sofa", price=10 + i) for i in range(1, 11)]  # P0 is gone, P10 is new
    assert shop.send(sync_id, *new[:5]) == {"received": 5, "accepted": 5, "failed": [], "vectors": False}
    shop.send(sync_id, *new[5:])
    assert shop.get(sync_id)["products"] == 10
    assert shop.found("red") == [f"P{i}" for i in range(10)]  # shoppers still see the old catalogue
    assert shop.found("blue") == []

    answer = shop.commit(sync_id)
    assert answer.status_code == 202
    assert answer.json()["status"] == "committing" and answer.json()["job"]["sync_id"] == sync_id
    done = shop.get(sync_id)
    assert (done["status"], done["products"], done["problem"]) == ("succeeded", 10, None)
    assert done["job"]["status"] == "succeeded" and done["job"]["reused_vectors"] is None and done["finished_at"]
    assert done["result"] == {
        "products": 10, "removed": 1, "kept_live": 0, "changes_applied": 0, "changes_refused": 0,
    }
    assert cluster.resolve(shop.alias) == staging and old not in cluster.indexes and list(cluster.indexes) == [staging]
    assert shop.found("blue") == sorted(f"P{i}" for i in range(1, 11))
    assert cluster.attribute_types[staging]["price"] == "double"
    assert shop.api.get(SYNCS, headers=shop.key).json()["syncs"] == [done]


@pytest.mark.parametrize("kept, refused", [(8, False), (7, True)])
def test_removing_more_than_a_fifth_must_be_confirmed(shop, cluster, kept, refused) -> None:
    products = _ten(shop)
    live = cluster.resolve(shop.alias)
    sync_id = shop.start()
    shop.send(sync_id, *products[:kept])
    done = shop.committed(sync_id)
    if not refused:
        assert done["status"] == "succeeded" and len(shop.live()) == 8
        return
    assert done["status"] == "open" and done["job"]["status"] == "failed"
    assert done["problem"]["code"] == "removal_limit"
    assert (done["problem"]["would_remove"], done["problem"]["live_products"]) == (3, 10)
    assert "3 of 10" in done["job"]["error"]
    assert cluster.resolve(shop.alias) == live and len(shop.live()) == 10 and shop.staging(sync_id) in cluster.indexes
    done = shop.committed(sync_id, confirm=True)
    assert done["status"] == "succeeded" and done["problem"] is None and done["result"]["removed"] == 3
    assert len(shop.live()) == 7


def test_replaced_ids_count_as_removed_even_when_the_totals_match(shop) -> None:
    _ten(shop)
    sync_id = shop.start()
    shop.send(sync_id, *[_sofa(f"N{i}") for i in range(10)])
    assert shop.committed(sync_id)["problem"]["would_remove"] == 10


def test_removals_are_counted_over_every_page_of_ids(shop, monkeypatch) -> None:
    from app.routes import sync_commit

    monkeypatch.setattr(sync_commit, "ID_PAGE", 3)
    products = _ten(shop)
    sync_id = shop.start()
    shop.send(sync_id, *products[::2])
    assert shop.committed(sync_id)["problem"]["would_remove"] == 5


def test_a_sync_with_no_products_cannot_be_committed(shop, cluster) -> None:
    _ten(shop)
    sync_id = shop.start()
    for confirm in (None, True):
        refused = shop.commit(sync_id, confirm)
        assert refused.status_code == 409 and refused.json()["detail"] == "the sync holds no products"
    assert shop.get(sync_id)["job"] is None and len(shop.live()) == 10


def test_the_first_load_can_be_a_sync(shop, cluster) -> None:
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1"))
    assert shop.found() == []
    assert shop.committed(sync_id)["status"] == "succeeded"
    assert shop.found() == ["P1"] and cluster.resolve(shop.alias) != shop.alias


def test_a_plain_index_from_before_aliases_is_replaced(shop, cluster) -> None:
    cluster.indexes[shop.alias] = {}
    cluster.mappings[shop.alias] = product_mapping(None)["mappings"]
    shop.put(_sofa("P1"))
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1", "blue sofa"))
    assert shop.committed(sync_id)["status"] == "succeeded"
    assert shop.alias not in cluster.indexes and cluster.aliases[shop.alias] == shop.staging(sync_id)
    assert shop.found("blue") == ["P1"]


# Direct writes while a sync is open ----------------------------------------------------------------------------------

def test_direct_writes_go_to_the_live_index_and_are_carried_over(shop, cluster) -> None:
    shop.put(*[_sofa(f"P{i}", price=1) for i in range(8)])
    sync_id = shop.start()
    staging = shop.staging(sync_id)
    shop.put(_sofa("P0", "put then sent", price=2))
    assert cluster.indexes[staging] == {}  # never to staging
    shop.send(sync_id, *[_sofa(f"P{i}", "synced sofa", price=1, colour="red") for i in range(7)])
    shop.put(_sofa("P1", "sent then put", price=3))
    assert shop.patch("P2", price=9, fresh=True).json()["accepted"] == 1
    assert shop.delete("P2").json()["deleted"] == 1  # patched then deleted
    shop.delete("P3")
    shop.put(_sofa("P3", "deleted then put", price=4))
    shop.patch("P4", price=5)
    shop.patch("P4", on_sale=True)
    assert shop.patch("P7", price=8).json()["accepted"] == 1  # the sync does not have P7
    shop.put(_sofa("P8", "new and direct", price=6))
    assert shop.api.delete(f"{PRODUCTS}/P5", headers=shop.key).status_code == 204

    done = shop.committed(sync_id)
    assert done["status"] == "succeeded", done
    live = shop.live()
    assert sorted(live) == ["P0", "P1", "P3", "P4", "P6", "P8"]
    assert [live[p]["title"] for p in ("P0", "P1", "P3", "P8")] == [
        "put then sent", "sent then put", "deleted then put", "new and direct",
    ]
    # A patch carries only the patched attributes; the rest is the sync's version.
    assert live["P4"]["title"] == "synced sofa"
    assert live["P4"]["attributes"] == {"price": 5, "on_sale": True, "colour": "red"}
    assert done["result"]["changes_applied"] == 7 and done["result"]["removed"] == 1  # P7


def test_a_removed_attribute_is_removed_from_the_sync_too(shop) -> None:
    shop.put(_sofa("P1", price=1, sale="yes"))
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1", price=1, sale="yes"))
    shop.patch("P1", sale=None)
    assert shop.committed(sync_id)["status"] == "succeeded"
    assert shop.live()["P1"]["attributes"] == {"price": 1}


def test_a_delete_of_a_product_only_the_sync_has_still_counts(shop) -> None:
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1"), _sofa("P2"))
    assert shop.delete("P2").json()["not_found"] == ["P2"]  # no live index at all yet
    assert shop.api.delete(f"{PRODUCTS}/P1", headers=shop.key).status_code == 404
    shop.send(sync_id, _sofa("P3"))
    assert shop.committed(sync_id)["status"] == "succeeded"
    assert sorted(shop.live()) == ["P3"]


def test_a_refused_live_write_is_not_recorded(shop) -> None:
    shop.put(_sofa("P1", price=1), _sofa("P2", price=1))
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1", "synced sofa", price=1), _sofa("P2", price=1))
    assert shop.put(_sofa("P1", "bad", price="a lot"))["failed"] == ["P1"]
    assert shop.patch("P2", price="a lot").json()["failed"][0]["reason"] == "type_conflict"
    assert catalog.syncs.changes(sync_id) == []


def test_a_carried_write_the_new_types_refuse_is_counted(shop) -> None:
    shop.put(_sofa("P1", price="cheap"))
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1", "synced sofa", price=5))
    shop.patch("P1", price="dear")
    done = shop.committed(sync_id)
    assert done["status"] == "succeeded"
    assert (done["result"]["changes_applied"], done["result"]["changes_refused"]) == (0, 1)
    assert shop.live()["P1"]["attributes"] == {"price": 5}


def test_a_write_that_cannot_be_recorded_is_a_503(shop, monkeypatch) -> None:
    shop.start()

    def broken(*args: object) -> None:
        raise RuntimeError("database away")

    monkeypatch.setattr(catalog.syncs, "record", broken)
    answer = shop.api.put(PRODUCTS, headers=shop.key, json={"products": [_sofa("P1")]})
    assert answer.status_code == 503 and "send it again" in answer.json()["detail"]


# Refused products --------------------------------------------------------------------------------------------------

def test_a_refused_product_keeps_its_live_version(shop) -> None:
    shop.put(_sofa("P1", price=1), _sofa("P2", "old sofa", price=2))
    sync_id = shop.start()
    answer = shop.send(sync_id, _sofa("P1", price=1), _sofa("P2", "new sofa", price="two"))
    assert answer["failed"] == ["P2"] and answer["accepted"] == 1
    done = shop.committed(sync_id)
    assert done["status"] == "succeeded" and done["result"]["kept_live"] == 1 and done["result"]["removed"] == 0
    assert shop.live()["P2"]["title"] == "old sofa"


def test_a_refused_product_sent_again_is_the_syncs_version(shop) -> None:
    shop.put(_sofa("P1", price=1), _sofa("P2", "old sofa", price=2))
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1", price=1), _sofa("P2", "new sofa", price="two"))
    shop.send(sync_id, _sofa("P2", "new sofa", price=3))
    assert catalog.syncs.changes(sync_id) == []
    done = shop.committed(sync_id)
    assert done["result"]["kept_live"] == 0 and shop.live()["P2"]["title"] == "new sofa"


def test_a_patched_and_refused_product_keeps_its_patched_live_version(shop) -> None:
    shop.put(_sofa("P1", price=1), _sofa("P2", "old sofa", price=2))
    sync_id = shop.start()
    shop.patch("P2", price=7)
    shop.send(sync_id, _sofa("P1", price=1), _sofa("P2", "new sofa", price="two"))
    done = shop.committed(sync_id)
    assert done["result"]["kept_live"] == 1
    assert (shop.live()["P2"]["title"], shop.live()["P2"]["attributes"]) == ("old sofa", {"price": 7})


def test_a_second_commit_gives_the_same_result(shop) -> None:
    _ten(shop, price=1)
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P0", price=1), _sofa("P1", "synced", price=1), _sofa("P2", price="two"))
    shop.patch("P1", price=2)
    shop.delete("P0")
    refused = shop.committed(sync_id)
    assert refused["problem"]["code"] == "removal_limit" and refused["result"] is None
    done = shop.committed(sync_id, confirm=True)
    assert done["result"] == {"products": 2, "removed": 7, "kept_live": 1, "changes_applied": 2, "changes_refused": 0}
    assert sorted(shop.live()) == ["P1", "P2"] and shop.live()["P1"]["attributes"] == {"price": 2}


def test_how_changes_to_one_product_merge() -> None:
    def merged(*kinds: tuple) -> tuple:
        held = None
        for kind in kinds:
            held = merge_change(held, Change("P", kind[0], tuple(kind[1:])))
        return (held.kind, held.keys)

    assert merged(("keys", "a"), ("keys", "b")) == ("keys", ("a", "b"))
    assert merged(("full",), ("keys", "a")) == merged(("keys", "a"), ("full",)) == ("full", ())
    assert merged(("full",), ("keep",)) == ("full", ())
    assert merged(("keep",), ("full",)) == ("full", ())
    assert merged(("keep",), ("keys", "a")) == ("full", ())
    assert merged(("keys", "a"), ("keep",)) == ("keys_keep", ("a",))
    assert merged(("keys", "a"), ("keep",), ("keys", "b")) == ("keys_keep", ("a", "b"))
    assert merged(("keep",), ("keep",)) == ("keep", ())


# Vectors -----------------------------------------------------------------------------------------------------------

def test_unchanged_text_keeps_its_vector_and_only_the_rest_call_the_model(cluster, model, shop) -> None:
    shop.put(_sofa("P1", price=1), _sofa("P2"), _sofa("P3"))
    vector = shop.live()["P1"]["embedding"]
    sync_id = shop.start()
    before = model.documents_embedded
    assert shop.send(sync_id, _sofa("P1", price=2), _sofa("P2"), _sofa("P3"))["vectors"] is True
    assert model.documents_embedded == before
    shop.send(sync_id, _sofa("P3", "blue sofa"))
    assert model.documents_embedded == before + 1
    shop.put(_sofa("P2", "office chair"))  # embedded once by the direct write, then copied
    assert shop.committed(sync_id)["status"] == "succeeded"
    assert model.documents_embedded == before + 2
    assert shop.live()["P1"]["embedding"] == vector and shop.live()["P1"]["attributes"] == {"price": 2}


def test_a_changed_model_embeds_everything(cluster, model, shop, monkeypatch) -> None:
    shop.put(_sofa("P1"), _sofa("P2"))
    other = FakeEmbedder()
    other.model_version = "fake-model-v2-d8"
    monkeypatch.setattr(catalog, "embedder", other)
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1"), _sofa("P2"))
    assert other.documents_embedded == 2


def test_live_vectors_that_cannot_be_read_are_embedded(cluster, model, shop, monkeypatch) -> None:
    shop.put(_sofa("P1"))
    sync_id = shop.start()

    def down(*args: object) -> dict:
        raise EngineUnavailable("down")

    monkeypatch.setattr(catalog.engine, "stored_products", down)
    before = model.documents_embedded
    assert shop.send(sync_id, _sofa("P1"))["accepted"] == 1
    assert model.documents_embedded == before + 1


# Exclusion ---------------------------------------------------------------------------------------------------------

def test_only_one_sync_is_open(shop) -> None:
    sync_id = shop.start()
    again = shop.api.post(SYNCS, headers=shop.key)
    assert again.status_code == 409 and again.json()["sync"]["sync_id"] == sync_id
    assert len(shop.cluster.indexes) == 1
    with pytest.raises(SyncOpen):
        catalog.syncs.create(shop.account_id, "another")


def test_no_rebuild_while_a_sync_is_open(cluster, model, shop) -> None:
    shop.put(_sofa("P1"))
    live = cluster.resolve(shop.alias)
    sync_id = shop.start()
    profile = {"vector_profile": "exact"}
    for refused in (
        shop.api.post("/v1/catalog/reindex", headers=shop.key),
        shop.api.put("/v1/account/vector-profile", headers=shop.key, json=profile),
    ):
        assert refused.status_code == 409 and sync_id in refused.json()["detail"]
    assert shop.api.get("/v1/account", headers=shop.key).json()["vector_profile"] == "accurate"
    job = catalog.rebuild_runner.submit(shop.account_id, "exact")  # a request that raced the sync's start
    ended = catalog.rebuilds.get(shop.account_id, job.job_id)
    assert ended.status == "failed" and "sync is open" in ended.error
    assert cluster.resolve(shop.alias) == live and shop.staging(sync_id) in cluster.indexes


def test_no_sync_while_a_rebuild_is_active(cluster, shop) -> None:
    job = catalog.rebuilds.create(shop.account_id, "accurate")
    refused = shop.api.post(SYNCS, headers=shop.key)
    assert refused.status_code == 409 and refused.json()["job"]["job_id"] == job.job_id
    assert cluster.indexes == {}


# Cancel and expiry -------------------------------------------------------------------------------------------------

def test_cancel_in_every_state(shop, cluster, backend, monkeypatch) -> None:
    shop.put(_sofa("P1"))
    live = dict(shop.live())
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P2"))
    staging = shop.staging(sync_id)
    for _ in range(2):
        cancelled = shop.cancel(sync_id)
        assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert staging not in cluster.indexes and shop.live() == live
    assert shop.batch(sync_id, _sofa("P2")).status_code == 409 and shop.commit(sync_id).status_code == 409

    done = shop.start()
    shop.send(done, _sofa("P1"))
    shop.committed(done)
    refused = shop.cancel(done)
    assert refused.status_code == 409 and "succeeded" in refused.json()["detail"]
    assert shop.batch(done, _sofa("P1")).status_code == 409

    old = shop.start()
    _idle(backend, old)
    shop.start()
    assert shop.cancel(old).status_code == 409 and shop.get(old)["status"] == "expired"


def test_a_committing_sync_takes_nothing_until_its_job_ends(shop, monkeypatch) -> None:
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1"))
    with monkeypatch.context() as held:
        _hold_jobs(held)
        job_id = shop.commit(sync_id).json()["job"]["job_id"]
        assert shop.get(sync_id)["status"] == "committing" and shop.get(sync_id)["products"] is None
        refused = shop.cancel(sync_id)
        assert refused.status_code == 409 and f"/rebuilds/{job_id}/cancel" in refused.json()["detail"]
        assert shop.batch(sync_id, _sofa("P2")).status_code == 409
        assert shop.commit(sync_id).status_code == 409
        deletion = shop.api.request("DELETE", "/v1/account", headers=shop.key, json={"confirm": shop.account_id})
        assert deletion.status_code == 409
    assert shop.api.post(f"/v1/catalog/rebuilds/{job_id}/cancel", headers=shop.key).status_code == 200
    again = shop.get(sync_id)
    assert again["status"] == "open" and again["job"]["status"] == "cancelled" and again["products"] == 1
    assert shop.committed(sync_id)["status"] == "succeeded"


def test_a_job_cancelled_while_running_leaves_the_sync_open(shop, cluster, monkeypatch) -> None:
    products = _ten(shop)
    sync_id = shop.start()
    shop.send(sync_id, *products)
    real = catalog.engine.product_ids

    def cancel_then_list(*args):  # type: ignore[no-untyped-def]
        catalog.rebuilds.request_cancel(shop.account_id, catalog.rebuilds.active(shop.account_id).job_id)
        return real(*args)

    with monkeypatch.context() as cancelling:
        cancelling.setattr(catalog.engine, "product_ids", cancel_then_list)
        done = shop.committed(sync_id)
    assert (done["status"], done["job"]["status"]) == ("open", "cancelled")
    assert shop.staging(sync_id) in cluster.indexes
    assert shop.committed(sync_id)["status"] == "succeeded"


def test_a_commit_whose_process_died_is_open_again(shop, backend, monkeypatch) -> None:
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1"))
    with monkeypatch.context() as dead:
        _hold_jobs(dead)
        shop.commit(sync_id)
    _sql(backend, "UPDATE rebuild_jobs SET created_at = 0, owner_id = 'gone'")
    again = shop.get(sync_id)
    assert (again["status"], again["job"]["status"], again["job"]["error"]) == ("open", "failed", "interrupted")
    assert shop.committed(sync_id)["status"] == "succeeded"


def test_a_crash_after_the_swap_is_recorded_on_the_next_look(shop, monkeypatch) -> None:
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1"))
    real = catalog.syncs.finish
    calls = []

    def die_once(*args):  # type: ignore[no-untyped-def]
        calls.append(args)
        if len(calls) == 1:
            raise RuntimeError("process died")
        return real(*args)

    monkeypatch.setattr(catalog.syncs, "finish", die_once)
    assert shop.commit(sync_id).status_code == 202
    assert catalog.rebuilds.last_swap(shop.account_id) == 0.0
    done = shop.get(sync_id)
    assert (done["status"], done["job"]["status"], done["result"]["products"]) == ("succeeded", "succeeded", 1)
    assert catalog.rebuilds.last_swap(shop.account_id) > 0  # other processes drop their caches


def test_a_failed_swap_keeps_the_staging_index(shop, cluster, monkeypatch) -> None:
    shop.put(_sofa("P1"))
    live = cluster.resolve(shop.alias)
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1", "blue sofa"))

    def refuse(*args: object) -> None:
        raise EngineUnavailable("no")

    with monkeypatch.context() as broken:
        broken.setattr(catalog.engine, "swap_index", refuse)
        done = shop.committed(sync_id)
    assert (done["status"], done["job"]["status"]) == ("open", "failed")
    assert cluster.resolve(shop.alias) == live and shop.staging(sync_id) in cluster.indexes
    assert shop.committed(sync_id)["status"] == "succeeded" and shop.found("blue") == ["P1"]


def test_a_batch_never_recreates_a_staging_index_that_is_gone(shop, cluster) -> None:
    sync_id = shop.start()
    staging = shop.staging(sync_id)
    del cluster.indexes[staging]
    assert shop.batch(sync_id, _sofa("P1")).status_code == 409
    assert staging not in cluster.indexes
    assert shop.cancel(sync_id).status_code == 200


def _sweep(backend):  # type: ignore[no-untyped-def]
    return orphan_sweep_job(
        backend.accounts(), catalog.rebuilds, catalog.engine, 86400, 0, stale_after_seconds=180, syncs=catalog.syncs,
    )


def test_the_sweep_and_the_rebuild_clean_up_leave_an_open_sync_alone(shop, cluster, backend) -> None:
    sync_id = shop.start()
    staging = shop.staging(sync_id)
    orphan = f"{shop.alias}-{'1' * 20}"
    cluster.indexes[orphan] = {}
    cluster.created[staging] = cluster.created[orphan] = 0.0
    assert _sweep(backend).run(shop.account_id, lambda: None).result == {"deleted": 1}
    assert staging in cluster.indexes and orphan not in cluster.indexes
    cluster.indexes[orphan] = {}
    job = catalog.rebuilds.create(shop.account_id, "accurate")
    catalog.clean_rebuild(job)
    assert staging in cluster.indexes and orphan not in cluster.indexes


def test_the_sweep_expires_an_idle_sync_unless_something_is_using_it(shop, cluster, backend) -> None:
    sync_id = shop.start()
    staging = shop.staging(sync_id)
    _idle(backend, sync_id, 3600)
    _sweep(backend).run(shop.account_id, lambda: None)
    assert shop.get(sync_id)["status"] == "open"
    _idle(backend, sync_id)
    assert catalog.rebuilds.acquire(f"{shop.account_id}:sync", "a-batch", "sync", 60)
    _sweep(backend).run(shop.account_id, lambda: None)
    assert shop.get(sync_id)["status"] == "open" and staging in cluster.indexes
    catalog.rebuilds.release(f"{shop.account_id}:sync", "a-batch")
    _sweep(backend).run(shop.account_id, lambda: None)
    assert shop.get(sync_id)["status"] == "expired" and staging not in cluster.indexes


def test_starting_a_sync_expires_an_idle_one(shop, cluster, backend) -> None:
    old = shop.start()
    staging = shop.staging(old)
    _idle(backend, old)
    new = shop.start()
    assert new != old and shop.get(old)["status"] == "expired" and staging not in cluster.indexes


# Access, quota, deletion, leases -------------------------------------------------------------------------------------

def _routes(sync_id: str) -> list[tuple[str, str]]:
    one = f"{SYNCS}/{sync_id}"
    return [("GET", one), ("PUT", f"{one}/products"), ("POST", f"{one}/commit"), ("POST", f"{one}/cancel")]


def test_another_account_and_public_keys_are_refused(shop, api) -> None:
    sync_id = shop.start()
    other = {"X-API-Key": _sign_up(api, "Other")["api_key"]}
    made = api.post("/v1/account/keys", headers=shop.key, json={"kind": "public", "allowed_origins": ["https://a.ex"]})
    browser = {"X-API-Key": made.json()["api_key"], "Origin": "https://a.ex"}
    body = {"products": [_sofa("P1")]}
    for method, path in _routes(sync_id):
        sent = {"json": body} if method == "PUT" else {}
        assert api.request(method, path, headers=other, **sent).status_code == 404, path
        assert api.request(method, path, headers=browser, **sent).status_code == 403, path
    assert api.get(SYNCS, headers=other).json() == {"syncs": []}
    assert api.post(SYNCS, headers=browser).status_code == 403 and api.get(SYNCS).status_code == 401
    assert shop.get(sync_id)["status"] == "open"


def test_the_free_plan_caps_a_sync(shop, backend, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "usage", backend.usage())
    monkeypatch.setattr(catalog, "free_max_products", 2)
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1"), _sofa("P2"))
    shop.send(sync_id, _sofa("P2"))  # an update does not count
    refused = shop.batch(sync_id, _sofa("P3"))
    assert refused.status_code == 409 and refused.json()["code"] == "quota_exceeded"
    shop.put(_sofa("P9"))  # carried into the sync at commit, which would then be over the cap
    done = shop.committed(sync_id)
    assert done["status"] == "open" and done["problem"]["code"] == "quota_exceeded"


def test_deleting_the_account_removes_an_open_sync(shop, cluster, backend) -> None:
    shop.put(_sofa("P1"))
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1"))
    shop.delete("P1")
    before = backend.counts(shop.account_id)
    assert before["catalog_syncs"] == 1 and before["catalog_sync_changes"] == 1
    lease = f"{shop.account_id}:sync"

    def delete() -> httpx.Response:
        return shop.api.request("DELETE", "/v1/account", headers=shop.key, json={"confirm": shop.account_id})

    assert catalog.rebuilds.acquire(lease, "a-batch", "sync", 60)
    assert delete().status_code == 409 and len(cluster.indexes) == 2
    catalog.rebuilds.release(lease, "a-batch")
    assert delete().status_code == 200
    assert cluster.indexes == {} and set(backend.counts(shop.account_id).values()) == {0}
    assert backend.query("SELECT COUNT(*) FROM account_leases") == [(0,)]


def test_a_held_sync_lease_answers_409_and_does_not_block_writes(shop) -> None:
    sync_id = shop.start()
    shop.send(sync_id, _sofa("P1"))
    assert catalog.rebuilds.acquire(f"{shop.account_id}:sync", "another", "sync", 60)
    for refused in (shop.batch(sync_id, _sofa("P2")), shop.commit(sync_id), shop.cancel(sync_id)):
        assert (refused.status_code, refused.headers["Retry-After"]) == (409, "1")
    shop.put(_sofa("P3"))
    assert shop.get(sync_id)["status"] == "open"


# The store ---------------------------------------------------------------------------------------------------------

def test_the_store_keeps_fifty_syncs_and_drops_changes_when_one_ends(backend) -> None:
    account_id = backend.accounts().create_account("Acme").account.account_id
    store = backend.syncs()
    for number in range(55):
        sync = store.create(account_id, f"index-{number}")
        store.record(account_id, sync.sync_id, [Change("P1", "full")])
        assert store.finish(sync.sync_id, "cancelled") and not store.finish(sync.sync_id, "expired")
        store.record(account_id, sync.sync_id, [Change("P2", "full")])  # too late: ignored
        assert store.changes(sync.sync_id) == []
    listed = store.list(account_id, 100)
    assert len(listed) == 50 and listed[0].index_name == "index-54"


def test_no_sync_for_an_account_that_is_gone(backend) -> None:
    store = backend.syncs()
    backend.accounts()
    backend.storage.guard()
    with pytest.raises(LookupError):
        store.create("acct-gone", "index")


def test_a_sqlite_file_from_before_syncs_gets_the_job_column(tmp_path) -> None:
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE rebuild_jobs (
                job_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, vector_profile TEXT NOT NULL, status TEXT NOT NULL,
                documents_total INTEGER, documents_done INTEGER NOT NULL DEFAULT 0, reused_vectors INTEGER, error TEXT,
                created_at REAL NOT NULL, started_at REAL, finished_at REAL, heartbeat_at REAL NOT NULL,
                owner_id TEXT, cancel_requested_at REAL, swap_started_at REAL
            );
            INSERT INTO rebuild_jobs (job_id, account_id, vector_profile, status, created_at, heartbeat_at)
            VALUES ('rb-old', 'acct-1', 'accurate', 'succeeded', 1000, 1000);
            """
        )
    connection.close()
    store = SqliteRebuildStore(path)
    try:
        assert store.get("acct-1", "rb-old").sync_id is None
        job = store.create("acct-1", "accurate", sync_id="sy-1")
        assert store.latest_for_sync("acct-1", "sy-1").job_id == job.job_id
    finally:
        store.close()


def test_swapping_to_the_index_already_in_use_keeps_the_alias_and_the_index() -> None:
    from app.opensearch.products import swap_alias

    class Client:
        actions: list = []
        deleted: list = []

        def alias_targets(self, alias):
            return ["idx-1", "idx-0"]

        def update_aliases(self, actions):
            self.actions = actions

        def delete_index(self, name):
            self.deleted = [*self.deleted, name]

    client = Client()
    swap_alias(client, "idx", "idx-1")
    assert [action["remove"]["index"] for action in client.actions if "remove" in action] == ["idx-0"]
    assert client.deleted == ["idx-0"]
