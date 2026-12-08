"""Stand-in for a head/torso/tail analysis: how BM25, the model and fusion do on short, middle and long queries.

Not part of the service and not run in CI. **This is not a traffic analysis.** Head, torso and tail are defined by how
often real users search a query, and no benchmark set here has query frequencies. Two proxies stand in, each splitting
a set's queries into thirds by rank:

- length: number of tokens from the service's lexical tokenizer (words; character pairs in Japanese and Chinese).
  Short queries stand in for head-like ("sofa"), long ones for tail-like ("grey velvet 3 seat sofa with chaise").
- specificity: inverse document frequency of the query's rarest term in the BM25 index. Low means every term is common
  (broad); high means at least one rare term, such as a model number or a brand (specific).

Within each third it reports mean nDCG@10 for BM25, the model, equal fusion (w=1) and the service default (w=3), and
paired-bootstrap intervals for the differences that matter for the defaults. Uses the same data, cached vectors and
per-query scores as `fusion_weight_benchmark.py`. Run from the service directory:

    cd services/discovery-api
    PYTHONPATH=. <venv>/bin/python ../../scripts/query_bucket_benchmark.py --data D --cache C --out report.json
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fusion_weight_benchmark as fusion  # noqa: E402

from app.search.lexical import _tokens as service_tokens  # noqa: E402

BUCKETS = ("short_or_broad", "middle", "long_or_specific")
COMPARISONS = {
    "model_vs_bm25": ("dense", "bm25"),
    "w3_vs_bm25": ("w3.0", "bm25"),
    "w3_vs_equal": ("w3.0", "w1.0"),
    "w3_vs_model": ("w3.0", "dense"),
}


def thirds(values: list[float], tiebreak: list[str]) -> list[int]:
    """Bucket 0, 1 or 2 per item: the lowest third of values, the middle third and the highest third, by rank."""
    order = sorted(range(len(values)), key=lambda i: (values[i], tiebreak[i]))
    bucket = [0] * len(values)
    for rank, index in enumerate(order):
        bucket[index] = min(2, rank * 3 // len(values))
    return bucket


def rarest_idf(bm25: fusion.Bm25Retriever, query: str) -> float:
    """IDF of the query's rarest indexed term, with the BM25 formula; 0 if no term is in the index."""
    n = len(bm25._ids)  # noqa: SLF001 - offline benchmark reads the index it built
    best = 0.0
    for term in bm25._tokens(query):  # noqa: SLF001
        postings = bm25._postings.get(term)  # noqa: SLF001
        if postings:
            df = len(postings)
            best = max(best, math.log(1 + (n - df + 0.5) / (df + 0.5)))
    return best


def summarise(per: dict[str, list[float]], members: list[int]) -> dict[str, object]:
    def mean(name: str) -> float:
        return round(sum(per[name][i] for i in members) / len(members), 4)

    out: dict[str, object] = {
        "queries": len(members),
        "ndcg_at_10": {"bm25": mean("bm25"), "model": mean("dense"), "equal_w1": mean("w1.0"), "default_w3": mean("w3.0")},
    }
    for label, (a, b) in COMPARISONS.items():
        out[label] = fusion.compare([per[a][i] for i in members], [per[b][i] for i in members])
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="query_bucket_benchmark")
    fusion.add_data_arguments(parser)
    args = parser.parse_args(argv)
    fusion.check_data_arguments(parser, args)
    queries, product_count, per, bm25 = fusion.score_queries(args)

    ids = [q["query_id"] for q in queries]
    lengths = [float(len(service_tokens(q["query"]))) for q in queries]
    specificity = [rarest_idf(bm25, q["query"]) for q in queries]
    report: dict[str, object] = {
        "data": args.label or str(args.data.name),
        "queries": len(queries),
        "products": product_count,
        "partial_gain": args.partial_gain,
        "bm25_tokenizer": fusion.tokenizer_name(args),
        "note": "proxy buckets, not query frequency; thirds by rank within this set",
        "all_queries": summarise(per, list(range(len(queries)))),
    }
    for proxy, values in (("length", lengths), ("specificity", specificity)):
        bucket = thirds(values, ids)
        section: dict[str, object] = {}
        for b, name in enumerate(BUCKETS):
            members = [i for i in range(len(queries)) if bucket[i] == b]
            spread = [values[i] for i in members]
            section[name] = {"range": [round(min(spread), 2), round(max(spread), 2)], **summarise(per, members)}
        report[proxy] = section

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for proxy in ("length", "specificity"):
        print(f"{report['data']} by {proxy}:")
        for name in BUCKETS:
            row = report[proxy][name]  # type: ignore[index]
            ndcg = row["ndcg_at_10"]
            print(f"  {name:17} range {row['range']}  n={row['queries']}  bm25 {ndcg['bm25']}  model {ndcg['model']}  "
                  f"w1 {ndcg['equal_w1']}  w3 {ndcg['default_w3']}  w3-w1 {row['w3_vs_equal']['delta']} "
                  f"{row['w3_vs_equal']['delta_95ci']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
