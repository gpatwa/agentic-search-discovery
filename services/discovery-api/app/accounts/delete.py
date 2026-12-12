"""Operator command: delete an account, its OpenSearch indexes and its rows.

    python -m app.accounts.delete --account-id ID --confirm

Reads settings from the environment like the API (needs DISCOVERY_ACCOUNTS_DB or DISCOVERY_DATABASE_URL, and the OpenSearch backend). Safe to
repeat: an unknown account still has leftovers removed (orphaned indexes, stray rows). Exit 0 on success, 2 when the
account is busy or the command is refused, 1 on any other failure.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.accounts.delete", description=__doc__.split("\n")[0])
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--confirm", action="store_true", help="required: deletion cannot be undone")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if not args.confirm:
        print("refusing to run: this permanently deletes the account's data; pass --confirm")
        return 2

    from app.accounts.deletion import AccountBusy, delete_account  # noqa: PLC0415
    from app.config import settings_from_env  # noqa: PLC0415
    from app.opensearch.client import OpenSearchClient, OpenSearchError  # noqa: PLC0415
    from app.storage.stores import open_storage  # noqa: PLC0415

    settings = settings_from_env()
    if not settings.has_accounts_database or settings.search_backend != "opensearch":
        print("needs DISCOVERY_ACCOUNTS_DB or DISCOVERY_DATABASE_URL, and DISCOVERY_SEARCH_BACKEND=opensearch, as the API does")
        return 2
    storage = open_storage(settings)
    assert storage is not None
    client = OpenSearchClient(
        settings.opensearch_url or "", username=settings.opensearch_username, password=settings.opensearch_password,
        verify_tls=settings.opensearch_verify_tls, timeout=settings.request_timeout_seconds,
    )
    try:
        report = delete_account(
            args.account_id, purge=storage.purge_account, client=client, leases=storage.rebuilds(),
            lease_seconds=settings.rebuild_lease_seconds,
        )
    except AccountBusy as busy:
        print(f"account is busy ({busy.purpose or 'rebuild'}); try again when it finishes")
        return 2
    except (OpenSearchError, OSError) as exc:
        print(f"deletion failed: {type(exc).__name__}; nothing in the accounts database was changed")
        return 1
    finally:
        storage.close()
        client.close()
    out = asdict(report)
    out["account_row_found"] = report.rows.get("accounts", 0) > 0
    if not out["account_row_found"]:
        print("no account row found; removed any leftovers", file=sys.stderr)
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
