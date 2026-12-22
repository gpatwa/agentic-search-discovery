"""Scheduled model-proposed rewrites: both gates (operator provider, account opt-in), the privacy filter before the
provider, proposals stored as suggested, the review-queue cap, failure handling, the routes and the wiring."""

from __future__ import annotations

import pytest
from tests.test_catalog_api import InlineExecutor, cluster
from tests.test_query_rewrites import _intent
from tests.test_suggestion_jobs import opensearch_env
from tests.test_suggestions import _record, _shop, _suggest_in_the_fake_cluster, api

from app.jobs import JobScheduler
from app.merchandising import RewriteBody
from app.merchandising import rewrite_job as rewrite_module
from app.merchandising.rewrite_job import JOB_NAME, rewrite_job
from app.routes import catalog, merchandising
from app.security import rate_limit

_FIXTURES = (cluster, api, _suggest_in_the_fake_cluster, opensearch_env)  # used by name below


class FakeModel:
    """Answers every query with the same rewrites, and records what it was sent."""

    def __init__(self, *rewrites: str, fail: bool = False) -> None:
        self.rewrites, self.fail, self.asked, self.closed = rewrites, fail, [], False

    def generate(self, query: str) -> object:
        self.asked.append(query)
        if self.fail:
            raise TimeoutError("the model did not answer")
        return _intent(*self.rewrites)

    def close(self) -> None:
        self.closed = True


def _zero(backend, account_id: str, *texts: str) -> None:
    log = backend.query_log()
    for text in texts:
        _record(log, account_id, text, total=0)


def _scheduler(backend, model: FakeModel, *, interval: float = 86400.0) -> JobScheduler:
    runs = backend.storage.job_runs()
    job = rewrite_job(
        accounts=catalog.store, query_log=backend.query_log(), merchandising=catalog.merchandising, runs=runs,
        provider=lambda: (model, "fake"), interval_seconds=interval,
    )
    return JobScheduler(runs, [job], executor=InlineExecutor())


def test_only_opted_in_accounts_run_and_private_queries_never_reach_the_model(cluster, api, backend) -> None:
    account, _ = _shop(api, backend, suggestions=())
    aid = account["account_id"]
    _zero(backend, aid, "couch", "my@email.com", "call 5551234567", "www.example.com")
    model = FakeModel("sofa", "unicorn")
    scheduler = _scheduler(backend, model)
    assert scheduler.tick() == 0 and model.asked == []  # off by default: nothing is sent
    catalog.merchandising.set_rewrite_suggestions(aid, True)
    assert scheduler.tick() == 1
    assert model.asked == ["couch"] and model.closed
    stored = catalog.merchandising.list_rewrites(aid)
    assert [(r.query, r.rewrite, r.status, r.source) for r in stored] == [("couch", "sofa", "suggested", "llm:fake")]
    assert catalog.merchandising.approved_rewrite(aid, "couch") is None  # nothing changes search before approval
    result = backend.storage.job_runs().get(JOB_NAME, aid).result
    assert result["private_dropped"] == 3 and result["suggested"] == 1 and result["candidates"] == 2
    assert scheduler.tick() == 0  # daily


def test_opting_out_stops_runs_before_anything_is_sent(cluster, api, backend) -> None:
    account, _ = _shop(api, backend, suggestions=())
    aid = account["account_id"]
    _zero(backend, aid, "couch")
    model = FakeModel("sofa")
    scheduler = _scheduler(backend, model)
    catalog.merchandising.set_rewrite_suggestions(aid, True)
    catalog.merchandising.set_rewrite_suggestions(aid, False)
    assert scheduler.tick() == 0
    assert scheduler.run_account(JOB_NAME, aid, trigger="manual", force=True) is True  # a run listed before opt-out
    assert model.asked == []


def test_the_review_queue_cap_stops_new_proposals(cluster, api, backend, monkeypatch) -> None:
    monkeypatch.setattr(rewrite_module, "MAX_PENDING", 1)
    account, _ = _shop(api, backend, suggestions=())
    aid = account["account_id"]
    _zero(backend, aid, "couch", "settee", "divan")
    catalog.merchandising.set_rewrite_suggestions(aid, True)
    model = FakeModel("sofa")
    assert _scheduler(backend, model).tick() == 1
    assert len(catalog.merchandising.list_rewrites(aid, "suggested")) == 1
    assert backend.storage.job_runs().get(JOB_NAME, aid).result["queue_full"] == 1
    assert len(model.asked) == 1


def test_a_failing_model_ends_the_run_as_failed_and_logs_no_text(cluster, api, backend, caplog) -> None:
    account, _ = _shop(api, backend, suggestions=())
    aid = account["account_id"]
    _zero(backend, aid, "couch", "settee", "divan", "loveseat", "chaise", "futon", "ottoman")
    catalog.merchandising.set_rewrite_suggestions(aid, True)
    model = FakeModel(fail=True)
    assert _scheduler(backend, model).tick() == 1
    run = backend.storage.job_runs().get(JOB_NAME, aid)
    assert run.status == "failed" and run.error == "TooManyFailures"
    assert len(model.asked) == 6 and model.closed  # stopped past a tenth of the 50-query limit (5), not all 7
    assert "couch" not in caplog.text and "settee" not in caplog.text


def test_a_rewrite_already_known_is_not_sent_again(cluster, api, backend) -> None:
    account, _ = _shop(api, backend, suggestions=())
    aid = account["account_id"]
    _zero(backend, aid, "couch")
    catalog.merchandising.add_rewrite(aid, RewriteBody(query="couch", rewrite="sofa"), status="rejected",
                                      source="person", products_found=1, sample_product_ids=("P1",))
    catalog.merchandising.set_rewrite_suggestions(aid, True)
    model = FakeModel("sofa")
    assert _scheduler(backend, model).tick() == 1 and model.asked == []


# Routes ------------------------------------------------------------------------------------------------------------

@pytest.fixture
def rewrites_on(cluster, backend, monkeypatch) -> FakeModel:
    model = FakeModel("sofa")
    monkeypatch.setattr(merchandising, "scheduler", _scheduler(backend, model))
    monkeypatch.setattr(merchandising, "job_runs", backend.storage.job_runs())
    monkeypatch.setattr(merchandising, "rewrite_provider", "scripted")
    return model


def _status(api, key) -> dict:
    response = api.get("/v1/merchandising/rewrite-suggestions", headers=key)
    assert response.status_code == 200, response.text
    return response.json()


def test_opt_in_then_run_now_proposes_and_reports_counts_only(rewrites_on, api, backend) -> None:
    account, key = _shop(api, backend, suggestions=())
    _zero(backend, account["account_id"], "couch")
    before = _status(api, key)
    assert before["available"] and before["provider"] == "scripted" and not before["enabled"]
    assert before["state"] == "never" and before["pending"] == 0 and before["max_pending"] == 50
    assert api.post("/v1/merchandising/rewrite-suggestions/run", headers=key).status_code == 409  # not opted in
    on = api.put("/v1/merchandising/rewrite-suggestions", headers=key, json={"enabled": True})
    assert on.status_code == 200 and on.json()["enabled"] and on.json()["automatic"]
    ran = api.post("/v1/merchandising/rewrite-suggestions/run", headers=key)
    assert ran.status_code == 202, ran.text
    body = ran.json()
    assert body["state"] == "succeeded" and body["pending"] == 1 and body["counts"]["suggested"] == 1
    assert body["last_run_trigger"] == "manual"
    assert "couch" not in ran.text and "sofa" not in ran.text
    assert rewrites_on.asked == ["couch"]
    off = api.put("/v1/merchandising/rewrite-suggestions", headers=key, json={"enabled": False})
    assert not off.json()["enabled"] and off.json()["next_run_at"] is None


def test_run_now_is_rate_limited(rewrites_on, api, backend, monkeypatch) -> None:
    monkeypatch.setattr(rate_limit, "rewrite_run_limit", "1/hour")
    _, key = _shop(api, backend, suggestions=())
    api.put("/v1/merchandising/rewrite-suggestions", headers=key, json={"enabled": True})
    codes = [api.post("/v1/merchandising/rewrite-suggestions/run", headers=key).status_code for _ in range(2)]
    assert codes == [202, 429]


def test_without_a_provider_it_cannot_be_turned_on(cluster, api, backend, monkeypatch) -> None:
    monkeypatch.setattr(merchandising, "scheduler", None)
    monkeypatch.setattr(merchandising, "job_runs", None)
    monkeypatch.setattr(merchandising, "rewrite_provider", None)
    _, key = _shop(api, backend, suggestions=())
    status = _status(api, key)
    assert not status["available"] and status["provider"] is None and not status["enabled"]
    assert api.put("/v1/merchandising/rewrite-suggestions", headers=key, json={"enabled": True}).status_code == 409
    assert api.put("/v1/merchandising/rewrite-suggestions", headers=key, json={"enabled": False}).status_code == 200
    assert api.post("/v1/merchandising/rewrite-suggestions/run", headers=key).status_code == 503


# Wiring and settings -----------------------------------------------------------------------------------------------

def test_no_provider_means_no_rewrite_job(opensearch_env) -> None:
    from app.main import create_app  # noqa: PLC0415

    create_app()
    assert JOB_NAME not in merchandising.scheduler.jobs and merchandising.rewrite_provider is None
    catalog.rebuild_runner.shutdown()


def test_a_named_provider_registers_the_job_on_the_control_plane_only(opensearch_env) -> None:
    from app.main import create_app  # noqa: PLC0415

    opensearch_env.setenv("DISCOVERY_REWRITE_PROVIDER", "scripted")
    create_app()
    assert set(merchandising.scheduler.jobs) == {"suggestion-mining", JOB_NAME, "orphan_index_sweep"}
    assert merchandising.rewrite_provider == "scripted"
    catalog.rebuild_runner.shutdown()
    opensearch_env.setenv("DISCOVERY_ROLE", "data")
    create_app()
    assert merchandising.scheduler is None


def test_provider_settings_are_validated() -> None:
    from app.config import settings_from_env  # noqa: PLC0415

    assert settings_from_env({}).rewrite_provider == "none"
    assert settings_from_env({}).rewrite_seconds == 86400
    production = {"DISCOVERY_ENVIRONMENT": "production", "DISCOVERY_PROFILE": "production"}
    with pytest.raises(ValueError, match="scripted"):
        settings_from_env({**production, "DISCOVERY_REWRITE_PROVIDER": "scripted"})
    with pytest.raises(ValueError, match="no_model"):
        settings_from_env({"DISCOVERY_REWRITE_PROVIDER": "claude_cli"})
    assert settings_from_env(
        {"DISCOVERY_REWRITE_PROVIDER": "claude_cli", "DISCOVERY_NO_MODEL": "false"}
    ).rewrite_claude_model == "haiku"
    with pytest.raises(ValueError, match="intent_provider"):
        settings_from_env({"DISCOVERY_REWRITE_PROVIDER": "azure_openai_chat", "DISCOVERY_NO_MODEL": "false"})
    with pytest.raises(ValueError):
        settings_from_env({"DISCOVERY_REWRITE_SECONDS": "10"})
