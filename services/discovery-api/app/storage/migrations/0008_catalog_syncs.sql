-- Full catalogue syncs (app/accounts/syncs.py): a second index filled in batches and swapped in on commit, and what
-- was written directly to the live catalogue while it was open. A commit is a rebuild job that carries the sync's ID.

CREATE TABLE catalog_syncs (
    sync_id TEXT COLLATE "C" PRIMARY KEY,
    account_id TEXT COLLATE "C" NOT NULL,
    status TEXT NOT NULL,
    index_name TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    last_activity_at DOUBLE PRECISION NOT NULL,
    finished_at DOUBLE PRECISION,
    confirm_large_removal BIGINT NOT NULL DEFAULT 0,
    problem_code TEXT,
    problem_detail TEXT,
    would_remove BIGINT,
    live_products BIGINT,
    products BIGINT,
    removed BIGINT,
    kept_live BIGINT,
    changes_applied BIGINT,
    changes_refused BIGINT,
    seq BIGINT GENERATED ALWAYS AS IDENTITY
);
CREATE INDEX catalog_syncs_account ON catalog_syncs(account_id, created_at);
CREATE UNIQUE INDEX catalog_syncs_one_open ON catalog_syncs(account_id) WHERE status = 'open';

CREATE TABLE catalog_sync_changes (
    account_id TEXT COLLATE "C" NOT NULL,
    sync_id TEXT COLLATE "C" NOT NULL,
    product_id TEXT COLLATE "C" NOT NULL,
    kind TEXT NOT NULL,
    keys TEXT,
    PRIMARY KEY (sync_id, product_id)
);
CREATE INDEX catalog_sync_changes_account ON catalog_sync_changes(account_id);

ALTER TABLE rebuild_jobs ADD COLUMN sync_id TEXT COLLATE "C";
