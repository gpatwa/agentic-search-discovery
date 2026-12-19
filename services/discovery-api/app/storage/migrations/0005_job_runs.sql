-- Offline jobs the API schedules per account (app/jobs): one row per job and account. A run takes the row as a lease
-- (status 'running', a holder and an expiry it renews), so with several control-plane hosts only one runs a given
-- account at a time, and a run whose host died is taken over once its lease expires. Counts only, never query text.

CREATE TABLE job_runs (
    job TEXT COLLATE "C" NOT NULL,
    account_id TEXT COLLATE "C" NOT NULL,
    status TEXT COLLATE "C" NOT NULL,
    holder TEXT COLLATE "C",
    lease_expires_at DOUBLE PRECISION NOT NULL DEFAULT 0,
    started_at DOUBLE PRECISION,
    finished_at DOUBLE PRECISION,
    last_success_at DOUBLE PRECISION,
    next_due_at DOUBLE PRECISION NOT NULL DEFAULT 0,
    run_trigger TEXT COLLATE "C",
    output_count BIGINT NOT NULL DEFAULT 0,
    result TEXT COLLATE "C",
    error TEXT COLLATE "C",
    PRIMARY KEY (job, account_id)
);
