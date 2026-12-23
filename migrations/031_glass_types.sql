-- Every kind of glass gets its own price row in the CMS.
-- "unset" means that the owner has not named a price yet. It differs from zero, which means "no surcharge".
INSERT INTO prices (id, name, category, amount, currency, metadata) VALUES
    ('glass_gray',   'Серое (графит)', 'glass', 0, 'USD', '{"glass_type":"2","unit":"sqm","unset":true}'::jsonb),
    ('glass_bronze', 'Бронза',         'glass', 0, 'USD', '{"glass_type":"3","unit":"sqm","unset":true}'::jsonb),
    ('glass_fluted', 'Рифлёное',       'glass', 0, 'USD', '{"glass_type":"4","unit":"sqm","unset":true}'::jsonb)
ON CONFLICT DO NOTHING;

-- One "stripes" rate becomes three. The new rows start with the current rate, so no quote changes.
INSERT INTO prices (id, name, category, amount, currency, metadata)
SELECT v.id, v.name, p.category, p.amount, p.currency, jsonb_build_object('unit', 'sqm', 'addon_type', v.addon)
FROM prices p, (VALUES
    ('addon_matting_band',  'Широкая матовая полоса',        'matting_band'),
    ('addon_matting_lines', 'Матовое с прозрачными полосами', 'matting_lines')
) AS v(id, name, addon)
WHERE p.id = 'addon_matting_stripes'
ON CONFLICT DO NOTHING;
UPDATE prices SET name = 'Матовая полоса с переходом' WHERE id = 'addon_matting_stripes' AND name = 'Матовые полосы';
