CREATE TABLE IF NOT EXISTS discord_command_state (
    channel_id  TEXT PRIMARY KEY,
    cursor      TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE notification_deliveries_new (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    notification_id INTEGER NOT NULL REFERENCES notification_events (id),
    adapter         TEXT NOT NULL,
    recipient       TEXT NOT NULL,
    state           TEXT NOT NULL CHECK (
        state IN ('queued', 'processing', 'sent', 'acknowledged', 'dead')
    ),
    attempts        INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts    INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
    run_after       TEXT NOT NULL,
    lease_until     TEXT,
    worker_id       TEXT,
    claim_token     TEXT,
    last_error      TEXT,
    message_id      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

INSERT INTO notification_deliveries_new (
    id, notification_id, adapter, recipient, state, attempts, max_attempts,
    run_after, last_error, message_id, created_at, updated_at
)
SELECT
    id, notification_id, adapter, recipient, state, attempts, max_attempts,
    run_after, last_error, message_id, created_at, updated_at
FROM notification_deliveries;

DROP TABLE notification_deliveries;
ALTER TABLE notification_deliveries_new RENAME TO notification_deliveries;

CREATE INDEX IF NOT EXISTS idx_notification_deliveries_due
    ON notification_deliveries (state, run_after, id);
CREATE INDEX IF NOT EXISTS idx_notification_deliveries_notification
    ON notification_deliveries (notification_id);
CREATE INDEX IF NOT EXISTS idx_notification_deliveries_cooldown
    ON notification_deliveries (adapter, recipient, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_notification_deliveries_claim
    ON notification_deliveries (state, lease_until, run_after, id);

UPDATE app_meta SET value = '7' WHERE key = 'schema_phase';
