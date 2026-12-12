"""Operator command: set an account's plan.

    python -m app.accounts.plan --account-id ID --plan {free,usage}

Needs only DISCOVERY_ACCOUNTS_DB or DISCOVERY_DATABASE_URL (no OpenSearch). Prints JSON with the account ID, the new plan and the previous one.
Exit 0 on success, 2 for an unknown account or when neither is set.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from app.accounts.store import PLANS


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.accounts.plan", description=__doc__.split("\n")[0])
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--plan", required=True, choices=PLANS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    from app.config import settings_from_env  # noqa: PLC0415
    from app.storage.stores import open_storage  # noqa: PLC0415

    settings = settings_from_env()
    storage = open_storage(settings)
    if storage is None:
        print("needs DISCOVERY_ACCOUNTS_DB or DISCOVERY_DATABASE_URL, as the API does")
        return 2
    try:
        store = storage.accounts()
        before = store.get(args.account_id)
        if before is None:
            print("no such account")
            return 2
        store.set_plan(args.account_id, args.plan)
    finally:
        storage.close()
    print(json.dumps({"account_id": args.account_id, "plan": args.plan, "previous_plan": before.plan}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
