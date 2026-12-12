"""Operator command: create or upgrade the Postgres tables.

    python -m app.storage.migrate

Reads DISCOVERY_DATABASE_URL like the API. The API does the same when it starts; run this first when the API's own
role may not create tables. Safe to repeat. Exit 0 on success, 2 when no Postgres URL is set, 1 when it fails.
"""

from __future__ import annotations

import sys


def main() -> int:
    from app.config import settings_from_env  # noqa: PLC0415
    from app.storage.database import StorageUnavailable  # noqa: PLC0415
    from app.storage.stores import open_postgres  # noqa: PLC0415

    settings = settings_from_env()
    if not settings.database_url:
        print("needs DISCOVERY_DATABASE_URL; a SQLite store creates its own tables")
        return 2
    try:
        storage = open_postgres(settings)
    except StorageUnavailable as exc:
        print(f"migration failed: {exc}")
        return 1
    storage.close()
    print("applied: " + (", ".join(storage.applied) or "nothing, already up to date"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
