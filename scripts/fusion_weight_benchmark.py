"""Offline test of weighted reciprocal-rank fusion: how much should the embedding model count against BM25?

Not part of the service and not run in CI. Uses vectors cached by `wands_embedding_benchmark.py --cache` (or the
`embed` step of `wands_query_expansion_benchmark.py`), so no model runs here. Run from the service directory:

    cd services/discovery-api
    PYTHONPATH=. <venv>/bin/python ../../scripts/fusion_weight_benchmark.py --data D --cache C --out report.json

Fusion score of a product = 1 / (60 + BM25 rank) + w / (60 + model rank), over the top 100 of each list. The grid of
model weights w is fixed in advance. Held-out choice: queries are split in two halves by a seeded shuffle; the weight
that scores best on one half is applied to the other, and the other way round, so every query is scored by a weight
chosen without it. The held-out run is compared with equal-weight fusion (w=1), with the model alone and with BM25,
by paired bootstrap. The per-weight table uses all queries and is descriptive only. Benchmark direction only.

BM25 tokenizer: `[a-z0-9]+` by default; --bm25-unicode for Unicode words; --bm25-bigrams for the service's own
lexical tokenizer (`app.search.lexical`), which splits kana and CJK runs into overlapping character pairs.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

import wands_embedding_benchmark as base  # noqa: E402

from app.evaluation.offline_evaluation import paired_bootstrap  # noqa: E402
from app.evaluation.product_search import Bm25Retriever  # noqa: E402
from app.search.lexical import _tokens as service_tokens  # noqa: E402

WEIGHTS = (0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0)
DEPTH = 100


def weighted_rrf(lexical: list[str], dense: list[str], w: float, k: int = DEPTH) -> list[str]:
    scores: dict[str, float] = defaultdict(float)
    for rank, pid in enumerate(lexical, start=1):
        scores[pid] += 1.0 / (base.RRF_K + rank)
    for rank, pid in enumerate(dense, start=1):
        scores[pid] += w / (base.RRF_K + rank)
    return [pid for pid, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:k]]


def compare(a: list[float], b: list[float]) -> dict[str, object]:
    deltas = [x - y for x, y in zip(a, b)]
    low, high = paired_bootstrap(deltas)
    return {
        "delta": round(sum(deltas) / len(deltas), 4),
        "delta_95ci": [round(low, 4), round(high, 4)],
        "wins": sum(1 for d in deltas if d > 1e-9),
        "losses": sum(1 for d in deltas if d < -1e-9),
    }


def add_data_arguments(parser: argparse.ArgumentParser) -> None:
    """Arguments shared with scripts that reuse the per-query scores (for example query_bucket_benchmark.py)."""
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True, help="directory with docs.npy and queries.npy")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--label", default="")
    parser.add_argument("--partial-gain", type=float, default=0.5)
    tokenizer = parser.add_mutually_exclusive_group()
    tokenizer.add_argument("--bm25-unicode", action="store_true")
    tokenizer.add_argument("--bm25-bigrams", action="store_true",
                           help="the service tokenizer: Unicode words, kana and CJK runs as character pairs")
    parser.add_argument("--bm25-cjk-chars", action="store_true")


def check_data_arguments(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.bm25_bigrams and args.bm25_cjk_chars:
        parser.error("--bm25-bigrams already splits CJK text; do not combine it with --bm25-cjk-chars")


def tokenizer_name(args: argparse.Namespace) -> str:
    return "unicode" if args.bm25_unicode else "service-bigrams" if args.bm25_bigrams else "a-z0-9"


def score_queries(args: argparse.Namespace) -> tuple[list[dict[str, str]], int, dict[str, list[float]], Bm25Retriever]:
    """nDCG@10 per query for BM25, the model alone and fusion at every weight in WEIGHTS, in query order."""
    base.GAINS["Partial"] = args.partial_gain
    queries = base.read_rows(args.data / "query.csv")
    products = base.read_rows(args.data / "product.csv")
    judged: dict[str, dict[str, float]] = defaultdict(dict)
    for row in base.read_rows(args.data / "label.csv"):
        judged[row["query_id"]][row["product_id"]] = base.GAINS[row["label"]]
    known = {p["product_id"] for p in products}
    judged = {q: {p: g for p, g in d.items() if p in known} for q, d in judged.items()}
    queries = [q for q in queries if judged.get(q["query_id"])]
    docs, qvecs = np.load(args.cache / "docs.npy"), np.load(args.cache / "queries.npy")
    if docs.shape[0] != len(products) or qvecs.shape[0] != len(queries):
        raise SystemExit("cached vectors do not match the data")

    if args.bm25_unicode:
        Bm25Retriever._tokens = staticmethod(lambda text: re.findall(r"\w+", text.lower()))  # type: ignore[method-assign]
    elif args.bm25_bigrams:
        Bm25Retriever._tokens = staticmethod(lambda text: list(service_tokens(text)))  # type: ignore[method-assign]
    prep = base.cjk_chars if args.bm25_cjk_chars else (lambda t: t)
    bm25 = Bm25Retriever([
        SimpleNamespace(product_id=p["product_id"], title=prep(p["product_name"]), brand="", color="",
                        bullets=prep(p["product_features"]), description=prep(p["product_description"]))
        for p in products
    ])  # type: ignore[arg-type]
    ids = [p["product_id"] for p in products]
    scores = qvecs @ docs.T

    per: dict[str, list[float]] = {"bm25": [], "dense": [], **{f"w{w}": [] for w in WEIGHTS}}
    for qi, q in enumerate(queries):
        gains = judged[q["query_id"]]
        top = np.argpartition(-scores[qi], DEPTH)[:DEPTH]
        dense = [ids[i] for i in top[np.argsort(-scores[qi][top])]]
        lexical = bm25(prep(q["query"]), DEPTH)
        per["bm25"].append(base.ndcg_at_k(lexical, gains))
        per["dense"].append(base.ndcg_at_k(dense, gains))
        for w in WEIGHTS:
            per[f"w{w}"].append(base.ndcg_at_k(weighted_rrf(lexical, dense, w), gains))
    return queries, len(products), per, bm25


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fusion_weight_benchmark")
    add_data_arguments(parser)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args(argv)
    check_data_arguments(parser, args)
    queries, product_count, per, _ = score_queries(args)

    n = len(queries)
    order = list(range(n))
    random.Random(args.seed).shuffle(order)
    halves = [sorted(order[: n // 2]), sorted(order[n // 2 :])]
    held = [0.0] * n
    chosen = []
    for fit, apply in ((halves[0], halves[1]), (halves[1], halves[0])):
        best = max(WEIGHTS, key=lambda w: (sum(per[f"w{w}"][i] for i in fit), -abs(w - 1.0)))
        chosen.append(best)
        for i in apply:
            held[i] = per[f"w{best}"][i]

    def mean(values: list[float]) -> float:
        return round(sum(values) / len(values), 4)

    report = {
        "data": args.label or str(args.data.name),
        "queries": n,
        "products": product_count,
        "partial_gain": args.partial_gain,
        "bm25_tokenizer": tokenizer_name(args),
        "bm25_cjk_chars": args.bm25_cjk_chars,
        "ndcg_at_10_all_queries": {k: mean(v) for k, v in per.items()},
        "held_out": {
            "weights_chosen_per_half": chosen,
            "ndcg_at_10": mean(held),
            "vs_equal_fusion": compare(held, per["w1.0"]),
            "vs_dense": compare(held, per["dense"]),
            "vs_bm25": compare(held, per["bm25"]),
        },
        "dense_vs_equal_fusion": compare(per["dense"], per["w1.0"]),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("data", "ndcg_at_10_all_queries", "held_out")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
