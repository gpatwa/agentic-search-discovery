-- A rebuild can be cancelled until it starts to swap the alias. Each of the two times is set by one conditional
-- UPDATE that requires the other to be unset, so a cancel and a swap exclude each other (app/accounts/rebuilds.py).

ALTER TABLE rebuild_jobs ADD COLUMN cancel_requested_at DOUBLE PRECISION;
ALTER TABLE rebuild_jobs ADD COLUMN swap_started_at DOUBLE PRECISION;
