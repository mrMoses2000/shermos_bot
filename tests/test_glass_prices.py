"""Each kind of glass has its own rate that the owner sets."""
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from src.api import routes_pricing
from src.engine.pricing_cache import PricingCache
from src.engine.pricing_engine import calculate_price
from src.llm.live_catalog import price_args
from src.utils.query_parser import normalize_render_params
from tests import price_list

ROOM = {"place": "room", "shape": "Прямая", "partition_type": "sliding_2", "height": 2.0, "width_a": 2.0,
        "frame_color": "1", "glass_type": "1", "matting": "none", "rows": 1, "cols": 2, "add_handle": False}
SHOWER = {**{k: v for k, v in ROOM.items() if k not in ("rows", "cols", "add_handle")}, "place": "bathroom"}


def quote(cache, base=ROOM, **extra):
    return calculate_price(**{**price_args(normalize_render_params({**base, **extra})), "cache": cache})


def set_rate(cache, price_id, amount):
    row = cache._prices[price_id]
    cache._prices[price_id] = {**row, "amount": amount, "metadata": {
        k: v for k, v in (row.get("metadata") or {}).items() if k != "unset"}}


@pytest.mark.parametrize("code, price_id", [("2", "glass_gray"), ("3", "glass_bronze"), ("4", "glass_fluted")])
def test_shower_glass_waits_for_the_owner_rate(code, price_id):
    cache = PricingCache()
    price_list.set_rate(cache, "rate_shower_sliding", 100)
    assert quote(cache, SHOWER)["total_price"] == 400
    assert quote(cache, SHOWER, glass_type=code)["on_request"]
    set_rate(cache, price_id, 10)
    price = quote(cache, SHOWER, glass_type=code)
    assert (price["details"]["glass_price"], price["total_price"]) == (40, 440)
    # Zero that the owner typed means "no surcharge", not "unknown".
    set_rate(cache, price_id, 0)
    assert quote(cache, SHOWER, glass_type=code)["total_price"] == 400


def test_printed_list_keeps_gray_and_bronze_at_the_clear_price():
    cache = PricingCache()
    assert [quote(cache, glass_type=code)["total_price"] for code in "1234"] == [600, 600, 600, 680]


def test_every_matting_look_has_its_own_rate():
    cache = PricingCache()
    for style, price_id, amount in (("fade", "addon_matting_stripes", 12), ("band", "addon_matting_band", 15),
                                    ("lines", "addon_matting_lines", 18)):
        set_rate(cache, price_id, amount)
        price = quote(cache, matting="matting_stripes", matting_style=style)
        assert price["details"]["matting_price"] == 4 * amount


@pytest.mark.parametrize("word, code", [
    ("прозрачное", "1"), ("серое", "2"), ("графит", "2"), ("бронза", "3"), ("рифлёное", "4")])
def test_glass_names_become_codes(word, code):
    assert normalize_render_params({**ROOM, "glass_type": word})["glass_type"] == code


def test_dialogue_catalogue_changes_when_the_owner_sets_a_rate():
    cache = PricingCache()
    before = cache.catalog_text()
    assert "Бронза" in before and "цену мастер называет после замера" in before
    set_rate(cache, "glass_gray", 9)
    assert "доплата 9 USD/м²" in cache.catalog_text()


async def test_first_saved_rate_clears_unset_even_when_it_is_zero(monkeypatch):
    row = {"id": "glass_gray", "name": "Серое (графит)", "category": "glass", "amount": 0, "currency": "USD", "is_active": True,
           "metadata": {"glass_type": "2", "unit": "sqm", "unset": True}, "updated_at": datetime.now(UTC)}
    history = []

    class Conn:
        async def fetchrow(self, *_):
            return dict(row)

    async def update_price(_conn, _id, **fields):
        row.update(fields)
        return dict(row)

    async def record(_conn, price, old, _request):
        history.append((old, float(price["amount"])))

    monkeypatch.setattr(routes_pricing.postgres, "update_price", update_price)
    monkeypatch.setattr(routes_pricing, "_record", record)
    request = SimpleNamespace(state=SimpleNamespace(user={"phone": "1"}))
    await routes_pricing._change_price(Conn(), "glass_gray", {"amount": 0}, request)
    assert "unset" not in row["metadata"] and row["metadata"]["glass_type"] == "2"
    await routes_pricing._change_price(Conn(), "glass_gray", {"amount": 0}, request)
    await routes_pricing._change_price(Conn(), "glass_gray", {"amount": 9}, request)
    assert history == [(None, 0.0), (0, 9.0)]


def test_added_glass_and_profile_have_their_own_prices():
    from src.engine.pricing_cache import material_prices

    cache = PricingCache()
    for material, rates in (({"id": "glass_ab", "kind": "glass", "name": "Синее", "color": [0, 0, 1, 0.3]}, {"framed": 15}),
                            ({"id": "frame_cd", "kind": "frame", "name": "Графит", "color": [0.2, 0.2, 0.2, 1]}, {"percent": 10})):
        cache._materials[material["id"]] = material
        for row in material_prices(material, **rates):
            cache._prices[row["id"]] = row
            cache._published.add(row["id"])
    price_list.set_rate(cache, "rate_shower_sliding", 100)
    price = quote(cache, glass_type="ab", frame_color="cd")
    assert (price["details"]["glass_price"], price["details"]["frame_surcharge"], price["total_price"]) == (60, 66, 726)
    # The owner has not named this price for showers yet.
    assert quote(cache, SHOWER, glass_type="ab")["on_request"]
    text = cache.catalog_text()
    assert "Синее" in text and "доплата 15 USD/м²" in text and "+10% к цене" in text


def test_services_of_the_owner_are_in_the_sum():
    from src.engine.business import quote_text

    cache = PricingCache()
    for code, name, amount, unit, mode in (("a", "Монтаж", 50, "order", "always"), ("b", "Доставка", 10, "piece", "ask"),
                                           ("c", "Защитная плёнка", 3, "sqm", "ask"), ("d", "Старая", 99, "order", "always")):
        cache._prices[f"service_{code}"] = {"id": f"service_{code}", "name": name, "category": "service", "amount": amount,
                                            "currency": "USD", "metadata": {"unit": unit, "mode": mode}}
        if code != "d":
            cache._published.add(f"service_{code}")
    assert quote(cache)["total_price"] == 650
    price = quote(cache, services={"service_b": 2, "service_c": 1, "service_d": 1})
    assert [line["amount"] for line in price["details"]["services"]] == [50, 20, 12]
    assert price["total_price"] == 682
    text = quote_text("Раздвижная", price, "link")
    assert "монтаж 50 $, доставка (2 шт.) 20 $, защитная плёнка 12 $" in text
    assert "Старая" not in cache.catalog_text()


@pytest.mark.parametrize("given, kept", [
    ("service_a", {"service_a": 1}), (["service_a", "service_b"], {"service_a": 1, "service_b": 1}),
    ({"service_a": 2, "service_b": 0, "other": 1}, {"service_a": 2}), ({}, None), (5, None)])
def test_model_may_name_services_in_different_ways(given, kept):
    from src.models import RenderPartitionAction

    assert RenderPartitionAction(shape="Прямая", height=2, width_a=2, services=given).services == kept
