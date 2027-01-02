"""Validated, local-first configuration for the immersive discovery service."""

from __future__ import annotations

import json
import os
from enum import Enum
from typing import Any, Literal, Mapping

from limits import parse as parse_rate_limit
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Environment(str, Enum):
    """Environments accepted by the local discovery service."""

    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class FeatureFlags(BaseModel):
    """Provider-neutral ranking features with conservative defaults."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    lexical: bool = True
    vector: bool = False
    hybrid: bool = False
    learned: bool = False
    llm: bool = False

    @model_validator(mode="after")
    def validate_composition(self) -> FeatureFlags:
        if self.hybrid and not (self.lexical or self.vector):
            raise ValueError("hybrid search requires lexical or vector search")
        return self


def _check_database_url(url: str, environment: Environment) -> None:
    """Messages never quote the URL: it may hold a password."""
    if not url.startswith(("postgresql://", "postgres://")):
        raise ValueError("database_url must start with postgresql://")
    import psycopg  # noqa: PLC0415 - SQLite installs do not load the driver
    from psycopg.conninfo import conninfo_to_dict  # noqa: PLC0415

    try:
        options = conninfo_to_dict(url)
    except psycopg.Error:
        raise ValueError("database_url is not a valid Postgres URL") from None
    if str(options.get("host", "")).startswith("/"):
        return  # a Unix socket on this machine
    verified = {"verify-ca", "verify-full"}
    if environment is Environment.PRODUCTION and options.get("sslmode") not in verified:
        raise ValueError("production requires sslmode=verify-ca or verify-full in database_url")
    if environment is Environment.STAGING and options.get("sslmode") not in verified | {"require"}:
        raise ValueError("staging requires sslmode=require or stronger in database_url")


class DiscoverySettings(BaseModel):
    """Runtime settings that are safe to construct without external services."""

    # A validation error must not print the settings: they hold passwords.
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    environment: Environment = Environment.LOCAL
    profile: str = Field(default="local", min_length=1, max_length=32)
    host: str = Field(default="127.0.0.1", min_length=1, max_length=253)
    port: int = Field(default=8000, ge=1, le=65535)
    fake_provider: bool = True
    no_model: bool = True
    auth_enabled: bool = False
    tls_enabled: bool = False
    audit_logging_enabled: bool = False
    max_request_events: int = Field(default=100, ge=1, le=1000)
    request_timeout_seconds: float = Field(default=5.0, gt=0.0, le=60.0)
    candidate_cap: int = Field(default=100, ge=1, le=1000)
    search_backend: Literal["memory", "opensearch"] = "memory"
    opensearch_url: str | None = Field(default=None, max_length=512)
    opensearch_username: str | None = Field(default=None, max_length=255)
    opensearch_password: str | None = Field(default=None, max_length=512, repr=False)
    opensearch_verify_tls: bool = True
    embedding_provider: Literal["hashing", "local", "azure_openai"] = "hashing"
    embedding_dimensions: int = Field(default=384, ge=8, le=4096)
    # RRF weight of the vector source against 1.0 for lexical. The model scored above BM25 on every benchmark, and
    # weighting it 3x beat equal fusion on WANDS and ESCI en and es (docs/research/retrieval-benchmarks.md).
    hybrid_vector_weight: float = Field(default=3.0, ge=0.0, le=100.0, allow_inf_nan=False)
    # The same weight for queries with kana or CJK characters. With bigram BM25 on ESCI ja, both held-out halves chose
    # 2, and 3 trailed equal fusion on short queries. Chinese shares the tokenizer but was not benchmarked.
    hybrid_vector_weight_cjk: float = Field(default=2.0, ge=0.0, le=100.0, allow_inf_nan=False)
    # Self-serve catalogue API (app/routes/catalog.py): off unless a database is set. Sign-up is a separate switch.
    accounts_db_path: str | None = Field(default=None, max_length=1024)  # SQLite, for one host
    database_url: str | None = Field(default=None, max_length=2048, repr=False)  # Postgres, for several; wins if set
    database_schema: str = Field(default="discovery", pattern=r"^[a-z_][a-z0-9_]{0,62}$")
    database_pool_size: int = Field(default=10, ge=1, le=100)
    signup_mode: Literal["off", "open", "verified"] = "off"
    signup_oidc_issuer: str | None = Field(default=None, max_length=512)
    signup_oidc_audience: str | None = Field(default=None, max_length=255)
    signup_oidc_jwks_url: str | None = Field(default=None, max_length=512)
    signup_oidc_required_scope: str | None = Field(default=None, max_length=128)
    signup_require_email_verified: bool = True
    signup_rate_limit: str = Field(default="5/hour", max_length=64)
    key_create_rate_limit: str = Field(default="20/hour", max_length=64)
    events_rate_limit: str = Field(default="600/minute", max_length=64)
    public_key_rate_limit: str = Field(default="600/minute", max_length=64)  # per public key
    public_ip_rate_limit: str = Field(default="60/minute", max_length=64)  # per client IP, public-key requests only
    rate_limit_storage_uri: str = Field(default="memory://", max_length=512)
    # Free-plan limits on the catalogue API (docs/CATALOG_API.md); 0 means unlimited. The usage plan is never capped.
    free_max_products: int = Field(default=0, ge=0, le=1_000_000_000)
    free_max_searches_per_month: int = Field(default=0, ge=0, le=1_000_000_000)
    # Catalogue searches are logged per account for search analytics (docs/CATALOG_API.md). Only with an accounts DB.
    query_log_enabled: bool = True
    # MCP tools for a customer's own AI agent at POST /v1/mcp (docs/CATALOG_API.md). Off by default; the route answers
    # 404 while off.
    mcp_enabled: bool = False
    query_log_retention_days: int = Field(default=90, ge=1, le=365)  # owner decision, 2026-12-09
    # Index rebuilds run in the background (docs/CATALOG_API.md): worker threads per process, and how long an account's
    # rebuild lease lasts without renewal (a rebuild renews it every third of this).
    rebuild_workers: int = Field(default=1, ge=1, le=8)
    search_concurrency: int = Field(default=8, ge=1, le=64)  # catalogue searches worked on at once, per process
    rebuild_lease_seconds: int = Field(default=60, ge=15, le=3600)
    # Query completions are mined in the background on the control plane (app/suggestions/job.py): how often each
    # account is mined (0 turns the schedule off; "Refresh now" still works), how often the scheduler looks for due
    # accounts, and how many accounts one look may mine, one at a time.
    suggestion_mining_seconds: int = Field(default=86400, ge=0, le=30 * 86400)
    # Indexes a rebuild left behind are deleted in the background on the control plane (app/accounts/orphans.py): how
    # often each account is swept (0 turns it off), and how old an unused index must be before it is deleted.
    orphan_sweep_seconds: int = Field(default=86400, ge=0, le=30 * 86400)
    orphan_min_age_seconds: int = Field(default=3600, ge=600, le=7 * 86400)
    # Model-proposed rewrites for zero-result searches, scheduled per account (app/merchandising/rewrite_job.py). Off
    # unless the operator names a provider here AND the merchant opts the account in. "scripted" (a fixed reply, no
    # model) is for the local and test environments only. Proposals wait for a person's approval.
    rewrite_provider: Literal["none", "azure_openai_chat", "claude_cli", "scripted"] = "none"
    rewrite_seconds: int = Field(default=86400, ge=0, le=30 * 86400)
    rewrite_claude_model: str = Field(default="haiku", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    rewrite_scripted_text: str = Field(default="", max_length=500)  # comma-separated replies of the scripted provider
    job_tick_seconds: float = Field(default=60.0, ge=1.0, le=3600.0)
    job_accounts_per_tick: int = Field(default=20, ge=1, le=1000)
    # Control and data plane roles (docs/PLANES.md): all (one process, self-run), control or data.
    role: Literal["all", "control", "data"] = "all"
    # Data plane: how often it checks the database for changed search configuration, and how long it keeps serving a
    # configuration it can no longer verify (database unreachable) before it refuses.
    config_poll_seconds: float = Field(default=2.0, ge=0.2, le=60)
    config_max_stale_seconds: int = Field(default=86400, ge=60, le=604800)
    # Data plane: query-log and event writes wait in a queue of this size for one background writer; when it is full
    # they are dropped (search is never slowed) and counted.
    write_queue_size: int = Field(default=10_000, ge=100, le=1_000_000)
    embedding_max_texts: int = Field(default=1000, ge=1, le=1_000_000)
    local_embedding_endpoint: str = Field(default="http://localhost:11434", max_length=512)
    local_embedding_model: str = Field(default="Snowflake/snowflake-arctic-embed-m-v2.0", min_length=1, max_length=255)
    # One Compose service name (a single DNS label, so never a public host) that local_embedding_endpoint may name
    # besides loopback: the self-run stack's embedder container on the same machine. Local environment only.
    local_embedding_service_host: str | None = Field(default=None, pattern=r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
    embedding_query_prefix: str = Field(default="query: ", max_length=64)
    embedding_document_prefix: str = Field(default="", max_length=64)
    azure_openai_endpoint: str | None = Field(default=None, max_length=512)
    azure_openai_deployment: str | None = Field(default=None, max_length=255)
    azure_openai_api_key: str | None = Field(default=None, max_length=512, repr=False)
    azure_openai_api_version: str = Field(default="2024-10-21", max_length=32)
    azure_openai_auth: Literal["key", "managed_identity", "az_cli"] = "key"
    intent_snapshot_path: str | None = Field(default=None, max_length=1024)
    intent_provider: Literal["none", "azure_openai_chat"] = "none"
    intent_deployment: str | None = Field(default=None, max_length=255)
    intent_max_requests: int = Field(default=1000, ge=1, le=1_000_000)
    intent_cost_per_request_usd: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    intent_max_spend_usd: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    entra_tenant_id: str | None = Field(default=None, max_length=64)
    entra_audience: str | None = Field(default=None, max_length=255)
    entra_jwks_url: str | None = Field(default=None, max_length=512)
    entra_required_scope: str | None = Field(default=None, max_length=128)
    entra_tenant_map: dict[str, str] = Field(default_factory=dict)
    entra_principal_map: dict[str, str] = Field(default_factory=dict)
    features: FeatureFlags = Field(default_factory=FeatureFlags)

    @model_validator(mode="before")
    @classmethod
    def default_search_mode_from_embedder(cls, data: object) -> object:
        """Vector and hybrid search default to on only when a real embedding model is configured.

        The model-free hashing embedder scored below BM25 on every benchmark, so with it the default is lexical only
        (docs/research/retrieval-benchmarks.md). A flag set explicitly, by env or in code, always wins.
        """
        if not isinstance(data, dict):
            return data
        has_model = data.get("embedding_provider", "hashing") != "hashing"
        features = data.get("features")
        if features is None:
            return {**data, "features": FeatureFlags(vector=has_model, hybrid=has_model)}
        if isinstance(features, FeatureFlags):
            explicit = features.model_fields_set
            update = {name: has_model for name in ("vector", "hybrid") if name not in explicit}
            if update:
                return {**data, "features": features.model_copy(update=update)}
        return data

    @model_validator(mode="after")
    def validate_runtime_safety(self) -> DiscoverySettings:
        if self.environment in {Environment.LOCAL, Environment.TEST}:
            if self.profile not in {"local", "test"}:
                raise ValueError("local and test environments require a matching profile")
        elif self.profile in {"local", "test"}:
            raise ValueError("staging and production require a non-local profile")

        if 0 < self.suggestion_mining_seconds < 60:
            raise ValueError("suggestion_mining_seconds must be 0 (off) or at least 60")
        if 0 < self.orphan_sweep_seconds < 60:
            raise ValueError("orphan_sweep_seconds must be 0 (off) or at least 60")
        if 0 < self.rewrite_seconds < 60:
            raise ValueError("rewrite_seconds must be 0 (off) or at least 60")
        if self.rewrite_provider == "scripted" and self.environment not in {Environment.LOCAL, Environment.TEST}:
            raise ValueError("rewrite_provider=scripted is for the local and test environments only")
        if self.rewrite_provider in {"azure_openai_chat", "claude_cli"} and self.no_model:
            raise ValueError(f"rewrite_provider={self.rewrite_provider} is a model call and requires no_model=False")
        if self.rewrite_provider == "azure_openai_chat" and self.intent_provider != "azure_openai_chat":
            raise ValueError("rewrite_provider=azure_openai_chat uses the intent provider's Azure settings: set "
                             "intent_provider=azure_openai_chat")

        if self.local_embedding_service_host and self.environment is not Environment.LOCAL:
            raise ValueError("local_embedding_service_host is only allowed in the local environment")

        if self.search_backend == "opensearch":
            if not self.opensearch_url:
                raise ValueError("search_backend=opensearch requires opensearch_url")
            if self.environment in {Environment.STAGING, Environment.PRODUCTION}:
                if not self.opensearch_url.startswith("https://"):
                    raise ValueError("staging and production require an https opensearch_url")
                if not (self.opensearch_username and self.opensearch_password):
                    raise ValueError("staging and production require opensearch credentials")
                if not self.opensearch_verify_tls and self.environment is Environment.PRODUCTION:
                    raise ValueError("production requires TLS verification for opensearch")
        if self.database_url:
            _check_database_url(self.database_url, self.environment)
        if self.embedding_provider == "local":
            if self.no_model:
                raise ValueError("embedding_provider=local is a model call and requires no_model=False")
            if self.search_backend != "opensearch":
                raise ValueError("embedding_provider=local requires search_backend=opensearch")
            from app.embedding.local_model import is_loopback_http  # noqa: PLC0415

            if not is_loopback_http(self.local_embedding_endpoint, self.local_embedding_service_hosts):
                raise ValueError(
                    "local_embedding_endpoint must be http on localhost, 127.0.0.1 or ::1"
                    " (or on local_embedding_service_host in the local environment)"
                )
        if self.embedding_provider == "azure_openai":
            if self.no_model:
                raise ValueError("embedding_provider=azure_openai is a model call and requires no_model=False")
            if self.search_backend != "opensearch":
                raise ValueError("embedding_provider=azure_openai requires search_backend=opensearch")
            if not (self.azure_openai_endpoint and self.azure_openai_deployment):
                raise ValueError("azure_openai needs an endpoint and a deployment")
            if self.azure_openai_auth == "key" and not self.azure_openai_api_key:
                raise ValueError("azure_openai_auth=key needs an api key (or use managed_identity or az_cli)")
            if self.azure_openai_auth != "key" and self.azure_openai_api_key:
                raise ValueError("an api key is set but azure_openai_auth is not key; remove the key or the mode")
            if not self.azure_openai_endpoint.startswith("https://"):
                raise ValueError("azure_openai_endpoint must be https")
        if self.intent_provider == "azure_openai_chat":
            if self.no_model:
                raise ValueError("intent_provider=azure_openai_chat is a model call and requires no_model=False")
            if not (self.azure_openai_endpoint and self.intent_deployment):
                raise ValueError("azure_openai_chat needs azure_openai_endpoint and intent_deployment")
            if not self.azure_openai_endpoint.startswith("https://"):
                raise ValueError("azure_openai_endpoint must be https")
            if self.azure_openai_auth == "key" and not self.azure_openai_api_key:
                raise ValueError("azure_openai_auth=key needs an api key (or use managed_identity or az_cli)")
            if self.azure_openai_auth != "key" and self.azure_openai_api_key:
                raise ValueError("an api key is set but azure_openai_auth is not key; remove the key or the mode")
        if self.auth_enabled:
            if not (self.entra_tenant_id and self.entra_audience):
                raise ValueError("auth_enabled requires entra_tenant_id and entra_audience")
            if self.entra_tenant_map.get(self.entra_tenant_id) in (None, ""):
                raise ValueError("auth_enabled requires entra_tenant_map to map entra_tenant_id to a tenant")
            if self.entra_jwks_url and self.environment in {Environment.STAGING, Environment.PRODUCTION}:
                if not self.entra_jwks_url.startswith("https://"):
                    raise ValueError("staging and production require an https entra_jwks_url")
        for limit_name in (
            "signup_rate_limit", "key_create_rate_limit", "events_rate_limit", "public_key_rate_limit",
            "public_ip_rate_limit",
        ):
            try:
                parse_rate_limit(getattr(self, limit_name))
            except ValueError:
                raise ValueError(f"{limit_name} must be a rate such as 5/hour") from None
        if self.signup_mode == "verified" and not (
            self.signup_oidc_issuer and self.signup_oidc_audience and self.signup_oidc_jwks_url
        ):
            raise ValueError("signup_mode=verified requires signup_oidc_issuer, signup_oidc_audience and signup_oidc_jwks_url")
        if self.environment in {Environment.STAGING, Environment.PRODUCTION}:
            if self.signup_mode == "open":
                raise ValueError("open sign-up is for local use; use verified")
            if self.signup_mode == "verified":
                for url_name in ("signup_oidc_jwks_url", "signup_oidc_issuer"):
                    if not (getattr(self, url_name) or "").startswith("https://"):
                        raise ValueError(f"staging and production require an https {url_name}")
        if self.no_model and (self.features.learned or self.features.llm):
            raise ValueError("learned and llm features require no_model=False")
        if self.environment is Environment.PRODUCTION:
            # Production must not run on fake providers, and must have auth, TLS and audit logging on.
            # `no_model` is deliberately unconstrained: a deterministic, model-free ranker is a valid
            # production choice, and learned/LLM features are already gated on `no_model=False` above.
            unsafe = [
                name
                for name, ok in {
                    "fake_provider": self.fake_provider is False,
                    "auth_enabled": self.auth_enabled is True,
                    "tls_enabled": self.tls_enabled is True,
                    "audit_logging_enabled": self.audit_logging_enabled is True,
                }.items()
                if not ok
            ]
            if unsafe:
                raise ValueError(
                    "production requires real providers and auth, TLS, and audit safeguards: " + ", ".join(unsafe)
                )
        return self

    @property
    def local_embedding_service_hosts(self) -> frozenset[str]:
        """Hosts besides loopback that the local embedding endpoint may name (none unless configured)."""
        return frozenset({self.local_embedding_service_host}) if self.local_embedding_service_host else frozenset()

    @property
    def has_accounts_database(self) -> bool:
        return bool(self.database_url or self.accounts_db_path)

    def redacted_dump(self) -> dict[str, Any]:
        """Return the serializable configuration without secret material."""

        dump = self.model_dump(mode="json", exclude={"opensearch_password", "azure_openai_api_key", "database_url"})
        dump["database_url_set"] = bool(self.database_url)
        dump["opensearch_password_set"] = bool(self.opensearch_password)
        dump["azure_openai_credential_set"] = bool(self.azure_openai_api_key)
        return dump


def _parse_string_map(value: str, *, name: str) -> dict[str, str]:
    try:
        parsed = json.loads(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a JSON object of strings") from exc
    if not isinstance(parsed, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()):
        raise ValueError(f"{name} must be a JSON object of strings")
    return parsed


def _parse_bool(value: str, *, name: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")


def settings_from_env(environ: Mapping[str, str] | None = None) -> DiscoverySettings:
    """Build settings from ``DISCOVERY_`` variables; the OpenSearch password is held but never dumped."""

    values: dict[str, Any] = {}
    source = os.environ if environ is None else environ
    names = {
        "ENVIRONMENT": "environment",
        "PROFILE": "profile",
        "HOST": "host",
        "PORT": "port",
        "FAKE_PROVIDER": "fake_provider",
        "NO_MODEL": "no_model",
        "AUTH_ENABLED": "auth_enabled",
        "TLS_ENABLED": "tls_enabled",
        "AUDIT_LOGGING_ENABLED": "audit_logging_enabled",
        "MAX_REQUEST_EVENTS": "max_request_events",
        "REQUEST_TIMEOUT_SECONDS": "request_timeout_seconds",
        "HYBRID_VECTOR_WEIGHT": "hybrid_vector_weight",
        "HYBRID_VECTOR_WEIGHT_CJK": "hybrid_vector_weight_cjk",
        "CANDIDATE_CAP": "candidate_cap",
        "ACCOUNTS_DB": "accounts_db_path",
        "DATABASE_URL": "database_url",
        "DATABASE_SCHEMA": "database_schema",
        "DATABASE_POOL_SIZE": "database_pool_size",
        "SIGNUP_MODE": "signup_mode",
        "SIGNUP_OIDC_ISSUER": "signup_oidc_issuer",
        "SIGNUP_OIDC_AUDIENCE": "signup_oidc_audience",
        "SIGNUP_OIDC_JWKS_URL": "signup_oidc_jwks_url",
        "SIGNUP_OIDC_REQUIRED_SCOPE": "signup_oidc_required_scope",
        "SIGNUP_REQUIRE_EMAIL_VERIFIED": "signup_require_email_verified",
        "SIGNUP_RATE_LIMIT": "signup_rate_limit",
        "KEY_CREATE_RATE_LIMIT": "key_create_rate_limit",
        "EVENTS_RATE_LIMIT": "events_rate_limit",
        "PUBLIC_KEY_RATE_LIMIT": "public_key_rate_limit",
        "PUBLIC_IP_RATE_LIMIT": "public_ip_rate_limit",
        "RATE_LIMIT_STORAGE_URI": "rate_limit_storage_uri",
        "FREE_MAX_PRODUCTS": "free_max_products",
        "FREE_MAX_SEARCHES_PER_MONTH": "free_max_searches_per_month",
        "QUERY_LOG_ENABLED": "query_log_enabled",
        "MCP_ENABLED": "mcp_enabled",
        "QUERY_LOG_RETENTION_DAYS": "query_log_retention_days",
        "REBUILD_WORKERS": "rebuild_workers",
        "SEARCH_CONCURRENCY": "search_concurrency",
        "REBUILD_LEASE_SECONDS": "rebuild_lease_seconds",
        "ROLE": "role",
        "SUGGESTION_MINING_SECONDS": "suggestion_mining_seconds",
        "JOB_TICK_SECONDS": "job_tick_seconds",
        "ORPHAN_SWEEP_SECONDS": "orphan_sweep_seconds",
        "ORPHAN_MIN_AGE_SECONDS": "orphan_min_age_seconds",
        "REWRITE_PROVIDER": "rewrite_provider",
        "REWRITE_SECONDS": "rewrite_seconds",
        "REWRITE_CLAUDE_MODEL": "rewrite_claude_model",
        "REWRITE_SCRIPTED_TEXT": "rewrite_scripted_text",
        "JOB_ACCOUNTS_PER_TICK": "job_accounts_per_tick",
        "CONFIG_POLL_SECONDS": "config_poll_seconds",
        "CONFIG_MAX_STALE_SECONDS": "config_max_stale_seconds",
        "WRITE_QUEUE_SIZE": "write_queue_size",
        "SEARCH_BACKEND": "search_backend",
        "OPENSEARCH_URL": "opensearch_url",
        "OPENSEARCH_USERNAME": "opensearch_username",
        "OPENSEARCH_PASSWORD": "opensearch_password",
        "OPENSEARCH_VERIFY_TLS": "opensearch_verify_tls",
        "EMBEDDING_PROVIDER": "embedding_provider",
        "EMBEDDING_DIMENSIONS": "embedding_dimensions",
        "EMBEDDING_MAX_TEXTS": "embedding_max_texts",
        "LOCAL_EMBEDDING_ENDPOINT": "local_embedding_endpoint",
        "LOCAL_EMBEDDING_MODEL": "local_embedding_model",
        "LOCAL_EMBEDDING_SERVICE_HOST": "local_embedding_service_host",
        "EMBEDDING_QUERY_PREFIX": "embedding_query_prefix",
        "EMBEDDING_DOCUMENT_PREFIX": "embedding_document_prefix",
        "AZURE_OPENAI_ENDPOINT": "azure_openai_endpoint",
        "AZURE_OPENAI_DEPLOYMENT": "azure_openai_deployment",
        "AZURE_OPENAI_API_KEY": "azure_openai_api_key",
        "AZURE_OPENAI_API_VERSION": "azure_openai_api_version",
        "AZURE_OPENAI_AUTH": "azure_openai_auth",
        "INTENT_SNAPSHOT_PATH": "intent_snapshot_path",
        "ENTRA_TENANT_ID": "entra_tenant_id",
        "ENTRA_AUDIENCE": "entra_audience",
        "ENTRA_JWKS_URL": "entra_jwks_url",
        "ENTRA_REQUIRED_SCOPE": "entra_required_scope",
        "ENTRA_TENANT_MAP": "entra_tenant_map",
        "ENTRA_PRINCIPAL_MAP": "entra_principal_map",
    }
    bool_fields = {
        "fake_provider",
        "no_model",
        "auth_enabled",
        "tls_enabled",
        "audit_logging_enabled",
        "opensearch_verify_tls",
        "signup_require_email_verified",
        "query_log_enabled",
        "mcp_enabled",
    }
    int_fields = {
        "port", "max_request_events", "candidate_cap", "embedding_dimensions", "embedding_max_texts",
        "query_log_retention_days", "rebuild_workers", "search_concurrency", "rebuild_lease_seconds", "free_max_products",
        "free_max_searches_per_month", "database_pool_size", "config_max_stale_seconds",
        "write_queue_size", "suggestion_mining_seconds", "job_accounts_per_tick", "rewrite_seconds",
        "orphan_sweep_seconds", "orphan_min_age_seconds",
    }
    float_fields = {
        "request_timeout_seconds", "hybrid_vector_weight", "hybrid_vector_weight_cjk", "config_poll_seconds",
        "job_tick_seconds",
    }
    for suffix, field_name in names.items():
        raw = source.get(f"DISCOVERY_{suffix}")
        if raw is None:
            continue
        if field_name in {"entra_tenant_map", "entra_principal_map"}:
            values[field_name] = _parse_string_map(raw, name=f"DISCOVERY_{suffix}")
        elif field_name in bool_fields:
            values[field_name] = _parse_bool(raw, name=f"DISCOVERY_{suffix}")
        elif field_name in int_fields:
            values[field_name] = int(raw)
        elif field_name in float_fields:
            values[field_name] = float(raw)
        elif field_name == "environment":
            values[field_name] = Environment(raw.strip().lower())
        elif field_name in {"search_backend", "azure_openai_auth", "signup_mode", "role", "rewrite_provider"}:
            values[field_name] = raw.strip().lower()
        elif field_name == "local_embedding_service_host":
            values[field_name] = raw.strip().lower() or None
        else:
            values[field_name] = raw

    feature_values = {}
    for suffix, field_name in {
        "LEXICAL": "lexical",
        "VECTOR": "vector",
        "HYBRID": "hybrid",
        "LEARNED": "learned",
        "LLM": "llm",
    }.items():
        raw = source.get(f"DISCOVERY_FEATURE_{suffix}")
        if raw is not None:
            feature_values[field_name] = _parse_bool(raw, name=f"DISCOVERY_FEATURE_{suffix}")
    if feature_values:
        values["features"] = FeatureFlags(**feature_values)
    return DiscoverySettings(**values)


load_settings = settings_from_env
