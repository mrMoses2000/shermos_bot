CREATE TABLE IF NOT EXISTS business_policy (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    usd_kgs NUMERIC(10,4) CHECK (usd_kgs > 0 AND usd_kgs <= 100000),
    followup_hours INT NOT NULL DEFAULT 24 CHECK (followup_hours BETWEEN 0 AND 720)
);
INSERT INTO business_policy(singleton) VALUES (TRUE) ON CONFLICT DO NOTHING;

ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS followup_closed_at TIMESTAMPTZ;
ALTER TABLE measurements ADD COLUMN IF NOT EXISTS pending_address TEXT;
ALTER TABLE measurements ADD COLUMN IF NOT EXISTS reminder_version INTEGER NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS visit_history (
    id BIGSERIAL PRIMARY KEY,
    measurement_id BIGINT NOT NULL REFERENCES measurements(id) ON DELETE CASCADE,
    action TEXT NOT NULL,
    previous_address TEXT,
    proposed_address TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
