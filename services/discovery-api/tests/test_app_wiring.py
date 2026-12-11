"""The deployed entry point serves the mounted routes over the seeded fictional catalog."""

from fastapi.testclient import TestClient

from app.demo_data import DEMO_SEED, load_demo_catalog
from app.main import API_PREFIX, create_app


def _context(**overrides):
    base = {
        "tenant_id": "tenant-01",
        "principal_id": "user-0001",
        "request_id": "request-wiring-001",
        "purpose": "search",
        "locale": "en-US",
        "device": "web",
        "age": 16,
    }
    return {**base, **overrides}


def test_health_and_mounted_search_return_demo_results() -> None:
    client = TestClient(create_app())

    assert client.get("/health").json() == {"service": "discovery-api", "status": "ok"}
    response = client.post(f"{API_PREFIX}/v1/search", json={"query": "adventure", "context": _context()})

    assert response.status_code == 200
    body = response.json()
    assert body["error"] is None
    assert body["total_matches"] >= 1
    assert all(item["experience_id"].startswith("exp-") for item in body["results"])


def test_home_feed_is_served_for_a_demo_user() -> None:
    client = TestClient(create_app())

    response = client.post(f"{API_PREFIX}/v1/home", json={"context": _context(purpose="home")})

    assert response.status_code == 200
    assert response.json()["results"]


def test_routes_exist_only_under_the_prefix() -> None:
    client = TestClient(create_app())

    assert client.post("/v1/search", json={"query": "adventure", "context": _context()}).status_code == 404


def test_the_web_clients_old_age_band_field_is_rejected() -> None:
    client = TestClient(create_app())
    context = {key: value for key, value in _context().items() if key != "age"} | {"age_band": "teen"}

    assert client.post(f"{API_PREFIX}/v1/search", json={"query": "adventure", "context": context}).status_code == 422


def test_unknown_tenant_gets_no_results() -> None:
    client = TestClient(create_app())

    response = client.post(
        f"{API_PREFIX}/v1/search",
        json={"query": "adventure", "context": _context(tenant_id="tenant-unknown")},
    )

    assert response.status_code == 200
    assert response.json()["results"] == []


def test_demo_catalog_is_deterministic_fictional_and_skips_unindexable_records() -> None:
    experiences, documents, users = load_demo_catalog()
    again = load_demo_catalog(DEMO_SEED)

    assert [d.experience_id for d in documents] == [d.experience_id for d in again[1]]
    assert 0 < len(documents) < len(experiences)
    assert all(d.synthetic for d in documents)
    assert all(user.synthetic for user in users)


def test_app_starts_with_a_local_embedding_model_and_keeps_its_fallback_lexical(monkeypatch) -> None:
    """Regression: the 768-dimension model was handed to the 384-dimension in-memory fallback and startup failed."""
    from app.routes import catalog, home, products, search

    for module in (home, products, search):  # create_app replaces these; put them back after the test
        monkeypatch.setattr(module, "service", module.service)
    for name in ("store", "client", "signup_mode", "signup_verifier", "embedder", "vector_weight", "cjk_vector_weight", "query_log", "merchandising"):
        monkeypatch.setattr(catalog, name, getattr(catalog, name))
    for name, value in {
        "DISCOVERY_NO_MODEL": "false",
        "DISCOVERY_SEARCH_BACKEND": "opensearch",
        "DISCOVERY_OPENSEARCH_URL": "http://localhost:9200",
        "DISCOVERY_EMBEDDING_PROVIDER": "local",
        "DISCOVERY_EMBEDDING_DIMENSIONS": "768",
    }.items():
        monkeypatch.setenv(name, value)

    create_app()  # no network call at construction

    assert search.service._embedder is None
    assert search.service._remote_embedder.dimensions == 768
    assert search.service._features.hybrid is True
    assert catalog.embedder is not None and catalog.embedder.dimensions == 768  # customer catalogues are hybrid too

    monkeypatch.setenv("DISCOVERY_FEATURE_HYBRID", "false")
    create_app()
    assert catalog.embedder is None


def test_catalogue_api_is_mounted_but_off_without_a_database(monkeypatch, tmp_path) -> None:
    from app.routes import catalog, home, products, search

    for module in (search, products, home):
        monkeypatch.setattr(module, "service", module.service)
    for name in ("store", "client", "signup_mode", "signup_verifier", "embedder", "vector_weight", "cjk_vector_weight", "query_log", "merchandising"):
        monkeypatch.setattr(catalog, name, getattr(catalog, name))
    monkeypatch.delenv("DISCOVERY_ACCOUNTS_DB", raising=False)
    client = TestClient(create_app())
    assert client.post(f"{API_PREFIX}/v1/accounts", json={"name": "Acme"}).status_code == 404
    assert client.get(f"{API_PREFIX}/v1/account", headers={"X-API-Key": "dsk_x"}).status_code == 503

    monkeypatch.setenv("DISCOVERY_ACCOUNTS_DB", str(tmp_path / "a.db"))
    monkeypatch.setenv("DISCOVERY_SIGNUP_MODE", "open")
    create_app()
    assert catalog.store is not None and catalog.signup_mode == "open"
    assert catalog.query_log is not None  # on by default with an accounts database
    assert catalog.merchandising is not None
    monkeypatch.setenv("DISCOVERY_QUERY_LOG_ENABLED", "false")
    create_app()
    assert catalog.query_log is None
    assert catalog.client is None  # the in-memory backend has no cluster, so catalogue routes still answer 503


def test_shutdown_stops_the_rebuild_runner_without_waiting(monkeypatch, tmp_path) -> None:
    from app.routes import catalog

    for name in ("store", "client", "signup_mode", "signup_verifier", "embedder", "vector_weight", "cjk_vector_weight",
                 "query_log", "merchandising", "rebuilds", "rebuild_runner", "usage"):
        monkeypatch.setattr(catalog, name, getattr(catalog, name))
    monkeypatch.setenv("DISCOVERY_ACCOUNTS_DB", str(tmp_path / "a.db"))
    app = create_app()
    runner = catalog.rebuild_runner
    assert runner is not None
    calls = []
    monkeypatch.setattr(runner, "shutdown", lambda **kw: calls.append(kw))
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert calls == []
    assert calls == [{}]  # the default: cancel queued work, do not wait for a running job
