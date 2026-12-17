"""Merchandising: models, engine, store and routes. Routes run against the fake cluster from test_catalog_api."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from tests.test_catalog_api import FakeEmbedder, _product, _sign_up, cluster  # noqa: F401 - fixtures

from app.merchandising import (
    Rule,
    RuleBody,
    SynonymBody,
    SynonymSet,
    apply_rules,
    contains_phrase,
    expand,
    matching_rules,
)
from app.merchandising import store as store_module
from app.opensearch.products import ProductHit
from app.routes import catalog, merchandising

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)


def _syn(**body) -> SynonymSet:  # type: ignore[no-untyped-def]
    return SynonymSet(**SynonymBody(**body).model_dump(), synonym_id="syn-1", created_at=NOW)


def _rule(rule_id: str = "rule-1", priority: int = 0, created: datetime = NOW, **body) -> Rule:  # type: ignore[no-untyped-def]
    body.setdefault("name", rule_id)
    body.setdefault("condition", {"match": "always"})
    return Rule(**RuleBody(priority=priority, **body).model_dump(), rule_id=rule_id, created_at=created, updated_at=created)


def _hits(*ids: str, brand: dict[str, str] | None = None) -> list[ProductHit]:
    return [
        ProductHit(product_id=pid, title=pid, brand=(brand or {}).get(pid, ""), color="", snippet="",
                   score=float(len(ids) - i), locale="us")
        for i, pid in enumerate(ids)
    ]


def _ids(hits: list[ProductHit]) -> list[str]:
    return [hit.product_id for hit in hits]


# Models ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("body, message", [
    ({"name": "x", "condition": {"match": "always"}}, "at least one pin"),
    ({"name": "x", "condition": {"match": "always", "query": "q"}, "hide": ["P1"]}, "takes no query"),
    ({"name": "x", "condition": {"match": "is"}, "hide": ["P1"]}, "needs a query"),
    ({"name": "x", "condition": {"match": "always"}, "pins": [{"product_id": "A", "position": 1},
                                                             {"product_id": "B", "position": 1}]}, "share a position"),
    ({"name": "x", "condition": {"match": "always"}, "pins": [{"product_id": "A", "position": 1}], "hide": ["A"]},
     "both pinned and hidden"),
    ({"name": "x", "condition": {"match": "always"}, "hide": ["A"], "starts_at": "2026-12-01T00:00:00"},
     "time zone"),
    ({"name": "x", "condition": {"match": "always"}, "hide": ["A"], "starts_at": "2026-12-02T00:00:00Z",
      "ends_at": "2026-12-01T00:00:00Z"}, "after starts_at"),
    ({"name": "x", "condition": {"match": "always"}, "pins": [{"product_id": "A", "position": 101}]}, "less than"),
    ({"name": "x", "condition": {"match": "always"}, "boosts": [{"field": "title", "values": ["a"], "factor": 2}]},
     "field"),
])
def test_rule_validation(body, message) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ValidationError, match=message):
        RuleBody(**body)


def test_synonym_validation_and_normalisation() -> None:
    assert SynonymBody(kind="two_way", terms=["TV", "Television", "tv"]).terms == ("tv", "television")
    assert SynonymBody(kind="one_way", input="ＣＯＵＣＨ", synonyms=["Sofa"]).input == "couch"
    for bad in ({"kind": "two_way", "terms": ["tv"]}, {"kind": "one_way", "input": "a", "synonyms": ["a"]},
                {"kind": "one_way", "terms": ["a", "b"]}):
        with pytest.raises(ValidationError):
            SynonymBody(**bad)


# Engine ----------------------------------------------------------------------------------------------------------

def test_phrases_match_whole_words_or_cjk_characters() -> None:
    assert contains_phrase("red sofa bed", "sofa bed") and not contains_phrase("sofabed", "sofa")
    assert contains_phrase("革のカウチ", "カウチ")


def test_expansion() -> None:
    two_way = _syn(kind="two_way", terms=["tv", "television"])
    one_way = _syn(kind="one_way", input="couch", synonyms=["sofa", "settee"])
    katakana = _syn(kind="one_way", input="カウチ", synonyms=["ソファ"])
    assert expand("Big TV stand", [two_way]) == ("big television stand",)
    assert expand("television", [two_way]) == ("tv",)
    assert expand("grey couch", [one_way]) == ("grey sofa", "grey settee")
    assert expand("grey sofa", [one_way]) == ()  # one way only
    assert expand("革のカウチ", [katakana]) == ("革のソファ",)
    assert expand("tvs", [two_way]) == ()  # whole words only
    many = [_syn(kind="one_way", input="a", synonyms=[f"b{i}" for i in range(9)])]
    assert len(expand("a", many)) == 5


def test_expansion_ignores_disabled_sets() -> None:
    off = _syn(kind="one_way", input="couch", synonyms=["sofa"], enabled=False)
    on = _syn(kind="two_way", terms=["tv", "television"])
    assert expand("grey couch", [off]) == ()
    assert expand("tv", [off, on]) == ("television",)


def test_rule_matching_window_and_priority() -> None:
    rules = [
        _rule("low", 0, condition={"match": "contains", "query": "sofa"}, hide=["X"]),
        _rule("high", 5, condition={"match": "is", "query": "Grey Sofa"}, hide=["X"]),
        _rule("off", 9, enabled=False, hide=["X"]),
        _rule("later", 9, starts_at=NOW + timedelta(days=1), hide=["X"]),
        _rule("ended", 9, ends_at=NOW, hide=["X"]),
        _rule("other", 1, condition={"match": "is", "query": "lamp"}, hide=["X"]),
    ]
    assert [r.rule_id for r in matching_rules(rules, "grey  SOFA", NOW)] == ["high", "low"]
    assert [r.rule_id for r in matching_rules(rules, "sofa bed", NOW)] == ["low"]


def test_hide_boost_bury_and_pin() -> None:
    hits = _hits("A", "B", "C", "D", "E", brand={"C": "Acme", "D": "Cheapo"})
    rule = _rule(hide=["B"], boosts=[{"field": "brand", "values": ["ACME"], "factor": 10},
                                     {"field": "brand", "values": ["cheapo"], "factor": 0.1}],
                 pins=[{"product_id": "E", "position": 1}])
    assert _ids(apply_rules(hits, [rule], lambda ids: {})) == ["E", "C", "A", "D"]


def test_pins_fetch_missing_products_skip_unknown_and_respect_priority() -> None:
    fetched = {"Z": _hits("Z")[0]}
    high = _rule("high", 5, pins=[{"product_id": "Z", "position": 2}, {"product_id": "GONE", "position": 3}])
    low = _rule("low", 0, pins=[{"product_id": "A", "position": 2}, {"product_id": "C", "position": 50}])
    result = apply_rules(_hits("A", "B", "C"), [high, low], lambda ids: {i: fetched[i] for i in ids if i in fetched})
    assert _ids(result) == ["A", "Z", "B", "C"]  # high wins position 2; GONE skipped; position 50 goes last


# Store -----------------------------------------------------------------------------------------------------------

def test_store_is_per_account_and_bounded(backend, monkeypatch) -> None:
    store = backend.merchandising()
    body = RuleBody(name="r", condition={"match": "always"}, hide=["P1"])
    rule = store.create_rule("acct-a", body)
    assert store.get_rule("acct-b", rule.rule_id) is None and not store.delete_rule("acct-b", rule.rule_id)
    changed = store.replace_rule("acct-a", rule.rule_id, body.model_copy(update={"name": "renamed"}))
    assert changed is not None and changed.name == "renamed" and changed.created_at == rule.created_at
    synonyms = store.create_synonyms("acct-a", SynonymBody(kind="two_way", terms=["a", "b"]))
    assert [s.synonym_id for s in store.list_synonyms("acct-a")] == [synonyms.synonym_id]
    assert store.list_synonyms("acct-b") == []
    monkeypatch.setattr(store_module, "MAX_RULES", 1)
    with pytest.raises(store_module.LimitReached):
        store.create_rule("acct-a", body)


def test_synonym_get_and_replace_are_per_account(backend) -> None:
    store = backend.merchandising()
    body = SynonymBody(kind="one_way", input="couch", synonyms=("sofa",), enabled=False)
    created = store.create_synonyms("acct-a", body)
    assert created.enabled is False
    assert store.get_synonyms("acct-a", created.synonym_id) == created
    assert store.get_synonyms("acct-b", created.synonym_id) is None
    assert store.replace_synonyms("acct-b", created.synonym_id, body.model_copy(update={"enabled": True})) is None
    assert store.get_synonyms("acct-a", created.synonym_id).enabled is False
    changed = store.replace_synonyms("acct-a", created.synonym_id, body.model_copy(update={"enabled": True}))
    assert changed is not None and changed.enabled is True and changed.created_at == created.created_at
    assert store.get_synonyms("acct-a", created.synonym_id) == changed
    assert store.replace_synonyms("acct-a", "syn-missing", body) is None


def test_synonym_row_from_before_the_enabled_flag_reads_as_enabled(backend) -> None:
    store = backend.merchandising()
    old_body = '{"kind": "one_way", "terms": [], "input": "couch", "synonyms": ["sofa"]}'
    backend.database().execute(
        "INSERT INTO synonym_sets (synonym_id, account_id, body, created_at) VALUES (?, ?, ?, ?)",
        ("syn-old", "acct-a", old_body, NOW.isoformat()),
    )
    found = store.get_synonyms("acct-a", "syn-old")
    assert found is not None and found.enabled is True
    assert [s.enabled for s in store.list_synonyms("acct-a")] == [True]


# Routes ----------------------------------------------------------------------------------------------------------

@pytest.fixture
def api() -> TestClient:
    app = FastAPI()
    app.include_router(catalog.router)
    app.include_router(merchandising.router)
    return TestClient(app)


def _catalogue(api: TestClient) -> dict:
    account = _sign_up(api, "Acme")
    key = {"X-API-Key": account["api_key"]}
    api.put("/v1/catalog/products", headers=key, json={"products": [
        {**_product("P1", "grey sofa"), "brand": "Acme"}, {**_product("P2", "blue sofa"), "brand": "Other"},
        _product("P3", "sofa cushion"), _product("P4", "office chair"),
    ]})
    return key


def _search(api: TestClient, key: dict, query: str, **extra) -> dict:  # type: ignore[no-untyped-def]
    return api.post("/v1/catalog/search", headers=key, json={"query": query, **extra}).json()


def test_one_way_synonyms_widen_keyword_search(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    assert _search(api, key, "couch")["results"] == []
    created = api.post("/v1/merchandising/synonyms", headers=key,
                       json={"kind": "one_way", "input": "couch", "synonyms": ["sofa"]})
    assert created.status_code == 201
    found = _search(api, key, "grey couch")
    assert found["expanded_queries"] == ["grey sofa"] and found["results"][0]["product_id"] == "P1"
    assert _search(api, key, "sofa")["expanded_queries"] == []  # one way only
    assert api.delete(f"/v1/merchandising/synonyms/{created.json()['synonym_id']}", headers=key).status_code == 204
    assert _search(api, key, "couch")["results"] == []


def test_disabled_synonym_set_is_stored_but_not_used(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    key_b = {"X-API-Key": _sign_up(api, "B")["api_key"]}
    plain = api.post("/v1/merchandising/synonyms", headers=key, json={"kind": "two_way", "terms": ["tv", "television"]})
    assert plain.status_code == 201 and plain.json()["enabled"] is True

    body = {"kind": "one_way", "input": "couch", "synonyms": ["sofa"], "enabled": False}
    created = api.post("/v1/merchandising/synonyms", headers=key, json=body)
    assert created.status_code == 201 and created.json()["enabled"] is False
    path = f"/v1/merchandising/synonyms/{created.json()['synonym_id']}"

    off = _search(api, key, "couch")
    assert off["expanded_queries"] == [] and off["results"] == []
    preview = api.post("/v1/merchandising/preview", headers=key, json={"query": "couch"}).json()
    assert preview["with_merchandising"]["expanded_queries"] == []
    assert preview["with_merchandising"]["results"] == preview["without_merchandising"]["results"] == []

    assert api.get(path, headers=key).json()["enabled"] is False
    assert api.get(path, headers=key_b).status_code == 404
    assert api.put(path, headers=key_b, json={**body, "enabled": True}).status_code == 404
    assert api.get(path, headers=key).json()["enabled"] is False  # the other account changed nothing

    replaced = api.put(path, headers=key, json={**body, "enabled": True})
    assert replaced.status_code == 200 and replaced.json()["enabled"] is True
    assert api.get(path, headers=key).json() == replaced.json()
    on = _search(api, key, "couch")
    assert on["expanded_queries"] == ["sofa"] and {r["product_id"] for r in on["results"]} >= {"P1", "P2"}

    assert api.get("/v1/merchandising/synonyms/syn-missing", headers=key).status_code == 404
    assert api.put("/v1/merchandising/synonyms/syn-missing", headers=key, json=body).status_code == 404


def test_rules_pin_boost_and_hide_with_preview(cluster, api) -> None:  # noqa: F811
    key = _catalogue(api)
    assert [r["product_id"] for r in _search(api, key, "sofa")["results"]] == ["P1", "P2", "P3"]
    rule = api.post("/v1/merchandising/rules", headers=key, json={
        "name": "Feature the chair, push Other, hide cushions",
        "condition": {"match": "contains", "query": "sofa"},
        "pins": [{"product_id": "P4", "position": 1}],
        "boosts": [{"field": "brand", "values": ["other"], "factor": 5}],
        "hide": ["P3"],
    })
    assert rule.status_code == 201
    rule_id = rule.json()["rule_id"]

    found = _search(api, key, "sofa")
    assert [r["product_id"] for r in found["results"]] == ["P4", "P2", "P1"]
    assert found["applied_rules"] == [rule_id] and found["total_matches"] == 3
    assert [r["rank"] for r in found["results"]] == [1, 2, 3]
    page_two = _search(api, key, "sofa", page=2, page_size=2)
    assert [r["product_id"] for r in page_two["results"]] == ["P1"]

    preview = api.post("/v1/merchandising/preview", headers=key, json={"query": "sofa"}).json()
    assert [r["product_id"] for r in preview["with_merchandising"]["results"]] == ["P4", "P2", "P1"]
    assert [r["product_id"] for r in preview["without_merchandising"]["results"]] == ["P1", "P2", "P3"]
    assert _search(api, key, "office chair")["applied_rules"] == []

    disabled = api.get(f"/v1/merchandising/rules/{rule_id}", headers=key).json()
    body = {k: v for k, v in disabled.items() if k not in ("rule_id", "created_at", "updated_at")}
    assert api.put(f"/v1/merchandising/rules/{rule_id}", headers=key, json={**body, "enabled": False}).status_code == 200
    assert [r["product_id"] for r in _search(api, key, "sofa")["results"]] == ["P1", "P2", "P3"]


def test_rules_also_reorder_hybrid_results(cluster, api, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(catalog, "embedder", FakeEmbedder())
    key = _catalogue(api)
    api.post("/v1/merchandising/rules", headers=key, json={
        "name": "pin", "condition": {"match": "is", "query": "couch"}, "pins": [{"product_id": "P2", "position": 1}],
    })
    found = _search(api, key, "couch")
    assert found["retrieval"] == "hybrid" and found["results"][0]["product_id"] == "P2"


def test_accounts_cannot_see_or_change_each_others_merchandising(cluster, api) -> None:  # noqa: F811
    key_a = _catalogue(api)
    key_b = {"X-API-Key": _sign_up(api, "B")["api_key"]}
    rule_id = api.post("/v1/merchandising/rules", headers=key_a, json={
        "name": "r", "condition": {"match": "always"}, "hide": ["P1"],
    }).json()["rule_id"]
    assert api.get("/v1/merchandising/rules", headers=key_b).json() == {"rules": []}
    assert api.get(f"/v1/merchandising/rules/{rule_id}", headers=key_b).status_code == 404
    assert api.delete(f"/v1/merchandising/rules/{rule_id}", headers=key_b).status_code == 404
    assert api.get("/v1/merchandising/rules").status_code == 401
    assert api.post("/v1/merchandising/rules", headers=key_a, json={"name": "r", "condition": {"match": "always"}}
                    ).status_code == 422


def test_merchandising_off_without_a_store(cluster, api, monkeypatch) -> None:  # noqa: F811
    key = _catalogue(api)
    monkeypatch.setattr(catalog, "merchandising", None)
    assert api.get("/v1/merchandising/rules", headers=key).status_code == 503
    assert _search(api, key, "sofa")["applied_rules"] == []  # search itself still works
