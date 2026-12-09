import pytest
from pydantic import ValidationError

from app.config import DiscoverySettings, Environment, FeatureFlags, settings_from_env


def test_local_defaults_are_safe_and_model_paths_are_disabled() -> None:
    settings = DiscoverySettings()

    assert settings.environment is Environment.LOCAL
    assert settings.profile == "local"
    assert settings.fake_provider is True
    assert settings.no_model is True
    assert settings.features.lexical is True
    assert settings.features.vector is False
    assert settings.features.hybrid is False
    assert settings.features.learned is False
    assert settings.features.llm is False


def test_explicit_fake_mode_can_be_loaded_from_environment() -> None:
    settings = settings_from_env(
        {
            "DISCOVERY_ENVIRONMENT": "test",
            "DISCOVERY_PROFILE": "test",
            "DISCOVERY_FAKE_PROVIDER": "true",
            "DISCOVERY_NO_MODEL": "on",
            "DISCOVERY_FEATURE_VECTOR": "1",
        }
    )

    assert settings.environment is Environment.TEST
    assert settings.fake_provider is True
    assert settings.no_model is True
    assert settings.features.vector is True


def test_production_requires_operational_safeguards() -> None:
    with pytest.raises(ValidationError, match="production"):
        DiscoverySettings(environment=Environment.PRODUCTION, profile="prod")


_SAFE_PRODUCTION = {
    "environment": Environment.PRODUCTION,
    "profile": "prod",
    "fake_provider": False,
    "auth_enabled": True,
    "tls_enabled": True,
    "audit_logging_enabled": True,
    "entra_tenant_id": "tid-1",
    "entra_audience": "api-client-id",
    "entra_tenant_map": {"tid-1": "tenant-01"},
}


def test_production_accepts_real_providers_with_safeguards_on() -> None:
    settings = DiscoverySettings(**_SAFE_PRODUCTION)

    assert settings.auth_enabled and settings.tls_enabled and settings.audit_logging_enabled
    assert settings.fake_provider is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("fake_provider", True),
        ("auth_enabled", False),
        ("tls_enabled", False),
        ("audit_logging_enabled", False),
    ],
)
def test_production_rejects_any_missing_safeguard(field: str, value: bool) -> None:
    with pytest.raises(ValidationError, match=field):
        DiscoverySettings(**{**_SAFE_PRODUCTION, field: value})


def test_production_rejects_the_previously_accepted_unsafe_combination() -> None:
    with pytest.raises(ValidationError, match="production"):
        DiscoverySettings(
            environment=Environment.PRODUCTION,
            profile="prod",
            fake_provider=False,
            auth_enabled=False,
            tls_enabled=False,
            audit_logging_enabled=False,
        )


def test_bounds_and_feature_combinations_are_rejected() -> None:
    with pytest.raises(ValidationError):
        DiscoverySettings(port=0)
    with pytest.raises(ValidationError):
        DiscoverySettings(candidate_cap=1001)
    with pytest.raises(ValidationError):
        DiscoverySettings(request_timeout_seconds=0)
    with pytest.raises(ValidationError):
        FeatureFlags(lexical=False, vector=False, hybrid=True)
    with pytest.raises(ValidationError, match="no_model"):
        DiscoverySettings(features=FeatureFlags(learned=True))


def test_environment_parser_rejects_invalid_boolean() -> None:
    with pytest.raises(ValueError, match="DISCOVERY_NO_MODEL"):
        settings_from_env({"DISCOVERY_NO_MODEL": "sometimes"})


def test_redacted_serialization_contains_no_secret_fields() -> None:
    serialized = DiscoverySettings().redacted_dump()

    assert "secret" not in str(serialized).lower()
    assert "api_key" not in str(serialized).lower()
    assert serialized["fake_provider"] is True


def test_opensearch_backend_requires_a_url() -> None:
    with pytest.raises(ValueError, match="opensearch_url"):
        DiscoverySettings(search_backend="opensearch")


def test_staging_opensearch_requires_https_and_credentials() -> None:
    base = {"environment": Environment.STAGING, "profile": "pilot", "search_backend": "opensearch"}
    with pytest.raises(ValueError, match="https"):
        DiscoverySettings(**base, opensearch_url="http://search.test:9200", opensearch_username="u", opensearch_password="p")
    with pytest.raises(ValueError, match="credentials"):
        DiscoverySettings(**base, opensearch_url="https://search.test:9200")
    assert DiscoverySettings(
        **base, opensearch_url="https://search.test:9200", opensearch_username="u", opensearch_password="p"
    ).search_backend == "opensearch"


def test_local_opensearch_may_use_plain_http() -> None:
    assert DiscoverySettings(search_backend="opensearch", opensearch_url="http://localhost:9200").opensearch_url


def test_opensearch_password_is_loaded_from_env_but_never_dumped_or_repr() -> None:
    settings = settings_from_env(
        {
            "DISCOVERY_SEARCH_BACKEND": "opensearch",
            "DISCOVERY_OPENSEARCH_URL": "http://localhost:9200",
            "DISCOVERY_OPENSEARCH_USERNAME": "admin",
            "DISCOVERY_OPENSEARCH_PASSWORD": "s3cr3t-value",
            "DISCOVERY_FEATURE_VECTOR": "true",
        }
    )

    assert settings.opensearch_password == "s3cr3t-value"
    assert settings.features.vector is True
    assert "s3cr3t-value" not in str(settings.redacted_dump())
    assert "s3cr3t-value" not in repr(settings)
    assert settings.redacted_dump()["opensearch_password_set"] is True


def test_default_search_is_lexical_until_a_real_embedding_model_is_configured() -> None:
    settings = DiscoverySettings()

    assert (settings.features.lexical, settings.features.vector, settings.features.hybrid) == (True, False, False)
    assert settings.no_model is True
    assert settings.embedding_provider == "hashing"


def test_real_embedding_model_turns_hybrid_on_by_default() -> None:
    settings = DiscoverySettings(
        embedding_provider="local", no_model=False, search_backend="opensearch", opensearch_url="http://localhost:9200"
    )

    assert (settings.features.lexical, settings.features.vector, settings.features.hybrid) == (True, True, True)


def test_explicit_feature_flags_win_over_the_model_default() -> None:
    off = DiscoverySettings(
        embedding_provider="local", no_model=False, search_backend="opensearch", opensearch_url="http://localhost:9200",
        features=FeatureFlags(hybrid=False),
    )
    on = settings_from_env({"DISCOVERY_FEATURE_HYBRID": "true"})

    assert (off.features.vector, off.features.hybrid) == (True, False)
    assert (on.features.vector, on.features.hybrid) == (False, True)


def test_hybrid_vector_weight_defaults_to_three_and_reads_from_env() -> None:
    assert DiscoverySettings().hybrid_vector_weight == 3.0
    assert settings_from_env({"DISCOVERY_HYBRID_VECTOR_WEIGHT": "1"}).hybrid_vector_weight == 1.0


def test_cjk_hybrid_vector_weight_defaults_to_two_and_reads_from_env() -> None:
    assert DiscoverySettings().hybrid_vector_weight_cjk == 2.0
    assert settings_from_env({"DISCOVERY_HYBRID_VECTOR_WEIGHT_CJK": "1.5"}).hybrid_vector_weight_cjk == 1.5


def test_catalogue_api_is_off_by_default_and_reads_from_env() -> None:
    default = DiscoverySettings()
    assert (default.accounts_db_path, default.signup_enabled) == (None, False)
    on = settings_from_env({"DISCOVERY_ACCOUNTS_DB": "/tmp/a.db", "DISCOVERY_SIGNUP_ENABLED": "true"})
    assert (on.accounts_db_path, on.signup_enabled) == ("/tmp/a.db", True)


def test_query_log_settings_from_env() -> None:
    from app.config import settings_from_env

    settings = settings_from_env({"DISCOVERY_QUERY_LOG_ENABLED": "false", "DISCOVERY_QUERY_LOG_RETENTION_DAYS": "90"})
    assert settings.query_log_enabled is False and settings.query_log_retention_days == 90
    assert settings_from_env({}).query_log_enabled is True and settings_from_env({}).query_log_retention_days == 90
