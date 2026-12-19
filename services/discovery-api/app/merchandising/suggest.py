"""Offline job: propose rewrites for queries that found nothing, for a person to approve.

    PYTHONPATH=. python3 -m app.merchandising.suggest --account-id ACCOUNT --provider scripted
    PYTHONPATH=. python3 -m app.merchandising.suggest --account-id ACCOUNT --provider claude_cli --confirm-live

A model is used only here, never while serving a search. Each candidate is checked against the account's catalogue
(it must find at least one product) and stored as ``suggested``; it affects search only after a person approves it
through the merchandising API, and then only for searches that find nothing. Model failures are counted, and neither
the query text nor the model's reply is printed with them. A query that looks private (``app.suggestions.privacy``:
emails, long digit runs, web addresses) is never sent to the provider.

The API can also run this job on its own, on the control plane, when the operator names a provider
(``DISCOVERY_REWRITE_PROVIDER``) and the merchant turns it on for the account (``app/merchandising/rewrite_job.py``).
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
from app.analytics import QueryLog, normalize_query
from app.intelligence.intent import StructuredDiscoveryIntent
from app.merchandising.models import RewriteBody
from app.merchandising.store import DuplicateRewrite, LimitReached, MerchandisingStore
from app.suggestions.privacy import looks_private

logger = logging.getLogger(__name__)

Search = Callable[[str], tuple[int, tuple[str, ...]]]  # query -> (total matches, top product IDs)
_LIVE_PROVIDERS = ("claude_cli", "azure_openai_chat")


@dataclass(frozen=True)
class SuggestReport:
    queries_seen: int = 0
    private_dropped: int = 0  # never sent to the provider
    skipped_existing: int = 0
    skipped_now_found: int = 0
    provider_failures: int = 0
    candidates: int = 0
    suggested: int = 0
    search_failures: int = 0  # a candidate or query whose catalogue check failed; it is skipped
    queue_full: int = 0  # 1 when the run stopped because ``max_pending`` suggestions already wait for review


class TooManyFailures(RuntimeError):
    """With ``stop_on_failures``: the provider or the catalogue keeps failing, so the run stops (what it stored stays)."""


def _too_many(failures: int, limit: int) -> bool:
    return failures > max(2, limit // 10)


def _candidates(intent: StructuredDiscoveryIntent, query: str, limit: int) -> list[str]:
    texts = [rewrite.text for rewrite in intent.rewrites] + list(intent.expansions)
    chosen: dict[str, None] = {}
    for text in texts:
        clean = normalize_query(text)
        if not clean or clean == query or len(clean) > 120:
            continue
        chosen.setdefault(clean)
        if len(chosen) >= limit:
            break
    return list(chosen)


def suggest_rewrites(
    *,
    account: Account,
    query_log: QueryLog,
    store: MerchandisingStore,
    provider: object,
    search: Search,
    days: int = 30,
    limit: int = 50,
    max_per_query: int = 3,
    provider_label: str = "provider",
    now: datetime | None = None,
    max_pending: int | None = None,
    keep_alive: Callable[[], None] | None = None,
    stop_on_failures: bool = False,
) -> SuggestReport:
    """Ask ``provider`` for rewrites of the account's recent zero-result queries and store those that find products.

    ``max_pending`` stops the run once that many suggestions wait for review; ``keep_alive`` is called before each
    query (the scheduler renews its lease there); ``stop_on_failures`` raises ``TooManyFailures`` once more than a
    tenth of ``limit`` (and more than two) provider calls or catalogue checks have failed."""
    since = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    existing = store.list_rewrites(account.account_id)
    known = {rewrite.query for rewrite in existing}  # any status: rejected stay rejected
    pending = sum(1 for rewrite in existing if rewrite.status == "suggested")
    counts = dict.fromkeys(SuggestReport.__dataclass_fields__, 0)

    def failed(kind: str) -> None:
        counts[kind] += 1
        if stop_on_failures and _too_many(counts[kind], limit):
            raise TooManyFailures(kind)

    for row in query_log.zero_result_queries(account.account_id, since, limit):
        if keep_alive is not None:
            keep_alive()
        if max_pending is not None and pending >= max_pending:
            counts["queue_full"] = 1
            break
        counts["queries_seen"] += 1
        query = normalize_query(row.query)
        if looks_private(query):
            counts["private_dropped"] += 1
            continue
        if query in known:
            counts["skipped_existing"] += 1
            continue
        try:
            total, _ = search(query)
        except Exception as exc:  # noqa: BLE001 - one bad query must not stop the batch
            logger.warning("catalogue check failed: %s", type(exc).__name__)
            failed("search_failures")
            continue
        if total > 0:
            counts["skipped_now_found"] += 1
            continue
        try:
            intent = StructuredDiscoveryIntent.model_validate(provider.generate(query))  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 - refusals, timeouts, misses and bad output are all skipped
            logger.warning("provider gave no usable suggestion: %s", type(exc).__name__)
            failed("provider_failures")
            continue
        for text in _candidates(intent, query, max_per_query):
            counts["candidates"] += 1
            try:
                body = RewriteBody(query=query, rewrite=text)
                found, sample = search(body.rewrite)
                if found < 1:
                    continue
                store.add_rewrite(
                    account.account_id, body, status="suggested", source=f"llm:{provider_label}",
                    products_found=found, sample_product_ids=tuple(sample[:3]),
                )
            except LimitReached:  # before ValueError, which it subclasses
                logger.warning("the account's rewrite limit was reached")
                return SuggestReport(**counts)
            except (ValueError, DuplicateRewrite):
                continue  # not a valid rewrite, or already stored
            except Exception as exc:  # noqa: BLE001
                logger.warning("catalogue check failed: %s", type(exc).__name__)
                failed("search_failures")
                continue
            counts["suggested"] += 1
            pending += 1
            if max_pending is not None and pending >= max_pending:
                break
    return SuggestReport(**counts)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.merchandising.suggest",
        description="Propose rewrites for an account's zero-result queries. Suggestions wait for a person's approval.",
    )
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--max-per-query", type=int, default=3)
    parser.add_argument("--provider", required=True, choices=("scripted", *_LIVE_PROVIDERS))
    parser.add_argument("--model", default="haiku", help="claude_cli model alias")
    parser.add_argument(
        "--scripted-rewrite", action="append", default=[],
        help="scripted provider only: text it proposes for every query (repeatable), to try the flow without a model",
    )
    parser.add_argument("--confirm-live", action="store_true", help="required for providers that call a live model")
    return parser


def _build_provider(args: argparse.Namespace, settings: object) -> tuple[object, str]:
    if args.provider == "scripted":
        from app.intelligence.adapter import ScriptedQueryUnderstandingProvider  # noqa: PLC0415

        return ScriptedQueryUnderstandingProvider(expansions=tuple(args.scripted_rewrite)), "scripted"
    if args.provider == "claude_cli":
        from app.intelligence.claude_cli_provider import ClaudeCliQueryUnderstandingProvider  # noqa: PLC0415

        return ClaudeCliQueryUnderstandingProvider(args.model, max_requests=args.limit), f"claude_cli:{args.model}"
    from app.intelligence.chat_provider import build_chat_intent_provider  # noqa: PLC0415

    provider = build_chat_intent_provider(settings)  # type: ignore[arg-type]
    if provider is None:
        raise SystemExit("azure_openai_chat needs DISCOVERY_INTENT_PROVIDER=azure_openai_chat and its Azure settings")
    return provider, f"azure_openai_chat:{provider.deployment}"


def _wire_catalogue(settings: object) -> None:
    """Point the catalogue module at the cluster and embedder the API uses, so search here ranks as it does there."""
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
    catalog.merchandising = None  # never apply synonyms, rules or rewrites while checking a candidate


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.provider in _LIVE_PROVIDERS and not args.confirm_live:
        print(f"refusing to run: --provider {args.provider} sends query text to a live model; pass --confirm-live")
        return 2
    if args.provider != "scripted" and args.scripted_rewrite:
        print("--scripted-rewrite works only with --provider scripted")
        return 2
    if not (1 <= args.days <= 365 and 1 <= args.limit <= 1000 and 1 <= args.max_per_query <= 8):
        print("--days must be 1 to 365, --limit 1 to 1000 and --max-per-query 1 to 8")
        return 2

    from app.config import settings_from_env  # noqa: PLC0415
    from app.routes import catalog  # noqa: PLC0415
    from app.routes.products import ProductSearchRequest  # noqa: PLC0415
    from app.storage.stores import open_storage  # noqa: PLC0415

    settings = settings_from_env()
    if not settings.has_accounts_database or settings.search_backend != "opensearch":
        print("needs DISCOVERY_ACCOUNTS_DB or DISCOVERY_DATABASE_URL, and DISCOVERY_SEARCH_BACKEND=opensearch, as the API does")
        return 2
    storage = open_storage(settings)
    assert storage is not None
    atexit.register(storage.close)
    account = storage.accounts().get(args.account_id)
    if account is None:
        print("no account with that ID")
        return 2
    _wire_catalogue(settings)
    provider, label = _build_provider(args, settings)

    def search(text: str) -> tuple[int, tuple[str, ...]]:
        found = catalog.run_search(account, ProductSearchRequest(query=text, page_size=3), merchandise=False)
        if found.error is not None:
            raise RuntimeError("catalogue search failed")
        return found.total_matches, tuple(result.product_id for result in found.results[:3])

    report = suggest_rewrites(
        account=account,
        query_log=storage.query_log(retention_days=settings.query_log_retention_days),
        store=storage.merchandising(),
        provider=provider, search=search, days=args.days, limit=args.limit, max_per_query=args.max_per_query,
        provider_label=label,
    )
    print(json.dumps(asdict(report), indent=2, sort_keys=True))
    close = getattr(provider, "close", None)
    if callable(close):
        close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
