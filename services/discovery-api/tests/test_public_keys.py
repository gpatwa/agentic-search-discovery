"""Public (browser) API keys: origin rules, scope, CORS, limits, quotas, deletion and migration."""

# ruff: noqa: F811 - pytest fixtures are imported, then used as arguments
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from tests.test_catalog_api import (  # noqa: F401 - fixtures
    _event,
    _product,
    _sign_up,
    _sofa_catalogue,
    api,
    cluster,
    query_log,
)

from app.accounts import SqliteAccountStore
from app.config import DiscoverySettings, settings_from_env
from app.main import create_app
from app.routes import catalog
from app.security import public_keys, rate_limit

SHOP = "https://shop.example.com"


# ---- origin rules ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("https://shop.example.com", "https://shop.example.com"),
    ("https://shop.example.com:8443", "https://shop.example.com:8443"),
    ("http://localhost:5173", "http://localhost:5173"),
    ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
    ("https://shop.example.com:443", "https://shop.example.com"),
    ("http://localhost:80", "http://localhost"),
    ("HTTPS://Shop.Example.COM", "https://shop.example.com"),
])
def test_origins_accepted_and_normalised(raw, expected) -> None:
    assert public_keys.normalize_origin(raw) == expected


@pytest.mark.parametrize("raw", [
    "http://shop.example.com", "https://*.example.com", "https://*", "https://shop.example.com/",
    "https://shop.example.com/path", "https://shop.example.com?x=1", "https://shop.example.com#frag",
    "https://user:pw@shop.example.com", "ftp://shop.example.com", "https://[::1]", "http://[::1]:8080",
    "https://10.0.0.1", "http://127.0.0.2", "https://shop.example.com:0", "https://shop.example.com:70000",
    "https://shop.example.com:", "https://-bad.example.com", "https://bad-.example.com", "https://a..b",
    "", "shop.example.com", "https://" + "a" * 250 + ".com", "https://" + "a" * 64 + ".com",
])
def test_origins_rejected(raw) -> None:
    with pytest.raises(ValueError):
        public_keys.normalize_origin(raw)


def test_origin_lists_are_bounded_and_deduplicated() -> None:
    assert public_keys.normalize_origins([SHOP, "https://SHOP.example.com:443", "http://localhost:3000"]) == (
        SHOP, "http://localhost:3000",
    )
    with pytest.raises(ValueError):
        public_keys.normalize_origins([])
    with pytest.raises(ValueError):
        public_keys.normalize_origins([f"https://s{i}.example.com" for i in range(21)])
    assert len(public_keys.normalize_origins([f"https://s{i}.example.com" for i in range(20)])) == 20


# ---- helpers --------------------------------------------------------------------------------------------------

def _secret(api) -> dict:
    return {"X-API-Key": _sign_up(api, "Acme")["api_key"]}


def _public(api, secret: dict, origins=(SHOP,)) -> dict:
    response = api.post("/v1/account/keys", headers=secret, json={"kind": "public", "allowed_origins": list(origins)})
    assert response.status_code == 201, response.text
    return response.json()


def _search(api, key: str, origin: str | None = SHOP, query: str = "sofa"):
    headers = {"X-API-Key": key, **({"Origin": origin} if origin else {})}
    return api.post("/v1/catalog/search", headers=headers, json={"query": query})


# ---- key management -------------------------------------------------------------------------------------------

def test_create_list_and_revoke_public_keys(cluster, api) -> None:
    secret = _secret(api)
    made = _public(api, secret, [SHOP, "HTTP://localhost:5173"])
    assert made["api_key"].startswith("dpk_") and made["kind"] == "public"
    assert made["allowed_origins"] == [SHOP, "http://localhost:5173"]

    listed = api.get("/v1/account/keys", headers=secret).json()["keys"]
    assert [k["kind"] for k in listed] == ["secret", "public"]
    assert listed[1]["allowed_origins"] == [SHOP, "http://localhost:5173"] and listed[0]["allowed_origins"] == []
    assert set(listed[0]) == {"key_hint", "kind", "created_at", "allowed_origins"}
    assert made["api_key"] not in str(listed) and secret["X-API-Key"] not in str(listed)

    assert api.post("/v1/catalog/events", headers={"X-API-Key": made["api_key"], "Origin": SHOP},
                    json={"events": [_event("q", "P1")]}).status_code in (200, 503)
    assert api.delete(f"/v1/account/keys/{made['key_hint']}", headers=secret).status_code == 204
    assert _search(api, made["api_key"]).status_code == 401
    assert [k["kind"] for k in api.get("/v1/account/keys", headers=secret).json()["keys"]] == ["secret"]


def test_secret_key_creation_is_unchanged(cluster, api) -> None:
    secret = _secret(api)
    plain = api.post("/v1/account/keys", headers=secret)
    assert plain.status_code == 201 and plain.json()["api_key"].startswith("dsk_") and plain.json()["kind"] == "secret"
    explicit = api.post("/v1/account/keys", headers=secret, json={"kind": "secret"})
    assert explicit.status_code == 201 and explicit.json()["api_key"].startswith("dsk_")


def test_key_creation_refusals(cluster, api) -> None:
    secret = _secret(api)
    public = _public(api, secret)["api_key"]
    refused = api.post("/v1/account/keys", headers={"X-API-Key": public}, json={"kind": "public", "allowed_origins": [SHOP]})
    assert refused.status_code == 403 and refused.json()["code"] == "key_scope"
    for origins in ([], ["http://shop.example.com"], ["https://*.example.com"], None, [f"https://s{i}.example.com" for i in range(21)]):
        bad = api.post("/v1/account/keys", headers=secret, json={"kind": "public", "allowed_origins": origins})
        assert bad.status_code == 422, origins
    both = api.post("/v1/account/keys", headers=secret, json={"kind": "secret", "allowed_origins": [SHOP]})
    assert both.status_code == 422
    assert api.get("/v1/account/keys", headers={"X-API-Key": public}).json()["code"] == "key_scope"


# ---- search and events with a public key ----------------------------------------------------------------------

def test_public_search_with_allowed_origin_gets_cors_headers(cluster, api) -> None:
    secret = _secret(api)
    _sofa_catalogue(api, secret)
    key = _public(api, secret)["api_key"]
    response = _search(api, key)
    assert response.status_code == 200 and response.json()["results"]
    assert response.headers["access-control-allow-origin"] == SHOP
    assert "Origin" in response.headers["vary"]
    assert response.headers["access-control-expose-headers"] == "Retry-After"
    assert "access-control-allow-credentials" not in response.headers


def test_public_search_origin_is_enforced(cluster, api) -> None:
    secret = _secret(api)
    key = _public(api, secret)["api_key"]
    for origin in (None, "https://evil.example.com", "https://shop.example.com:444", "null"):
        response = _search(api, key, origin)
        assert response.status_code == 403 and response.json()["code"] == "origin_not_allowed", origin
        assert "access-control-allow-origin" not in response.headers
        assert "Origin" in response.headers["vary"]
    assert api.post("/v1/catalog/search", headers={"X-API-Key": "dpk_" + "z" * 43, "Origin": SHOP},
                    json={"query": "sofa"}).status_code == 401


def test_secret_key_search_never_gets_cors_headers(cluster, api) -> None:
    secret = _secret(api)
    response = _search(api, secret["X-API-Key"], SHOP)
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


def test_public_events_keep_their_validation(cluster, query_log, api) -> None:
    secret = _secret(api)
    _sofa_catalogue(api, secret)
    key = _public(api, secret)["api_key"]
    found = _search(api, key).json()
    headers = {"X-API-Key": key, "Origin": SHOP}
    good = _event(found["query_id"], found["results"][0]["product_id"])
    bad = _event("not-a-query", "P1")
    response = api.post("/v1/catalog/events", headers=headers, json={"events": [good, bad]})
    assert response.status_code == 200
    assert response.json()["accepted"] == 1 and response.json()["rejected"] == [{"index": 1, "reason": "unknown_query"}]
    assert response.headers["access-control-allow-origin"] == SHOP
    other = api.post("/v1/catalog/events", headers={"X-API-Key": key, "Origin": "https://evil.example.com"},
                     json={"events": [good]})
    assert other.status_code == 403 and "access-control-allow-origin" not in other.headers


def test_public_events_count_against_the_account_events_limit(cluster, query_log, api) -> None:
    secret = _secret(api)
    key = _public(api, secret)["api_key"]
    rate_limit.configure(signup="5/hour", key_create="20/hour", storage_uri="memory://", events="2/minute")
    body = {"events": [_event("q", "P1")]}
    mixed = [
        api.post("/v1/catalog/events", headers=h, json=body).status_code
        for h in (secret, {"X-API-Key": key, "Origin": SHOP}, secret)
    ]
    assert mixed == [200, 200, 429]


# ---- preflight ------------------------------------------------------------------------------------------------

def _preflight(api, origin=SHOP, method="POST", headers="content-type, x-api-key", path="/v1/catalog/search"):
    sent = {"Origin": origin, "Access-Control-Request-Method": method}
    if headers is not None:
        sent["Access-Control-Request-Headers"] = headers
    return api.options(path, headers=sent)


def test_preflight_allowed(cluster, api) -> None:
    _public(api, _secret(api))
    for path in ("/v1/catalog/search", "/v1/catalog/events"):
        response = _preflight(api, path=path)
        assert response.status_code == 204 and response.content == b""
        assert response.headers["access-control-allow-origin"] == SHOP
        assert response.headers["access-control-allow-methods"] == "POST"
        assert response.headers["access-control-allow-headers"] == "Content-Type, X-API-Key"
        assert response.headers["access-control-max-age"] == "600"
        assert response.headers["vary"] == "Origin"
        assert "access-control-allow-credentials" not in response.headers
    assert _preflight(api, headers=None).status_code == 204


@pytest.mark.parametrize("kwargs", [
    {"origin": "https://evil.example.com"}, {"origin": "null"}, {"method": "PUT"}, {"method": "GET"},
    {"headers": "authorization"}, {"headers": "content-type, x-api-key, authorization"},
])
def test_preflight_refused(cluster, api, kwargs) -> None:
    _public(api, _secret(api))
    response = _preflight(api, **kwargs)
    assert response.status_code == 403 and response.content == b""
    assert response.headers["vary"] == "Origin"
    assert not any(name.startswith("access-control-") for name in response.headers)


def test_preflight_on_other_routes_gets_no_cors_headers(cluster, api) -> None:
    _public(api, _secret(api))
    response = _preflight(api, path="/v1/catalog/products")
    assert not any(name.startswith("access-control-") for name in response.headers)
    assert "vary" not in response.headers


def test_preflight_refused_after_the_only_key_is_revoked(cluster, api) -> None:
    secret = _secret(api)
    made = _public(api, secret)
    assert _preflight(api).status_code == 204
    api.delete(f"/v1/account/keys/{made['key_hint']}", headers=secret)
    assert _preflight(api).status_code == 403


def test_preflight_origin_lookup_failure_is_a_refusal(cluster, api, monkeypatch) -> None:
    _public(api, _secret(api))

    def boom(origin: str) -> bool:
        raise RuntimeError("db down")

    monkeypatch.setattr(catalog.store, "public_origin_known", boom)
    assert _preflight(api).status_code == 403


# ---- rate limits ----------------------------------------------------------------------------------------------

def _limits(**kwargs) -> None:
    rate_limit.configure(signup="5/hour", key_create="20/hour", storage_uri="memory://", **kwargs)


def test_public_key_limit_is_per_key(cluster, api) -> None:
    secret = _secret(api)
    first, second = _public(api, secret)["api_key"], _public(api, secret)["api_key"]
    _limits(public_key="3/minute", public_ip="100/minute")
    codes = [_search(api, first).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    limited = _search(api, first)
    assert limited.json() == {"detail": "rate limit exceeded"} and int(limited.headers["retry-after"]) >= 1
    # the browser must be able to read the 429 and its Retry-After
    assert limited.headers["access-control-allow-origin"] == SHOP
    assert "Retry-After" in limited.headers["access-control-expose-headers"]
    assert _search(api, second).status_code == 200  # another key has its own count


def test_public_ip_limit_is_per_client_ip(cluster, api) -> None:
    secret = _secret(api)
    first, second = _public(api, secret)["api_key"], _public(api, secret)["api_key"]
    _limits(public_key="100/minute", public_ip="2/minute")
    assert [_search(api, first).status_code for _ in range(3)] == [200, 200, 429]
    assert _search(api, second).status_code == 429  # same client IP, different key
    app = api.app

    async def from_other_ip(scope, receive, send):  # this Starlette's TestClient cannot set the peer address
        await app({**scope, "client": ("203.0.113.9", 5000)}, receive, send)

    other_ip = TestClient(from_other_ip)
    assert _search(other_ip, first).status_code == 200
    assert _search(api, secret["X-API-Key"], None).status_code == 200  # secret keys skip the public limits


def test_public_limit_storage_holds_no_raw_key(cluster, api) -> None:
    secret = _secret(api)
    key = _public(api, secret)["api_key"]
    _search(api, key)
    assert key not in repr(vars(rate_limit.limiter._storage))  # noqa: SLF001


# ---- quota ----------------------------------------------------------------------------------------------------

def test_public_searches_count_toward_the_monthly_quota(cluster, api, backend, monkeypatch) -> None:
    monkeypatch.setattr(catalog, "usage", backend.usage())
    monkeypatch.setattr(catalog, "free_max_searches_per_month", 2)
    secret = _secret(api)
    key = _public(api, secret)["api_key"]
    assert [_search(api, key).status_code for _ in range(3)] == [200, 200, 429]
    refused = _search(api, key)
    assert refused.json()["code"] == "quota_exceeded"
    assert api.get("/v1/usage", headers=secret).json()["searches"] == 2
    assert api.get("/v1/usage", headers={"X-API-Key": key}).json()["code"] == "key_scope"


# ---- the route walk -------------------------------------------------------------------------------------------

PUBLIC_ROUTES = {
    ("POST", "/api/discovery/v1/catalog/search"), ("POST", "/api/discovery/v1/catalog/events"),
    ("POST", "/api/discovery/v1/catalog/suggest"),
}
DOCS_ROUTES = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}


@pytest.fixture(scope="module")
def real_app():
    saved = {
        name: getattr(catalog, name)
        for name in ("store", "client", "embedder", "signup_mode", "usage", "rebuilds", "rebuild_runner",
                     "merchandising", "query_log", "storage", "signup_verifier", "writer")
    }
    application = create_app()
    yield application
    for name, value in saved.items():
        setattr(catalog, name, value)


def _api_routes(app) -> list[tuple[str, APIRoute]]:
    """Every API route of the app with its full path.

    FastAPI keeps an included router as one entry in ``app.routes``, so the routes come from ``API_ROUTERS`` (what
    ``create_app`` mounts) plus those on the app itself; the OpenAPI check in the test catches a router left out.
    """
    from app.main import API_PREFIX, API_ROUTERS  # noqa: PLC0415

    routes = [(route.path, route) for route in app.routes if isinstance(route, APIRoute)]
    routes += [(API_PREFIX + route.path, route) for router in API_ROUTERS for route in router.routes if isinstance(route, APIRoute)]
    return routes


def test_every_route_refuses_public_keys_except_search_and_events(real_app) -> None:
    client = TestClient(real_app)
    headers = {"X-API-Key": "dpk_" + "a" * 43}
    seen_public = set()
    routes = _api_routes(real_app)
    documented = {(method.upper(), path) for path, item in real_app.openapi()["paths"].items() for method in item}
    enumerated = {(method, full_path) for full_path, route in routes if route.include_in_schema for method in route.methods}
    assert enumerated == documented  # no mounted router is missing from API_ROUTERS
    non_api = {r.path for r in real_app.routes if not isinstance(r, APIRoute) and hasattr(r, "path")}
    assert non_api == DOCS_ROUTES, f"unexpected non-API routes {non_api - DOCS_ROUTES}"
    for full_path, route in routes:
        path = full_path
        while "{" in path:
            start, end = path.index("{"), path.index("}")
            path = path[:start] + "x" + path[end + 1:]
        for method in route.methods:
            response = client.request(method, path, headers=headers)
            code = response.json().get("code") if response.headers.get("content-type", "").startswith("application/json") and isinstance(response.json(), dict) else None
            if (method, full_path) in PUBLIC_ROUTES:
                assert code != "key_scope", (method, full_path)
                seen_public.add((method, full_path))
            else:
                assert response.status_code == 403 and code == "key_scope", (method, full_path, response.status_code)
    assert seen_public == PUBLIC_ROUTES
    marked = {
        (method, full_path)
        for full_path, route in routes if getattr(route.endpoint, "public_key_allowed", False)
        for method in route.methods
    }
    assert marked == PUBLIC_ROUTES


# ---- store: deletion, migration, settings ---------------------------------------------------------------------

def test_account_deletion_removes_origin_rows(backend) -> None:
    store = backend.accounts()
    created = store.create_account("Acme")
    other = store.create_account("Other")
    store.create_public_key(created.account.account_id, [SHOP])
    store.create_public_key(other.account.account_id, [SHOP])
    assert backend.counts(created.account.account_id)["api_key_origins"] == 1
    backend.storage.purge_account(created.account.account_id)
    assert backend.query("SELECT account_id FROM api_key_origins") == [(other.account.account_id,)]


def test_store_rejects_bad_origin_counts_and_matches_kind_to_prefix(backend) -> None:
    store = backend.accounts()
    created = store.create_account("Acme")
    account_id = created.account.account_id
    for bad in ([], [f"https://s{i}.example.com" for i in range(21)]):
        with pytest.raises(ValueError):
            store.create_public_key(account_id, bad)
    public = store.create_public_key(account_id, [SHOP])
    assert store.authenticate(public.api_key) is None  # default deny for public keys
    authenticated = store.authenticate_key(public.api_key)
    assert authenticated is not None and authenticated.kind == "public" and authenticated.allowed_origins == (SHOP,)
    secret = store.authenticate_key(created.api_key)
    assert secret is not None and secret.kind == "secret" and secret.allowed_origins == ()
    assert store.public_origin_known(SHOP) is True and store.public_origin_known("https://x.example.com") is False
    # A stored kind that disagrees with the prefix does not authenticate.
    backend.query("UPDATE api_keys SET kind = 'secret' WHERE key_hint = ?", (public.key_hint,))
    assert store.authenticate_key(public.api_key) is None


def test_old_database_without_kind_migrates(tmp_path) -> None:
    path = tmp_path / "old.db"
    fresh = SqliteAccountStore(path)
    key = fresh.create_account("Acme")
    fresh.close()
    db = sqlite3.connect(path)
    db.executescript("""
        ALTER TABLE api_keys RENAME TO api_keys_new;
        CREATE TABLE api_keys (key_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL, key_hint TEXT NOT NULL,
                               created_at TEXT NOT NULL, revoked_at TEXT);
        INSERT INTO api_keys SELECT key_hash, account_id, key_hint, created_at, revoked_at FROM api_keys_new;
        DROP TABLE api_keys_new;
        DROP TABLE api_key_origins;
    """)
    db.commit()
    db.close()
    store = SqliteAccountStore(path)
    columns = {row[1] for row in sqlite3.connect(path).execute("PRAGMA table_info(api_keys)")}
    assert "kind" in columns
    authenticated = store.authenticate_key(key.api_key)
    assert authenticated is not None and authenticated.kind == "secret"
    assert store.authenticate(key.api_key) == key.account
    assert store.list_keys(key.account.account_id)[0].kind == "secret"


def test_public_rate_limit_settings() -> None:
    default = DiscoverySettings()
    assert (default.public_key_rate_limit, default.public_ip_rate_limit) == ("600/minute", "60/minute")
    settings = settings_from_env(
        {"DISCOVERY_PUBLIC_KEY_RATE_LIMIT": "5/second", "DISCOVERY_PUBLIC_IP_RATE_LIMIT": "7/minute"}
    )
    assert (settings.public_key_rate_limit, settings.public_ip_rate_limit) == ("5/second", "7/minute")
    for field in ("public_key_rate_limit", "public_ip_rate_limit"):
        for bad in ("lots", "5/fortnight", ""):
            with pytest.raises(ValueError):
                DiscoverySettings(**{field: bad})
    with pytest.raises(ValueError):
        rate_limit.configure(signup="5/hour", key_create="1/hour", storage_uri="memory://", public_ip="lots")


def test_cors_state_reaches_the_middleware_through_request_state(cluster, api) -> None:
    secret = _secret(api)
    key = _public(api, secret)["api_key"]
    # The header exists only if the dependency's request.state write is visible in scope["state"].
    assert _search(api, key).headers["access-control-allow-origin"] == SHOP
    assert datetime.now(timezone.utc)  # keeps the datetime import honest for future time-based cases


def test_every_route_belongs_to_exactly_one_plane() -> None:
    """A route not listed in app.planes.ROUTE_PLANES fails here, and so does a listed route that no longer exists."""
    from app.main import API_ROUTERS  # noqa: PLC0415
    from app.planes import ROUTE_PLANES, route_plane  # noqa: PLC0415

    enumerated = {
        (method, route.path) for router in API_ROUTERS for route in router.routes if isinstance(route, APIRoute)
        for method in route.methods
    }
    assert enumerated == set(ROUTE_PLANES), (enumerated ^ set(ROUTE_PLANES))
    for router in API_ROUTERS:
        for route in router.routes:
            if isinstance(route, APIRoute):
                route_plane(route)  # one plane for all of the route's methods
    data = {key for key, plane in ROUTE_PLANES.items() if plane == "data"}
    assert {("POST", path) for _, path in data} == {(m, p.removeprefix("/api/discovery")) for m, p in PUBLIC_ROUTES}
