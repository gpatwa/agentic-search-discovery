"""Merchandising routes for the self-serve catalogue API: rules (pin, boost, bury, hide), synonyms and a preview.

Authenticated by ``X-API-Key`` like the rest of the catalogue API; an account sees and changes only its own rules and
synonyms. Changes apply to the next search, with no re-index. Nothing here calls a model.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict

from app.accounts import Account
from app.merchandising import LimitReached, MerchandisingStore, Rule, RuleBody, SynonymBody, SynonymSet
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


@router.delete("/v1/merchandising/synonyms/{synonym_id}", status_code=204)
def delete_synonyms(synonym_id: str, account: Account = Depends(require_account)) -> Response:
    if not _store().delete_synonyms(account.account_id, synonym_id):
        raise _not_found("synonym set")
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
