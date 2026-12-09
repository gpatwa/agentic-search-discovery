"""Index and search the ESCI-style product subset built by ``app.ingest`` (docs/DISCOVERY_ESCI_SCOPE.md, E3).

Products are a separate record type from experiences, so they get their own index and never touch the
experience catalog's mapping, aliases or retrieval. The index is derived: it can always be rebuilt from a
verified subset directory, and ``reconcile`` compares its document count to the subset manifest. Retrieval is
lexical unless the index was created with an ``EmbeddingSpec``: then each product also stores a model vector and
``hybrid_search_page`` fuses keyword and vector results by weighted reciprocal rank fusion.

Run: ``python -m app.opensearch.products load --subset DIR [--index NAME]`` with DISCOVERY_OPENSEARCH_URL set.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Sequence

from app.config import settings_from_env
from app.ingest import IngestError, ProductRecord, verify_subset
from app.opensearch.client import OpenSearchClient, OpenSearchError

PRODUCT_INDEX_PREFIX = "discovery-products"
PRODUCT_MAPPING_VERSION = "v2"  # v2: cjk_bigram analyzer for Japanese and Chinese text
DEFAULT_PRODUCT_INDEX = f"{PRODUCT_INDEX_PREFIX}-{PRODUCT_MAPPING_VERSION}"
BATCH_SIZE = 500
SEARCH_FIELDS = ("title^3", "brand^2", "color", "bullets", "description")


@dataclass(frozen=True)
class EmbeddingSpec:
    """The model whose vectors an index holds. Vectors from different models are not comparable."""

    model_version: str
    dimensions: int


def product_mapping(embedding: EmbeddingSpec | None = None) -> dict[str, object]:
    """Strict mapping: an unexpected field is rejected rather than silently indexed."""
    text = {"type": "text", "analyzer": "product_text"}
    index_settings: dict[str, object] = {"number_of_shards": 1, "number_of_replicas": 0}
    meta: dict[str, object] = {"mapping_version": PRODUCT_MAPPING_VERSION}
    properties: dict[str, object] = {
        "product_id": {"type": "keyword"},
        "locale": {"type": "keyword"},
        "title": text,
        "description": text,
        "bullets": text,
        "brand": {"type": "text", "analyzer": "product_text", "fields": {"raw": {"type": "keyword", "ignore_above": 255}}},
        "color": text,
    }
    if embedding is not None:
        index_settings["knn"] = True
        meta["embedding_model_version"] = embedding.model_version
        properties["embedding"] = {
            "type": "knn_vector",
            "dimension": embedding.dimensions,
            "method": {
                "name": "hnsw",
                "space_type": "cosinesimil",
                "engine": "lucene",
                "parameters": {"ef_construction": 128, "m": 16},
            },
        }
    return {
        "settings": {
            "index": index_settings,
            "analysis": {
                "analyzer": {
                    "product_text": {
                        "type": "custom",
                        "tokenizer": "standard",
                        "filter": ["cjk_width", "lowercase", "cjk_bigram"],
                    }
                }
            },
        },
        "mappings": {"dynamic": "strict", "_meta": meta, "properties": properties},
    }


@dataclass(frozen=True)
class LoadEvidence:
    received: int
    accepted: int
    failed: tuple[str, ...]


@dataclass(frozen=True)
class Reconciliation:
    expected: int
    indexed: int

    @property
    def in_sync(self) -> bool:
        return self.expected == self.indexed


def ensure_product_index(
    client: OpenSearchClient, name: str = DEFAULT_PRODUCT_INDEX, embedding: EmbeddingSpec | None = None
) -> str:
    """Create the index if it is missing. An existing index keeps its mapping, with or without vectors."""
    if not client.index_exists(name):
        client.create_index(name, product_mapping(embedding))
    return name


def index_embedding(client: OpenSearchClient, name: str) -> EmbeddingSpec | None:
    """The model an existing index holds vectors for, or None for a lexical-only index."""
    mappings = next(iter(client.get_mapping(name).values()), {}).get("mappings", {})
    model = mappings.get("_meta", {}).get("embedding_model_version")
    dimension = mappings.get("properties", {}).get("embedding", {}).get("dimension")
    if not isinstance(model, str) or not isinstance(dimension, int):
        return None
    return EmbeddingSpec(model_version=model, dimensions=dimension)


def product_document_text(record: ProductRecord) -> str:
    """The text a product is embedded from: the title counted twice, as in the fusion benchmarks."""
    return " ".join(
        part for part in (record.title, record.title, record.brand, record.color, record.bullets, record.description)
        if part
    )


DocumentEmbedder = Callable[[list[str]], Sequence["tuple[float, ...] | None"]]


def load_products(
    client: OpenSearchClient,
    records: Iterable[ProductRecord],
    index: str = DEFAULT_PRODUCT_INDEX,
    *,
    embed: DocumentEmbedder | None = None,
) -> LoadEvidence:
    """Upsert products by ``product_id`` in batches; re-running with the same records changes nothing.

    With ``embed`` each product also gets a vector, so the index must have been created with an ``EmbeddingSpec``
    for the same model. An embedding failure raises before that batch is written.
    """
    ensure_product_index(client, index)
    received = accepted = 0
    failed: list[str] = []
    batch: list[ProductRecord] = []

    def flush() -> None:
        nonlocal accepted
        if not batch:
            return
        documents: list[tuple[str, dict[str, object]]] = [(r.product_id, r.model_dump(mode="json")) for r in batch]
        if embed is not None:
            vectors = embed([product_document_text(r) for r in batch])
            for (_, document), vector in zip(documents, vectors, strict=True):
                if vector is not None:
                    document["embedding"] = list(vector)
        for (document_id, _), status in zip(documents, client.bulk(index, documents)):
            if status in (200, 201):
                accepted += 1
            else:
                failed.append(document_id)
        batch.clear()

    for record in records:
        received += 1
        batch.append(record)
        if len(batch) >= BATCH_SIZE:
            flush()
    flush()
    client.refresh(index)
    return LoadEvidence(received=received, accepted=accepted, failed=tuple(failed))


def reconcile(client: OpenSearchClient, expected: int, index: str = DEFAULT_PRODUCT_INDEX) -> Reconciliation:
    return Reconciliation(expected=expected, indexed=client.count(index))


class ProductRetriever:
    """A callable ``(query, k) -> product ids`` so it plugs into ``evaluation.product_search.evaluate``."""

    def __init__(self, client: OpenSearchClient, index: str = DEFAULT_PRODUCT_INDEX) -> None:
        self._client = client
        self._index = index

    def __call__(self, query: str, k: int) -> list[str]:
        text = query.strip()
        if not text or k < 1:
            return []
        body = {
            "size": k,
            "_source": False,
            "query": {"multi_match": {"query": text, "fields": list(SEARCH_FIELDS), "type": "best_fields"}},
            "sort": ["_score", {"product_id": "asc"}],
        }
        hits = self._client.search(self._index, body).get("hits", {}).get("hits", [])
        return [str(hit["_id"]) for hit in hits]


@dataclass(frozen=True)
class ProductHit:
    product_id: str
    title: str
    brand: str
    color: str
    snippet: str
    score: float


@dataclass(frozen=True)
class ProductPage:
    total: int
    hits: tuple[ProductHit, ...]
    match: str = "all"  # "all": every word matched; "any": nothing matched them all, so any single word counts
    retrieval: str = "lexical"  # "hybrid": keyword and vector results fused


MAX_WINDOW = 1000  # deepest result position a caller can page to; keeps from+size far below OpenSearch's limit
SNIPPET_CHARS = 240
HYBRID_DEPTH = 100  # results each side contributes to fusion, as in scripts/fusion_weight_benchmark.py
RRF_K = 60
# Lucene reports cosine similarity as (1 + cosine) / 2; below this (cosine 0.25) a vector match is treated as noise,
# the same cut-off experience search uses (app/routes/search.py).
MIN_VECTOR_SCORE = 0.625
_DISPLAY_FIELDS = ["title", "brand", "color", "bullets", "description"]


def _snippet(source: dict[str, object]) -> str:
    text = str(source.get("bullets") or source.get("description") or "").strip()
    return text if len(text) <= SNIPPET_CHARS else text[: SNIPPET_CHARS - 1].rstrip() + "…"


def _hit(hit: dict[str, Any], score: float) -> ProductHit:
    source = hit.get("_source", {})
    return ProductHit(
        product_id=str(hit["_id"]),
        title=str(source.get("title", "")),
        brand=str(source.get("brand", "")),
        color=str(source.get("color", "")),
        snippet=_snippet(source),
        score=score,
    )


def _locale_filter(query: dict[str, object], locale: str | None) -> dict[str, object]:
    return {"bool": {"must": [query], "filter": [{"term": {"locale": locale}}]}} if locale else query


def _lexical(
    client: OpenSearchClient, text: str, *, offset: int, size: int, locale: str | None, index: str
) -> tuple[int, list[dict[str, Any]], str]:
    """Every word must match; widen to any word only when no product has them all. Returns total, hits, match.

    ``total`` counts all pages, so an out-of-range page of a strict result still counts as a strict match and does
    not widen.
    """

    def run(operator: str) -> tuple[int, list[dict[str, Any]]]:
        match = {
            "multi_match": {"query": text, "fields": list(SEARCH_FIELDS), "type": "best_fields", "operator": operator}
        }
        body: dict[str, object] = {
            "from": offset,
            "size": size,
            "track_total_hits": True,
            "_source": _DISPLAY_FIELDS,
            "query": _locale_filter(match, locale),
            "sort": ["_score", {"product_id": "asc"}],
        }
        result = client.search(index, body).get("hits", {})
        total = result.get("total", 0)
        return int(total.get("value", 0) if isinstance(total, dict) else total), list(result.get("hits", []))

    total, hits = run("and")
    if total > 0 or len(text.split()) < 2:
        return total, hits, "all"
    total, hits = run("or")
    return total, hits, "any"


def search_page(
    client: OpenSearchClient,
    query: str,
    *,
    page: int = 1,
    page_size: int = 10,
    locale: str | None = None,
    index: str = DEFAULT_PRODUCT_INDEX,
) -> ProductPage:
    """One page of ranked products with display fields. Raises ``OpenSearchError`` if the cluster fails."""
    text = query.strip()
    offset = (page - 1) * page_size
    if not text or page < 1 or page_size < 1 or offset + page_size > MAX_WINDOW:
        return ProductPage(total=0, hits=())
    total, hits, match = _lexical(client, text, offset=offset, size=page_size, locale=locale, index=index)
    return ProductPage(
        total=total, hits=tuple(_hit(hit, float(hit.get("_score") or 0.0)) for hit in hits), match=match
    )


def hybrid_search_page(
    client: OpenSearchClient,
    query: str,
    vector: Sequence[float],
    *,
    vector_weight: float,
    page: int = 1,
    page_size: int = 10,
    locale: str | None = None,
    index: str = DEFAULT_PRODUCT_INDEX,
) -> ProductPage:
    """Keyword and vector results fused by weighted reciprocal rank fusion, then paged.

    Each side contributes its top ``HYBRID_DEPTH``, so ``total`` counts the fused list (at most twice that) and pages
    past it are empty. A product found only by the vector side still ranks: that is how a query finds products that
    share its meaning but not its words. The score is the fused score, not a BM25 score.
    """
    text = query.strip()
    offset = (page - 1) * page_size
    if not text or page < 1 or page_size < 1 or offset + page_size > MAX_WINDOW:
        return ProductPage(total=0, hits=(), retrieval="hybrid")
    _, lexical, match = _lexical(client, text, offset=0, size=HYBRID_DEPTH, locale=locale, index=index)
    knn: dict[str, object] = {"vector": list(vector), "k": HYBRID_DEPTH}
    if locale:
        # Filtering inside the ANN request keeps the neighbours in the locale rather than trimming them afterwards.
        knn["filter"] = {"term": {"locale": locale}}
    body = {"size": HYBRID_DEPTH, "_source": _DISPLAY_FIELDS, "query": {"knn": {"embedding": knn}}}
    dense = [
        hit for hit in client.search(index, body).get("hits", {}).get("hits", [])
        if float(hit.get("_score") or 0.0) >= MIN_VECTOR_SCORE
    ]
    scores: dict[str, float] = {}
    sources: dict[str, dict[str, Any]] = {}
    for weight, hits in ((1.0, lexical), (vector_weight, dense)):
        for rank, hit in enumerate(hits, start=1):
            product_id = str(hit["_id"])
            scores[product_id] = scores.get(product_id, 0.0) + weight / (RRF_K + rank)
            sources.setdefault(product_id, hit)
    fused = sorted(scores, key=lambda product_id: (-scores[product_id], product_id))
    return ProductPage(
        total=len(fused),
        hits=tuple(_hit(sources[pid], round(scores[pid], 8)) for pid in fused[offset : offset + page_size]),
        match=match,
        retrieval="hybrid",
    )


def read_subset_records(subset_dir: Path) -> tuple[list[ProductRecord], int]:
    """Verify the subset against its manifest, then return its records and the expected count."""
    records, expected = stream_subset_records(subset_dir)
    return list(records), expected


def stream_subset_records(subset_dir: Path) -> tuple[Iterator[ProductRecord], int]:
    """Verify the subset, then return a one-pass iterator over its records (bounded memory) and the expected count."""
    manifest = verify_subset(subset_dir)

    def records() -> Iterator[ProductRecord]:
        with (subset_dir / "products.jsonl").open("r", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    yield ProductRecord.model_validate_json(line)

    return records(), manifest.selected


def client_from_env() -> OpenSearchClient | None:
    settings = settings_from_env()
    if not settings.opensearch_url:
        return None
    return OpenSearchClient(
        settings.opensearch_url,
        username=settings.opensearch_username,
        password=settings.opensearch_password,
        verify_tls=settings.opensearch_verify_tls,
        timeout=max(settings.request_timeout_seconds, 30.0),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.opensearch.products")
    sub = parser.add_subparsers(dest="command", required=True)
    load = sub.add_parser("load", help="verify a subset and index it")
    load.add_argument("--subset", type=Path, required=True)
    load.add_argument("--index", default=DEFAULT_PRODUCT_INDEX)
    args = parser.parse_args(argv)
    client = client_from_env()
    if client is None:
        print("DISCOVERY_OPENSEARCH_URL is not set", file=sys.stderr)
        return 2
    try:
        records, expected = stream_subset_records(args.subset)
        evidence = load_products(client, records, args.index)
        result = reconcile(client, expected, args.index)
    except (IngestError, OpenSearchError) as exc:
        print(f"product load failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"index={args.index} received={evidence.received} accepted={evidence.accepted} "
        f"failed={len(evidence.failed)} indexed={result.indexed} expected={result.expected}"
    )
    return 0 if not evidence.failed and result.in_sync else 1


if __name__ == "__main__":
    raise SystemExit(main())
