"""Every kind that the owner can put into the price list is found again for its own order, and its price wins over the general one."""
import pytest

from src.engine import kinds
from src.engine.business import changed_wishes, describe, difference, price_lines, product_name, quote_text
from src.engine.pricing_cache import PricingCache
from src.engine.pricing_engine import calculate_price
from src.llm import live_catalog
from src.llm.live_catalog import price_args
from src.utils.query_parser import normalize_render_params

SIZES = {"height": 2, "width_a": 3, "width_b": 1, "width_c": 1, "shape_side": "left", "glass_type": "1", "frame_color": "1", "matting": "none"}
LOOKS = [{"group": group, "opening": opening["id"], **({"form": form["id"]} if form else {})}
         for group, choice in kinds.lists().items() for opening in choice["openings"] if opening["id"] != "other"
         for form in (None, *choice["forms"]) if not form or opening["id"] in form["openings"]]


def own(cache, name, look, amount=200, **meta):
    key = f"product_{len(cache._prices)}"
    cache._prices[key] = {"id": key, "name": name, "category": "product", "amount": amount, "currency": "USD",
                          "metadata": {"unit": "sqm", "look": look, **meta}}
    cache._published.add(key)
    return key


def order(look, **more):
    return normalize_render_params({**SIZES, **kinds.params_of(look), **more})


@pytest.mark.parametrize("look", LOOKS, ids=lambda look: "-".join(look.values()))
def test_every_look_is_found_by_its_own_order(look):
    assert not kinds.check(look)
    params = order(look)
    assert kinds.closeness(look, params) is not None
    cache = PricingCache()
    key = own(cache, "Наша", look)
    cache.require_quotable({**params, "kind": key})
    price = calculate_price(**{**price_args({**params, "kind": key}), "cache": cache})
    assert price["details"]["product"] == {"id": key, "name": "Наша"} and price["total_price"] > 0
    assert round(sum(amount for _, amount in price_lines(price)), 2) == price["total_price"]


def test_exact_kind_wins_and_the_rest_keeps_the_general_rate():
    cache = PricingCache()
    cache._prices["rate_shower_sliding"]["amount"] = 100
    own(cache, "Угловая, вход с угла", {"group": "shower", "opening": "sliding", "form": "corner_entry"}, 180)
    corner = order({"group": "shower", "opening": "sliding", "form": "corner_entry"})
    straight = order({"group": "shower", "opening": "sliding_2"})
    assert cache.product_row(corner)["amount"] == 180 and cache.product_row(straight)["amount"] == 100


def test_hinged_partition_is_counted_as_soon_as_it_has_a_rate():
    cache = PricingCache()
    params = order({"group": "framed", "opening": "swing"}, glass_type="4", frame_color="2", height=2.7)
    assert calculate_price(**{**price_args(params), "cache": cache})["on_request"]
    assert "Распашная дверь" in cache.missing_price(params)
    cache._prices["rate_framed_swing"]["amount"] = 150
    price = calculate_price(**{**price_args(params), "cache": cache})
    # 8.1 m² × (150 + 20 for fluted glass in a profile), 4 % for white, 6 % off above 8 m².
    assert price["total_price"] == pytest.approx(8.1 * 170 * 1.04 * 0.94, abs=0.01)


def test_two_equal_kinds_are_the_choice_of_the_client():
    cache = PricingCache()
    look = {"group": "framed", "opening": "sliding_2"}
    key = own(cache, "Лофт премиум", look, 210)
    with pytest.raises(ValueError, match="«Раздвижная, 2 створки» или «Лофт премиум»|«Лофт премиум» или «Раздвижная, 2 створки»"):
        cache.require_quotable(order(look))
    assert cache.product_row({**order(look), "kind": key})["amount"] == 210
    assert cache.product_row({**order(look), "kind": "base_sliding2_standard"})["amount"] == 150
    assert "kind=base_sliding2_standard" in cache.catalog_text() and "kind=base_sliding3_standard" not in cache.catalog_text()


def test_price_for_the_whole_piece():
    cache = PricingCache()
    key = own(cache, "Дверь под ключ", {"group": "glass", "opening": "swing"}, 480, unit="piece")
    price = calculate_price(**{**price_args({**order({"group": "glass", "opening": "swing"}), "kind": key}), "cache": cache})
    assert price["total_price"] == 480 and "480 USD за изделие" in cache.catalog_text()
    text = quote_text(product_name({"kind_name": "Дверь под ключ"}), price, "http://x")
    assert "Дверь под ключ, 6 м²." in text and "None" not in text


def test_what_is_switched_off_is_neither_offered_nor_counted():
    cache = PricingCache()
    cache._published.discard("base_sliding4_standard")
    with pytest.raises(ValueError, match="сейчас не делаем"):
        cache.require_quotable(order({"group": "framed", "opening": "sliding_4"}))
    offered, gone = cache.catalog_text().split("Сейчас не делаем")
    assert "4 створки" not in offered and "4 створки" in gone


def test_kind_that_only_the_master_counts():
    cache = PricingCache()
    key = own(cache, "Зеркало в раме", {"group": "glass", "opening": "other"}, 90)
    with pytest.raises(ValueError, match="считает сам мастер"):
        cache.require_quotable({**order({"group": "glass", "opening": "fixed"}), "kind": key})
    assert "ask_master" in cache.catalog_text()


def test_matte_glass_is_not_frosted_twice():
    cache = PricingCache()
    cache._materials["glass_9"] = {"id": "glass_9", "kind": "glass", "name": "Сатин", "color": [.9, .9, .9, .9], "roughness": .4,
                                   "metadata": {"look": "matte"}}
    params = {**order({"group": "framed", "opening": "sliding_2"}), "glass_type": "9", "matting": "matting_solid"}
    assert cache.settle(params)["matting"] == "none"
    assert cache.settle({**params, "glass_type": "1"})["matting"] == "matting_solid"
    assert 'Сатин" (матовое целиком' in cache.catalog_text()


@pytest.mark.parametrize("word,code", [("Серое", "2"), ("графит", "2"), ("стекло бронза", "3"), ("glass_4", "4"), ("4", "4"), ("синее", None)])
def test_names_and_words_of_clients_become_codes(word, code):
    assert PricingCache().resolve("glass", word) == code


def test_old_word_does_not_point_to_a_renamed_material():
    cache = PricingCache()
    cache._materials["glass_2"]["name"] = "Синее"
    assert cache.resolve("glass", "графит") is None and "графит" not in cache.catalog_text()
    cache._materials["frame_7"] = {**cache._materials["frame_3"], "id": "frame_7", "name": "Хром глянцевый"}
    assert cache.resolve("frame", "хром") == "7"


def test_kind_named_after_another_form_is_counted_by_its_own_row():
    """The state still says «вход с угла» or «пятиугольная» from the previous choice."""
    cache = PricingCache()
    three = own(cache, "Душевая, 3 створки", {"group": "shower", "opening": "sliding_3"}, 300)
    double = own(cache, "Душевая, две двери", {"group": "shower", "opening": "swing_2"}, 310)
    screen = own(cache, "Шторка, 2 створки", {"group": "shower", "opening": "sliding_2", "form": "on_bath"}, 320)
    entry = order({"group": "shower", "opening": "sliding", "form": "corner_entry"})
    pentagon = order({"group": "shower", "opening": "swing", "form": "pentagon"})
    bath = order({"group": "shower", "opening": "swing", "form": "on_bath"})
    for before, key in ((entry, three), (entry, screen), (pentagon, double), (bath, double)):
        params = normalize_render_params(cache.settle({**before, "kind": key}))
        assert cache.product_row(params)["id"] == key, before


def test_name_says_what_the_word_of_the_owner_leaves_open():
    named = {"kind_name": "Лофт премиум", "place": "room", "system": "framed"}
    two, four = ({**named, "partition_type": kind} for kind in ("sliding_2", "sliding_4"))
    assert product_name(two) == "Лофт премиум (раздвижная, 2 створки)"
    assert "2 створки" in difference(two, {}, four, {}) and "4 створки" in difference(two, {}, four, {})
    assert "двустворчатой" in product_name({**named, "partition_type": "swing", "door_leaves": 2})
    assert product_name({**two, "kind_name": "Раздвижная, 2 створки"}) == "Раздвижная, 2 створки"


def service(cache, key, name, amount, unit="order", mode="ask"):
    cache._prices[key] = {"id": key, "name": name, "category": "service", "amount": amount, "currency": "USD",
                          "metadata": {"unit": unit, "mode": mode}}
    cache._published.add(key)


def test_services_are_told_with_their_sum_and_count_also_without_a_price():
    cache = PricingCache()
    service(cache, "service_a", "Доставка по городу", 20, mode="always")
    service(cache, "service_b", "Демонтаж старой", 15, unit="piece")
    count = lambda params: calculate_price(**{**price_args(params), "cache": cache})  # noqa: E731
    ready = count({**order({"group": "framed", "opening": "sliding_2"}), "services": {"service_b": 3}})
    text = quote_text("Раздвижная", ready, "http://x")
    assert "6 м² по 150 $, доставка по городу 20 $, демонтаж старой (3 шт.) 45 $" in text and ready["total_price"] == 965

    swing = {**order({"group": "framed", "opening": "swing"}), "services": {"service_b": 2}}
    waiting = count(swing)
    assert waiting["total_price"] is None and "демонтаж старой (2 шт.) 30 $" in quote_text("Распашная", waiting, "http://x")
    assert "демонтаж старой (2 шт.)" in describe({"details_json": swing, "price": waiting})
    more = count({**swing, "services": {"service_b": 3}})
    assert "(2 шт.)» → «Демонтаж старой (3 шт.)" in difference(swing, waiting, swing, more)
    assert difference(swing, waiting, {**swing, "complex_pattern": True}, waiting) == "добавили сложный рисунок"


def test_lines_add_up_to_the_total_to_the_cent():
    cache = PricingCache()
    cache._prices["glass_framed_2"]["amount"] = 26
    for size in range(100, 160):
        price = calculate_price("Прямая", 2.35, size / 100, glass_type="2", frame_color="2", cache=cache)
        assert round(sum(amount for _, amount in price_lines(price)), 2) == price["total_price"]


def test_wishes_after_the_drawing_name_kind_services_and_pattern():
    cache = PricingCache()
    key = own(cache, "Лофт премиум", {"group": "framed", "opening": "sliding"}, 300)
    service(cache, "service_b", "Демонтаж старой", 15, unit="piece")
    details = order({"group": "framed", "opening": "sliding_3"})
    sold = {"details_json": details, "price": calculate_price(**{**price_args(details), "cache": cache})}
    wishes = changed_wishes(sold, {**details, "kind": key, "services": {"service_b": 2}, "complex_pattern": True}, {}, cache.prices)
    assert wishes == "«Лофт премиум», сложный рисунок перемычек, услуга «Демонтаж старой (2 шт.)»"
    assert changed_wishes(sold, {**details, "kind": "base_sliding3_standard"}, {}, cache.prices) == "", "the same row by its code"


def test_issued_order_depends_on_its_own_row_only(monkeypatch):
    cache = PricingCache()
    monkeypatch.setattr(live_catalog, "pricing_cache", cache)
    details = order({"group": "framed", "opening": "sliding_3"})
    price = calculate_price(**{**price_args(details), "cache": cache})
    old = {**price, "details": {key: value for key, value in price["details"].items() if key != "product"}}
    orders = [{"status": "new", "details_json": details, "price": one} for one in (price, old)]
    own(cache, "Такая же", {"group": "framed", "opening": "sliding_3"}, 210)
    own(cache, "Ближе", {"group": "framed", "opening": "sliding_3", "form": "straight"}, 250)
    assert all(live_catalog.current_quote(one) for one in orders)
    cache._prices["base_sliding3_standard"]["amount"] = 165
    assert not any(live_catalog.current_quote(one) for one in orders)
    cache._prices["base_sliding3_standard"]["amount"] = 160
    cache._published.discard("base_sliding3_standard")
    assert not any(live_catalog.current_quote(one) for one in orders), "the owner does not sell it any more"


def test_kind_taken_off_sale_is_never_replaced_silently():
    cache = PricingCache()
    look = {"group": "framed", "opening": "sliding_3"}
    key = own(cache, "Лофт премиум", look, 300)
    cache._published.discard(key)
    params = {**order(look), "kind": key}
    assert cache.unavailable_fields(params) == ["kind"]
    with pytest.raises(ValueError, match="«Лофт премиум» мы сейчас не делаем"):
        cache.require_quotable(params)


@pytest.mark.parametrize("said", ["Лофт премиум", "лофт ПРЕМИУМ", "{key}", "{key} («Лофт премиум»)", "«Лофт премиум»"])
def test_kind_is_understood_by_its_name(said):
    cache = PricingCache()
    key = own(cache, "Лофт премиум", {"group": "framed", "opening": "sliding"}, 300)
    assert cache.named_row(said.format(key=key), {}) == key
    assert cache.resolve("glass", "2 (Серое)") == "2" and cache.named_row("раздвижная какая-нибудь", {}) is None


def test_new_opening_says_nothing_about_the_place_of_the_old_door():
    hinged = {**order({"group": "framed", "opening": "swing"}), "door_section": 3, "cols": 3, "rows": 1}
    sliding = {**order({"group": "framed", "opening": "sliding_3"}), "cols": 3, "rows": 1}
    assert difference(hinged, {}, sliding, {}) == "перегородка с распашной дверью → раздвижная, 3 створки"
    assert "место двери не указано" in difference(hinged, {}, {**hinged, "door_section": None}, {})
