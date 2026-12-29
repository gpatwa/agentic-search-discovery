"""The OpenSearch implementation of ``SearchEngine``: thin wrappers over ``app.opensearch`` (client and products).

OpenSearch specifics stay here: an account's index name is an alias over a dated concrete index
(``<alias>-<20 digits>``), rebuilds copy inside the cluster as a task and swap the alias, hybrid search fuses two
queries by weighted reciprocal rank fusion, and indexes from before product attributes get the mapping added.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence

from app.engine.types import (
    DEFAULT_VECTOR_PROFILE,
    AttributeMapping,
    AttributeStats,
    AttributeUpdate,
    BucketSpec,
    DocumentEmbedder,
    EmbeddingSpec,
    LoadEvidence,
    ProductHit,
    ProductPage,
    Rebuild,
    Rerank,
    StoredProduct,
    SuggestPage,
    UpdateEvidence,
    VectorProfile,
)
from app.ingest import ProductRecord
from app.opensearch import products
from app.opensearch.client import OpenSearchClient


def _dated_index(index: str) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(index)}-\d{{20}}$")


class OpenSearchEngine:
    def __init__(self, client: OpenSearchClient) -> None:
        self.client = client

    def __repr__(self) -> str:
        return f"OpenSearchEngine({self.client!r})"

    @classmethod
    def from_settings(cls, settings: object, *, timeout: float | None = None) -> OpenSearchEngine:
        """An engine for the cluster in ``settings`` (``app.config.Settings``); ``timeout`` overrides the request
        timeout."""
        s = settings
        return cls(OpenSearchClient(
            s.opensearch_url or "",  # type: ignore[attr-defined]
            username=s.opensearch_username,  # type: ignore[attr-defined]
            password=s.opensearch_password,  # type: ignore[attr-defined]
            verify_tls=s.opensearch_verify_tls,  # type: ignore[attr-defined]
            timeout=s.request_timeout_seconds if timeout is None else timeout,  # type: ignore[attr-defined]
        ))

    def close(self) -> None:
        self.client.close()

    # Indexes

    def index_exists(self, index: str) -> bool:
        return self.client.index_exists(index)

    def count(self, index: str) -> int:
        return self.client.count(index)

    def create_index(self, index: str, embedding: EmbeddingSpec | None) -> None:
        products.create_aliased_index(self.client, index, embedding)

    def ensure_attribute_fields(self, index: str) -> bool:
        return products.ensure_attributes_mapping(self.client, index)

    def index_embedding(self, index: str) -> EmbeddingSpec | None:
        return products.index_embedding(self.client, index)

    def attribute_types(self, index: str) -> dict[str, str]:
        return products.attribute_types(self.client, index)

    def attribute_mapping(self, index: str) -> AttributeMapping:
        return products.attribute_mapping(self.client, index)

    def attribute_stats(self, index: str, keys: Sequence[str]) -> tuple[int, dict[str, AttributeStats]]:
        return products.attribute_stats(self.client, index, keys)

    def rebuild(
        self,
        index: str,
        embedding: EmbeddingSpec | None,
        *,
        embed: DocumentEmbedder | None = None,
        progress: Callable[[int, int], None] | None = None,
        poll_seconds: float = 1.0,
        before_swap: Callable[[], None] | None = None,
    ) -> Rebuild | None:
        return products.rebuild_product_index(
            self.client, index, embedding, embed=embed, progress=progress, poll_seconds=poll_seconds,
            before_swap=before_swap,
        )

    def create_staging_index(self, index: str, embedding: EmbeddingSpec | None) -> str:
        return products.create_staging_index(self.client, index, embedding)

    def uses_index(self, index: str, name: str) -> bool:
        return name == index or name in self.client.alias_targets(index)

    def swap_index(self, index: str, name: str) -> None:
        products.swap_alias(self.client, index, name)

    def refresh(self, index: str) -> None:
        self.client.refresh(index)

    def account_indexes(self, index: str) -> list[str]:
        """The concrete indexes behind ``index``: its alias targets, a plain index named exactly ``index`` (an
        account from before aliases), and orphaned dated indexes (``<index>-`` plus 20 digits) no alias points at."""
        found = set(self.client.alias_targets(index))
        if not found and self.client.index_exists(index):
            found.add(index)
        dated = _dated_index(index)
        found.update(name for name in self.client.indices_matching(f"{index}-*") if dated.match(name))
        return sorted(found)

    def unused_indexes(self, index: str, older_than_seconds: float = 0.0) -> list[str]:
        """Dated indexes of ``index`` (by exact name) that the alias does not point at, old enough by the cluster's
        creation date."""
        created = self.client.index_creation_times(f"{index}-*")
        live = {index, *self.client.alias_targets(index)}
        dated = _dated_index(index)
        cutoff = time.time() - older_than_seconds
        return sorted(name for name, at in created.items() if dated.match(name) and name not in live and at <= cutoff)

    def delete_index(self, name: str) -> None:
        self.client.delete_index(name)

    # Products

    def load_products(
        self, index: str, records: Iterable[ProductRecord], *, embed: DocumentEmbedder | None = None,
        create: bool = True,
    ) -> LoadEvidence:
        return products.load_products(self.client, records, index, embed=embed, create=create)

    def stored_products(self, index: str, product_ids: Sequence[str]) -> dict[str, StoredProduct]:
        return products.stored_products(self.client, index, product_ids)

    def product_ids(self, index: str, after: str | None, limit: int) -> list[str]:
        return products.product_ids(self.client, index, after, limit)

    def update_attributes(
        self, index: str, updates: Sequence[AttributeUpdate], *, max_attributes: int
    ) -> UpdateEvidence:
        return products.update_attributes(self.client, index, updates, max_attributes=max_attributes)

    def delete_product(self, index: str, product_id: str) -> bool:
        return self.client.delete_document(index, product_id)

    def delete_products(self, index: str, product_ids: Sequence[str]) -> list[str]:
        return products.delete_products(self.client, index, product_ids)

    def existing_product_ids(self, index: str, product_ids: Sequence[str]) -> set[str]:
        distinct = list(dict.fromkeys(product_ids))
        hits = self.client.search(
            index, {"size": len(distinct), "_source": False, "query": {"ids": {"values": distinct}}}
        )
        return {str(hit["_id"]) for hit in hits.get("hits", {}).get("hits", [])}

    def fetch_products(
        self,
        index: str,
        product_ids: Sequence[str],
        locale: str | None = None,
        filters: Mapping[str, object] | None = None,
    ) -> dict[str, ProductHit]:
        return products.fetch_products(self.client, index, product_ids, locale, filters)

    # Queries

    def search(
        self,
        index: str,
        query: str,
        *,
        page: int = 1,
        page_size: int = 10,
        locale: str | None = None,
        variants: Sequence[str] = (),
        rerank: Rerank | None = None,
        filters: Mapping[str, object] | None = None,
        facets: Mapping[str, str | None] | None = None,
        facet_size: int = 10,
        buckets: Mapping[str, BucketSpec] | None = None,
        searchable: Sequence[str] = (),
        hidden: Sequence[str] = (),
        pinned: Sequence[str] = (),
    ) -> ProductPage:
        return products.search_page(
            self.client, query, page=page, page_size=page_size, locale=locale, index=index, variants=variants,
            rerank=rerank, filters=filters, facets=facets, facet_size=facet_size,
            buckets=buckets, searchable=searchable, hidden=hidden, pinned=pinned,
        )

    def hybrid_search(
        self,
        index: str,
        query: str,
        vector: Sequence[float],
        *,
        vector_weight: float,
        profile: VectorProfile = DEFAULT_VECTOR_PROFILE,
        page: int = 1,
        page_size: int = 10,
        locale: str | None = None,
        variants: Sequence[str] = (),
        rerank: Rerank | None = None,
        filters: Mapping[str, object] | None = None,
        facets: Mapping[str, str | None] | None = None,
        facet_size: int = 10,
        buckets: Mapping[str, BucketSpec] | None = None,
        searchable: Sequence[str] = (),
        hidden: Sequence[str] = (),
        pinned: Sequence[str] = (),
    ) -> ProductPage:
        return products.hybrid_search_page(
            self.client, query, vector, vector_weight=vector_weight, profile=profile, page=page, page_size=page_size,
            locale=locale, index=index, variants=variants, rerank=rerank, filters=filters, facets=facets,
            facet_size=facet_size, buckets=buckets, searchable=searchable, hidden=hidden, pinned=pinned,
        )

    def correct(
        self, index: str, query: str, *, locale: str | None = None, searchable: Sequence[str] = (),
        keep: Collection[str] = (),
    ) -> str | None:
        return products.correct_query(self.client, index, query, locale=locale, searchable=searchable, keep=keep)

    def suggest(
        self,
        index: str,
        text: str,
        *,
        size: int,
        locale: str | None = None,
        hidden: Sequence[str] = (),
        category: bool = False,
    ) -> SuggestPage:
        return products.suggest_products(
            self.client, index, text, size=size, locale=locale, hidden=hidden, category=category
        )
