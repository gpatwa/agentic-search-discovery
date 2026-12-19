"""Model-proposed rewrites for zero-result searches as a scheduled job (``app/jobs``), behind two gates.

1. The operator names a provider (``DISCOVERY_REWRITE_PROVIDER``); unset, the job is not registered at all.
2. The merchant opts the account in from the console (``merch_settings``); off by default. The job considers only
   accounts that opted in, and checks again before each run.

Each run is ``suggest_rewrites``, as the operator command runs it: the account's zero-result queries of the last 30
days (at most ``LIMIT``), a query that looks private is never sent, each candidate (at most ``MAX_PER_QUERY`` per
query) must find a product in the account's catalogue without merchandising, and is stored as ``suggested``: it
affects search only after a person approves it on the Proposals screen. A run stops once ``MAX_PENDING`` suggestions
wait for review, so the queue cannot flood, and stops early when the provider or the catalogue keeps failing. The
model is called here only, never while serving. Neither query text nor model replies are logged.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict

from app.accounts import AccountStore
from app.analytics import QueryLog
from app.jobs import Job, JobRunStore, Outcome
from app.jobs.scheduler import KeepAlive
from app.merchandising.store import MerchandisingStore
from app.merchandising.suggest import suggest_rewrites

JOB_NAME = "rewrite-suggestions"
DAYS = 30
LIMIT = 50  # zero-result queries per run, the command's default
MAX_PER_QUERY = 3
MAX_PENDING = 50  # suggestions waiting for review before a run adds no more
LEASE_SECONDS = 300.0
BUDGET_SECONDS = 900.0  # model calls are slower than catalogue checks

ProviderFactory = Callable[[], tuple[object, str]]  # a fresh provider per run, and its label


class TimeBudgetExceeded(RuntimeError):
    """The run took too long; what it stored stays (each suggestion still waits for review)."""


def provider_factory(settings) -> ProviderFactory | None:  # type: ignore[no-untyped-def]
    """The configured provider, built fresh for each run (its request budget is per run); None when unset."""
    kind = settings.rewrite_provider
    if kind == "none":
        return None
    if kind == "scripted":
        from app.intelligence.adapter import ScriptedQueryUnderstandingProvider  # noqa: PLC0415

        texts = tuple(t.strip() for t in settings.rewrite_scripted_text.split(",") if t.strip())
        return lambda: (ScriptedQueryUnderstandingProvider(expansions=texts), "scripted")
    if kind == "claude_cli":
        from app.intelligence.claude_cli_provider import ClaudeCliQueryUnderstandingProvider  # noqa: PLC0415

        model = settings.rewrite_claude_model
        return lambda: (ClaudeCliQueryUnderstandingProvider(model, max_requests=LIMIT), f"claude_cli:{model}")
    from app.intelligence.chat_provider import build_chat_intent_provider  # noqa: PLC0415

    def azure() -> tuple[object, str]:
        provider = build_chat_intent_provider(settings)
        if provider is None:
            raise RuntimeError("the Azure chat provider is not configured")
        return provider, f"azure_openai_chat:{provider.deployment}"

    return azure


def rewrite_job(
    *,
    accounts: AccountStore,
    query_log: QueryLog,
    merchandising: MerchandisingStore,
    runs: JobRunStore,
    provider: ProviderFactory,
    interval_seconds: float,
    opensearch: object | None = None,
    budget_seconds: float = BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> Job:
    def candidates() -> list[str]:
        return merchandising.rewrite_suggestion_accounts()

    def run(account_id: str, keep_alive: KeepAlive) -> Outcome:
        account = accounts.get(account_id)
        if account is None or not merchandising.rewrite_suggestions_enabled(account_id):
            return Outcome(output_count=0)  # deleted, or opted out since the tick listed it: nothing is sent
        from app.routes import catalog  # noqa: PLC0415
        from app.routes.products import ProductSearchRequest  # noqa: PLC0415

        def search(text: str) -> tuple[int, tuple[str, ...]]:
            found = catalog.run_search(
                account, ProductSearchRequest(query=text, page_size=3), merchandise=False,
                opensearch=opensearch,  # type: ignore[arg-type]
            )
            if found.error is not None:
                raise RuntimeError("catalogue search failed")
            return found.total_matches, tuple(result.product_id for result in found.results[:3])

        deadline = clock() + budget_seconds

        def alive() -> None:
            if clock() > deadline:
                raise TimeBudgetExceeded("the rewrite run took too long")
            keep_alive()

        model, label = provider()
        try:
            report = suggest_rewrites(
                account=account, query_log=query_log, store=merchandising, provider=model, search=search, days=DAYS,
                limit=LIMIT, max_per_query=MAX_PER_QUERY, provider_label=label, max_pending=MAX_PENDING,
                keep_alive=alive, stop_on_failures=True,
            )
        finally:
            close = getattr(model, "close", None)
            if callable(close):
                close()
        return Outcome(output_count=report.suggested, result=asdict(report))

    # A run that proposed nothing waits the whole interval too: each check may call the model.
    return Job(
        name=JOB_NAME, interval_seconds=interval_seconds, accounts=candidates, run=run, lease_seconds=LEASE_SECONDS,
        empty_seconds=max(interval_seconds, 3600.0), retry_seconds=max(min(interval_seconds, 6 * 3600.0), 3600.0),
    )
