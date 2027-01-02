#!/usr/bin/env python3
"""How many searches a running stack answers, and how fast, as more shoppers search at once.

    DISCOVERY_API_KEY=dsk_... python3 scripts/load_test.py --queries queries.txt

Each shopper sends its next request as soon as the last one is answered: 30% type-ahead, 8% misspelled searches, 22%
with filters (only with --filters), 8% second pages and the rest plain searches, all with filter counts for --facets.
Searches are logged and counted like any other, so use a test account with your own products, and its secret key:
public keys are limited per minute. Standard library only.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import random
import sys
import threading
import time
from collections import Counter
from urllib.parse import urlsplit

PATH = "/api/discovery/v1/catalog/"


def misspelled(rng: random.Random, text: str) -> str:
    """``text`` with two letters of its longest word swapped."""
    word = max(text.split(), key=len)
    if len(word) < 6:
        return text
    at = rng.randrange(1, len(word) - 2)
    return text.replace(word, word[:at] + word[at + 1] + word[at] + word[at + 2 :], 1)


def request(rng: random.Random, queries: list[str], facets: list[str], filters: dict) -> tuple[str, dict]:
    """One request: the route and its body. Earlier queries in the list are asked more often, as in a real shop."""
    query = rng.choices(queries, [1 / rank for rank in range(1, len(queries) + 1)])[0]
    body: dict = {"query": query, "page_size": 12, "facets": facets}
    kind = rng.random()
    if kind < 0.30:
        return "suggest", {"query": query[: rng.randint(2, 8)]}
    if kind < 0.38:
        body["query"] = misspelled(rng, query)
    elif kind < 0.60 and filters:
        body["filters"] = filters
    elif 0.60 <= kind < 0.68:
        body["page"] = 2
    return "search", body


def percentile(values: list[float], share: float) -> float:
    return sorted(values)[min(len(values) - 1, int(len(values) * share))] if values else 0.0


def run(args: argparse.Namespace, key: str, queries: list[str], shoppers: int) -> bool:
    url = urlsplit(args.url)
    connect = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    headers = {"X-API-Key": key, "Content-Type": "application/json"}
    times: dict[str, list[float]] = {"search": [], "suggest": []}
    failed: Counter[str] = Counter()
    start = time.monotonic()

    def shop(seed: int) -> None:
        rng = random.Random(seed)
        connection = connect(url.netloc, timeout=60)
        while time.monotonic() < start + args.seconds:
            route, body = request(rng, queries, args.facets, args.filters)
            sent = time.perf_counter()
            try:
                connection.request("POST", PATH + route, json.dumps(body), headers)
                response = connection.getresponse()
                answer = json.loads(response.read() or b"null")
                problem = f"HTTP {response.status}" if response.status != 200 else ""
                if not problem and isinstance(answer, dict) and answer.get("error"):
                    problem = str(answer["error"].get("code"))
            except (OSError, http.client.HTTPException, ValueError) as exc:
                problem = type(exc).__name__
                connection.close()
            if problem:
                failed[problem] += 1
                time.sleep(0.1)  # a refused request answers at once: do not hammer
            else:
                times[route].append((time.perf_counter() - sent) * 1000)

    threads = [threading.Thread(target=shop, args=(1000 * shoppers + n,)) for n in range(shoppers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    took, found = time.monotonic() - start, times["search"]
    print(
        f"{shoppers:8d} {(len(found) + len(times['suggest'])) / took:11.1f} {len(found) / took:11.1f}"
        f" {percentile(found, 0.5):9.0f} {percentile(found, 0.95):9.0f}  {dict(failed) or 'none'}", flush=True,
    )
    return not failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="http://127.0.0.1:8280", help="where the web app or the API answers")
    parser.add_argument("--queries", required=True, help="a text file, one search per line, commonest first")
    parser.add_argument("--facets", nargs="*", default=["category", "brand", "price"])
    parser.add_argument("--filters", type=json.loads, default={}, help='such as \'{"color": "black"}\'')
    parser.add_argument("--shoppers", nargs="+", type=int, default=[1, 4, 8, 16, 32])
    parser.add_argument("--seconds", type=float, default=10)
    args = parser.parse_args()
    key = os.environ.get("DISCOVERY_API_KEY", "")
    with open(args.queries, encoding="utf-8") as lines:
        queries = [line.strip() for line in lines if line.strip()]
    if not key or not queries:
        print("set DISCOVERY_API_KEY, and give at least one query", file=sys.stderr)
        return 2
    print("shoppers  requests/s  searches/s  typical ms  slow (95%) ms  failed")
    warm = argparse.Namespace(**{**vars(args), "seconds": 5})
    print("warming up:", flush=True)
    run(warm, key, queries, 4)
    print("measured:", flush=True)
    return 0 if all([run(args, key, queries, shoppers) for shoppers in args.shoppers]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
