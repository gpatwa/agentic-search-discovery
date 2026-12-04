"""Local-model embedder (OpenAI-compatible loopback endpoint), its settings and the factory. No network."""

from __future__ import annotations

import json

import httpx
import pytest

from app.config import DiscoverySettings, FeatureFlags, settings_from_env
from app.embedding import HashingEmbedder, create_embedder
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


def test_default_is_the_local_model_and_default_search_calls_no_model() -> None:
    settings = DiscoverySettings()
    assert settings.embedding_provider == "local" and settings.embedding_dimensions == 768
    assert settings.features.vector is False and settings.features.hybrid is False and settings.no_model is True
    assert isinstance(create_embedder(settings), LocalModelEmbedder)  # built, never called with lexical-only search


def test_vector_search_with_the_local_provider_needs_a_model_call_to_be_allowed() -> None:
    with pytest.raises(ValueError, match="no_model=False"):
        DiscoverySettings(features=FeatureFlags(vector=True))
    DiscoverySettings(features=FeatureFlags(vector=True), no_model=False)
    DiscoverySettings(features=FeatureFlags(vector=True), embedding_provider="hashing")


def test_endpoint_must_be_loopback() -> None:
    with pytest.raises(ValueError, match="localhost"):
        DiscoverySettings(local_embedding_endpoint="http://example.com")


def test_memory_demo_falls_back_to_hashing_when_the_model_server_is_down() -> None:
    settings = DiscoverySettings(
        features=FeatureFlags(vector=True), no_model=False, local_embedding_endpoint="http://127.0.0.1:1"
    )
    assert isinstance(create_embedder(settings), HashingEmbedder)


def test_opensearch_does_not_fall_back_so_the_index_never_mixes_models() -> None:
    settings = DiscoverySettings(
        features=FeatureFlags(vector=True),
        no_model=False,
        search_backend="opensearch",
        opensearch_url="http://localhost:9200",
        local_embedding_endpoint="http://127.0.0.1:1",
    )
    assert isinstance(create_embedder(settings), LocalModelEmbedder)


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
