-- Per-account merchandising settings the control plane reads (app/merchandising/store.py). Today one: whether the
-- account has opted in to model-proposed rewrites for its zero-result searches (off by default). The data plane never
-- reads it, so it bumps no config version.

CREATE TABLE merch_settings (
    account_id TEXT COLLATE "C" PRIMARY KEY,
    rewrite_suggestions BIGINT NOT NULL,
    updated_at TEXT COLLATE "C" NOT NULL
);
