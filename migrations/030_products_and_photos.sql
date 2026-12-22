-- Swing doors, five-sided showers and the place a work was made for.
ALTER TABLE gallery_works DROP CONSTRAINT IF EXISTS gallery_works_partition_type_check;
ALTER TABLE gallery_works ADD CONSTRAINT gallery_works_partition_type_check
    CHECK (partition_type IN ('fixed', 'swing', 'sliding_2', 'sliding_3', 'sliding_4'));
ALTER TABLE gallery_works DROP CONSTRAINT IF EXISTS gallery_works_shape_check;
ALTER TABLE gallery_works ADD CONSTRAINT gallery_works_shape_check
    CHECK (shape IN ('Прямая', 'Г-образная', 'П-образная', 'Пятиугольная'));
ALTER TABLE gallery_works ADD COLUMN IF NOT EXISTS place TEXT;
ALTER TABLE gallery_works DROP CONSTRAINT IF EXISTS gallery_works_place_check;
ALTER TABLE gallery_works ADD CONSTRAINT gallery_works_place_check
    CHECK (place IN ('room', 'office', 'bathroom'));

-- Realistic pictures are rendered by another computer that asks for work over HTTPS.
CREATE TABLE IF NOT EXISTS photo_jobs (
    request_id TEXT PRIMARY KEY REFERENCES orders(request_id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'rendering', 'ready', 'sending', 'sent', 'skipped', 'failed')),
    attempts INT NOT NULL DEFAULT 0,
    send_attempts INT NOT NULL DEFAULT 0,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_photo_jobs_open ON photo_jobs(created_at)
    WHERE status IN ('pending', 'rendering', 'ready');
