"""Suggestion mining as a scheduled job (``app/jobs``): the API keeps every account's query completions fresh itself.

The job considers every account with searches in the mining window, and every account whose last run stored
completions (so a set whose searches stopped is cleared rather than left to age out). It runs the same
``mine_suggestions`` as the operator command, with the same thresholds and privacy filter, checking each completion
against the catalogue through its own OpenSearch client (a shorter timeout and its own connections, so it never
queues behind or holds up shop searches). A run that takes longer than ``budget_seconds`` stops without writing.
No model runs here.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

from app.accounts import AccountStore
from app.analytics import QueryLog
from app.jobs import Job, JobRunStore, Outcome
from app.jobs.scheduler import KeepAlive
from app.merchandising.store import MerchandisingStore
from app.suggestions.mine import catalogue_verify, mine_suggestions

JOB_NAME = "suggestion-mining"
DAYS = 30  # the owner-approved defaults (docs/CATALOG_API.md), the same as the operator command's
MIN_SEARCHES = 5
MIN_DAYS = 2
LEASE_SECONDS = 300.0
BUDGET_SECONDS = 600.0


class TimeBudgetExceeded(RuntimeError):
    """The run took too long; nothing was written and the account keeps its last set."""


def mining_job(
    *,
    accounts: AccountStore,
    query_log: QueryLog,
    merchandising: MerchandisingStore,
    runs: JobRunStore,
    interval_seconds: float,
    opensearch: object | None = None,
    budget_seconds: float = BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> Job:
    def candidates() -> list[str]:
        since = datetime.now(timezone.utc) - timedelta(days=DAYS)
        return list(dict.fromkeys([*query_log.accounts_with_searches(since), *runs.accounts_with_output(JOB_NAME)]))

    def run(account_id: str, keep_alive: KeepAlive) -> Outcome:
        account = accounts.get(account_id)
        if account is None:  # deleted since the tick listed it
            return Outcome(output_count=0)
        deadline = clock() + budget_seconds

        def alive() -> None:
            if clock() > deadline:
                raise TimeBudgetExceeded("the mining run took too long; the last set is kept")
            keep_alive()

        report = mine_suggestions(
            account=account, query_log=query_log, store=merchandising,
            verify=catalogue_verify(account, opensearch=opensearch), days=DAYS, min_searches=MIN_SEARCHES,
            min_days=MIN_DAYS, keep_alive=alive,
        )
        return Outcome(output_count=report.stored, result=asdict(report))

    return Job(
        name=JOB_NAME, interval_seconds=interval_seconds, accounts=candidates, run=run, lease_seconds=LEASE_SECONDS,
    )
