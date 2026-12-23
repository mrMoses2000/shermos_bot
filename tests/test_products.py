"""Bathroom, office and room products: questions, geometry, price and names."""
from types import SimpleNamespace

import pytest

from src.engine.business import price_label, product_name
from src.engine.photo_jobs import job_payload
from src.engine.pricing_cache import PricingCache
from src.engine.pricing_engine import calculate_price
from src.engine.render_requirements import missing_render_params
from src.llm.live_catalog import price_args
from src.models import RenderPartitionAction
from src.render.photo.layout import build, draws_from_layout, glass_width, matte_zones
from src.utils.query_parser import normalize_render_params

BASE = {"height": 2.0, "width_a": 1.2, "glass_type": "1", "frame_color": "1", "matting": "none"}
SHOWERS = {
    "niche": {"shape": "Прямая", "partition_type": "sliding_2"},
    "niche3": {"shape": "Прямая", "partition_type": "sliding_3", "width_a": 1.8},
    "swing": {"shape": "Прямая", "partition_type": "swing"},
    "corner": {"shape": "Г-образная", "shape_side": "left", "width_b": 0.9, "partition_type": "sliding_2"},
    "entry": {"shape": "Г-образная", "shape_side": "right", "width_b": 0.9, "partition_type": "sliding_4",
              "corner_entry": True},
    "pentagon": {"shape": "Пятиугольная", "shape_side": "right", "width_b": 1.0, "partition_type": "swing"},
    "bath": {"shape": "Прямая", "partition_type": "fixed", "on_bath": True, "height": 1.5, "width_a": 0.8},
    "walls3": {"shape": "П-образная", "width_b": 0.9, "width_c": 0.9, "partition_type": "sliding_2"},
}


def details(place="bathroom", **extra):
    return normalize_render_params({**BASE, "place": place, **extra})


def test_place_is_asked_first_and_showers_have_short_list():
    assert missing_render_params({"shape": "Прямая"})[0] == "place"
    for extra in SHOWERS.values():
        assert missing_render_params({**BASE, "place": "bathroom", **extra}) == []
    room = missing_render_params({**BASE, "place": "room", "shape": "Прямая", "partition_type": "sliding_2"})
    assert room == ["add_handle", "rows", "cols"]
    assert missing_render_params({**BASE, "place": "office", "shape": "Прямая", "partition_type": "swing"}) == []


@pytest.mark.parametrize("name", SHOWERS)
def test_glass_stays_inside_the_ordered_size(name):
    order = details(**SHOWERS[name])
    RenderPartitionAction(**order)
    assert draws_from_layout(order)
    plan = build(order)
    glass = [p for p in plan["parts"] if p["m"] == "glass"]
    assert glass and all(size > 0 for p in plan["parts"] if p["k"] == "box" for size in p["s"])
    top = max(p["c"][2] + p["s"][2] / 2 for p in glass)
    bottom = min(p["c"][2] - p["s"][2] / 2 for p in glass)
    assert top - bottom <= order["height"] + 0.001
    assert top - bottom >= order["height"] * 0.93
    if order["shape"] == "Прямая":
        left = min(p["c"][0] - p["s"][0] / 2 for p in glass)
        right = max(p["c"][0] + p["s"][0] / 2 for p in glass)
        assert right - left <= order["width_a"] + 0.02


@pytest.mark.parametrize("kind,panes", [("sliding_2", 2), ("sliding_3", 3), ("sliding_4", 4)])
def test_number_of_shower_panes_follows_the_order(kind, panes):
    plan = build(details(shape="Прямая", width_a=2.0, partition_type=kind))
    assert sum(p["m"] == "glass" for p in plan["parts"]) == panes


def test_framed_room_sliding_corner_shows_leaves_not_one_pane():
    plan = build(details("room", shape="Г-образная", shape_side="right", width_a=3, width_b=2, height=2.6,
                         partition_type="sliding_2", rows_front=3, cols_front=2, rows_side=3, cols_side=2))
    assert sum(p["m"] == "glass" for p in plan["parts"]) == 3


def test_showers_drop_bars_and_old_orders_keep_the_old_drawing():
    order = details(shape="Прямая", partition_type="sliding_2", rows=3, cols=4, handle_sections=[1])
    assert not {"rows", "cols", "handle_sections"} & order.keys()
    old = {"shape": "Прямая", "partition_type": "sliding_2", "rows": 2, "cols": 2}
    assert not draws_from_layout(old)
    assert product_name(old) == "Раздвижная, 2 створки"


def test_matte_styles():
    assert matte_zones("matting_solid", None, 0, 2) == [(0, 2)]
    assert len(matte_zones("matting_stripes", "band", 0, 2)) == 1
    assert len(matte_zones("matting_stripes", "lines", 0, 2)) == 4
    fade = matte_zones("matting_stripes", None, 0, 2)
    assert len(fade) == 9
    assert all(0 < low < high < 2 for low, high in fade)
    assert matte_zones("none", None, 0, 2) == []


@pytest.mark.parametrize("order,family", [
    ({"shape": "Прямая", "partition_type": "sliding_2"}, "shower_sliding"),
    ({"shape": "Прямая", "partition_type": "fixed"}, "shower_fixed"),
    ({"place": "office", "shape": "Прямая", "partition_type": "swing"}, "glass_swing"),
    ({"place": "room", "shape": "Прямая", "partition_type": "swing", "rows": 1, "cols": 1}, "framed_swing"),
    ({"place": "room", "shape": "Прямая", "partition_type": "sliding_2", "rows": 1, "cols": 2}, None),
])
def test_price_is_never_invented(order, family):
    cache = PricingCache()
    order = details(**order)
    assert cache.family(order) == family
    cache.require_quotable(order)
    price = calculate_price(**{**price_args(order), "cache": cache})
    assert bool(price.get("on_request")) == bool(family)
    if family:
        assert price["total_price"] is None
        assert price_label(price) == "мастер назовёт после замера"
        assert "None" not in cache.catalog_text()
    else:
        assert price["total_price"] == 2.4 * 150


def test_owner_rate_turns_the_calculation_on():
    cache = PricingCache()
    cache._prices["rate_shower_sliding"]["amount"] = 100
    order = {**details(shape="Прямая", partition_type="sliding_2"), "matting": "matting_solid"}
    assert calculate_price(**{**price_args(order), "cache": cache})["total_price"] == round(2.4 * 107, 2)
    # Fluted glass costs more. The master names the price until the owner sets the surcharge for it.
    assert calculate_price(**{**price_args({**order, "glass_type": "4"}), "cache": cache})["on_request"]


def test_pentagon_width_uses_the_real_glass_length():
    order = details(shape="Пятиугольная", shape_side="right", width_a=1.0, width_b=1.0, partition_type="swing",
                    door_width=0.6)
    side = 1.0 - 0.6 / 2 ** 0.5
    assert glass_width(order) == pytest.approx(2 * side + 0.6, abs=0.01)


def test_names():
    assert product_name(details(**SHOWERS["entry"])) == "Душевая раздвижная, вход с угла"
    assert product_name(details(**SHOWERS["bath"])) == "Стекло на ванну"
    assert product_name(details("office", shape="Прямая", partition_type="swing")) == "Цельное стекло с распашной дверью"


def test_render_job_has_no_personal_data():
    order = {"details_json": {**details(shape="Прямая", partition_type="sliding_2"), "measurement_phone": "996555000000",
                              "object_type": "Кухня на Токтогула 12", "client_name": "Имя"}, "price": None,
             "chat_id": 996555000000}
    payload = job_payload(order)
    assert payload["details"]["object_type"] == "Кухня"
    text = str(payload)
    assert "996555" not in text and "Токтогула" not in text and "Имя" not in text


async def test_photo_api_is_closed_without_a_long_token(monkeypatch):
    from fastapi import HTTPException

    from src.api import routes_photo

    for token, header in (("", "Bearer "), ("short", "Bearer short"), ("a" * 40, "Bearer " + "b" * 40), ("a" * 40, "")):
        monkeypatch.setattr(routes_photo, "settings", SimpleNamespace(photo_worker_token=token))
        with pytest.raises(HTTPException) as error:
            await routes_photo._worker_only(header)
        assert error.value.status_code == 404
    await routes_photo._worker_only("Bearer " + "a" * 40)


@pytest.mark.parametrize("asked,expected", [(None, 0.9), (0.8, 0.8), (110, 1.1), ("0,7", 0.7), (0, 0.9), (9, 0.9)])
@pytest.mark.parametrize("place,system", [("office", "frameless"), ("room", "frameless"), ("room", "framed")])
def test_door_has_the_ordered_width(place, system, asked, expected):
    order = details(place, shape="Прямая", partition_type="swing", system=system, width_a=4, height=2.8,
                    door_width=asked, rows=1, cols=4)
    widest = max(p["s"][0] for p in build(order)["parts"] if p["m"] == "glass" and p["c"][1] < -0.05)
    assert widest == pytest.approx(expected, abs=0.11)


def test_frameless_door_has_no_threshold():
    order = details("office", shape="Прямая", partition_type="swing", width_a=4, height=2.8, door_width=1.0)
    floor = [p for p in build(order)["parts"] if p["k"] == "box" and p["m"] == "metal"
             and p["c"][2] < 0.02 and p["s"][0] > 0.3]
    assert sum(p["s"][0] for p in floor) == pytest.approx(3.0)
    fixed = build(details("office", shape="Прямая", partition_type="fixed", width_a=4, height=2.8))
    assert max(p["s"][0] for p in fixed["parts"] if p["c"][2] < 0.02) == pytest.approx(4.0)


def test_sliding_office_glass_has_a_door():
    order = details("office", shape="Прямая", partition_type="sliding_2", system="frameless", width_a=3, height=2.6)
    glass = [p for p in build(order)["parts"] if p["m"] == "glass"]
    assert len({round(p["c"][1], 3) for p in glass}) == 2


def test_shower_grip_is_inside_and_towel_bar_is_outside():
    """People take the door by the vertical grip from inside; the towel hangs on the bar outside."""
    parts = build(details(**SHOWERS["swing"]))["parts"]
    leaf = min((p["c"] for p in parts if p["m"] == "glass"), key=lambda c: c[1])  # The open door leans to the viewer.
    rods = [(p["a"], p["b"]) for p in parts if p["k"] == "rod" and p["m"] == "metal"]
    (grip,) = [a for a, b in rods if 0.2 < b[2] - a[2] < 0.3]
    ((start, end),) = [(a, b) for a, b in rods if abs(a[2] - b[2]) < 0.001 and abs(a[0] - b[0]) > 0.3]
    along = (start[0] - end[0], start[1] - end[1])
    length = (along[0] ** 2 + along[1] ** 2) ** 0.5
    # Distance from the leaf. The viewer stands outside at negative y, so inside is positive.
    into = (-along[1] / length, along[0] / length)
    distance = lambda point: (point[0] - leaf[0]) * into[0] + (point[1] - leaf[1]) * into[1]  # noqa: E731
    assert into[1] > 0
    assert distance(grip) == pytest.approx(0.05, abs=0.01)
    assert distance(start) == pytest.approx(-0.05, abs=0.01)
