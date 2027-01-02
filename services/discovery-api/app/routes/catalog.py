"""Self-serve catalogue API: sign up, load products, search them. Authenticated by API key, not by Entra.

Every route except sign-up needs an ``X-API-Key`` header. The account comes from the key, never from the request
body, and each account reads and writes only its own product index. Sign-up is off unless ``DISCOVERY_SIGNUP_MODE``
is ``open`` or ``verified``, and the whole API is off unless ``DISCOVERY_ACCOUNTS_DB`` or ``DISCOVERY_DATABASE_URL``
is set and the search backend is OpenSearch.

Search is hybrid when an embedding model is configured and hybrid search is on (``DISCOVERY_FEATURE_HYBRID``, which
defaults on with a model): an account's index is then created with a vector field, each loaded product is embedded,
and search fuses keyword and vector results. An index created without vectors, or for a different model, stays
lexical until it is re-indexed, because vectors from different models are not comparable.

Each account picks a vector profile (``accurate``, ``compact`` or ``exact``; see ``app.engine.types``). The
account's index name is an alias over a dated concrete index, so changing the profile or the model rebuilds the index
behind the alias and swaps it atomically. The rebuild is a background job (``app.routes.rebuild_runner``): the request
answers 202 with the job, search keeps working, and loads and deletes for that account answer 409 until it ends.
Loads, deletes and rebuilds for one account are ordered in this process by a lock and across processes by a
lease in the accounts database (``app.accounts.rebuilds``).

A full sync replaces the whole catalogue: batches fill a second index, and committing it (a job like a rebuild,
``app.routes.sync_commit``) swaps the alias. Writes made meanwhile still go to the live index and are recorded, so the
commit can carry them over (``app.accounts.syncs``). Batches take the sync's own lease, not the account's.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator
from slowapi.util import get_remote_address

from app.accounts import (
    Account,
    AccountExists,
    AccountStore,
    Plan,
    RebuildActive,
    RebuildJob,
    RebuildStore,
    UsageStore,
    new_holder,
)
from app.accounts.deletion import AccountBusy, delete_account
from app.accounts.rebuilds import LeasePurpose
from app.accounts.store import PUBLIC_KEY_PREFIX, product_index_for
from app.accounts.syncs import (
    IDLE_EXPIRY_SECONDS,
    SYNC_LEASE_SECONDS,
    Change,
    Sync,
    SyncOpen,
    SyncStore,
    discard_staging,
    expire_if_idle,
    settle,
    sync_lease_key,
)
from app.analytics import EngagementCount, EventInput, QueryCount, QueryLog, SearchEvent, normalize_query
from app.analytics.query_log import EVENT_ACTIONS
from app.dataplane.writer import BackgroundWriter
from app.embedding.azure_openai import EmbeddingError
from app.engine import EngineError, SearchEngine
from app.engine.errors import IndexMissing
from app.engine.types import (
    DEFAULT_SEARCHABLE_ATTRIBUTES,
    DEFAULT_VECTOR_PROFILE,
    MAX_DESCRIBED_ATTRIBUTES,
    MAX_SEARCHABLE_ATTRIBUTES,
    AttributeMapping,
    AttributeUpdate,
    DocumentEmbedder,
    EmbeddingSpec,
    UpdateRefusal,
    VectorProfile,
)
from app.ingest import ProductRecord
from app.ingest.models import MAX_ATTRIBUTES, AttributeValue, check_attribute_key, clean_attributes
from app.merchandising import (
    MerchandisingStore,
    apply_rules,
    expand,
    hidden_products,
    matching_rules,
    pinned_positions,
)
from app.query.price import price_limit
from app.query.spelling import words
from app.routes.products import ProductSearchRequest, ProductSearchResponse, ProductSearchService, RangeFilter
from app.routes.rebuild_runner import BeforeSwap, Progress, RebuildResult, RebuildRunner
from app.routes.sync_commit import SyncRefused, commit_sync, reusing_embedder
from app.security import public_keys, rate_limit
from app.security.auth import AuthError
from app.security.signup_identity import SignupIdentityVerifier
from app.storage.stores import Storage
from app.suggestions.response import SuggestRequest, SuggestResponse, lookups_allowed, suggestion_response
from app.suggestions.serve import complete

logger = logging.getLogger(__name__)

MAX_PRODUCTS_PER_REQUEST = 1000
PRICE = "price"  # the attribute a price limit in a query filters on
WRITE_LEASE_SECONDS = 60.0  # one load or delete; longer than a 1000-product embedding batch should take
WRITE_WAIT_SECONDS = 5.0  # how long a write waits for another process's write before answering 409
WRITE_POLL_SECONDS = 0.05
REBUILD_POLL_SECONDS = 1.0  # how often a rebuild asks the cluster how far its copy has got

# Set by ``create_app``; None means the catalogue API is not configured.
store: AccountStore | None = None
# How many searches and suggestions this process works on at once; the rest wait their turn. Python runs one thread at
# a time, and the more threads compete the more each search costs, so working on all of them lowers the throughput.
search_slots = threading.BoundedSemaphore(8)  # replaced by create_app (DISCOVERY_SEARCH_CONCURRENCY)
engine: SearchEngine | None = None  # set by create_app; None means the catalogue API is not configured
signup_mode: str = "off"  # off, open or verified (see docs/CATALOG_API.md)
signup_verifier: SignupIdentityVerifier | None = None
query_log: QueryLog | None = None
storage: Storage | None = None  # the accounts database; account deletion purges its rows
rebuilds: RebuildStore | None = None  # rebuild jobs and the account lease; set with the runner
rebuild_runner: RebuildRunner | None = None
syncs: SyncStore | None = None  # full catalogue syncs; set on the control plane
merchandising: MerchandisingStore | None = None
writer: BackgroundWriter | None = None  # data role only: write-behind for the query log and events
usage: UsageStore | None = None  # monthly search and event counters; None means no metering and no limits
free_max_products: int = 0  # free-plan limits, 0 = unlimited (docs/CATALOG_API.md)
free_max_searches_per_month: int = 0
suggestion_max_age_days: int = 90  # a mined set older than this is ignored (the query-log retention, set by create_app)
embedder = None  # set when hybrid search is on; must offer embed, embed_documents, model_version and dimensions
vector_weight: float = 3.0
cjk_vector_weight: float = 2.0
# What each account's index holds (model and profile, or None for no vectors). A rebuild changes it; the process that
# ran the rebuild drops the entry, and every other process notices through ``_fresh`` (the rebuild store).
_index_specs: dict[str, EmbeddingSpec | None] = {}
# When each index's cached entries were taken, as the rebuild store's ``last_swap`` value at the time.
_cached_swap: dict[str, float] = {}
# From one read of an index's mapping: the type of each attribute key, for facets; and the text keys a keyword search can
# match, with when they were read. A load can add keys, so every load and rebuild drops both entries; a load in another
# process is seen by search once the entry is ATTRIBUTE_CACHE_SECONDS old.
_attribute_types: dict[str, dict[str, str]] = {}
_text_keys: dict[str, tuple[float, frozenset[str], bool]] = {}  # the bool: AttributeMapping.current_text
ATTRIBUTE_CACHE_SECONDS = 60.0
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
    kind: str = "secret"
    allowed_origins: tuple[str, ...] = ()


class CreateKeyRequest(_Model):
    kind: Literal["secret", "public"] = "secret"
    allowed_origins: list[str] | None = None


class KeyInfoResponse(_Model):
    key_hint: str
    kind: str
    created_at: datetime
    allowed_origins: tuple[str, ...]


class KeyListResponse(_Model):
    keys: tuple[KeyInfoResponse, ...]


class AccountResponse(_Model):
    account_id: str
    name: str
    created_at: datetime
    product_count: int
    vector_profile: VectorProfile = Field(description="The profile the account asked for.")
    search: Literal["hybrid", "lexical"] = Field(description="How search runs over the index as it is now.")
    index_vector_profile: VectorProfile | None = Field(description="The profile the index was built with, if any.")
    reindex_needed: bool = Field(
        description="True when the index does not match the account's profile or the configured model, or a chosen "
        "text attribute cannot be searched until a rebuild, or its text analysis is older (no plural matching)."
    )
    rebuild_in_progress: bool = Field(default=False, description="True while a rebuild job is queued or running.")
    plan: Plan = Field(default="free", description="The account's plan; changed only by the operator.")


class ProductBatch(_Model):
    products: tuple[ProductRecord, ...] = Field(min_length=1, max_length=MAX_PRODUCTS_PER_REQUEST)


class LoadResponse(_Model):
    received: int
    accepted: int
    failed: tuple[str, ...]
    vectors: bool = Field(description="Whether products were embedded for hybrid search.")


class ProductUpdate(_Model):
    product_id: str = Field(min_length=1, max_length=128)
    attributes: dict[str, AttributeValue | None] = Field(
        min_length=1, max_length=MAX_ATTRIBUTES,
        description="Attributes to set; null removes one. Attributes not named here stay as they are.",
    )

    @field_validator("attributes")
    @classmethod
    def attributes_valid(cls, value: dict[str, AttributeValue | None]) -> dict[str, AttributeValue | None]:
        for key in value:
            check_attribute_key(key)
        kept = clean_attributes({key: item for key, item in value.items() if item is not None})
        return {key: kept.get(key) for key in value}


def _distinct(product_ids: Iterable[str]) -> None:
    seen: set[str] = set()
    for product_id in product_ids:
        if product_id in seen:
            raise ValueError("each product_id may appear once per request")
        seen.add(product_id)


class ProductUpdateBatch(_Model):
    updates: tuple[ProductUpdate, ...] = Field(min_length=1, max_length=MAX_PRODUCTS_PER_REQUEST)

    @field_validator("updates")
    @classmethod
    def updates_distinct(cls, value: tuple[ProductUpdate, ...]) -> tuple[ProductUpdate, ...]:
        _distinct(update.product_id for update in value)
        return value


class RefusedUpdate(_Model):
    product_id: str
    reason: UpdateRefusal = Field(
        description="type_conflict: the attribute already has another type. too_many_attributes: the product would "
        "hold more than 50. busy: send this one again."
    )


class UpdateResponse(_Model):
    received: int
    accepted: int = Field(description="Products that now hold the values, including any that already did.")
    not_found: tuple[str, ...] = Field(description="No such product; an update never creates one.")
    failed: tuple[RefusedUpdate, ...] = Field(description="Refused; these products are unchanged.")


class ProductDeleteBatch(_Model):
    product_ids: tuple[Annotated[str, Field(min_length=1, max_length=128)], ...] = Field(
        min_length=1, max_length=MAX_PRODUCTS_PER_REQUEST
    )

    @field_validator("product_ids")
    @classmethod
    def ids_distinct(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        _distinct(value)
        return value


class DeleteResponse(_Model):
    received: int
    deleted: int
    not_found: tuple[str, ...]


class VectorProfileRequest(_Model):
    vector_profile: VectorProfile


class SearchableAttributesRequest(_Model):
    keys: list[StrictStr] | None = Field(description="The keys to search; null goes back to the defaults.")

    @field_validator("keys")
    @classmethod
    def keys_valid(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        distinct = list(dict.fromkeys(value))
        for key in distinct:
            check_attribute_key(key)
        if len(distinct) > MAX_SEARCHABLE_ATTRIBUTES:
            raise ValueError(f"at most {MAX_SEARCHABLE_ATTRIBUTES} keys")
        return distinct


class AvailableAttribute(_Model):
    key: str
    default: bool = Field(description="Whether the key is in the default list.")
    active: bool = Field(description="Whether keyword search looks in it now.")
    products: int = Field(description="Products that have it.")
    values: int = Field(description="Distinct values, approximate.")
    examples: tuple[str, ...] = Field(description="The most common values.")


class SearchableAttributesResponse(_Model):
    mode: Literal["default", "custom"]
    keys: tuple[str, ...] = Field(description="The chosen keys; for default, the default keys the catalogue has.")
    active: tuple[str, ...] = Field(description="The keys keyword search looks in now.")
    needs_reindex: tuple[str, ...] = Field(description="Chosen text keys that are searched only after a rebuild.")
    available: tuple[AvailableAttribute, ...] = Field(description="The text attributes in the catalogue.")
    default_keys: tuple[str, ...]
    products: int = Field(description="Products in the catalogue.")


class RebuildJobResponse(_Model):
    job_id: str
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    vector_profile: VectorProfile
    documents_total: int | None = Field(description="Products to copy; null until the job has counted them.")
    documents_done: int
    reused_vectors: bool | None = Field(
        description="Once done: True if vectors were copied; False if products were embedded again, or the index has "
        "no vectors."
    )
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    cancel_requested: bool = Field(
        description="A cancel was asked for and the job will stop at its next safe point."
    )
    sync_id: str | None = Field(default=None, description="The catalogue sync this job commits, if it is one.")


class ReindexResponse(_Model):
    vector_profile: VectorProfile
    job: RebuildJobResponse | None = Field(description="The rebuild job, or null when there was nothing to rebuild.")


class RebuildListResponse(_Model):
    jobs: tuple[RebuildJobResponse, ...]


def _job_response(job: RebuildJob) -> RebuildJobResponse:
    return RebuildJobResponse(
        job_id=job.job_id, status=job.status, vector_profile=job.vector_profile,  # type: ignore[arg-type]
        documents_total=job.documents_total, documents_done=job.documents_done, reused_vectors=job.reused_vectors,
        error=job.error, created_at=job.created_at, started_at=job.started_at, finished_at=job.finished_at,
        cancel_requested=job.cancel_requested, sync_id=job.sync_id,
    )


def _store() -> AccountStore:
    if store is None or engine is None:
        raise HTTPException(status_code=503, detail="The catalogue API is not configured.")
    return store


def require_account(x_api_key: str | None = Header(default=None)) -> Account:
    if x_api_key and x_api_key.startswith(PUBLIC_KEY_PREFIX):  # defence in depth; see app.security.public_keys
        raise public_keys.KeyRefused(403, "key_scope", public_keys.SCOPE_REFUSAL)
    accounts = _store()
    account = accounts.authenticate(x_api_key) if x_api_key else None
    if account is None:
        raise HTTPException(status_code=401, detail="A valid X-API-Key header is required.")
    return account


def require_search_account(
    request: Request, x_api_key: str | None = Header(default=None), origin: str | None = Header(default=None)
) -> Account:
    """Secret key: as ``require_account``. Public key: the request's ``Origin`` must be one the key lists, and the
    per-key and per-IP public limits apply. Only then is the origin recorded for the CORS headers."""
    if not x_api_key or not x_api_key.startswith(PUBLIC_KEY_PREFIX):
        return require_account(x_api_key)
    key = _store().authenticate_key(x_api_key)
    if key is None or key.kind != "public":
        raise HTTPException(status_code=401, detail="A valid X-API-Key header is required.")
    if origin is None or origin not in key.allowed_origins:
        raise public_keys.KeyRefused(403, "origin_not_allowed", "This public key is not allowed from this origin.")
    request.state.public_cors_origin = origin  # set before the limit, so a browser can read a 429 and its Retry-After
    rate_limit.check_public(key.key_hash, get_remote_address(request))
    return key.account


def _engine() -> SearchEngine:
    assert engine is not None  # _store() has already checked
    return engine


def _unavailable(exc: Exception) -> HTTPException:
    logger.warning("catalogue request failed: %s", exc)
    return HTTPException(status_code=503, detail="The catalogue is unavailable right now.")


def _spec(profile: VectorProfile) -> EmbeddingSpec | None:
    return None if embedder is None else EmbeddingSpec(embedder.model_version, embedder.dimensions, profile)


def _forget_attributes(index: str) -> None:
    _attribute_types.pop(index, None)
    _text_keys.pop(index, None)


def _fresh(index: str) -> None:
    """Drop this process's cached facts about ``index`` if a rebuild finished since they were read, possibly in
    another API process. One read of the accounts database; no OpenSearch call."""
    if rebuilds is None:
        return
    swapped = rebuilds.last_swap(index.removeprefix(product_index_for("")))
    if _cached_swap.get(index) != swapped:
        _index_specs.pop(index, None)
        _forget_attributes(index)
        _cached_swap[index] = swapped


def _index_spec(engine: SearchEngine, index: str) -> EmbeddingSpec | None:
    """What the existing ``index`` holds vectors for, or None."""
    _fresh(index)
    if index not in _index_specs:
        _index_specs[index] = engine.index_embedding(index)
    return _index_specs[index]


def _attribute_mapping(engine: SearchEngine, index: str, keys: Sequence[str] = ()) -> AttributeMapping:
    """The attribute mapping of ``index``, kept until the next load or rebuild, at most ``ATTRIBUTE_CACHE_SECONDS``. A
    requested facet key the cache lacks triggers one re-read, since another worker process may have loaded products that
    added it. A chosen search key does not: most of the defaults are absent from most catalogues."""
    _fresh(index)
    types, text = _attribute_types.get(index), _text_keys.get(index)
    if (
        types is None
        or text is None
        or time.monotonic() - text[0] >= ATTRIBUTE_CACHE_SECONDS
        or any(key != "brand" and key not in types for key in keys)
    ):
        read = engine.attribute_mapping(index)
        types = _attribute_types[index] = dict(read.types)
        text = _text_keys[index] = (time.monotonic(), read.text_keys, read.current_text)
    return AttributeMapping(types=types, text_keys=text[1], current_text=text[2])


def _chosen_attributes(account: Account) -> tuple[str, ...]:
    """The keys the account wants searched, whether or not its catalogue has them."""
    chosen = account.searchable_attributes
    return DEFAULT_SEARCHABLE_ATTRIBUTES if chosen is None else chosen


def _needs_reindex(account: Account, mapping: AttributeMapping) -> list[str]:
    """Chosen text keys the index maps without the ``.text`` sub-field, so they are not searched yet."""
    return sorted(
        key for key in set(_chosen_attributes(account)) - mapping.text_keys if mapping.types.get(key) == "keyword"
    )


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
        engine = _engine()
        exists = engine.index_exists(account.product_index)
        count = engine.count(account.product_index) if exists else 0
        spec = _index_spec(engine, account.product_index) if exists else None
        mapping = _attribute_mapping(engine, account.product_index) if exists else AttributeMapping()
    except EngineError as exc:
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
        reindex_needed=exists and (
            not mapping.current_text
            or bool(_needs_reindex(account, mapping))
            or (wanted is not None and spec != wanted)
        ),
        rebuild_in_progress=rebuilds is not None and rebuilds.active(account.account_id) is not None,
        plan=account.plan,
    )


def _account_limit_key(request: Request) -> str:
    """Limiter key for key creation: the account, not the key, so a new key cannot start a fresh count. The route's
    auth dependency has already accepted the key; the raw key never enters the counter storage."""
    key = _store().authenticate_key(request.headers.get("x-api-key", ""))
    return f"account:{key.account.account_id}" if key else rate_limit.account_key(request)


@router.post("/v1/account/keys", response_model=KeyResponse, status_code=201)
@rate_limit.limit(rate_limit.key_create_limit_value, key_func=_account_limit_key)
def create_key(
    request: Request, body: CreateKeyRequest | None = Body(default=None), account: Account = Depends(require_account)
) -> KeyResponse:
    """Add a key, for example before rotating out an old one. With ``kind: public`` and ``allowed_origins`` it makes a
    browser key that can only search and send events."""
    if body is None or body.kind == "secret":
        if body is not None and body.allowed_origins is not None:
            raise HTTPException(status_code=422, detail="allowed_origins is only for public keys")
        created = _store().create_key(account.account_id)
    else:
        try:
            origins = public_keys.normalize_origins(body.allowed_origins or [])
            created = _store().create_public_key(account.account_id, origins)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
    return KeyResponse(
        account_id=account.account_id, name=account.name, api_key=created.api_key, key_hint=created.key_hint,
        kind=created.kind, allowed_origins=created.allowed_origins,
    )


@router.get("/v1/account/keys", response_model=KeyListResponse)
def list_keys(account: Account = Depends(require_account)) -> KeyListResponse:
    """The account's active keys (hint, kind, creation time, allowed origins). Never the keys themselves."""
    return KeyListResponse(keys=tuple(
        KeyInfoResponse(
            key_hint=k.key_hint, kind=k.kind, created_at=k.created_at, allowed_origins=k.allowed_origins
        )
        for k in _store().list_keys(account.account_id)
    ))


class DeleteAccountRequest(_Model):
    confirm: str


class DeleteAccountResponse(_Model):
    account_id: str
    deleted_indexes: int
    deleted_rows: dict[str, int]


@router.delete("/v1/account", response_model=DeleteAccountResponse)
def delete_account_route(
    body: DeleteAccountRequest | None = Body(default=None), account: Account = Depends(require_account)
) -> DeleteAccountResponse | JSONResponse:
    """Permanently delete the account: its products, rules, synonyms, rewrites, query log, keys and the account itself.
    The body must repeat the account ID. Not undoable."""
    if body is None or body.confirm != account.account_id:
        raise HTTPException(status_code=422, detail="confirm must equal the account ID")
    if rebuilds is None or storage is None:
        raise HTTPException(status_code=503, detail="Account deletion is not configured.")
    try:
        with _account_locks[account.account_id]:
            report = delete_account(
                account.account_id, purge=storage.purge_account, engine=_engine(), leases=rebuilds,
                lease_seconds=WRITE_LEASE_SECONDS,
            )
    except AccountBusy as busy:
        headers = {"Retry-After": "5"}
        if busy.job is not None:
            headers["X-Rebuild-Job"] = busy.job.job_id
        raise HTTPException(
            status_code=409, detail="The account is busy (a rebuild, write, sync batch or deletion is running); retry.",
            headers=headers,
        ) from None
    except EngineError as exc:
        raise _unavailable(exc) from None
    index = account.product_index
    _index_specs.pop(index, None)
    _forget_attributes(index)
    _cached_swap.pop(index, None)
    _account_locks.pop(account.account_id, None)
    return DeleteAccountResponse(
        account_id=report.account_id, deleted_indexes=len(report.indexes), deleted_rows=report.rows
    )


@router.delete("/v1/account/keys/{key_hint}", status_code=204)
def revoke_key(key_hint: str, account: Account = Depends(require_account)) -> Response:
    if not _store().revoke_key(account.account_id, key_hint):
        raise HTTPException(status_code=404, detail="No active key ends with that hint.")
    return Response(status_code=204)


def run_rebuild(job: RebuildJob, progress: Progress, before_swap: BeforeSwap) -> RebuildResult | None:
    """The work of a rebuild job, run by ``RebuildRunner`` with the account lease held. Errors fail the job."""
    if job.sync_id is not None:
        return _run_sync_commit(job, progress, before_swap)
    if syncs is not None:
        # Submitted just before a sync started: rebuilding would swap the live index under the sync.
        current = syncs.open_sync(job.account_id)
        ended = current is None or settle(current, syncs=syncs, rebuilds=rebuilds, engine=_engine())  # type: ignore[arg-type]
        if not ended:
            raise SyncRefused("a catalogue sync is open; commit or cancel it first")
    if _store().get(job.account_id) is None:  # the account was deleted meanwhile
        return None
    index = product_index_for(job.account_id)
    wanted = _spec(job.vector_profile)  # type: ignore[arg-type]
    if wanted is None and _engine().index_exists(index):
        wanted = _engine().index_embedding(index)  # no model: keep the index's own vectors, copied as they are
    try:
        return _engine().rebuild(
            index, wanted, embed=None if embedder is None else embedder.embed_documents, progress=progress,
            poll_seconds=REBUILD_POLL_SECONDS, before_swap=before_swap,
        )
    finally:
        _index_specs.pop(index, None)
        _forget_attributes(index)


def _run_sync_commit(job: RebuildJob, progress: Progress, before_swap: BeforeSwap) -> RebuildResult | None:
    account = _store().get(job.account_id)
    if syncs is None or account is None:
        return None
    index = account.product_index
    capped = usage is not None and account.plan == "free"
    try:
        return commit_sync(
            job.sync_id, job.account_id, syncs=syncs, rebuilds=rebuilds, engine=_engine(),  # type: ignore[arg-type]
            embed=None if embedder is None else embedder.embed_documents, usable=_usable,
            max_products=free_max_products if capped else 0, progress=progress, before_swap=before_swap,
        )
    finally:
        _index_specs.pop(index, None)
        _forget_attributes(index)


def clean_rebuild(job: RebuildJob) -> None:
    """Delete the account's indexes its searches do not use, for ``RebuildRunner``, with the account lease held."""
    engine = _engine()
    names = engine.unused_indexes(product_index_for(job.account_id), 0.0)
    current = None if syncs is None else syncs.open_sync(job.account_id)
    if current is not None:  # an open sync's staging index is in use, though no search reads it yet
        names = [name for name in names if name != current.index_name]
    for name in names:
        engine.delete_index(name)
    if names:
        logger.info("rebuild clean-up deleted %d unused indexes", len(names))


def _runner() -> RebuildRunner:
    if rebuild_runner is None or rebuilds is None:
        raise HTTPException(status_code=503, detail="Background rebuilds are not configured.")
    return rebuild_runner


def _rebuild_conflict(job: RebuildJob) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "detail": "A rebuild is already in progress for this account.",
            "job": _job_response(job).model_dump(mode="json"),
        },
    )


def _start_rebuild(account: Account, response: Response) -> ReindexResponse | JSONResponse:
    """Queue a rebuild for the account's profile: 202 with the job, or 409 with the job that is already active."""
    try:
        job = _runner().submit(account.account_id, account.vector_profile)
    except RebuildActive as active:
        return _rebuild_conflict(active.job)
    except LookupError:  # deleted since this request authenticated
        raise HTTPException(status_code=401, detail="A valid X-API-Key header is required.") from None
    response.status_code = 202
    return ReindexResponse(vector_profile=account.vector_profile, job=_job_response(job))


def _nothing_to_rebuild(account: Account, response: Response) -> ReindexResponse:
    response.status_code = 200
    return ReindexResponse(vector_profile=account.vector_profile, job=None)


@router.put(
    "/v1/account/vector-profile", response_model=ReindexResponse, status_code=202,
    responses={200: {"model": ReindexResponse}, 409: {"description": "A rebuild is already in progress."}},
)
def set_vector_profile(
    request: VectorProfileRequest, response: Response, account: Account = Depends(require_account)
) -> ReindexResponse | JSONResponse:
    """Change how the account's vectors are indexed, and start a background rebuild to match (202 with the job).
    Search keeps working on the old index until the new one is complete. Vectors are copied, not recomputed, when the
    model is unchanged. Answers 200 with no job when the index already matches, and 409, changing nothing, while a
    rebuild is running."""
    _runner()
    _refuse_during_sync(account)
    active = rebuilds.active(account.account_id)  # type: ignore[union-attr]
    if active is not None:
        return _rebuild_conflict(active)
    updated = _store().set_vector_profile(account.account_id, request.vector_profile)
    assert updated is not None
    try:
        exists = _engine().index_exists(updated.product_index)
        spec = _index_spec(_engine(), updated.product_index) if exists else None
    except EngineError as exc:
        raise _unavailable(exc) from None
    wanted = _spec(updated.vector_profile)
    if not exists or wanted is None or spec == wanted:
        return _nothing_to_rebuild(updated, response)
    return _start_rebuild(updated, response)


def _searchable_attributes(account: Account) -> SearchableAttributesResponse:
    """What the account chose, and what its catalogue holds. One aggregation request; only these two routes ask."""
    engine = _engine()
    index = account.product_index
    chosen = _chosen_attributes(account)
    mapping = AttributeMapping()
    products, stats = 0, {}
    try:
        if engine.index_exists(index):
            _forget_attributes(index)  # the merchant should see what was just loaded
            mapping = _attribute_mapping(engine, index)
            found = [key for key, kind in mapping.types.items() if kind == "keyword"]
            # Past the cap, defaults and chosen keys are described first, then by name.
            found.sort(key=lambda k: (k not in DEFAULT_SEARCHABLE_ATTRIBUTES, k not in chosen, k))
            products, stats = engine.attribute_stats(index, found[:MAX_DESCRIBED_ATTRIBUTES])
    except EngineError as exc:
        raise _unavailable(exc) from None
    active = sorted(mapping.text_keys.intersection(chosen))
    custom = account.searchable_attributes is not None
    return SearchableAttributesResponse(
        mode="custom" if custom else "default",
        keys=chosen if custom else tuple(sorted(k for k in chosen if mapping.types.get(k) == "keyword")),
        active=tuple(active),
        needs_reindex=tuple(_needs_reindex(account, mapping)),
        available=tuple(
            AvailableAttribute(
                key=key, default=key in DEFAULT_SEARCHABLE_ATTRIBUTES, active=key in active,
                products=used.products, values=used.values, examples=used.examples,
            )
            for key, used in sorted(
                stats.items(),
                key=lambda item: (item[0] not in DEFAULT_SEARCHABLE_ATTRIBUTES, -item[1].products, item[0]),
            )
        ),
        default_keys=DEFAULT_SEARCHABLE_ATTRIBUTES,
        products=products,
    )


@router.get("/v1/account/searchable-attributes", response_model=SearchableAttributesResponse)
def get_searchable_attributes(account: Account = Depends(require_account)) -> SearchableAttributesResponse:
    """The text attributes keyword search looks in, and those the catalogue has to choose from."""
    return _searchable_attributes(account)


@router.put("/v1/account/searchable-attributes", response_model=SearchableAttributesResponse)
def set_searchable_attributes(
    request: SearchableAttributesRequest, account: Account = Depends(require_account)
) -> SearchableAttributesResponse:
    """Choose the keys, or go back to the defaults with null. The next search uses them; a key the catalogue does not
    have yet is searched once it does."""
    updated = _store().set_searchable_attributes(account.account_id, request.keys)
    assert updated is not None
    return _searchable_attributes(updated)


@router.post(
    "/v1/catalog/reindex", response_model=ReindexResponse, status_code=202,
    responses={200: {"model": ReindexResponse}, 409: {"description": "A rebuild is in progress or a sync is open."}},
)
def reindex_catalog(response: Response, account: Account = Depends(require_account)) -> ReindexResponse | JSONResponse:
    """Start a background rebuild of the account's index for its profile and the configured model, for example after
    the model changed, or to search attributes of an older index. Without a model the index keeps the vectors it has,
    or stays keyword-only. 202 with the job; 200 with no job when there is no index."""
    _runner()
    _refuse_during_sync(account)
    try:
        exists = _engine().index_exists(account.product_index)
    except EngineError as exc:
        raise _unavailable(exc) from None
    if not exists:
        return _nothing_to_rebuild(account, response)
    return _start_rebuild(account, response)


@router.get("/v1/catalog/rebuilds", response_model=RebuildListResponse)
def list_rebuilds(
    limit: int = Query(default=10, ge=1, le=50), account: Account = Depends(require_account)
) -> RebuildListResponse:
    """The account's rebuild jobs, latest first (the last 50 are kept)."""
    _runner()
    return RebuildListResponse(
        jobs=tuple(_job_response(job) for job in rebuilds.list(account.account_id, limit))  # type: ignore[union-attr]
    )


@router.get("/v1/catalog/rebuilds/{job_id}", response_model=RebuildJobResponse)
def get_rebuild(job_id: str, account: Account = Depends(require_account)) -> RebuildJobResponse:
    _runner()
    job = rebuilds.get(account.account_id, job_id)  # type: ignore[union-attr]
    if job is None:
        raise HTTPException(status_code=404, detail="No rebuild with that ID.")
    return _job_response(job)


@router.post(
    "/v1/catalog/rebuilds/{job_id}/cancel", response_model=RebuildJobResponse,
    responses={
        202: {"model": RebuildJobResponse, "description": "The running job will stop; poll it until cancelled."},
        409: {"description": "The job is swapping in its index or has ended, so it cannot be cancelled."},
    },
)
def cancel_rebuild(
    job_id: str, response: Response, account: Account = Depends(require_account)
) -> RebuildJobResponse | JSONResponse:
    """Cancel a rebuild. 200 when it is cancelled (it had not started, or already was), 202 when it is running and will
    stop, 409 with the job when it is past cancelling. The old index stays in use."""
    job = _runner().cancel(account.account_id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="No rebuild with that ID.")
    if job.status == "cancelled":
        return _job_response(job)
    if job.status == "running" and job.cancel_requested:
        response.status_code = 202
        return _job_response(job)
    return JSONResponse(
        status_code=409,
        content={
            "detail": "This rebuild can no longer be cancelled.",
            "job": _job_response(job).model_dump(mode="json"),
        },
    )


@contextmanager
def _held_lease(
    account_id: str, key: str, purpose: LeasePurpose, ttl: float, *, busy: str,
    refuse_now: Callable[[], None] | None = None,
) -> Iterator[str]:
    """Hold the cross-process lease ``key`` of the account, waiting a few seconds for another holder before answering
    409 with ``busy``; yields the holder token. ``refuse_now`` may raise to answer without waiting."""
    leases = rebuilds
    assert leases is not None
    holder = new_holder()
    waited = 0.0
    while not leases.acquire(key, holder, purpose, ttl):
        if refuse_now is not None:
            refuse_now()
        if waited >= WRITE_WAIT_SECONDS:
            raise HTTPException(status_code=409, detail=busy, headers={"Retry-After": "1"})
        time.sleep(WRITE_POLL_SECONDS)
        waited += WRITE_POLL_SECONDS
    try:
        # The wait may have spanned a deletion of this account: writing now would recreate its index.
        if _store().get(account_id) is None:
            raise HTTPException(status_code=401, detail="A valid X-API-Key header is required.")
        yield holder
    finally:
        leases.release(key, holder)


@contextmanager
def _write_lease(account_id: str) -> Iterator[None]:
    """Hold the account's lease for a load or delete. A rebuild holding it means 409 at once; another process's write
    is waited for. The caller already holds this process's account lock."""
    leases = rebuilds
    if leases is None:
        yield
        return

    def refuse_rebuild() -> None:
        if leases.holder_purpose(account_id) != "rebuild":
            return
        headers = {"Retry-After": "5"}
        job = leases.active(account_id)
        if job is not None:
            headers["X-Rebuild-Job"] = job.job_id
        raise HTTPException(
            status_code=409, detail="A rebuild is in progress for this account; retry after it finishes.",
            headers=headers,
        )

    with _held_lease(
        account_id, account_id, "write", WRITE_LEASE_SECONDS,
        busy="Another write to this account is in progress; retry.", refuse_now=refuse_rebuild,
    ):
        yield


@contextmanager
def _sync_lease(account_id: str) -> Iterator[str]:
    """Hold the sync's own lease, so no two requests change a staging index at once and writes are not held up."""
    with _held_lease(
        account_id, sync_lease_key(account_id), "sync", SYNC_LEASE_SECONDS,
        busy="Another batch of this sync is in progress; retry.",
    ) as holder:
        yield holder


def _record_writes(account_id: str, changes: Sequence[Change]) -> None:
    """Note a successful direct write for an open sync, under the account lease and before answering. A failure is a
    503, so the caller sends the write again (writes are idempotent); otherwise the commit would undo it."""
    if syncs is None or not changes:
        return
    try:
        current = syncs.open_sync(account_id)
        if current is not None:
            syncs.record(account_id, current.sync_id, changes)
    except Exception as exc:  # noqa: BLE001 - whatever the database raised, the caller must retry
        logger.warning("a write was not recorded for the open sync: %s", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="The write was applied but not recorded for the open sync; send it again."
        ) from None


@router.put("/v1/catalog/products", response_model=LoadResponse)
def load_catalog_products(
    batch: ProductBatch, account: Account = Depends(require_account)
) -> LoadResponse | JSONResponse:
    """Add or replace products by ``product_id`` (up to 1000 per request). Re-sending a product updates it."""
    engine = _engine()
    with _account_locks[account.account_id], _write_lease(account.account_id):
        try:
            exists = engine.index_exists(account.product_index)
            refused = _product_quota(account, engine, exists, batch)
            if refused is not None:
                return refused
            if not exists:
                engine.create_index(account.product_index, _spec(account.vector_profile))
                _index_specs.pop(account.product_index, None)
            else:
                engine.ensure_attribute_fields(account.product_index)  # an index from before attributes
            vectors = _usable(_index_spec(engine, account.product_index))
            evidence = engine.load_products(
                account.product_index, batch.products,
                embed=embedder.embed_documents if vectors else None,  # type: ignore[union-attr]
            )
        except (EngineError, EmbeddingError) as exc:
            raise _unavailable(exc) from None
        finally:
            _forget_attributes(account.product_index)  # the load may have added attribute keys
        taken = Counter(product.product_id for product in batch.products) - Counter(evidence.failed)
        _record_writes(account.account_id, [Change(product_id, "full") for product_id in taken])
    return LoadResponse(
        received=evidence.received, accepted=evidence.accepted, failed=evidence.failed, vectors=vectors
    )


@router.patch("/v1/catalog/products", response_model=UpdateResponse)
def update_catalog_products(
    batch: ProductUpdateBatch, account: Account = Depends(require_account)
) -> UpdateResponse:
    """Change some attributes, such as price and stock, of up to 1000 existing products. The rest of each product
    stays as it is, and nothing is embedded again."""
    engine = _engine()
    ids = tuple(update.product_id for update in batch.updates)
    with _account_locks[account.account_id], _write_lease(account.account_id):
        try:
            if not engine.index_exists(account.product_index):
                return UpdateResponse(received=len(ids), accepted=0, not_found=ids, failed=())
            engine.ensure_attribute_fields(account.product_index)  # an index from before attributes
            evidence = engine.update_attributes(
                account.product_index,
                [
                    AttributeUpdate(
                        product_id=update.product_id,
                        set={key: value for key, value in update.attributes.items() if value is not None},
                        remove=tuple(key for key, value in update.attributes.items() if value is None),
                    )
                    for update in batch.updates
                ],
                max_attributes=MAX_ATTRIBUTES,
            )
        except EngineError as exc:
            raise _unavailable(exc) from None
        finally:
            _forget_attributes(account.product_index)  # the update may have added attribute keys
        unchanged = {*evidence.not_found, *(product_id for product_id, _ in evidence.failed)}
        _record_writes(account.account_id, [
            Change(update.product_id, "keys", tuple(sorted(update.attributes)))
            for update in batch.updates if update.product_id not in unchanged
        ])
    return UpdateResponse(
        received=len(ids), accepted=evidence.accepted, not_found=evidence.not_found,
        failed=tuple(RefusedUpdate(product_id=product_id, reason=reason) for product_id, reason in evidence.failed),
    )


@router.post("/v1/catalog/products/delete", response_model=DeleteResponse)
def delete_catalog_products(
    batch: ProductDeleteBatch, account: Account = Depends(require_account)
) -> DeleteResponse:
    """Delete up to 1000 products by ID. IDs the catalogue does not hold are listed, not an error."""
    ids = batch.product_ids
    with _account_locks[account.account_id], _write_lease(account.account_id):
        try:
            engine = _engine()
            if engine.index_exists(account.product_index):
                missing = tuple(engine.delete_products(account.product_index, ids))
            else:
                missing = ids
        except EngineError as exc:
            raise _unavailable(exc) from None
        # Every requested ID, found or not: a sync may hold one the live index does not.
        _record_writes(account.account_id, [Change(product_id, "full") for product_id in ids])
    return DeleteResponse(received=len(ids), deleted=len(ids) - len(missing), not_found=missing)


@router.delete("/v1/catalog/products/{product_id}", status_code=204)
def delete_catalog_product(product_id: str, account: Account = Depends(require_account)) -> Response:
    with _account_locks[account.account_id], _write_lease(account.account_id):
        try:
            engine = _engine()
            found = engine.index_exists(account.product_index) and engine.delete_product(
                account.product_index, product_id
            )
        except EngineError as exc:
            raise _unavailable(exc) from None
        _record_writes(account.account_id, [Change(product_id, "full")])
    if not found:
        raise HTTPException(status_code=404, detail="No product with that ID.")
    return Response(status_code=204)


class CommitRequest(_Model):
    confirm_large_removal: bool = Field(
        default=False, description="Commit even if more than 20% of the live products would be removed."
    )


class SyncProblemResponse(_Model):
    code: str
    detail: str
    would_remove: int | None
    live_products: int | None


class SyncResultResponse(_Model):
    products: int = Field(description="Products in the catalogue after the swap.")
    removed: int = Field(description="Live products the sync did not have.")
    kept_live: int = Field(description="Products the sync refused that kept their live version.")
    changes_applied: int = Field(description="Products written to directly during the sync and carried over.")
    changes_refused: int = Field(description="Carried-over writes the new index refused (another attribute type).")


class SyncResponse(_Model):
    sync_id: str
    status: Literal["open", "committing", "succeeded", "cancelled", "expired"]
    products: int | None = Field(description="Products received while open; the final count once succeeded.")
    created_at: datetime
    last_activity_at: datetime
    finished_at: datetime | None
    job: RebuildJobResponse | None = Field(description="The job of the latest commit, if any.")
    problem: SyncProblemResponse | None = Field(description="Why the latest commit attempt stopped.")
    result: SyncResultResponse | None


class SyncListResponse(_Model):
    syncs: tuple[SyncResponse, ...]


def _syncs() -> SyncStore:
    _runner()
    if syncs is None:
        raise HTTPException(status_code=503, detail="Catalogue syncs are not configured.")
    return syncs


def _committing(sync: Sync, job: RebuildJob | None) -> bool:
    return sync.status == "open" and job is not None and job.active


def _current(account_id: str, sync_id: str) -> tuple[Sync, RebuildJob | None]:
    """The sync and its latest commit job. A dead process's job is ended first, and a sync whose commit had swapped
    before its process died is recorded as succeeded. 404 for an ID that is not the account's."""
    store, runner = _syncs(), _runner()
    assert rebuilds is not None
    sync = store.get(account_id, sync_id)
    if sync is None:
        raise HTTPException(status_code=404, detail="No sync with that ID.")
    rebuilds.fail_stale(runner.stale_after, account_id)
    job = rebuilds.latest_for_sync(account_id, sync_id)
    if sync.status == "open" and not _committing(sync, job):
        try:
            if settle(sync, syncs=store, rebuilds=rebuilds, engine=_engine()):
                job = rebuilds.latest_for_sync(account_id, sync_id)
        except EngineError as exc:
            raise _unavailable(exc) from None
    # Read the sync again, after the job: a commit that has just ended recorded the sync first.
    return store.get(account_id, sync_id) or sync, job


def _sync_view(sync: Sync, job: RebuildJob | None) -> SyncResponse:
    status = "committing" if _committing(sync, job) else sync.status
    products = None
    if status == "succeeded" and sync.result is not None:
        products = sync.result.products
    elif status == "open":
        try:
            engine = _engine()
            products = engine.count(sync.index_name) if engine.index_exists(sync.index_name) else 0
        except EngineError as exc:
            raise _unavailable(exc) from None
    problem = sync.problem
    result = sync.result if status == "succeeded" else None
    return SyncResponse(
        sync_id=sync.sync_id, status=status, products=products, created_at=sync.created_at,
        last_activity_at=sync.last_activity_at, finished_at=sync.finished_at,
        job=None if job is None else _job_response(job),
        problem=None if problem is None else SyncProblemResponse(**vars(problem)),
        result=None if result is None else SyncResultResponse(**vars(result)),
    )


def _require_open(account_id: str, sync_id: str) -> Sync:
    """The sync, if it can take batches or be committed or cancelled now; else 409."""
    sync, job = _current(account_id, sync_id)
    if _committing(sync, job):
        assert job is not None
        raise HTTPException(
            status_code=409,
            detail=f"The sync is being committed. To stop it, cancel the job: "
            f"POST /v1/catalog/rebuilds/{job.job_id}/cancel.",
        )
    if sync.status != "open":
        raise HTTPException(status_code=409, detail=f"The sync is {sync.status}.")
    return sync


def _refuse_during_sync(account: Account) -> None:
    """A rebuild would swap the live index under an open sync: 409, changing nothing."""
    current = None if syncs is None else syncs.open_sync(account.account_id)
    if current is None:
        return
    sync, _ = _current(account.account_id, current.sync_id)
    if sync.status == "open":
        raise HTTPException(
            status_code=409,
            detail=f"A catalogue sync is open ({sync.sync_id}); commit or cancel it before rebuilding the index.",
        )


def _sync_open_conflict(sync: Sync) -> JSONResponse:
    assert rebuilds is not None
    return JSONResponse(
        status_code=409,
        content={
            "detail": "A sync is already open for this account.",
            "sync": _sync_view(sync, rebuilds.latest_for_sync(sync.account_id, sync.sync_id)).model_dump(mode="json"),
        },
    )


def _new_sync(account: Account) -> Sync | JSONResponse:
    """Create the staging index and its sync, with the account lease held."""
    store, engine = _syncs(), _engine()
    name = engine.create_staging_index(account.product_index, _spec(account.vector_profile))
    try:
        return store.create(account.account_id, name)
    except SyncOpen as open_:  # another process started one meanwhile
        engine.delete_index(name)
        return _sync_open_conflict(open_.sync)
    except LookupError:  # deleted since this request authenticated
        engine.delete_index(name)
        raise HTTPException(status_code=401, detail="A valid X-API-Key header is required.") from None


@router.post(
    "/v1/catalog/syncs", response_model=SyncResponse, status_code=201,
    responses={409: {"description": "A sync is already open, or a rebuild is in progress."}},
)
def start_sync(account: Account = Depends(require_account)) -> SyncResponse | JSONResponse:
    """Start a full catalogue sync: an empty second index that batches fill. One per account; an open one idle for 24
    hours is expired and replaced."""
    store, runner = _syncs(), _runner()
    assert rebuilds is not None
    account_id = account.account_id
    with _account_locks[account_id]:
        rebuilds.fail_stale(runner.stale_after, account_id)
        current = store.open_sync(account_id)
        if current is not None:
            current, job = _current(account_id, current.sync_id)
            if current.status == "open" and (_committing(current, job) or current.idle_seconds <= IDLE_EXPIRY_SECONDS):
                return _sync_open_conflict(current)
        active = rebuilds.active(account_id)
        if active is not None and active.sync_id is None:
            return _rebuild_conflict(active)
        with _write_lease(account_id):
            try:
                expire_if_idle(account_id, syncs=store, rebuilds=rebuilds, engine=_engine())
                current = store.open_sync(account_id)
                if current is not None:  # a batch or commit arrived, so it is not idle after all
                    return _sync_open_conflict(current)
                created = _new_sync(account)
            except EngineError as exc:
                raise _unavailable(exc) from None
    return created if isinstance(created, JSONResponse) else _sync_view(created, None)


def _batch_embedder(
    account: Account, batch: ProductBatch, spec: EmbeddingSpec | None, holder: str
) -> DocumentEmbedder:
    """Copies the live vector of a product whose text has not changed; only the rest call the model. Renews the sync
    lease after the model, which can be slow, and stops before writing if it was lost."""
    engine = _engine()
    stored = []
    try:
        if engine.index_exists(account.product_index):
            live = _index_spec(engine, account.product_index)
            if live is not None and live.same_model(spec):
                ids = [product.product_id for product in batch.products]
                stored = list(engine.stored_products(account.product_index, ids).values())
    except (EngineError, ValueError) as exc:  # a copy is only a saving: embed instead
        logger.warning("live vectors not read for a sync batch: %s", type(exc).__name__)

    def embed(texts: list[str]):  # type: ignore[no-untyped-def]
        vectors = embedder.embed_documents(texts)  # type: ignore[union-attr]
        assert rebuilds is not None
        if not rebuilds.renew(sync_lease_key(account.account_id), holder, SYNC_LEASE_SECONDS):
            raise HTTPException(status_code=409, detail="The batch took too long; send it again.")
        return vectors

    return reusing_embedder(embed, stored)


def _load_staging(account: Account, sync: Sync, batch: ProductBatch, holder: str) -> LoadResponse | JSONResponse:
    store, engine, staging = _syncs(), _engine(), sync.index_name
    missing = HTTPException(status_code=409, detail="The sync's index is gone; cancel this sync and start again.")
    try:
        if not engine.index_exists(staging):
            raise missing
        refused = _product_quota(account, engine, True, batch, index=staging)
        if refused is not None:
            return refused
        spec = engine.index_embedding(staging)
        vectors = _usable(spec)
        evidence = engine.load_products(
            staging, batch.products,
            embed=_batch_embedder(account, batch, spec, holder) if vectors else None, create=False,
        )
    except IndexMissing:
        raise missing from None
    except (EngineError, EmbeddingError) as exc:
        raise _unavailable(exc) from None
    taken = Counter(product.product_id for product in batch.products) - Counter(evidence.failed)
    store.record(
        account.account_id, sync.sync_id,
        [Change(product_id, "keep") for product_id in set(evidence.failed) - set(taken)],
    )
    store.accepted(sync.sync_id, list(taken))
    store.touch(sync.sync_id)
    return LoadResponse(
        received=evidence.received, accepted=evidence.accepted, failed=evidence.failed, vectors=vectors
    )


@router.put("/v1/catalog/syncs/{sync_id}/products", response_model=LoadResponse)
def load_sync_products(
    sync_id: str, batch: ProductBatch, account: Account = Depends(require_account)
) -> LoadResponse | JSONResponse:
    """Add up to 1000 products to the sync. Shoppers do not see them until the sync is committed."""
    _require_open(account.account_id, sync_id)
    with _sync_lease(account.account_id) as holder:
        sync = _require_open(account.account_id, sync_id)
        _syncs().touch(sync_id)
        return _load_staging(account, sync, batch, holder)


@router.post(
    "/v1/catalog/syncs/{sync_id}/commit", response_model=SyncResponse, status_code=202,
    responses={409: {"description": "The sync is not open or holds no products, or a rebuild is in progress."}},
)
def commit_catalog_sync(
    sync_id: str, body: CommitRequest | None = Body(default=None), account: Account = Depends(require_account)
) -> SyncResponse | JSONResponse:
    """Start the background job that swaps the sync in. Poll the sync until it has succeeded, or is open again with a
    ``problem`` or a failed job."""
    store, runner = _syncs(), _runner()
    account_id = account.account_id
    _require_open(account_id, sync_id)
    job: RebuildJob | None = None
    try:
        with _sync_lease(account_id):
            sync = _require_open(account_id, sync_id)
            try:
                engine = _engine()
                held = engine.count(sync.index_name) if engine.index_exists(sync.index_name) else 0
            except EngineError as exc:
                raise _unavailable(exc) from None
            if not held:
                raise HTTPException(status_code=409, detail="the sync holds no products")
            store.start_commit(sync_id, body is not None and body.confirm_large_removal)
            try:
                job = runner.queue(account_id, account.vector_profile, sync_id=sync_id)
            except RebuildActive as active:
                return _rebuild_conflict(active.job)
            except LookupError:  # deleted since this request authenticated
                raise HTTPException(status_code=401, detail="A valid X-API-Key header is required.") from None
            view = _sync_view(store.get(account_id, sync_id) or sync, job)
    finally:
        if job is not None:
            runner.start(job)  # only now: the job takes the sync lease
    return view


@router.post(
    "/v1/catalog/syncs/{sync_id}/cancel", response_model=SyncResponse,
    responses={409: {"description": "The sync is being committed, or has succeeded or expired."}},
)
def cancel_sync(sync_id: str, account: Account = Depends(require_account)) -> SyncResponse:
    """Drop the sync and its index; the live catalogue is not touched. Cancelling a cancelled sync changes nothing."""
    account_id = account.account_id
    sync, job = _current(account_id, sync_id)
    if sync.status != "cancelled":
        _require_open(account_id, sync_id)
        with _sync_lease(account_id):
            sync, job = _current(account_id, sync_id)
            if sync.status != "cancelled":
                sync = _require_open(account_id, sync_id)
                try:
                    discard_staging(sync, _engine())
                except EngineError as exc:
                    raise _unavailable(exc) from None
                _syncs().finish(sync_id, "cancelled")
                sync, job = _current(account_id, sync_id)
    return _sync_view(sync, job)


@router.get("/v1/catalog/syncs", response_model=SyncListResponse)
def list_syncs(
    limit: int = Query(default=10, ge=1, le=50), account: Account = Depends(require_account)
) -> SyncListResponse:
    """The account's syncs, latest first (the last 50 are kept)."""
    store = _syncs()
    assert rebuilds is not None
    account_id = account.account_id
    current = store.open_sync(account_id)
    if current is not None:
        _current(account_id, current.sync_id)  # ends a dead commit first
    return SyncListResponse(syncs=tuple(
        _sync_view(sync, rebuilds.latest_for_sync(account_id, sync.sync_id))
        for sync in store.list(account_id, limit)
    ))


@router.get("/v1/catalog/syncs/{sync_id}", response_model=SyncResponse)
def get_sync(sync_id: str, account: Account = Depends(require_account)) -> SyncResponse:
    return _sync_view(*_current(account.account_id, sync_id))


def _search_quota(account: Account) -> JSONResponse | None:
    """Count this search; a refusal (the free plan's monthly cap is reached) when it must not run, else None."""
    if usage is None:
        return None
    capped = account.plan == "free" and free_max_searches_per_month > 0
    if usage.record_search(account.account_id, free_max_searches_per_month if capped else 0):
        return None
    return _quota_exceeded(account)


def _quota_exceeded(account: Account) -> JSONResponse:
    assert usage is not None
    return JSONResponse(
        status_code=429,
        content={
            "detail": "The monthly search limit for this plan is reached; it resets at the start of next month (UTC).",
            "code": "quota_exceeded",
            "limit": free_max_searches_per_month,
            "resets_at": usage.get(account.account_id).resets_at.isoformat(),
        },
    )


def _suggest_refused(account: Account) -> JSONResponse | None:
    """Suggestions are not counted as searches, but a free account whose monthly search cap is reached gets the same
    refusal as a search. Read-only; if the counter cannot be read the request is allowed."""
    if usage is None or account.plan != "free" or free_max_searches_per_month <= 0:
        return None
    try:
        reached = usage.get(account.account_id).searches >= free_max_searches_per_month
    except Exception as exc:  # noqa: BLE001 - a counter failure must not take autocomplete down
        logger.warning("suggest quota not read: %s", type(exc).__name__)
        return None
    return _quota_exceeded(account) if reached else None


def _completions(account: Account, typed: str, limit: int, now: datetime) -> tuple[list[str], tuple[str, ...]]:
    """Mined query completions (none when the set is older than ``suggestion_max_age_days``), and the product IDs
    the enabled rules matching ``typed`` hide."""
    if merchandising is None:
        return [], ()
    stored, mined_at = merchandising.list_suggestions(account.account_id)
    completions: list[str] = []
    if stored and mined_at is not None and now - mined_at <= timedelta(days=suggestion_max_age_days):
        terms = [block.term for block in merchandising.list_suggestion_blocks(account.account_id)]
        completions = complete(stored, typed, merchandising.list_synonyms(account.account_id), limit, terms)
    hidden = {
        product_id for rule in matching_rules(merchandising.list_rules(account.account_id), typed, now)
        for product_id in rule.hide
    }
    return completions, tuple(sorted(hidden))


@router.post("/v1/catalog/suggest", response_model=SuggestResponse)
@public_keys.public_key_allowed
def suggest_catalog(
    body: SuggestRequest, account: Account = Depends(require_search_account)
) -> SuggestResponse | JSONResponse:
    """Autocomplete for the text typed so far: popular queries of this account, brands, categories and products.
    Not logged and not counted as a search."""
    refused = _suggest_refused(account)
    if refused is not None:
        return refused
    typed = normalize_query(body.query)
    now = datetime.now(timezone.utc)
    completions, hidden = _completions(account, typed, body.limit, now)
    page = None
    if lookups_allowed(typed):
        with search_slots:
            engine = _engine()
            try:
                if engine.index_exists(account.product_index):
                    types = _attribute_mapping(engine, account.product_index, ["category"]).types
                    category = types.get("category") == "keyword"
                    page = engine.suggest(
                        account.product_index, typed, size=body.limit, locale=body.locale, hidden=hidden,
                        category=category,
                    )
            except EngineError as exc:
                raise _unavailable(exc) from None
    return suggestion_response(typed, body.limit, completions, page)


def _new_product_count(engine: SearchEngine, index: str, product_ids: Sequence[str]) -> int:
    """How many of the distinct ``product_ids`` the index does not hold yet (ID lookup only, no documents)."""
    distinct = list(dict.fromkeys(product_ids))
    return len(set(distinct) - engine.existing_product_ids(index, distinct))


def _product_quota(
    account: Account, engine: SearchEngine, exists: bool, batch: ProductBatch, index: str | None = None
) -> JSONResponse | None:
    """A refusal when loading ``batch`` would take a free account past its product cap, else None. Re-sending a
    product the index already holds is an update and does not count. Nothing has been written when this runs."""
    if usage is None or account.plan != "free" or free_max_products <= 0:
        return None
    index = index or account.product_index  # a sync counts its staging index
    incoming = [product.product_id for product in batch.products]
    held = engine.count(index) if exists else 0
    added = _new_product_count(engine, index, incoming) if exists else len(set(incoming))
    if held + added <= free_max_products:
        return None
    return JSONResponse(
        status_code=409,
        content={
            "detail": f"This load would take the account past the free plan's limit of {free_max_products} products.",
            "code": "quota_exceeded",
            "limit": free_max_products,
        },
    )


@router.post("/v1/catalog/search", response_model=ProductSearchResponse)
@public_keys.public_key_allowed
def search_catalog(
    request: ProductSearchRequest, account: Account = Depends(require_search_account)
) -> ProductSearchResponse | JSONResponse:
    refused = _search_quota(account)
    if refused is not None:
        return refused
    started = time.perf_counter()
    return _logged(account, request, run_search(account, request, interpret=True), started)


def run_search(
    account: Account, request: ProductSearchRequest, *, merchandise: bool = True, rewrite: bool = True,
    engine: SearchEngine | None = None, interpret: bool = False,
) -> ProductSearchResponse:
    """Search the account's catalogue, with its synonyms and rules unless ``merchandise`` is False, and without
    approved rewrites when ``rewrite`` is False (query completions are checked that way). ``engine`` replaces the
    shared engine (the background jobs use their own, with a shorter timeout). ``interpret`` reads a
    price limit as a filter and fixes misspelled words first, for a shopper's search; the jobs must see what the text
    itself finds.

    When the query finds nothing and the account has an approved rewrite for it, the rewrite is searched instead
    (same filters, locale and paging), once. No model runs here: rewrites are proposed offline and approved by a person.
    """
    typed, limit = request.query, None
    with search_slots if engine is None else nullcontext():  # a job never holds up a shopper
        if interpret:
            request, limit = _read_price_limit(account, request, engine or _engine())
        response = _search_text(
            account, request, merchandise=merchandise, rewrite=rewrite, engine=engine, correct=interpret, typed=typed
        )
    return response if limit is None or response.error is not None else response.model_copy(update={"price_limit": limit})


def _read_price_limit(
    account: Account, request: ProductSearchRequest, engine: SearchEngine
) -> tuple[ProductSearchRequest, RangeFilter | None]:
    """The request with a price limit in its text turned into a filter, and that filter; unchanged when there is no
    limit or the catalogue has no numeric price. A price filter in the request wins, and the words still go."""
    found = price_limit(request.query) if request.read_price_limits else None
    if found is None or _has_rewrite(account, request.query):
        return request, None
    try:
        if not engine.index_exists(account.product_index):
            return request, None
        numeric = _attribute_mapping(engine, account.product_index, (PRICE,)).types.get(PRICE) == "double"
    except EngineError as exc:
        raise _unavailable(exc) from None
    if not numeric:
        return request, None
    limit = None if PRICE in request.filters else RangeFilter(**found.bounds)
    filters = request.filters if limit is None else {**request.filters, PRICE: limit}
    return request.model_copy(update={"query": found.query, "filters": filters}), limit


def _search_text(
    account: Account, request: ProductSearchRequest, *, merchandise: bool, rewrite: bool,
    engine: SearchEngine | None, correct: bool, typed: str,
) -> ProductSearchResponse:
    response = _search_once(
        account, request, merchandise=merchandise, engine=engine, correct=correct, typed=typed
    )
    if not (merchandise and rewrite) or merchandising is None or response.error is not None or response.total_matches != 0:
        return response
    approved = merchandising.approved_rewrite(account.account_id, request.query)
    if approved is None:
        return response
    rescued = _search_once(
        account, request.model_copy(update={"query": approved.rewrite}), merchandise=True, engine=engine,
        typed=approved.rewrite,
    )
    if rescued.error is not None or rescued.total_matches == 0:
        return response
    return rescued.model_copy(update={"rewritten_query": approved.rewrite})


def _has_rewrite(account: Account, query: str) -> bool:
    """A person already decided what this exact query should search for."""
    return merchandising is not None and merchandising.approved_rewrite(account.account_id, query) is not None


def _merchant_words(account: Account) -> frozenset[str]:
    """Words the merchant's synonyms and rules name: known to them even if no product holds them."""
    if merchandising is None:
        return frozenset()
    phrases = [rule.condition.query or "" for rule in merchandising.list_rules(account.account_id)]
    for entry in merchandising.list_synonyms(account.account_id):
        phrases += [*entry.terms, entry.input or ""]
    return frozenset(words(" ".join(phrases)))


def _search_once(
    account: Account, request: ProductSearchRequest, *, merchandise: bool, engine: SearchEngine | None = None,
    correct: bool = False, typed: str,
) -> ProductSearchResponse:
    """``typed`` is the query before a price limit was taken out: a rule may name those words."""
    engine = engine or _engine()
    corrected: str | None = None
    try:
        if not engine.index_exists(account.product_index):
            return ProductSearchResponse(page=request.page, page_size=request.page_size)
        spec = _index_spec(engine, account.product_index)
        chosen = _chosen_attributes(account)
        mapping = (
            _attribute_mapping(engine, account.product_index, request.facets)
            if request.facets or chosen else AttributeMapping()
        )
        searchable = tuple(sorted(mapping.text_keys.intersection(chosen)))
        if correct and request.correct_spelling and not _has_rewrite(account, request.query):
            try:
                corrected = engine.correct(
                    account.product_index, request.query, locale=request.locale, searchable=searchable,
                    keep=_merchant_words(account),
                )
            except EngineError as exc:  # the search itself may still work
                logger.warning("spelling check failed, searching as typed: %s", type(exc).__name__)
            if corrected is not None:  # synonyms, rules and the embedding all see the corrected text
                request = request.model_copy(update={"query": corrected})
    except EngineError as exc:
        raise _unavailable(exc) from None
    variants: tuple[str, ...] = ()
    rules: list = []  # type: ignore[type-arg]
    if merchandise and merchandising is not None:
        variants = expand(request.query, merchandising.list_synonyms(account.account_id))
        rules = matching_rules(
            merchandising.list_rules(account.account_id), request.query, datetime.now(timezone.utc),
            typed=typed,
        )

    def fetch(product_ids: list[str]):  # type: ignore[no-untyped-def]
        return engine.fetch_products(
            account.product_index, product_ids, request.locale, request.filter_map()
        )

    usable = _usable(spec)
    response = ProductSearchService(
        engine,
        account.product_index,
        embedder=embedder if usable else None,
        vector_weight=vector_weight,
        cjk_vector_weight=cjk_vector_weight,
        vector_profile=spec.profile if usable and spec else DEFAULT_VECTOR_PROFILE,
        variants=variants,
        attribute_types=mapping.types,
        fold_facets=mapping.current_text,
        searchable=searchable,
        rerank=(lambda hits: apply_rules(hits, rules, fetch)) if rules else None,
        hidden=tuple(sorted(hidden_products(rules))),
        pinned=tuple(pinned_positions(rules).values()),
    ).search(request)
    if response.error is not None:
        return response
    return response.model_copy(
        update={
            "applied_rules": tuple(rule.rule_id for rule in rules), "expanded_queries": variants,
            "corrected_query": corrected,
        }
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
        page_size=request.page_size,
        latency_ms=(time.perf_counter() - started) * 1000,
    )
    if writer is not None:
        if not writer.submit_search(event):
            return response
        return response.model_copy(update={"query_id": event.query_id})
    try:
        query_log.record(event)
    except Exception as exc:  # noqa: BLE001 - analytics must never break search
        logger.warning("search was not logged: %s", type(exc).__name__)
        return response
    return response.model_copy(update={"query_id": event.query_id})


class LimitsResponse(_Model):
    max_products: int | None = Field(description="Products the account may hold; null when unlimited.")
    max_searches_per_month: int | None = Field(description="Searches per calendar month (UTC); null when unlimited.")


class UsageResponse(_Model):
    plan: Plan
    month: str = Field(description="The calendar month (UTC) the counters cover, as YYYY-MM.")
    searches: int
    events: int
    products: int = Field(description="Products in the account's index right now.")
    limits: LimitsResponse
    resets_at: datetime = Field(description="When the monthly counters restart: the start of next month, UTC.")


@router.get("/v1/usage", response_model=UsageResponse)
def get_usage(account: Account = Depends(require_account)) -> UsageResponse:
    if usage is None:
        raise HTTPException(status_code=503, detail="Usage metering is not enabled.")
    try:
        engine = _engine()
        count = engine.count(account.product_index) if engine.index_exists(account.product_index) else 0
    except EngineError as exc:
        raise _unavailable(exc) from None
    snapshot = usage.get(account.account_id)
    capped = account.plan == "free"
    return UsageResponse(
        plan=account.plan, month=snapshot.month, searches=snapshot.searches, events=snapshot.events, products=count,
        limits=LimitsResponse(
            max_products=free_max_products if capped and free_max_products > 0 else None,
            max_searches_per_month=(
                free_max_searches_per_month if capped and free_max_searches_per_month > 0 else None
            ),
        ),
        resets_at=snapshot.resets_at,
    )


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
    clicked_searches: int = Field(default=0, description="First-page searches with at least one click event.")
    click_through_rate: float = Field(default=0.0, description="clicked_searches divided by searches.")
    add_to_cart_searches: int = Field(default=0, description="First-page searches with an add_to_cart event.")
    purchase_searches: int = Field(default=0, description="First-page searches with a purchase event.")
    conversion_rate: float = Field(default=0.0, description="purchase_searches divided by searches.")
    mean_click_position: float | None = Field(
        default=None, description="Average rank (1 is first) of clicked products; null with no clicks."
    )
    rescued_clicked_searches: int = Field(
        default=0, description="Rescued searches (answered by an approved rewrite) with at least one click."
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
        clicked_searches=summary.clicked_searches, click_through_rate=summary.click_through_rate,
        add_to_cart_searches=summary.add_to_cart_searches, purchase_searches=summary.purchase_searches,
        conversion_rate=summary.conversion_rate, mean_click_position=summary.mean_click_position,
        rescued_clicked_searches=summary.rescued_clicked_searches,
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


class EngagementResponse(_Model):
    query: str
    searches: int
    clicked_searches: int
    click_through_rate: float


class EngagementListResponse(_Model):
    days: int
    min_searches: int
    queries: tuple[EngagementResponse, ...]


@router.get("/v1/analytics/low-engagement-queries", response_model=EngagementListResponse)
def analytics_low_engagement_queries(
    days: int = _DAYS,
    limit: int = _LIMIT,
    min_searches: int = Query(default=5, ge=1, le=1000),
    account: Account = Depends(require_account),
) -> EngagementListResponse:
    """Queries that return results but are rarely clicked, lowest click-through first: candidates for ranking work."""
    rows: list[EngagementCount] = _log().low_engagement_queries(account.account_id, _since(days), limit, min_searches)
    return EngagementListResponse(
        days=days, min_searches=min_searches,
        queries=tuple(
            EngagementResponse(
                query=row.query, searches=row.searches, clicked_searches=row.clicked_searches,
                click_through_rate=row.click_through_rate,
            )
            for row in rows
        ),
    )


@router.get("/v1/analytics/ubi-export")
def analytics_ubi_export(
    kind: Literal["queries", "events"],
    days: int = _DAYS,
    limit: int = Query(default=10000, ge=1, le=100000),
    account: Account = Depends(require_account),
) -> Response:
    """Searches or events as OpenSearch User Behavior Insights 1.3.0 objects, one JSON object per line, newest last."""
    log = _log()
    since = _since(days)
    rows = (
        log.export_queries(account.account_id, since, limit)
        if kind == "queries"
        else log.export_events(account.account_id, since, limit)
    )
    body = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    return Response(content=body, media_type="application/x-ndjson")


class _Open(BaseModel):
    """UBI allows extra fields, so unknown ones are accepted and ignored."""

    model_config = ConfigDict(extra="allow")


class UbiObject(_Open):
    object_id: StrictStr | StrictInt | None = None
    object_id_field: str | None = Field(default=None, max_length=100)
    object_id_type: str | None = Field(default=None, max_length=100)
    internal_id: StrictStr | StrictInt | None = None

    @field_validator("object_id")
    @classmethod
    def _object_id_length(cls, value: str | int | None) -> str | int | None:
        if value is not None and not 1 <= len(str(value)) <= 256:
            raise ValueError("object_id must be 1 to 256 characters")
        return value


class UbiXY(_Open):
    x: float
    y: float


class UbiPosition(_Open):
    ordinal: int | None = None  # accepted and ignored: the server derives the rank
    xy: UbiXY | None = None


class UbiEventAttributes(_Open):
    object: UbiObject | None = None
    position: UbiPosition | None = None


class UbiEvent(_Open):
    action_name: str = Field(min_length=1, max_length=100)
    timestamp: str = Field(min_length=1, max_length=64)
    query_id: str | None = Field(default=None, max_length=100)
    client_id: str | None = Field(default=None, max_length=100)  # accepted, never stored
    session_id: str | None = Field(default=None, max_length=100)  # accepted, never stored
    user_id: str | None = Field(default=None, max_length=100)  # accepted, never stored
    message_type: str | None = Field(default=None, max_length=100)  # accepted, never stored
    message: str | None = Field(default=None, max_length=1024)  # accepted, never stored
    application: str | None = Field(default=None, max_length=100)  # accepted, never stored
    user_query: str | None = Field(default=None, max_length=1024)  # accepted, never stored
    event_attributes: UbiEventAttributes | None = None


class EventsRequest(_Model):
    events: list[UbiEvent] = Field(min_length=1, max_length=100)


class RejectedEventResponse(_Model):
    index: int
    reason: str = Field(description="unsupported_action, unknown_query, not_in_results or bad_timestamp")


class EventsResponse(_Model):
    accepted: int
    duplicates: int
    rejected: tuple[RejectedEventResponse, ...]
    queued: bool | None = Field(
        default=None,
        description="True on a data-plane process: the events are written in the background; only rejections that "
        "need no database are reported.",
    )


def _queue_events(account: Account, events: list[EventInput]) -> EventsResponse | JSONResponse:
    """Data plane: reject what needs no database, hand the rest to the background writer."""
    assert writer is not None
    rejected: list[RejectedEventResponse] = []
    kept: list[EventInput] = []
    for index, event in enumerate(events):
        if event.action_name not in EVENT_ACTIONS:
            rejected.append(RejectedEventResponse(index=index, reason="unsupported_action"))
        elif not event.query_id:
            rejected.append(RejectedEventResponse(index=index, reason="unknown_query"))
        else:
            kept.append(event)
    if kept and not writer.submit_events(account.account_id, kept):
        return JSONResponse(
            status_code=503,
            content={"detail": "Events cannot be accepted right now; retry shortly.", "code": "events_overloaded"},
            headers={"Retry-After": "1"},
        )
    return EventsResponse(accepted=len(kept), duplicates=0, rejected=tuple(rejected), queued=True)


@router.post("/v1/catalog/events", response_model=EventsResponse, response_model_exclude_none=True)
@public_keys.public_key_allowed
@rate_limit.limit(rate_limit.events_limit_value, key_func=_account_limit_key)
def record_events(
    request: Request, body: EventsRequest, account: Account = Depends(require_search_account)
) -> EventsResponse | JSONResponse:
    """Record clicks, add-to-carts and purchases on products a search returned (UBI 1.3.0 events)."""
    log = _log()
    events = []
    for event in body.events:
        found = event.event_attributes.object.object_id if event.event_attributes and event.event_attributes.object else None
        events.append(
            EventInput(
                action_name=event.action_name, timestamp=event.timestamp, query_id=event.query_id,
                object_id=None if found is None else str(found),
            )
        )
    if writer is not None:
        return _queue_events(account, events)
    result = log.record_events(account.account_id, events)
    if usage is not None:
        usage.record_events(account.account_id, result.accepted)
    return EventsResponse(
        accepted=result.accepted, duplicates=result.duplicates,
        rejected=tuple(RejectedEventResponse(index=r.index, reason=r.reason) for r in result.rejected),
    )


__all__ = ["router", "require_account"]
