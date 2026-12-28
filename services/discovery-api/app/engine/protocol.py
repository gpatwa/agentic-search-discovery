"""What the catalogue needs from a search engine: one protocol, so a second engine can sit behind the same API.

Every method takes the account's index name (``app.accounts.store.product_index_for``), which is a stable name the
engine may implement as an alias over dated indexes. Query syntax stays inside the implementation: callers pass
text, filters, facet kinds and a rerank function, never engine query bodies. Methods raise ``EngineError`` (and
``EngineUnavailable`` when the engine cannot be reached), from ``app.engine.errors``.

Merchandising (synonym variants, rules, rewrites), quotas and accounts stay in the layer above; an engine only
indexes, finds and counts.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Protocol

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


class SearchEngine(Protocol):
    # Lifecycle

    def close(self) -> None:
        """Release connections."""

    # Indexes

    def index_exists(self, index: str) -> bool: ...

    def count(self, index: str) -> int:
        """Products in the index."""

    def create_index(self, index: str, embedding: EmbeddingSpec | None) -> None:
        """Create the index, with a vector field for ``embedding`` (None: keyword only), so it can later be rebuilt
        and swapped without downtime."""

    def ensure_attribute_fields(self, index: str) -> bool:
        """Bring an index made before product attributes existed up to date; True if anything changed. An engine
        with no fixed schema does nothing."""

    def index_embedding(self, index: str) -> EmbeddingSpec | None:
        """The model and profile the existing index holds vectors for, or None for a keyword-only index."""

    def attribute_types(self, index: str) -> dict[str, str]:
        """The type of each attribute key the index has seen: ``keyword``, ``boolean`` or ``double``."""

    def attribute_mapping(self, index: str) -> AttributeMapping:
        """The type of each attribute key the index has seen (``keyword``, ``boolean`` or ``double``), and which text
        keys keyword search can match."""

    def attribute_stats(self, index: str, keys: Sequence[str]) -> tuple[int, dict[str, AttributeStats]]:
        """The number of products in the index, and how each of the text ``keys`` is used, in one request."""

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
        """Copy the products into a new index built for ``embedding`` and swap it in atomically; searches keep
        working on the old one until then. ``progress(done, total)`` is called as products are copied and
        ``before_swap()`` just before the swap; an exception from either aborts the rebuild: the engine stops any copy
        it started and deletes the new index, and the old one stays live. None when there is no index. The caller holds
        writes off meanwhile."""

    def create_staging_index(self, index: str, embedding: EmbeddingSpec | None) -> str:
        """Create a second, empty index for ``index`` that searches do not use, and return its stored name."""

    def uses_index(self, index: str, name: str) -> bool:
        """True if searches of ``index`` read the stored index ``name``."""

    def swap_index(self, index: str, name: str) -> None:
        """Make searches of ``index`` read the stored index ``name``, atomically, and remove the one they read before,
        if any. ``index`` need not exist yet."""

    def refresh(self, index: str) -> None:
        """Make every earlier write visible to the next read."""

    def account_indexes(self, index: str) -> list[str]:
        """Every stored index belonging to ``index`` (current, legacy and orphaned), by exact name, for deletion."""

    def unused_indexes(self, index: str, older_than_seconds: float = 0.0) -> list[str]:
        """The stored indexes of ``index`` that searches do not use (left behind by a rebuild that did not finish),
        created at least ``older_than_seconds`` ago; never the live one, and never one whose age is unknown. Safe to
        delete only while the caller holds writes and rebuilds off."""

    def delete_index(self, name: str) -> None:
        """Delete one stored index; deleting one that is already gone is not an error."""

    # Products

    def load_products(
        self, index: str, records: Iterable[ProductRecord], *, embed: DocumentEmbedder | None = None,
        create: bool = True,
    ) -> LoadEvidence:
        """Upsert products by ``product_id``, with vectors from ``embed`` when given. A missing index is created,
        unless ``create`` is False: then ``IndexMissing`` is raised and nothing is written."""

    def stored_products(self, index: str, product_ids: Sequence[str]) -> dict[str, StoredProduct]:
        """The whole stored products with these IDs, by ID, at most 1000 at a time."""

    def product_ids(self, index: str, after: str | None, limit: int) -> list[str]:
        """Up to ``limit`` product IDs greater than ``after``, in order: for going through every product."""

    def update_attributes(
        self, index: str, updates: Sequence[AttributeUpdate], *, max_attributes: int
    ) -> UpdateEvidence:
        """Change some attributes of existing products, visible to the next search. Never creates a product, and keeps
        its other fields and its vector. Each product changes completely or not at all."""

    def delete_product(self, index: str, product_id: str) -> bool:
        """Delete one product, visible to the next search; True if it existed."""

    def delete_products(self, index: str, product_ids: Sequence[str]) -> list[str]:
        """Delete products, visible to the next search; returns the IDs that did not exist."""

    def existing_product_ids(self, index: str, product_ids: Sequence[str]) -> set[str]:
        """Which of the distinct ``product_ids`` the index holds (no documents read)."""

    def fetch_products(
        self,
        index: str,
        product_ids: Sequence[str],
        locale: str | None = None,
        filters: Mapping[str, object] | None = None,
    ) -> dict[str, ProductHit]:
        """The products with these IDs that pass ``locale`` and ``filters`` (rule pins), by ID."""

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
        """Keyword search. Most words must match; any word counts when that finds too few (``ProductPage.match``),
        decided without ``filters``. ``searchable`` names text attribute keys matched besides the product's own fields;
        a product-type key among them lets the query be read as a type, which reorders (``ProductPage.understood``).
        ``variants`` are synonym expansions searched alongside the query; ``rerank`` reorders the top of the list
        (merchandising rules), and the other matches follow in keyword order. ``hidden`` and ``pinned`` are the product
        IDs it takes out and puts in: a hidden product is in no page and no count, a pinned one is counted once. ``facets`` maps each requested key to its kind (``app.engine.types.facet_kinds``).

        ``total`` and the facets count every product a shopper could page to. Facets are disjunctive: a key
        that is also a filter key (an attribute the index has; never ``brand``, which counts the brand field) is
        counted with every filter except its own, and with the same query, variants, locale, word rule (all or any,
        as the results used), hidden and pinned products. Selecting one category still shows the others' counts, while the other
        keys narrow to it. An engine can do this with one request per key, a multi-search, or OpenSearch's
        ``post_filter`` with filtered aggregations; ``total`` and the hits always apply every filter.

        ``buckets`` maps a key that is also in ``facets`` to a ``BucketSpec``; the key's ``Facet`` then carries
        ``buckets`` (every bucket, empty ones included, ascending), counted over exactly the products the rest of that
        facet counts, so a filter on the key itself does not narrow its own buckets (the disjunctive rule above). Only
        a numeric (``double``) key gets buckets; any other key is answered as without. Edges give ranges [e0,e1), ...,
        and an open-ended last bucket [last, inf); values below the first edge are in no bucket. An interval gives
        fixed-width buckets at multiples of it, from the one holding the smallest value to the one holding the
        largest; a request that would give more than ``MAX_BUCKETS`` raises ``BucketLimitExceeded``."""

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
        """Keyword and vector results fused into one ranking, ``vector_weight`` times the keyword side's weight.
        Same arguments and answer as ``search``, with ``retrieval`` set to ``hybrid``. The fused list comes
        first and the other keyword matches follow it in keyword order; ``total``, facets and buckets count both. A
        filtered key's own facet is counted without that filter on both the keyword and the vector side."""

    def correct(
        self, index: str, query: str, *, locale: str | None = None, searchable: Sequence[str] = (),
        keep: Collection[str] = (),
    ) -> str | None:
        """The query with words that no product contains replaced by a close catalogue word that fits the rest, or
        None when there is nothing to correct. Words in ``keep`` are left alone."""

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
        """Autocomplete: products, brands and (when ``category``) category values matching the typed prefix, never
        the ``hidden`` product IDs."""
