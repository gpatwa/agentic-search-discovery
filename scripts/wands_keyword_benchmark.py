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

Spelling is corrected first, as in the service. ``--typos SEED`` puts one typing error (a letter missing, doubled,
swapped with the next or hit beside its key) in one word of each query, to measure that.

The report also groups what keeps each query from a perfect score by one main cause (``CAUSES``, first that applies)
and lists the worst queries. The causes are simple rules over the grades, a guide for choosing the next fix and not a
proof: a cause's ``lost`` is the most nDCG@10 could rise if every one of its queries became perfect.
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import statistics
import sys
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

from app.evaluation.offline_evaluation import paired_bootstrap
from app.evaluation.product_search import ndcg_at_k
from app.ingest import ProductRecord
from app.opensearch.client import OpenSearchClient
from app.opensearch.products import correct_query, load_products, search_page
from app.query.product_type import fold_words

GAINS = {"Exact": 1.0, "Partial": 0.5, "Irrelevant": 0.0}
K = 10
CAUSES = {
    "not graded": "at least half of the results shown have no grade, so the score says little",
    "unknown word": "a query word is in no product: a misspelling, or something the catalogue does not have",
    "wrong type": "the query was read as a product type that none of its best products has",
    "other words": "most of its best products lack a word of the query",
    "order": "the words and the type fit, but weaker products rank first",
}
TEXT_COLUMNS = ("product_name", "product_class", "product_description", "product_features")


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


_KEYS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")


def misspell(query: str, rng: random.Random) -> str:
    """One typing error, never in the first letter, in one word of at least 4 letters; the query as is without one."""
    found = list(re.finditer(r"\b[a-zA-Z]{4,}\b", query))
    if not found:
        return query
    match = rng.choice(found)
    word = match.group().lower()
    wrong = word
    while wrong == word:
        i = rng.randrange(1, len(word))
        row = next(keys for keys in _KEYS if word[i] in keys)
        at = row.index(word[i])
        beside = rng.choice([row[k] for k in (at - 1, at + 1) if 0 <= k < len(row)])
        wrong = rng.choice((
            word[:i] + word[i + 1:], word[:i] + word[i] + word[i:], word[:i] + beside + word[i + 1:],
            word[:i] + word[i + 1:i + 2] + word[i] + word[i + 2:],
        ))
    return query[: match.start()] + wrong + query[match.end():]


def diagnose(
    query: str, ranked: Sequence[str], grades: Mapping[str, str], read_as: str | None,
    words: Mapping[str, Collection[str]], types: Mapping[str, Collection[str]], vocabulary: Collection[str],
) -> str:
    """The first cause in ``CAUSES`` that applies. ``words`` and ``types`` are per product; ``read_as`` is the type."""
    if sum(1 for p in ranked[:K] if p not in grades) * 2 >= max(len(ranked[:K]), 1):
        return "not graded"
    asked = set(fold_words(query))
    if asked - set(vocabulary):
        return "unknown word"
    best_grade = max(grades.values(), key=lambda label: GAINS[label])
    best = [p for p, label in grades.items() if label == best_grade]
    if read_as is not None and not any(set(read_as.split("|")) & set(types[p]) for p in best):
        return "wrong type"
    if sum(1 for p in best if asked - set(words[p])) * 2 > len(best):
        return "other words"
    return "order"


def summarize_causes(scores: Mapping[str, float], causes: Mapping[str, str]) -> dict[str, dict[str, float]]:
    """Per cause, its queries below a perfect score and the nDCG@10 they lose together."""
    lost: Counter[str] = Counter()
    count: Counter[str] = Counter()
    for q, cause in causes.items():
        if scores[q] < 1.0:
            count[cause] += 1
            lost[cause] += (1.0 - scores[q]) / len(scores)
    return {cause: {"queries": count[cause], "lost": lost[cause]} for cause in CAUSES}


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
    parser.add_argument("--typos", type=int, metavar="SEED", help="misspell one word of each query")
    parser.add_argument("--worst", type=int, default=30, help="how many of the worst queries to list")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    judged: dict[str, dict[str, str]] = defaultdict(dict)
    for row in read_rows(args.data / "label.csv"):
        judged[row["query_id"]][row["product_id"]] = row["label"]
    queries = [q for q in read_rows(args.data / "query.csv") if judged.get(q["query_id"])]
    if args.typos is not None:
        rng = random.Random(args.typos)
        queries = [{**q, "query": misspell(q["query"], rng)} for q in queries]
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))["per_query"] if args.baseline else None

    products = read_rows(args.data / "product.csv")
    words = {p["product_id"]: set(fold_words(" ".join(p[c] or "" for c in TEXT_COLUMNS))) for p in products}
    types = {p["product_id"]: set((p["product_class"] or "").split("|")) - {""} for p in products}
    vocabulary = set().union(*words.values())

    client = OpenSearchClient(args.opensearch, timeout=60.0)
    if client.index_exists(args.index):
        print(f"refusing to run: the index '{args.index}' already exists", file=sys.stderr)
        return 2
    scores: dict[str, float] = {}
    totals: list[int] = []
    details: dict[str, dict[str, object]] = {}
    try:
        records = (to_record(row) for row in products)
        evidence = load_products(client, records, args.index)
        if evidence.failed:
            print(f"{len(evidence.failed)} products were not indexed", file=sys.stderr)
            return 1
        for q in queries:
            corrected = correct_query(client, args.index, q["query"], searchable=("category",))
            page = search_page(client, corrected or q["query"], page_size=K, index=args.index, searchable=("category",))
            ranked = [hit.product_id for hit in page.hits]
            grades = judged[q["query_id"]]
            scores[q["query_id"]] = ndcg_at_k(ranked, grades, GAINS, K)
            totals.append(page.total)
            read_as = page.understood.types[0].value if page.understood else None
            details[q["query_id"]] = {
                "query": q["query"], "corrected": corrected, "ndcg_at_10": scores[q["query_id"]], "total": page.total, "read_as": read_as,
                "cause": diagnose(corrected or q["query"], ranked, grades, read_as, words, types, vocabulary),
                "top": [{"title": hit.title, "grade": grades.get(hit.product_id)} for hit in page.hits[:3]],
            }
    finally:
        if client.index_exists(args.index):
            client.delete_index(args.index)

    report = summarize(scores, totals)
    report["corrected_queries"] = sum(1 for d in details.values() if d["corrected"])
    report["causes"] = summarize_causes(scores, {q: str(d["cause"]) for q, d in details.items()})
    worst = sorted(details.values(), key=lambda d: (d["ndcg_at_10"], d["query"]))
    if baseline is not None:
        report["against_baseline"] = compare(scores, baseline)
    print(json.dumps({k: v for k, v in report.items() if k != "per_query"}, indent=2))
    report["worst"] = worst
    print(f"\nWorst {args.worst} with enough grades (score, cause, query, read as):")
    for d in [d for d in worst if d["cause"] != "not graded"][: args.worst]:
        print(f"{d['ndcg_at_10']:.2f}  {d['cause']:<12}  {d['query']}  [{d['read_as'] or '-'}]")
    if args.out:
        args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
