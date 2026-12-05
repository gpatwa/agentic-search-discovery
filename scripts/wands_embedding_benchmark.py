"""Offline benchmark on WANDS (Wayfair, MIT): BM25 vs a dense embedding model vs reciprocal-rank fusion of both.

Not part of the service and not run in CI: it needs numpy and sentence-transformers, which the service does not
depend on. Run it from the service directory with a virtual environment that has them:

    cd services/discovery-api
    PYTHONPATH=. <venv>/bin/python ../../scripts/wands_embedding_benchmark.py \
        --data <dir with query.csv, label.csv, product.csv> --model <model dir or hub id> --out report.json

Data: WANDS, Chen et al., ECIR 2022, https://github.com/wayfair/wands (MIT). The files stay outside the repository.
Scoring: graded nDCG@10 with gains Exact 1.0, Partial 0.5, Irrelevant 0 (these gain values are assumed, not
confirmed against the paper), and Recall@100 with Exact or Partial as relevant. Unjudged products count as
irrelevant. Nothing is tuned: all 480 queries are used once, and fusion uses equal weights with k=60.
Paired bootstrap intervals compare each method with BM25. Offline benchmark only; benchmark direction, not a
claim about any other catalogue.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from app.evaluation.offline_evaluation import paired_bootstrap
from app.evaluation.product_search import Bm25Retriever

GAINS = {"Exact": 1.0, "Partial": 0.5, "Irrelevant": 0.0}
RRF_K = 60


def read_rows(path: Path) -> list[dict[str, str]]:
    csv.field_size_limit(sys.maxsize)
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


def ndcg_at_k(ranked: list[str], gains: dict[str, float], k: int = 10) -> float:
    dcg = sum(gains.get(pid, 0.0) / math.log2(rank + 2) for rank, pid in enumerate(ranked[:k]))
    ideal = sorted(gains.values(), reverse=True)[:k]
    best = sum(g / math.log2(rank + 2) for rank, g in enumerate(ideal))
    return dcg / best if best > 0 else 0.0


def recall_at_k(ranked: list[str], gains: dict[str, float], k: int = 100) -> float:
    relevant = {pid for pid, g in gains.items() if g > 0}
    return len(relevant & set(ranked[:k])) / len(relevant) if relevant else 0.0


def rrf(lists: list[list[str]], k: int) -> list[str]:
    scores: dict[str, float] = defaultdict(float)
    for ranked in lists:
        for rank, pid in enumerate(ranked, start=1):
            scores[pid] += 1.0 / (RRF_K + rank)
    return [pid for pid, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:k]]


_CJK = re.compile(r"([\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff])")


def cjk_chars(text: str) -> str:
    """Put a space around every CJK character, as a standard-analyzer-style character split for BM25 only."""
    return _CJK.sub(r" \1 ", text)


def document_text(row: dict[str, str]) -> str:
    # The product name is counted twice, as the service's own document text does.
    return " ".join(filter(None, (row["product_name"], row["product_name"], row["product_class"],
                                  row["product_description"], row["product_features"])))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wands_embedding_benchmark")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--embedder", choices=("model", "hashing"), default="model",
                        help="'hashing' runs the service's model-free default embedder instead of a model")
    parser.add_argument("--hashing-dimensions", type=int, default=384)
    parser.add_argument("--model", default=None, help="local model directory or hub id (needed unless --embedder hashing)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--query-prefix", default="query: ")
    parser.add_argument("--document-prefix", default="")
    parser.add_argument("--max-seq", type=int, default=256)
    parser.add_argument("--batch", type=int, default=32)
    parser.add_argument("--device", default="auto")
    parser.add_argument("--partial-gain", type=float, default=0.5, help="gain for the Partial label (ESCI Substitute: 0.1)")
    parser.add_argument("--bm25-cjk-chars", action="store_true", help="split CJK text into characters for BM25 only")
    parser.add_argument("--bm25-unicode", action="store_true",
                        help="tokenize BM25 on Unicode word characters, like the service, not the evaluation module's a-z0-9")
    parser.add_argument("--cache", type=Path, default=None, help="directory to load or save embedding vectors")
    parser.add_argument("--limit-products", type=int, default=0, help="debug only: embed the first N products")
    args = parser.parse_args(argv)
    GAINS["Partial"] = args.partial_gain
    if args.embedder == "model" and not args.model:
        parser.error("--model is required unless --embedder hashing")

    queries = read_rows(args.data / "query.csv")
    products = read_rows(args.data / "product.csv")
    labels = read_rows(args.data / "label.csv")
    if args.limit_products:
        products = products[: args.limit_products]
    judged: dict[str, dict[str, float]] = defaultdict(dict)
    for row in labels:
        judged[row["query_id"]][row["product_id"]] = GAINS[row["label"]]
    known = {p["product_id"] for p in products}
    judged = {q: {p: g for p, g in d.items() if p in known} for q, d in judged.items()}
    queries = [q for q in queries if judged.get(q["query_id"])]

    if args.bm25_unicode:
        Bm25Retriever._tokens = staticmethod(lambda text: re.findall(r"\w+", text.lower()))  # type: ignore[method-assign]
    prep = cjk_chars if args.bm25_cjk_chars else (lambda t: t)
    bm25 = Bm25Retriever(
        [
            SimpleNamespace(
                product_id=p["product_id"],
                title=prep(p["product_name"]),
                brand="",
                color="",
                bullets=prep(p["product_features"]),
                description=prep(p["product_description"]),
            )
            for p in products
        ]  # type: ignore[arg-type]
    )
    bm25_query = prep

    started = time.monotonic()
    if args.embedder == "hashing":
        from app.embedding.hashing import HashingEmbedder  # noqa: PLC0415

        hasher = HashingEmbedder(args.hashing_dimensions)

        def encode(texts: list[str]) -> np.ndarray:
            out = np.zeros((len(texts), hasher.dimensions), dtype=np.float32)
            for i, text in enumerate(texts):
                try:
                    out[i] = hasher.embed(text)
                except ValueError:  # no embeddable tokens: leave a zero vector, which scores nothing
                    pass
            return out

        doc_vectors = encode([document_text(p) for p in products])
        embed_seconds = time.monotonic() - started
        query_vectors = encode([q["query"] for q in queries])
        model_label = f"hashing-d{args.hashing_dimensions} ({hasher.model_version})"
    else:
        from sentence_transformers import SentenceTransformer  # noqa: PLC0415

        device = None if args.device == "auto" else args.device
        # The Arctic Embed 2.0 config asks for xformers' memory-efficient attention and unpadding, which need CUDA.
        # Turning them off gives the same result with plain attention, only slower.
        model = SentenceTransformer(
            args.model,
            device=device,
            trust_remote_code=True,
            config_kwargs={"use_memory_efficient_attention": False, "unpad_inputs": False},
        )
        model.max_seq_length = args.max_seq
        cached = args.cache is not None and (args.cache / "docs.npy").exists() and (args.cache / "queries.npy").exists()
        if cached:
            doc_vectors, query_vectors = np.load(args.cache / "docs.npy"), np.load(args.cache / "queries.npy")
            if doc_vectors.shape[0] != len(products) or query_vectors.shape[0] != len(queries):
                raise SystemExit("cached vectors do not match the data; remove the cache directory")
        else:
            doc_vectors = model.encode(
                [args.document_prefix + document_text(p) for p in products],
                batch_size=args.batch,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
            query_vectors = model.encode(
                [args.query_prefix + q["query"] for q in queries],
                batch_size=args.batch,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
            if args.cache is not None:
                args.cache.mkdir(parents=True, exist_ok=True)
                np.save(args.cache / "docs.npy", doc_vectors.astype(np.float32))
                np.save(args.cache / "queries.npy", query_vectors.astype(np.float32))
        embed_seconds = time.monotonic() - started
        model_label = str(args.model)
    ids = [p["product_id"] for p in products]
    scores = query_vectors @ doc_vectors.T

    per_method: dict[str, dict[str, list[float]]] = {m: {"ndcg": [], "recall": []} for m in ("bm25", "dense", "fusion")}
    for qi, q in enumerate(queries):
        gains = judged[q["query_id"]]
        top = np.argpartition(-scores[qi], 100)[:100]
        dense = [ids[i] for i in top[np.argsort(-scores[qi][top])]]
        lexical = bm25(bm25_query(q["query"]), 100)
        runs = {"bm25": lexical, "dense": dense, "fusion": rrf([lexical, dense], 100)}
        for name, ranked in runs.items():
            per_method[name]["ndcg"].append(ndcg_at_k(ranked, gains))
            per_method[name]["recall"].append(recall_at_k(ranked, gains))

    def mean(values: list[float]) -> float:
        return round(sum(values) / len(values), 4)

    report: dict[str, object] = {
        "dataset": "WANDS (Chen et al., ECIR 2022), MIT",
        "queries": len(queries),
        "products": len(products),
        "model": model_label,
        "max_seq_length": args.max_seq,
        "embed_seconds": round(embed_seconds, 1),
        "gains": GAINS,
        "methods": {},
    }
    base = per_method["bm25"]["ndcg"]
    for name, values in per_method.items():
        entry: dict[str, object] = {"ndcg@10": mean(values["ndcg"]), "recall@100": mean(values["recall"])}
        if name != "bm25":
            deltas = [a - b for a, b in zip(values["ndcg"], base)]
            low, high = paired_bootstrap(deltas)
            entry["ndcg_delta_vs_bm25"] = mean(deltas)
            entry["ndcg_delta_95ci"] = [round(low, 4), round(high, 4)]
            entry["wins"] = sum(1 for d in deltas if d > 1e-9)
            entry["losses"] = sum(1 for d in deltas if d < -1e-9)
        report["methods"][name] = entry  # type: ignore[index]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report["methods"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
