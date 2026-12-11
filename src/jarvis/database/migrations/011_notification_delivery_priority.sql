-- Idempotent notification escalation deliveries.
--
-- Concurrent handlers (for example the same GitHub delivery processed after a
-- lease-expiry race) could each insert an escalation delivery, and a crash
-- between updating a notification's priority and inserting the delivery could
-- lose the escalation on retry. Recording the delivery priority and enforcing
-- one delivery per (notification, adapter, priority) lets the engine repair a
-- missing delivery with INSERT ... ON CONFLICT DO NOTHING instead of blindly
-- inserting again.
ALTER TABLE notification_deliveries
    ADD COLUMN priority TEXT NOT NULL DEFAULT 'P3'
    CHECK (priority IN ('P1', 'P2', 'P3'));

-- Backfill from the notification's current priority. Historical rows predate
-- the column, so this is the best available signal for an existing database.
UPDATE notification_deliveries
SET priority = COALESCE(
    (
        SELECT notification_events.priority
        FROM notification_events
        WHERE notification_events.id = notification_deliveries.notification_id
    ),
    'P3'
);

-- Pre-existing databases may already contain duplicate deliveries created by
-- the escalation race. Collapse them to a single row per key before adding the
-- unique index: prefer a still-pending delivery, then the newest row. This is a
-- no-op on clean databases and keeps additive upgrades safe to retry.
DELETE FROM notification_deliveries
WHERE id NOT IN (
    SELECT id
    FROM (
        SELECT
            id,
            ROW_NUMBER() OVER (
                PARTITION BY notification_id, adapter, priority
                ORDER BY (state = 'queued') DESC, id DESC
            ) AS duplicate_rank
        FROM notification_deliveries
    )
    WHERE duplicate_rank = 1
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_notification_deliveries_unique_priority
    ON notification_deliveries (notification_id, adapter, priority);

UPDATE app_meta SET value = '11' WHERE key = 'schema_phase';
