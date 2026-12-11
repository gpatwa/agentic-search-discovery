"""Plans, usage metering and free-plan limits: defaults, the 429 and 409 refusals, months, events, /v1/usage, the
operator command, the store migration and the settings."""

# ruff: noqa: F811 - pytest fixtures are imported, then used as arguments
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from tests.test_catalog_api import (  # noqa: F401 - fixtures
    FakeCluster,
    _product,
    _sign_up,
    api,
    cluster,
    query_log,
)

from app.accounts import SqliteAccountStore, SqliteUsageStore, plan
from app.config import DiscoverySettings, settings_from_env
from app.routes import catalog


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc))


@pytest.fixture
def metered(cluster, clock, tmp_path, monkeypatch) -> SqliteUsageStore:  # noqa: F811
    store = SqliteUsageStore(tmp_path / "accounts.db", clock=clock)
    monkeypatch.setattr(catalog, "usage", store)
    return store


def _account(api, name: str = "Acme") -> tuple[dict, dict]:
    account = _sign_up(api, name)
    return account, {"X-API-Key": account["api_key"]}


def _search(api, key, query: str = "sofa"):
    return api.post("/v1/catalog/search", headers=key, json={"query": query})


def _load(api, key, *ids: str):
    return api.put("/v1/catalog/products", headers=key, json={"products": [_product(i, f"sofa {i}") for i in ids]})


def test_defaults_are_unlimited_and_searches_are_still_counted(metered, api) -> None:
    account, key = _account(api)
    assert _load(api, key, *[f"P{i}" for i in range(20)]).status_code == 200
    for _ in range(5):
        assert _search(api, key).status_code == 200
    body = api.get("/v1/usage", headers=key).json()
    assert body["searches"] == 5 and body["products"] == 20 and body["plan"] == "free"
    assert body["limits"] == {"max_products": None, "max_searches_per_month": None}


def test_without_a_usage_store_nothing_is_metered_or_limited(cluster, api, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "free_max_searches_per_month", 1)
    monkeypatch.setattr(catalog, "free_max_products", 1)
    _, key = _account(api)
    assert _load(api, key, "P1", "P2").status_code == 200
    assert _search(api, key).status_code == 200 and _search(api, key).status_code == 200
    assert api.get("/v1/usage", headers=key).status_code == 503


def test_the_free_search_cap_answers_429_and_a_blocked_search_is_not_counted(metered, api, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "free_max_searches_per_month", 2)
    _, key = _account(api)
    _load(api, key, "P1")
    assert _search(api, key).status_code == 200 and _search(api, key).status_code == 200
    blocked = _search(api, key)
    assert blocked.status_code == 429
    body = blocked.json()
    assert body["code"] == "quota_exceeded" and body["limit"] == 2 and "monthly search limit" in body["detail"]
    assert body["resets_at"] == "2027-01-01T00:00:00+00:00"
    assert "Retry-After" not in blocked.headers
    assert _search(api, key).status_code == 429
    assert api.get("/v1/usage", headers=key).json()["searches"] == 2


def test_the_free_product_cap_answers_409_before_anything_is_written(metered, cluster, api, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "free_max_products", 3)
    account, key = _account(api)
    # Refused on a brand-new account: the index is not even created.
    refused = _load(api, key, "A", "B", "C", "D")
    assert refused.status_code == 409
    assert refused.json() == {
        "detail": "This load would take the account past the free plan's limit of 3 products.",
        "code": "quota_exceeded", "limit": 3,
    }
    assert not cluster.indexes
    assert _load(api, key, "A", "B", "C").status_code == 200
    # At the cap: a new product is refused and nothing changes; an update of an existing one is allowed.
    assert _load(api, key, "D").status_code == 409
    assert _load(api, key, "A", "A", "B").status_code == 200
    assert _load(api, key, "A", "D").status_code == 409
    assert api.get("/v1/account", headers=key).json()["product_count"] == 3
    assert api.get("/v1/usage", headers=key).json()["products"] == 3


def test_duplicate_ids_in_one_batch_count_once(metered, api, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "free_max_products", 2)
    _, key = _account(api)
    assert _load(api, key, "A", "A", "B", "B").status_code == 200


def test_an_opensearch_failure_during_the_product_check_is_503(metered, cluster, api, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "free_max_products", 2)
    _, key = _account(api)
    _load(api, key, "A")
    cluster.fail = True
    assert _load(api, key, "B").status_code == 503


def test_the_usage_plan_is_counted_but_never_capped(metered, api, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "free_max_searches_per_month", 1)
    monkeypatch.setattr(catalog, "free_max_products", 1)
    account, key = _account(api)
    catalog.store.set_plan(account["account_id"], "usage")
    assert _load(api, key, "A", "B", "C").status_code == 200
    for _ in range(4):
        assert _search(api, key).status_code == 200
    body = api.get("/v1/usage", headers=key).json()
    assert body["plan"] == "usage" and body["searches"] == 4 and body["products"] == 3
    assert body["limits"] == {"max_products": None, "max_searches_per_month": None}
    assert api.get("/v1/account", headers=key).json()["plan"] == "usage"


def test_counters_split_by_month_and_the_cap_resets(metered, clock, api, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "free_max_searches_per_month", 1)
    _, key = _account(api)
    assert _search(api, key).status_code == 200
    assert _search(api, key).status_code == 429
    clock.now = datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
    assert _search(api, key).status_code == 429
    clock.now += timedelta(seconds=1)  # 2027-01-01 00:00:00 UTC
    first = api.get("/v1/usage", headers=key).json()
    assert first["month"] == "2027-01" and first["searches"] == 0 and first["resets_at"].startswith("2027-02-01T00:00:00")
    assert _search(api, key).status_code == 200
    assert _search(api, key).status_code == 429
    clock.now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    assert api.get("/v1/usage", headers=key).json()["searches"] == 1  # December kept its own count


def test_the_store_enforces_the_cap_atomically_in_one_row(tmp_path, clock) -> None:
    store = SqliteUsageStore(tmp_path / "u.db", clock=clock)
    assert [store.record_search("a", 2) for _ in range(4)] == [True, True, False, False]
    assert store.get("a").searches == 2
    assert store.record_search("a", 0) and store.get("a").searches == 3  # no limit: always counted
    assert store.record_search("b", 1) and not store.record_search("b", 1)
    store.record_events("a", 0)
    store.record_events("a", -3)
    assert store.get("a").events == 0
    store.record_events("a", 4)
    store.record_events("a", 2)
    snapshot = store.get("a")
    assert (snapshot.month, snapshot.searches, snapshot.events) == ("2026-12", 3, 6)
    assert store.get("nobody").searches == 0
    clock.now = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
    assert store.get("a").resets_at == datetime(2027, 1, 1, tzinfo=timezone.utc)


def _search_and_click(api, key, count: int) -> list[dict]:
    found = _search(api, key).json()
    pid = found["results"][0]["product_id"]
    now = datetime.now(timezone.utc).isoformat()
    event = {
        "action_name": "click", "query_id": found["query_id"], "timestamp": now,
        "event_attributes": {"object": {"object_id": pid}},
    }
    return [event] * count


def test_events_are_counted_only_when_accepted_and_never_capped(metered, query_log, api, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "free_max_searches_per_month", 100)
    _, key = _account(api)
    _load(api, key, "P1")
    good = _search_and_click(api, key, 1)[0]
    bad = {**good, "action_name": "teleport"}
    first = api.post("/v1/catalog/events", headers=key, json={"events": [good, bad]}).json()
    assert first["accepted"] == 1 and len(first["rejected"]) == 1
    again = api.post("/v1/catalog/events", headers=key, json={"events": [good]}).json()
    assert again["accepted"] == 0 and again["duplicates"] == 1
    assert api.get("/v1/usage", headers=key).json()["events"] == 1


def test_usage_payload_for_a_capped_free_account(metered, api, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "free_max_products", 50)
    monkeypatch.setattr(catalog, "free_max_searches_per_month", 10)
    account, key = _account(api)
    body = api.get("/v1/usage", headers=key).json()
    assert body == {
        "plan": "free", "month": "2026-12", "searches": 0, "events": 0, "products": 0,
        "limits": {"max_products": 50, "max_searches_per_month": 10}, "resets_at": "2027-01-01T00:00:00Z",
    }


def test_usage_requires_a_key(metered, api) -> None:
    assert api.get("/v1/usage").status_code == 401
    assert api.get("/v1/usage", headers={"X-API-Key": "dsk_wrong"}).status_code == 401


def test_usage_is_503_when_opensearch_is_down(metered, cluster, api) -> None:
    _, key = _account(api)
    cluster.fail = True
    assert api.get("/v1/usage", headers=key).status_code == 503


# The operator command -----------------------------------------------------------------------------------------------

def test_the_plan_command_sets_the_plan_and_reports_the_previous_one(metered, api, tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DISCOVERY_ACCOUNTS_DB", str(tmp_path / "accounts.db"))
    account, key = _account(api)
    aid = account["account_id"]
    assert plan.main(["--account-id", aid, "--plan", "usage"]) == 0
    assert json.loads(capsys.readouterr().out) == {"account_id": aid, "plan": "usage", "previous_plan": "free"}
    assert catalog.store.get(aid).plan == "usage"
    assert api.get("/v1/usage", headers=key).json()["plan"] == "usage"
    assert plan.main(["--account-id", aid, "--plan", "free"]) == 0
    assert json.loads(capsys.readouterr().out)["previous_plan"] == "usage"
    assert api.get("/v1/usage", headers=key).json()["plan"] == "free"


def test_the_plan_command_refuses_unknown_accounts_a_missing_setting_and_bad_plans(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DISCOVERY_ACCOUNTS_DB", str(tmp_path / "a.db"))
    assert plan.main(["--account-id", "acct-nope", "--plan", "usage"]) == 2
    monkeypatch.delenv("DISCOVERY_ACCOUNTS_DB")
    assert plan.main(["--account-id", "acct-x", "--plan", "usage"]) == 2
    with pytest.raises(SystemExit):
        plan.main(["--account-id", "acct-x", "--plan", "enterprise"])


# The store ----------------------------------------------------------------------------------------------------------

def test_an_accounts_database_without_a_plan_column_opens_as_free(tmp_path) -> None:
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE accounts (account_id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL,"
        " vector_profile TEXT NOT NULL DEFAULT 'accurate');"
        "INSERT INTO accounts VALUES ('acct-old', 'Old', '2026-12-01T00:00:00+00:00', 'accurate');"
    )
    old.commit()
    old.close()
    store = SqliteAccountStore(path)
    assert store.get("acct-old").plan == "free"
    assert store.create_account("New").account.plan == "free"
    assert store.set_plan("acct-old", "usage").plan == "usage"
    assert SqliteAccountStore(path).get("acct-old").plan == "usage"
    assert store.set_plan("acct-missing", "usage") is None
    with pytest.raises(ValueError):
        store.set_plan("acct-old", "gold")  # type: ignore[arg-type]
    store._db.execute("UPDATE accounts SET plan = 'mystery' WHERE account_id = 'acct-old'")
    assert store.get("acct-old").plan == "free"  # an unknown stored value falls back to free
    key = store.create_account("Keyed")
    assert store.authenticate(key.api_key).plan == "free"


# Settings -----------------------------------------------------------------------------------------------------------

def test_quota_settings_default_to_unlimited_read_env_and_reject_negatives() -> None:
    default = DiscoverySettings()
    assert default.free_max_products == 0 and default.free_max_searches_per_month == 0
    set_ = settings_from_env({"DISCOVERY_FREE_MAX_PRODUCTS": "500", "DISCOVERY_FREE_MAX_SEARCHES_PER_MONTH": "1000"})
    assert (set_.free_max_products, set_.free_max_searches_per_month) == (500, 1000)
    for name in ("DISCOVERY_FREE_MAX_PRODUCTS", "DISCOVERY_FREE_MAX_SEARCHES_PER_MONTH"):
        with pytest.raises(ValueError):
            settings_from_env({name: "-1"})
    with pytest.raises(ValueError):
        DiscoverySettings(free_max_products=1_000_000_001)
