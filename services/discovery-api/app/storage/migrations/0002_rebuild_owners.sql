-- Queued rebuild jobs belong to the API process that queued them. The process records itself here every lease period,
-- and the startup sweep fails a queued job only when its owner has gone quiet (app/accounts/rebuilds.py).

CREATE TABLE rebuild_owners (
    owner_id TEXT COLLATE "C" PRIMARY KEY,
    host TEXT NOT NULL,
    last_seen DOUBLE PRECISION NOT NULL
);

ALTER TABLE rebuild_jobs ADD COLUMN owner_id TEXT COLLATE "C";
