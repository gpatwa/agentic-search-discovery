"""Engine-neutral values the catalogue passes to and gets back from a search engine (``app.engine.SearchEngine``).

Moved here from ``app.opensearch.products``, which re-exports them, so callers need not import an engine to name a
product hit, a facet or a vector profile.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, get_args

from app.ingest import ProductRecord

# Index names. Every account's index is ``<prefix>-<version>-<account_id>``. The version marks the OpenSearch mapping
# generation (v2: cjk_bigram analyzer for Japanese and Chinese text); it is part of every existing index's name, so
# another engine keeps the same names rather than renaming accounts' indexes.
PRODUCT_INDEX_PREFIX = "discovery-products"
PRODUCT_MAPPING_VERSION = "v2"
DEFAULT_PRODUCT_INDEX = f"{PRODUCT_INDEX_PREFIX}-{PRODUCT_MAPPING_VERSION}"  # the shared demo index

VectorProfile = Literal["accurate", "compact", "exact"]
VECTOR_PROFILES: tuple[str, ...] = get_args(VectorProfile)
DEFAULT_VECTOR_PROFILE: VectorProfile = "accurate"


@dataclass(frozen=True)
class EmbeddingSpec:
    """The model whose vectors an index holds, and how they are indexed. Vectors from different models are not
    comparable; the profile changes speed, memory and recall, not the scores' meaning."""

    model_version: str
    dimensions: int
    profile: VectorProfile = DEFAULT_VECTOR_PROFILE

    def same_model(self, other: EmbeddingSpec | None) -> bool:
        return other is not None and (self.model_version, self.dimensions) == (other.model_version, other.dimensions)


@dataclass(frozen=True)
class LoadEvidence:
    received: int
    accepted: int
    failed: tuple[str, ...]


@dataclass(frozen=True)
class AttributeUpdate:
    """Attributes to set and to remove on one product; everything else about the product stays as it is."""

    product_id: str
    set: Mapping[str, object]
    remove: tuple[str, ...] = ()


UpdateRefusal = Literal["type_conflict", "too_many_attributes", "busy"]


@dataclass(frozen=True)
class UpdateEvidence:
    accepted: int  # products now holding the values, including those that already did
    not_found: tuple[str, ...]
    failed: tuple[tuple[str, UpdateRefusal], ...]  # these products are unchanged


@dataclass(frozen=True)
class Rebuild:
    previous_index: str
    index: str
    documents: int
    reused_vectors: bool  # True: vectors were copied inside the cluster; False: products were embedded again


@dataclass(frozen=True)
class StoredProduct:
    """A product as an index holds it, with its vector if it has one."""

    record: ProductRecord
    vector: tuple[float, ...] | None = None


def product_document_text(record: ProductRecord) -> str:
    """The text a product is embedded from: the title counted twice, as in the fusion benchmarks."""
    return " ".join(
        part for part in (record.title, record.title, record.brand, record.color, record.bullets, record.description)
        if part
    )


# Embeds a batch of product texts; None for a text that has nothing to embed.
DocumentEmbedder = Callable[[list[str]], Sequence["tuple[float, ...] | None"]]


@dataclass(frozen=True)
class ProductHit:
    product_id: str
    title: str
    brand: str
    color: str
    snippet: str
    score: float
    locale: str = ""
    attributes: Mapping[str, object] = field(default_factory=dict)


# Reorders a ranked candidate list (merchandising rules). Given, search ranks a fixed window and pages it in Python.
Rerank = Callable[[list[ProductHit]], list[ProductHit]]


@dataclass(frozen=True)
class FacetValue:
    value: str | bool
    count: int


@dataclass(frozen=True)
class FacetBucket:
    """Products whose value is in [``start``, ``end``); ``end`` is None for an open-ended last bucket."""

    start: float
    end: float | None
    count: int


@dataclass(frozen=True)
class BucketSpec:
    """How to split a numeric facet into buckets: ``edges`` (strictly increasing; ranges [e0,e1), [e1,e2), ..., plus an
    open-ended [last, inf)) or ``interval`` (fixed-width buckets at multiples of it, so 50 gives [0,50), [50,100)).
    Give exactly one. Values below the first edge are in no bucket."""

    edges: tuple[float, ...] = ()
    interval: float | None = None


# Most buckets an ``interval`` may produce for one facet; more is refused with ``BucketLimitExceeded``.
MAX_BUCKETS = 50


def interval_bucket_count(low: float, high: float, interval: float) -> int:
    """Buckets a fixed-width histogram over values ``low`` to ``high`` has, empty ones included."""
    return math.floor(high / interval) - math.floor(low / interval) + 1


@dataclass(frozen=True)
class Facet:
    """Counts for one attribute (or ``brand``) over the products ``total`` counts.

    ``values`` holds the commonest values of a text or boolean field; a numeric field is a ``range`` with its
    ``min``, ``max`` and the number of products that have a value. ``buckets`` is set only when the caller asked for
    them (``BucketSpec``): every bucket, empty ones included, in ascending order.
    """

    type: Literal["values", "range"] = "values"
    values: tuple[FacetValue, ...] = ()
    min: float | None = None
    max: float | None = None
    count: int = 0
    buckets: tuple[FacetBucket, ...] | None = None


@dataclass(frozen=True)
class ProductPage:
    total: int
    hits: tuple[ProductHit, ...]
    match: str = "all"  # "all": every word matched; "any": nothing matched them all, so any single word counts
    retrieval: str = "lexical"  # "hybrid": keyword and vector results fused
    facets: Mapping[str, Facet] = field(default_factory=dict)


MAX_WINDOW = 1000  # deepest result position a caller can page to; keeps from+size far below OpenSearch's limit
MAX_VARIANTS = 5  # synonym variants of one query

# Facet kinds. An engine reports each attribute key's type as ``keyword``, ``boolean`` or ``double`` (the OpenSearch
# mapping types, which every engine uses as names); ``brand`` is its own kind.
FACET_BRAND = "brand"


def facet_kinds(keys: Sequence[str], types: Mapping[str, str]) -> dict[str, str | None]:
    """The kind of each requested facet key, given the index's attribute types."""
    return {key: FACET_BRAND if key == FACET_BRAND else types.get(key) for key in keys}


@dataclass(frozen=True)
class SuggestedProduct:
    product_id: str
    title: str
    brand: str


@dataclass(frozen=True)
class SuggestPage:
    """Autocomplete matches: products, and the brand and category values that start with (or have a word starting
    with) the typed text, commonest first."""

    products: tuple[SuggestedProduct, ...] = ()
    brands: tuple[str, ...] = ()
    categories: tuple[str, ...] = ()
