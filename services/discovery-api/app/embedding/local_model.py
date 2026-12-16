"""Embeddings from a model served on this machine through an OpenAI-compatible ``/v1/embeddings`` endpoint.

Works with Ollama, vLLM, llama.cpp and Text Embeddings Inference. The endpoint must be loopback and plain HTTP: no
key is sent and no text leaves the machine, so there is no cost. The one exception is a Compose service name the
settings allow explicitly in the local environment (``local_embedding_service_host``): the self-run stack's embedder
container, on the same machine. The model is named in settings and the vector size
is checked on every response, so a model with a different size fails loudly instead of corrupting an index.
Queries and documents can use different prefixes, as some models (the Arctic Embed family, E5) require.
Construction makes no network call. Error messages carry the HTTP status only, never text or response bodies.
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from urllib.parse import urlsplit

import httpx

from app.embedding.azure_openai import EmbeddingBudgetExceeded, EmbeddingError

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
BATCH_SIZE = 16
RETRYABLE = {429, 500, 502, 503, 504}
DEFAULT_ENDPOINT = "http://localhost:11434"
DEFAULT_MODEL = "Snowflake/snowflake-arctic-embed-m-v2.0"
DEFAULT_QUERY_PREFIX = "query: "


def is_loopback_http(endpoint: str, service_hosts: frozenset[str] = frozenset()) -> bool:
    """Plain http, no credentials, on loopback or on one of ``service_hosts`` (explicitly allowed Compose services)."""
    parts = urlsplit(endpoint)
    host = parts.hostname or ""
    return parts.scheme == "http" and (host in LOOPBACK_HOSTS or host in service_hosts) and not parts.username


class LocalModelEmbedder:
    is_billable = False

    def __init__(
        self,
        endpoint: str = DEFAULT_ENDPOINT,
        model: str = DEFAULT_MODEL,
        *,
        dimensions: int,
        query_prefix: str = DEFAULT_QUERY_PREFIX,
        document_prefix: str = "",
        timeout: float = 60.0,
        max_retries: int = 2,
        max_texts: int | None = None,
        cache_size: int = 256,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        service_hosts: frozenset[str] = frozenset(),
    ) -> None:
        if not is_loopback_http(endpoint, service_hosts):
            raise ValueError("the local embedding endpoint must be http on localhost, 127.0.0.1 or ::1")
        if not model.strip():
            raise ValueError("model is required")
        if not 8 <= dimensions <= 4096:
            raise ValueError("dimensions must be between 8 and 4096")
        self.dimensions = dimensions
        label = model.rsplit("/", 1)[-1].lower()
        self.model_version = f"local-{label}-d{dimensions}"
        self._model = model
        self._url = f"{endpoint.rstrip('/')}/v1/embeddings"
        self._query_prefix = query_prefix
        self._document_prefix = document_prefix
        self._max_retries = max_retries
        self._max_texts = max_texts
        self._sent = 0
        self._cache: OrderedDict[str, tuple[float, ...]] = OrderedDict()
        self._cache_size = cache_size
        self._sleep = sleep
        self._http = httpx.Client(timeout=timeout, transport=transport)

    def __repr__(self) -> str:
        return f"LocalModelEmbedder(model_version={self.model_version!r})"

    @property
    def texts_sent(self) -> int:
        return self._sent

    def close(self) -> None:
        self._http.close()

    def embed(self, text: str) -> tuple[float, ...]:
        """A search query."""
        if not text.strip():
            raise ValueError("text has no embeddable tokens")
        return self._embed_many([self._query_prefix + text])[0]

    def embed_document(self, title: str, description: str, tags: tuple[str, ...]) -> tuple[float, ...]:
        return self._embed_many([self._document_prefix + " ".join((title, title, description, *tags))])[0]

    def prefetch(self, texts: Sequence[str]) -> None:
        """Embed many query texts in batches so later single calls are served from the cache."""
        self._embed_many([self._query_prefix + t for t in texts if t.strip()])

    def embed_documents(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        """Embed catalogue documents in batches, bypassing the query cache so a large load cannot thrash it."""
        out: list[tuple[float, ...]] = []
        for start in range(0, len(texts), BATCH_SIZE):
            out.extend(self._request([self._document_prefix + t for t in texts[start : start + BATCH_SIZE]]))
        return out

    def _embed_many(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        missing = list(dict.fromkeys(t for t in texts if t not in self._cache))
        for start in range(0, len(missing), BATCH_SIZE):
            batch = missing[start : start + BATCH_SIZE]
            for text, vector in zip(batch, self._request(batch)):
                self._cache[text] = vector
                if len(self._cache) > self._cache_size:
                    self._cache.popitem(last=False)
        out = []
        for text in texts:
            if text not in self._cache:  # evicted by a very large call: fetch again, still bounded by max_texts
                self._cache[text] = self._request([text])[0]
            self._cache.move_to_end(text)
            out.append(self._cache[text])
        return out

    def _request(self, batch: list[str]) -> list[tuple[float, ...]]:
        if self._max_texts is not None and self._sent + len(batch) > self._max_texts:
            raise EmbeddingBudgetExceeded(f"embedding cap of {self._max_texts} texts reached")
        self._sent += len(batch)
        status: int | str | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = self._http.post(self._url, json={"model": self._model, "input": batch})
            except httpx.TransportError as exc:
                status = type(exc).__name__
            else:
                status = response.status_code
                if status == 200:
                    return self._parse(response, len(batch))
                if status not in RETRYABLE:
                    raise EmbeddingError(f"embedding request rejected (HTTP {status})")
            if attempt < self._max_retries:
                self._sleep(min(0.5 * 2**attempt, 8.0))
        raise EmbeddingError(
            f"local embedding service unavailable after {self._max_retries + 1} attempts ({status}); "
            "is the model server running and the model pulled?"
        )

    def _parse(self, response: httpx.Response, expected: int) -> list[tuple[float, ...]]:
        try:
            items = sorted(response.json()["data"], key=lambda item: item["index"])
        except (ValueError, KeyError, TypeError) as exc:
            raise EmbeddingError("embedding response was not in the expected shape") from exc
        if len(items) != expected:
            raise EmbeddingError("embedding response did not match the request")
        vectors = []
        for item in items:
            vector = item.get("embedding")
            if not isinstance(vector, list) or len(vector) != self.dimensions:
                raise EmbeddingError(
                    f"embedding had an unexpected size; set DISCOVERY_EMBEDDING_DIMENSIONS to the model's size "
                    f"(expected {self.dimensions})"
                )
            if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vector):
                raise EmbeddingError("embedding contained a non-finite value")
            norm = math.sqrt(sum(v * v for v in vector))
            if norm == 0.0:
                raise EmbeddingError("embedding was all zeros")
            vectors.append(tuple(float(v) / norm for v in vector))
        return vectors
