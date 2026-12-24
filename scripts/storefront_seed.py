#!/usr/bin/env python3
"""Load the sample catalogue and write the storefront's public key. Run by `scripts/self_run.sh seed`.

The account's secret key is read from the SEED_KEY environment variable (never an argument, so it does not show in the
process list). Neither it nor the new public key is printed; only the public key is written, to the config file.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BATCH_SIZE = 50  # well under the API's 1000, so a batch embedded on a CPU finishes within the write lease
ATTEMPTS = 6
# The API is on this machine, so never send the key through a configured HTTP proxy.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class SeedError(Exception):
    pass


def call(method: str, url: str, key: str, body: object) -> dict:
    """One API call. Waits and retries while the account is busy (409), rate limited (429) or unavailable (503)."""
    data = json.dumps(body).encode()
    for attempt in range(1, ATTEMPTS + 1):
        request = urllib.request.Request(
            url, data=data, method=method, headers={"X-API-Key": key, "Content-Type": "application/json"}
        )
        try:
            with OPENER.open(request, timeout=300) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            try:
                answer = json.load(error)
                detail, code = answer.get("detail"), answer.get("code")
            except (ValueError, AttributeError):
                detail, code = None, None
            wait = error.headers.get("Retry-After") or "3"
            retryable = error.code in (409, 429, 503) and code != "quota_exceeded" and wait.isdigit() and int(wait) <= 60
            if not retryable or attempt == ATTEMPTS:
                raise SeedError(f"{method} {url} answered HTTP {error.code}: {detail}") from None
            time.sleep(int(wait))
        except OSError as error:  # refused, reset or timed out
            raise SeedError(f"{method} {url} failed: {type(error).__name__}") from None
    raise AssertionError("unreachable")


def load(base: str, key: str, products: list[dict]) -> bool:
    """Upsert the products. Returns whether the account's index holds vectors (hybrid search)."""
    vectors = False
    for start in range(0, len(products), BATCH_SIZE):
        answer = call("PUT", f"{base}/v1/catalog/products", key, {"products": products[start:start + BATCH_SIZE]})
        if answer["failed"]:
            raise SeedError(
                f"the index refused {len(answer['failed'])} product(s), first {answer['failed'][0]}; this account "
                "probably holds an attribute of the same name with another type. Seed a new account."
            )
        vectors = answer["vectors"]
        print(f"  loaded {min(start + BATCH_SIZE, len(products))} of {len(products)}")
    return vectors


def write_config(path: Path, public_key: str, name: str) -> None:
    """Replace the file in one step (the web container mounts the directory), readable by nginx."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o755)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".config-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump({"api_key": public_key, "name": name}, file)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--api", required=True, help="API base, ending in /api/discovery")
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--origin", required=True, action="append", help="a page origin the public key allows")
    parser.add_argument("--name", default="Sample store")
    args = parser.parse_args(argv)
    key = os.environ.get("SEED_KEY", "")
    if not key.startswith("dsk_"):
        print("error: a secret (dsk_) key is needed; public keys cannot load products.", file=sys.stderr)
        return 1
    try:
        products = json.loads(args.catalog.read_text(encoding="utf-8"))["products"]
        vectors = load(args.api, key, products)
        created = call("POST", f"{args.api}/v1/account/keys", key, {"kind": "public", "allowed_origins": args.origin})
        write_config(args.config, created["api_key"], args.name)
    except (SeedError, OSError, ValueError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Loaded {len(products)} products ({'hybrid' if vectors else 'keyword'} search).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
