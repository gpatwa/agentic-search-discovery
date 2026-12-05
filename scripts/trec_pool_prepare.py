"""Build a small evaluation pool from the TREC Product Search corpus in the WANDS file layout.

Not part of the service. Samples N judged queries from a year's query and qrels files with a fixed seed and keeps every
product judged for them (the corpus has about 1.1 million products, too many to embed here), so retrieval runs over a
pool of tens of thousands of products: compare methods with each other, and do not read absolute scores as
catalogue-scale numbers. Grades 0 to 3 map to labels: 3 Exact, 1 or 2 Partial (run the benchmark with
`--partial-gain 0.5` to approximate linear gains), 0 Irrelevant. Some corpus texts are letter-spaced ("P r o d u c t");
this script closes those up before use. English only. The data stays outside the repository.

    python3 scripts/trec_pool_prepare.py --data <trec dir> --year 2023 --queries 60 --out <dir>
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import random
import re
from collections import defaultdict
from pathlib import Path

LABEL = {3: "Exact", 2: "Partial", 1: "Partial", 0: "Irrelevant", -1: "Irrelevant"}
WORD_GAP = "\x00"


def unspace(text: str) -> str:
    """Close up letter-spaced text: three spaces mark a word break and one space sits between letters."""
    tokens = text.split()
    if tokens and sum(len(t) == 1 for t in tokens) / len(tokens) > 0.6:
        return re.sub(r"(?<=\S) (?=\S)", "", text.replace("   ", WORD_GAP)).replace(WORD_GAP, " ")
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="trec_pool_prepare")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--year", choices=("2023", "2024"), default="2023")
    parser.add_argument("--queries", type=int, default=60)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    qrels_name = "2023-product-qrels.txt" if args.year == "2023" else "2024-qrels.txt"
    judged: dict[str, dict[str, int]] = defaultdict(dict)
    for line in (args.data / qrels_name).read_text(encoding="utf-8").splitlines():
        qid, _zero, docid, grade = line.split()
        judged[qid][docid] = int(grade)
    texts = {}
    for line in (args.data / f"{args.year}-test-queries.tsv").read_text(encoding="utf-8").splitlines():
        qid, _, text = line.partition("\t")
        if qid in judged and text.strip():
            texts[qid] = text
    keep = sorted(random.Random(args.seed).sample(sorted(texts), min(args.queries, len(texts))))
    wanted = {docid for qid in keep for docid in judged[qid]}
    args.out.mkdir(parents=True, exist_ok=True)
    found = 0
    with gzip.open(args.data / "corpus.jsonl.gz", "rt", encoding="utf-8") as corpus, (
        args.out / "product.csv"
    ).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(["product_id", "product_name", "product_class", "product_description", "product_features"])
        for line in corpus:
            row = json.loads(line)
            docid = str(row["docid"])
            if docid in wanted:
                writer.writerow([docid, unspace(row.get("title", "")), "", unspace(row.get("text", ""))[:2000], ""])
                found += 1
    with (args.out / "query.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(["query_id", "query"])
        writer.writerows((qid, texts[qid]) for qid in keep)
    with (args.out / "label.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(["query_id", "product_id", "label"])
        for qid in keep:
            writer.writerows((qid, docid, LABEL[g]) for docid, g in judged[qid].items())
    print(f"{args.year}: {len(keep)} queries, {found} of {len(wanted)} judged products found in the corpus")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
