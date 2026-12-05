"""Build small per-locale evaluation pools from ESCI (Reddy et al. 2022) in the WANDS file layout.

Not part of the service. Needs pandas and pyarrow. For one locale it takes the test-split queries of the reduced
('small') version, samples N of them with a fixed seed, and writes query.csv, label.csv and product.csv in the layout
`wands_embedding_benchmark.py` reads. The product pool is every product judged for the sampled queries, so retrieval
runs over a pool of a few thousand products rather than the whole catalogue: compare methods with each other, and do
not read absolute scores as catalogue-scale numbers. Labels map E to Exact, S to Partial and C or I to Irrelevant
(ESCI's C gain of 0.01 is treated as 0). Run the benchmark with `--partial-gain 0.1` to use ESCI's Substitute gain.
The data stays outside the repository. Internal evaluation use only.

    python3 scripts/esci_pool_prepare.py --data <esci dir> --locale jp --queries 300 --out <dir>
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import pandas as pd

LABELS = {"E": "Exact", "S": "Partial", "C": "Irrelevant", "I": "Irrelevant"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="esci_pool_prepare")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--locale", choices=("us", "es", "jp"), required=True)
    parser.add_argument("--queries", type=int, default=300)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    examples = pd.read_parquet(args.data / "examples.parquet")
    examples = examples[
        (examples.product_locale == args.locale) & (examples.small_version == 1) & (examples.split == "test")
    ]
    query_ids = sorted(examples.query_id.unique())
    keep = set(pd.Series(query_ids).sample(n=min(args.queries, len(query_ids)), random_state=args.seed))
    examples = examples[examples.query_id.isin(keep)]
    products = pd.read_parquet(
        args.data / "products.parquet",
        filters=[("product_locale", "==", args.locale)],
    )
    products = products[products.product_id.isin(set(examples.product_id))]
    args.out.mkdir(parents=True, exist_ok=True)

    def text(value: object) -> str:
        return "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)

    with (args.out / "query.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(["query_id", "query"])
        for query_id, query in examples.drop_duplicates("query_id")[["query_id", "query"]].itertuples(index=False):
            writer.writerow([query_id, query])
    with (args.out / "label.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(["query_id", "product_id", "label"])
        for query_id, product_id, label in examples[["query_id", "product_id", "esci_label"]].itertuples(index=False):
            writer.writerow([query_id, product_id, LABELS[label]])
    with (args.out / "product.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(["product_id", "product_name", "product_class", "product_description", "product_features"])
        for row in products.itertuples(index=False):
            writer.writerow([row.product_id, text(row.product_title), text(row.product_brand),
                             text(row.product_description), text(row.product_bullet_point)])
    print(f"{args.locale}: {len(keep)} queries, {len(products)} products, {len(examples)} judgments")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
