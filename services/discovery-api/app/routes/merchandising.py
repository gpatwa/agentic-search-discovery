"""Merchandising routes for the self-serve catalogue API: rules (pin, boost, bury, hide), synonyms and a preview.

Authenticated by ``X-API-Key`` like the rest of the catalogue API; an account sees and changes only its own rules and
synonyms. Changes apply to the next search, with no re-index. A rule or synonym set with ``enabled: false`` is stored
but not used. Nothing here calls a model: query rewrites are proposed offline (``python -m app.merchandising.suggest``)
and used in search only after a person approves them here.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict

from app.accounts import Account
from app.jobs import JobRunStore, JobScheduler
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
from app.merchandising.rewrite_job import JOB_NAME as REWRITE_JOB
from app.merchandising.rewrite_job import MAX_PENDING as REWRITE_MAX_PENDING
from app.routes import catalog
from app.routes.catalog import _account_limit_key, require_account
from app.routes.products import ProductSearchRequest, ProductSearchResponse
from app.security import rate_limit
from app.suggestions.job import JOB_NAME as MINING_JOB

router = APIRouter(tags=["merchandising"])

# Set by create_app on the control plane: the background job scheduler (None on the data plane or without the OpenSearch
# backend; it may lack the mining job, for example without a query log) and the store of its runs.
scheduler: JobScheduler | None = None
job_runs: JobRunStore | None = None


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
        with_merchandising=catalog.run_search(account, request, interpret=True),
        without_merchandising=catalog.run_search(account, request, merchandise=False, interpret=True),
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


# Mined query completions: when they were last mined, and "Refresh now" -------------------------------------------


class MiningCounts(_Model):
    """What the last successful run did, in counts. Never query text."""

    candidates: int
    private_dropped: int
    blocked: int
    zero_now: int
    search_failures: int
    stored: int


class SuggestionStatus(_Model):
    state: Literal["never", "running", "succeeded", "failed", "interrupted"]
    available: bool  # this deployment can mine (OpenSearch backend and the query log on)
    automatic: bool  # and does so on a schedule
    interval_seconds: int  # how often each account is mined; 0 when the schedule is off
    completions: int  # stored now (the block list is applied when serving, so some may be hidden)
    last_mined_at: datetime | None
    last_run_started_at: datetime | None
    last_run_finished_at: datetime | None
    last_run_trigger: Literal["schedule", "manual"] | None
    next_run_at: datetime | None
    last_error: str | None  # the failure's type, for example CatalogueUnavailable
    counts: MiningCounts | None


def _at(value: float | None) -> datetime | None:
    return None if value is None else datetime.fromtimestamp(value, tz=timezone.utc)


def _suggestion_status(account_id: str) -> SuggestionStatus:
    stored, mined_at = _store().list_suggestions(account_id)
    job = scheduler.jobs.get(MINING_JOB) if scheduler is not None else None
    interval = int(job.interval_seconds) if job is not None else 0
    run = job_runs.get(MINING_JOB, account_id) if job_runs is not None else None
    if run is None:
        state: str = "succeeded" if mined_at is not None else "never"  # mined by the operator command
        return SuggestionStatus(
            state=state, available=job is not None, automatic=interval > 0, interval_seconds=interval,  # type: ignore[arg-type]
            completions=len(stored), last_mined_at=mined_at, last_run_started_at=None, last_run_finished_at=None,
            last_run_trigger=None, next_run_at=None, last_error=None, counts=None,
        )
    assert job_runs is not None
    state = run.status
    if run.status == "running" and not run.live(job_runs.now()):
        state = "interrupted"  # its process stopped; the next tick takes the account over
    last = _at(run.last_success_at)
    return SuggestionStatus(
        state=state, available=job is not None, automatic=interval > 0, interval_seconds=interval,  # type: ignore[arg-type]
        completions=len(stored), last_mined_at=max(filter(None, (last, mined_at)), default=None),
        last_run_started_at=_at(run.started_at), last_run_finished_at=_at(run.finished_at),
        last_run_trigger=run.trigger if run.trigger in ("schedule", "manual") else None,  # type: ignore[arg-type]
        next_run_at=_at(run.next_due_at) if interval > 0 and run.next_due_at > 0 else None,
        last_error=run.error if run.status == "failed" else None,
        counts=MiningCounts.model_validate(run.result) if run.result else None,
    )


@router.get("/v1/merchandising/suggestions/status", response_model=SuggestionStatus)
def suggestion_status(account: Account = Depends(require_account)) -> SuggestionStatus:
    """When the account's query completions were last mined, how many there are and how the last run went. Counts
    only: never query text."""
    return _suggestion_status(account.account_id)


@router.post("/v1/merchandising/suggestions/refresh", response_model=SuggestionStatus, status_code=202)
@rate_limit.limit(rate_limit.suggestion_refresh_limit_value, key_func=_account_limit_key)
def refresh_suggestions(request: Request, account: Account = Depends(require_account)) -> SuggestionStatus:
    """Mine the account's query completions now, in the background, with the same thresholds and privacy filter as
    the schedule. While a run is in progress (here or on another host) this starts nothing and reports that run."""
    if scheduler is None or MINING_JOB not in scheduler.jobs:
        raise HTTPException(
            status_code=503, detail="Suggestion mining needs the OpenSearch backend and the query log on this server."
        )
    scheduler.request_now(MINING_JOB, account.account_id)
    return _suggestion_status(account.account_id)


# Model-proposed rewrites for zero-result searches: the account's opt-in, last run and "Run now" -----------------


class RewriteSuggestionStatus(_Model):
    available: bool  # the operator configured a provider (DISCOVERY_REWRITE_PROVIDER)
    provider: Literal["azure_openai_chat", "claude_cli", "scripted"] | None
    enabled: bool  # this account opted in (off by default)
    automatic: bool
    interval_seconds: int
    state: Literal["never", "running", "succeeded", "failed", "interrupted"]
    last_run_started_at: datetime | None
    last_run_finished_at: datetime | None
    last_run_trigger: Literal["schedule", "manual"] | None
    next_run_at: datetime | None
    last_error: str | None
    pending: int  # suggested rewrites waiting for review
    max_pending: int
    counts: dict[str, int] | None  # the last successful run's report (counts only)


class RewriteSuggestionSetting(_Model):
    enabled: bool


def _rewrite_status(account_id: str) -> RewriteSuggestionStatus:
    store = _store()
    job = scheduler.jobs.get(REWRITE_JOB) if scheduler is not None else None
    interval = int(job.interval_seconds) if job is not None else 0
    run = job_runs.get(REWRITE_JOB, account_id) if job_runs is not None else None
    state: str = "never"
    if run is not None:
        state = run.status
        if run.status == "running" and job_runs is not None and not run.live(job_runs.now()):
            state = "interrupted"
    enabled = store.rewrite_suggestions_enabled(account_id)
    return RewriteSuggestionStatus(
        available=job is not None, provider=rewrite_provider if job is not None else None,  # type: ignore[arg-type]
        enabled=enabled, automatic=job is not None and interval > 0 and enabled, interval_seconds=interval,
        state=state,  # type: ignore[arg-type]
        last_run_started_at=_at(run.started_at) if run else None,
        last_run_finished_at=_at(run.finished_at) if run else None,
        last_run_trigger=run.trigger if run and run.trigger in ("schedule", "manual") else None,  # type: ignore[arg-type]
        next_run_at=_at(run.next_due_at) if run and enabled and interval > 0 and run.next_due_at > 0 else None,
        last_error=run.error if run and run.status == "failed" else None,
        pending=len(store.list_rewrites(account_id, "suggested")), max_pending=REWRITE_MAX_PENDING,
        counts=dict(run.result) if run and run.result else None,
    )


rewrite_provider: str | None = None  # set by create_app: the kind named in DISCOVERY_REWRITE_PROVIDER, or None


@router.get("/v1/merchandising/rewrite-suggestions", response_model=RewriteSuggestionStatus)
def rewrite_suggestion_status(account: Account = Depends(require_account)) -> RewriteSuggestionStatus:
    """Whether model-proposed rewrites are available here and on for the account, and how the last run went.
    Counts only: never query text or model replies."""
    return _rewrite_status(account.account_id)


@router.put("/v1/merchandising/rewrite-suggestions", response_model=RewriteSuggestionStatus)
def set_rewrite_suggestions(
    body: RewriteSuggestionSetting, account: Account = Depends(require_account)
) -> RewriteSuggestionStatus:
    """Opt the account in or out. When on, the text of its zero-result searches (minus any that look private) is sent
    to the provider the operator configured; proposals wait for approval. Turning it off stops runs from the next
    tick; proposals already made stay for review."""
    if body.enabled and (scheduler is None or REWRITE_JOB not in scheduler.jobs):
        raise HTTPException(status_code=409, detail="No model provider is configured on this server.")
    _store().set_rewrite_suggestions(account.account_id, body.enabled)
    return _rewrite_status(account.account_id)


@router.post("/v1/merchandising/rewrite-suggestions/run", response_model=RewriteSuggestionStatus, status_code=202)
@rate_limit.limit(rate_limit.rewrite_run_limit_value, key_func=_account_limit_key)
def run_rewrite_suggestions(request: Request, account: Account = Depends(require_account)) -> RewriteSuggestionStatus:
    """Propose rewrites for the account now, in the background. Does nothing new while a run holds the account."""
    if scheduler is None or REWRITE_JOB not in scheduler.jobs:
        raise HTTPException(status_code=503, detail="No model provider is configured on this server.")
    if not _store().rewrite_suggestions_enabled(account.account_id):
        raise HTTPException(status_code=409, detail="Turn on rewrite suggestions for this account first.")
    scheduler.request_now(REWRITE_JOB, account.account_id)
    return _rewrite_status(account.account_id)
