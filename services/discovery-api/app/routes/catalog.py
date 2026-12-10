"""Self-serve catalogue API: sign up, load products, search them. Authenticated by API key, not by Entra.

Every route except sign-up needs an ``X-API-Key`` header. The account comes from the key, never from the request
body, and each account reads and writes only its own product index. Sign-up is off unless ``DISCOVERY_SIGNUP_MODE``
is ``open`` or ``verified``, and the whole API is off unless ``DISCOVERY_ACCOUNTS_DB`` points at a database file and
the search backend is OpenSearch.

Search is hybrid when an embedding model is configured and hybrid search is on (``DISCOVERY_FEATURE_HYBRID``, which
defaults on with a model): an account's index is then created with a vector field, each loaded product is embedded,
and search fuses keyword and vector results. An index created without vectors, or for a different model, stays
lexical until it is re-indexed, because vectors from different models are not comparable.

Each account picks a vector profile (``accurate``, ``compact`` or ``exact``; see ``app.opensearch.products``). The
account's index name is an alias over a dated concrete index, so changing the profile or the model rebuilds the index
in the background of the alias and swaps it atomically. Loads, deletes and rebuilds for one account are serialised in
this process; this matches the single-process SQLite store.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.accounts import Account, AccountExists, AccountStore
from app.analytics import QueryCount, QueryLog, SearchEvent
from app.embedding.azure_openai import EmbeddingError
from app.ingest import ProductRecord
from app.merchandising import MerchandisingStore, apply_rules, expand, matching_rules
from app.opensearch.client import OpenSearchClient, OpenSearchError
from app.opensearch.products import (
    DEFAULT_VECTOR_PROFILE,
    EmbeddingSpec,
    VectorProfile,
    attribute_types,
    create_aliased_index,
    ensure_attributes_mapping,
    fetch_products,
    index_embedding,
    load_products,
    rebuild_product_index,
)
from app.routes.products import OpenSearchProductService, ProductSearchRequest, ProductSearchResponse
from app.security import rate_limit
from app.security.auth import AuthError
from app.security.signup_identity import SignupIdentityVerifier

logger = logging.getLogger(__name__)

MAX_PRODUCTS_PER_REQUEST = 1000

# Set by ``create_app``; None means the catalogue API is not configured.
store: AccountStore | None = None
client: OpenSearchClient | None = None
signup_mode: str = "off"  # off, open or verified (see docs/CATALOG_API.md)
signup_verifier: SignupIdentityVerifier | None = None
query_log: QueryLog | None = None
merchandising: MerchandisingStore | None = None
embedder = None  # set when hybrid search is on; must offer embed, embed_documents, model_version and dimensions
vector_weight: float = 3.0
cjk_vector_weight: float = 2.0
# What each account's index holds (model and profile, or None for no vectors). Changes only when this process
# rebuilds the index, which updates the entry.
_index_specs: dict[str, EmbeddingSpec | None] = {}
# The mapped type of each attribute key in an account's index, for facets. A load can add keys, so every load and
# rebuild drops the entry.
_attribute_types: dict[str, dict[str, str]] = {}
_account_locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)

router = APIRouter(tags=["catalog"])


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SignupRequest(_Model):
    name: str = Field(min_length=1, max_length=120)
    vector_profile: VectorProfile = DEFAULT_VECTOR_PROFILE


class KeyResponse(_Model):
    account_id: str
    name: str
    api_key: str = Field(description="Shown once. Store it now; it cannot be read back.")
    key_hint: str


class AccountResponse(_Model):
    account_id: str
    name: str
    created_at: datetime
    product_count: int
    vector_profile: VectorProfile = Field(description="The profile the account asked for.")
    search: Literal["hybrid", "lexical"] = Field(description="How search runs over the index as it is now.")
    index_vector_profile: VectorProfile | None = Field(description="The profile the index was built with, if any.")
    reindex_needed: bool = Field(
        description="True when the index does not match the account's profile or the configured model."
    )


class ProductBatch(_Model):
    products: tuple[ProductRecord, ...] = Field(min_length=1, max_length=MAX_PRODUCTS_PER_REQUEST)


class LoadResponse(_Model):
    received: int
    accepted: int
    failed: tuple[str, ...]
    vectors: bool = Field(description="Whether products were embedded for hybrid search.")


class VectorProfileRequest(_Model):
    vector_profile: VectorProfile


class ReindexResponse(_Model):
    vector_profile: VectorProfile
    reindexed: bool = Field(description="False when there was nothing to rebuild (no products, or no model).")
    documents: int = 0
    reused_vectors: bool = Field(
        default=False, description="True if vectors were copied; False if products were embedded again."
    )


def _store() -> AccountStore:
    if store is None or client is None:
        raise HTTPException(status_code=503, detail="The catalogue API is not configured.")
    return store


def require_account(x_api_key: str | None = Header(default=None)) -> Account:
    accounts = _store()
    account = accounts.authenticate(x_api_key) if x_api_key else None
    if account is None:
        raise HTTPException(status_code=401, detail="A valid X-API-Key header is required.")
    return account


def _client() -> OpenSearchClient:
    assert client is not None  # _store() has already checked
    return client


def _unavailable(exc: Exception) -> HTTPException:
    logger.warning("catalogue request failed: %s", exc)
    return HTTPException(status_code=503, detail="The catalogue is unavailable right now.")


def _spec(profile: VectorProfile) -> EmbeddingSpec | None:
    return None if embedder is None else EmbeddingSpec(embedder.model_version, embedder.dimensions, profile)


def _index_spec(opensearch: OpenSearchClient, index: str) -> EmbeddingSpec | None:
    """What the existing ``index`` holds vectors for, or None."""
    if index not in _index_specs:
        _index_specs[index] = index_embedding(opensearch, index)
    return _index_specs[index]


def _facet_types(opensearch: OpenSearchClient, index: str, keys: Sequence[str]) -> dict[str, str]:
    """The attribute types of ``index``, kept until the next load or rebuild. A requested key the cache lacks triggers
    one re-read, since another worker process may have loaded products that added it."""
    cached = _attribute_types.get(index)
    if cached is None or any(key != "brand" and key not in cached for key in keys):
        cached = _attribute_types[index] = attribute_types(opensearch, index)
    return cached


def _usable(spec: EmbeddingSpec | None) -> bool:
    """True if the index's vectors come from the configured model, so queries can be compared with them."""
    wanted = _spec(DEFAULT_VECTOR_PROFILE)
    return wanted is not None and wanted.same_model(spec)


@router.post("/v1/accounts", response_model=KeyResponse, status_code=201)
@rate_limit.limit(rate_limit.signup_limit_value)
def sign_up(request: Request, body: SignupRequest) -> KeyResponse:
    """Create an account and its first API key. Every attempt counts toward the per-IP limit, even a refused one;
    with sign-up off the 404 counts too."""
    if signup_mode == "off":
        raise HTTPException(status_code=404, detail="Not found")
    owner: str | None = None
    if signup_mode == "verified":
        owner = _verified_owner(request)
    accounts = _store()
    try:
        created = accounts.create_account(body.name, body.vector_profile, owner_subject=owner)
    except AccountExists:
        raise HTTPException(status_code=409, detail="an account already exists for this sign-in") from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return KeyResponse(
        account_id=created.account.account_id, name=created.account.name, api_key=created.api_key,
        key_hint=created.key_hint,
    )


def _verified_owner(request: Request) -> str:
    refusal = HTTPException(status_code=401, detail="authentication required", headers={"WWW-Authenticate": "Bearer"})
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if signup_verifier is None or scheme.lower() != "bearer" or not token.strip():
        raise refusal
    try:
        return signup_verifier.verify(token.strip()).subject
    except AuthError as exc:
        logger.info("sign-up refused: %s", exc.reason)
        if exc.status == 503:
            raise HTTPException(status_code=503, detail="authentication unavailable") from None
        raise refusal from None


@router.get("/v1/account", response_model=AccountResponse)
def get_account(account: Account = Depends(require_account)) -> AccountResponse:
    try:
        opensearch = _client()
        exists = opensearch.index_exists(account.product_index)
        count = opensearch.count(account.product_index) if exists else 0
        spec = _index_spec(opensearch, account.product_index) if exists else None
    except OpenSearchError as exc:
        raise _unavailable(exc) from None
    wanted = _spec(account.vector_profile)
    return AccountResponse(
        account_id=account.account_id,
        name=account.name,
        created_at=account.created_at,
        product_count=count,
        vector_profile=account.vector_profile,
        search="hybrid" if _usable(spec) else "lexical",
        index_vector_profile=spec.profile if spec else None,
        reindex_needed=exists and wanted is not None and spec != wanted,
    )


def _account_limit_key(request: Request) -> str:
    """Limiter key for key creation: the account, not the key, so a new key cannot start a fresh count. The route's
    auth dependency has already accepted the key; the raw key never enters the counter storage."""
    account = _store().authenticate(request.headers.get("x-api-key", ""))
    return f"account:{account.account_id}" if account else rate_limit.account_key(request)


@router.post("/v1/account/keys", response_model=KeyResponse, status_code=201)
@rate_limit.limit(rate_limit.key_create_limit_value, key_func=_account_limit_key)
def create_key(request: Request, account: Account = Depends(require_account)) -> KeyResponse:
    """Add a key, for example before rotating out an old one."""
    created = _store().create_key(account.account_id)
    return KeyResponse(account_id=account.account_id, name=account.name, api_key=created.api_key, key_hint=created.key_hint)


@router.delete("/v1/account/keys/{key_hint}", status_code=204)
def revoke_key(key_hint: str, account: Account = Depends(require_account)) -> Response:
    if not _store().revoke_key(account.account_id, key_hint):
        raise HTTPException(status_code=404, detail="No active key ends with that hint.")
    return Response(status_code=204)


def _rebuild(account: Account) -> ReindexResponse:
    """Rebuild the account's index for its profile and the configured model. Caller holds the account lock."""
    wanted = _spec(account.vector_profile)
    if wanted is None:
        return ReindexResponse(vector_profile=account.vector_profile, reindexed=False)
    opensearch = _client()
    try:
        result = rebuild_product_index(
            opensearch, account.product_index, wanted, embed=embedder.embed_documents,  # type: ignore[union-attr]
        )
    except (OpenSearchError, EmbeddingError) as exc:
        raise _unavailable(exc) from None
    finally:
        _index_specs.pop(account.product_index, None)
        _attribute_types.pop(account.product_index, None)
    if result is None:
        return ReindexResponse(vector_profile=account.vector_profile, reindexed=False)
    return ReindexResponse(
        vector_profile=account.vector_profile, reindexed=True, documents=result.documents,
        reused_vectors=result.reused_vectors,
    )


@router.put("/v1/account/vector-profile", response_model=ReindexResponse)
def set_vector_profile(request: VectorProfileRequest, account: Account = Depends(require_account)) -> ReindexResponse:
    """Change how the account's vectors are indexed, and rebuild its index to match. Search keeps working on the old
    index until the new one is complete. Vectors are copied, not recomputed, when the model is unchanged."""
    with _account_locks[account.account_id]:
        updated = _store().set_vector_profile(account.account_id, request.vector_profile)
        assert updated is not None
        try:
            spec = _index_spec(_client(), updated.product_index) if _client().index_exists(updated.product_index) else None
        except OpenSearchError as exc:
            raise _unavailable(exc) from None
        if spec is not None and spec == _spec(updated.vector_profile):
            return ReindexResponse(vector_profile=updated.vector_profile, reindexed=False)
        return _rebuild(updated)


@router.post("/v1/catalog/reindex", response_model=ReindexResponse)
def reindex_catalog(account: Account = Depends(require_account)) -> ReindexResponse:
    """Rebuild the account's index for its profile and the configured model, for example after the model changed or
    for an index created before a model was configured."""
    if embedder is None:
        raise HTTPException(status_code=409, detail="No embedding model is configured, so there is nothing to build.")
    with _account_locks[account.account_id]:
        return _rebuild(account)


@router.put("/v1/catalog/products", response_model=LoadResponse)
def load_catalog_products(batch: ProductBatch, account: Account = Depends(require_account)) -> LoadResponse:
    """Add or replace products by ``product_id`` (up to 1000 per request). Re-sending a product updates it."""
    opensearch = _client()
    with _account_locks[account.account_id]:
        try:
            if not opensearch.index_exists(account.product_index):
                create_aliased_index(opensearch, account.product_index, _spec(account.vector_profile))
                _index_specs.pop(account.product_index, None)
            else:
                ensure_attributes_mapping(opensearch, account.product_index)  # an index from before attributes
            vectors = _usable(_index_spec(opensearch, account.product_index))
            evidence = load_products(
                opensearch, batch.products, account.product_index,
                embed=embedder.embed_documents if vectors else None,  # type: ignore[union-attr]
            )
        except (OpenSearchError, EmbeddingError) as exc:
            raise _unavailable(exc) from None
        finally:
            _attribute_types.pop(account.product_index, None)  # the load may have added attribute keys
    return LoadResponse(
        received=evidence.received, accepted=evidence.accepted, failed=evidence.failed, vectors=vectors
    )


@router.delete("/v1/catalog/products/{product_id}", status_code=204)
def delete_catalog_product(product_id: str, account: Account = Depends(require_account)) -> Response:
    with _account_locks[account.account_id]:
        try:
            opensearch = _client()
            found = opensearch.index_exists(account.product_index) and opensearch.delete_document(
                account.product_index, product_id
            )
        except OpenSearchError as exc:
            raise _unavailable(exc) from None
    if not found:
        raise HTTPException(status_code=404, detail="No product with that ID.")
    return Response(status_code=204)


@router.post("/v1/catalog/search", response_model=ProductSearchResponse)
def search_catalog(request: ProductSearchRequest, account: Account = Depends(require_account)) -> ProductSearchResponse:
    started = time.perf_counter()
    return _logged(account, request, run_search(account, request), started)


def run_search(account: Account, request: ProductSearchRequest, *, merchandise: bool = True) -> ProductSearchResponse:
    """Search the account's catalogue, with its synonyms and rules unless ``merchandise`` is False.

    When the query finds nothing and the account has an approved rewrite for it, the rewrite is searched instead
    (same filters, locale and paging), once. No model runs here: rewrites are proposed offline and approved by a person.
    """
    response = _search_once(account, request, merchandise=merchandise)
    if not merchandise or merchandising is None or response.error is not None or response.total_matches != 0:
        return response
    rewrite = merchandising.approved_rewrite(account.account_id, request.query)
    if rewrite is None:
        return response
    rescued = _search_once(account, request.model_copy(update={"query": rewrite.rewrite}), merchandise=True)
    if rescued.error is not None or rescued.total_matches == 0:
        return response
    return rescued.model_copy(update={"rewritten_query": rewrite.rewrite})


def _search_once(account: Account, request: ProductSearchRequest, *, merchandise: bool) -> ProductSearchResponse:
    opensearch = _client()
    try:
        if not opensearch.index_exists(account.product_index):
            return ProductSearchResponse(page=request.page, page_size=request.page_size)
        spec = _index_spec(opensearch, account.product_index)
        types = _facet_types(opensearch, account.product_index, request.facets) if request.facets else {}
    except OpenSearchError as exc:
        raise _unavailable(exc) from None
    variants: tuple[str, ...] = ()
    rules: list = []  # type: ignore[type-arg]
    if merchandise and merchandising is not None:
        variants = expand(request.query, merchandising.list_synonyms(account.account_id))
        rules = matching_rules(
            merchandising.list_rules(account.account_id), request.query, datetime.now(timezone.utc)
        )

    def fetch(product_ids: list[str]):  # type: ignore[no-untyped-def]
        return fetch_products(
            opensearch, account.product_index, product_ids, request.locale, request.filter_map()
        )

    usable = _usable(spec)
    response = OpenSearchProductService(
        opensearch,
        account.product_index,
        embedder=embedder if usable else None,
        vector_weight=vector_weight,
        cjk_vector_weight=cjk_vector_weight,
        vector_profile=spec.profile if usable and spec else DEFAULT_VECTOR_PROFILE,
        variants=variants,
        attribute_types=types,
        rerank=(lambda hits: apply_rules(hits, rules, fetch)) if rules else None,
    ).search(request)
    if response.error is not None:
        return response
    return response.model_copy(
        update={"applied_rules": tuple(rule.rule_id for rule in rules), "expanded_queries": variants}
    )


def _logged(
    account: Account, request: ProductSearchRequest, response: ProductSearchResponse, started: float
) -> ProductSearchResponse:
    """Record the search and return the response with its ``query_id``. A failed search is not recorded."""
    if query_log is None or response.error is not None:
        return response
    event = SearchEvent(
        account_id=account.account_id,
        user_query=request.query,
        locale=request.locale,
        page=request.page,
        total_matches=response.total_matches,
        result_count=len(response.results),
        retrieval=response.retrieval,
        match=response.match,
        hit_ids=tuple(result.product_id for result in response.results),
        rewritten_query=response.rewritten_query,
        latency_ms=(time.perf_counter() - started) * 1000,
    )
    try:
        query_log.record(event)
    except Exception as exc:  # noqa: BLE001 - analytics must never break search
        logger.warning("search was not logged: %s", type(exc).__name__)
        return response
    return response.model_copy(update={"query_id": event.query_id})


class QueryCountResponse(_Model):
    query: str
    searches: int
    zero_result_searches: int
    average_results: float
    last_searched: datetime


class QueryListResponse(_Model):
    days: int
    queries: tuple[QueryCountResponse, ...]


class SummaryResponse(_Model):
    days: int
    searches: int = Field(description="First-page searches; paging does not count again.")
    unique_queries: int
    zero_result_searches: int
    zero_result_rate: float
    keyword_only_searches: int = Field(description="Searches that ran without the model.")
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    rescued_searches: int = Field(
        default=0, description="Searches that found nothing and were answered by an approved rewrite."
    )


def _log() -> QueryLog:
    if query_log is None:
        raise HTTPException(status_code=503, detail="Search analytics is not enabled.")
    return query_log


def _since(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def _counts(rows: list[QueryCount]) -> tuple[QueryCountResponse, ...]:
    return tuple(
        QueryCountResponse(
            query=row.query, searches=row.searches, zero_result_searches=row.zero_result_searches,
            average_results=row.average_results, last_searched=row.last_searched,
        )
        for row in rows
    )


_DAYS = Query(default=7, ge=1, le=365)
_LIMIT = Query(default=20, ge=1, le=100)


@router.get("/v1/analytics/summary", response_model=SummaryResponse)
def analytics_summary(days: int = _DAYS, account: Account = Depends(require_account)) -> SummaryResponse:
    summary = _log().summary(account.account_id, _since(days))
    return SummaryResponse(
        days=days, searches=summary.searches, unique_queries=summary.unique_queries,
        zero_result_searches=summary.zero_result_searches, zero_result_rate=summary.zero_result_rate,
        keyword_only_searches=summary.keyword_only_searches, latency_p50_ms=summary.latency_p50_ms,
        latency_p95_ms=summary.latency_p95_ms, rescued_searches=summary.rescued_searches,
    )


@router.get("/v1/analytics/top-queries", response_model=QueryListResponse)
def analytics_top_queries(
    days: int = _DAYS, limit: int = _LIMIT, account: Account = Depends(require_account)
) -> QueryListResponse:
    """The most searched queries, normalised (case, width and spacing ignored)."""
    return QueryListResponse(days=days, queries=_counts(_log().top_queries(account.account_id, _since(days), limit)))


@router.get("/v1/analytics/zero-result-queries", response_model=QueryListResponse)
def analytics_zero_result_queries(
    days: int = _DAYS, limit: int = _LIMIT, account: Account = Depends(require_account)
) -> QueryListResponse:
    """Queries that found nothing at least once, most frequent first: candidates for synonyms or new products."""
    return QueryListResponse(
        days=days, queries=_counts(_log().zero_result_queries(account.account_id, _since(days), limit))
    )


__all__ = ["router", "require_account"]
