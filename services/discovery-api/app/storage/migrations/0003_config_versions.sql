-- A counter per account, raised by every change to its rules, synonyms or rewrites (app/merchandising/store.py).
-- The data plane polls it to know when its in-memory copy of an account's search configuration is out of date.

CREATE TABLE config_versions (
    account_id TEXT COLLATE "C" PRIMARY KEY,
    version BIGINT NOT NULL
);
