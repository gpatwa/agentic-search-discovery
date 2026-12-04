"""Text embedders for the catalog: a deterministic local one by default, a model on this machine or Azure OpenAI when configured."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from app.embedding.hashing import HASH_EMBEDDING_VERSION, HashingEmbedder

if TYPE_CHECKING:
    from app.config import DiscoverySettings

__all__ = ["HASH_EMBEDDING_VERSION", "HashingEmbedder", "create_embedder"]

_LOG = logging.getLogger(__name__)


def create_embedder(settings: DiscoverySettings):  # type: ignore[no-untyped-def]
    """Return the configured embedder. Hashing is the default and makes no network call."""
    if settings.embedding_provider == "azure_openai":
        from app.embedding.azure_openai import AzureOpenAIEmbedder, token_provider_for

        key_auth = settings.azure_openai_auth == "key"
        return AzureOpenAIEmbedder(
            settings.azure_openai_endpoint or "",
            settings.azure_openai_deployment or "",
            settings.azure_openai_api_key if key_auth else None,
            token_provider=None if key_auth else token_provider_for(settings.azure_openai_auth),
            dimensions=settings.embedding_dimensions,
            api_version=settings.azure_openai_api_version,
            max_texts=settings.embedding_max_texts,
            timeout=settings.request_timeout_seconds,
        )
    if settings.embedding_provider == "local":
        from app.embedding.azure_openai import EmbeddingError
        from app.embedding.local_model import LocalModelEmbedder

        embedder = LocalModelEmbedder(
            settings.local_embedding_endpoint,
            settings.local_embedding_model,
            dimensions=settings.embedding_dimensions,
            query_prefix=settings.embedding_query_prefix,
            document_prefix=settings.embedding_document_prefix,
            max_texts=settings.embedding_max_texts,
            timeout=max(settings.request_timeout_seconds, 30.0),
        )
        wants_vectors = settings.features.vector or settings.features.hybrid
        if wants_vectors and settings.search_backend == "memory":
            # The in-memory demo has no index to protect, so fall back to the model-free embedder when the local
            # model server is not running. With OpenSearch the index needs this model's vectors: fail, do not mix.
            try:
                embedder.embed("probe")
            except EmbeddingError as exc:
                _LOG.warning("local embedding model unavailable (%s); using the hashing embedder", exc)
                return HashingEmbedder(settings.embedding_dimensions)
        return embedder
    return HashingEmbedder(settings.embedding_dimensions)
