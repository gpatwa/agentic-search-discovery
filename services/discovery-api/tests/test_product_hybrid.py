"""Hybrid product search: index mapping with vectors, weighted reciprocal rank fusion and its fallbacks. No cluster."""

from __future__ import annotations

from app.embedding.azure_openai import EmbeddingError
from app.engine.opensearch import OpenSearchEngine
from app.ingest import ProductRecord
from app.opensearch.products import (
    RRF_K,
    EmbeddingSpec,
    hybrid_search_page,
    index_embedding,
    product_document_text,
    product_mapping,
)
from app.routes.products import ProductSearchRequest, ProductSearchService


class StubClient:
    """Answers keyword queries with ``lexical`` and kNN queries with ``dense`` (id, score) lists."""

    def __init__(self, lexical: list[str], dense: list[tuple[str, float]], mapping: dict | None = None) -> None:
        self.lexical, self.dense, self.mapping = lexical, dense, mapping or {}
        self.bodies: list[dict] = []

    def search(self, index: str, body: dict) -> dict:
        self.bodies.append(body)
        if "knn" in body["query"]:
            hits = [{"_id": pid, "_score": score, "_source": {"title": pid}} for pid, score in self.dense]
            return {"hits": {"hits": hits}}
        wanted = body["query"].get("ids", {}).get("values", self.lexical)  # the page's products, read by ID
        hits = [{"_id": pid, "_score": 1.0, "_source": {"title": pid}} for pid in wanted]
        return {"hits": {"total": {"value": len(hits)}, "hits": hits}}

    def get_mapping(self, index: str) -> dict:
        return {index: {"mappings": self.mapping}}


def _ids(page) -> list[str]:  # type: ignore[no-untyped-def]
    return [hit.product_id for hit in page.hits]


def test_mapping_has_a_vector_field_only_with_a_spec() -> None:
    plain = product_mapping()
    assert "embedding" not in plain["mappings"]["properties"] and "knn" not in plain["settings"]["index"]
    spec = EmbeddingSpec("local-arctic-d768", 768)
    mapping = product_mapping(spec)
    assert mapping["settings"]["index"]["knn"] is True
    assert mapping["mappings"]["properties"]["embedding"]["dimension"] == 768
    assert mapping["mappings"]["properties"]["embedding"]["method"]["space_type"] == "cosinesimil"
    assert index_embedding(StubClient([], [], mapping["mappings"]), "i") == spec
    assert index_embedding(StubClient([], [], plain["mappings"]), "i") is None


def test_weighted_rrf_matches_the_benchmark_formula() -> None:
    client = StubClient(lexical=["A", "B"], dense=[("B", 0.9), ("C", 0.8)])
    page = hybrid_search_page(client, "q", (1.0,), vector_weight=3.0)  # type: ignore[arg-type]
    assert _ids(page) == ["B", "C", "A"] and page.total == 3 and page.retrieval == "hybrid"
    assert page.hits[0].score == round(1 / (RRF_K + 2) + 3 / (RRF_K + 1), 8)
    # With little weight on the model, the keyword-only product overtakes the vector-only one.
    assert _ids(hybrid_search_page(client, "q", (1.0,), vector_weight=0.1)) == ["B", "A", "C"]  # type: ignore[arg-type]


def test_weak_vector_matches_are_dropped_and_pages_slice_the_fused_list() -> None:
    client = StubClient(lexical=["A"], dense=[("B", 0.9), ("NOISE", 0.6)])
    page = hybrid_search_page(client, "q", (1.0,), vector_weight=3.0, page=2, page_size=1)  # type: ignore[arg-type]
    assert page.total == 2 and _ids(page) == ["A"]


def test_locale_filters_both_sides() -> None:
    client = StubClient(lexical=[], dense=[])
    hybrid_search_page(client, "q", (1.0,), vector_weight=3.0, locale="jp")  # type: ignore[arg-type]
    keyword, knn, *_ = client.bodies
    assert keyword["query"]["bool"]["filter"] == [{"term": {"locale": "jp"}}]
    assert knn["query"]["knn"]["embedding"]["filter"] == {"term": {"locale": "jp"}}


class StubEmbedder:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def embed(self, text: str) -> tuple[float, ...]:
        if self.fail:
            raise EmbeddingError("down")
        return (1.0,)


def test_service_uses_the_lower_weight_for_japanese_queries() -> None:
    client = StubClient(lexical=["KEYWORD"], dense=[("VECTOR", 0.9)])
    service = ProductSearchService(OpenSearchEngine(client), "i", embedder=StubEmbedder(), vector_weight=3.0, cjk_vector_weight=0.5)  # type: ignore[arg-type]
    english = service.search(ProductSearchRequest(query="shoes"))
    japanese = service.search(ProductSearchRequest(query="靴"))
    assert english.retrieval == "hybrid" and english.results[0].product_id == "VECTOR"
    assert japanese.results[0].product_id == "KEYWORD"


def test_service_falls_back_to_keywords_when_the_query_cannot_be_embedded() -> None:
    client = StubClient(lexical=["KEYWORD"], dense=[("VECTOR", 0.9)])
    response = ProductSearchService(OpenSearchEngine(client), "i", embedder=StubEmbedder(fail=True)).search(  # type: ignore[arg-type]
        ProductSearchRequest(query="shoes")
    )
    assert response.retrieval == "lexical" and [r.product_id for r in response.results] == ["KEYWORD"]
    assert all("knn" not in body["query"] for body in client.bodies)


def test_document_text_counts_the_title_twice_and_skips_empty_fields() -> None:
    record = ProductRecord(product_id="P1", locale="us", title="Sofa", brand="Acme", description="Grey, three seats")
    assert product_document_text(record) == "Sofa Sofa Acme Grey, three seats"


def test_each_profile_maps_and_queries_its_own_way() -> None:
    from app.opensearch.products import vector_query

    compact = product_mapping(EmbeddingSpec("m", 8, "compact"))
    exact = product_mapping(EmbeddingSpec("m", 8, "exact"))
    assert compact["mappings"]["properties"]["embedding"]["mode"] == "on_disk"
    assert compact["settings"]["index"]["knn"] is True
    assert "knn" not in exact["settings"]["index"] and "method" not in exact["mappings"]["properties"]["embedding"]
    assert index_embedding(StubClient([], [], exact["mappings"]), "i") == EmbeddingSpec("m", 8, "exact")

    assert "knn" in vector_query((1.0,), 5, profile="compact", locale="jp")
    script = vector_query((1.0,), 5, profile="exact", locale="jp")["script_score"]
    assert script["script"]["params"]["space_type"] == "cosinesimil"
    assert script["query"] == {"bool": {"filter": [{"term": {"locale": "jp"}}]}}


def test_an_index_from_before_profiles_counts_as_accurate() -> None:
    legacy = {"_meta": {"embedding_model_version": "m"}, "properties": {"embedding": {"dimension": 8}}}
    assert index_embedding(StubClient([], [], legacy), "i") == EmbeddingSpec("m", 8, "accurate")
