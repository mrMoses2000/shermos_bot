"""Integration smoke tests — require real Postgres and Redis on the server.

Run via: bash scripts/test_integration.sh
These tests are automatically SKIPPED locally (addopts = -m 'not integration').
"""

import pytest

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_postgres_select_one(pg_pool_integration):
    result = await pg_pool_integration.fetchval("SELECT 1")
    assert result == 1


@pytest.mark.asyncio
async def test_postgres_migrations_applied(pg_pool_integration):
    # All migrations should have created the core tables.
    rows = await pg_pool_integration.fetch(
        "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname='public'"
    )
    names = {r["tablename"] for r in rows}
    assert "outbound_events" in names
    assert "inbound_events" in names
    assert "measurements" in names


@pytest.mark.asyncio
async def test_redis_set_get(redis_client_integration):
    await redis_client_integration.client.set("test:smoke", "ok")
    val = await redis_client_integration.client.get("test:smoke")
    # RedisClient connects with decode_responses=True → values come back as str.
    assert val == "ok"


@pytest.mark.asyncio
async def test_handle_becomes_a_part_of_the_price(pg_pool_integration):
    from pathlib import Path

    sql = (Path(__file__).parents[1] / "migrations/034_handle_included.sql").read_text()
    async with pg_pool_integration.acquire() as conn:
        change = conn.transaction()
        await change.start()
        try:
            for was, now, entries in ((95, 95, 0), (80, 0, 1)):  # A price that the owner has chosen stays.
                await conn.execute("DELETE FROM price_history WHERE price_id='addon_handle'")
                await conn.execute(
                    """INSERT INTO prices (id,name,category,amount,currency) VALUES ('addon_handle','Дверная ручка','addon',$1::int,'USD')
                    ON CONFLICT (id) DO UPDATE SET amount=EXCLUDED.amount""", was)
                await conn.execute(sql)
                row = await conn.fetchrow("SELECT amount, is_active FROM prices WHERE id='addon_handle'")
                assert (row["amount"], row["is_active"]) == (now, True)
                assert await conn.fetchval("SELECT count(*) FROM price_history WHERE price_id='addon_handle'") == entries
        finally:
            await change.rollback()
