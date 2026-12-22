"""Background index rebuilds: jobs, progress, the account lease, and the 409s writes get while one runs."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from tests.test_catalog_api import (  # noqa: F401 - fixtures
    FakeCluster,
    FakeEmbedder,
    InlineExecutor,
    _job,
    _product,
    _sign_up,
    _sofa_catalogue,
    cluster,
    model,
)

from app.accounts import RebuildActive, RebuildStore
from app.config import DiscoverySettings, settings_from_env
from app.opensearch import products as product_module
from app.opensearch.client import OpenSearchClient, OpenSearchError, OpenSearchUnavailable
from app.opensearch.products import EmbeddingSpec, rebuild_product_index
from app.routes import catalog
from app.routes.rebuild_runner import RebuildRunner
from app.security import rate_limit


@pytest.fixture
def api() -> TestClient:
    app = FastAPI()
    app.include_router(catalog.router)
    rate_limit.install(app)
    return TestClient(app)


def _account(api: TestClient) -> tuple[dict, dict]:
    account = _sign_up(api, "Acme")
    key = {"X-API-Key": account["api_key"]}
    _sofa_catalogue(api, key)
    return account, key


def _profile(api: TestClient, key: dict, profile: str = "exact") -> httpx.Response:
    return api.put("/v1/account/vector-profile", headers=key, json={"vector_profile": profile})


# The job ----------------------------------------------------------------------------------------------------------

def test_a_profile_change_answers_202_with_a_job_that_succeeds(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    started = _profile(api, key)
    assert started.status_code == 202
    body = started.json()
    assert body["vector_profile"] == "exact"
    assert body["job"]["job_id"].startswith("rb-") and body["job"]["status"] == "queued"
    assert body["job"]["vector_profile"] == "exact"

    job = _job(api, key, started)
    assert (job["status"], job["documents_total"], job["documents_done"], job["reused_vectors"], job["error"]) == (
        "succeeded", 3, 3, True, None
    )
    assert job["started_at"] and job["finished_at"]
    assert api.get("/v1/catalog/rebuilds", headers=key).json()["jobs"] == [job]
    assert api.get("/v1/account", headers=key).json()["rebuild_in_progress"] is False


def test_reindex_without_an_index_answers_200_with_no_job(cluster, model, api) -> None:  # noqa: F811
    key = {"X-API-Key": _sign_up(api, "Acme")["api_key"]}
    response = api.post("/v1/catalog/reindex", headers=key)
    assert response.status_code == 200 and response.json() == {"vector_profile": "accurate", "job": None}


def test_listing_is_latest_first_bounded_and_keeps_fifty(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    for _ in range(55):
        job = catalog.rebuilds.create(account["account_id"], "exact")
        catalog.rebuilds.finish(job.job_id, ok=True, documents=3)
    listed = api.get("/v1/catalog/rebuilds?limit=50", headers=key).json()["jobs"]
    assert len(listed) == 50
    assert [j["created_at"] for j in listed] == sorted((j["created_at"] for j in listed), reverse=True)
    assert len(api.get("/v1/catalog/rebuilds", headers=key).json()["jobs"]) == 10
    assert api.get("/v1/catalog/rebuilds?limit=51", headers=key).status_code == 422
    assert api.get("/v1/catalog/rebuilds?limit=0", headers=key).status_code == 422


def test_jobs_are_scoped_to_their_account(cluster, model, api) -> None:  # noqa: F811
    _, key_a = _account(api)
    key_b = {"X-API-Key": _sign_up(api, "Other")["api_key"]}
    job = _job(api, key_a, _profile(api, key_a))
    assert api.get(f"/v1/catalog/rebuilds/{job['job_id']}", headers=key_b).status_code == 404
    assert api.get("/v1/catalog/rebuilds", headers=key_b).json() == {"jobs": []}
    assert api.get("/v1/catalog/rebuilds/rb-000000000000", headers=key_a).status_code == 404
    assert api.get("/v1/catalog/rebuilds").status_code == 401


def test_reused_vectors_false_when_products_are_embedded_again(cluster, model, api, monkeypatch) -> None:  # noqa: F811
    _, key = _account(api)
    other = FakeEmbedder()
    other.model_version = "fake-model-v2-d8"
    monkeypatch.setattr(catalog, "embedder", other)
    job = _job(api, key, api.post("/v1/catalog/reindex", headers=key))
    assert (job["status"], job["reused_vectors"], job["documents_done"]) == ("succeeded", False, 3)
    assert other.documents_embedded == 3


# Progress ---------------------------------------------------------------------------------------------------------

def _loaded_cluster(count: int) -> tuple[OpenSearchClient, FakeCluster, str]:
    fake = FakeCluster()
    client = OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(fake))
    alias = "acct"
    spec = EmbeddingSpec("fake-model-d8", 8, "accurate")
    product_module.create_aliased_index(client, alias, spec)
    product_module.load_products(
        client, [product_module.ProductRecord(product_id=f"P{i:02d}", locale="us", title=f"sofa {i}") for i in range(count)],
        alias, embed=FakeEmbedder().embed_documents,
    )
    return client, fake, alias


def test_progress_is_reported_per_batch_when_products_are_embedded_again(monkeypatch) -> None:
    monkeypatch.setattr(product_module, "BATCH_SIZE", 2)
    client, _, alias = _loaded_cluster(5)
    seen: list[tuple[int, int]] = []
    other = FakeEmbedder()
    other.model_version = "fake-model-v2-d8"
    result = rebuild_product_index(
        client, alias, EmbeddingSpec(other.model_version, 8, "accurate"), embed=other.embed_documents,
        progress=lambda done, total: seen.append((done, total)),
    )
    assert result is not None and result.documents == 5 and not result.reused_vectors
    assert seen == [(0, 5), (2, 5), (4, 5), (5, 5)]


def test_progress_comes_from_the_cluster_task_when_vectors_are_copied(cluster) -> None:  # noqa: F811
    client, fake, alias = _loaded_cluster(4)
    fake.task_running_polls = 2
    seen: list[tuple[int, int]] = []
    result = rebuild_product_index(
        client, alias, EmbeddingSpec("fake-model-d8", 8, "exact"), progress=lambda d, t: seen.append((d, t)),
        poll_seconds=0,
    )
    assert result is not None and result.reused_vectors
    assert seen == [(0, 4), (2, 4), (2, 4), (4, 4)]


def test_a_failed_reindex_task_deletes_the_new_index_and_raises() -> None:
    client, fake, alias = _loaded_cluster(2)
    (old,) = fake.indexes
    fake.fail_task = True
    with pytest.raises(OpenSearchError, match="failures"):
        rebuild_product_index(client, alias, EmbeddingSpec("fake-model-d8", 8, "exact"), poll_seconds=0)
    assert set(fake.indexes) == {old} and fake.resolve(alias) == old


def test_a_task_that_ends_with_an_error_is_a_failure() -> None:
    client, fake, alias = _loaded_cluster(2)
    original = client.task_status
    client.task_status = lambda task: {**original(task), "error": {"type": "task_cancelled"}}  # type: ignore[method-assign]
    with pytest.raises(OpenSearchError, match="task_cancelled"):
        rebuild_product_index(client, alias, EmbeddingSpec("fake-model-d8", 8, "exact"), poll_seconds=0)


def test_a_failing_task_fails_the_job_and_leaves_the_old_index_serving(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    (old,) = cluster.indexes
    cluster.fail_task = True
    job = _job(api, key, _profile(api, key, "compact"))
    assert job["status"] == "failed" and job["error"] == "OpenSearchError: reindex had 1 failures"
    assert job["finished_at"]
    assert set(cluster.indexes) == {old}
    found = api.post("/v1/catalog/search", headers=key, json={"query": "couch"}).json()
    assert found["results"][0]["product_id"] == "P1"
    state = api.get("/v1/account", headers=key).json()
    assert (state["reindex_needed"], state["rebuild_in_progress"]) == (True, False)
    # The failure freed the account: a retry runs.
    cluster.fail_task = False
    assert _job(api, key, api.post("/v1/catalog/reindex", headers=key))["status"] == "succeeded"


def test_an_embedding_failure_fails_the_job_with_a_short_error(cluster, model, api, monkeypatch) -> None:  # noqa: F811
    _, key = _account(api)
    other = FakeEmbedder()
    other.model_version = "fake-model-v2-d8"
    other.fail = True
    monkeypatch.setattr(catalog, "embedder", other)
    job = _job(api, key, api.post("/v1/catalog/reindex", headers=key))
    assert job["status"] == "failed" and job["error"] == "EmbeddingError: model server down"


# One rebuild at a time --------------------------------------------------------------------------------------------

def test_a_second_rebuild_while_one_is_active_answers_409_with_that_job(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    active = catalog.rebuilds.create(account["account_id"], "exact")
    for response in (api.post("/v1/catalog/reindex", headers=key), _profile(api, key, "exact")):
        assert response.status_code == 409
        assert response.json()["job"]["job_id"] == active.job_id and response.json()["detail"]
    assert api.get("/v1/account", headers=key).json()["rebuild_in_progress"] is True


def test_a_profile_change_is_refused_before_it_is_stored_while_a_rebuild_is_active(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    catalog.rebuilds.create(account["account_id"], "accurate")
    assert _profile(api, key, "compact").status_code == 409
    assert api.get("/v1/account", headers=key).json()["vector_profile"] == "accurate"


def test_the_job_store_refuses_a_second_active_job_across_connections(backend) -> None:
    first, second = backend.rebuilds(), backend.another().rebuilds()
    job = first.create("acct-1", "accurate")
    with pytest.raises(RebuildActive) as refused:
        second.create("acct-1", "exact")
    assert refused.value.job.job_id == job.job_id
    other = second.create("acct-2", "exact")  # another account is independent
    assert other.job_id != job.job_id
    first.finish(job.job_id, ok=True, documents=1)
    assert second.create("acct-1", "exact").status == "queued"  # a finished job frees the account


def test_many_threads_creating_at_once_leave_exactly_one_job(backend) -> None:
    stores = [backend.another().rebuilds() for _ in range(4)]
    created: list[str] = []
    refused: list[str] = []

    def attempt(store: RebuildStore) -> None:
        try:
            created.append(store.create("acct-1", "accurate").job_id)
        except RebuildActive:
            refused.append("x")

    threads = [threading.Thread(target=attempt, args=(stores[i % 4],)) for i in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(created) == 1 and len(refused) == 11


def test_fail_stale_marks_old_running_and_queued_jobs_interrupted(backend) -> None:
    now = [1000.0]
    store = backend.rebuilds(clock=lambda: now[0])
    running = store.create("acct-1", "accurate")
    assert store.mark_running(running.job_id)
    queued = store.create("acct-2", "accurate")
    now[0] = 1100.0
    store.heartbeat(running.job_id)
    assert store.fail_stale(150) == 0  # nothing is past the cutoff yet

    now[0] = 1200.0
    assert store.fail_stale(150) == 1  # the queued job was created more than 150 s ago; the running one beat at 1100
    ended = store.get("acct-2", queued.job_id)
    assert (ended.status, ended.error) == ("failed", "interrupted") and ended.finished_at is not None
    assert store.get("acct-1", running.job_id).status == "running"

    now[0] = 1300.0
    assert store.fail_stale(150) == 1  # the running job stopped beating
    stale = store.get("acct-1", running.job_id)
    assert (stale.status, stale.error) == ("failed", "interrupted")
    assert store.active("acct-1") is None  # the account can rebuild again


def _owners(backend) -> set[str]:
    return {row[0] for row in backend.query("SELECT owner_id FROM rebuild_owners")}


def test_a_job_queued_long_ago_survives_while_its_owner_is_fresh(backend) -> None:
    now = [1000.0]
    mine = backend.rebuilds(clock=lambda: now[0])
    mine.touch_owner("owner-a", "host-a")
    job = mine.create("acct-1", "accurate", "owner-a")
    now[0] = 1900.0  # queued 900 s ago, far over 3 leases of 60 s, but its owner beat just now
    mine.touch_owner("owner-a", "host-a")
    starting = backend.another().rebuilds(clock=lambda: now[0])  # a new process starting up
    starting.touch_owner("owner-b", "host-b")
    assert starting.fail_stale(180) == 0
    assert mine.get("acct-1", job.job_id).status == "queued"
    assert _owners(backend) == {"owner-a", "owner-b"}


def test_a_queued_job_whose_owner_went_quiet_is_failed(backend) -> None:
    now = [1000.0]
    store = backend.rebuilds(clock=lambda: now[0])
    store.touch_owner("owner-a", "host-a")
    job = store.create("acct-1", "accurate", "owner-a")
    now[0] = 1100.0
    assert store.fail_stale(150) == 0  # last seen 100 s ago
    now[0] = 1200.0
    assert store.fail_stale(150) == 1
    ended = store.get("acct-1", job.job_id)
    assert (ended.status, ended.error) == ("failed", "interrupted")


def test_a_queued_job_without_an_owner_row_falls_back_to_its_age(backend) -> None:
    now = [1000.0]
    store = backend.rebuilds(clock=lambda: now[0])
    legacy = store.create("acct-1", "accurate")  # no owner id at all
    orphan = store.create("acct-2", "accurate", "owner-gone")  # an owner id with no row
    now[0] = 1100.0
    young = store.create("acct-3", "accurate", "owner-gone")
    now[0] = 1200.0
    assert store.fail_stale(150) == 2  # the two created at 1000; the one created at 1100 is under 150 s old
    assert store.get("acct-1", legacy.job_id).status == "failed"
    assert store.get("acct-2", orphan.job_id).status == "failed"
    assert store.get("acct-3", young.job_id).status == "queued"


def test_running_jobs_are_judged_by_their_heartbeat_not_their_owner(backend) -> None:
    now = [1000.0]
    store = backend.rebuilds(clock=lambda: now[0])
    store.touch_owner("owner-a", "host-a")
    expired = store.create("acct-1", "accurate", "owner-a")
    fresh = store.create("acct-2", "accurate", "owner-a")
    assert store.mark_running(expired.job_id) and store.mark_running(fresh.job_id)
    now[0] = 1100.0
    store.heartbeat(fresh.job_id)
    store.touch_owner("owner-a", "host-a")  # the owner is alive, but one job stopped beating
    now[0] = 1200.0
    assert store.fail_stale(150) == 1
    assert store.get("acct-1", expired.job_id).status == "failed"
    assert store.get("acct-2", fresh.job_id).status == "running"
    store.remove_owner("owner-a")  # a missing owner does not matter to a running job
    assert store.fail_stale(150) == 0
    assert store.get("acct-2", fresh.job_id).status == "running"


def test_the_sweep_deletes_old_owner_rows_and_keeps_fresh_ones(backend) -> None:
    now = [1000.0]
    store = backend.rebuilds(clock=lambda: now[0])
    store.touch_owner("old", "host-a")
    now[0] = 1100.0
    store.touch_owner("fresh", "host-b")
    store.touch_owner("fresh", "host-b")  # touching again updates, never duplicates
    now[0] = 1200.0
    store.fail_stale(150)
    assert _owners(backend) == {"fresh"}
    store.remove_owner("fresh")
    assert _owners(backend) == set()


def test_a_runner_registers_its_owner_and_shutdown_removes_it(backend) -> None:
    now = [1000.0]
    store = backend.rebuilds(clock=lambda: now[0])
    runner = RebuildRunner(
        store, lambda job, progress, before_swap: None, lease_seconds=60, executor=InlineExecutor(), owner_id="runner-1"
    )
    try:
        assert _owners(backend) == {"runner-1"}
        job = runner.submit("acct-1", "accurate")
        assert store.get("acct-1", job.job_id).status == "succeeded"  # inline: it ran
    finally:
        runner.shutdown()
    assert _owners(backend) == set()

    queued = store.create("acct-2", "accurate", "runner-1")  # left queued by the runner that stopped
    now[0] = 1100.0
    assert store.fail_stale(180) == 0
    now[0] = 1200.0
    assert store.fail_stale(180) == 1
    assert store.get("acct-2", queued.job_id).status == "failed"


def test_a_runner_beat_keeps_its_queued_job_alive(backend) -> None:
    now = [1000.0]
    store = backend.rebuilds(clock=lambda: now[0])
    runner = RebuildRunner(store, lambda job, progress, before_swap: None, lease_seconds=3600, executor=ThreadPoolExecutor(1))
    try:
        job = store.create("acct-1", "accurate", runner.owner_id)
        now[0] = 1500.0
        runner.beat()
        assert backend.another().rebuilds(clock=lambda: now[0]).fail_stale(180) == 0
        assert store.get("acct-1", job.job_id).status == "queued"
    finally:
        runner.shutdown()


def test_a_sqlite_file_from_before_owners_opens_and_its_queued_job_has_no_owner(tmp_path) -> None:
    import sqlite3

    from app.accounts.rebuilds import SqliteRebuildStore

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE rebuild_jobs (
                job_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, vector_profile TEXT NOT NULL, status TEXT NOT NULL,
                documents_total INTEGER, documents_done INTEGER NOT NULL DEFAULT 0, reused_vectors INTEGER, error TEXT,
                created_at REAL NOT NULL, started_at REAL, finished_at REAL, heartbeat_at REAL NOT NULL
            );
            INSERT INTO rebuild_jobs (job_id, account_id, vector_profile, status, created_at, heartbeat_at)
            VALUES ('rb-old', 'acct-1', 'accurate', 'queued', 1000, 1000);
            """
        )
    connection.close()
    now = [1100.0]
    store = SqliteRebuildStore(path, clock=lambda: now[0])
    try:
        assert store.get("acct-1", "rb-old").status == "queued"
        assert store.fail_stale(150) == 0
        now[0] = 1200.0
        assert store.fail_stale(150) == 1  # no owner row: judged by age
        assert store.get("acct-1", "rb-old").error == "interrupted"
        store.touch_owner("o", "h")
        store.remove_owner("o")
    finally:
        store.close()


def test_an_interrupted_job_cannot_be_resurrected_by_its_worker(backend) -> None:
    now = [1000.0]
    store = backend.rebuilds(clock=lambda: now[0])
    job = store.create("acct-1", "accurate")
    now[0] += 1000
    assert store.fail_stale(100) == 1
    assert store.mark_running(job.job_id) is False
    store.finish(job.job_id, ok=True, documents=5)
    assert store.get("acct-1", job.job_id).status == "failed"


# The lease --------------------------------------------------------------------------------------------------------

def test_lease_is_exclusive_expires_and_can_be_taken_over(backend) -> None:
    now = [100.0]
    first = backend.rebuilds(clock=lambda: now[0])
    second = backend.another().rebuilds(clock=lambda: now[0])
    assert first.acquire("acct", "h1", "rebuild", 10)
    assert not second.acquire("acct", "h2", "write", 10)
    assert second.holder_purpose("acct") == "rebuild"
    assert first.acquire("acct", "h1", "rebuild", 10)  # the holder may re-take its own
    now[0] += 9
    assert first.renew("acct", "h1", 10) and not second.acquire("acct", "h2", "write", 10)  # renewed to 119
    now[0] += 11
    assert second.holder_purpose("acct") is None  # expired
    assert second.acquire("acct", "h2", "write", 10)
    assert second.holder_purpose("acct") == "write"
    assert not first.renew("acct", "h1", 10)  # h1 learns it lost the lease
    first.release("acct", "h1")  # releasing someone else's lease does nothing
    assert second.holder_purpose("acct") == "write"
    second.release("acct", "h2")
    assert first.holder_purpose("acct") is None and first.acquire("acct", "h1", "rebuild", 10)


def test_leases_are_per_account(backend) -> None:
    store = backend.rebuilds()
    assert store.acquire("a", "h1", "rebuild", 10) and store.acquire("b", "h2", "write", 10)


# Writes during a rebuild ------------------------------------------------------------------------------------------

def test_loads_and_deletes_answer_409_with_retry_after_while_a_rebuild_holds_the_lease(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    job = catalog.rebuilds.create(account["account_id"], "exact")
    assert catalog.rebuilds.acquire(account["account_id"], "another-process", "rebuild", 60)

    load = api.put("/v1/catalog/products", headers=key, json={"products": [_product("P9", "new sofa")]})
    assert load.status_code == 409 and load.headers["Retry-After"] == "5" and load.headers["X-Rebuild-Job"] == job.job_id
    assert "rebuild is in progress" in load.json()["detail"]
    assert api.delete("/v1/catalog/products/P1", headers=key).status_code == 409
    # Search is unaffected, and nothing was written.
    assert api.post("/v1/catalog/search", headers=key, json={"query": "couch"}).json()["results"][0]["product_id"] == "P1"
    assert len(cluster.docs(f"discovery-products-v2-{account['account_id']}")) == 3

    catalog.rebuilds.release(account["account_id"], "another-process")
    assert api.put("/v1/catalog/products", headers=key, json={"products": [_product("P9", "new sofa")]}).status_code == 200


def test_a_write_waits_briefly_for_another_process_then_answers_409(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    assert catalog.rebuilds.acquire(account["account_id"], "another-process", "write", 60)
    response = api.put("/v1/catalog/products", headers=key, json={"products": [_product("P9", "new sofa")]})
    assert response.status_code == 409 and response.headers["Retry-After"] == "1"


def test_an_expired_lease_does_not_block_writes(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    assert catalog.rebuilds.acquire(account["account_id"], "dead-process", "rebuild", -1)
    assert api.put("/v1/catalog/products", headers=key, json={"products": [_product("P9", "x sofa")]}).status_code == 200


def test_a_write_releases_its_lease_even_when_it_fails(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    cluster.fail = True
    assert api.put("/v1/catalog/products", headers=key, json={"products": [_product("P9", "x")]}).status_code == 503
    cluster.fail = False
    assert catalog.rebuilds.holder_purpose(account["account_id"]) is None


def test_a_rebuild_waits_for_an_in_flight_write_then_proceeds(cluster, model, api, monkeypatch) -> None:  # noqa: F811
    account, key = _account(api)
    store = catalog.rebuilds
    assert store.acquire(account["account_id"], "writer", "write", 60)
    polls: list[float] = []

    def sleep(seconds: float) -> None:
        polls.append(seconds)
        if len(polls) == 3:
            store.release(account["account_id"], "writer")  # the write finished

    monkeypatch.setattr(
        catalog, "rebuild_runner", RebuildRunner(store, catalog.run_rebuild, executor=InlineExecutor(), sleep=sleep)
    )
    job = _job(api, key, _profile(api, key))
    assert job["status"] == "succeeded" and len(polls) == 3
    assert store.holder_purpose(account["account_id"]) is None  # the rebuild released it


def test_a_rebuild_that_cannot_get_the_lease_fails_as_account_busy(cluster, model, api, monkeypatch) -> None:  # noqa: F811
    account, key = _account(api)
    assert catalog.rebuilds.acquire(account["account_id"], "writer", "write", 60)
    monkeypatch.setattr(
        catalog, "rebuild_runner",
        RebuildRunner(
            catalog.rebuilds, catalog.run_rebuild, executor=InlineExecutor(), sleep=lambda _: None,
            busy_wait_seconds=0.2, busy_poll_seconds=0.05,
        ),
    )
    job = _job(api, key, _profile(api, key))
    assert (job["status"], job["error"]) == ("failed", "account busy")
    assert len(cluster.indexes) == 1  # nothing was built


# Real threads -----------------------------------------------------------------------------------------------------

def test_the_request_returns_while_the_job_runs_in_a_worker_thread(cluster, model, api, monkeypatch) -> None:  # noqa: F811
    account, key = _account(api)
    started, proceed = threading.Event(), threading.Event()

    def slow(job, progress, before_swap):  # type: ignore[no-untyped-def]
        started.set()
        assert proceed.wait(5)
        return catalog.run_rebuild(job, progress, before_swap)

    runner = RebuildRunner(catalog.rebuilds, slow, workers=1, lease_seconds=60)
    monkeypatch.setattr(catalog, "rebuild_runner", runner)
    try:
        response = _profile(api, key)
        assert response.status_code == 202
        job_id = response.json()["job"]["job_id"]
        assert started.wait(5)
        assert api.get(f"/v1/catalog/rebuilds/{job_id}", headers=key).json()["status"] == "running"
        assert api.get("/v1/account", headers=key).json()["rebuild_in_progress"] is True
        # Search works; a load is held off; a second rebuild is refused.
        assert api.post("/v1/catalog/search", headers=key, json={"query": "couch"}).json()["results"]
        load = api.put("/v1/catalog/products", headers=key, json={"products": [_product("P9", "x")]})
        assert load.status_code == 409 and load.headers["X-Rebuild-Job"] == job_id
        assert api.post("/v1/catalog/reindex", headers=key).status_code == 409
        proceed.set()
        assert runner.wait(5)
        assert api.get(f"/v1/catalog/rebuilds/{job_id}", headers=key).json()["status"] == "succeeded"
        assert api.put("/v1/catalog/products", headers=key, json={"products": [_product("P9", "x")]}).status_code == 200
    finally:
        proceed.set()
        runner.shutdown(wait_for_jobs=True)


def test_a_job_that_raises_is_recorded_as_failed_with_a_bounded_message(backend) -> None:
    store = backend.rebuilds()

    def boom(job, progress, before_swap):  # type: ignore[no-untyped-def]
        raise RuntimeError("x" * 1000)

    with ThreadPoolExecutor(max_workers=1) as pool:
        runner = RebuildRunner(store, boom, executor=pool)
        job = runner.submit("acct", "accurate")
        assert runner.wait(5)
    ended = store.get("acct", job.job_id)
    assert ended.status == "failed" and len(ended.error) == 300 and ended.error.startswith("RuntimeError: xxx")
    assert store.holder_purpose("acct") is None


# Settings ---------------------------------------------------------------------------------------------------------

def test_rebuild_settings_default_validate_and_read_from_env() -> None:
    default = DiscoverySettings()
    assert (default.rebuild_workers, default.rebuild_lease_seconds) == (1, 60)
    env = settings_from_env({"DISCOVERY_REBUILD_WORKERS": "4", "DISCOVERY_REBUILD_LEASE_SECONDS": "120"})
    assert (env.rebuild_workers, env.rebuild_lease_seconds) == (4, 120)
    for field, bad in (("rebuild_workers", 0), ("rebuild_workers", 9), ("rebuild_lease_seconds", 14),
                       ("rebuild_lease_seconds", 3601)):
        with pytest.raises(ValidationError):
            DiscoverySettings(**{field: bad})


def test_a_rebuild_in_another_process_reaches_this_processs_cache(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    assert api.get("/v1/account", headers=key).json()["index_vector_profile"] == "accurate"  # now cached here
    index = catalog.product_index_for(account["account_id"])
    seen = (dict(catalog._index_specs), dict(catalog._attribute_types), dict(catalog._cached_swap))

    assert _job(api, key, _profile(api, key, "exact"))["status"] == "succeeded"
    # This process forgets the rebuild, as another API process that did not run it would.
    for cache, before in zip((catalog._index_specs, catalog._attribute_types, catalog._cached_swap), seen):
        cache.clear()
        cache.update(before)
    assert catalog._index_specs[index].profile == "accurate"

    shown = api.get("/v1/account", headers=key).json()
    assert (shown["index_vector_profile"], shown["reindex_needed"]) == ("exact", False)


def test_a_new_rebuild_clears_only_its_own_accounts_dead_job(backend) -> None:
    now = [1000.0]
    store = backend.rebuilds(clock=lambda: now[0])
    dead = store.create("acct-1", "accurate")
    assert store.mark_running(dead.job_id)  # its process died: no heartbeat from here on
    other = store.create("acct-2", "accurate")  # queued just as long, in a process that is only busy
    runner = RebuildRunner(store, lambda job, progress, before_swap: None, lease_seconds=60, executor=InlineExecutor())

    now[0] = 1100.0  # within 3 x 60 s: the job may still be alive
    with pytest.raises(RebuildActive):
        runner.submit("acct-1", "accurate")

    now[0] = 1200.0
    assert runner.submit("acct-1", "accurate").job_id != dead.job_id
    assert (store.get("acct-1", dead.job_id).status, store.get("acct-1", dead.job_id).error) == ("failed", "interrupted")
    assert store.get("acct-2", other.job_id).status == "queued"


# Cancel -----------------------------------------------------------------------------------------------------------

def _cancel(api: TestClient, key: dict, job_id: str) -> httpx.Response:
    return api.post(f"/v1/catalog/rebuilds/{job_id}/cancel", headers=key)


def test_a_queued_job_is_cancelled_at_once_and_never_runs(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    before = set(cluster.indexes)
    job = catalog.rebuilds.create(account["account_id"], "exact")
    response = _cancel(api, key, job.job_id)
    assert response.status_code == 200
    assert (response.json()["status"], response.json()["cancel_requested"]) == ("cancelled", False)
    assert response.json()["finished_at"]
    catalog.rebuild_runner._work(job)  # its worker comes to it afterwards
    assert catalog.rebuilds.get(account["account_id"], job.job_id).status == "cancelled"
    assert set(cluster.indexes) == before and not cluster.tasks
    again = _cancel(api, key, job.job_id)
    assert again.status_code == 200 and again.json()["status"] == "cancelled"
    assert _job(api, key, _profile(api, key))["status"] == "succeeded"  # the account is free


def test_a_running_copy_is_stopped_and_the_old_index_stays(cluster, model, api, monkeypatch) -> None:  # noqa: F811
    account, key = _account(api)
    (old,) = cluster.indexes
    cluster.hold_tasks = True
    monkeypatch.setattr(catalog, "REBUILD_POLL_SECONDS", 0.01)
    runner = RebuildRunner(catalog.rebuilds, catalog.run_rebuild, catalog.clean_rebuild, workers=1)
    monkeypatch.setattr(catalog, "rebuild_runner", runner)
    try:
        job_id = _profile(api, key).json()["job"]["job_id"]
        assert cluster.task_polled.wait(5)
        assert len(cluster.indexes) == 2  # the new index is being filled
        assert api.post("/v1/catalog/search", headers=key, json={"query": "couch"}).json()["results"][0]["product_id"] == "P1"
        response = _cancel(api, key, job_id)
        assert response.status_code == 202
        assert (response.json()["status"], response.json()["cancel_requested"]) == ("running", True)
        assert runner.wait(5)
        ended = api.get(f"/v1/catalog/rebuilds/{job_id}", headers=key).json()
        assert (ended["status"], ended["error"]) == ("cancelled", None)
        assert set(cluster.indexes) == {old} and cluster.resolve(f"discovery-products-v2-{account['account_id']}") == old
        assert cluster.cancelled_tasks == list(cluster.tasks)
        assert catalog.rebuilds.holder_purpose(account["account_id"]) is None
        load = api.put("/v1/catalog/products", headers=key, json={"products": [_product("P9", "x sofa")]})
        assert load.status_code == 200
    finally:
        cluster.hold_tasks = False
        runner.shutdown(wait_for_jobs=True)


def test_a_job_past_cancelling_answers_409_with_the_job(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    done = _job(api, key, _profile(api, key))
    swapping = catalog.rebuilds.create(account["account_id"], "compact")
    assert catalog.rebuilds.mark_running(swapping.job_id) and catalog.rebuilds.begin_swap(swapping.job_id)
    for job_id, status in ((done["job_id"], "succeeded"), (swapping.job_id, "running")):
        response = _cancel(api, key, job_id)
        assert response.status_code == 409 and response.json()["detail"]
        assert (response.json()["job"]["job_id"], response.json()["job"]["status"]) == (job_id, status)
        assert response.json()["job"]["cancel_requested"] is False


def test_cancel_of_an_unknown_or_another_accounts_job_answers_404(cluster, model, api) -> None:  # noqa: F811
    account, key = _account(api)
    other = {"X-API-Key": _sign_up(api, "Other")["api_key"]}
    job = catalog.rebuilds.create(account["account_id"], "exact")
    assert _cancel(api, key, "rb-000000000000").status_code == 404
    assert _cancel(api, other, job.job_id).status_code == 404
    assert catalog.rebuilds.get(account["account_id"], job.job_id).status == "queued"
    assert api.post(f"/v1/catalog/rebuilds/{job.job_id}/cancel").status_code == 401


def test_cancel_and_start_exclude_each_other(backend) -> None:
    store = backend.rebuilds()
    first = store.create("acct-1", "accurate")
    assert store.request_cancel("acct-1", first.job_id).status == "cancelled"
    assert store.mark_running(first.job_id) is False
    second = store.create("acct-1", "accurate")  # a cancelled job frees the account
    assert store.mark_running(second.job_id)
    asked = store.request_cancel("acct-1", second.job_id)
    assert (asked.status, asked.cancel_requested) == ("running", True)
    assert store.request_cancel("acct-1", "rb-none") is None


def test_cancel_and_swap_exclude_each_other(backend) -> None:
    store = backend.rebuilds()
    cancelled = store.create("acct-1", "accurate")
    assert store.mark_running(cancelled.job_id) and not store.cancel_requested(cancelled.job_id)
    store.request_cancel("acct-1", cancelled.job_id)
    assert store.cancel_requested(cancelled.job_id)
    assert store.begin_swap(cancelled.job_id) is False
    swapping = store.create("acct-2", "accurate")
    assert store.mark_running(swapping.job_id) and store.begin_swap(swapping.job_id)
    after = store.request_cancel("acct-2", swapping.job_id)
    assert (after.status, after.cancel_requested, after.swapping) == ("running", False, True)
    assert not store.cancel_requested(swapping.job_id)


def test_a_stale_job_with_a_cancel_requested_ends_cancelled(backend) -> None:
    now = [1000.0]
    store = backend.rebuilds(clock=lambda: now[0])
    job = store.create("acct-1", "accurate")
    assert store.mark_running(job.job_id)
    store.request_cancel("acct-1", job.job_id)
    now[0] = 1200.0
    assert store.fail_stale(150) == 1
    ended = store.get("acct-1", job.job_id)
    assert (ended.status, ended.error) == ("cancelled", None)


def test_a_cancel_while_waiting_for_the_lease_ends_the_job_without_running_it(backend) -> None:
    store = backend.rebuilds()
    assert store.acquire("acct", "writer", "write", 60)
    job = store.create("acct", "accurate")
    ran: list[str] = []

    def sleep(_: float) -> None:
        store.request_cancel("acct", job.job_id)
        store.release("acct", "writer")

    runner = RebuildRunner(store, lambda j, p, b: ran.append("run"), executor=InlineExecutor(), sleep=sleep)
    try:
        runner._work(job)
    finally:
        runner.shutdown()
    assert not ran and store.get("acct", job.job_id).status == "cancelled"
    assert store.holder_purpose("acct") is None


def test_a_run_with_nothing_to_do_ends_cancelled_when_a_cancel_was_asked(backend) -> None:
    store = backend.rebuilds()

    def run(job, progress, before_swap):  # type: ignore[no-untyped-def]
        store.request_cancel(job.account_id, job.job_id)

    runner = RebuildRunner(store, run, executor=InlineExecutor())
    try:
        job = runner.submit("acct", "accurate")
    finally:
        runner.shutdown()
    assert store.get("acct", job.job_id).status == "cancelled"


def test_a_cancel_just_before_the_swap_deletes_the_new_index() -> None:
    client, fake, alias = _loaded_cluster(2)
    (old,) = fake.indexes

    def refuse() -> None:
        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        rebuild_product_index(
            client, alias, EmbeddingSpec("fake-model-d8", 8, "exact"), poll_seconds=0, before_swap=refuse
        )
    assert set(fake.indexes) == {old} and fake.resolve(alias) == old


def test_a_previous_index_that_cannot_be_deleted_does_not_fail_the_rebuild(monkeypatch) -> None:
    client, fake, alias = _loaded_cluster(2)
    (old,) = fake.indexes

    def refuse(name: str) -> None:
        raise OpenSearchError("delete index failed (HTTP 400)")

    monkeypatch.setattr(client, "delete_index", refuse)
    result = rebuild_product_index(client, alias, EmbeddingSpec("fake-model-d8", 8, "exact"), poll_seconds=0)
    assert result is not None and fake.resolve(alias) == result.index
    assert old in fake.indexes


def test_a_swap_applied_whose_answer_failed_keeps_the_new_index(monkeypatch) -> None:
    client, fake, alias = _loaded_cluster(2)
    (old,) = fake.indexes
    apply = client.update_aliases

    def applied_then_timed_out(actions):  # type: ignore[no-untyped-def]
        apply(actions)
        raise OpenSearchUnavailable("opensearch unreachable (ReadTimeout)")

    monkeypatch.setattr(client, "update_aliases", applied_then_timed_out)
    with pytest.raises(OpenSearchUnavailable):
        rebuild_product_index(client, alias, EmbeddingSpec("fake-model-d8", 8, "exact"), poll_seconds=0)
    (new,) = set(fake.indexes) - {old}
    assert fake.resolve(alias) == new and len(fake.docs(alias)) == 2  # the alias's index was not deleted
    assert old in fake.indexes  # the old one is left for the sweep


def test_a_swap_that_was_not_applied_still_deletes_the_new_index(monkeypatch) -> None:
    client, fake, alias = _loaded_cluster(2)
    (old,) = fake.indexes

    def refused(actions):  # type: ignore[no-untyped-def]
        raise OpenSearchUnavailable("opensearch unavailable (HTTP 503)")

    monkeypatch.setattr(client, "update_aliases", refused)
    with pytest.raises(OpenSearchUnavailable):
        rebuild_product_index(client, alias, EmbeddingSpec("fake-model-d8", 8, "exact"), poll_seconds=0)
    assert set(fake.indexes) == {old} and fake.resolve(alias) == old


def test_nothing_is_cleaned_after_the_swap_started(backend) -> None:
    store = backend.rebuilds()
    cleaned: list[str] = []

    def run(job, progress, before_swap):  # type: ignore[no-untyped-def]
        before_swap()
        raise OpenSearchUnavailable("opensearch unreachable (ReadTimeout)")  # the swap's answer failed

    runner = RebuildRunner(store, run, lambda job: cleaned.append(job.job_id), executor=InlineExecutor())
    try:
        job = runner.submit("acct", "accurate")
    finally:
        runner.shutdown()
    assert cleaned == [job.job_id]  # before the run only
    ended = store.get("acct", job.job_id)
    assert ended.status == "failed" and ended.swapping and store.holder_purpose("acct") is None


# Task polls -------------------------------------------------------------------------------------------------------

def test_a_task_poll_is_retried_while_the_cluster_does_not_answer(monkeypatch) -> None:
    monkeypatch.setattr(product_module, "TASK_POLL_BACKOFF_SECONDS", (0.0, 0.0, 0.0))
    client, fake, alias = _loaded_cluster(2)
    fake.task_poll_failures = 2
    result = rebuild_product_index(client, alias, EmbeddingSpec("fake-model-d8", 8, "exact"), poll_seconds=0)
    assert result is not None and fake.resolve(alias) == result.index and not fake.cancelled_tasks


def test_a_task_that_cannot_be_polled_is_cancelled_and_its_index_deleted(monkeypatch) -> None:
    monkeypatch.setattr(product_module, "TASK_POLL_BACKOFF_SECONDS", (0.0, 0.0, 0.0))
    client, fake, alias = _loaded_cluster(2)
    (old,) = fake.indexes
    fake.task_poll_failures = 4  # the first try and all three retries
    with pytest.raises(OpenSearchError, match="503"):
        rebuild_product_index(client, alias, EmbeddingSpec("fake-model-d8", 8, "exact"), poll_seconds=0)
    assert fake.cancelled_tasks == list(fake.tasks)
    assert set(fake.indexes) == {old} and fake.resolve(alias) == old


# Clean-up ---------------------------------------------------------------------------------------------------------

def _plant(fake: FakeCluster, name: str) -> str:
    fake.indexes[name] = {}
    fake.created[name] = 0.0
    return name


def test_a_failed_rebuild_cleans_up_before_and_after_the_run(cluster, model, api) -> None:  # noqa: F811
    account, _ = _account(api)
    (live,) = cluster.indexes
    index = catalog.product_index_for(account["account_id"])
    _plant(cluster, f"{index}-{'1' * 20}")
    seen: list[set[str]] = []

    def run(job, progress, before_swap):  # type: ignore[no-untyped-def]
        seen.append(set(cluster.indexes))
        _plant(cluster, f"{index}-{'2' * 20}")
        raise RuntimeError("boom")

    runner = RebuildRunner(catalog.rebuilds, run, catalog.clean_rebuild, executor=InlineExecutor())
    try:
        job = runner.submit(account["account_id"], "exact")
    finally:
        runner.shutdown()
    assert seen == [{live}] and set(cluster.indexes) == {live}
    ended = catalog.rebuilds.get(account["account_id"], job.job_id)
    assert (ended.status, ended.error) == ("failed", "RuntimeError: boom")


def test_a_failing_clean_up_does_not_replace_the_jobs_outcome(backend) -> None:
    store = backend.rebuilds()

    def cleanup(job) -> None:  # type: ignore[no-untyped-def]
        raise OpenSearchError("delete index failed (HTTP 400)")

    def boom(job, progress, before_swap):  # type: ignore[no-untyped-def]
        raise RuntimeError("boom")

    runner = RebuildRunner(store, boom, cleanup, executor=InlineExecutor())
    try:
        job = runner.submit("acct", "accurate")
    finally:
        runner.shutdown()
    assert store.get("acct", job.job_id).error == "RuntimeError: boom"


def test_nothing_is_cleaned_after_the_lease_is_lost(backend) -> None:
    now = [1000.0]
    store = backend.rebuilds(clock=lambda: now[0])
    cleaned: list[str] = []

    def run(job, progress, before_swap):  # type: ignore[no-untyped-def]
        now[0] += 1000  # our lease expired and another holder took it
        assert store.acquire(job.account_id, "other", "rebuild", 60)
        before_swap()

    runner = RebuildRunner(store, run, lambda job: cleaned.append(job.job_id), executor=InlineExecutor())
    try:
        job = runner.submit("acct", "accurate")
    finally:
        runner.shutdown()
    assert cleaned == [job.job_id]  # before the run only
    ended = store.get("acct", job.job_id)
    assert ended.status == "failed" and ended.error.startswith("RebuildInterrupted")
    assert store.holder_purpose("acct") == "rebuild"  # the other holder keeps it
