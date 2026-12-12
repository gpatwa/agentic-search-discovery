-- The durable stores of the self-serve catalogue API (docs/POSTGRES_STORE_DESIGN.md).
-- The same tables as the SQLite schemas in app/accounts, app/merchandising and app/analytics. Two differences:
-- COLLATE "C" gives SQLite's byte order in any database locale, and seq stands in for SQLite's rowid.

CREATE TABLE accounts (
    account_id TEXT COLLATE "C" PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT COLLATE "C" NOT NULL,
    vector_profile TEXT NOT NULL DEFAULT 'accurate',
    owner_subject TEXT COLLATE "C",
    plan TEXT NOT NULL DEFAULT 'free'
);
CREATE UNIQUE INDEX accounts_owner ON accounts(owner_subject) WHERE owner_subject IS NOT NULL;

CREATE TABLE api_keys (
    key_hash TEXT COLLATE "C" PRIMARY KEY,
    account_id TEXT COLLATE "C" NOT NULL REFERENCES accounts(account_id),
    key_hint TEXT COLLATE "C" NOT NULL,
    created_at TEXT COLLATE "C" NOT NULL,
    revoked_at TEXT COLLATE "C",
    kind TEXT NOT NULL DEFAULT 'secret',
    seq BIGINT GENERATED ALWAYS AS IDENTITY
);
CREATE INDEX api_keys_account ON api_keys(account_id);

CREATE TABLE api_key_origins (
    key_hash TEXT COLLATE "C" NOT NULL,
    account_id TEXT COLLATE "C" NOT NULL,
    origin TEXT COLLATE "C" NOT NULL,
    seq BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (key_hash, origin)
);
CREATE INDEX api_key_origins_origin ON api_key_origins(origin);
CREATE INDEX api_key_origins_account ON api_key_origins(account_id);

CREATE TABLE rebuild_jobs (
    job_id TEXT COLLATE "C" PRIMARY KEY,
    account_id TEXT COLLATE "C" NOT NULL,
    vector_profile TEXT NOT NULL,
    status TEXT NOT NULL,
    documents_total BIGINT,
    documents_done BIGINT NOT NULL DEFAULT 0,
    reused_vectors BIGINT,
    error TEXT,
    created_at DOUBLE PRECISION NOT NULL,
    started_at DOUBLE PRECISION,
    finished_at DOUBLE PRECISION,
    heartbeat_at DOUBLE PRECISION NOT NULL,
    seq BIGINT GENERATED ALWAYS AS IDENTITY
);
CREATE INDEX rebuild_jobs_account ON rebuild_jobs(account_id, created_at);
CREATE UNIQUE INDEX rebuild_jobs_one_active ON rebuild_jobs(account_id) WHERE status IN ('queued', 'running');

CREATE TABLE account_leases (
    account_id TEXT COLLATE "C" PRIMARY KEY,
    holder TEXT NOT NULL,
    purpose TEXT NOT NULL,
    expires_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE usage_counters (
    account_id TEXT COLLATE "C" NOT NULL,
    month TEXT COLLATE "C" NOT NULL,
    searches BIGINT NOT NULL DEFAULT 0,
    events BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, month)
);

CREATE TABLE merch_rules (
    rule_id TEXT COLLATE "C" PRIMARY KEY,
    account_id TEXT COLLATE "C" NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT COLLATE "C" NOT NULL,
    updated_at TEXT COLLATE "C" NOT NULL,
    seq BIGINT GENERATED ALWAYS AS IDENTITY
);
CREATE INDEX merch_rules_account ON merch_rules(account_id);

CREATE TABLE synonym_sets (
    synonym_id TEXT COLLATE "C" PRIMARY KEY,
    account_id TEXT COLLATE "C" NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT COLLATE "C" NOT NULL,
    seq BIGINT GENERATED ALWAYS AS IDENTITY
);
CREATE INDEX synonym_sets_account ON synonym_sets(account_id);

CREATE TABLE query_rewrites (
    rewrite_id TEXT COLLATE "C" PRIMARY KEY,
    account_id TEXT COLLATE "C" NOT NULL,
    query TEXT COLLATE "C" NOT NULL,
    rewrite TEXT COLLATE "C" NOT NULL,
    status TEXT NOT NULL,
    source TEXT NOT NULL,
    products_found BIGINT NOT NULL,
    sample_product_ids TEXT NOT NULL,
    created_at TEXT COLLATE "C" NOT NULL,
    updated_at TEXT COLLATE "C" NOT NULL,
    seq BIGINT GENERATED ALWAYS AS IDENTITY,
    UNIQUE (account_id, query, rewrite)
);

CREATE TABLE query_log (
    query_id TEXT COLLATE "C" PRIMARY KEY,
    account_id TEXT COLLATE "C" NOT NULL,
    timestamp TEXT COLLATE "C" NOT NULL,
    user_query TEXT COLLATE "C" NOT NULL,
    locale TEXT,
    page BIGINT NOT NULL,
    total_matches BIGINT NOT NULL,
    result_count BIGINT NOT NULL,
    retrieval TEXT NOT NULL,
    match TEXT NOT NULL,
    query_response_hit_ids TEXT NOT NULL,
    latency_ms DOUBLE PRECISION NOT NULL,
    rewritten_query TEXT,
    page_size BIGINT
);
CREATE INDEX query_log_account_time ON query_log(account_id, timestamp);
CREATE INDEX query_log_time ON query_log(timestamp);

CREATE TABLE ubi_events (
    event_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id TEXT COLLATE "C" NOT NULL,
    query_id TEXT COLLATE "C" NOT NULL,
    action_name TEXT COLLATE "C" NOT NULL,
    object_id TEXT COLLATE "C" NOT NULL,
    position BIGINT NOT NULL,
    timestamp TEXT COLLATE "C" NOT NULL,
    received_at TEXT COLLATE "C" NOT NULL,
    UNIQUE (account_id, query_id, action_name, object_id, timestamp)
);
CREATE INDEX ubi_events_account_time ON ubi_events(account_id, timestamp);
CREATE INDEX ubi_events_query ON ubi_events(query_id);
CREATE INDEX ubi_events_time ON ubi_events(timestamp);

-- Drops an insert for an account that does not exist. The lock conflicts with the purge's FOR UPDATE, so an insert
-- racing a deletion either commits before the purge reads, or waits for it and then finds no account.
CREATE FUNCTION drop_insert_without_account() RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    PERFORM 1 FROM accounts WHERE account_id = NEW.account_id FOR KEY SHARE;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END
$$;
