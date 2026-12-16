-- Phase 12: Server and network monitoring (infra monitoring).
-- Creates local target, state, check, finding and audit tables for active probes
-- of hosts, TCP ports, DNS names, ICMP endpoints and systemd services.
-- Lease-safe claim/release/recover semantics mirror web monitoring (migrations 008–010).

CREATE TABLE IF NOT EXISTS infra_targets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('host', 'tcp', 'dns', 'icmp', 'service')),
    address TEXT NOT NULL,
    port INTEGER CHECK (port IS NULL OR port BETWEEN 1 AND 65535),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    interval_seconds INTEGER NOT NULL CHECK (interval_seconds >= 30),
    timeout_seconds REAL NOT NULL CHECK (timeout_seconds > 0),
    failure_threshold INTEGER NOT NULL DEFAULT 2 CHECK (failure_threshold BETWEEN 1 AND 10),
    thresholds_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(thresholds_json)),
    next_run_at TEXT NOT NULL,
    last_status TEXT NOT NULL DEFAULT 'unknown' CHECK (
        last_status IN ('unknown', 'up', 'degraded', 'down')
    ),
    lease_until TEXT,
    lease_owner TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (kind != 'tcp' OR port IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS infra_target_state (
    target_id INTEGER PRIMARY KEY REFERENCES infra_targets (id) ON DELETE CASCADE,
    last_check_at TEXT,
    last_success_at TEXT,
    last_failure_at TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    consecutive_degraded INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_degraded >= 0),
    consecutive_successes INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_successes >= 0),
    last_result TEXT CHECK (
        last_result IS NULL OR last_result IN ('ok', 'degraded', 'failed', 'unknown')
    ),
    last_metrics_json TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS infra_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_id INTEGER NOT NULL REFERENCES infra_targets (id) ON DELETE CASCADE,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('ok', 'degraded', 'failed', 'unknown')),
    latency_ms INTEGER CHECK (latency_ms IS NULL OR latency_ms >= 0),
    error_kind TEXT,
    error_detail TEXT,
    metrics_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metrics_json)),
    worker_id TEXT,
    attempt INTEGER NOT NULL DEFAULT 1 CHECK (attempt >= 1)
);

CREATE TABLE IF NOT EXISTS infra_findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_id INTEGER NOT NULL REFERENCES infra_targets (id) ON DELETE CASCADE,
    check_id INTEGER REFERENCES infra_checks (id) ON DELETE SET NULL,
    kind TEXT NOT NULL CHECK (
        kind IN (
            'outage',
            'recovered',
            'threshold',
            'degraded',
            'service_down',
            'service_up',
            'dns_failure',
            'probe_unavailable'
        )
    ),
    severity_hint TEXT NOT NULL CHECK (severity_hint IN ('P1', 'P2', 'P3')),
    summary TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json)),
    dedupe_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    notified_at TEXT
);

CREATE TABLE IF NOT EXISTS infra_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_id INTEGER REFERENCES infra_targets (id) ON DELETE SET NULL,
    check_id INTEGER REFERENCES infra_checks (id) ON DELETE SET NULL,
    outcome TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_infra_targets_identity
    ON infra_targets (kind, address, COALESCE(port, 0));
CREATE INDEX IF NOT EXISTS idx_infra_targets_due
    ON infra_targets (enabled, next_run_at);
CREATE INDEX IF NOT EXISTS idx_infra_targets_lease
    ON infra_targets (enabled, lease_until, next_run_at);
CREATE INDEX IF NOT EXISTS idx_infra_checks_target_started
    ON infra_checks (target_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_infra_findings_target_created
    ON infra_findings (target_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_infra_findings_dedupe
    ON infra_findings (dedupe_key, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_infra_audit_target_created
    ON infra_audit (target_id, created_at DESC);

UPDATE app_meta SET value = '12' WHERE key = 'schema_phase';
