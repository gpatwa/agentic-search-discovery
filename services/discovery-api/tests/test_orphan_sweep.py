"""The scheduled sweep of indexes a rebuild left behind: what it deletes, when it holds off, how it is wired."""

from __future__ import annotations

import time

import httpx
import pytest
from pydantic import ValidationError
from tests.test_catalog_api import FakeCluster
from tests.test_suggestion_jobs import opensearch_env  # noqa: F401 - fixture

from app.accounts.orphans import JOB_NAME, orphan_sweep_job
from app.accounts.store import product_index_for
from app.config import DiscoverySettings, settings_from_env
from app.engine.opensearch import OpenSearchEngine
from app.jobs import JobScheduler
from app.opensearch.client import OpenSearchClient
from app.routes import catalog, merchandising


def _engine() -> tuple[OpenSearchEngine, FakeCluster]:
    fake = FakeCluster()
    return OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(fake))), fake


def _plant(fake: FakeCluster, name: str, age: float = 7200.0) -> str:
    fake.indexes[name] = {}
    fake.created[name] = time.time() - age
    return name


def _job(backend, engine):  # type: ignore[no-untyped-def]
    return orphan_sweep_job(backend.accounts(), backend.rebuilds(), engine, 86400, 3600, stale_after_seconds=180)


def _account(backend) -> str:  # type: ignore[no-untyped-def]
    return backend.accounts().create_account("Acme").account.account_id


def test_only_old_dated_indexes_no_alias_points_at_are_deleted(backend) -> None:
    engine, fake = _engine()
    account_id = _account(backend)
    index = product_index_for(account_id)
    live = _plant(fake, f"{index}-{'1' * 20}")
    fake.aliases[index] = live
    _plant(fake, f"{index}-{'2' * 20}")  # the only one to go
    kept = {
        live,
        _plant(fake, f"{index}-{'3' * 20}", age=60),  # too fresh
        _plant(fake, f"{product_index_for(account_id + '-1')}-{'4' * 20}"),  # another account with a similar name
        _plant(fake, f"{index}-{'5' * 19}"),  # not 20 digits
    }
    outcome = _job(backend, engine).run(account_id, lambda: None)
    assert (outcome.output_count, outcome.result) == (1, {"deleted": 1})
    assert set(fake.indexes) == kept
    assert backend.rebuilds().holder_purpose(account_id) is None


def test_a_plain_index_and_one_of_unknown_age_are_never_unused() -> None:
    index = product_index_for("acct-1")
    rows = [
        {"index": index, "creation.date": "0"},  # a legacy index named exactly like the account's
        {"index": f"{index}-{'1' * 20}"},  # no creation date
    ]

    def cluster(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if "_alias" in request.url.path else httpx.Response(200, json=rows)

    engine = OpenSearchEngine(OpenSearchClient("http://fake:9200", transport=httpx.MockTransport(cluster)))
    assert engine.unused_indexes(index) == []


def test_a_job_a_dead_process_left_running_does_not_block_the_sweep(backend) -> None:
    engine, fake = _engine()
    account_id = _account(backend)
    orphan = _plant(fake, f"{product_index_for(account_id)}-{'2' * 20}")
    now = [time.time()]
    rebuilds = backend.rebuilds(clock=lambda: now[0])
    dead = rebuilds.create(account_id, "accurate")
    assert rebuilds.mark_running(dead.job_id)
    job = orphan_sweep_job(backend.accounts(), rebuilds, engine, 86400, 3600, stale_after_seconds=180)
    assert job.run(account_id, lambda: None).output_count == 0  # still within the stale cutoff: skipped
    now[0] += 181  # no heartbeat for longer than the cutoff
    assert job.run(account_id, lambda: None).result == {"deleted": 1}
    assert orphan not in fake.indexes
    assert (rebuilds.get(account_id, dead.job_id).status, rebuilds.get(account_id, dead.job_id).error) == (
        "failed", "interrupted"
    )


@pytest.mark.parametrize("busy", ["rebuild", "lease"])
def test_a_busy_account_is_skipped(backend, busy) -> None:
    engine, fake = _engine()
    account_id = _account(backend)
    orphan = _plant(fake, f"{product_index_for(account_id)}-{'2' * 20}")
    if busy == "rebuild":
        backend.rebuilds().create(account_id, "accurate")
    else:
        assert backend.rebuilds().acquire(account_id, "writer", "write", 60)
    assert _job(backend, engine).run(account_id, lambda: None).output_count == 0
    assert orphan in fake.indexes


def test_the_job_runs_for_every_account_through_the_scheduler(backend) -> None:
    engine, fake = _engine()
    ids = sorted([_account(backend), _account(backend)])
    assert backend.accounts().account_ids() == ids
    job = _job(backend, engine)
    assert list(job.accounts()) == ids
    _plant(fake, f"{product_index_for(ids[0])}-{'2' * 20}")
    scheduler = JobScheduler(backend.storage.job_runs(), [job])
    assert scheduler.run_account(JOB_NAME, ids[0], trigger="schedule") is True
    assert not fake.indexes
    assert job.run("acct-gone", lambda: None).output_count == 0


@pytest.mark.parametrize("role", ["all", "control"])
def test_the_control_plane_schedules_the_sweep_even_without_mining(opensearch_env, role) -> None:  # noqa: F811
    from app.main import create_app  # noqa: PLC0415

    opensearch_env.setenv("DISCOVERY_ROLE", role)
    opensearch_env.setenv("DISCOVERY_QUERY_LOG_ENABLED", "false")
    create_app()
    assert list(merchandising.scheduler.jobs) == [JOB_NAME] and merchandising.scheduler.scheduled
    merchandising.scheduler.stop()
    catalog.rebuild_runner.shutdown()


def test_the_sweep_is_not_on_the_data_plane_and_zero_turns_it_off(opensearch_env) -> None:  # noqa: F811
    from app.main import create_app  # noqa: PLC0415

    opensearch_env.setenv("DISCOVERY_ROLE", "data")
    create_app()
    assert merchandising.scheduler is None
    opensearch_env.setenv("DISCOVERY_ROLE", "all")
    opensearch_env.setenv("DISCOVERY_ORPHAN_SWEEP_SECONDS", "0")
    create_app()
    assert JOB_NAME not in merchandising.scheduler.jobs
    merchandising.scheduler.stop()
    catalog.rebuild_runner.shutdown()


def test_orphan_sweep_settings_default_validate_and_read_from_env() -> None:
    default = DiscoverySettings()
    assert (default.orphan_sweep_seconds, default.orphan_min_age_seconds) == (86400, 3600)
    env = settings_from_env({"DISCOVERY_ORPHAN_SWEEP_SECONDS": "0", "DISCOVERY_ORPHAN_MIN_AGE_SECONDS": "600"})
    assert (env.orphan_sweep_seconds, env.orphan_min_age_seconds) == (0, 600)
    for field, bad in (("orphan_sweep_seconds", 59), ("orphan_sweep_seconds", -1),
                       ("orphan_sweep_seconds", 30 * 86400 + 1), ("orphan_min_age_seconds", 599),
                       ("orphan_min_age_seconds", 7 * 86400 + 1)):
        with pytest.raises(ValidationError):
            DiscoverySettings(**{field: bad})
