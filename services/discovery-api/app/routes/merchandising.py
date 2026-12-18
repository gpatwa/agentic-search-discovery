"""Merchandising routes for the self-serve catalogue API: rules (pin, boost, bury, hide), synonyms and a preview.

Authenticated by ``X-API-Key`` like the rest of the catalogue API; an account sees and changes only its own rules and
synonyms. Changes apply to the next search, with no re-index. A rule or synonym set with ``enabled: false`` is stored
but not used. Nothing here calls a model: query rewrites are proposed offline (``python -m app.merchandising.suggest``)
and used in search only after a person approves them here.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict

from app.accounts import Account
from app.merchandising import (
    DuplicateBlock,
    DuplicateRewrite,
    LimitReached,
    MerchandisingStore,
    QueryRewrite,
    RewriteBody,
    RewriteStatus,
    Rule,
    RuleBody,
    SuggestionBlock,
    SuggestionBlockBody,
    SynonymBody,
    SynonymSet,
)
from app.routes import catalog
from app.routes.catalog import require_account
from app.routes.products import ProductSearchRequest, ProductSearchResponse

router = APIRouter(tags=["merchandising"])


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RuleList(_Model):
    rules: tuple[Rule, ...]


class SynonymList(_Model):
    synonyms: tuple[SynonymSet, ...]


class SuggestionBlockList(_Model):
    blocks: tuple[SuggestionBlock, ...]


class RewriteList(_Model):
    rewrites: tuple[QueryRewrite, ...]


class PreviewResponse(_Model):
    """The same search with and without the account's synonyms and rules, to check a change before relying on it."""

    with_merchandising: ProductSearchResponse
    without_merchandising: ProductSearchResponse


def _store() -> MerchandisingStore:
    if catalog.merchandising is None:
        raise HTTPException(status_code=503, detail="Merchandising is not configured.")
    return catalog.merchandising


def _not_found(kind: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"No {kind} with that ID.")


@router.get("/v1/merchandising/rules", response_model=RuleList)
def list_rules(account: Account = Depends(require_account)) -> RuleList:
    return RuleList(rules=tuple(_store().list_rules(account.account_id)))


@router.post("/v1/merchandising/rules", response_model=Rule, status_code=201)
def create_rule(body: RuleBody, account: Account = Depends(require_account)) -> Rule:
    try:
        return _store().create_rule(account.account_id, body)
    except LimitReached as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/v1/merchandising/rules/{rule_id}", response_model=Rule)
def get_rule(rule_id: str, account: Account = Depends(require_account)) -> Rule:
    rule = _store().get_rule(account.account_id, rule_id)
    if rule is None:
        raise _not_found("rule")
    return rule


@router.put("/v1/merchandising/rules/{rule_id}", response_model=Rule)
def replace_rule(rule_id: str, body: RuleBody, account: Account = Depends(require_account)) -> Rule:
    rule = _store().replace_rule(account.account_id, rule_id, body)
    if rule is None:
        raise _not_found("rule")
    return rule


@router.delete("/v1/merchandising/rules/{rule_id}", status_code=204)
def delete_rule(rule_id: str, account: Account = Depends(require_account)) -> Response:
    if not _store().delete_rule(account.account_id, rule_id):
        raise _not_found("rule")
    return Response(status_code=204)


@router.get("/v1/merchandising/synonyms", response_model=SynonymList)
def list_synonyms(account: Account = Depends(require_account)) -> SynonymList:
    return SynonymList(synonyms=tuple(_store().list_synonyms(account.account_id)))


@router.post("/v1/merchandising/synonyms", response_model=SynonymSet, status_code=201)
def create_synonyms(body: SynonymBody, account: Account = Depends(require_account)) -> SynonymSet:
    try:
        return _store().create_synonyms(account.account_id, body)
    except LimitReached as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/v1/merchandising/synonyms/{synonym_id}", response_model=SynonymSet)
def get_synonyms(synonym_id: str, account: Account = Depends(require_account)) -> SynonymSet:
    found = _store().get_synonyms(account.account_id, synonym_id)
    if found is None:
        raise _not_found("synonym set")
    return found


@router.put("/v1/merchandising/synonyms/{synonym_id}", response_model=SynonymSet)
def replace_synonyms(
    synonym_id: str, body: SynonymBody, account: Account = Depends(require_account)
) -> SynonymSet:
    found = _store().replace_synonyms(account.account_id, synonym_id, body)
    if found is None:
        raise _not_found("synonym set")
    return found


@router.delete("/v1/merchandising/synonyms/{synonym_id}", status_code=204)
def delete_synonyms(synonym_id: str, account: Account = Depends(require_account)) -> Response:
    if not _store().delete_synonyms(account.account_id, synonym_id):
        raise _not_found("synonym set")
    return Response(status_code=204)


@router.get("/v1/merchandising/rewrites", response_model=RewriteList)
def list_rewrites(
    status: Literal["suggested", "approved", "rejected"] | None = Query(default=None),
    account: Account = Depends(require_account),
) -> RewriteList:
    return RewriteList(rewrites=tuple(_store().list_rewrites(account.account_id, status)))


@router.post("/v1/merchandising/rewrites", response_model=QueryRewrite, status_code=201)
def create_rewrite(body: RewriteBody, account: Account = Depends(require_account)) -> QueryRewrite:
    """Add a rewrite by hand. A person typed it, so it is approved at once; it must find at least one product."""
    return add_checked_rewrite(account, body, status="approved", source="manual")


def add_checked_rewrite(account: Account, body: RewriteBody, *, status: RewriteStatus, source: str) -> QueryRewrite:
    """Store a rewrite after checking that it finds at least one product (searched without merchandising).

    Used by the manual route (approved at once) and by MCP proposals (``suggested``, like the offline job's).
    """
    store = _store()
    found = catalog.run_search(account, ProductSearchRequest(query=body.rewrite, page_size=3), merchandise=False)
    if found.error is not None:
        raise HTTPException(status_code=503, detail="The catalogue is unavailable right now.")
    if found.total_matches == 0:
        raise HTTPException(status_code=422, detail="That rewrite finds no products in this catalogue.")
    try:
        return store.add_rewrite(
            account.account_id, body, status=status, source=source, products_found=found.total_matches,
            sample_product_ids=tuple(result.product_id for result in found.results[:3]),
        )
    except (DuplicateRewrite, LimitReached) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/v1/merchandising/rewrites/{rewrite_id}/approve", response_model=QueryRewrite)
def approve_rewrite(rewrite_id: str, account: Account = Depends(require_account)) -> QueryRewrite:
    rewrite = _store().set_rewrite_status(account.account_id, rewrite_id, "approved")
    if rewrite is None:
        raise _not_found("rewrite")
    return rewrite


@router.post("/v1/merchandising/rewrites/{rewrite_id}/reject", response_model=QueryRewrite)
def reject_rewrite(rewrite_id: str, account: Account = Depends(require_account)) -> QueryRewrite:
    rewrite = _store().set_rewrite_status(account.account_id, rewrite_id, "rejected")
    if rewrite is None:
        raise _not_found("rewrite")
    return rewrite


@router.delete("/v1/merchandising/rewrites/{rewrite_id}", status_code=204)
def delete_rewrite(rewrite_id: str, account: Account = Depends(require_account)) -> Response:
    if not _store().delete_rewrite(account.account_id, rewrite_id):
        raise _not_found("rewrite")
    return Response(status_code=204)


@router.post("/v1/merchandising/preview", response_model=PreviewResponse)
def preview(request: ProductSearchRequest, account: Account = Depends(require_account)) -> PreviewResponse:
    """Not logged for analytics: a merchandiser checking a rule is not a shopper searching."""
    _store()
    return PreviewResponse(
        with_merchandising=catalog.run_search(account, request),
        without_merchandising=catalog.run_search(account, request, merchandise=False),
    )


__all__ = ["router"]


# Blocked terms for query completions (docs/CATALOG_API.md, Autocomplete) -------------------------------------------


@router.get("/v1/merchandising/suggestion-blocks", response_model=SuggestionBlockList)
def list_suggestion_blocks(account: Account = Depends(require_account)) -> SuggestionBlockList:
    return SuggestionBlockList(blocks=tuple(_store().list_suggestion_blocks(account.account_id)))


@router.post("/v1/merchandising/suggestion-blocks", response_model=SuggestionBlock, status_code=201)
def add_suggestion_block(body: SuggestionBlockBody, account: Account = Depends(require_account)) -> SuggestionBlock:
    """Block a word or phrase: no query completion containing it is served, from the next request on, and the
    mining job skips it. Product, brand and category suggestions come from the catalogue and are not affected."""
    try:
        return _store().add_suggestion_block(account.account_id, body)
    except LimitReached as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except DuplicateBlock as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.delete("/v1/merchandising/suggestion-blocks/{block_id}", status_code=204)
def delete_suggestion_block(block_id: str, account: Account = Depends(require_account)) -> Response:
    if not _store().delete_suggestion_block(account.account_id, block_id):
        raise _not_found("blocked term")
    return Response(status_code=204)
