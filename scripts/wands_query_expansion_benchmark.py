"""Offline test of LLM query expansion and rewriting on WANDS (Wayfair, MIT), by query-length segment.

Not part of the service and not run in CI. Three steps, each its own subcommand, run from the service directory:

    cd services/discovery-api
    # 1. live model calls (billable or subscription; needs --confirm-live), writes a snapshot file
    PYTHONPATH=. python3 ../../scripts/wands_query_expansion_benchmark.py expand --data D --snapshot S.json \
        --claude-cli haiku --confirm-live
    # 2. embed products and queries once and cache the vectors (needs numpy and sentence-transformers)
    PYTHONPATH=. <venv>/bin/python ../../scripts/wands_query_expansion_benchmark.py embed --data D --model M --cache C
    # 3. score
    PYTHONPATH=. <venv>/bin/python ../../scripts/wands_query_expansion_benchmark.py score --data D \
        --snapshot S.json --cache C --out report.json

Methods: BM25; BM25 + suggestions; dense; BM25 + dense (RRF); BM25 + dense + suggestions. Suggestions follow the
service wiring: up to 3 extra lexical sources, top 10 each, fused by RRF (k=60, equal weights). A control attaches each
query's suggestions to a different query. Queries are split by token count (1, 2 to 3, 4 or more) as a proxy for
head, torso and tail: WANDS has no query frequencies. Gains Exact 1.0, Partial 0.5 are assumed, as in
`wands_embedding_benchmark.py`. Nothing is tuned. Benchmark direction only.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

import wands_embedding_benchmark as base  # noqa: E402

from app.evaluation.offline_evaluation import (  # noqa: E402
    MAX_SUGGESTIONS,
    SUGGESTION_DEPTH,
    paired_bootstrap,
    suggestions_for,
)
from app.evaluation.product_search import Bm25Retriever  # noqa: E402
from app.intelligence.cache import normalize_query  # noqa: E402

DOMAIN = "home furniture and decor products"
SEGMENTS = (("1 word", 1, 1), ("2-3 words", 2, 3), ("4+ words", 4, 10_000))


def weighted_rrf(lists: list[list[str]], weights: list[float], k: int = 100) -> list[str]:
    scores: dict[str, float] = defaultdict(float)
    for ranked, weight in zip(lists, weights):
        for rank, pid in enumerate(ranked, start=1):
            scores[pid] += weight / (base.RRF_K + rank)
    return [pid for pid, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:k]]


def load(data: Path) -> tuple[list[dict[str, str]], list[dict[str, str]], dict[str, dict[str, float]]]:
    queries = base.read_rows(data / "query.csv")
    products = base.read_rows(data / "product.csv")
    judged: dict[str, dict[str, float]] = defaultdict(dict)
    for row in base.read_rows(data / "label.csv"):
        judged[row["query_id"]][row["product_id"]] = base.GAINS[row["label"]]
    return [q for q in queries if judged.get(q["query_id"])], products, judged


def expand(args: argparse.Namespace) -> int:
    if not args.confirm_live:
        print("refusing to run: this sends query text to a live model; pass --confirm-live")
        return 2
    from app.intelligence.claude_cli_provider import ClaudeCliQueryUnderstandingProvider  # noqa: PLC0415
    from app.intelligence.guardrail import CatalogGroundingGuardrail  # noqa: PLC0415
    from app.intelligence.precompute import run_offline_query_understanding_batch, save_snapshot  # noqa: PLC0415

    queries, products, _ = load(args.data)
    provider = ClaudeCliQueryUnderstandingProvider(args.claude_cli, max_requests=args.max_requests, domain=DOMAIN)
    vocabulary = CatalogGroundingGuardrail(terms=(p["product_name"] for p in products))
    started = time.monotonic()
    snapshot = run_offline_query_understanding_batch(
        [q["query"] for q in queries], provider, source=provider.cache_name, vocabulary=vocabulary
    )
    save_snapshot(snapshot, args.snapshot)
    print(json.dumps({
        "queries": len(queries), "entries_kept": len(snapshot.entries), "skipped": dict(snapshot.skipped),
        "requests_sent": provider.requests_sent, "list_cost_usd": round(provider.list_cost_usd, 4),
        "seconds": round(time.monotonic() - started, 1),
    }, indent=2, sort_keys=True))
    return 0


def embed(args: argparse.Namespace) -> int:
    import numpy as np  # noqa: PLC0415
    from sentence_transformers import SentenceTransformer  # noqa: PLC0415

    queries, products, _ = load(args.data)
    model = SentenceTransformer(
        args.model, trust_remote_code=True,
        config_kwargs={"use_memory_efficient_attention": False, "unpad_inputs": False},
    )
    model.max_seq_length = 256
    started = time.monotonic()
    docs = model.encode([base.document_text(p) for p in products], batch_size=32, normalize_embeddings=True,
                        convert_to_numpy=True, show_progress_bar=False)
    qvecs = model.encode(["query: " + q["query"] for q in queries], batch_size=32, normalize_embeddings=True,
                         convert_to_numpy=True, show_progress_bar=False)
    args.cache.mkdir(parents=True, exist_ok=True)
    np.save(args.cache / "docs.npy", docs.astype(np.float32))
    np.save(args.cache / "queries.npy", qvecs.astype(np.float32))
    print(json.dumps({"products": len(products), "queries": len(queries), "seconds": round(time.monotonic() - started, 1)}))
    return 0


def score(args: argparse.Namespace) -> int:
    import numpy as np  # noqa: PLC0415

    from app.intelligence.precompute import load_snapshot  # noqa: PLC0415

    queries, products, judged = load(args.data)
    snapshot = load_snapshot(args.snapshot)
    docs = np.load(args.cache / "docs.npy")
    qvecs = np.load(args.cache / "queries.npy")
    if docs.shape[0] != len(products) or qvecs.shape[0] != len(queries):
        raise SystemExit("cached vectors do not match the data; rerun embed")
    ids = [p["product_id"] for p in products]
    bm25 = Bm25Retriever([
        SimpleNamespace(product_id=p["product_id"], title=p["product_name"], brand="", color="",
                        bullets=p["product_features"], description=p["product_description"])
        for p in products
    ])  # type: ignore[arg-type]
    scores = qvecs @ docs.T
    entries = snapshot.entries
    keys = sorted(entries)
    rotated = {key: entries[keys[(i + 1) % len(keys)]] for i, key in enumerate(keys)} if keys else {}

    def extra_lists(text: str, source: dict) -> list[list[str]]:
        entry = source.get(normalize_query(text))
        return [list(bm25(s, SUGGESTION_DEPTH))[:SUGGESTION_DEPTH] for s in suggestions_for(entry, MAX_SUGGESTIONS)]

    w = args.suggestion_weight
    names = ("bm25", "bm25_suggestions", "bm25_control", "dense", "fusion", "fusion_suggestions", "fusion_control")
    per: dict[str, list[float]] = {n: [] for n in names}
    for qi, q in enumerate(queries):
        gains = judged[q["query_id"]]
        top = np.argpartition(-scores[qi], 100)[:100]
        dense = [ids[i] for i in top[np.argsort(-scores[qi][top])]]
        lexical = bm25(q["query"], 100)
        real, wrong = extra_lists(q["query"], entries), extra_lists(q["query"], rotated)
        runs = {
            "bm25": lexical,
            "bm25_suggestions": weighted_rrf([lexical, *real], [1.0, *[w] * len(real)]),
            "bm25_control": weighted_rrf([lexical, *wrong], [1.0, *[w] * len(wrong)]),
            "dense": dense,
            "fusion": base.rrf([lexical, dense], 100),
            "fusion_suggestions": weighted_rrf([lexical, dense, *real], [1.0, 1.0, *[w] * len(real)]),
            "fusion_control": weighted_rrf([lexical, dense, *wrong], [1.0, 1.0, *[w] * len(wrong)]),
        }
        for name, ranked in runs.items():
            per[name].append(base.ndcg_at_k(ranked, gains))

    lengths = [len(q["query"].split()) for q in queries]

    def block(name: str, against: str, indices: list[int]) -> dict[str, object]:
        if not indices:
            return {"queries": 0}
        deltas = [per[name][i] - per[against][i] for i in indices]
        low, high = paired_bootstrap(deltas)
        return {
            "queries": len(indices),
            "ndcg": round(sum(per[name][i] for i in indices) / len(indices), 4),
            "reference_ndcg": round(sum(per[against][i] for i in indices) / len(indices), 4),
            "delta": round(sum(deltas) / len(deltas), 4),
            "delta_95ci": [round(low, 4), round(high, 4)],
            "wins": sum(1 for d in deltas if d > 1e-9),
            "losses": sum(1 for d in deltas if d < -1e-9),
        }

    covered = [i for i, q in enumerate(queries) if normalize_query(q["query"]) in entries]
    comparisons = {
        "bm25_suggestions_vs_bm25": ("bm25_suggestions", "bm25"),
        "bm25_control_vs_bm25": ("bm25_control", "bm25"),
        "fusion_suggestions_vs_fusion": ("fusion_suggestions", "fusion"),
        "fusion_control_vs_fusion": ("fusion_control", "fusion"),
        "fusion_vs_bm25": ("fusion", "bm25"),
        "dense_vs_bm25": ("dense", "bm25"),
    }
    everything = list(range(len(queries)))
    report: dict[str, object] = {
        "dataset": "WANDS (Chen et al., ECIR 2022), MIT",
        "queries": len(queries),
        "queries_with_suggestions": len(covered),
        "suggestion_weight": w,
        "snapshot_source": snapshot.source,
        "snapshot_skipped": dict(snapshot.skipped),
        "mean_ndcg_at_10": {n: round(sum(v) / len(v), 4) for n, v in per.items()},
        "overall": {c: block(a, b, everything) for c, (a, b) in comparisons.items()},
        "by_segment": {
            label: {
                "queries": sum(1 for n in lengths if lo <= n <= hi),
                **{c: block(a, b, [i for i, n in enumerate(lengths) if lo <= n <= hi]) for c, (a, b) in comparisons.items()},
            }
            for label, lo, hi in SEGMENTS
        },
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report["mean_ndcg_at_10"], indent=2, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wands_query_expansion_benchmark")
    sub = parser.add_subparsers(dest="command", required=True)
    e = sub.add_parser("expand")
    e.add_argument("--data", type=Path, required=True)
    e.add_argument("--snapshot", type=Path, required=True)
    e.add_argument("--claude-cli", metavar="MODEL", required=True)
    e.add_argument("--max-requests", type=int, default=600)
    e.add_argument("--confirm-live", action="store_true")
    m = sub.add_parser("embed")
    m.add_argument("--data", type=Path, required=True)
    m.add_argument("--model", required=True)
    m.add_argument("--cache", type=Path, required=True)
    s = sub.add_parser("score")
    s.add_argument("--data", type=Path, required=True)
    s.add_argument("--snapshot", type=Path, required=True)
    s.add_argument("--cache", type=Path, required=True)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--suggestion-weight", type=float, default=1.0, help="RRF weight of each suggestion list (service: 1.0)")
    args = parser.parse_args(argv)
    return {"expand": expand, "embed": embed, "score": score}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
