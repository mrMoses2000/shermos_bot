-- One crew calendar. Existing conflicting bookings must be resolved before upgrade.
-- UTC timestamp arithmetic keeps the GiST expression immutable even across DST.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='measurements'::regclass
                   AND conname='no_overlapping_measurements') THEN
        ALTER TABLE measurements ADD CONSTRAINT no_overlapping_measurements
        EXCLUDE USING gist (
            tsrange(scheduled_time AT TIME ZONE 'UTC',
                    (scheduled_time AT TIME ZONE 'UTC') + duration_minutes * interval '1 minute',
                    '[)') WITH &&
        ) WHERE (status IN ('scheduled','confirmed'));
    END IF;
END $$;
