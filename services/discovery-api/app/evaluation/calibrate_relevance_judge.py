"""Calibrate the product relevance judge against the human labels in WANDS (Wayfair, MIT).

Samples the same number of human-labelled (query, product) pairs from each label, asks the judge to label them
blind, and reports agreement (confusion matrix, per-class precision and recall, accuracy, kappa, with bootstrap
intervals). Data: Chen et al., ECIR 2022, https://github.com/wayfair/wands; the files stay outside the repository.

Live backends: `--local` uses a model on this machine (free, private). `--claude-cli MODEL` sends the redacted query
and product text to Anthropic through the `claude` command and uses subscription allowance, so it needs
`--confirm-live`. Calls are capped by `--max-requests`. Offline benchmark only.
"""
from __future__ import annotations

import csv
import json
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from app.evaluation.relevance_judge import (
    LABELS,
    ClaudeCliBackend,
    LabelledPair,
    LocalChatBackend,
    RelevanceJudge,
    calibrate,
    describe_backend,
    sample_stratified,
)

SCOPE = "WANDS human labels; judge agreement on a stratified sample; benchmark direction only"


def _rows(path: Path) -> list[dict[str, str]]:
    csv.field_size_limit(sys.maxsize)
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


def product_text(row: dict[str, str]) -> str:
    parts = (row["product_name"], row["product_class"], row["product_description"][:600], row["product_features"][:400])
    return " | ".join(part for part in parts if part)


def load_wands_pairs(data: Path) -> list[LabelledPair]:
    queries = {row["query_id"]: row["query"] for row in _rows(data / "query.csv")}
    products = {row["product_id"]: product_text(row) for row in _rows(data / "product.csv")}
    pairs = []
    for row in _rows(data / "label.csv"):
        if row["label"] in LABELS and row["query_id"] in queries and row["product_id"] in products:
            pairs.append(
                LabelledPair(row["query_id"], queries[row["query_id"]], row["product_id"], products[row["product_id"]], row["label"])
            )
    return pairs


def main(
    argv: Sequence[str] | None = None,
    *,
    claude_factory: Callable[..., ClaudeCliBackend] = ClaudeCliBackend,
    local_factory: Callable[..., LocalChatBackend] = LocalChatBackend,
    printer: Callable[[str], None] = print,
) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m app.evaluation.calibrate_relevance_judge")
    parser.add_argument("--data", type=Path, required=True, help="directory with WANDS query.csv, label.csv, product.csv")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--per-class", type=int, default=100)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--claude-cli", metavar="MODEL", help="Claude through the claude command (subscription)")
    parser.add_argument("--local", action="store_true", help="a model on this machine (loopback, free)")
    parser.add_argument("--endpoint", default="http://localhost:11434")
    parser.add_argument("--model", help="model name for --local")
    parser.add_argument("--max-requests", type=int)
    parser.add_argument("--confirm-live", action="store_true", help="required for --claude-cli")
    args = parser.parse_args(argv)

    if bool(args.claude_cli) == bool(args.local):
        printer("choose exactly one backend: --claude-cli MODEL or --local --model NAME")
        return 2
    if args.claude_cli and not args.confirm_live:
        printer(
            "refusing to run: --claude-cli sends redacted query and product text to Anthropic and uses "
            "subscription allowance; pass --confirm-live"
        )
        return 2
    if args.local and not args.model:
        printer("--local needs --model")
        return 2
    if args.per_class <= 0:
        printer("--per-class must be positive")
        return 2

    pairs = sample_stratified(load_wands_pairs(args.data), args.per_class, seed=args.seed)
    cap = args.max_requests or len(pairs)
    backend = (
        claude_factory(args.claude_cli, max_requests=cap)
        if args.claude_cli
        else local_factory(args.endpoint, args.model, max_requests=cap)
    )
    started = time.monotonic()
    try:
        report = calibrate(RelevanceJudge(backend), pairs)
    finally:
        close = getattr(backend, "close", None)
        if close:
            close()
    report.update(
        {
            "scope": SCOPE,
            "dataset": "WANDS (Chen et al., ECIR 2022), MIT",
            "sample_per_class": args.per_class,
            "seed": args.seed,
            "judge": dict(describe_backend(backend)),
            "seconds": round(time.monotonic() - started, 1),
        }
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    printer(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
