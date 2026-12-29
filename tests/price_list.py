"""Types and steps of prices for the tests. All names and sums are invented."""
from src.db import postgres
from src.engine import kinds


def step(per_sqm=None, per_item=None, up_to=None, included=0.0):
    return {"up_to": up_to, "per_item": per_item, "per_sqm": per_sqm, "sqm_included": included}


def add_type(cache, name, look, *steps, measure="none", key=None):
    """A type in the memory only."""
    key = key or f"type_{len(cache._types)}"
    cache._types[key] = {"id": key, "name": name, "look": look, "measure": measure, "note": "", "is_active": True, "steps": list(steps)}
    return key


def set_rate(cache, key, per_sqm):
    cache._types[key]["steps"] = [step(per_sqm)]


async def save_type(pool, key, name, look, *steps, measure="none"):
    async with pool.acquire() as conn, conn.transaction():
        return await postgres.save_type(conn, {"id": key, "name": name, "look": look, "measure": measure, "note": "", "steps": list(steps)})


async def switch(pool, key, is_active=False):
    await pool.execute("UPDATE partition_types SET is_active=$2, updated_at=clock_timestamp() WHERE id=$1", key, is_active)


async def reset(pool):
    """The price list of a new database."""
    for table in ("price_history", "prices", "partition_types", "material_history", "materials"):
        await pool.execute(f"DELETE FROM {table}")
    for key, (name, group, opening, rate) in kinds.STANDARD.items():
        await save_type(pool, key, name, {"group": group, "opening": opening}, *[step(rate)] * bool(rate))
    await postgres.seed_default_materials(pool)
    await postgres.seed_default_prices(pool)
