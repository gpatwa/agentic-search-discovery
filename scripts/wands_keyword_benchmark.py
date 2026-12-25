"""Keyword matching and product type on WANDS (Wayfair, MIT), through the service's own code on a live OpenSearch.

Not part of the service and not run in CI. Run it from the service directory, against a local OpenSearch:

    cd services/discovery-api
    PYTHONPATH=. python3 ../../scripts/wands_keyword_benchmark.py \
        --data <dir with query.csv, label.csv, product.csv> --out report.json [--baseline earlier.json]

Data: WANDS, Chen et al., ECIR 2022, https://github.com/wayfair/wands (MIT). The files stay outside the repository.
The products go into a temporary index made by the service's own mapping and loader (title, description, bullets and
attributes.category = product_class), and every query with judgments runs through ``search_page`` with the category
searched. Scoring: graded nDCG@10 with gains Exact 1.0, Partial 0.5 (assumed values, as in
``wands_embedding_benchmark.py``); unjudged products count as irrelevant. ``--baseline`` takes an earlier ``--out``
report and adds a paired bootstrap interval for the difference per query. The index is deleted at the end; an index
that already exists is never touched.
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path

from app.evaluation.offline_evaluation import paired_bootstrap
from app.evaluation.product_search import ndcg_at_k
from app.ingest import ProductRecord
from app.opensearch.client import OpenSearchClient
from app.opensearch.products import load_products, search_page

GAINS = {"Exact": 1.0, "Partial": 0.5, "Irrelevant": 0.0}
K = 10


def read_rows(path: Path) -> list[dict[str, str]]:
    csv.field_size_limit(sys.maxsize)
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


def to_record(row: Mapping[str, str]) -> ProductRecord:
    """One WANDS product, cut to the service's field limits."""
    category = row["product_class"].strip()[:255].strip()
    return ProductRecord(
        product_id=row["product_id"], locale="us",
        title=row["product_name"].strip()[:500] or row["product_id"],
        description=row["product_description"][:20000], bullets=row["product_features"][:20000],
        attributes={"category": category} if category else {},
    )


def summarize(scores: Mapping[str, float], totals: Sequence[int]) -> dict[str, object]:
    return {
        "queries": len(scores),
        "ndcg_at_10": sum(scores.values()) / len(scores) if scores else 0.0,
        "queries_under_10_results": sum(1 for total in totals if total < K),
        "zero_result_queries": sum(1 for total in totals if total == 0),
        "median_total": statistics.median(totals) if totals else 0,
        "per_query": dict(scores),
    }


def compare(scores: Mapping[str, float], baseline: Mapping[str, float]) -> dict[str, object]:
    """This run minus the baseline over the queries both scored."""
    shared = sorted(set(scores) & set(baseline))
    deltas = [scores[q] - baseline[q] for q in shared]
    low, high = paired_bootstrap(deltas)
    return {"queries": len(shared), "ndcg_at_10_difference": sum(deltas) / len(deltas) if deltas else 0.0,
            "ci95": [low, high]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wands_keyword_benchmark")
    parser.add_argument("--data", type=Path, required=True, help="directory with query.csv, product.csv, label.csv")
    parser.add_argument("--opensearch", default="http://127.0.0.1:9200")
    parser.add_argument("--index", default="wands-keyword-benchmark", help="temporary; must not exist yet")
    parser.add_argument("--baseline", type=Path, help="an earlier --out report to compare with")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    judged: dict[str, dict[str, str]] = defaultdict(dict)
    for row in read_rows(args.data / "label.csv"):
        judged[row["query_id"]][row["product_id"]] = row["label"]
    queries = [q for q in read_rows(args.data / "query.csv") if judged.get(q["query_id"])]
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))["per_query"] if args.baseline else None

    client = OpenSearchClient(args.opensearch, timeout=60.0)
    if client.index_exists(args.index):
        print(f"refusing to run: the index '{args.index}' already exists", file=sys.stderr)
        return 2
    scores: dict[str, float] = {}
    totals: list[int] = []
    try:
        records = (to_record(row) for row in read_rows(args.data / "product.csv"))
        evidence = load_products(client, records, args.index)
        if evidence.failed:
            print(f"{len(evidence.failed)} products were not indexed", file=sys.stderr)
            return 1
        for q in queries:
            page = search_page(client, q["query"], page_size=K, index=args.index, searchable=("category",))
            ranked = [hit.product_id for hit in page.hits]
            scores[q["query_id"]] = ndcg_at_k(ranked, judged[q["query_id"]], GAINS, K)
            totals.append(page.total)
    finally:
        if client.index_exists(args.index):
            client.delete_index(args.index)

    report = summarize(scores, totals)
    if baseline is not None:
        report["against_baseline"] = compare(scores, baseline)
    print(json.dumps({k: v for k, v in report.items() if k != "per_query"}, indent=2))
    if args.out:
        args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
