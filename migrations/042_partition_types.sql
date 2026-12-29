-- Every kind of partition has a price of its own: per item, per square metre or both, in steps by size. See docs/PRICES.md.
CREATE TABLE partition_types (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    place TEXT NOT NULL CHECK (place IN ('framed', 'glass', 'shower', 'bath')),
    opening TEXT NOT NULL CHECK (opening IN ('fixed', 'sliding', 'sliding_2', 'sliding_3', 'sliding_4', 'sliding_5', 'sliding_6',
                                             'swing', 'swing_2', 'other')),
    form TEXT NOT NULL DEFAULT 'any' CHECK (form IN ('any', 'straight', 'corner', 'corner_entry', 'niche', 'pentagon', 'on_wall')),
    -- Which size chooses the step. No default: a forgotten answer would give every client the first step.
    measure TEXT NOT NULL CHECK (measure IN ('none', 'width', 'side', 'area')),
    note TEXT NOT NULL DEFAULT '',
    is_active BOOLEAN NOT NULL DEFAULT true,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (id, measure),
    CHECK (measure <> 'width' OR form IN ('straight', 'on_wall')),
    CHECK (measure <> 'side' OR form IN ('corner', 'corner_entry', 'pentagon'))
);
-- Two types of one look: nobody could say which price is the right one.
CREATE UNIQUE INDEX partition_types_one_per_look ON partition_types (place, opening, form) WHERE is_active AND opening <> 'other';

CREATE TABLE type_prices (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    type_id TEXT NOT NULL,
    measure TEXT NOT NULL,
    -- Only the upper limit is kept, so steps cannot overlap or leave a gap. NULL: any larger size.
    up_to NUMERIC(6,3) CHECK (up_to > 0),
    per_item NUMERIC(12,2) CHECK (per_item >= 0),
    -- Both sums are empty: the master names the price.
    per_sqm NUMERIC(12,2) CHECK (per_sqm >= 0),
    -- Square metres that the price per item already covers.
    sqm_included NUMERIC(6,3) NOT NULL DEFAULT 0 CHECK (sqm_included >= 0),
    -- The composite key does not let the measure change under old steps: 1.2 metres are not 1.2 square metres.
    FOREIGN KEY (type_id, measure) REFERENCES partition_types (id, measure) ON DELETE CASCADE,
    UNIQUE NULLS NOT DISTINCT (type_id, up_to),
    CHECK (measure <> 'none' OR up_to IS NULL),
    CHECK (up_to <= CASE WHEN measure = 'area' THEN 100 ELSE 20 END)  -- 120 is a width in centimetres.
);

-- Surcharges stay in prices, and what they belong to is a real link now.
ALTER TABLE prices
    ADD COLUMN material_id TEXT REFERENCES materials(id),
    ADD COLUMN type_id TEXT REFERENCES partition_types(id);  -- This surcharge is for one type and replaces the general one.
CREATE INDEX prices_material_idx ON prices (material_id);
CREATE INDEX prices_type_idx ON prices (type_id);
UPDATE prices SET material_id = metadata->>'material' WHERE metadata->>'material' IN (SELECT id FROM materials);
CREATE UNIQUE INDEX prices_one_per_material ON prices (material_id, (metadata->>'scope'), type_id) NULLS NOT DISTINCT
    WHERE material_id IS NOT NULL;

-- The history keeps the steps of a type as one entry.
ALTER TABLE price_history
    ALTER COLUMN price_id DROP NOT NULL,
    ALTER COLUMN new_amount DROP NOT NULL,
    ADD COLUMN type_id TEXT REFERENCES partition_types(id) ON DELETE CASCADE,
    ADD COLUMN old_steps JSONB,
    ADD COLUMN new_steps JSONB,
    ADD CHECK (num_nonnulls(price_id, type_id) = 1);
CREATE INDEX price_history_type_idx ON price_history (type_id, id DESC);

-- The standard list keeps its ids, so orders and projects still find their rows. What the owner has renamed, priced or
-- switched off stays that way. Screens on a bath were priced as showers, so they follow the rows of the showers.
CREATE TEMP TABLE standard ON COMMIT DROP AS
SELECT v.id, v.place, v.opening, coalesce(p.name, v.name) AS name, CASE WHEN p.id IS NULL THEN v.amount ELSE nullif(p.amount, 0) END AS amount,
       coalesce(p.is_active, true) AS is_active
FROM (VALUES
    ('base_fixed_standard',    'base_fixed_standard',    'framed', 'fixed',     'Без двери',                              130),
    ('base_sliding2_standard', 'base_sliding2_standard', 'framed', 'sliding_2', 'Раздвижная, 2 створки',                  150),
    ('base_sliding3_standard', 'base_sliding3_standard', 'framed', 'sliding_3', 'Раздвижная, 3 створки',                  160),
    ('base_sliding4_standard', 'base_sliding4_standard', 'framed', 'sliding_4', 'Раздвижная, 4 створки',                  160),
    ('rate_framed_swing',      'rate_framed_swing',      'framed', 'swing',     'Распашная дверь',                        NULL),
    ('rate_glass_fixed',       'rate_glass_fixed',       'glass',  'fixed',     'Цельное стекло без двери',               NULL),
    ('rate_glass_sliding',     'rate_glass_sliding',     'glass',  'sliding',   'Цельное стекло, раздвижное',             NULL),
    ('rate_glass_swing',       'rate_glass_swing',       'glass',  'swing',     'Цельное стекло с распашной дверью',      NULL),
    ('rate_shower_fixed',      'rate_shower_fixed',      'shower', 'fixed',     'Неподвижное стекло для душа',            NULL),
    ('rate_shower_sliding',    'rate_shower_sliding',    'shower', 'sliding',   'Душевая раздвижная',                     NULL),
    ('rate_shower_swing',      'rate_shower_swing',      'shower', 'swing',     'Душевая с распашной дверью',             NULL),
    ('rate_bath_fixed',        NULL,                     'bath',   'fixed',     'Шторка на ванну',                        NULL),
    ('rate_bath_sliding',      NULL,                     'bath',   'sliding',   'Раздвижная шторка на ванну',             NULL),
    ('rate_bath_swing',        NULL,                     'bath',   'swing',     'Шторка на ванну с распашной дверью',     NULL)
) AS v(id, old_id, place, opening, name, amount)
LEFT JOIN prices p ON p.id = v.old_id;
UPDATE standard b SET amount = s.amount, is_active = s.is_active FROM standard s
WHERE b.place = 'bath' AND s.id = replace(b.id, 'bath', 'shower');
UPDATE standard SET name = 'Неподвижное стекло для душа' WHERE name = 'Неподвижное стекло для душа или ванны';

INSERT INTO partition_types (id, name, place, opening, measure, is_active)
SELECT id, name, place, opening, 'none', is_active FROM standard;
INSERT INTO type_prices (type_id, measure, per_sqm) SELECT id, 'none', amount FROM standard WHERE amount IS NOT NULL;

-- The old rows stay for the history of prices only. Kinds that an owner has added himself are not moved here: their sizes
-- stand only in their names, so a person has to read them.
UPDATE prices SET category = 'replaced' WHERE category = 'base';
