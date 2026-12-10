ALTER TABLE web_monitors ADD COLUMN lease_until TEXT;
ALTER TABLE web_monitors ADD COLUMN lease_owner TEXT;

CREATE INDEX IF NOT EXISTS idx_web_monitors_lease
    ON web_monitors (enabled, lease_until, next_run_at);

UPDATE app_meta SET value = '9' WHERE key = 'schema_phase';
