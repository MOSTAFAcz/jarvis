-- Schema Phase 13: AI Extension (historical context, recurring incidents, trends)

-- Add indexes for historical context retrieval
CREATE INDEX IF NOT EXISTS idx_incident_analyses_repository_created
    ON github_incident_analyses (repository, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_incident_analyses_category_created
    ON github_incident_analyses (category, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_incident_analyses_event_created
    ON github_incident_analyses (event, created_at DESC);

-- Recurring incident patterns detected across analyses
CREATE TABLE IF NOT EXISTS ai_recurring_patterns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern_key TEXT NOT NULL UNIQUE,          -- e.g., "workflow_failure:dependency_update"
    repository TEXT,                            -- NULL means cross-repository pattern
    event TEXT NOT NULL,
    category TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    occurrence_count INTEGER NOT NULL DEFAULT 1 CHECK (occurrence_count >= 1),
    severity_trend TEXT NOT NULL CHECK (severity_trend IN ('improving', 'stable', 'worsening')),
    typical_severity TEXT NOT NULL CHECK (typical_severity IN ('low', 'medium', 'high', 'critical')),
    confidence REAL NOT NULL CHECK (confidence >= 0.0 AND confidence <= 1.0),
    evidence_summary TEXT NOT NULL,             -- Concatenated key evidence from occurrences
    recommended_action TEXT,                    -- Suggested action for this pattern
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ai_recurring_patterns_repo_event
    ON ai_recurring_patterns (repository, event, last_seen_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_recurring_patterns_category
    ON ai_recurring_patterns (category, last_seen_at DESC);

-- Trend analysis snapshots (periodic aggregations)
CREATE TABLE IF NOT EXISTS ai_trend_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    period_start TEXT NOT NULL,                 -- ISO timestamp, start of aggregation period
    period_end TEXT NOT NULL,                   -- ISO timestamp, end of aggregation period
    repository TEXT,                            -- NULL means global trend
    total_incidents INTEGER NOT NULL DEFAULT 0 CHECK (total_incidents >= 0),
    critical_count INTEGER NOT NULL DEFAULT 0 CHECK (critical_count >= 0),
    high_count INTEGER NOT NULL DEFAULT 0 CHECK (high_count >= 0),
    medium_count INTEGER NOT NULL DEFAULT 0 CHECK (medium_count >= 0),
    low_count INTEGER NOT NULL DEFAULT 0 CHECK (low_count >= 0),
    top_categories_json TEXT NOT NULL,          -- JSON: [{"category": "...", "count": N}, ...]
    top_repositories_json TEXT NOT NULL,        -- JSON: [{"repository": "...", "count": N}, ...]
    avg_confidence REAL NOT NULL CHECK (avg_confidence >= 0.0 AND avg_confidence <= 1.0),
    human_attention_rate REAL NOT NULL CHECK (human_attention_rate >= 0.0 AND human_attention_rate <= 1.0),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ai_trend_snapshots_repo_period
    ON ai_trend_snapshots (repository, period_start DESC);
CREATE INDEX IF NOT EXISTS idx_ai_trend_snapshots_period
    ON ai_trend_snapshots (period_start DESC);

-- Structured recommendations linked to analyses
CREATE TABLE IF NOT EXISTS ai_recommendations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    analysis_delivery_id TEXT NOT NULL REFERENCES github_incident_analyses (delivery_id),
    step_order INTEGER NOT NULL CHECK (step_order >= 1),
    action TEXT NOT NULL,                       -- Concrete recommended action
    action_type TEXT NOT NULL CHECK (action_type IN ('investigate', 'monitor', 'configure', 'escalate', 'document')),
    reasoning TEXT NOT NULL,                    -- Why this action is recommended
    confidence REAL NOT NULL CHECK (confidence >= 0.0 AND confidence <= 1.0),
    missing_info TEXT,                          -- What additional info would increase confidence
    requires_human BOOLEAN NOT NULL DEFAULT 1 CHECK (requires_human IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ai_recommendations_analysis
    ON ai_recommendations (analysis_delivery_id, step_order);

UPDATE app_meta SET value = '13' WHERE key = 'schema_phase';
