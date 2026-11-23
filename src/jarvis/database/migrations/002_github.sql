CREATE TABLE IF NOT EXISTS github_events (
    delivery_id TEXT PRIMARY KEY,
    event       TEXT NOT NULL,
    action      TEXT,
    repository  TEXT,
    installation_id TEXT,
    payload     TEXT NOT NULL,
    received_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_github_events_received
    ON github_events (received_at DESC);
CREATE INDEX IF NOT EXISTS idx_github_events_event_repo
    ON github_events (event, repository, received_at DESC);

CREATE TABLE IF NOT EXISTS github_jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id  TEXT NOT NULL REFERENCES github_events (delivery_id),
    kind         TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (
        status IN ('queued', 'running', 'done', 'failed', 'dead')
    ),
    run_after    TEXT NOT NULL,
    locked_at    TEXT,
    attempts     INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 5 CHECK (max_attempts >= 1),
    last_error   TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    CHECK (
        (status = 'running' AND locked_at IS NOT NULL)
        OR (status <> 'running' AND locked_at IS NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_github_jobs_claim
    ON github_jobs (status, run_after, id);
CREATE INDEX IF NOT EXISTS idx_github_jobs_delivery
    ON github_jobs (delivery_id);

CREATE TABLE IF NOT EXISTS github_audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id TEXT,
    event       TEXT,
    action      TEXT,
    outcome     TEXT NOT NULL,
    detail      TEXT,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_github_audit_created
    ON github_audit (created_at DESC);

INSERT OR IGNORE INTO app_meta (key, value) VALUES ('schema_phase', '2');
