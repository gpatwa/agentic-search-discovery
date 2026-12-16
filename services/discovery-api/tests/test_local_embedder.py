"""Local-model embedder (OpenAI-compatible loopback endpoint), its settings and the factory. No network."""

from __future__ import annotations

import json

import httpx
import pytest

from app.config import DiscoverySettings, settings_from_env
from app.embedding import create_embedder
from app.embedding.azure_openai import EmbeddingBudgetExceeded, EmbeddingError
from app.embedding.local_model import LocalModelEmbedder

DIMS = 8
MODEL = "Snowflake/snowflake-arctic-embed-m-v2.0"


class Fake:
    def __init__(self, statuses: list[int] | None = None, size: int = DIMS) -> None:
        self.requests: list[httpx.Request] = []
        self.statuses = list(statuses or [])
        self.size = size

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status = self.statuses.pop(0) if self.statuses else 200
        if status != 200:
            return httpx.Response(status, json={"error": "echo of the input"})
        inputs = json.loads(request.content)["input"]
        data = [{"index": i, "embedding": [float(len(t) + k) for k in range(self.size)]} for i, t in enumerate(inputs)]
        return httpx.Response(200, json={"data": data})


def _embedder(fake: Fake, **kwargs) -> LocalModelEmbedder:  # type: ignore[no-untyped-def]
    return LocalModelEmbedder(
        "http://localhost:11434", MODEL, dimensions=DIMS, transport=httpx.MockTransport(fake), sleep=lambda _s: None, **kwargs
    )


def test_request_shape_has_no_credentials_and_vectors_are_unit_length() -> None:
    fake = Fake()
    embedder = _embedder(fake)
    vector = embedder.embed("racing")
    body = json.loads(fake.requests[0].content)
    assert str(fake.requests[0].url) == "http://localhost:11434/v1/embeddings"
    assert body["model"] == MODEL
    assert "authorization" not in {k.lower() for k in fake.requests[0].headers}
    assert abs(sum(v * v for v in vector) - 1.0) < 1e-9
    assert embedder.model_version == "local-snowflake-arctic-embed-m-v2.0-d8"
    assert embedder.is_billable is False


def test_queries_get_the_query_prefix_and_documents_do_not() -> None:
    fake = Fake()
    embedder = _embedder(fake)
    embedder.embed("racing")
    embedder.embed_document("Vale", "a track", ("fast",))
    assert json.loads(fake.requests[0].content)["input"] == ["query: racing"]
    assert json.loads(fake.requests[1].content)["input"] == ["Vale Vale a track fast"]


def test_cache_prevents_a_second_call() -> None:
    fake = Fake()
    embedder = _embedder(fake)
    embedder.embed("racing")
    embedder.embed("racing")
    assert len(fake.requests) == 1


def test_wrong_vector_size_fails_loudly_and_names_the_setting() -> None:
    embedder = _embedder(Fake(size=DIMS + 1))
    with pytest.raises(EmbeddingError, match="DISCOVERY_EMBEDDING_DIMENSIONS"):
        embedder.embed("racing")


def test_retries_throttling_but_not_client_errors_and_never_echoes_input() -> None:
    assert len(_embedder(Fake([429, 503])).embed("x")) == DIMS
    fake = Fake([400])
    with pytest.raises(EmbeddingError) as info:
        _embedder(fake).embed("secret words")
    assert "secret words" not in str(info.value) and "echo" not in str(info.value)
    assert len(fake.requests) == 1


def test_unavailable_server_gives_a_useful_error_after_bounded_attempts() -> None:
    fake = Fake([503, 503, 503, 503])
    with pytest.raises(EmbeddingError, match="model server running"):
        _embedder(fake, max_retries=2).embed("x")
    assert len(fake.requests) == 3


def test_budget_cap_stops_further_calls() -> None:
    embedder = _embedder(Fake(), max_texts=1)
    embedder.embed("a")
    with pytest.raises(EmbeddingBudgetExceeded):
        embedder.embed("b")


@pytest.mark.parametrize(
    "endpoint",
    ["https://localhost:11434", "http://example.com", "http://192.168.1.5:11434", "http://user:pw@localhost:11434"],
)
def test_only_plain_http_loopback_endpoints_are_accepted(endpoint: str) -> None:
    with pytest.raises(ValueError):
        LocalModelEmbedder(endpoint, MODEL, dimensions=DIMS)


def test_provider_needs_a_model_an_index_and_a_loopback_endpoint() -> None:
    base = {"embedding_provider": "local", "search_backend": "opensearch", "opensearch_url": "http://localhost:9200"}
    with pytest.raises(ValueError, match="no_model=False"):
        DiscoverySettings(**base)
    with pytest.raises(ValueError, match="opensearch"):
        DiscoverySettings(embedding_provider="local", no_model=False)
    with pytest.raises(ValueError, match="localhost"):
        DiscoverySettings(**base, no_model=False, local_embedding_endpoint="http://example.com")
    ok = DiscoverySettings(**base, no_model=False, embedding_dimensions=768)
    assert isinstance(create_embedder(ok), LocalModelEmbedder)


def test_default_stays_the_model_free_hashing_embedder() -> None:
    assert DiscoverySettings().embedding_provider == "hashing"


def test_environment_variables_configure_the_provider() -> None:
    settings = settings_from_env(
        {
            "DISCOVERY_NO_MODEL": "false",
            "DISCOVERY_SEARCH_BACKEND": "opensearch",
            "DISCOVERY_OPENSEARCH_URL": "http://localhost:9200",
            "DISCOVERY_EMBEDDING_PROVIDER": "local",
            "DISCOVERY_EMBEDDING_DIMENSIONS": "768",
            "DISCOVERY_LOCAL_EMBEDDING_MODEL": "other-model",
            "DISCOVERY_EMBEDDING_QUERY_PREFIX": "",
        }
    )
    embedder = create_embedder(settings)
    assert embedder.model_version == "local-other-model-d768"
    assert settings.embedding_query_prefix == ""


def test_embed_documents_batches_with_the_document_prefix_and_skips_the_query_cache() -> None:
    fake = Fake()
    embedder = _embedder(fake, document_prefix="doc: ", cache_size=4)
    vectors = embedder.embed_documents([f"product {i}" for i in range(40)])
    assert len(vectors) == 40
    assert [len(json.loads(r.content)["input"]) for r in fake.requests] == [16, 16, 8]
    assert all(t.startswith("doc: ") for r in fake.requests for t in json.loads(r.content)["input"])


SERVICE_BASE = {
    "embedding_provider": "local",
    "search_backend": "opensearch",
    "opensearch_url": "http://opensearch:9200",
    "no_model": False,
    "embedding_dimensions": 768,
}


def test_a_named_compose_service_is_allowed_only_when_configured() -> None:
    with pytest.raises(ValueError, match="localhost"):
        DiscoverySettings(**SERVICE_BASE, local_embedding_endpoint="http://embedder:11435")
    settings = DiscoverySettings(
        **SERVICE_BASE, local_embedding_endpoint="http://embedder:11435", local_embedding_service_host="embedder"
    )
    assert isinstance(create_embedder(settings), LocalModelEmbedder)
    # Allowing the service does not allow any other host.
    with pytest.raises(ValueError, match="localhost"):
        DiscoverySettings(
            **SERVICE_BASE, local_embedding_endpoint="http://example.com", local_embedding_service_host="embedder"
        )
    with pytest.raises(ValueError, match="localhost"):
        DiscoverySettings(
            **SERVICE_BASE, local_embedding_endpoint="https://embedder:11435", local_embedding_service_host="embedder"
        )


@pytest.mark.parametrize("host", ["example.com", "10.0.0.5", "Embedder", "-embedder", "embedder:11435", ""])
def test_the_service_host_must_be_a_single_lowercase_label(host: str) -> None:
    with pytest.raises(ValueError):
        DiscoverySettings(local_embedding_service_host=host)


@pytest.mark.parametrize("environment", ["test", "staging", "production"])
def test_the_service_host_is_refused_outside_the_local_environment(environment: str) -> None:
    with pytest.raises(ValueError, match="local environment"):
        settings_from_env(
            {
                "DISCOVERY_ENVIRONMENT": environment,
                "DISCOVERY_PROFILE": "test" if environment == "test" else "cloud",
                "DISCOVERY_LOCAL_EMBEDDING_SERVICE_HOST": "embedder",
            }
        )


def test_the_embedder_itself_refuses_a_service_it_was_not_given() -> None:
    with pytest.raises(ValueError):
        LocalModelEmbedder("http://embedder:11435", MODEL, dimensions=DIMS)
    LocalModelEmbedder("http://embedder:11435", MODEL, dimensions=DIMS, service_hosts=frozenset({"embedder"}))


def test_a_blank_service_host_in_the_environment_means_none() -> None:
    settings = settings_from_env({"DISCOVERY_LOCAL_EMBEDDING_SERVICE_HOST": "  "})
    assert settings.local_embedding_service_host is None
    assert settings.local_embedding_service_hosts == frozenset()


def test_the_self_run_environment_validates() -> None:
    settings = settings_from_env(
        {
            "DISCOVERY_SEARCH_BACKEND": "opensearch",
            "DISCOVERY_OPENSEARCH_URL": "http://opensearch:9200",
            "DISCOVERY_NO_MODEL": "false",
            "DISCOVERY_EMBEDDING_PROVIDER": "local",
            "DISCOVERY_EMBEDDING_DIMENSIONS": "768",
            "DISCOVERY_LOCAL_EMBEDDING_ENDPOINT": "http://embedder:11435",
            "DISCOVERY_LOCAL_EMBEDDING_SERVICE_HOST": "embedder",
        }
    )
    assert settings.features.hybrid and settings.features.vector
