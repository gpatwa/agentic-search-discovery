"""The work of committing a full catalogue sync, run as a rebuild job (``app.routes.rebuild_runner``).

The runner holds the account lease, so no direct write runs meanwhile; this also holds the sync lease, so no batch is
writing to staging. It carries the direct writes made during the sync over to staging, refuses a commit that would
remove too much, and swaps the account's alias to staging. Everything before the swap can be run again with the same
result. A commit that fails or is cancelled leaves the sync open and its staging index in place.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from app.accounts.rebuilds import RebuildStore, new_holder
from app.accounts.store import product_index_for
from app.accounts.syncs import (
    SYNC_LEASE_SECONDS,
    Change,
    Sync,
    SyncProblem,
    SyncResult,
    SyncStore,
    sync_lease_key,
)
from app.engine import SearchEngine
from app.engine.types import (
    AttributeUpdate,
    DocumentEmbedder,
    EmbeddingSpec,
    StoredProduct,
    product_document_text,
)
from app.ingest.models import MAX_ATTRIBUTES
from app.routes.rebuild_runner import BeforeSwap, Progress

MAX_REMOVAL_PERCENT = 20  # a larger share of the live catalogue must be confirmed; the owner approved 20% on 2026-12-24
PAGE = 500  # changes replayed at a time
ID_PAGE = 1000  # live product IDs checked against staging at a time
LEASE_WAIT_SECONDS = 30.0
LEASE_POLL_SECONDS = 0.05


class SyncRefused(RuntimeError):
    """The commit cannot go ahead; the message says why and the job fails with it."""


@dataclass(frozen=True)
class SyncCommitted:
    documents: int
    reused_vectors: None = None


@dataclass
class _Tally:
    applied: int = 0
    refused: int = 0
    kept_live: int = 0


def reusing_embedder(embed: DocumentEmbedder, stored: Iterable[StoredProduct]) -> DocumentEmbedder:
    """An embedder that copies the vector of a stored product with the same text and asks the model only for the rest.
    The stored vectors must come from the same model."""
    known = {product_document_text(p.record): p.vector for p in stored if p.vector is not None}

    def run(texts: list[str]):  # type: ignore[no-untyped-def]
        missing = [text for text in texts if text not in known]
        made = dict(zip(missing, embed(missing), strict=True)) if missing else {}
        return [known[text] if text in known else made[text] for text in texts]

    return run


@contextmanager
def _sync_lease(rebuilds: RebuildStore, account_id: str) -> Iterator[Callable[[], None]]:
    """Hold the sync lease; yields the function that renews it, which raises once it is lost."""
    holder, key = new_holder(), sync_lease_key(account_id)
    waited = 0.0
    while not rebuilds.acquire(key, holder, "sync", SYNC_LEASE_SECONDS):
        if waited >= LEASE_WAIT_SECONDS:
            raise SyncRefused("the sync is busy; commit it again")
        time.sleep(LEASE_POLL_SECONDS)
        waited += LEASE_POLL_SECONDS

    def renew() -> None:
        if not rebuilds.renew(key, holder, SYNC_LEASE_SECONDS):
            raise SyncRefused("the sync lease was lost; commit the sync again")

    try:
        yield renew
    finally:
        rebuilds.release(key, holder)


class _Commit:
    def __init__(
        self, sync: Sync, *, syncs: SyncStore, engine: SearchEngine, embed: DocumentEmbedder | None,
        usable: Callable[[EmbeddingSpec | None], bool], step: Callable[[int], None],
    ) -> None:
        self.sync = sync
        self.live = product_index_for(sync.account_id)
        self.staging = sync.index_name
        self.syncs = syncs
        self.engine = engine
        self.step = step  # step(n): n more products dealt with
        spec = engine.index_embedding(self.staging)
        self.embed = embed if usable(spec) else None
        self.tally = _Tally()
        self.live_exists = engine.index_exists(self.live)
        self.same_model = bool(
            spec is not None and self.live_exists and spec.same_model(engine.index_embedding(self.live))
        )

    # Direct writes -----------------------------------------------------------------------------------------------

    def replay(self) -> None:
        after = ""
        while changes := self.syncs.changes(self.sync.sync_id, after, PAGE):
            self._replay(changes)
            after = changes[-1].product_id
            self.step(len(changes))

    def _replay(self, changes: list[Change]) -> None:
        ids = [change.product_id for change in changes]
        live = self.engine.stored_products(self.live, ids) if self.live_exists else {}
        held = self.engine.existing_product_ids(self.staging, ids)
        gone = [c.product_id for c in changes if c.kind == "full" and c.product_id not in live]
        lacking = [c for c in changes if c.kind in ("keep", "keys_keep") and c.product_id not in held]
        copies = [c for c in changes if c.product_id in live and (c.kind == "full" or c in lacking)]
        patches = [
            c for c in changes
            if c.product_id in live and (c.kind == "keys" or (c.kind == "keys_keep" and c.product_id in held))
        ]
        self.tally.kept_live += sum(c.kind == "kept" and c.product_id in live for c in changes)
        if gone:
            self.engine.delete_products(self.staging, gone)
            self.tally.applied += len(gone)
        self._copy(copies, live)
        self._patch(patches, live)

    def _copy(self, changes: list[Change], live: dict[str, StoredProduct]) -> None:
        if not changes:
            return
        embed = self.embed
        if embed is not None:
            embed = reusing_embedder(embed, live.values() if self.same_model else ())
        records = [live[c.product_id].record for c in changes]
        failed = set(self.engine.load_products(self.staging, records, embed=embed, create=False).failed)
        taken = [c for c in changes if c.product_id not in failed]
        self.tally.refused += len(changes) - len(taken)
        self.tally.applied += sum(c.kind == "full" for c in taken)
        kept = [c.product_id for c in taken if c.kind != "full"]
        self.tally.kept_live += len(kept)
        self.syncs.mark_kept(self.sync.sync_id, kept)

    def _patch(self, changes: list[Change], live: dict[str, StoredProduct]) -> None:
        if not changes:
            return
        updates = []
        for change in changes:
            values = live[change.product_id].record.attributes
            updates.append(AttributeUpdate(
                product_id=change.product_id,
                set={key: values[key] for key in change.keys if key in values},
                remove=tuple(key for key in change.keys if key not in values),
            ))
        evidence = self.engine.update_attributes(self.staging, updates, max_attributes=MAX_ATTRIBUTES)
        if any(reason == "busy" for _, reason in evidence.failed):
            raise SyncRefused("the search cluster is busy; commit the sync again")
        self.tally.applied += evidence.accepted
        self.tally.refused += len(evidence.failed)

    # What the swap would remove ----------------------------------------------------------------------------------

    def removals(self) -> tuple[int, int]:
        """(live products, how many of them staging lacks), counted ID by ID: equal totals can hide replaced IDs."""
        total = missing = 0
        after: str | None = None
        while self.live_exists:
            ids = self.engine.product_ids(self.live, after, ID_PAGE)
            if not ids:
                break
            total += len(ids)
            missing += len(ids) - len(self.engine.existing_product_ids(self.staging, ids))
            after = ids[-1]
            self.step(len(ids))
            if len(ids) < ID_PAGE:
                break
        return total, missing


def _check(commit: _Commit, products: int, live: int, removed: int, max_products: int) -> None:
    problem = None
    if removed * 100 > live * MAX_REMOVAL_PERCENT and not commit.sync.confirm_large_removal:
        problem = SyncProblem(
            "removal_limit",
            f"the commit would remove {removed} of {live} live products, more than {MAX_REMOVAL_PERCENT}%; commit "
            "again with confirm_large_removal if that is intended",
            removed, live,
        )
    elif max_products and products > max_products:
        problem = SyncProblem(
            "quota_exceeded", f"the sync holds {products} products, over the free plan's limit of {max_products}",
        )
    if problem is not None:
        commit.syncs.set_problem(commit.sync.sync_id, problem)
        raise SyncRefused(problem.detail)


def commit_sync(
    sync_id: str,
    account_id: str,
    *,
    syncs: SyncStore,
    rebuilds: RebuildStore,
    engine: SearchEngine,
    embed: DocumentEmbedder | None,
    usable: Callable[[EmbeddingSpec | None], bool],
    max_products: int,
    progress: Progress,
    before_swap: BeforeSwap,
) -> SyncCommitted:
    """Commit the sync; the caller (the rebuild runner) holds the account lease. ``usable``: whether vectors of an
    index's model can be searched, so the model is worth calling. ``max_products``: 0 = no limit."""
    with _sync_lease(rebuilds, account_id) as renew:
        sync = syncs.get(account_id, sync_id)
        if sync is None or sync.status != "open":
            raise SyncRefused("the sync is no longer open")
        if not engine.index_exists(sync.index_name):
            raise SyncRefused("the sync's staging index is gone; cancel this sync and start again")
        live = product_index_for(account_id)
        total = syncs.change_count(sync_id) + (engine.count(live) if engine.index_exists(live) else 0)
        done = 0

        def step(more: int) -> None:
            nonlocal done
            renew()
            done += more
            progress(done, max(total, done))

        step(0)
        commit = _Commit(sync, syncs=syncs, engine=engine, embed=embed, usable=usable, step=step)
        commit.replay()
        engine.refresh(sync.index_name)
        live_products, removed = commit.removals()
        products = engine.count(sync.index_name)
        _check(commit, products, live_products, removed, max_products)
        tally = commit.tally
        # Saved before the swap, so a process that dies just after it still leaves the result (``syncs.settle``).
        syncs.save_result(sync_id, SyncResult(products, removed, tally.kept_live, tally.applied, tally.refused))
        renew()
        before_swap()
        engine.swap_index(live, sync.index_name)
        syncs.finish(sync_id, "succeeded")
    return SyncCommitted(documents=products)
