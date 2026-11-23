ALTER TABLE github_jobs ADD COLUMN worker_id TEXT;
ALTER TABLE github_jobs ADD COLUMN lease_expires_at TEXT;

CREATE INDEX IF NOT EXISTS idx_github_jobs_lease
    ON github_jobs (status, lease_expires_at);
CREATE INDEX IF NOT EXISTS idx_github_jobs_worker
    ON github_jobs (worker_id);

UPDATE app_meta SET value = '3' WHERE key = 'schema_phase';
