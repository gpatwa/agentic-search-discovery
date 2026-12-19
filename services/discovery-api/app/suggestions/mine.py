"""Offline job: mine query completions from each account's own query log.

    PYTHONPATH=. python3 -m app.suggestions.mine --account-id ACCOUNT
    PYTHONPATH=. python3 -m app.suggestions.mine --all-accounts --min-searches 10

No model runs here or while serving. A query becomes a completion only if it was searched at least ``--min-searches``
times on at least ``--min-days`` distinct UTC days in the last ``--days`` days, found products as typed (first page, no
approved rewrite), does not look private (``app.suggestions.privacy``), and still finds a product now, with the
account's enabled synonyms and rules but without approved rewrites. When more than a tenth of the checks (and more than
two) fail, the run stops and writes nothing, so a cluster outage never empties an account's set. Each run replaces the account's whole set, so
stale completions go away (a run that finds nothing for an account that has nothing writes nothing). Only counts are
printed; query text never is.

The API also runs this job on its own, on the control plane, for every account with searches (``app/suggestions/job.py``
and ``app/jobs``): this command is for operators who want a run now, or who run the API with the schedule off.
"""

from __future__ import annotations

import argparse
import atexit
import json
import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from app.accounts import Account
from app.analytics import QueryLog
from app.merchandising.models import QuerySuggestion
from app.merchandising.store import MAX_SUGGESTIONS, MerchandisingStore
from app.suggestions.privacy import looks_private
from app.suggestions.serve import blocked

logger = logging.getLogger(__name__)

# text -> (total with merchandising and no rewrite, total without merchandising)
Verify = Callable[[str], tuple[int, int]]


class CatalogueUnavailable(RuntimeError):
    """Too many checks failed: the run stops and writes nothing, so the account keeps its last set."""


def _too_many_failures(failures: int, candidates: int) -> bool:
    return failures > max(2, candidates // 10)


@dataclass(frozen=True)
class MineReport:
    candidates: int = 0
    private_dropped: int = 0
    blocked: int = 0
    zero_now: int = 0
    search_failures: int = 0
    stored: int = 0


def mine_suggestions(
    *,
    account: Account,
    query_log: QueryLog,
    store: MerchandisingStore,
    verify: Verify,
    days: int = 30,
    min_searches: int = 5,
    min_days: int = 2,
    limit: int = MAX_SUGGESTIONS,
    now: datetime | None = None,
    keep_alive: Callable[[], None] | None = None,
) -> MineReport:
    """Replace the account's stored completions with the verified popular queries of the last ``days`` days.
    ``keep_alive`` is called before each check (the scheduler renews its lease there, and it may raise to stop the run
    before anything is written)."""
    moment = now or datetime.now(timezone.utc)
    rows = query_log.popular_queries(account.account_id, moment - timedelta(days=days), min_searches, min_days, limit)
    counts = {"candidates": len(rows), "private_dropped": 0, "blocked": 0, "zero_now": 0, "search_failures": 0}
    terms = [block.term for block in store.list_suggestion_blocks(account.account_id)]
    kept: list[QuerySuggestion] = []
    for text, searches in rows:
        if keep_alive is not None:
            keep_alive()
        if looks_private(text):
            counts["private_dropped"] += 1
            continue
        if blocked(text, terms):  # the merchant's block list (also applied when serving)
            counts["blocked"] += 1
            continue
        try:
            with_merch, without_merch = verify(text)
        except Exception as exc:  # noqa: BLE001 - one bad query must not stop the run; never log its text
            logger.warning("completion check failed: %s", type(exc).__name__)
            counts["search_failures"] += 1
            if _too_many_failures(counts["search_failures"], counts["candidates"]):
                raise CatalogueUnavailable("too many completion checks failed; the last set is kept") from None
            continue
        if with_merch <= 0:
            counts["zero_now"] += 1
            continue
        kept.append(QuerySuggestion(text=text, searches=searches, via_synonyms=without_merch == 0))
    if keep_alive is not None:
        keep_alive()
    if not kept and not store.list_suggestions(account.account_id)[0]:
        return MineReport(stored=0, **counts)  # nothing before, nothing now: no write, so no config reload either
    stored = store.replace_suggestions(account.account_id, kept, moment)  # an empty set clears stale ones
    return MineReport(stored=stored, **counts)


def catalogue_verify(account: Account, *, opensearch: object | None = None) -> Verify:
    """The check a completion must pass, as search runs it: (matches with the account's synonyms and rules and no
    approved rewrite, matches without merchandising). Raises when the catalogue search fails."""
    from app.routes import catalog  # noqa: PLC0415
    from app.routes.products import ProductSearchRequest  # noqa: PLC0415

    def verify(text: str) -> tuple[int, int]:
        request = ProductSearchRequest(query=text, page_size=1)
        with_merch = catalog.run_search(account, request, merchandise=True, rewrite=False, opensearch=opensearch)  # type: ignore[arg-type]
        if with_merch.error is not None:
            raise RuntimeError("catalogue search failed")
        if with_merch.total_matches == 0:
            return 0, 0
        plain = catalog.run_search(account, request, merchandise=False, opensearch=opensearch)  # type: ignore[arg-type]
        if plain.error is not None:
            raise RuntimeError("catalogue search failed")
        return with_merch.total_matches, plain.total_matches

    return verify


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.suggestions.mine",
        description="Mine query completions from the query log. Each run replaces the account's set.",
    )
    parser.add_argument("--account-id", action="append", default=[], help="repeatable")
    parser.add_argument("--all-accounts", action="store_true", help="every account with searches in the window")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--min-searches", type=int, default=5)
    parser.add_argument("--min-days", type=int, default=2)
    parser.add_argument("--limit", type=int, default=MAX_SUGGESTIONS)
    return parser


def _wire_catalogue(settings: object) -> None:
    """Point the catalogue module at the cluster and embedder the API uses, so search here ranks as it does there.
    Unlike the rewrite job, merchandising stays on: a completion is checked with enabled synonyms and rules."""
    from app.embedding import create_embedder  # noqa: PLC0415
    from app.opensearch.client import OpenSearchClient  # noqa: PLC0415
    from app.routes import catalog  # noqa: PLC0415

    s = settings  # type: ignore[assignment]
    catalog.client = OpenSearchClient(
        s.opensearch_url or "", username=s.opensearch_username, password=s.opensearch_password,  # type: ignore[attr-defined]
        verify_tls=s.opensearch_verify_tls, timeout=s.request_timeout_seconds,  # type: ignore[attr-defined]
    )
    catalog.embedder = create_embedder(s) if s.features.hybrid else None  # type: ignore[attr-defined]
    catalog.vector_weight = s.hybrid_vector_weight  # type: ignore[attr-defined]
    catalog.cjk_vector_weight = s.hybrid_vector_weight_cjk  # type: ignore[attr-defined]


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if bool(args.account_id) == args.all_accounts:
        print("give --account-id (repeatable) or --all-accounts, not both and not neither")
        return 2
    if not (
        1 <= args.days <= 365 and 2 <= args.min_searches <= 1000 and 1 <= args.min_days <= args.days
        and 1 <= args.limit <= MAX_SUGGESTIONS
    ):
        print(
            f"--days must be 1 to 365, --min-searches 2 to 1000, --min-days 1 to --days "
            f"and --limit 1 to {MAX_SUGGESTIONS}"
        )
        return 2

    from app.config import settings_from_env  # noqa: PLC0415
    from app.routes import catalog  # noqa: PLC0415
    from app.storage.stores import open_storage  # noqa: PLC0415

    settings = settings_from_env()
    if not settings.has_accounts_database or settings.search_backend != "opensearch":
        print("needs DISCOVERY_ACCOUNTS_DB or DISCOVERY_DATABASE_URL, and DISCOVERY_SEARCH_BACKEND=opensearch, as the API does")
        return 2
    storage = open_storage(settings)
    assert storage is not None
    atexit.register(storage.close)
    _wire_catalogue(settings)
    store = storage.merchandising()
    catalog.merchandising = store  # verification uses enabled synonyms and rules
    accounts = storage.accounts()
    query_log = storage.query_log(retention_days=settings.query_log_retention_days)
    ids = (
        query_log.accounts_with_searches(datetime.now(timezone.utc) - timedelta(days=args.days))
        if args.all_accounts else list(dict.fromkeys(args.account_id))
    )
    status = 0
    for account_id in ids:
        account = accounts.get(account_id)
        if account is None:
            print(json.dumps({"account_id": account_id, "error": "no account with that ID"}))
            status = 2
            continue
        try:
            report = mine_suggestions(
                account=account, query_log=query_log, store=store, verify=catalogue_verify(account), days=args.days,
                min_searches=args.min_searches, min_days=args.min_days, limit=args.limit,
            )
        except CatalogueUnavailable as exc:
            print(json.dumps({"account_id": account_id, "error": str(exc)}))
            status = 1
            continue
        print(json.dumps({"account_id": account_id, **asdict(report)}, sort_keys=True))
    return status


if __name__ == "__main__":
    sys.exit(main())
