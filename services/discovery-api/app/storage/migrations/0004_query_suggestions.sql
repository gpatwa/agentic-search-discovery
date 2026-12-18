-- Query completions mined offline from an account's own query log (app/suggestions), replaced as a whole by each run.
-- They live with the merchandising tables so the data plane's snapshot carries them (app/merchandising/store.py).

CREATE TABLE query_suggestions (
    account_id TEXT COLLATE "C" NOT NULL,
    query TEXT COLLATE "C" NOT NULL,
    searches BIGINT NOT NULL,
    via_synonyms BIGINT NOT NULL,
    mined_at TEXT COLLATE "C" NOT NULL,
    PRIMARY KEY (account_id, query)
);
