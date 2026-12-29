"""Steps of prices: one rule in the bot, in the database and in docs/PRICES.md."""
import random
import re
from pathlib import Path

import asyncpg
import pytest

from src.db import postgres
from src.engine import steps
from src.engine.business import price_lines, quote_text
from src.engine.pricing_cache import PricingCache
from src.engine.pricing_engine import calculate_price
from src.llm import actions_applier, live_catalog
from src.llm.live_catalog import price_args
from src.utils.query_parser import normalize_render_params
from tests.price_list import add_type, reset, save_type, step

ROOT = Path(__file__).parents[1]
NICHE = {"place": "bathroom", "shape": "Прямая", "partition_type": "swing", "height": 2, "glass_type": "1", "frame_color": "3", "matting": "none"}
CORNER = {**NICHE, "shape": "Г-образная", "shape_side": "left"}


def quote(cache, params, **more):
    params = normalize_render_params({**params, **more})
    cache.require_quotable(params)
    return calculate_price(**{**price_args(params), "cache": cache})


def test_size_at_the_limit_belongs_to_the_smaller_step():
    cache = PricingCache()
    look = {"group": "shower", "opening": "swing", "form": "straight"}
    add_type(cache, "Ниша", look, step(per_item=250, up_to=1.2), step(per_item=260, up_to=1.6), step(per_item=280), measure="width")
    assert [quote(cache, NICHE, width_a=width)["total_price"] for width in (0.7, 1.2, 1.201, 1.6, 1.61, 4)] == [250, 250, 260, 260, 280, 280]
    add_type(cache, "Угол", {"group": "shower", "opening": "swing", "form": "corner"}, step(per_item=310, up_to=1), step(per_item=330, up_to=1.2),
             measure="side")
    assert [quote(cache, CORNER, width_a=a, width_b=b)["total_price"] for a, b in ((1, .9), (.9, 1.1), (1.1, .9), (1.3, .8))] == [310, 330, 330, None]


def test_price_per_item_and_per_metre_are_two_lines():
    cache = PricingCache()
    cache._types["rate_framed_swing"].update(measure="area", steps=[step(per_item=400, up_to=3), step(per_item=400, per_sqm=130, included=3)])
    door = {**NICHE, "place": "room", "swing_handle": "Лево", "rows": 1, "cols": 1, "height": 2.5}
    small, big = (quote(cache, door, width_a=width, frame_color="2", matting="matting_solid") for width in (1.2, 2))
    assert price_lines(small)[0] == ("изделие", 400) and price_lines(big)[:2] == [("изделие", 400), ("2 м² сверх 3 м² по 130 $", 260)]
    for price in (small, big):
        assert round(sum(amount for _, amount in price_lines(price)), 2) == price["total_price"]
    text = quote_text("Распашная дверь", big, "http://x")
    assert "изделие 400 $, 2 м² сверх 3 м² по 130 $ 260 $" in text and "None" not in text
    cache._types["rate_framed_swing"].update(measure="none", steps=[step(per_item=100, per_sqm=50)])
    assert price_lines(quote(cache, door, width_a=2))[:2] == [("изделие", 100), ("5 м² по 50 $", 250)]


def test_surcharges_and_the_discount_come_on_top_of_a_price_per_item():
    cache = PricingCache()
    add_type(cache, "Ниша", {"group": "shower", "opening": "swing", "form": "straight"}, step(per_item=250))
    assert quote(cache, NICHE, width_a=1, matting="matting_solid")["total_price"] == 250 + 2 * 7
    assert quote(cache, NICHE, width_a=1, glass_type="2")["on_request"], "nobody has named the price of grey glass in showers"
    assert quote(cache, NICHE, width_a=5)["total_price"] == 235


@pytest.mark.parametrize("known, line", [
    ({"width_a": 1.5, "height": 2}, "это «Ниша»: 265 USD за изделие"), ({"width_a": "1,5", "height": "2"}, ""),
    ({"width_a": 1.7, "height": 2}, "это «Ниша»: цену мастер называет"), ({"width_a": 1.5, "height": None}, ""), ({"width_a": 1500, "height": 2000}, ""),
    ({"width_a": 1.5, "height": 2, "shape": "Г-образная"}, "")])
def test_model_reads_the_price_for_the_sizes_and_never_breaks_on_them(monkeypatch, known, line):
    cache = PricingCache()
    add_type(cache, "Ниша", {"group": "shower", "opening": "swing", "form": "straight"}, step(per_item=250, up_to=1.2), step(per_item=265, up_to=1.6),
             measure="width")
    monkeypatch.setattr(live_catalog, "pricing_cache", cache)
    said = live_catalog._price_for_sizes({**NICHE, **known})
    assert line in said if line else said == ""


def test_price_for_the_sizes_waits_for_the_third_wall_and_for_the_named_kind(monkeypatch):
    cache = PricingCache()
    monkeypatch.setattr(live_catalog, "pricing_cache", cache)
    add_type(cache, "Три стены", {"group": "shower", "opening": "swing", "form": "niche"}, step(per_item=500, up_to=5), step(per_item=700), measure="area")
    walls = {**NICHE, "shape": "П-образная", "width_a": 1, "width_b": 1}
    assert live_catalog._price_for_sizes(walls) == ""
    assert "700 USD за изделие. Доплаты" in live_catalog._price_for_sizes({**walls, "width_c": 1})
    # Nobody has named the price of grey glass in showers, so the calculation will have no sum.
    grey = live_catalog._price_for_sizes({**walls, "width_c": 1, "glass_type": "2"})
    assert "700 USD" in grey and "Общую сумму назовёт мастер" in grey and "прибавятся" not in grey
    fold = add_type(cache, "Гармошка", {"group": "framed", "opening": "other"}, step(per_sqm=410))
    room = {**NICHE, "place": "room", "system": "framed", "partition_type": "sliding_3", "width_a": 3, "height": 2.7}
    assert "Раздвижная, 3 створки" in live_catalog._price_for_sizes(room) and live_catalog._price_for_sizes({**room, "kind": fold}) == ""


def test_own_surcharge_of_a_material_off_sale_is_not_named():
    cache = PricingCache()
    general = next(row for row in cache._prices.values() if row.get("material_id") == "glass_4" and row["metadata"]["scope"] == "framed")
    own = {**general, "id": f"{general['id']}@base_sliding2_standard", "amount": 35, "type_id": "base_sliding2_standard"}
    cache._own[general["id"], "base_sliding2_standard"] = own
    assert "Свои доплаты вместо общих" in cache.catalog_text()
    del cache._materials["glass_4"]
    assert "Свои доплаты вместо общих" not in cache.catalog_text()


def test_door_of_two_leaves_after_a_talk_about_a_bath():
    cache = PricingCache()
    two = add_type(cache, "Двустворчатая", {"group": "framed", "opening": "swing_2"}, step(per_sqm=210))
    after_bath = {**NICHE, "place": "room", "system": "framed", "on_bath": True, "width_a": 1.6, "height": 2.5, "kind": two}
    settled = cache.settle(normalize_render_params(after_bath))
    assert (settled["on_bath"], settled["door_leaves"]) == (False, 2) and quote(cache, settled)["total_price"] == 840


@pytest.mark.parametrize("status", ["new", "confirmed", "in_progress"])
def test_order_counted_by_a_row_that_was_not_moved_stays(monkeypatch, status):
    """After «спасибо» the model often repeats the calculation. Nothing says that the price is another one now."""
    cache = PricingCache()
    monkeypatch.setattr(live_catalog, "pricing_cache", cache)
    monkeypatch.setattr(actions_applier, "pricing_cache", cache)
    params = normalize_render_params({**CORNER, "width_a": 1, "width_b": 1})
    price = {"total_price": 930, "currency": "USD", "details": {"product": {"id": "product_ab", "name": "Своё"}}}
    order = {"status": status, "details_json": {**params, "kind": "product_ab"}, "price": price}
    assert live_catalog.current_quote(order)
    assert "kind" not in actions_applier._changes(order, params)
    other = add_type(cache, "Другое", {"group": "shower", "opening": "swing", "form": "corner"}, step(per_item=300))
    assert "kind" in actions_applier._changes(order, {**params, "kind": other}), "now the client has asked for another product"


def test_area_is_added_up_as_in_the_issued_orders():
    assert steps.area_of({"shape": "П-образная", "width_a": 5.95, "width_b": 2.36, "width_c": 2.38, "height": 2.95}) == round((5.95 + 2.36 + 2.38) * 2.95, 3)


def test_curtain_on_a_bath_is_no_shower():
    cache = PricingCache()
    shower = add_type(cache, "Душевая", {"group": "shower", "opening": "swing", "form": "straight"}, step(per_item=250))
    bath = add_type(cache, "На ванну", {"group": "bath", "opening": "swing", "form": "straight"}, step(per_item=230))
    assert cache.product_row({**NICHE, "width_a": 1})["id"] == shower and cache.product_row({**NICHE, "width_a": 1, "on_bath": True})["id"] == bath
    text = cache.catalog_text()
    assert 'На ванну: kind=' in text and "раздвижная, одна дверь" not in text


@pytest.mark.integration
async def test_query_of_the_document_counts_like_the_bot(pg_pool_integration):
    pool, cache, dice = pg_pool_integration, PricingCache(), random.Random(7)
    query = re.search(r"```sql\n(.*?)```", (ROOT / "docs/PRICES.md").read_text(), re.S)[1].replace("::numeric", "::text::numeric")
    ladders = {"none": [step(per_sqm=90)], "width": [step(per_item=250, up_to=1.2), step(per_item=260.5, up_to=1.6)],
               "side": [step(per_item=300, up_to=1), step(per_item=300, per_sqm=70, included=2.5)],
               "area": [step(per_item=150, up_to=1.5), step(per_item=400, per_sqm=130.25, included=3, up_to=7), step(per_sqm=95)]}
    await reset(pool)
    try:
        for measure, ladder in ladders.items():
            form = {"width": "straight", "side": "corner", "area": "niche", "none": "pentagon"}[measure]
            await save_type(pool, f"type_{measure}", measure, {"group": "shower", "opening": "swing", "form": form}, *ladder, measure=measure)
        await cache.reload(pool)
        for _ in range(400):
            kind = cache.types[f"type_{dice.choice(list(ladders))}"]
            corner = kind["measure"] != "width"
            params = {"shape": "Г-образная" if corner else "Прямая", "height": dice.choice([1.5, 2, 2.105]),
                      "width_a": dice.choice([.6, .75, 1, 1.2, 1.201, 1.6, 2.4]), "width_b": dice.choice([.5, 1, 1.001, 1.9]) if corner else None}
            side, area = steps.size_of("side", params), steps.area_of(params)
            row = await pool.fetchrow(query, kind["id"], str(params["width_a"]), str(side), str(area))
            chosen = steps.step_for(kind, params)
            # Half a cent is rounded in two ways.
            assert (row and float(row["base"])) == (chosen and pytest.approx(steps.base_price(chosen, area), abs=0.011)), (kind["id"], params)
    finally:
        await reset(pool)


@pytest.mark.integration
async def test_old_price_list_moves_into_the_types(pg_pool_integration):
    """Migration 042 on a list where the owner has changed, switched off and added rows."""
    async with pg_pool_integration.acquire() as conn:
        change = conn.transaction()
        await change.start()
        try:
            await conn.execute("""
                DELETE FROM price_history; DELETE FROM prices;
                ALTER TABLE price_history DROP COLUMN type_id, DROP COLUMN old_steps, DROP COLUMN new_steps;
                ALTER TABLE price_history ALTER COLUMN price_id SET NOT NULL, ALTER COLUMN new_amount SET NOT NULL;
                ALTER TABLE prices DROP COLUMN material_id, DROP COLUMN type_id;
                DROP TABLE type_prices, partition_types;
                INSERT INTO materials (id, kind, name) VALUES ('glass_4', 'glass', 'Рифлёное') ON CONFLICT DO NOTHING;
                INSERT INTO prices (id, name, category, amount, currency, metadata, is_active) VALUES
                    ('base_fixed_standard', 'Глухая', 'base', 131.5, 'USD', '{}', true),
                    ('base_sliding4_standard', 'Раздвижная, 4 створки', 'base', 0, 'USD', '{"unset": true}', true),
                    ('base_sliding2_textured', 'Старая', 'base', 170, 'USD', '{}', false),
                    ('rate_glass_swing', 'Стеклянная дверь', 'base', 0, 'USD', '{}', true),
                    ('rate_shower_sliding', 'Душевая раздвижная', 'base', 95, 'USD', '{}', false),
                    ('product_own', 'Своя до 3 м²', 'product', 240, 'USD', '{}', true),
                    ('glass_framed_4', 'Рифлёное, в профиле', 'glass', 20, 'USD', '{"material": "glass_4", "scope": "framed"}', true)""")
            await conn.execute((ROOT / "migrations/042_partition_types.sql").read_text())
            moved = {row["id"]: row for row in await postgres.get_types(conn)}
            assert len(moved) == 14 and (moved["base_fixed_standard"]["name"], moved["base_fixed_standard"]["steps"]) == ("Глухая", [step(131.5)])
            assert moved["base_sliding2_standard"]["steps"] == [step(150)] and moved["rate_glass_swing"]["steps"] == []
            assert moved["base_sliding4_standard"]["steps"] == [], "the owner has left this price to the master"
            for key in ("rate_shower_sliding", "rate_bath_sliding"):
                assert (moved[key]["is_active"], moved[key]["steps"]) == (False, [step(95)]), "a bath has cost as much as a shower"
            left = {row["id"]: row for row in await postgres.get_prices(conn)}
            assert left.keys() == {"product_own", "glass_framed_4"} and left["glass_framed_4"]["material_id"] == "glass_4"
        finally:
            await change.rollback()
            await conn.reload_schema_state()  # The columns are back.


@pytest.mark.integration
@pytest.mark.parametrize("query", [
    "INSERT INTO type_prices(type_id,measure,up_to,per_item) VALUES('t','width',1.2,1)",
    "INSERT INTO type_prices(type_id,measure,up_to,per_item) VALUES('t','width',120,1)",
    "INSERT INTO type_prices(type_id,measure,up_to,per_item) VALUES('t','area',2,1)",
    "INSERT INTO type_prices(type_id,measure,per_item) VALUES('t','width',5),('t','width',6)",
    "UPDATE partition_types SET measure='area' WHERE id='t'",
    "INSERT INTO partition_types(id,name,place,opening,form,measure) VALUES('u','U','shower','swing','straight','none')",
    "INSERT INTO partition_types(id,name,place,opening,form,measure) VALUES('u','U','shower','swing','corner','width')",
    "INSERT INTO prices(id,name,category,amount,currency,metadata,material_id) VALUES('x','X','glass',9,'USD','{\"scope\":\"framed\"}','glass_4')",
    "DELETE FROM materials WHERE id='glass_4'"])
async def test_database_refuses_what_would_give_two_prices(pg_pool_integration, query):
    pool = pg_pool_integration
    await reset(pool)
    try:
        await save_type(pool, "t", "T", {"group": "shower", "opening": "swing", "form": "straight"}, step(per_item=250, up_to=1.2), measure="width")
        with pytest.raises(asyncpg.IntegrityConstraintViolationError):
            await pool.execute(query)
    finally:
        await reset(pool)
