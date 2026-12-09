"""Self-serve catalogue API: sign up, load products, search them. Authenticated by API key, not by Entra.

Every route except sign-up needs an ``X-API-Key`` header. The account comes from the key, never from the request
body, and each account reads and writes only its own product index. Sign-up is off unless
``DISCOVERY_SIGNUP_ENABLED`` is true, and the whole API is off unless ``DISCOVERY_ACCOUNTS_DB`` points at a database
file and the search backend is OpenSearch. Search is the same lexical product search as ``/v1/products/search``.
"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app.accounts import Account, AccountStore
from app.ingest import ProductRecord
from app.opensearch.client import OpenSearchClient, OpenSearchError
from app.opensearch.products import load_products
from app.routes.products import OpenSearchProductService, ProductSearchRequest, ProductSearchResponse

logger = logging.getLogger(__name__)

MAX_PRODUCTS_PER_REQUEST = 1000

# Set by ``create_app``; None means the catalogue API is not configured.
store: AccountStore | None = None
client: OpenSearchClient | None = None
signup_enabled: bool = False

router = APIRouter(tags=["catalog"])


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SignupRequest(_Model):
    name: str = Field(min_length=1, max_length=120)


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


class ProductBatch(_Model):
    products: tuple[ProductRecord, ...] = Field(min_length=1, max_length=MAX_PRODUCTS_PER_REQUEST)


class LoadResponse(_Model):
    received: int
    accepted: int
    failed: tuple[str, ...]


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


def _unavailable(exc: OpenSearchError) -> HTTPException:
    logger.warning("catalogue request failed: %s", exc)
    return HTTPException(status_code=503, detail="The catalogue is unavailable right now.")


@router.post("/v1/accounts", response_model=KeyResponse, status_code=201)
def sign_up(request: SignupRequest) -> KeyResponse:
    """Create an account and its first API key."""
    if not signup_enabled:
        raise HTTPException(status_code=404, detail="Not found")
    accounts = _store()
    try:
        created = accounts.create_account(request.name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return KeyResponse(
        account_id=created.account.account_id, name=created.account.name, api_key=created.api_key,
        key_hint=created.key_hint,
    )


@router.get("/v1/account", response_model=AccountResponse)
def get_account(account: Account = Depends(require_account)) -> AccountResponse:
    try:
        opensearch = _client()
        count = opensearch.count(account.product_index) if opensearch.index_exists(account.product_index) else 0
    except OpenSearchError as exc:
        raise _unavailable(exc) from None
    return AccountResponse(
        account_id=account.account_id, name=account.name, created_at=account.created_at, product_count=count
    )


@router.post("/v1/account/keys", response_model=KeyResponse, status_code=201)
def create_key(account: Account = Depends(require_account)) -> KeyResponse:
    """Add a key, for example before rotating out an old one."""
    created = _store().create_key(account.account_id)
    return KeyResponse(account_id=account.account_id, name=account.name, api_key=created.api_key, key_hint=created.key_hint)


@router.delete("/v1/account/keys/{key_hint}", status_code=204)
def revoke_key(key_hint: str, account: Account = Depends(require_account)) -> Response:
    if not _store().revoke_key(account.account_id, key_hint):
        raise HTTPException(status_code=404, detail="No active key ends with that hint.")
    return Response(status_code=204)


@router.put("/v1/catalog/products", response_model=LoadResponse)
def load_catalog_products(batch: ProductBatch, account: Account = Depends(require_account)) -> LoadResponse:
    """Add or replace products by ``product_id`` (up to 1000 per request). Re-sending a product updates it."""
    try:
        evidence = load_products(_client(), batch.products, account.product_index)
    except OpenSearchError as exc:
        raise _unavailable(exc) from None
    return LoadResponse(received=evidence.received, accepted=evidence.accepted, failed=evidence.failed)


@router.delete("/v1/catalog/products/{product_id}", status_code=204)
def delete_catalog_product(product_id: str, account: Account = Depends(require_account)) -> Response:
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
    opensearch = _client()
    try:
        if not opensearch.index_exists(account.product_index):
            return ProductSearchResponse(page=request.page, page_size=request.page_size)
    except OpenSearchError as exc:
        raise _unavailable(exc) from None
    return OpenSearchProductService(opensearch, account.product_index).search(request)


__all__ = ["router", "require_account"]
