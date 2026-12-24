-- The owner: a handle for 80 USD was a relic, it is a part of the partition. The row stays, so a price can be set again.
WITH changed AS (
    UPDATE prices SET amount = 0, updated_at = clock_timestamp()
    WHERE id = 'addon_handle' AND amount = 80 AND currency = 'USD'
    RETURNING *
)
INSERT INTO price_history (price_id, name, old_amount, new_amount, currency, actor, price_version)
SELECT id, name, 80, amount, currency, NULL, updated_at FROM changed;
