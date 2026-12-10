CREATE TABLE IF NOT EXISTS notification_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,
    priority    TEXT NOT NULL CHECK (priority IN ('P1', 'P2', 'P3')),
    title       TEXT NOT NULL,
    message     TEXT NOT NULL,
    source_key  TEXT NOT NULL,
    dedupe_key  TEXT NOT NULL UNIQUE,
    state       TEXT NOT NULL CHECK (
        state IN ('queued', 'sent', 'acknowledged', 'dead')
    ),
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notifications_state_created
    ON notification_events (state, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_notifications_source_created
    ON notification_events (source_key, created_at DESC);

CREATE TABLE IF NOT EXISTS notification_deliveries (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    notification_id INTEGER NOT NULL REFERENCES notification_events (id),
    adapter         TEXT NOT NULL,
    recipient       TEXT NOT NULL,
    state           TEXT NOT NULL CHECK (
        state IN ('queued', 'sent', 'acknowledged', 'dead')
    ),
    attempts        INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts    INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
    run_after       TEXT NOT NULL,
    last_error      TEXT,
    message_id      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notification_deliveries_due
    ON notification_deliveries (state, run_after, id);
CREATE INDEX IF NOT EXISTS idx_notification_deliveries_notification
    ON notification_deliveries (notification_id);
CREATE INDEX IF NOT EXISTS idx_notification_deliveries_cooldown
    ON notification_deliveries (adapter, recipient, created_at DESC);

CREATE TABLE IF NOT EXISTS notification_audit (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    notification_id INTEGER,
    delivery_id     INTEGER,
    outcome         TEXT NOT NULL,
    detail          TEXT,
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notification_audit_created
    ON notification_audit (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_notification_audit_notification
    ON notification_audit (notification_id);
CREATE INDEX IF NOT EXISTS idx_notification_audit_delivery
    ON notification_audit (delivery_id);

UPDATE app_meta SET value = '6' WHERE key = 'schema_phase';
