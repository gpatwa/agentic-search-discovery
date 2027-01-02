"""Discovery API entry point: health plus the local search, home and interaction routes.

The routes run over a fictional, seeded demo catalog with fake providers. By default nothing here reads
a database, a search cluster or a model. With DISCOVERY_SEARCH_BACKEND=opensearch, search ranks through
OpenSearch and falls back to the in-memory catalog when the cluster is unreachable.
"""

from __future__ import annotations

import atexit
import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI

from app.accounts import sqlite_import
from app.accounts.orphans import orphan_sweep_job
from app.config import settings_from_env
from app.dataplane.health import DatabaseHealth
from app.dataplane.poller import Poller
from app.dataplane.resilient import CachedAccountStore, FailOpenUsage, ResilientRebuilds
from app.dataplane.snapshot import ConfigSnapshot
from app.dataplane.writer import BackgroundWriter
from app.demo_data import load_demo_catalog
from app.embedding import HashingEmbedder, create_embedder
from app.engine.opensearch import OpenSearchEngine
from app.intelligence.adapter import GuardedIntentGenerator
from app.intelligence.guardrail import CatalogGroundingGuardrail
from app.intelligence.precompute import PrecomputedQueryUnderstanding, SnapshotError, load_snapshot
from app.intelligence.telemetry import InstrumentedIntentProvider
from app.jobs import JobScheduler
from app.merchandising.rewrite_job import provider_factory, rewrite_job
from app.opensearch.client import OpenSearchClient
from app.opensearch.retriever import OpenSearchRetriever
from app.opensearch.service import OpenSearchSearchService
from app.planes import plane_routers
from app.routes import catalog, home, interactions, mcp, merchandising, products, search
from app.routes.rebuild_runner import RebuildRunner
from app.security import TokenVerifier, public_keys, rate_limit
from app.security.signup_identity import SignupIdentityVerifier
from app.storage.stores import Storage, open_storage
from app.suggestions.job import mining_job

API_PREFIX = "/api/discovery"
# Every router mounted under API_PREFIX (public_keys.install and the route-guard test read this list).
API_ROUTERS = (
    search.router, products.router, catalog.router, merchandising.router, mcp.router, home.router, interactions.router,
)


logger = logging.getLogger(__name__)

MINER_TIMEOUT_SECONDS = 3.0  # the background miner's own OpenSearch timeout: it gives up sooner than a shop search


def build_scheduler(settings, storage: Storage | None) -> JobScheduler | None:  # type: ignore[no-untyped-def]
    """The background job scheduler, on the control plane only (``all`` or ``control``, never ``data``), and only with
    an accounts database and the OpenSearch backend; None when no job applies. Suggestion mining needs the query log;
    model-proposed rewrites are added to it only when the operator names a provider (``DISCOVERY_REWRITE_PROVIDER``),
    and then run only for accounts that opted in. The sweep of unused indexes needs only rebuilds."""
    if (
        storage is None or settings.role == "data" or settings.search_backend != "opensearch"
        or catalog.store is None
    ):
        return None
    runs = storage.job_runs()
    jobs = []
    if catalog.query_log is not None and catalog.merchandising is not None:
        miner_engine = OpenSearchEngine.from_settings(
            settings, timeout=min(settings.request_timeout_seconds, MINER_TIMEOUT_SECONDS)
        )
        jobs.append(mining_job(
            accounts=catalog.store, query_log=catalog.query_log, merchandising=catalog.merchandising, runs=runs,
            interval_seconds=settings.suggestion_mining_seconds, engine=miner_engine,
        ))
        factory = provider_factory(settings)
        if factory is not None:
            jobs.append(rewrite_job(
                accounts=catalog.store, query_log=catalog.query_log, merchandising=catalog.merchandising, runs=runs,
                provider=factory, interval_seconds=settings.rewrite_seconds, engine=miner_engine,
            ))
    if catalog.rebuilds is not None and settings.orphan_sweep_seconds > 0:
        jobs.append(orphan_sweep_job(
            accounts=catalog.store, rebuilds=catalog.rebuilds, engine=OpenSearchEngine.from_settings(settings),
            interval_seconds=settings.orphan_sweep_seconds, min_age_seconds=settings.orphan_min_age_seconds,
            stale_after_seconds=3 * settings.rebuild_lease_seconds, syncs=catalog.syncs,
        ))
    if not jobs:
        return None
    return JobScheduler(
        runs, jobs, tick_seconds=settings.job_tick_seconds, accounts_per_tick=settings.job_accounts_per_tick,
    )


def build_intent_observer(snapshot_path: str | None) -> InstrumentedIntentProvider | None:
    """Serve precomputed intent suggestions from a snapshot file; None (deterministic search) if unset or unusable.

    No model is called while serving. A missing or invalid snapshot is logged and ignored so search stays up.
    """
    if not snapshot_path:
        return None
    try:
        snapshot = load_snapshot(Path(snapshot_path))
    except SnapshotError as error:
        logger.warning("intent snapshot ignored, search stays deterministic: %s", error)
        return None
    provider = PrecomputedQueryUnderstanding(snapshot)
    return InstrumentedIntentProvider(GuardedIntentGenerator(provider, vocabulary=CatalogGroundingGuardrail()))


def create_app() -> FastAPI:
    experiences, documents, users = load_demo_catalog()
    settings = settings_from_env()
    embedder = create_embedder(settings)
    intent_observer = build_intent_observer(settings.intent_snapshot_path)
    if settings.search_backend == "opensearch":
        client = OpenSearchClient(
            settings.opensearch_url or "",
            username=settings.opensearch_username,
            password=settings.opensearch_password,
            verify_tls=settings.opensearch_verify_tls,
            timeout=settings.request_timeout_seconds,
        )
        engine = OpenSearchEngine(client)
        products.service = products.ProductSearchService(engine)
        products.suggest_engine = engine
        catalog.engine = engine
        catalog.search_slots = threading.BoundedSemaphore(settings.search_concurrency)
        catalog.embedder = embedder if settings.features.hybrid else None
        search.service = OpenSearchSearchService(
            OpenSearchRetriever(client),
            documents,
            users,
            # The in-memory fallback catalog is embedded with the hashing embedder, so only that embedder can search
            # its vectors. With a model (local or Azure) the fallback is lexical and the model serves the cluster.
            embedder=embedder if isinstance(embedder, HashingEmbedder) else None,
            remote_embedder=embedder,
            features=settings.features,
            intent_adapter=intent_observer,
            vector_weight=settings.hybrid_vector_weight,
            cjk_vector_weight=settings.hybrid_vector_weight_cjk,
        )
    else:
        products.service = products.UnconfiguredProductService()
        products.suggest_engine = None
        catalog.engine = None
        catalog.embedder = None
        search.service = search.LocalSearchService(
            documents, users, embedder=embedder, features=settings.features, intent_adapter=intent_observer,
            vector_weight=settings.hybrid_vector_weight,
            cjk_vector_weight=settings.hybrid_vector_weight_cjk,
        )
    home.service = home.LocalHomeService(experiences, users)
    storage = open_storage(settings)
    if storage is not None:
        # At exit, not at shutdown: a rebuild still running then records its result before the process ends.
        atexit.register(storage.close)
        sqlite_import.copy_once(storage, settings)  # Postgres with the old SQLite file still set: copy it, once
    catalog.storage = storage
    catalog.store = storage.accounts() if storage else None
    catalog.signup_mode = settings.signup_mode
    catalog.signup_verifier = (
        SignupIdentityVerifier(
            settings.signup_oidc_issuer or "",
            settings.signup_oidc_audience or "",
            settings.signup_oidc_jwks_url or "",
            required_scope=settings.signup_oidc_required_scope,
            require_email_verified=settings.signup_require_email_verified,
        )
        if settings.signup_mode == "verified"
        else None
    )
    rate_limit.configure(
        signup=settings.signup_rate_limit,
        key_create=settings.key_create_rate_limit,
        events=settings.events_rate_limit,
        public_key=settings.public_key_rate_limit,
        public_ip=settings.public_ip_rate_limit,
        storage_uri=settings.rate_limit_storage_uri,
    )
    catalog.merchandising = storage.merchandising() if storage else None
    catalog.query_log = (
        storage.query_log(retention_days=settings.query_log_retention_days)
        if storage and settings.query_log_enabled
        else None
    )
    if storage and settings.role == "data":
        # The data plane never runs rebuilds; it only reads when one finished (catalog._fresh).
        catalog.rebuilds = storage.rebuilds()
        catalog.rebuild_runner = None
        catalog.syncs = None
    elif storage:
        catalog.rebuilds = storage.rebuilds()
        catalog.syncs = storage.syncs()
        # The runner registers this process as an owner first, so the sweep sees it as alive.
        catalog.rebuild_runner = RebuildRunner(
            catalog.rebuilds, catalog.run_rebuild, catalog.clean_rebuild, lease_seconds=settings.rebuild_lease_seconds,
            workers=settings.rebuild_workers,
        )
        # A job whose process died (a running job with no heartbeat, a queued job whose owner has not been seen, for
        # three lease periods) can never finish: fail it so the account can retry.
        catalog.rebuilds.fail_stale(3 * settings.rebuild_lease_seconds)
    else:
        catalog.rebuilds = None
        catalog.rebuild_runner = None
        catalog.syncs = None
    catalog.usage = storage.usage() if storage else None
    catalog.free_max_products = settings.free_max_products
    catalog.free_max_searches_per_month = settings.free_max_searches_per_month
    catalog.suggestion_max_age_days = settings.query_log_retention_days
    scheduler = build_scheduler(settings, storage)
    merchandising.scheduler = scheduler
    merchandising.rewrite_provider = settings.rewrite_provider if settings.rewrite_provider != "none" else None
    merchandising.job_runs = storage.job_runs() if storage else None
    if storage:  # after every store has created its tables
        storage.guard()
    poller: Poller | None = None
    writer: BackgroundWriter | None = None
    if storage and settings.role == "data":
        # The data plane serves from memory and keeps serving when the database is unreachable (app/dataplane).
        health = DatabaseHealth()
        max_stale = settings.config_max_stale_seconds
        catalog.store = CachedAccountStore(catalog.store, health, max_stale)
        if catalog.query_log is not None:
            # The writer gets the store itself, not FailOpenUsage: it already survives and logs its own failures, and
            # FailOpenUsage only changes record_search.
            writer = BackgroundWriter(catalog.query_log, catalog.usage, capacity=settings.write_queue_size)
        if catalog.usage is not None:
            catalog.usage = FailOpenUsage(catalog.usage, health)
        catalog.rebuilds = ResilientRebuilds(catalog.rebuilds, health)
        snapshot = ConfigSnapshot(storage.merchandising(), health, max_stale_seconds=max_stale)
        catalog.merchandising = snapshot
        poller = Poller(
            snapshot, storage.rebuilds(), health, interval=settings.config_poll_seconds,
            control_stale_seconds=3 * settings.rebuild_lease_seconds,
        )
    catalog.writer = writer  # None in every role but data
    catalog.vector_weight = settings.hybrid_vector_weight
    mcp.enabled = settings.mcp_enabled
    catalog.cjk_vector_weight = settings.hybrid_vector_weight_cjk

    rebuild_runner = catalog.rebuild_runner

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if poller is not None:
            poller.start()
        if writer is not None:
            writer.start()
        if scheduler is not None:
            scheduler.start()  # its first tick comes a tick after start-up
        yield
        if scheduler is not None:
            scheduler.stop()  # a run in progress is not waited for: its lease expires and another host takes over
        if writer is not None:
            writer.close(timeout=5.0)  # drains before the poller stops and before storage closes at exit
        if poller is not None:
            poller.stop()
        if rebuild_runner is not None:
            # Do not wait for a running rebuild: its job is failed by the stale sweep at the next start.
            rebuild_runner.shutdown()

    application = FastAPI(
        title="Compass Discovery API",
        version="0.1.0",
        dependencies=[Depends(public_keys.key_scope)],
        lifespan=lifespan,
    )
    application.state.intent_observer = intent_observer
    application.state.poller = poller
    rate_limit.install(application)
    application.state.auth_verifier = (
        TokenVerifier(
            entra_tenant_id=settings.entra_tenant_id or "",
            audience=settings.entra_audience or "",
            tenant_map=settings.entra_tenant_map,
            principal_map=settings.entra_principal_map,
            jwks_url=settings.entra_jwks_url,
            required_scope=settings.entra_required_scope,
        )
        if settings.auth_enabled
        else None
    )

    @application.get("/health")
    async def health() -> dict[str, str]:
        """Return a stable, dependency-free service health response."""

        return {"service": "discovery-api", "status": "ok"}

    role = settings.role

    @application.get("/ready")
    async def ready() -> dict[str, object]:
        """Readiness: the process is configured and serving its role. The data plane also reports its database, the
        control plane and its config snapshot; it answers 200 even when degraded, since it keeps serving."""

        if poller is not None:
            status: dict[str, object] = {"service": "discovery-api", "role": role, **poller.status()}
            if writer is not None:
                status["writes"] = writer.stats()
            return status
        return {"service": "discovery-api", "status": "ok", "role": role}

    mounted = plane_routers(API_ROUTERS, role)
    for router in mounted:
        application.include_router(router, prefix=API_PREFIX)
    public_keys.install(
        application,
        origin_known=lambda origin: catalog.store is not None and catalog.store.public_origin_known(origin),
        routers=mounted,
        prefix=API_PREFIX,
    )
    return application


app = create_app()
