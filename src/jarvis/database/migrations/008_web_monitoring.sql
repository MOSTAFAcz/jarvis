CREATE TABLE IF NOT EXISTS web_monitors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    mode TEXT NOT NULL CHECK (mode IN ('availability', 'content', 'selector')),
    selector TEXT,
    interval_seconds INTEGER NOT NULL CHECK (interval_seconds >= 60),
    timeout_seconds REAL NOT NULL CHECK (timeout_seconds > 0),
    expected_status_min INTEGER NOT NULL DEFAULT 200 CHECK (expected_status_min BETWEEN 100 AND 599),
    expected_status_max INTEGER NOT NULL DEFAULT 299 CHECK (expected_status_max BETWEEN 100 AND 599),
    max_bytes INTEGER NOT NULL CHECK (max_bytes >= 1),
    max_redirects INTEGER NOT NULL CHECK (max_redirects BETWEEN 0 AND 10),
    headers_json TEXT NOT NULL DEFAULT '{}',
    content_hash_algo TEXT NOT NULL DEFAULT 'sha256' CHECK (content_hash_algo = 'sha256'),
    next_run_at TEXT NOT NULL,
    last_status TEXT NOT NULL DEFAULT 'unknown' CHECK (
        last_status IN ('unknown', 'up', 'down', 'changed', 'blocked')
    ),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (expected_status_min <= expected_status_max),
    CHECK (json_valid(headers_json))
);

CREATE TABLE IF NOT EXISTS web_monitor_state (
    monitor_id INTEGER PRIMARY KEY REFERENCES web_monitors (id) ON DELETE CASCADE,
    last_check_at TEXT,
    last_success_at TEXT,
    last_failure_at TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    consecutive_successes INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_successes >= 0),
    last_http_status INTEGER,
    last_latency_ms INTEGER CHECK (last_latency_ms IS NULL OR last_latency_ms >= 0),
    last_error TEXT,
    last_content_hash TEXT,
    last_etag TEXT,
    last_modified TEXT,
    last_snapshot_excerpt TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS web_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    monitor_id INTEGER NOT NULL REFERENCES web_monitors (id) ON DELETE CASCADE,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('ok', 'changed', 'failed', 'blocked')),
    http_status INTEGER,
    latency_ms INTEGER CHECK (latency_ms IS NULL OR latency_ms >= 0),
    final_url TEXT,
    content_hash TEXT,
    content_length INTEGER CHECK (content_length IS NULL OR content_length >= 0),
    error_kind TEXT,
    error_detail TEXT,
    response_fingerprint TEXT,
    worker_id TEXT,
    attempt INTEGER NOT NULL DEFAULT 1 CHECK (attempt >= 1)
);

CREATE TABLE IF NOT EXISTS web_findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    monitor_id INTEGER NOT NULL REFERENCES web_monitors (id) ON DELETE CASCADE,
    check_id INTEGER REFERENCES web_checks (id) ON DELETE SET NULL,
    kind TEXT NOT NULL CHECK (
        kind IN ('outage', 'recovered', 'content_changed', 'status_changed', 'timeout', 'blocked_by_policy')
    ),
    severity_hint TEXT NOT NULL CHECK (severity_hint IN ('P1', 'P2', 'P3')),
    summary TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json)),
    dedupe_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    notified_at TEXT
);

CREATE TABLE IF NOT EXISTS web_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    monitor_id INTEGER REFERENCES web_monitors (id) ON DELETE SET NULL,
    check_id INTEGER REFERENCES web_checks (id) ON DELETE SET NULL,
    outcome TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_web_monitors_identity
    ON web_monitors (url, mode, COALESCE(selector, ''));
CREATE INDEX IF NOT EXISTS idx_web_monitors_due
    ON web_monitors (enabled, next_run_at);
CREATE INDEX IF NOT EXISTS idx_web_checks_monitor_started
    ON web_checks (monitor_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_web_findings_monitor_created
    ON web_findings (monitor_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_web_findings_dedupe
    ON web_findings (dedupe_key, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_web_audit_monitor_created
    ON web_audit (monitor_id, created_at DESC);

UPDATE app_meta SET value = '8' WHERE key = 'schema_phase';
