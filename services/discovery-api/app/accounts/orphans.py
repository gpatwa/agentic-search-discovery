"""Scheduled sweep of the indexes a rebuild left behind (its process died, or a delete failed).

One run is one account: under the account's lease, so no rebuild or write is using a new index, the engine lists the
indexes the account's searches do not use and that are old enough, and they are deleted. Only counts are recorded and
logged.
"""

from __future__ import annotations

import logging

from app.accounts.rebuilds import RebuildStore, new_holder
from app.accounts.store import AccountStore, product_index_for
from app.engine import SearchEngine
from app.jobs.scheduler import Job, KeepAlive, Outcome

logger = logging.getLogger(__name__)

JOB_NAME = "orphan_index_sweep"
LEASE_SECONDS = 60.0


def orphan_sweep_job(
    accounts: AccountStore, rebuilds: RebuildStore, engine: SearchEngine, interval_seconds: float,
    min_age_seconds: float, *, stale_after_seconds: float,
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
            names = engine.unused_indexes(product_index_for(account_id), min_age_seconds)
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
        return Outcome(output_count=1, result={"deleted": deleted})

    return Job(
        name=JOB_NAME, interval_seconds=interval_seconds, accounts=accounts.account_ids, run=run,
        lease_seconds=300.0, retry_seconds=3600.0, empty_seconds=3600.0,
    )
