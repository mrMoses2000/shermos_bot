-- The owner's kinds of showers become products like all others. Nobody has said yet how they open, so the master counts them.
UPDATE prices SET category = 'product',
    metadata = metadata || '{"look": {"group": "shower", "opening": "other"}}'::jsonb
WHERE category = 'shower';

-- One name for one product in the cabinet, in the chat and in the calculation.
UPDATE prices SET name = v.new FROM (VALUES
    ('base_fixed_standard',    'Стационарная',                  'Без двери'),
    ('base_sliding2_standard', 'Раздвижная 2 створки',          'Раздвижная, 2 створки'),
    ('base_sliding3_standard', 'Раздвижная 3 створки',          'Раздвижная, 3 створки'),
    ('base_sliding4_standard', 'Раздвижная 4 створки',          'Раздвижная, 4 створки'),
    ('rate_framed_swing',      'В профиле с распашной дверью',  'Распашная дверь')
) AS v(id, old, new)
WHERE prices.id = v.id AND prices.name = v.old;

-- A surcharge is called like its glass.
UPDATE prices p SET name = m.name || CASE p.metadata->>'scope' WHEN 'framed' THEN ', в профиле' ELSE ', душевые и цельное стекло' END
FROM materials m
WHERE p.category = 'glass' AND m.id = p.metadata->>'material' AND p.metadata->>'scope' IN ('framed', 'frameless');

-- New glasses and colours are drawn from their own data, nobody has to write code for them.
UPDATE materials SET pending_codegen = false WHERE pending_codegen AND kind IN ('glass', 'frame');

ALTER TABLE gallery_works DROP CONSTRAINT IF EXISTS gallery_works_partition_type_check;
ALTER TABLE gallery_works ADD CONSTRAINT gallery_works_partition_type_check
    CHECK (partition_type IN ('fixed', 'swing', 'sliding_2', 'sliding_3', 'sliding_4', 'sliding_5', 'sliding_6'));
