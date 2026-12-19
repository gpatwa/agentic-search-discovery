"""The data plane's config snapshot and resilience wrappers (app/dataplane), on SQLite and on Postgres."""

from __future__ import annotations

import logging

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from tests.test_catalog_api import FakeEmbedder, _sign_up, cluster  # noqa: F401 - fixtures
from tests.test_planes import role_app  # noqa: F401 - fixture

from app.analytics import normalize_query
from app.dataplane.health import DatabaseHealth
from app.dataplane.poller import Poller
from app.dataplane.resilient import CachedAccountStore, FailOpenUsage, ResilientRebuilds
from app.dataplane.snapshot import ConfigSnapshot
from app.merchandising import RuleBody, SynonymBody
from app.merchandising import store as store_module
from app.merchandising.models import RewriteBody
from app.merchandising.store import DuplicateRewrite, LimitReached
from app.routes import catalog, merchandising
from app.security import public_keys, rate_limit

MAX_STALE = 3600


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Flaky:
    """A store whose every method raises, like a database that cannot be reached, while ``down`` is set."""

    def __init__(self, inner, down: list[bool]) -> None:  # type: ignore[no-untyped-def]
        self._inner = inner
        self._down = down

    def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
        target = getattr(self._inner, name)
        if not callable(target):
            return target

        def call(*args, **kwargs):  # type: ignore[no-untyped-def]
            if self._down[0]:
                raise RuntimeError("postgresql://user:secret@db/host unreachable")
            return target(*args, **kwargs)

        return call


@pytest.fixture
def api() -> TestClient:
    app = FastAPI(dependencies=[Depends(public_keys.key_scope)])
    app.include_router(catalog.router)
    app.include_router(merchandising.router)
    rate_limit.install(app)
    return TestClient(app)


@pytest.fixture
def plane(backend, cluster, monkeypatch):  # type: ignore[no-untyped-def]  # noqa: F811
    """Builds the data plane's wrappers over this database; ``install`` points the catalog routes at them."""

    class Plane:
        def __init__(self) -> None:
            self.down = [False]
            self.clock = Clock()
            self.health = DatabaseHealth(self.clock)
            self.inner_merch = backend.merchandising()
            self.loads: list[str] = []
            original = self.inner_merch.load_config

            def counted(account_id):  # type: ignore[no-untyped-def]
                self.loads.append(account_id)
                return original(account_id)

            self.inner_merch.load_config = counted  # type: ignore[method-assign]
            self.snapshot = ConfigSnapshot(
                Flaky(self.inner_merch, self.down), self.health, max_stale_seconds=MAX_STALE, clock=self.clock
            )
            self.store = CachedAccountStore(
                Flaky(backend.accounts(), self.down), self.health, MAX_STALE, self.clock
            )
            self.usage = FailOpenUsage(Flaky(backend.usage(), self.down), self.health)
            self.rebuilds = ResilientRebuilds(Flaky(backend.rebuilds(), self.down), self.health)
            self.poller = Poller(
                self.snapshot, Flaky(backend.rebuilds(), self.down), self.health, interval=1, control_stale_seconds=180
            )

        def install(self) -> None:
            monkeypatch.setattr(catalog, "merchandising", self.snapshot)
            monkeypatch.setattr(catalog, "store", self.store)
            monkeypatch.setattr(catalog, "usage", self.usage)
            monkeypatch.setattr(catalog, "rebuilds", self.rebuilds)

    return Plane()


def _account(backend):  # type: ignore[no-untyped-def]
    return backend.accounts().create_account("Acme").account.account_id


def _version(backend, account_id: str) -> int:  # type: ignore[no-untyped-def]
    rows = backend.query("SELECT version FROM config_versions WHERE account_id = ?", (account_id,))
    return int(rows[0][0]) if rows else 0


def _rule(name: str = "r", **body) -> RuleBody:  # type: ignore[no-untyped-def]
    return RuleBody(name=name, condition={"match": "always"}, **{"hide": ["P1"], **body})


def _rewrite(query: str, rewrite: str) -> RewriteBody:
    return RewriteBody(query=query, rewrite=rewrite)


def _add(store, aid, query, rewrite, found, status="approved"):  # type: ignore[no-untyped-def]
    return store.add_rewrite(aid, _rewrite(query, rewrite), status=status, source="manual", products_found=found,
                             sample_product_ids=("P1",))


# a. versions ---------------------------------------------------------------------------------------------------------

def test_every_mutation_bumps_the_version_once_and_a_refused_one_does_not(backend, monkeypatch) -> None:
    store, aid = backend.merchandising(), _account(backend)
    assert _version(backend, aid) == 0
    rule = store.create_rule(aid, _rule())
    assert _version(backend, aid) == 1
    assert store.replace_rule(aid, rule.rule_id, _rule("renamed")) is not None
    assert _version(backend, aid) == 2
    assert store.replace_rule(aid, "rule-missing", _rule()) is None
    assert store.delete_rule(aid, "rule-missing") is False
    assert _version(backend, aid) == 2
    assert store.delete_rule(aid, rule.rule_id) is True
    assert _version(backend, aid) == 3
    syn = store.create_synonyms(aid, SynonymBody(kind="two_way", terms=["tv", "television"]))
    assert _version(backend, aid) == 4
    assert store.replace_synonyms(aid, syn.synonym_id, SynonymBody(kind="two_way", terms=["tv", "telly"])) is not None
    assert store.replace_synonyms(aid, "syn-missing", SynonymBody(kind="two_way", terms=["a", "b"])) is None
    assert _version(backend, aid) == 5
    assert store.delete_synonyms(aid, "syn-missing") is False
    assert store.delete_synonyms(aid, syn.synonym_id) is True
    assert _version(backend, aid) == 6
    rewrite = _add(store, aid, "couch", "sofa", 3, status="suggested")
    assert _version(backend, aid) == 7
    with pytest.raises(DuplicateRewrite):
        _add(store, aid, "couch", "sofa", 3)
    assert _version(backend, aid) == 7
    assert store.set_rewrite_status(aid, rewrite.rewrite_id, "approved") is not None
    assert store.set_rewrite_status(aid, "rw-missing", "approved") is None
    assert _version(backend, aid) == 8
    assert store.delete_rewrite(aid, "rw-missing") is False
    assert store.delete_rewrite(aid, rewrite.rewrite_id) is True
    assert _version(backend, aid) == 9
    monkeypatch.setattr(store_module, "MAX_RULES", 1)
    store.create_rule(aid, _rule())
    with pytest.raises(LimitReached):
        store.create_rule(aid, _rule())
    assert _version(backend, aid) == 10
    monkeypatch.setattr(store_module, "MAX_SYNONYM_SETS", 0)
    with pytest.raises(LimitReached):
        store.create_synonyms(aid, SynonymBody(kind="two_way", terms=["a", "b"]))
    monkeypatch.setattr(store_module, "MAX_REWRITES", 0)
    with pytest.raises(LimitReached):
        _add(store, aid, "x", "y", 1)
    assert _version(backend, aid) == 10


def test_deleting_an_account_removes_its_version_and_versions_read_in_chunks(backend) -> None:
    store, aid = backend.merchandising(), _account(backend)
    other = backend.accounts().create_account("Other").account.account_id
    store.create_rule(aid, _rule())
    store.create_rule(other, _rule())
    store.create_rule(other, _rule())
    unknown = [f"acct-none-{i}" for i in range(1200)]
    assert store.config_versions([aid, other, *unknown]) == {aid: 1, other: 2, **dict.fromkeys(unknown, 0)}
    assert store.config_versions([]) == {}
    backend.storage.purge_account(aid)
    assert backend.query("SELECT * FROM config_versions WHERE account_id = ?", (aid,)) == []
    assert store.config_versions([aid, other]) == {aid: 0, other: 2}


# b. load_config ------------------------------------------------------------------------------------------------------

def test_load_config_reproduces_the_individual_reads(backend) -> None:
    store, aid = backend.merchandising(), _account(backend)
    assert store.load_config(aid).version == 0 and store.load_config(aid).rules == ()
    for i in range(3):
        store.create_rule(aid, _rule(f"rule {i}", hide=[f"P{i}"]))
    store.create_synonyms(aid, SynonymBody(kind="two_way", terms=["tv", "television"]))
    store.create_synonyms(aid, SynonymBody(kind="one_way", input="couch", synonyms=["sofa"]))
    _add(store, aid, "Settee", "sofa", 2)
    _add(store, aid, "settee", "couch", 9)  # most products wins
    _add(store, aid, "settee", "lounger", 9)  # a tie on products, same second: the newest wins
    _add(store, aid, "settee", "bench", 50, status="suggested")  # not approved: never served
    _add(store, aid, "sneakers", "shoes", 4)
    config = store.load_config(aid)
    assert config.version == _version(backend, aid) == 10
    assert list(config.rules) == store.list_rules(aid) and len(config.rules) == 3
    assert list(config.synonyms) == store.list_synonyms(aid) and len(config.synonyms) == 2
    assert set(config.rewrites) == {"settee", "sneakers"}
    for query in ("settee", "Settee ", "sneakers", "sofa"):
        assert config.rewrites.get(normalize_query(query)) == store.approved_rewrite(aid, query)
    assert config.rewrites["settee"].rewrite == "lounger"


# helpers for searches ------------------------------------------------------------------------------------------------

def _load(api, key, *products):  # type: ignore[no-untyped-def]
    response = api.put("/v1/catalog/products", headers=key, json={"products": list(products)})
    assert response.status_code == 200 and response.json()["failed"] == [], response.text


def _p(pid: str, title: str, brand: str = "Acme") -> dict:
    return {"product_id": pid, "locale": "us", "title": title, "brand": brand}


def _sofas(api, key) -> None:  # type: ignore[no-untyped-def]
    _load(api, key, _p("P1", "grey sofa"), _p("P2", "blue sofa"), _p("P3", "green sofa", "Zed"),
          _p("P4", "office chair", "Zed"))


def _search(api, key, query="sofa", **extra):  # type: ignore[no-untyped-def]
    response = api.post("/v1/catalog/search", headers=key, json={"query": query, **extra})
    return response


def _ids(response) -> list[str]:  # type: ignore[no-untyped-def]
    assert response.status_code == 200, response.text
    return [r["product_id"] for r in response.json()["results"]]


def _pin(store, aid, product, query="sofa"):  # type: ignore[no-untyped-def]
    return store.create_rule(aid, RuleBody(
        name=f"pin {product}", condition={"match": "contains", "query": query},
        pins=[{"product_id": product, "position": 1}],
    ))


# c. all vs data ------------------------------------------------------------------------------------------------------

def test_search_is_identical_in_all_and_data(cluster, api, backend, plane) -> None:  # noqa: F811
    account = _sign_up(api, "Acme")
    key, aid = {"X-API-Key": account["api_key"]}, account["account_id"]
    _sofas(api, key)
    store = catalog.merchandising
    _pin(store, aid, "P4")
    store.create_rule(aid, RuleBody(name="hide", condition={"match": "is", "query": "sofa"}, hide=["P3"]))
    store.create_synonyms(aid, SynonymBody(kind="one_way", input="couch", synonyms=["sofa"]))
    _add(store, aid, "settee", "sofa", 3)
    searches = [
        {"query": "sofa"}, {"query": "sofa", "facets": ["brand"]}, {"query": "settee"}, {"query": "grey couch"},
        {"query": "office chair"}, {"query": "nothing matches this"}, {"query": "sofa", "page_size": 1, "page": 2},
    ]

    def run() -> list[dict]:
        answers = []
        for body in searches:
            response = api.post("/v1/catalog/search", headers=key, json=body)
            assert response.status_code == 200, response.text
            answers.append({k: v for k, v in response.json().items() if k != "query_id"})
        return answers

    as_all = run()
    assert as_all[0]["applied_rules"] and as_all[2]["rewritten_query"] == "sofa" and as_all[3]["expanded_queries"]
    plane.install()
    assert catalog.merchandising is plane.snapshot
    assert run() == as_all


# d. refresh ----------------------------------------------------------------------------------------------------------

def test_a_change_shows_after_a_refresh_and_an_unchanged_version_is_not_reloaded(cluster, api, backend, plane) -> None:  # noqa: F811
    account = _sign_up(api, "Acme")
    key, aid = {"X-API-Key": account["api_key"]}, account["account_id"]
    _sofas(api, key)
    plane.install()
    assert _ids(_search(api, key)) == ["P1", "P2", "P3"]
    assert plane.loads == [aid]
    _pin(backend.merchandising(), aid, "P3")
    assert _ids(_search(api, key)) == ["P1", "P2", "P3"]  # cached: not yet
    assert plane.snapshot.refresh() is True
    assert _ids(_search(api, key)) == ["P3", "P1", "P2"]
    assert plane.loads == [aid, aid]
    assert plane.snapshot.refresh() is True and plane.snapshot.refresh() is True
    assert _ids(_search(api, key)) == ["P3", "P1", "P2"]
    assert plane.loads == [aid, aid]  # same version: no reload
    assert plane.snapshot.status() == {"accounts": 1, "age_seconds": 0}


# e. database unreachable ---------------------------------------------------------------------------------------------

def test_search_keeps_serving_when_the_database_is_unreachable(cluster, api, backend, plane, caplog) -> None:  # noqa: F811
    seen = _sign_up(api, "Seen")
    unseen = _sign_up(api, "Unseen")
    key, aid = {"X-API-Key": seen["api_key"]}, seen["account_id"]
    other = {"X-API-Key": unseen["api_key"]}
    _sofas(api, key)
    _sofas(api, other)
    _pin(backend.merchandising(), aid, "P3")
    plane.install()
    assert plane.store.authenticate(unseen["api_key"]) is not None  # known to the key cache, not to the snapshot
    assert _ids(_search(api, key)) == ["P3", "P1", "P2"]
    plane.poller.tick()
    assert plane.poller.status()["database"] == "ok"

    plane.down[0] = True
    with caplog.at_level(logging.INFO, logger="app.dataplane.health"):
        assert _ids(_search(api, key)) == ["P3", "P1", "P2"]
        assert _ids(_search(api, key)) == ["P3", "P1", "P2"]
        plane.poller.tick()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "RuntimeError" in warnings[0].getMessage()
    assert "secret" not in caplog.text
    assert plane.health.up is False
    status = plane.poller.status()
    assert (status["status"], status["database"]) == ("degraded", "unreachable")

    denied = _search(api, other)
    assert denied.status_code == 503  # no cached index facts or configuration for it
    unknown = _search(api, {"X-API-Key": "dsk_" + "z" * 43})
    assert unknown.status_code == 503  # never accepted before: refused, not guessed

    plane.clock.now += MAX_STALE + 1
    assert _search(api, key).status_code == 503  # too long unverified
    with pytest.raises(HTTPException) as refused:
        plane.snapshot.list_rules(aid)
    assert refused.value.status_code == 503

    plane.down[0] = False
    plane.poller.tick()
    assert plane.health.up and plane.poller.status()["database"] == "ok"
    assert _ids(_search(api, key)) == ["P3", "P1", "P2"]


# f. accounts never mix -----------------------------------------------------------------------------------------------

def test_each_account_only_ever_sees_its_own_rules(cluster, api, backend, plane) -> None:  # noqa: F811
    a, b = _sign_up(api, "A"), _sign_up(api, "B")
    keys = {"a": {"X-API-Key": a["api_key"]}, "b": {"X-API-Key": b["api_key"]}}
    for key in keys.values():
        _sofas(api, key)
    _pin(backend.merchandising(), a["account_id"], "P2")
    _pin(backend.merchandising(), b["account_id"], "P3")
    plane.install()
    expected = {"a": ["P2", "P1", "P3"], "b": ["P3", "P1", "P2"]}
    for name in ("a", "b"):
        assert _ids(_search(api, keys[name])) == expected[name]
    plane.poller.tick()
    plane.down[0] = True
    for name in ("a", "b", "a"):
        assert _ids(_search(api, keys[name])) == expected[name]
    assert plane.health.up is False


# g. /ready -----------------------------------------------------------------------------------------------------------

def test_ready_in_the_data_role_reports_database_control_plane_and_snapshot(role_app) -> None:  # noqa: F811
    application = role_app("data")
    with TestClient(application) as client:
        ready = client.get("/ready")
        assert ready.status_code == 200
        body = ready.json()
        assert body["role"] == "data" and body["database"] == "ok"
        assert body["control_plane"] == "not_seen" and body["status"] == "degraded"
        assert body["config_snapshot"] == {"accounts": 0, "age_seconds": None}

        catalog.storage.rebuilds().touch_owner("control-1", "host")
        application.state.poller.tick()
        body = client.get("/ready").json()
        assert (body["status"], body["database"], body["control_plane"]) == ("ok", "ok", "ok")
    assert isinstance(catalog.store, CachedAccountStore)
    assert isinstance(catalog.merchandising, ConfigSnapshot)


def test_other_roles_keep_the_plain_ready_answer(role_app) -> None:  # noqa: F811
    for role in ("control", None):
        client = TestClient(role_app(role))
        assert client.get("/ready").json() == {"service": "discovery-api", "status": "ok", "role": role or "all"}


# h. key cache --------------------------------------------------------------------------------------------------------

def test_a_revoked_key_is_refused_at_once_while_the_database_is_up(backend) -> None:
    down, health, clock = [False], DatabaseHealth(), Clock()
    accounts = backend.accounts()
    store = CachedAccountStore(Flaky(accounts, down), health, MAX_STALE, clock)
    first = accounts.create_account("Acme")
    second = accounts.create_key(first.account.account_id)
    assert store.authenticate(first.api_key) is not None and store.authenticate(second.api_key) is not None
    accounts.revoke_key(first.account.account_id, first.key_hint)
    assert store.authenticate(first.api_key) is None  # live answer, not the cached one
    down[0] = True
    assert store.authenticate(second.api_key) is not None  # still cached
    with pytest.raises(HTTPException) as refused:
        store.authenticate(first.api_key)  # the refusal dropped the cache entry
    assert refused.value.status_code == 503
    assert store.public_origin_known("https://shop.example") is False
    clock.now += MAX_STALE + 1
    with pytest.raises(HTTPException):
        store.authenticate(second.api_key)


def test_usage_fails_open_and_rebuild_facts_fall_back_to_the_last_value(backend) -> None:
    down, health = [False], DatabaseHealth()
    aid = _account(backend)
    usage = FailOpenUsage(Flaky(backend.usage(), down), health)
    rebuilds = ResilientRebuilds(Flaky(backend.rebuilds(), down), health)
    assert usage.record_search(aid, 1) is True and usage.record_search(aid, 1) is False
    assert rebuilds.last_swap(aid) == 0.0
    down[0] = True
    assert usage.record_search(aid, 1) is True  # counter unreachable: search allowed
    assert rebuilds.last_swap(aid) == 0.0
    with pytest.raises(HTTPException):
        rebuilds.last_swap("acct-never-read")
    assert health.up is False


def test_control_seen_within_uses_the_owner_heartbeat(backend) -> None:
    rebuilds = backend.rebuilds()
    assert rebuilds.control_seen_within(60) is False
    rebuilds.touch_owner("control-1", "host")
    assert rebuilds.control_seen_within(60) is True


# A database that stops answering ------------------------------------------------------------------------------------

def test_a_database_that_stops_answering_is_given_up_on_and_search_serves_from_cache() -> None:
    """A hung call (not a refused one) is abandoned after the deadline; the cache answers and health goes down."""
    import threading as _threading  # noqa: PLC0415
    import time as _time  # noqa: PLC0415

    from app.dataplane.health import DatabaseHealth as _Health  # noqa: PLC0415
    from app.dataplane.poller import Poller as _Poller  # noqa: PLC0415
    from app.dataplane.resilient import CachedAccountStore as _Store  # noqa: PLC0415

    release = _threading.Event()
    hung = [False]

    class Accounts:
        def authenticate(self, api_key):  # type: ignore[no-untyped-def]
            if hung[0]:
                release.wait(30)
            return "account-a"

    class Snapshot:
        def refresh(self) -> bool:
            if hung[0]:
                release.wait(30)
            return True

        def status(self) -> dict:
            return {}

    class Rebuilds:
        def control_seen_within(self, seconds):  # type: ignore[no-untyped-def]
            return True

    health = _Health(deadline_seconds=0.2)
    store = _Store(Accounts(), health, 3600)
    assert store.authenticate("dsk_x") == "account-a"
    hung[0] = True
    started = _time.monotonic()
    assert store.authenticate("dsk_x") == "account-a"  # from the cache, after the deadline
    assert _time.monotonic() - started < 2 and not health.up
    started = _time.monotonic()
    assert store.authenticate("dsk_x") == "account-a"  # while down: no database call at all
    assert _time.monotonic() - started < 0.1

    poller = _Poller(Snapshot(), Rebuilds(), health, interval=60, control_stale_seconds=60)  # type: ignore[arg-type]
    health.succeeded()
    started = _time.monotonic()
    poller._guarded_tick()  # the poll hangs: given up on, database marked down
    assert _time.monotonic() - started < 2 and not health.up
    poller._guarded_tick()  # the previous poll is still stuck: no second one starts
    assert not health.up
    hung[0] = False
    release.set()
    _time.sleep(0.1)
    poller._guarded_tick()
    assert health.up


# Every write to the merchandising store must bump the version -------------------------------------------------------

READS = {"list_rules", "get_rule", "list_synonyms", "get_synonyms", "list_rewrites", "get_rewrite", "approved_rewrite",
         "config_versions", "load_config", "list_suggestions", "list_suggestion_blocks"}
WRITES = {"create_rule", "replace_rule", "delete_rule", "create_synonyms", "replace_synonyms", "delete_synonyms",
          "add_rewrite", "set_rewrite_status", "delete_rewrite", "replace_suggestions",
          "add_suggestion_block", "delete_suggestion_block"}  # each one is checked for a bump above
# Control-plane settings the data plane never reads, so they need no version bump: the rewrite-suggestion opt-in.
CONTROL_ONLY = {"rewrite_suggestions_enabled", "set_rewrite_suggestions", "rewrite_suggestion_accounts"}


def test_every_store_method_is_classed_as_a_read_or_a_version_bumping_write() -> None:
    """A new MerchandisingStore method fails here until it is classed; a write must bump config_versions (tested in
    test_every_mutation_bumps_the_version_once_and_a_refused_one_does_not), or the data plane never sees it."""
    from app.merchandising.store import MerchandisingStore  # noqa: PLC0415

    methods = {name for name in vars(MerchandisingStore) if not name.startswith("_")}
    assert methods == READS | WRITES | CONTROL_ONLY, methods ^ (READS | WRITES | CONTROL_ONLY)
    from app.dataplane.snapshot import ConfigSnapshot  # noqa: PLC0415

    assert not CONTROL_ONLY & set(vars(ConfigSnapshot))  # the data plane's snapshot does not serve them
