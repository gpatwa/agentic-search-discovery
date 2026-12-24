"""Scheduled sweep of the indexes a rebuild left behind (its process died, or a delete failed).

One run is one account: under the account's lease, so no rebuild or write is using a new index, the engine lists the
indexes the account's searches do not use and that are old enough, and they are deleted. An open catalogue sync's
staging index is never one of them; a sync idle too long is expired here first, its staging index deleted. Only counts
are recorded and logged.
"""

from __future__ import annotations

import logging

from app.accounts.rebuilds import RebuildStore, new_holder
from app.accounts.store import AccountStore, product_index_for
from app.accounts.syncs import SyncStore, expire_if_idle
from app.engine import SearchEngine
from app.jobs.scheduler import Job, KeepAlive, Outcome

logger = logging.getLogger(__name__)

JOB_NAME = "orphan_index_sweep"
LEASE_SECONDS = 60.0


def orphan_sweep_job(
    accounts: AccountStore, rebuilds: RebuildStore, engine: SearchEngine, interval_seconds: float,
    min_age_seconds: float, *, stale_after_seconds: float, syncs: SyncStore | None = None,
) -> Job:
    """``stale_after_seconds``: the rebuild runner's stale cutoff (three lease periods). A job a dead process left
    running is ended first, so it cannot keep the account from being swept."""
    def run(account_id: str, keep_alive: KeepAlive) -> Outcome:
        # ``output_count`` 0 means skipped: the scheduler tries the account again sooner.
        if accounts.get(account_id) is None:
            return Outcome(output_count=0)
        rebuilds.fail_stale(stale_after_seconds, account_id)
        if rebuilds.active(account_id) is not None:
            return Outcome(output_count=0)
        holder = new_holder()
        if not rebuilds.acquire(account_id, holder, "write", LEASE_SECONDS):
            return Outcome(output_count=0)
        try:
            expired, staging = False, None
            if syncs is not None:
                expired = expire_if_idle(account_id, syncs=syncs, rebuilds=rebuilds, engine=engine)
                open_sync = syncs.open_sync(account_id)
                staging = None if open_sync is None else open_sync.index_name
            names = engine.unused_indexes(product_index_for(account_id), min_age_seconds)
            names = [name for name in names if name != staging]
            deleted = 0
            for name in names:
                keep_alive()
                if not rebuilds.renew(account_id, holder, LEASE_SECONDS):
                    break  # the lease expired and someone else may hold the account now: stop
                engine.delete_index(name)
                deleted += 1
        finally:
            rebuilds.release(account_id, holder)
        if deleted:
            logger.info("orphan sweep deleted %d unused indexes", deleted)
        if expired:
            logger.info("orphan sweep expired an idle catalogue sync")
        return Outcome(output_count=1, result={"deleted": deleted})

    return Job(
        name=JOB_NAME, interval_seconds=interval_seconds, accounts=accounts.account_ids, run=run,
        lease_seconds=300.0, retry_seconds=3600.0, empty_seconds=3600.0,
    )
