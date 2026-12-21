"""MCP tools over the catalogue API: handshake, tools, propose-only writes, isolation, auth and JSON-RPC errors."""

# ruff: noqa: F811 - pytest fixtures are imported, then used as arguments
from __future__ import annotations

import json

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from tests.test_catalog_api import _event, _product, _sign_up, cluster, query_log  # noqa: F401 - fixtures

from app.config import settings_from_env
from app.routes import catalog, mcp, merchandising
from app.security import public_keys, rate_limit

SHOP = "https://shop.example.com"
TOOL_NAMES = {
    "analytics_summary", "top_queries", "zero_result_queries", "low_engagement_queries", "list_rules", "get_rule",
    "list_synonyms", "list_rewrites", "search_preview", "propose_rewrite", "create_rule",
    "create_synonym_set",
}


@pytest.fixture
def api() -> TestClient:
    app = FastAPI(dependencies=[Depends(public_keys.key_scope)])
    app.include_router(catalog.router)
    app.include_router(merchandising.router)
    app.include_router(mcp.router)
    rate_limit.install(app)
    public_keys.install(
        app,
        origin_known=lambda origin: catalog.store is not None and catalog.store.public_origin_known(origin),
        routers=(catalog.router,),
    )
    return TestClient(app)


@pytest.fixture
def on(monkeypatch) -> None:
    monkeypatch.setattr(mcp, "enabled", True)


def rpc(api, headers, method, params=None, id=1):  # type: ignore[no-untyped-def]
    body: dict = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        body["params"] = params
    return api.post("/v1/mcp", headers=headers, json=body)


def call(api, headers, name, arguments=None):  # type: ignore[no-untyped-def]
    response = rpc(api, headers, "tools/call", {"name": name, "arguments": arguments or {}})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def ok(api, headers, name, arguments=None) -> dict:  # type: ignore[no-untyped-def]
    result = call(api, headers, name, arguments)
    assert result["isError"] is False, result
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def fails(api, headers, name, arguments=None) -> str:  # type: ignore[no-untyped-def]
    result = call(api, headers, name, arguments)
    assert result["isError"] is True, result
    return result["content"][0]["text"]


def _account(api, name="Acme") -> dict:
    return {"X-API-Key": _sign_up(api, name)["api_key"]}


def _load(api, key, *products) -> None:  # type: ignore[no-untyped-def]
    assert api.put("/v1/catalog/products", headers=key, json={"products": list(products)}).status_code in (200, 202)


def _sofas(api, key) -> None:  # type: ignore[no-untyped-def]
    _load(api, key, _product("P1", "grey sofa"), _product("P2", "blue sofa"), _product("P3", "office chair"))


def _search(api, key, query):  # type: ignore[no-untyped-def]
    response = api.post("/v1/catalog/search", headers=key, json={"query": query})
    assert response.status_code == 200, response.text
    return response.json()


RULE = {"name": "Pin", "condition": {"match": "is", "query": "sofa"}, "pins": [{"product_id": "P2", "position": 1}]}


# 1. handshake ----------------------------------------------------------------------------------------------------

def test_initialize_echoes_supported_versions_and_falls_back_to_latest(cluster, api, on) -> None:
    key = _account(api)
    for asked, answered in (("2025-11-25", "2025-11-25"), ("2025-06-18", "2025-06-18"),
                            ("2099-01-01", mcp.LATEST_PROTOCOL_VERSION)):
        result = rpc(api, key, "initialize", {"protocolVersion": asked}).json()["result"]
        assert result["protocolVersion"] == answered
        assert "tools" in result["capabilities"] and result["serverInfo"]["name"] and result["instructions"]


def test_initialize_needs_a_protocol_version(cluster, api, on) -> None:
    body = rpc(api, _account(api), "initialize", {}).json()
    assert body["error"]["code"] == -32602


def test_notification_ping_and_get(cluster, api, on) -> None:
    key = _account(api)
    note = api.post("/v1/mcp", headers=key, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert note.status_code == 202 and note.content == b""
    assert rpc(api, key, "ping").json()["result"] == {}
    assert api.get("/v1/mcp", headers=key).status_code == 405


# 2. tools/list ---------------------------------------------------------------------------------------------------

def test_tools_list_is_the_twelve_tools_with_safe_annotations(cluster, api, on) -> None:
    tools = rpc(api, _account(api), "tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == TOOL_NAMES and len(tools) == 12
    for tool in tools:
        assert tool["inputSchema"]["type"] == "object" and tool["annotations"]
        if tool["name"] in ("propose_rewrite", "create_rule", "create_synonym_set"):
            assert tool["annotations"]["readOnlyHint"] is False and tool["annotations"]["destructiveHint"] is False
        else:
            assert tool["annotations"]["readOnlyHint"] is True
        assert not any(word in tool["name"] for word in ("approve", "reject", "delete", "enable", "replace", "update"))
    create_rule = next(t for t in tools if t["name"] == "create_rule")
    assert create_rule["inputSchema"]["properties"]["enabled"]["const"] is False
    create_synonym_set = next(t for t in tools if t["name"] == "create_synonym_set")
    assert create_synonym_set["annotations"]["readOnlyHint"] is False
    assert create_synonym_set["annotations"]["destructiveHint"] is False
    assert create_synonym_set["inputSchema"]["properties"]["enabled"]["const"] is False


# 3. happy paths --------------------------------------------------------------------------------------------------

def test_every_tool_answers_like_its_rest_route(cluster, query_log, api, on) -> None:
    key = _account(api)
    _sofas(api, key)
    found = _search(api, key, "sofa")
    _search(api, key, "sofa")
    _search(api, key, "couch")  # zero results
    _search(api, key, "zeppelin")  # zero results
    api.post("/v1/catalog/events", headers=key, json={"events": [_event(found["query_id"], "P1")]})
    rule = api.post("/v1/merchandising/rules", headers=key, json=RULE).json()
    api.post("/v1/merchandising/synonyms", headers=key, json={"terms": ["sofa", "settee"]})

    assert ok(api, key, "analytics_summary") == api.get("/v1/analytics/summary", headers=key).json()
    assert ok(api, key, "top_queries") == api.get("/v1/analytics/top-queries", headers=key).json()
    zero = ok(api, key, "zero_result_queries")
    assert zero == api.get("/v1/analytics/zero-result-queries", headers=key).json()
    assert {q["query"] for q in zero["queries"]} == {"couch", "zeppelin"}
    low = ok(api, key, "low_engagement_queries", {"min_searches": 1})
    assert low == api.get("/v1/analytics/low-engagement-queries?min_searches=1", headers=key).json()
    assert [q["query"] for q in low["queries"]] == ["sofa"]
    assert ok(api, key, "list_rules") == api.get("/v1/merchandising/rules", headers=key).json()
    assert ok(api, key, "get_rule", {"rule_id": rule["rule_id"]}) == rule
    assert ok(api, key, "list_synonyms") == api.get("/v1/merchandising/synonyms", headers=key).json()
    assert ok(api, key, "list_rewrites") == api.get("/v1/merchandising/rewrites", headers=key).json()


def test_search_preview_shows_both_sides_and_is_not_logged(cluster, query_log, api, on) -> None:
    key = _account(api)
    _sofas(api, key)
    api.post("/v1/merchandising/rules", headers=key, json=RULE)
    before = api.get("/v1/analytics/summary", headers=key).json()["searches"]
    preview = ok(api, key, "search_preview", {"query": "sofa"})
    assert "with_merchandising" in preview and "without_merchandising" in preview
    assert api.get("/v1/analytics/summary", headers=key).json()["searches"] == before


# 4. propose-only -------------------------------------------------------------------------------------------------

def test_a_proposed_rewrite_does_nothing_until_a_person_approves_it(cluster, api, on) -> None:
    key = _account(api)
    _sofas(api, key)
    proposed = ok(api, key, "propose_rewrite", {"query": "couch", "rewrite": "sofa"})
    assert proposed["status"] == "suggested" and proposed["source"] == "mcp"
    after = _search(api, key, "couch")
    assert after["results"] == [] and after.get("rewritten_query") is None
    approved = api.post(f"/v1/merchandising/rewrites/{proposed['rewrite_id']}/approve", headers=key)
    assert approved.status_code == 200
    assert _search(api, key, "couch")["rewritten_query"] == "sofa"


def test_bad_and_duplicate_proposals_are_tool_errors(cluster, api, on) -> None:
    key = _account(api)
    _sofas(api, key)
    assert "no products" in fails(api, key, "propose_rewrite", {"query": "couch", "rewrite": "zeppelin"})
    ok(api, key, "propose_rewrite", {"query": "couch", "rewrite": "sofa"})
    fails(api, key, "propose_rewrite", {"query": "couch", "rewrite": "sofa"})


def test_create_rule_is_always_disabled(cluster, api, on) -> None:
    key = _account(api)
    _sofas(api, key)
    rule = ok(api, key, "create_rule", RULE)
    assert rule["enabled"] is False
    assert _search(api, key, "sofa")["applied_rules"] == []
    fails(api, key, "create_rule", {**RULE, "name": "Live", "enabled": True})
    assert [r["name"] for r in api.get("/v1/merchandising/rules", headers=key).json()["rules"]] == ["Pin"]


SYNONYM_SET = {"kind": "one_way", "input": "couch", "synonyms": ["sofa"]}


def test_create_synonym_set_is_always_disabled(cluster, api, on) -> None:
    key = _account(api)
    _sofas(api, key)
    created = ok(api, key, "create_synonym_set", SYNONYM_SET)
    assert created["enabled"] is False and created["synonym_id"]
    listed = ok(api, key, "list_synonyms")["synonyms"]
    assert [(s["synonym_id"], s["enabled"]) for s in listed] == [(created["synonym_id"], False)]
    preview = ok(api, key, "search_preview", {"query": "couch"})
    assert preview["with_merchandising"]["expanded_queries"] == [] and preview["with_merchandising"]["results"] == []
    assert _search(api, key, "couch")["results"] == []
    fails(api, key, "create_synonym_set", {**SYNONYM_SET, "enabled": True})
    assert len(ok(api, key, "list_synonyms")["synonyms"]) == 1  # the refused call created nothing


# 5. isolation ----------------------------------------------------------------------------------------------------

def test_accounts_only_see_their_own_data_through_mcp(cluster, query_log, api, on) -> None:
    a, b = _account(api, "A"), _account(api, "B")
    _sofas(api, b)
    _search(api, b, "private query")
    rule = api.post("/v1/merchandising/rules", headers=b, json=RULE).json()
    api.post("/v1/merchandising/rewrites", headers=b, json={"query": "couch", "rewrite": "sofa"})

    assert ok(api, a, "list_rules")["rules"] == []
    assert ok(api, a, "list_rewrites")["rewrites"] == []
    assert ok(api, a, "top_queries")["queries"] == []
    assert [q["query"] for q in ok(api, b, "top_queries")["queries"]] == ["private query"]
    fails(api, a, "get_rule", {"rule_id": rule["rule_id"]})
    made = ok(api, b, "create_synonym_set", SYNONYM_SET)
    assert ok(api, a, "list_synonyms")["synonyms"] == []
    assert [s["synonym_id"] for s in ok(api, b, "list_synonyms")["synonyms"]] == [made["synonym_id"]]

    _sofas(api, a)
    ok(api, a, "propose_rewrite", {"query": "settee", "rewrite": "sofa"})
    assert [r["query"] for r in ok(api, b, "list_rewrites")["rewrites"]] == ["couch"]


# 6. auth ---------------------------------------------------------------------------------------------------------

def test_authentication(cluster, api, on) -> None:
    secret = _account(api)
    key = secret["X-API-Key"]
    missing = rpc(api, {}, "ping")
    assert missing.status_code == 401 and missing.headers["WWW-Authenticate"] == "Bearer"
    assert rpc(api, {"X-API-Key": "dsk_wrong"}, "ping").status_code == 401
    assert rpc(api, {"Authorization": "Bearer dsk_wrong"}, "ping").status_code == 401
    assert rpc(api, {"Authorization": f"Bearer {key}"}, "ping").json()["result"] == {}
    assert rpc(api, secret, "ping").json()["result"] == {}


def test_public_keys_are_refused(cluster, api, on) -> None:
    secret = _account(api)
    made = api.post("/v1/account/keys", headers=secret, json={"kind": "public", "allowed_origins": [SHOP]})
    public = made.json()["api_key"]
    assert public.startswith("dpk_")
    for headers in ({"X-API-Key": public}, {"Authorization": f"Bearer {public}"}):
        refused = rpc(api, headers, "ping")
        assert refused.status_code == 403 and refused.json()["code"] == "key_scope"


# 7. off by default -----------------------------------------------------------------------------------------------

def test_off_by_default(cluster, api) -> None:
    assert settings_from_env({}).mcp_enabled is False
    assert settings_from_env({"DISCOVERY_MCP_ENABLED": "true"}).mcp_enabled is True
    key = _account(api)
    assert mcp.enabled is False
    assert rpc(api, key, "ping").status_code == 404
    assert api.get("/v1/mcp", headers=key).status_code == 404


def test_create_app_reads_the_setting(monkeypatch) -> None:
    from app.main import create_app  # noqa: PLC0415

    saved = {name: getattr(catalog, name) for name in (
        "store", "engine", "embedder", "signup_mode", "usage", "rebuilds", "rebuild_runner", "merchandising",
        "query_log", "storage", "signup_verifier",
    )}
    monkeypatch.setattr(mcp, "enabled", False)
    try:
        monkeypatch.setenv("DISCOVERY_MCP_ENABLED", "true")
        create_app()
        assert mcp.enabled is True
        monkeypatch.delenv("DISCOVERY_MCP_ENABLED")
        create_app()
        assert mcp.enabled is False
    finally:
        for name, value in saved.items():
            setattr(catalog, name, value)


# 8. origin and protocol version ----------------------------------------------------------------------------------

def test_browser_origins_are_refused(cluster, api, on) -> None:
    refused = rpc(api, {**_account(api), "Origin": SHOP}, "ping")
    assert refused.status_code == 403


def test_protocol_version_header(cluster, api, on) -> None:
    key = _account(api)
    newer = rpc(api, {**key, "MCP-Protocol-Version": "2026-07-28"}, "ping")
    assert newer.status_code == 400 and newer.json()["error"]["code"] == -32600
    assert rpc(api, {**key, "MCP-Protocol-Version": "2025-11-25"}, "ping").status_code == 200


# 9. JSON-RPC errors ----------------------------------------------------------------------------------------------

def test_protocol_errors(cluster, api, on) -> None:
    key = _account(api)
    unknown = rpc(api, key, "nope/nothing", id=7).json()
    assert unknown["error"]["code"] == -32601 and unknown["id"] == 7
    assert rpc(api, key, "tools/call", {"name": "delete_everything"}).json()["error"]["code"] == -32602
    assert rpc(api, key, "tools/call", ["x"]).json()["error"]["code"] == -32602
    assert rpc(api, key, "tools/call", {"name": 5}).json()["error"]["code"] == -32602
    assert rpc(api, key, "tools/call", {"name": "list_rules", "arguments": "x"}).json()["error"]["code"] == -32602


def test_bad_arguments_are_tool_errors(cluster, api, on) -> None:
    key = _account(api)
    fails(api, key, "top_queries", {"days": 0})
    fails(api, key, "list_rules", {"surprise": 1})


def test_malformed_messages(cluster, api, on) -> None:
    key = _account(api)
    junk = api.post("/v1/mcp", headers=key, content="not json")
    assert junk.status_code == 400 and junk.json()["error"]["code"] == -32700
    batch = api.post("/v1/mcp", headers=key, json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
    assert batch.status_code == 400 and batch.json()["error"]["code"] == -32600
    old = api.post("/v1/mcp", headers=key, json={"jsonrpc": "1.0", "id": 1, "method": "ping"})
    assert old.status_code == 400 and old.json()["error"]["code"] == -32600


# 10. quota -------------------------------------------------------------------------------------------------------

def test_search_preview_counts_toward_the_monthly_quota(cluster, api, on, backend, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "usage", backend.usage())
    monkeypatch.setattr(catalog, "free_max_searches_per_month", 1)
    key = _account(api)
    _sofas(api, key)
    ok(api, key, "search_preview", {"query": "sofa"})
    assert "monthly search limit" in fails(api, key, "search_preview", {"query": "sofa"})


# 11. analytics off -----------------------------------------------------------------------------------------------

def test_analytics_tools_say_when_analytics_is_off(cluster, api, on) -> None:
    assert fails(api, _account(api), "analytics_summary") == "Search analytics is not enabled."
