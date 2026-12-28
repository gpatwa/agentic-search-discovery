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


# The attribute keys keyword search looks in when an account has not chosen its own list, matched by exact key name:
# what a product is, what it is like, and the codes shoppers paste. Everything else (supplier, warehouse, prices kept
# as text, sizes) is left out because it causes odd matches.
DEFAULT_SEARCHABLE_ATTRIBUTES: tuple[str, ...] = (
    "category", "categories", "product_category", "subcategory", "product_type", "type", "department", "collection",
    "color", "colour", "material", "fabric", "style", "pattern", "finish", "shape", "theme", "occasion", "room",
    "season", "gender", "age_group", "features", "tags", "keywords",
    "sku", "model", "model_number", "mpn", "gtin", "upc", "ean", "barcode",
)
MAX_SEARCHABLE_ATTRIBUTES = 20  # keys in an account's own list
MAX_DESCRIBED_ATTRIBUTES = 100  # text keys described to the merchant at once


@dataclass(frozen=True)
class AttributeMapping:
    """What an index knows about its attribute keys."""

    types: Mapping[str, str] = field(default_factory=dict)  # key -> keyword, boolean or double
    text_keys: frozenset[str] = frozenset()  # text keys a keyword search can match (the rest are filter-only)
    current_text: bool = True  # False: the index stores text the old way until it is rebuilt


@dataclass(frozen=True)
class AttributeStats:
    """How one text attribute is used across an index."""

    products: int  # products that have it
    values: int  # distinct values, approximate
    examples: tuple[str, ...]  # the most common values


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
class TypeShare:
    value: str
    share: float  # of the weighted votes, 0 to 1


@dataclass(frozen=True)
class Understanding:
    """The product types a query is read as, likeliest first (``app.query.product_type``)."""

    attribute: str
    types: tuple[TypeShare, ...]


@dataclass(frozen=True)
class ProductPage:
    total: int
    hits: tuple[ProductHit, ...]
    match: str = "all"  # "all": the strict word rule; "any": it found too few, so any single word counts
    retrieval: str = "lexical"  # "hybrid": keyword and vector results fused
    facets: Mapping[str, Facet] = field(default_factory=dict)
    understood: Understanding | None = None  # the types whose products were ranked higher


MAX_WINDOW = 1000  # deepest result position a caller can page to; keeps from+size far below OpenSearch's limit
MAX_VARIANTS = 5  # synonym variants of one query

# Facet kinds. An engine reports each attribute key's type as ``keyword``, ``boolean`` or ``double`` (the OpenSearch
# mapping types, which every engine uses as names); ``brand`` is its own kind. ``folded`` is text, brand included, in an
# index that can count it ignoring case.
FACET_BRAND = "brand"
FACET_FOLDED = "folded"


def facet_kinds(keys: Sequence[str], types: Mapping[str, str], *, folded: bool = False) -> dict[str, str | None]:
    """The kind of each requested facet key, given the index's attribute types. ``folded``: the index holds the
    lowercase copies (``AttributeMapping.current_text``)."""
    kinds = {key: FACET_BRAND if key == FACET_BRAND else types.get(key) for key in keys}
    return {key: FACET_FOLDED if folded and kind in (FACET_BRAND, "keyword") else kind for key, kind in kinds.items()}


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
