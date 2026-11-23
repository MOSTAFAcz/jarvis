CREATE INDEX IF NOT EXISTS idx_github_audit_delivery_outcome
    ON github_audit (delivery_id, outcome);
CREATE INDEX IF NOT EXISTS idx_github_audit_event_outcome
    ON github_audit (event, outcome);
CREATE INDEX IF NOT EXISTS idx_github_jobs_status_updated
    ON github_jobs (status, updated_at);

UPDATE app_meta SET value = '4' WHERE key = 'schema_phase';
