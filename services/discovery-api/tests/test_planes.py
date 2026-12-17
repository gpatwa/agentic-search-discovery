"""DISCOVERY_ROLE: which routes each role mounts, and what runs in it (app/planes.py)."""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.planes import ROUTE_PLANES, UnassignedRoute, plane_routers, route_plane
from app.routes import catalog

PREFIX = "/api/discovery"
SAVED = ("store", "client", "embedder", "signup_mode", "usage", "rebuilds", "rebuild_runner", "merchandising",
         "query_log", "storage", "signup_verifier", "writer")


@pytest.fixture
def role_app(tmp_path, monkeypatch):
    """create_app for a role on a fresh SQLite accounts database; catalog's globals are restored afterwards."""
    saved = {name: getattr(catalog, name) for name in SAVED}
    monkeypatch.delenv("DISCOVERY_DATABASE_URL", raising=False)
    monkeypatch.setenv("DISCOVERY_ACCOUNTS_DB", str(tmp_path / "accounts.db"))
    made = []

    def make(role: str | None):
        if role is None:
            monkeypatch.delenv("DISCOVERY_ROLE", raising=False)
        else:
            monkeypatch.setenv("DISCOVERY_ROLE", role)
        from app.main import create_app  # noqa: PLC0415

        application = create_app()
        made.append(catalog.rebuild_runner)
        return application

    yield make
    for runner in made:
        if runner is not None:
            runner.shutdown()
    for name, value in saved.items():
        setattr(catalog, name, value)


def _call(client: TestClient, method: str, path: str):  # type: ignore[no-untyped-def]
    while "{" in path:
        start, end = path.index("{"), path.index("}")
        path = path[:start] + "x" + path[end + 1:]
    return client.request(method, PREFIX + path, headers={"X-API-Key": "dsk_" + "a" * 43}, json={})


@pytest.mark.parametrize("role", ["control", "data"])
def test_a_role_mounts_only_its_plane_and_the_rest_is_404(role_app, role) -> None:
    client = TestClient(role_app(role))
    for (method, path), plane in ROUTE_PLANES.items():
        response = _call(client, method, path)
        unmounted = response.status_code == 404 and response.json() == {"detail": "Not Found"}
        if plane == role:
            assert not unmounted or "{" in path or path == "/v1/mcp", (method, path)  # MCP answers 404 while off
        else:
            assert unmounted, (method, path, response.status_code)
    assert client.get("/health").status_code == 200
    ready = client.get("/ready")
    assert ready.status_code == 200 and ready.json()["role"] == role


def test_all_is_the_default_and_mounts_every_route(role_app) -> None:
    application = role_app(None)
    from app.main import API_ROUTERS  # noqa: PLC0415

    hidden = {
        (method, route.path) for router in API_ROUTERS for route in router.routes
        if isinstance(route, APIRoute) and not route.include_in_schema for method in route.methods
    }
    documented = {
        (m.upper(), p) for p, item in application.openapi()["paths"].items() if p.startswith(PREFIX) for m in item
    }
    assert documented == {(m, PREFIX + p) for m, p in ROUTE_PLANES if (m, p) not in hidden}
    assert TestClient(application).get("/ready").json()["role"] == "all"
    assert catalog.rebuild_runner is not None


def test_only_the_data_plane_runs_no_rebuilds(role_app) -> None:
    role_app("data")
    assert catalog.rebuild_runner is None and catalog.rebuilds is not None
    role_app("control")
    assert catalog.rebuild_runner is not None


def test_data_plane_keeps_public_key_and_cors_rules(role_app) -> None:
    client = TestClient(role_app("data"))
    # A public key is not refused by scope on search or events (no OpenSearch here, so the catalogue answers 503).
    for path in ("/v1/catalog/search", "/v1/catalog/events"):
        response = client.post(PREFIX + path, headers={"X-API-Key": "dpk_" + "a" * 43,
                                                        "Origin": "https://shop.example"}, json={"query": "x"})
        assert response.json().get("code") != "key_scope", path
    preflight = client.options(f"{PREFIX}/v1/catalog/search", headers={
        "Origin": "https://shop.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in preflight.headers  # no public key lists this origin


def test_an_unassigned_route_fails_fast() -> None:
    from fastapi import APIRouter  # noqa: PLC0415

    router = APIRouter()

    @router.get("/v1/new-thing")
    def new_thing() -> dict:  # pragma: no cover - never called
        return {}

    route = next(r for r in router.routes if isinstance(r, APIRoute))
    with pytest.raises(UnassignedRoute):
        route_plane(route)
    with pytest.raises(UnassignedRoute):
        plane_routers([router], "data")
    assert plane_routers([router], "all") == (router,)
