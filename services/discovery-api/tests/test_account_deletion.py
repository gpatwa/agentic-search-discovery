"""Account deletion: the route, the purge, the exact-name index rules, busy cases, retry safety and the operator command."""

# ruff: noqa: F811 - pytest fixtures are imported, then used as arguments
from __future__ import annotations

import json
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient
from tests.test_catalog_api import (  # noqa: F401 - fixtures
    FakeCluster,
    _product,
    _sign_up,
    _sofa_catalogue,
    api,
    cluster,
    model,
    query_log,
)
from tests.test_signup_protection import KEYS, Jwks, _verifier

from app.accounts import SqliteRebuildStore, SqliteUsageStore, delete
from app.accounts.deletion import account_indexes, account_tables, purge_rows
from app.accounts.store import product_index_for
from app.merchandising.models import Condition, Pin, RewriteBody, RuleBody, SynonymBody
from app.opensearch import client as client_module
from app.opensearch.client import OpenSearchClient
from app.routes import catalog

DATED = "20260101000000000000"


def _signed_up(api: TestClient) -> tuple[dict, dict]:
    account = _sign_up(api, "Acme")
    return account, {"X-API-Key": account["api_key"]}


def _remove(api: TestClient, key: dict, confirm: str | None, *, body: bool = True) -> httpx.Response:
    return api.request("DELETE", "/v1/account", headers=key, **({"json": {"confirm": confirm}} if body else {}))


def _rows(db_path, account_id: str) -> dict[str, int]:
    db = sqlite3.connect(db_path)
    return {t: db.execute(f'SELECT COUNT(*) FROM "{t}" WHERE account_id = ?', (account_id,)).fetchone()[0]
            for t in account_tables(db)}


def _seed(api, key, account, tmp_path) -> None:
    """Rows in every table: products (index), rules, synonyms, rewrites, query log, a rebuild job, an extra key."""
    _sofa_catalogue(api, key)
    found = api.post("/v1/catalog/search", headers=key, json={"query": "sofa"})
    assert found.status_code == 200
    from datetime import datetime, timezone

    event = {
        "action_name": "click", "query_id": found.json()["query_id"], "timestamp": datetime.now(timezone.utc).isoformat(),
        "event_attributes": {"object": {"object_id": found.json()["results"][0]["product_id"]}},
    }
    assert api.post("/v1/catalog/events", headers=key, json={"events": [event]}).json()["accepted"] == 1
    aid = account["account_id"]
    catalog.merchandising.create_synonyms(aid, SynonymBody(kind="two_way", terms=("sofa", "couch")))
    catalog.merchandising.create_rule(
        aid, RuleBody(name="r", condition=Condition(match="always"), pins=(Pin(product_id="P1", position=1),))
    )
    catalog.merchandising.add_rewrite(
        aid, RewriteBody(query="couch", rewrite="sofa"), status="approved", source="test", products_found=1,
        sample_product_ids=()
    )
    job = catalog.rebuilds.create(aid, "accurate")
    catalog.rebuilds.finish(job.job_id, ok=True, documents=1)
    assert api.post("/v1/account/keys", headers=key).status_code == 201
    usage = SqliteUsageStore(tmp_path / "accounts.db")  # a usage counter row for the month
    usage.record_search(aid)
    usage.record_events(aid, 2)
    usage.close()


def test_full_delete_removes_indexes_and_every_row_and_nothing_else(cluster, query_log, api, tmp_path) -> None:  # noqa: F811
    account, key = _signed_up(api)
    other, other_key = _signed_up(api)
    _seed(api, key, account, tmp_path)
    _sofa_catalogue(api, other_key)
    aid = account["account_id"]
    alias = product_index_for(aid)
    cluster.indexes[f"{alias}-{DATED}"] = {}  # an orphan from a killed rebuild
    cluster.indexes[alias + "-backup"] = {"x": {}}  # not ours to delete
    cluster.indexes[alias + "-123"] = {"x": {}}  # wrong digit count
    cluster.indexes[f"{alias}-{DATED}9"] = {"x": {}}  # 21 digits
    before = _rows(tmp_path / "accounts.db", aid)
    assert before["usage_counters"] == 1
    assert before["accounts"] == 1 and before["api_keys"] == 2 and before["query_log"] >= 1 and before["ubi_events"] == 1
    assert before["rebuild_jobs"] == 1 and before["merch_rules"] + before["synonym_sets"] + before["query_rewrites"] >= 2
    other_rows = _rows(tmp_path / "accounts.db", other["account_id"])

    response = _remove(api, key, aid)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["account_id"] == aid and body["deleted_indexes"] == 2
    assert body["deleted_rows"]["accounts"] == 1 and body["deleted_rows"]["api_keys"] == 2

    assert set(_rows(tmp_path / "accounts.db", aid).values()) == {0}
    assert alias not in cluster.indexes and f"{alias}-{DATED}" not in cluster.aliases.values()
    assert not [n for n in cluster.indexes if n.startswith(alias) and n not in (
        alias + "-backup", alias + "-123", f"{alias}-{DATED}9"
    )]
    assert {alias + "-backup", alias + "-123", f"{alias}-{DATED}9"} <= set(cluster.indexes)
    assert _rows(tmp_path / "accounts.db", other["account_id"]) == other_rows
    assert api.post("/v1/catalog/search", headers=other_key, json={"query": "sofa"}).json()["results"]
    for call in (
        lambda: api.get("/v1/account", headers=key),
        lambda: api.post("/v1/catalog/search", headers=key, json={"query": "sofa"}),
        lambda: api.put("/v1/catalog/products", headers=key, json={"products": [_product("P1", "x")]}),
        lambda: _remove(api, key, aid),
    ):
        assert call().status_code == 401


def test_a_legacy_plain_index_is_deleted_too(cluster, api, tmp_path) -> None:  # noqa: F811
    account, key = _signed_up(api)
    alias = product_index_for(account["account_id"])
    cluster.indexes[alias] = {"P1": {"title": "sofa"}}  # from before aliases: the index has the alias's name
    response = _remove(api, key, account["account_id"])
    assert response.status_code == 200 and response.json()["deleted_indexes"] == 1
    assert alias not in cluster.indexes


def test_caches_are_dropped(cluster, api) -> None:  # noqa: F811
    account, key = _signed_up(api)
    _sofa_catalogue(api, key)
    alias = product_index_for(account["account_id"])
    catalog._index_specs[alias] = None
    catalog._attribute_types[alias] = {}
    catalog._cached_swap[alias] = 1.0
    assert _remove(api, key, account["account_id"]).status_code == 200
    assert alias not in catalog._index_specs and alias not in catalog._attribute_types
    assert alias not in catalog._cached_swap and account["account_id"] not in catalog._account_locks


def test_confirm_mismatch_or_missing_is_422_and_deletes_nothing(cluster, api, tmp_path) -> None:  # noqa: F811
    account, key = _signed_up(api)
    _sofa_catalogue(api, key)
    for response in (
        _remove(api, key, "acct-wrong"), _remove(api, key, None, body=False),
        api.request("DELETE", "/v1/account", headers=key, json={"confirm": account["account_id"], "extra": 1}),
    ):
        assert response.status_code == 422
    assert _remove(api, key, "acct-wrong").json()["detail"] == "confirm must equal the account ID"
    assert _rows(tmp_path / "accounts.db", account["account_id"])["accounts"] == 1
    assert api.get("/v1/account", headers=key).json()["product_count"] == 3


def test_an_active_rebuild_means_409_with_the_job_and_nothing_deleted(cluster, api, tmp_path) -> None:  # noqa: F811
    account, key = _signed_up(api)
    _sofa_catalogue(api, key)
    job = catalog.rebuilds.create(account["account_id"], "exact")
    response = _remove(api, key, account["account_id"])
    assert response.status_code == 409
    assert response.headers["Retry-After"] == "5" and response.headers["X-Rebuild-Job"] == job.job_id
    assert api.get("/v1/account", headers=key).json()["product_count"] == 3
    assert catalog.rebuilds.holder_purpose(account["account_id"]) is None  # the delete lease was given back


def test_a_held_lease_means_409_and_other_holders_are_untouched(cluster, api, tmp_path) -> None:  # noqa: F811
    account, key = _signed_up(api)
    _sofa_catalogue(api, key)
    aid = account["account_id"]
    assert catalog.rebuilds.acquire(aid, "someone", "write", 60)
    response = _remove(api, key, aid)
    assert response.status_code == 409 and "X-Rebuild-Job" not in response.headers
    assert catalog.rebuilds.holder_purpose(aid) == "write"
    assert _rows(tmp_path / "accounts.db", aid)["accounts"] == 1


def test_writes_get_409_while_a_deletion_holds_the_lease(cluster, api) -> None:  # noqa: F811
    account, key = _signed_up(api)
    _sofa_catalogue(api, key)
    assert catalog.rebuilds.acquire(account["account_id"], "deleter", "delete", 60)
    response = api.put("/v1/catalog/products", headers=key, json={"products": [_product("P9", "x")]})
    assert response.status_code == 409 and response.headers["Retry-After"] == "1"
    assert api.delete("/v1/catalog/products/P1", headers=key).status_code == 409


def test_an_opensearch_failure_is_503_keeps_every_row_and_a_retry_works(cluster, query_log, api, tmp_path) -> None:  # noqa: F811
    account, key = _signed_up(api)
    _seed(api, key, account, tmp_path)
    aid = account["account_id"]
    before = _rows(tmp_path / "accounts.db", aid)
    cluster.fail = True
    assert _remove(api, key, aid).status_code == 503
    cluster.fail = False
    assert _rows(tmp_path / "accounts.db", aid) == before
    assert catalog.rebuilds.holder_purpose(aid) is None
    assert api.get("/v1/account", headers=key).status_code == 200
    assert _remove(api, key, aid).status_code == 200
    assert set(_rows(tmp_path / "accounts.db", aid).values()) == {0}


def test_a_rebuild_for_a_deleted_account_is_a_no_op(cluster, model, api) -> None:  # noqa: F811
    account, key = _signed_up(api)
    assert _remove(api, key, account["account_id"]).status_code == 200
    job = catalog.rebuilds.create(account["account_id"], "exact")
    catalog.rebuild_runner._work(job)
    assert catalog.rebuilds.get(account["account_id"], job.job_id).status == "succeeded"
    assert not cluster.indexes


def test_the_same_sign_in_can_sign_up_again(cluster, api, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(catalog, "signup_mode", "verified")
    monkeypatch.setattr(catalog, "signup_verifier", _verifier(Jwks(KEYS)))
    auth = {"Authorization": f"Bearer {KEYS.token(sub='owner-1')}"}
    first = api.post("/v1/accounts", json={"name": "Acme"}, headers=auth)
    assert first.status_code == 201
    assert api.post("/v1/accounts", json={"name": "Acme"}, headers=auth).status_code == 409
    key = {"X-API-Key": first.json()["api_key"]}
    assert _remove(api, key, first.json()["account_id"]).status_code == 200
    assert api.post("/v1/accounts", json={"name": "Acme"}, headers=auth).status_code == 201


# The helpers --------------------------------------------------------------------------------------------------------

def test_account_tables_finds_new_tables_and_purge_is_generic_and_idempotent(tmp_path) -> None:
    from app.accounts import SqliteAccountStore  # noqa: PLC0415

    path = tmp_path / "a.db"
    store = SqliteAccountStore(path)
    created = store.create_account("Acme")
    aid = created.account.account_id
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE exports (id INTEGER PRIMARY KEY, account_id TEXT NOT NULL, note TEXT)")
    db.execute("CREATE TABLE unrelated (id INTEGER, owner TEXT)")
    db.executemany("INSERT INTO exports (account_id, note) VALUES (?, ?)", [(aid, "x"), (aid, "y"), ("acct-other", "z")])
    db.commit()
    SqliteUsageStore(path).close()
    assert {"accounts", "api_keys", "exports", "usage_counters"} <= set(account_tables(db))
    assert "unrelated" not in account_tables(db)

    first = purge_rows(path, aid)
    assert first["exports"] == 2 and first["accounts"] == 1 and first["api_keys"] == 1
    assert db.execute("SELECT COUNT(*) FROM exports").fetchone()[0] == 1  # the other account's row stays
    assert set(purge_rows(path, aid).values()) == {0}


def test_account_indexes_matches_exact_names_only(cluster) -> None:  # noqa: F811
    client = catalog.client
    alias = "discovery-products-v2-acct-1"
    cluster.indexes.update({
        f"{alias}-{DATED}": {}, f"{alias}-backup": {}, f"{alias}-12": {}, f"{alias}-{DATED}-x": {},
        f"x{alias}-{DATED}": {}, "discovery-products-v2-acct-10-" + DATED: {},
    })
    assert account_indexes(client, alias) == [f"{alias}-{DATED}"]


# The operator command -----------------------------------------------------------------------------------------------

@pytest.fixture
def cli_env(cluster, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DISCOVERY_ACCOUNTS_DB", str(tmp_path / "accounts.db"))
    monkeypatch.setenv("DISCOVERY_SEARCH_BACKEND", "opensearch")
    monkeypatch.setenv("DISCOVERY_OPENSEARCH_URL", "http://fake:9200")
    monkeypatch.setattr(
        client_module, "OpenSearchClient",
        lambda url, **kw: OpenSearchClient(url, transport=httpx.MockTransport(cluster)),
    )


def test_the_command_refuses_without_confirm(cluster, api, cli_env, capsys) -> None:  # noqa: F811
    account, key = _signed_up(api)
    _sofa_catalogue(api, key)
    assert delete.main(["--account-id", account["account_id"]]) == 2
    assert "--confirm" in capsys.readouterr().out
    assert api.get("/v1/account", headers=key).status_code == 200


def test_the_command_deletes_with_confirm_and_is_idempotent(cluster, api, cli_env, capsys, tmp_path) -> None:  # noqa: F811
    account, key = _signed_up(api)
    _sofa_catalogue(api, key)
    aid = account["account_id"]
    cluster.indexes[f"{product_index_for(aid)}-{DATED}"] = {}
    assert delete.main(["--account-id", aid, "--confirm"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["account_id"] == aid and len(report["indexes"]) == 2 and report["account_row_found"] is True
    assert api.get("/v1/account", headers=key).status_code == 401
    assert delete.main(["--account-id", aid, "--confirm"]) == 0
    again = json.loads(capsys.readouterr().out)
    assert again["indexes"] == [] and again["account_row_found"] is False


def test_the_command_exit_codes_for_busy_and_failure(cluster, api, cli_env, capsys, tmp_path) -> None:  # noqa: F811
    account, key = _signed_up(api)
    aid = account["account_id"]
    leases = SqliteRebuildStore(tmp_path / "accounts.db")
    assert leases.acquire(aid, "someone", "write", 60)
    assert delete.main(["--account-id", aid, "--confirm"]) == 2
    leases.release(aid, "someone")
    cluster.fail = True
    assert delete.main(["--account-id", aid, "--confirm"]) == 1
    assert "nothing in the accounts database was changed" in capsys.readouterr().out
    cluster.fail = False
    assert api.get("/v1/account", headers=key).status_code == 200


def test_the_command_needs_the_opensearch_backend(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setenv("DISCOVERY_ACCOUNTS_DB", str(tmp_path / "a.db"))
    monkeypatch.delenv("DISCOVERY_SEARCH_BACKEND", raising=False)
    assert delete.main(["--account-id", "acct-x", "--confirm"]) == 2


def test_a_write_that_waited_through_a_deletion_does_not_recreate_the_index(cluster, api, monkeypatch) -> None:  # noqa: F811
    account, key = _signed_up(api)
    _sofa_catalogue(api, key)
    aid = account["account_id"]
    assert catalog.rebuilds.acquire(aid, "deleter", "delete", 60)
    real_sleep = catalog.time.sleep

    def the_deletion_finishes_meanwhile(seconds: float) -> None:
        catalog.rebuilds.release(aid, "deleter")
        catalog.delete_account(
            aid, db_path=catalog.accounts_db_path, client=catalog.client, leases=catalog.rebuilds, lease_seconds=60
        )
        monkeypatch.setattr(catalog.time, "sleep", real_sleep)

    monkeypatch.setattr(catalog.time, "sleep", the_deletion_finishes_meanwhile)
    response = api.put("/v1/catalog/products", headers=key, json={"products": [_product("P9", "x")]})
    assert response.status_code == 401
    index = product_index_for(aid)
    assert not any(name == index or name.startswith(index + "-") for name in cluster.indexes)
    assert catalog.rebuilds.holder_purpose(aid) is None


def test_late_inserts_for_a_deleted_account_are_dropped(cluster, query_log, api, tmp_path) -> None:  # noqa: F811
    from app.accounts.deletion import guard_account_tables

    account, key = _signed_up(api)
    other, other_key = _signed_up(api)
    aid = account["account_id"]
    guarded = guard_account_tables(tmp_path / "accounts.db")
    assert {"query_log", "ubi_events", "merch_rules", "synonym_sets", "query_rewrites", "rebuild_jobs"} <= set(guarded)
    assert _remove(api, key, aid).status_code == 200

    # A search, a synonym and a rebuild job that started before the deletion and write after it.
    catalog.merchandising.create_synonyms(aid, SynonymBody(kind="two_way", terms=("sofa", "couch")))
    with pytest.raises(LookupError):
        catalog.rebuilds.create(aid, "accurate")
    assert set(_rows(tmp_path / "accounts.db", aid).values()) == {0}

    catalog.merchandising.create_synonyms(other["account_id"], SynonymBody(kind="two_way", terms=("a", "b")))
    assert _rows(tmp_path / "accounts.db", other["account_id"])["synonym_sets"] == 1  # live accounts unaffected
