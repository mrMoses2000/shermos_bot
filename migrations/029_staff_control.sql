-- Prior visits have no pending alerts. Only new incidents start an acknowledgement timer.
ALTER TABLE visit_history
    ADD COLUMN IF NOT EXISTS alert_slot TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS acknowledged_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS acknowledged_by TEXT,
    ADD COLUMN IF NOT EXISTS escalated_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_visit_open_alerts ON visit_history(created_at)
    WHERE alert_slot IS NOT NULL AND acknowledged_at IS NULL AND resolved_at IS NULL;

CREATE TABLE IF NOT EXISTS price_history (
    id BIGSERIAL PRIMARY KEY,
    price_id TEXT NOT NULL REFERENCES prices(id),
    name TEXT NOT NULL,
    old_amount NUMERIC(12,2),
    new_amount NUMERIC(12,2) NOT NULL,
    currency TEXT NOT NULL,
    actor TEXT,
    price_version TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS idx_price_history_recent ON price_history(price_id,id DESC);

-- Protect both the immediate send and a claimed retry for longer than WAHA's HTTP timeout.
ALTER TABLE outbound_events
    ADD COLUMN IF NOT EXISTS reserved_until TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS send_generation BIGINT NOT NULL DEFAULT 0;
