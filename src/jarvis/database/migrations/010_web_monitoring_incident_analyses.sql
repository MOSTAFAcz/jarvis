CREATE TABLE IF NOT EXISTS web_monitoring_incident_analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    finding_id INTEGER NOT NULL UNIQUE REFERENCES web_findings (id),
    monitor_id INTEGER NOT NULL REFERENCES web_monitors (id),
    kind TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('low', 'medium', 'high', 'critical')),
    category TEXT NOT NULL,
    summary TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    likely_cause TEXT NOT NULL,
    recommended_steps_json TEXT NOT NULL,
    confidence REAL NOT NULL CHECK (confidence >= 0.0 AND confidence <= 1.0),
    requires_human_attention INTEGER NOT NULL CHECK (requires_human_attention IN (0, 1)),
    model TEXT NOT NULL,
    context_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_web_monitoring_incident_analyses_finding
    ON web_monitoring_incident_analyses (finding_id);
CREATE INDEX IF NOT EXISTS idx_web_monitoring_incident_analyses_monitor
    ON web_monitoring_incident_analyses (monitor_id, created_at);
CREATE INDEX IF NOT EXISTS idx_web_monitoring_incident_analyses_severity
    ON web_monitoring_incident_analyses (severity, created_at);

UPDATE app_meta SET value = '10' WHERE key = 'schema_phase';
