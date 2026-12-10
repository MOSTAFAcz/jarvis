CREATE TABLE IF NOT EXISTS github_incident_analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id TEXT NOT NULL UNIQUE REFERENCES github_events (delivery_id),
    event TEXT NOT NULL,
    repository TEXT,
    summary TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('low', 'medium', 'high', 'critical')),
    category TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    likely_cause TEXT NOT NULL,
    recommended_steps_json TEXT NOT NULL,
    confidence REAL NOT NULL CHECK (confidence >= 0.0 AND confidence <= 1.0),
    requires_human_attention INTEGER NOT NULL CHECK (requires_human_attention IN (0, 1)),
    model TEXT NOT NULL,
    context_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_incident_analyses_delivery
    ON github_incident_analyses (delivery_id);
CREATE INDEX IF NOT EXISTS idx_incident_analyses_severity_created
    ON github_incident_analyses (severity, created_at);

UPDATE app_meta SET value = '5' WHERE key = 'schema_phase';
