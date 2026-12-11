"""Discovery API entry point: health plus the local search, home and interaction routes.

The routes run over a fictional, seeded demo catalog with fake providers. By default nothing here reads
a database, a search cluster or a model. With DISCOVERY_SEARCH_BACKEND=opensearch, search ranks through
OpenSearch and falls back to the in-memory catalog when the cluster is unreachable.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI

from app.accounts import SqliteAccountStore, SqliteRebuildStore, SqliteUsageStore
from app.accounts.deletion import guard_account_tables
from app.analytics import SqliteQueryLog
from app.config import settings_from_env
from app.demo_data import load_demo_catalog
from app.embedding import HashingEmbedder, create_embedder
from app.intelligence.adapter import GuardedIntentGenerator
from app.intelligence.guardrail import CatalogGroundingGuardrail
from app.intelligence.precompute import PrecomputedQueryUnderstanding, SnapshotError, load_snapshot
from app.intelligence.telemetry import InstrumentedIntentProvider
from app.merchandising import SqliteMerchandisingStore
from app.opensearch.client import OpenSearchClient
from app.opensearch.retriever import OpenSearchRetriever
from app.opensearch.service import OpenSearchSearchService
from app.routes import catalog, home, interactions, merchandising, products, search
from app.routes.rebuild_runner import RebuildRunner
from app.security import TokenVerifier, public_keys, rate_limit
from app.security.signup_identity import SignupIdentityVerifier

API_PREFIX = "/api/discovery"
# Every router mounted under API_PREFIX (public_keys.install and the route-guard test read this list).
API_ROUTERS = (search.router, products.router, catalog.router, merchandising.router, home.router, interactions.router)


logger = logging.getLogger(__name__)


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
        products.service = products.OpenSearchProductService(client)
        catalog.client = client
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
        catalog.client = None
        catalog.embedder = None
        search.service = search.LocalSearchService(
            documents, users, embedder=embedder, features=settings.features, intent_adapter=intent_observer,
            vector_weight=settings.hybrid_vector_weight,
            cjk_vector_weight=settings.hybrid_vector_weight_cjk,
        )
    home.service = home.LocalHomeService(experiences, users)
    catalog.store = SqliteAccountStore(settings.accounts_db_path) if settings.accounts_db_path else None
    catalog.accounts_db_path = settings.accounts_db_path or None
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
    catalog.merchandising = SqliteMerchandisingStore(settings.accounts_db_path) if settings.accounts_db_path else None
    catalog.query_log = (
        SqliteQueryLog(settings.accounts_db_path, retention_days=settings.query_log_retention_days)
        if settings.accounts_db_path and settings.query_log_enabled
        else None
    )
    if settings.accounts_db_path:
        catalog.rebuilds = SqliteRebuildStore(settings.accounts_db_path)
        # A job whose process died (no heartbeat for three lease periods) can never finish: fail it so the account can retry.
        catalog.rebuilds.fail_stale(3 * settings.rebuild_lease_seconds)
        catalog.rebuild_runner = RebuildRunner(
            catalog.rebuilds, catalog.run_rebuild, lease_seconds=settings.rebuild_lease_seconds,
            workers=settings.rebuild_workers,
        )
    else:
        catalog.rebuilds = None
        catalog.rebuild_runner = None
    catalog.usage = SqliteUsageStore(settings.accounts_db_path) if settings.accounts_db_path else None
    catalog.free_max_products = settings.free_max_products
    catalog.free_max_searches_per_month = settings.free_max_searches_per_month
    if settings.accounts_db_path:  # after every store has created its tables
        guard_account_tables(settings.accounts_db_path)
    catalog.vector_weight = settings.hybrid_vector_weight
    catalog.cjk_vector_weight = settings.hybrid_vector_weight_cjk

    rebuild_runner = catalog.rebuild_runner

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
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

    for router in API_ROUTERS:
        application.include_router(router, prefix=API_PREFIX)
    public_keys.install(
        application,
        origin_known=lambda origin: catalog.store is not None and catalog.store.public_origin_known(origin),
        routers=API_ROUTERS,
        prefix=API_PREFIX,
    )
    return application


app = create_app()
