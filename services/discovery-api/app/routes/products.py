"""Product search over the ESCI-style subset (docs/DISCOVERY_ESCI_SCOPE.md).

Products are catalog items, not user-generated experiences, so this route applies no age or safety eligibility
gate and carries no user profile: the owner can overrule that in the scope doc. This route is lexical (BM25); the
catalogue API runs the same service hybrid when an account's index holds vectors. A multi-word query must match every
word, and widens to any word only when nothing does. It is available only with ``DISCOVERY_SEARCH_BACKEND=opensearch``; there is no in-memory fallback, so a cluster failure
returns a typed error with no results rather than silently serving something else. When auth is on, a valid bearer
token is required like every other route; the request body carries no identity.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Annotated, Literal, Protocol, Union

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.analytics import normalize_query
from app.embedding.azure_openai import EmbeddingError
from app.ingest.models import ATTRIBUTE_KEY_PATTERN, MAX_ATTRIBUTE_TEXT, AttributeValue
from app.opensearch.client import OpenSearchClient, OpenSearchError
from app.opensearch.products import (
    DEFAULT_PRODUCT_INDEX,
    DEFAULT_VECTOR_PROFILE,
    MAX_WINDOW,
    Facet,
    ProductPage,
    Rerank,
    VectorProfile,
    attribute_types,
    facet_kinds,
    hybrid_search_page,
    search_page,
    suggest_products,
)
from app.search.lexical import has_cjk
from app.security import Identity, require_identity
from app.suggestions.response import SuggestRequest, SuggestResponse, lookups_allowed, suggestion_response

logger = logging.getLogger(__name__)

_VERSION = "product-search-v1"
_MAX_QUERY = 256
_MAX_PAGE_SIZE = 50
MAX_FILTERS = 10
MAX_FILTER_VALUES = 50
MAX_FACETS = 10
MAX_FACET_SIZE = 50

FilterText = Annotated[str, StringConstraints(min_length=1, max_length=MAX_ATTRIBUTE_TEXT)]
FilterKey = Annotated[str, StringConstraints(pattern=ATTRIBUTE_KEY_PATTERN)]
# An attribute key, or the reserved name "brand" (which matches the key pattern, so one pattern covers both).
FacetKey = Annotated[str, StringConstraints(pattern=ATTRIBUTE_KEY_PATTERN)]


class RangeFilter(BaseModel):
    """A numeric range on an attribute; give at least one bound."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    gte: float | None = Field(default=None, allow_inf_nan=False)
    gt: float | None = Field(default=None, allow_inf_nan=False)
    lte: float | None = Field(default=None, allow_inf_nan=False)
    lt: float | None = Field(default=None, allow_inf_nan=False)

    @model_validator(mode="after")
    def _has_a_bound(self) -> "RangeFilter":
        if all(bound is None for bound in (self.gte, self.gt, self.lte, self.lt)):
            raise ValueError("a range needs at least one of gte, gt, lte, lt")
        return self


# A string or list of strings matches ignoring case, a bool matches exactly, a range bounds a number.
Filter = Union[FilterText, bool, Annotated[list[FilterText], Field(min_length=1, max_length=MAX_FILTER_VALUES)], RangeFilter]  # noqa: UP007


class ProductSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    query: str = Field(min_length=1, max_length=_MAX_QUERY)
    locale: str | None = Field(default=None, min_length=2, max_length=16, pattern=r"^[A-Za-z0-9_-]+$")
    page: int = Field(default=1, ge=1, le=MAX_WINDOW)
    page_size: int = Field(default=10, ge=1, le=_MAX_PAGE_SIZE)
    filters: dict[FilterKey, Filter] = Field(
        default_factory=dict,
        description="Product attribute filters; every one must hold. Keys are attribute names.",
    )

    facets: list[FacetKey] = Field(
        default_factory=list,
        max_length=MAX_FACETS,
        description="Attribute keys (or 'brand') to count over the matching products. Unique.",
    )
    facet_size: int = Field(default=10, ge=1, le=MAX_FACET_SIZE, description="Most values returned per text facet.")

    @field_validator("facets")
    @classmethod
    def _unique_facets(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("facets must be unique")
        return value

    @field_validator("filters")
    @classmethod
    def _few_filters(cls, value: dict[str, Filter]) -> dict[str, Filter]:
        if len(value) > MAX_FILTERS:
            raise ValueError(f"at most {MAX_FILTERS} filters")
        return value

    def filter_map(self) -> dict[str, object]:
        """The filters as plain values, for the index query."""
        return {
            key: value.model_dump(exclude_none=True) if isinstance(value, RangeFilter) else value
            for key, value in self.filters.items()
        }


class ProductResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    product_id: str
    title: str
    brand: str
    color: str
    snippet: str
    rank: int = Field(ge=1)
    score: float
    attributes: dict[str, AttributeValue] = Field(default_factory=dict)


class FacetValueResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    value: str | bool
    count: int = Field(ge=0)


class FacetResult(BaseModel):
    """``values`` for text, boolean and brand facets; ``min``, ``max`` and ``count`` for numeric ones."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    type: Literal["values", "range"]
    values: list[FacetValueResult] = Field(default_factory=list)
    min: float | None = None
    max: float | None = None
    count: int = Field(default=0, ge=0, description="Products with a value, for a range facet.")


def _facet_result(facet: Facet) -> FacetResult:
    return FacetResult(
        type=facet.type, values=[FacetValueResult(value=v.value, count=v.count) for v in facet.values],
        min=facet.min, max=facet.max, count=facet.count,
    )


class ProductSearchError(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    code: str
    message: str


class ProductSearchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: str = _VERSION
    results: tuple[ProductResult, ...] = ()
    total_matches: int = Field(default=0, ge=0)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=10, ge=1)
    match: str = "all"
    retrieval: Literal["lexical", "hybrid"] = "lexical"
    query_id: str | None = Field(default=None, description="Set when the search was logged for analytics.")
    applied_rules: tuple[str, ...] = Field(default=(), description="IDs of merchandising rules that matched.")
    expanded_queries: tuple[str, ...] = Field(default=(), description="Synonym rewrites searched with the query.")
    rewritten_query: str | None = Field(
        default=None,
        description="Set when the query found nothing and a person-approved rewrite was searched instead; "
        "the results are for this text.",
    )
    facets: dict[str, FacetResult] = Field(
        default_factory=dict,
        description="Counts per requested key, over the products total_matches counts. Empty unless requested.",
    )
    error: ProductSearchError | None = None


class ProductSearchProvider(Protocol):
    def search(self, request: ProductSearchRequest) -> ProductSearchResponse: ...


class OpenSearchProductService:
    """Lexical search, or hybrid when given an embedder for the model whose vectors the index holds.

    If the query cannot be embedded (the model server is down, or the text has nothing to embed) the search is
    lexical, and the response says so in ``retrieval``.
    """

    def __init__(
        self,
        client: OpenSearchClient,
        index: str = DEFAULT_PRODUCT_INDEX,
        *,
        embedder=None,  # type: ignore[no-untyped-def]
        vector_weight: float = 3.0,
        cjk_vector_weight: float | None = None,
        vector_profile: VectorProfile = DEFAULT_VECTOR_PROFILE,
        variants: tuple[str, ...] = (),
        rerank: Rerank | None = None,
        attribute_types: Mapping[str, str] | None = None,
    ) -> None:
        self._attribute_types = attribute_types or {}
        self._variants = variants
        self._rerank = rerank
        self._client = client
        self._vector_profile = vector_profile
        self._index = index
        self._embedder = embedder
        self._vector_weight = vector_weight
        self._cjk_vector_weight = vector_weight if cjk_vector_weight is None else cjk_vector_weight

    def _query_vector(self, text: str) -> tuple[float, ...] | None:
        if self._embedder is None:
            return None
        try:
            return tuple(self._embedder.embed(text))
        except (ValueError, EmbeddingError) as exc:
            logger.warning("query embedding failed, searching by keyword only: %s", type(exc).__name__)
            return None

    def search(self, request: ProductSearchRequest) -> ProductSearchResponse:
        if not request.query.strip():
            return _error(request, "invalid_query", "Enter something to search for.")
        vector = self._query_vector(request.query)
        kinds = facet_kinds(request.facets, self._attribute_types)
        try:
            found: ProductPage
            if vector is None:
                found = search_page(
                    self._client,
                    request.query,
                    page=request.page,
                    page_size=request.page_size,
                    locale=request.locale,
                    index=self._index,
                    variants=self._variants,
                    rerank=self._rerank,
                    filters=request.filter_map(),
                    facets=kinds,
                    facet_size=request.facet_size,
                )
            else:
                found = hybrid_search_page(
                    self._client,
                    request.query,
                    vector,
                    vector_weight=self._cjk_vector_weight if has_cjk(request.query) else self._vector_weight,
                    profile=self._vector_profile,
                    variants=self._variants,
                    rerank=self._rerank,
                    page=request.page,
                    page_size=request.page_size,
                    locale=request.locale,
                    index=self._index,
                    filters=request.filter_map(),
                    facets=kinds,
                    facet_size=request.facet_size,
                )
        except OpenSearchError as exc:
            logger.warning("product search failed: %s", exc)
            return _error(request, "search_unavailable", "Product search is unavailable right now.")
        start = (request.page - 1) * request.page_size
        return ProductSearchResponse(
            results=tuple(
                ProductResult(
                    product_id=hit.product_id,
                    title=hit.title,
                    brand=hit.brand,
                    color=hit.color,
                    snippet=hit.snippet,
                    attributes=_attributes(hit.attributes),
                    rank=start + i,
                    # Fused scores are small (1/61 at most per side), so they keep more places.
                    score=round(hit.score, 8 if found.retrieval == "hybrid" else 4),
                )
                for i, hit in enumerate(found.hits, start=1)
            ),
            total_matches=found.total,
            page=request.page,
            page_size=request.page_size,
            match=found.match,
            retrieval="hybrid" if found.retrieval == "hybrid" else "lexical",
            facets={key: _facet_result(facet) for key, facet in found.facets.items()},
        )


def _attributes(stored: Mapping[str, object]) -> dict[str, AttributeValue]:
    """The stored attributes (``_source`` keeps the values as they were sent), dropping anything of an unexpected type."""
    return {
        key: value for key, value in stored.items()
        if isinstance(value, (str, int, float, bool)) or (isinstance(value, list) and all(isinstance(v, str) for v in value))
    }  # type: ignore[misc]


class UnconfiguredProductService:
    def search(self, request: ProductSearchRequest) -> ProductSearchResponse:
        return _error(request, "not_configured", "Product search needs the OpenSearch backend.")


def _error(request: ProductSearchRequest, code: str, message: str) -> ProductSearchResponse:
    return ProductSearchResponse(
        page=request.page, page_size=request.page_size, error=ProductSearchError(code=code, message=message)
    )


service: ProductSearchProvider = UnconfiguredProductService()
router = APIRouter(tags=["discovery"])


@router.post("/v1/products/search", response_model=ProductSearchResponse)
def search_products(
    request: ProductSearchRequest, identity: Identity | None = Depends(require_identity)
) -> ProductSearchResponse:
    """Search the product index. ``identity`` only gates access; it never changes the results."""
    return service.search(request)


# Set by ``create_app`` with the OpenSearch backend; None means the demo suggest route is not configured.
suggest_client: OpenSearchClient | None = None


@router.post("/v1/products/suggest", response_model=SuggestResponse)
def suggest_demo_products(
    body: SuggestRequest, identity: Identity | None = Depends(require_identity)
) -> SuggestResponse:
    """Autocomplete over the demo product index: products, brands and categories, no query completions."""
    if suggest_client is None:
        raise HTTPException(status_code=503, detail="Product suggestions need the OpenSearch backend.")
    typed = normalize_query(body.query)
    page = None
    if lookups_allowed(typed):
        try:
            if suggest_client.index_exists(DEFAULT_PRODUCT_INDEX):
                category = attribute_types(suggest_client, DEFAULT_PRODUCT_INDEX).get("category") == "keyword"
                page = suggest_products(
                    suggest_client, DEFAULT_PRODUCT_INDEX, typed, size=body.limit, locale=body.locale,
                    category=category,
                )
        except OpenSearchError as exc:
            logger.warning("product suggestions failed: %s", exc)
            raise HTTPException(status_code=503, detail="Product suggestions are unavailable right now.") from None
    return suggestion_response(typed, body.limit, [], page)


__all__ = ["ProductSearchRequest", "ProductSearchResponse", "router", "search_products"]
