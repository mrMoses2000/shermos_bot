-- One catalogue: every glass and every profile colour owns its price rows (metadata.material).
ALTER TABLE prices ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT true;

-- The printed list had a second column for fluted glass. It becomes one surcharge, so the four differences must agree.
DO $$
DECLARE differences NUMERIC[];
BEGIN
    SELECT array_agg(DISTINCT t.amount - s.amount) INTO differences
    FROM prices t JOIN prices s ON s.id = replace(t.id, '_textured', '_standard')
    WHERE t.id LIKE 'base\_%\_textured' AND t.is_active;
    IF array_length(differences, 1) > 1 THEN
        RAISE EXCEPTION 'Fluted glass has different surcharges: %. Make them equal before the update.', differences;
    END IF;
    IF differences IS NOT NULL THEN
        INSERT INTO prices (id, name, category, amount, currency, metadata)
        VALUES ('glass_framed_4', 'Рифлёное, в профиле', 'glass', greatest(differences[1], 0), 'USD',
                '{"material":"glass_4","scope":"framed","unit":"sqm"}'::jsonb)
        ON CONFLICT (id) DO NOTHING;
        -- Rows with a history cannot be deleted.
        UPDATE prices SET is_active = false WHERE id LIKE 'base\_%\_textured';
    END IF;
END $$;

UPDATE prices SET metadata = metadata - 'glass_type' || jsonb_build_object(
    'material', 'glass_' || (metadata->>'glass_type'), 'scope', 'frameless')
WHERE id IN ('glass_gray', 'glass_bronze', 'glass_fluted') AND metadata ? 'glass_type';

-- In a profile gray and bronze cost as much as clear glass, by the same list. Colours that the owner added later
-- were counted at that rate too. Outside the list their price is still unknown.
INSERT INTO prices (id, name, category, amount, currency, metadata)
SELECT 'glass_framed_' || substr(m.id, 7), m.name || ', в профиле', 'glass', 0, 'USD',
       jsonb_build_object('material', m.id, 'scope', 'framed', 'unit', 'sqm')
FROM materials m WHERE m.kind = 'glass' AND m.id LIKE 'glass\_%' AND m.id <> 'glass_1'
ON CONFLICT (id) DO NOTHING;
INSERT INTO prices (id, name, category, amount, currency, metadata)
SELECT 'glass_frameless_' || substr(m.id, 7), m.name || ', душевые и цельное стекло', 'glass', 0, 'USD',
       jsonb_build_object('material', m.id, 'scope', 'frameless', 'unit', 'sqm', 'unset', true)
FROM materials m WHERE m.kind = 'glass' AND m.id LIKE 'glass\_%' AND m.id NOT IN ('glass_1', 'glass_2', 'glass_3', 'glass_4')
ON CONFLICT (id) DO NOTHING;

UPDATE prices SET name = replace(regexp_replace(name, ' — .*$', ''), ' ств.', ' створки')
WHERE id LIKE 'base\_%\_standard';

-- One surcharge for all "not black" profiles becomes a percentage of each colour.
INSERT INTO prices (id, name, category, amount, currency, metadata)
SELECT 'frame_price_' || substr(m.id, 7), m.name || ', профиль', 'frame',
       CASE WHEN coalesce(m.price_modifier, 1) > 1.001 THEN p.amount ELSE 0 END, '%',
       jsonb_build_object('material', m.id)
FROM materials m CROSS JOIN prices p
WHERE m.kind = 'frame' AND m.id LIKE 'frame\_%' AND p.id = 'mod_frame_nonblack'
ON CONFLICT (id) DO NOTHING;
UPDATE prices SET is_active = false WHERE id = 'mod_frame_nonblack';

-- Services of the owner are now a part of the calculation.
UPDATE prices SET category = 'service', metadata = metadata - 'manual' || '{"mode":"ask"}'::jsonb
WHERE category = 'addon' AND metadata ? 'manual';

-- A changed design stays in the same order. Earlier variants are kept here.
ALTER TABLE orders ADD COLUMN IF NOT EXISTS versions JSONB NOT NULL DEFAULT '[]'::jsonb;
-- A new picture for the same order gets three more attempts. The numbers go on, so a late old picture is recognised.
ALTER TABLE photo_jobs ADD COLUMN IF NOT EXISTS last_attempt INT NOT NULL DEFAULT 3;

-- The language in which the client writes. Ready-made messages are translated just before sending.
ALTER TABLE clients ADD COLUMN IF NOT EXISTS language TEXT NOT NULL DEFAULT 'ru';
ALTER TABLE outbound_events ADD COLUMN IF NOT EXISTS sent_text TEXT;
