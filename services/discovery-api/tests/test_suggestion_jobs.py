"""Automatic suggestion mining: the job-run store (claim, lease, crash recovery), the scheduler (tick, bound, off
switch, two hosts), the mining job against the fake cluster, the status and "Refresh now" routes, and the wiring
(never on the data plane)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import pytest
from tests.test_catalog_api import InlineExecutor, cluster
from tests.test_suggestions import _record, _shop, _suggest, _suggest_in_the_fake_cluster, api

from app.jobs import Job, JobScheduler, LeaseLost, Outcome
from app.merchandising.models import QuerySuggestion
from app.routes import catalog, merchandising
from app.security import rate_limit
from app.suggestions.job import JOB_NAME, mining_job

JOB = "test-job"
_FIXTURES = (cluster, api, _suggest_in_the_fake_cluster)  # used by name below


class Clock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def _accounts(backend, n: int) -> list[str]:
    store = backend.accounts()
    ids = [store.create_account(f"Shop {i}").account.account_id for i in range(n)]
    backend.storage.job_runs()  # its table exists before the account guard is installed, as in create_app
    backend.storage.guard()
    return ids


# The run store -----------------------------------------------------------------------------------------------------

def test_one_claim_at_a_time_and_a_finished_run_waits_for_its_period(backend) -> None:
    (aid,) = _accounts(backend, 1)
    clock = Clock()
    runs, other_host = backend.storage.job_runs(clock=clock), backend.another().job_runs(clock=clock)
    assert runs.claim(JOB, aid, "a", 60, trigger="schedule")
    assert not other_host.claim(JOB, aid, "b", 60, trigger="schedule")  # a live run holds it
    assert not other_host.claim(JOB, aid, "b", 60, trigger="manual", force=True)  # even a forced one
    assert runs.get(JOB, aid).live(clock.now)
    assert runs.finish(JOB, aid, "a", ok=True, next_due_in=3600, output_count=4, result={"stored": 4})
    assert not other_host.claim(JOB, aid, "b", 60, trigger="schedule")  # not due for an hour
    assert runs.due(JOB, [aid], 10) == []
    assert other_host.claim(JOB, aid, "b", 60, trigger="manual", force=True)  # "Refresh now"
    assert other_host.finish(JOB, aid, "b", ok=True, next_due_in=3600, output_count=4, result={"stored": 4})
    clock.now += 3600
    assert runs.due(JOB, [aid], 10) == [aid]
    assert other_host.claim(JOB, aid, "b", 60, trigger="schedule")


def test_a_crashed_run_is_taken_over_once_its_lease_expires(backend) -> None:
    (aid,) = _accounts(backend, 1)
    clock = Clock()
    runs = backend.storage.job_runs(clock=clock)
    assert runs.claim(JOB, aid, "dead", 60, trigger="schedule")  # its process dies here, never finishing
    assert runs.due(JOB, [aid], 10) == []
    clock.now += 59
    assert not runs.claim(JOB, aid, "next", 60, trigger="schedule")
    clock.now += 2
    assert runs.due(JOB, [aid], 10) == [aid]
    assert runs.claim(JOB, aid, "next", 60, trigger="schedule")
    # The dead holder can neither renew nor record over the new run.
    assert not runs.renew(JOB, aid, "dead", 60)
    assert not runs.finish(JOB, aid, "dead", ok=True, next_due_in=10)
    assert runs.renew(JOB, aid, "next", 60)
    assert runs.finish(JOB, aid, "next", ok=False, next_due_in=600, error="RuntimeError")
    run = runs.get(JOB, aid)
    assert run.status == "failed" and run.error == "RuntimeError" and run.next_due_at == clock.now + 600


def test_a_failure_keeps_the_last_success_and_due_orders_never_run_first(backend) -> None:
    a, b, c = _accounts(backend, 3)
    clock = Clock()
    runs = backend.storage.job_runs(clock=clock)
    assert runs.claim(JOB, a, "h", 60, trigger="schedule")
    assert runs.finish(JOB, a, "h", ok=True, next_due_in=0, output_count=2, result={"stored": 2})
    assert runs.claim(JOB, a, "h", 60, trigger="schedule")
    assert runs.finish(JOB, a, "h", ok=False, next_due_in=0, error="CatalogueUnavailable")
    run = runs.get(JOB, a)
    assert run.result == {"stored": 2} and run.output_count == 2 and run.last_success_at is not None
    assert runs.accounts_with_output(JOB) == [a]
    assert sorted(runs.due(JOB, [a, b, c], 2)) == sorted([b, c])
    assert runs.due(JOB, [a, b, c], 10)[-1] == a
    assert runs.due("other-job", [a], 10) == [a]


def test_no_row_for_an_account_that_does_not_exist_and_deletion_removes_the_rows(backend) -> None:
    (aid,) = _accounts(backend, 1)
    runs = backend.storage.job_runs()
    assert not runs.claim(JOB, "acct-missing", "h", 60, trigger="schedule")
    assert runs.claim(JOB, aid, "h", 60, trigger="schedule")
    assert backend.counts(aid)["job_runs"] == 1
    backend.storage.purge_account(aid)
    assert runs.get(JOB, aid) is None


# The scheduler -----------------------------------------------------------------------------------------------------

def _job(accounts, run, *, interval=3600.0, **kwargs) -> Job:
    return Job(name=JOB, interval_seconds=interval, accounts=lambda: accounts, run=run, **kwargs)


def test_a_tick_runs_due_accounts_up_to_the_bound_then_waits_for_the_period(backend) -> None:
    ids = _accounts(backend, 5)
    clock = Clock()
    runs = backend.storage.job_runs(clock=clock)
    ran: list[str] = []

    def run(account_id, keep_alive):
        keep_alive()
        ran.append(account_id)
        return Outcome(output_count=1, result={"stored": 1})

    scheduler = JobScheduler(runs, [_job(ids, run)], accounts_per_tick=3, executor=InlineExecutor())
    assert scheduler.tick() == 3 and len(ran) == 3
    assert scheduler.tick() == 2 and sorted(ran) == sorted(ids)
    assert scheduler.tick() == 0  # everyone is fresh for an hour
    clock.now += 3600
    assert scheduler.tick() == 3


def test_an_account_with_nothing_yet_is_checked_again_sooner(backend) -> None:
    (aid,) = _accounts(backend, 1)
    clock = Clock()
    runs = backend.storage.job_runs(clock=clock)
    outcome = [Outcome(output_count=0)]
    job = _job([aid], lambda a, k: outcome[0], interval=86400.0, empty_seconds=3600.0)
    scheduler = JobScheduler(runs, [job], executor=InlineExecutor())
    assert scheduler.tick() == 1
    assert runs.get(JOB, aid).next_due_at == clock.now + 3600  # not a whole day: its first popular queries show soon
    clock.now += 3600
    outcome[0] = Outcome(output_count=3)
    assert scheduler.tick() == 1
    assert runs.get(JOB, aid).next_due_at == clock.now + 86400


def test_a_failure_is_logged_by_type_only_and_retried_later(backend, caplog) -> None:
    (aid,) = _accounts(backend, 1)
    clock = Clock()
    runs = backend.storage.job_runs(clock=clock)

    def run(account_id, keep_alive):
        raise ValueError("red sofa with my@email.com")

    scheduler = JobScheduler(runs, [_job([aid], run, retry_seconds=900.0)], executor=InlineExecutor())
    with caplog.at_level(logging.WARNING):
        assert scheduler.tick() == 1
    assert "ValueError" in caplog.text and "sofa" not in caplog.text and "email" not in caplog.text
    run_row = runs.get(JOB, aid)
    assert run_row.status == "failed" and run_row.error == "ValueError" and run_row.next_due_at == clock.now + 900


def test_a_run_that_lost_its_lease_stops_and_records_nothing(backend) -> None:
    (aid,) = _accounts(backend, 1)
    db_clock, lease_clock = Clock(), Clock()
    runs = backend.storage.job_runs(clock=db_clock)
    wrote: list[str] = []

    def run(account_id, keep_alive):
        db_clock.now += 400
        lease_clock.now += 400  # longer than the lease: another host takes the account over
        assert backend.another().job_runs(clock=db_clock).claim(JOB, aid, "other", 300, trigger="schedule")
        keep_alive()
        wrote.append(account_id)
        return Outcome(output_count=1)

    scheduler = JobScheduler(runs, [_job([aid], run, lease_seconds=300.0)], executor=InlineExecutor(), clock=lease_clock)
    assert scheduler.run_account(JOB, aid, trigger="schedule") is False
    assert wrote == []
    assert runs.get(JOB, aid).holder == "other" and runs.get(JOB, aid).status == "running"
    with pytest.raises(LeaseLost):
        raise LeaseLost(JOB)


def test_two_hosts_never_run_the_same_account_at_once(backend) -> None:
    (aid,) = _accounts(backend, 1)
    clock = Clock()
    seen: list[object] = []
    second = JobScheduler(backend.another().job_runs(clock=clock), [_job([aid], lambda a, k: Outcome(1))],
                          executor=InlineExecutor())

    def run(account_id, keep_alive):
        seen.append(second.tick())  # the other host's tick comes while this run works
        seen.append(second.request_now(JOB, account_id))
        return Outcome(output_count=1)

    first = JobScheduler(backend.storage.job_runs(clock=clock), [_job([aid], run)], executor=InlineExecutor())
    assert first.tick() == 1
    assert seen == [0, False]


def test_the_off_switch_schedules_nothing_but_refresh_now_still_runs(backend) -> None:
    (aid,) = _accounts(backend, 1)
    ran: list[str] = []
    job = _job([aid], lambda a, k: ran.append(a) or Outcome(1), interval=0)
    scheduler = JobScheduler(backend.storage.job_runs(), [job], tick_seconds=1, executor=InlineExecutor())
    assert not scheduler.scheduled
    scheduler.start()
    assert scheduler._thread is None  # noqa: SLF001 - no loop at all
    assert scheduler.tick() == 0 and ran == []
    assert scheduler.request_now(JOB, aid) and ran == [aid]
    scheduler.stop()


def test_the_loop_ticks_in_the_background_and_stops(backend) -> None:
    import threading  # noqa: PLC0415
    import time  # noqa: PLC0415

    (aid,) = _accounts(backend, 1)
    done = threading.Event()
    scheduler = JobScheduler(
        backend.storage.job_runs(), [_job([aid], lambda a, k: done.set() or Outcome(1))], tick_seconds=1.0,
    )
    scheduler.start()
    try:
        assert done.wait(5)
    finally:
        scheduler.stop()
    for _ in range(50):  # the worker records the run just after the job returns
        if backend.storage.job_runs().get(JOB, aid).status == "succeeded":
            break
        time.sleep(0.05)
    assert backend.storage.job_runs().get(JOB, aid).status == "succeeded"


# The mining job against the fake cluster ---------------------------------------------------------------------------

def _searched(backend, account_id: str, *texts: str, days: int = 5) -> None:
    log = backend.query_log()
    for text in texts:
        for day in range(1, days + 1):
            _record(log, account_id, text, days_ago=day)


def _miner(backend, *, interval: float = 86400.0) -> JobScheduler:
    runs = backend.storage.job_runs()
    job = mining_job(
        accounts=catalog.store, query_log=backend.query_log(), merchandising=catalog.merchandising, runs=runs,
        interval_seconds=interval,
    )
    return JobScheduler(runs, [job], executor=InlineExecutor())


def test_the_schedule_mines_completions_with_no_command(cluster, api, backend) -> None:
    account, key = _shop(api, backend, suggestions=())
    aid = account["account_id"]
    _searched(backend, aid, "sofa", "grey sofa", "my@email.com", "unicorn")
    _searched(backend, aid, "sofa bed", days=1)  # one day only: not yet a completion
    assert _queries(api, key) == []
    scheduler = _miner(backend)
    assert scheduler.tick() == 1
    stored, _ = catalog.merchandising.list_suggestions(aid)
    assert sorted(s.text for s in stored) == ["grey sofa", "sofa"]
    assert _queries(api, key) == ["sofa", "grey sofa"]
    result = backend.storage.job_runs().get(JOB_NAME, aid).result
    assert result == {"candidates": 4, "private_dropped": 1, "blocked": 0, "zero_now": 1, "search_failures": 0,
                      "stored": 2}
    assert scheduler.tick() == 0  # fresh for a day


def test_a_cluster_outage_keeps_the_last_set(cluster, api, backend, monkeypatch) -> None:
    account, key = _shop(api, backend, suggestions=(("sofa", 9),))
    aid = account["account_id"]
    _searched(backend, aid, "sofa", "grey sofa", "sofa bed", "shoes")
    monkeypatch.setattr(catalog, "run_search", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    scheduler = _miner(backend)
    assert scheduler.tick() == 1
    run = backend.storage.job_runs().get(JOB_NAME, aid)
    assert run.status == "failed" and run.error == "CatalogueUnavailable"
    assert [s.text for s in catalog.merchandising.list_suggestions(aid)[0]] == ["sofa"]


def test_an_account_whose_searches_stopped_is_cleared(cluster, api, backend) -> None:
    account, _ = _shop(api, backend, suggestions=())
    aid = account["account_id"]
    runs = backend.storage.job_runs()
    assert runs.claim(JOB_NAME, aid, "h", 60, trigger="schedule")
    assert runs.finish(JOB_NAME, aid, "h", ok=True, next_due_in=0, output_count=1, result={"stored": 1})
    catalog.merchandising.replace_suggestions(aid, [QuerySuggestion("old", 9, False)], datetime.now(timezone.utc))
    assert _miner(backend).tick() == 1  # no searches in the window, but it had output
    assert catalog.merchandising.list_suggestions(aid)[0] == ()
    assert runs.accounts_with_output(JOB_NAME) == []


# Routes ------------------------------------------------------------------------------------------------------------

@pytest.fixture
def mining(cluster, backend, monkeypatch) -> JobScheduler:
    scheduler = _miner(backend)
    monkeypatch.setattr(merchandising, "scheduler", scheduler)
    monkeypatch.setattr(merchandising, "job_runs", backend.storage.job_runs())
    return scheduler


def _queries(api, key) -> list[str]:
    response = _suggest(api, key)
    assert response.status_code == 200, response.text
    return [s["text"] for s in response.json()["suggestions"] if s["kind"] == "query"]


def _status(api, key) -> dict:
    response = api.get("/v1/merchandising/suggestions/status", headers=key)
    assert response.status_code == 200, response.text
    return response.json()


def test_status_then_refresh_now_mines_and_reports_counts_only(mining, api, backend) -> None:
    account, key = _shop(api, backend, suggestions=())
    _searched(backend, account["account_id"], "sofa", "my@email.com")
    before = _status(api, key)
    assert before["state"] == "never" and before["completions"] == 0 and before["last_mined_at"] is None
    assert before["available"] and before["automatic"] and before["interval_seconds"] == 86400
    refreshed = api.post("/v1/merchandising/suggestions/refresh", headers=key)
    assert refreshed.status_code == 202, refreshed.text
    after = refreshed.json()
    assert after["state"] == "succeeded" and after["completions"] == 1 and after["last_run_trigger"] == "manual"
    assert after["counts"]["stored"] == 1 and after["counts"]["private_dropped"] == 1
    assert after["last_mined_at"] is not None and after["next_run_at"] is not None
    assert "sofa" not in refreshed.text and "email" not in refreshed.text


def test_refresh_is_idempotent_while_a_run_holds_the_account(mining, api, backend) -> None:
    account, key = _shop(api, backend, suggestions=())
    aid = account["account_id"]
    _searched(backend, aid, "sofa")
    assert backend.storage.job_runs().claim(JOB_NAME, aid, "another-host", 300, trigger="schedule")
    for _ in range(2):
        response = api.post("/v1/merchandising/suggestions/refresh", headers=key)
        assert response.status_code == 202 and response.json()["state"] == "running"
    assert catalog.merchandising.list_suggestions(aid)[0] == ()


def test_refresh_is_rate_limited_per_account(mining, api, backend, monkeypatch) -> None:
    monkeypatch.setattr(rate_limit, "suggestion_refresh_limit", "2/hour")
    _, key = _shop(api, backend, suggestions=())
    assert [api.post("/v1/merchandising/suggestions/refresh", headers=key).status_code for _ in range(3)] == [
        202, 202, 429,
    ]


def test_refresh_answers_503_where_mining_cannot_run_and_status_still_works(cluster, api, backend, monkeypatch) -> None:
    monkeypatch.setattr(merchandising, "scheduler", None)
    monkeypatch.setattr(merchandising, "job_runs", None)
    _, key = _shop(api, backend, suggestions=(("sofa", 9),))
    assert api.post("/v1/merchandising/suggestions/refresh", headers=key).status_code == 503
    status = _status(api, key)
    assert status["state"] == "succeeded" and status["completions"] == 1 and not status["available"]


def test_an_interrupted_run_is_reported(mining, api, backend) -> None:
    account, key = _shop(api, backend, suggestions=())
    clock = Clock(datetime.now(timezone.utc).timestamp() - 3600)
    assert backend.storage.job_runs(clock=clock).claim(JOB_NAME, account["account_id"], "dead", 60, trigger="schedule")
    assert _status(api, key)["state"] == "interrupted"


def test_the_routes_need_a_secret_key(mining, api, backend) -> None:
    account, key = _shop(api, backend, suggestions=())
    public = api.post("/v1/account/keys", headers=key, json={"kind": "public", "allowed_origins": ["https://shop.example"]})
    assert public.status_code == 201
    public_key = {"X-API-Key": public.json()["api_key"]}
    assert api.get("/v1/merchandising/suggestions/status").status_code == 401
    assert api.get("/v1/merchandising/suggestions/status", headers=public_key).status_code in (401, 403)
    assert api.post("/v1/merchandising/suggestions/refresh", headers=public_key).status_code in (401, 403)


# Wiring ------------------------------------------------------------------------------------------------------------

@pytest.fixture
def opensearch_env(monkeypatch, tmp_path):
    monkeypatch.setenv("DISCOVERY_ACCOUNTS_DB", str(tmp_path / "a.db"))
    monkeypatch.setenv("DISCOVERY_SEARCH_BACKEND", "opensearch")
    monkeypatch.setenv("DISCOVERY_OPENSEARCH_URL", "http://localhost:9")
    from app.routes import home, products, search  # noqa: PLC0415

    for module, name in ((home, "service"), (products, "service"), (products, "suggest_engine"), (search, "service")):
        monkeypatch.setattr(module, name, getattr(module, name))
    for name in ("engine", "embedder", "store", "storage", "merchandising", "query_log", "rebuilds",
                 "rebuild_runner", "usage", "writer"):
        monkeypatch.setattr(catalog, name, getattr(catalog, name))
    monkeypatch.setattr(merchandising, "scheduler", merchandising.scheduler)
    monkeypatch.setattr(merchandising, "job_runs", merchandising.job_runs)
    return monkeypatch


@pytest.mark.parametrize("role", ["all", "control"])
def test_the_control_plane_schedules_mining(opensearch_env, role) -> None:
    from app.main import create_app  # noqa: PLC0415

    opensearch_env.setenv("DISCOVERY_ROLE", role)
    create_app()
    assert merchandising.scheduler is not None and merchandising.scheduler.scheduled
    assert list(merchandising.scheduler.jobs) == [JOB_NAME, "orphan_index_sweep"]  # no rewrite job
    merchandising.scheduler.stop()
    catalog.rebuild_runner.shutdown()


def test_the_data_plane_never_mines(opensearch_env) -> None:
    from app.main import create_app  # noqa: PLC0415

    opensearch_env.setenv("DISCOVERY_ROLE", "data")
    create_app()
    assert merchandising.scheduler is None


def test_the_schedule_can_be_turned_off_and_needs_the_query_log(opensearch_env) -> None:
    from app.main import create_app  # noqa: PLC0415

    opensearch_env.setenv("DISCOVERY_SUGGESTION_MINING_SECONDS", "0")
    opensearch_env.setenv("DISCOVERY_ORPHAN_SWEEP_SECONDS", "0")
    create_app()
    assert merchandising.scheduler is not None and not merchandising.scheduler.scheduled
    catalog.rebuild_runner.shutdown()
    opensearch_env.setenv("DISCOVERY_QUERY_LOG_ENABLED", "false")
    create_app()
    assert merchandising.scheduler is None
    catalog.rebuild_runner.shutdown()


def test_the_mining_interval_is_validated() -> None:
    from app.config import settings_from_env  # noqa: PLC0415

    assert settings_from_env({"DISCOVERY_SUGGESTION_MINING_SECONDS": "0"}).suggestion_mining_seconds == 0
    assert settings_from_env({"DISCOVERY_SUGGESTION_MINING_SECONDS": "3600"}).suggestion_mining_seconds == 3600
    with pytest.raises(ValueError):
        settings_from_env({"DISCOVERY_SUGGESTION_MINING_SECONDS": "30"})
    assert settings_from_env({}).suggestion_mining_seconds == 86400
