"""Bathroom, office and room products: questions, geometry, price and names."""
from math import atan2, cos, degrees, radians, sin
from types import SimpleNamespace

import pytest

from src.engine.business import changed_wishes, describe, difference, door_place, price_label, product_name
from src.engine.photo_jobs import job_payload
from src.engine.pricing_cache import PricingCache
from src.engine.pricing_engine import calculate_price
from src.engine.render_requirements import missing_render_params
from src.llm.live_catalog import price_args
from src.models import RenderPartitionAction
from src.render.photo.layout import build, door_walls, draws_from_layout, glass_width, matte_zones
from src.utils.query_parser import normalize_render_params
from tests.price_list import set_rate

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
    assert missing_render_params({**BASE, "place": "office", "shape": "Прямая", "partition_type": "swing"}) == ["ceiling_gap_mm", "swing_handle"]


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


@pytest.mark.parametrize("order,unpriced", [
    ({"shape": "Прямая", "partition_type": "sliding_2"}, "shower_sliding"),
    ({"shape": "Прямая", "partition_type": "fixed"}, "shower_fixed"),
    ({"place": "office", "shape": "Прямая", "partition_type": "swing"}, "glass_swing"),
    ({"place": "room", "shape": "Прямая", "partition_type": "swing", "rows": 1, "cols": 1}, "framed_swing"),
    ({"place": "room", "shape": "Прямая", "partition_type": "sliding_2", "rows": 1, "cols": 2}, None),
])
def test_price_is_never_invented(order, unpriced):
    cache = PricingCache()
    order = details(**order)
    assert cache.product_row(order)["id"] == (f"rate_{unpriced}" if unpriced else "base_sliding2_standard")
    cache.require_quotable(order)
    price = calculate_price(**{**price_args(order), "cache": cache})
    assert bool(price.get("on_request")) == bool(unpriced)
    if unpriced:
        assert price["total_price"] is None
        assert price_label(price) == "мастер назовёт после замера"
        assert "None" not in cache.catalog_text()
    else:
        assert price["total_price"] == 2.4 * 150


def test_owner_rate_turns_the_calculation_on():
    cache = PricingCache()
    set_rate(cache, "rate_shower_sliding", 100)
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


OFFICE = {"shape": "П-образная", "partition_type": "swing", "height": 2.7, "width_a": 5, "width_b": 3, "width_c": 3}


def _door(order):
    """(wall, place of the hinge along the wall, number of panes in this wall) of the only open leaf."""
    plan = build(order)
    panes = [p for p in plan["parts"] if p["m"] == "glass" and p["c"][2] - p["s"][2] / 2 < 0.1]
    walls = {-90.0: "left", 0.0: "front", 90.0: "right"}
    (leaf,) = [p for p in panes if p["yaw"] not in walls]
    wall = next(walls[yaw] for yaw in walls if 0 < yaw - leaf["yaw"] < 80)
    reach = [leaf["c"][i] - leaf["s"][0] / 2 * f(radians(leaf["yaw"])) for i, f in ((0, cos), (1, sin))]
    along = {"left": order["width_b"] - reach[1], "front": reach[0], "right": reach[1]}[wall]
    return wall, round(along, 1), 1 + sum(walls.get(p["yaw"]) == wall for p in panes)


@pytest.mark.parametrize("named,expected", [
    ({}, ("front", 3.1, 5)),
    # 24 December: «каждая створка метровая, вторая створка слева распашная», the front wall as on the photo.
    ({"door_wall": "front", "door_section": 2, "pane_width": 1, "door_width": 1}, ("front", 1.0, 5)),
    ({"door_wall": "left", "door_section": 2, "pane_width": 1, "door_width": 1}, ("left", 1.0, 3)),
    ({"door_wall": "слева", "door_section": "2", "pane_width": "100"}, ("left", 1.0, 3)),
    ({"door_wall": "right", "door_section": 3, "pane_width": 1}, ("right", 2.0, 3)),
    ({"door_wall": "front", "door_section": 1, "pane_width": 1}, ("front", 0.0, 5)),
    ({"handle_wall": "левая"}, ("left", 2.1, 3)),
    ({"door_section": 9}, ("front", 4.1, 9)),
])
@pytest.mark.parametrize("system", ["frameless", "framed"])
def test_door_stands_where_the_client_said(system, named, expected):
    bars = {"cols_left": 3, "cols_front": 5, "cols_right": 3} if system == "framed" and "pane_width" in named else {}
    order = details("office", system=system, **{**OFFICE, **bars}, **named)
    wall, along, count = _door(order)
    if system == "framed":  # A framed wall is one leaf with bars on each side of the door.
        if bars:
            assert (wall, along) == (expected[0], pytest.approx(expected[1], abs=0.11))
        return
    assert (wall, along, count) == expected


def test_master_hears_what_really_changed_about_the_doors():
    straight = {"width_a": 3, "height": 2.6}
    along = details("room", **straight, partition_type="sliding_2", slide_on_wall=True)
    inside, hinged = (details("room", **straight, partition_type=kind) for kind in ("sliding_2", "swing"))
    assert "створки едут внутри проёма" in difference(along, {}, inside, {})
    assert "проём" not in difference(along, {}, hinged, {}), "hinged doors do not slide anywhere"
    assert "вдоль стены" in difference(hinged, {}, along, {})
    # The client has written about it, but the order is not calculated anew yet.
    assert changed_wishes({"details_json": inside}, {"slide_on_wall": True}, {}) == "створки едут вдоль стены перед проёмом"
    assert changed_wishes({"details_json": along}, {"slide_on_wall": True}, {}) == ""
    office = details("office", **OFFICE)
    assert "ещё двер" in changed_wishes({"details_json": office}, {"more_doors": ["left", "right"]}, {})
    assert changed_wishes({"details_json": office}, {"partition_type": "fixed", "door_wall": "left"}, {}).count("дверь") == 0


def test_place_of_the_door_survives_and_is_named():
    order = details("office", **OFFICE, door_wall="left", door_section="2", pane_width=1, door_width=1, rows=2, cols=3)
    assert (order["door_wall"], order["door_section"], order["pane_width"]) == ("left", 2, 1)
    assert RenderPartitionAction(**order).pane_width == 1
    assert job_payload({"details_json": order, "price": {}})["details"]["door_section"] == 2
    assert door_place(order) == "на левой стене, 2-я створка слева, если смотреть снаружи, ширина 1 м"
    assert "дверь на левой стене" in describe({"details_json": order, "price": {}})
    before = details("office", **OFFICE)
    assert "дверь на левой стене" in difference(before, {}, order, {})
    assert changed_wishes({"details_json": before}, {"door_wall": "left"}, {}) == "дверь на левой стене"
    # A wall without a door and a shower keep no number of a pane.
    assert not {"door_wall", "door_section"} & details("office", **{**OFFICE, "partition_type": "fixed"}, door_wall="left", door_section=2).keys()
    shower = details(**SHOWERS["corner"], door_wall="side", door_section=2)
    assert shower["door_wall"] == "side" and "door_section" not in shower


def test_viewer_stands_at_the_wall_with_the_door():
    assert build(details("office", **OFFICE, door_wall="left"))["side_door"] == "left"
    assert build(details("office", **OFFICE, door_wall="right"))["side_door"] == "right"
    assert not build(details("office", **OFFICE))["side_door"]


def test_drawn_picture_waits_for_the_site(monkeypatch):
    """24 December: a picture was ready while the site was being updated, and it was lost."""
    import runpy
    from pathlib import Path
    from urllib.error import HTTPError

    for name in ("SITE", "PHOTO_WORKER_TOKEN", "BLENDER"):
        monkeypatch.setenv(name, "https://site.test")
    worker = runpy.run_path(str(Path(__file__).parents[1] / "deploy/photo/worker.py"))
    answers = []

    def call(*args):
        answers.append(args)
        if len(answers) < 3:
            raise HTTPError("https://site.test", code, "", {}, None)
        return b"ok"

    monkeypatch.setitem(worker["deliver"].__globals__, "call", call)
    code = 502
    assert worker["deliver"]("PUT", "a/1", b"png", pause=0) == b"ok" and len(answers) == 3
    answers.clear()
    code = 409  # The order has changed meanwhile, the old picture is not needed.
    with pytest.raises(HTTPError):
        worker["deliver"]("PUT", "a/1", b"png", pause=0)
    assert len(answers) == 1


def _leaves(plan):
    """Hinged leaves as (left edge, right edge, top), closed."""
    straight = {0.0, 90.0, -90.0, 180.0}
    return [p for p in plan["parts"] if p["m"] == "glass" and p["yaw"] not in straight]


LOFT = {"shape": "Прямая", "partition_type": "swing", "height": 2.5, "width_a": 1.5, "rows": 2, "cols": 4, "add_handle": True}


def test_door_of_two_leaves_opens_from_the_middle():
    """24 December: a client asked four times for two hinged leaves up to the ceiling."""
    left, right = _leaves(build(details("room", **LOFT, door_leaves=2)))
    assert left["yaw"] == -right["yaw"] < 0  # Hinges on the outer edges, both leaves open towards the viewer.
    assert left["s"] == right["s"] and left["c"][1] == right["c"][1] < 0
    assert left["c"][0] + right["c"][0] == pytest.approx(1.5)
    assert left["c"][2] + left["s"][2] / 2 > 2.4
    # One vertical and one horizontal bar on each leaf.
    turned = [p for p in build(details("room", **LOFT, door_leaves=2))["parts"] if p.get("yaw") == left["yaw"] and p["m"] == "metal"]
    assert sum(p["s"][0] == 0.018 for p in turned) == 1 and sum(p["s"][2] == 0.018 for p in turned) == 1


@pytest.mark.parametrize("place,system,more,top", [
    ("room", "framed", {"door_full_height": False}, 2.1), ("room", "framed", {}, 2.7), ("room", "framed", {"door_full_height": True}, 2.7),
    ("office", "frameless", {"door_full_height": "нет"}, 2.25), ("office", "frameless", {}, 2.7),
])
@pytest.mark.parametrize("count", [1, 2])
def test_door_is_as_high_as_the_partition_unless_asked(place, system, more, top, count):
    order = details(place, system=system, shape="Прямая", partition_type="swing", width_a=4, height=2.7,
                    rows=1, cols=4, door_leaves=count, **more)
    plan = build(order)
    leaves = _leaves(plan)
    assert len(leaves) == count
    assert all(top - 0.08 < p["c"][2] + p["s"][2] / 2 <= top for p in leaves)
    above = [p for p in plan["parts"] if p["m"] == "glass" and p["c"][2] - p["s"][2] / 2 > 2.0]
    assert bool(above) is (top < 2.7)


def test_client_is_asked_how_far_the_ceiling_is():
    """24 December, the owner: hinged doors go up to the ceiling, and the gap has to be asked and written down."""
    from src.engine.business import ceiling_gap, describe
    from src.engine.fsm import get_missing_params

    door = details("room", **LOFT, glass_type="1", frame_color="1", matting="none", swing_handle="Право")
    assert get_missing_params(door) == ["ceiling_gap_mm"]
    assert get_missing_params({**door, "ceiling_gap_mm": 0}) == []  # «До потолка» is an answer.
    assert get_missing_params({**door, "door_full_height": False}) == []
    assert get_missing_params({**door, "_rendered_order_id": "a"}) == []  # An order drawn earlier is not stopped.
    assert get_missing_params({**door, "_rendered_order_id": "a", "_another": True}) == ["ceiling_gap_mm"]
    for other in (SHOWERS["swing"], {**LOFT, "place": "room", "partition_type": "sliding_2"}):
        assert "ceiling_gap_mm" not in get_missing_params(normalize_render_params(dict(other)))
    for said, size in ((0, 0), ("до потолка", 0), (300, 300), ("30 см", 300), ("0,3 м", 300), (0.3, 300), ("300.0", 300), (12.5, 12)):
        assert details("room", **LOFT, ceiling_gap_mm=said)["ceiling_gap_mm"] == size
    for unclear in (None, "", True, "немного", -5, 9000):
        assert "ceiling_gap_mm" not in details("room", **LOFT, ceiling_gap_mm=unclear)
    assert "ceiling_gap_mm" not in details(**SHOWERS["swing"], ceiling_gap_mm=300)
    low, high = ({**door, "ceiling_gap_mm": gap} for gap in (300, 0))
    assert build(low)["gap"] == 0.3 and build(high)["gap"] == 0 and build(door)["gap"] is None
    assert build(low)["parts"] == build(door)["parts"]  # The gap is outside: the partition and its price stay the same.
    assert ceiling_gap(low) == "до потолка остаётся 30 см" and ceiling_gap(high) == "до потолка" and not ceiling_gap(door)
    assert "высота" not in describe({"details_json": low, "price": {}}) and "1,5 на 2,5 м, до потолка остаётся 30 см" in describe(
        {"details_json": low, "price": {}})
    assert RenderPartitionAction(**low).ceiling_gap_mm == 300


def test_double_door_takes_the_named_panes_or_the_middle():
    order = details("office", **OFFICE, door_leaves=2, door_section=2, pane_width=1, door_wall="front")
    left, right = _leaves(build(order))
    assert (left["c"][0] + right["c"][0]) / 2 == pytest.approx(2.0) and left["s"][0] == pytest.approx(0.99)
    assert door_place(order) == "на передней стене, 2-я и 3-я створки слева, если смотреть снаружи"
    # «Посередине» comes from the model as the second pane.
    for system, width, named in (("frameless", 4, {}), ("frameless", 2.6, {"door_section": 2}), ("framed", 2.6, {"cols": 4, "door_section": 2})):
        left, right = _leaves(build(details("office", system=system, shape="Прямая", partition_type="swing", width_a=width,
                                            door_leaves=2, **named)))
        assert left["c"][0] + right["c"][0] == pytest.approx(width)
    side = _leaves(build(details("office", **OFFICE, door_leaves=2, door_wall="left")))
    assert len(side) == 2


def test_shower_may_have_two_hinged_leaves():
    for width, panes in ((1.4, 0), (2.4, 2)):
        plan = build(details(**{**SHOWERS["swing"], "width_a": width}, door_leaves=2))
        assert len(_leaves(plan)) == 2
        assert sum(p["m"] == "glass" for p in plan["parts"]) == 2 + panes
    assert "door_full_height" not in details(**SHOWERS["swing"], door_full_height=True)
    # A cut corner and a sliding partition have no second hinged leaf.
    for kind in ("pentagon", "niche"):
        assert "door_leaves" not in details(**SHOWERS[kind], door_leaves=2)


def test_double_door_is_named_priced_and_kept():
    for name in ("распашная 2 створки", "swing_2"):
        assert (details("room", **{**LOFT, "partition_type": name})["partition_type"], details("room", **{**LOFT, "partition_type": name})["door_leaves"]) == ("swing", 2)
    assert details("room", **{**LOFT, "partition_type": "раздвижная 2 створки"})["partition_type"] == "sliding_2"
    one = details("room", **LOFT, door_leaves=1, door_full_height=True)
    two = details("room", **LOFT, door_leaves="2", door_full_height="true", door_width=0.75, ceiling_gap_mm="30 см")
    assert not {"door_leaves", "door_full_height"} & one.keys() and one == details("room", **LOFT)
    assert two["door_width"] == 1.5 and normalize_render_params(two) == two
    assert RenderPartitionAction(**two).door_leaves == 2
    assert product_name(two) == "Перегородка с двустворчатой распашной дверью" and two["ceiling_gap_mm"] == 300
    assert "двустворчатой" in difference(one, {}, two, {}) and "до потолка остаётся 30 см" in difference(one, {}, two, {})
    wishes = changed_wishes({"details_json": one}, {"door_leaves": 2, "ceiling_gap_mm": 0}, {})
    assert "двустворчатой" in wishes and wishes.endswith("до потолка")
    assert price_args(two)["door_leaves"] == 2 and price_args(one)["door_leaves"] == 1


def _in_wall(plan, part, index):
    """Middle of a part in the frame of a glass wall: along it from the left, and outwards from it."""
    (x0, y0), (x1, y1) = plan["points"][index:index + 2]
    length = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
    ux, uy = (x1 - x0) / length, (y1 - y0) / length
    dx, dy = part["c"][0] - x0, part["c"][1] - y0
    return dx * ux + dy * uy, dx * uy - dy * ux


SLIDING = {**{name: SHOWERS[name] for name in ("niche", "niche3", "corner", "entry", "walls3")},
           "niche4": {"shape": "Прямая", "partition_type": "sliding_4", "width_a": 2.0},
           "side": {**SHOWERS["corner"], "shape_side": "right", "door_wall": "side"},
           "walls3 side": {**SHOWERS["walls3"], "door_wall": "right"},
           "on bath": {"shape": "Прямая", "partition_type": "sliding_4", "on_bath": True, "height": 1.5, "width_a": 1.7},
           "corner bath": {**SHOWERS["corner"], "on_bath": True, "height": 1.5, "width_a": 1.7}}


@pytest.mark.parametrize("name", SLIDING)
def test_shower_doors_slide_behind_the_fixed_glass(name):
    """As in every real shower: the pane outside, then the rail, then the door. Nothing sticks out or runs into a pane."""
    plan = build(details(**SLIDING[name]))
    yaws = [round(degrees(atan2(y1 - y0, x1 - x0)), 3) for (x0, y0), (x1, y1) in zip(plan["points"], plan["points"][1:])]
    boxes, doors = [], 0
    for part in (p for p in plan["parts"] if p["m"] == "glass"):
        index = yaws.index(part["yaw"])
        out = _in_wall(plan, part, index)[1]
        assert out == pytest.approx(0, abs=0.001) or out == pytest.approx(-0.046, abs=0.001)
        doors += out < -0.01
        half = [part["s"][0] / 2, part["s"][1] / 2][::1 if index == plan["points"].index([0.0, 0.0]) else -1]
        boxes.append([(part["c"][i] - half[i], part["c"][i] + half[i]) for i in (0, 1)] + [out])
    assert doors == {"niche4": 2, "on bath": 2, "entry": 2}.get(name, 1)
    for k, a in enumerate(boxes):
        for b in boxes[k + 1:]:
            if a[2] < -0.01 or b[2] < -0.01:  # Two fixed panes touch at the corner, a door touches nothing.
                assert any(a[i][1] <= b[i][0] + 0.001 or b[i][1] <= a[i][0] + 0.001 for i in (0, 1)), (a, b)
    # Rails end inside the cabin too, at the corner as well.
    xs, ys = zip(*plan["points"])
    for part in plan["parts"]:
        if part["k"] == "box" and part["m"] == "metal":
            assert min(xs) - 0.02 <= part["c"][0] <= max(xs) + 0.02 and min(ys) - 0.02 <= part["c"][1]


def _fixed_beside_door(order):
    """Which end of the wall with the door has the fixed pane, and which end carries the hinge or the closing edge."""
    plan = build(order)
    main, _, last = door_walls(order)
    glass = [p for p in plan["parts"] if p["m"] == "glass"]
    length = {0: order["width_b"] if last and order.get("shape_side") == "left" else order["width_a"]}.get(
        main, order.get("width_b")) if order["shape"] != "П-образная" else (order["width_b"], order["width_a"], order["width_c"])[main]
    yaw = {(0, 1): -90.0 if order.get("shape_side") == "left" else 0.0, (1, 1): 0.0 if order.get("shape_side") == "left" else 90.0,
           (0, 2): -90.0, (1, 2): 0.0, (2, 2): 90.0, (0, 0): 0.0}[(main, last)]
    (pane,) = [p for p in glass if p["yaw"] == yaw and abs(_in_wall(plan, p, main)[1]) < 0.001]
    middle = _in_wall(plan, pane, main)[0]
    return "left" if middle < length / 2 else "right"


@pytest.mark.parametrize("kind", ["swing", "sliding_2"])
@pytest.mark.parametrize("wish,pane", [
    # The pane stands at the room wall and the door opens from the glass corner, on either side. So are all real jobs.
    ({"shape_side": "right"}, "left"), ({"shape_side": "right", "door_wall": "side"}, "right"),
    ({"shape_side": "left"}, "right"), ({"shape_side": "left", "door_wall": "side"}, "left"),
    # The client may want the other way round.
    ({"shape_side": "right", "door_at": "wall"}, "right"), ({"shape_side": "right", "door_wall": "side", "door_at": "wall"}, "left"),
    ({"shape_side": "left", "door_wall": "side", "door_at": "wall"}, "right"),
    ({"shape_side": "right", "door_wall": "side", "door_at": "corner"}, "right"),
    ({"shape": "П-образная", "door_wall": "left"}, "left"), ({"shape": "П-образная", "door_wall": "right"}, "right"),
    ({"shape": "П-образная"}, "left"), ({"shape": "П-образная", "door_at": "left"}, "right"),
    ({"shape": "Прямая"}, "left"), ({"shape": "Прямая", "door_at": "слева"}, "right"), ({"shape": "Прямая", "door_at": "right"}, "left"),
])
def test_narrow_pane_stands_where_it_was_asked(kind, wish, pane):
    order = details(**{"shape": "Г-образная", "width_a": 1.2, "width_b": 1.0, "width_c": 1.0, "partition_type": kind, **wish})
    assert _fixed_beside_door(order) == pane


def test_hinges_of_a_shower_sit_on_the_narrow_pane_and_the_grip_is_at_the_other_end():
    for wish in ({}, {"door_wall": "side"}, {"door_wall": "side", "door_at": "wall"}):
        order = details(shape="Г-образная", shape_side="right", width_b=1.0, width_a=1.0, partition_type="swing", **wish)
        plan, (main, _, _) = build(order), door_walls(order)
        plates = [_in_wall(plan, p, main)[0] for p in plan["parts"] if p["k"] == "box" and p["m"] == "metal"
                  and p["s"][1:] == [0.030, 0.09] and p["yaw"] in (0.0, 90.0)]
        pane_first = _fixed_beside_door(order) == "left"
        assert len(plates) == 2 and all((u < 0.5) == pane_first for u in plates), wish
        towel = max((p for p in plan["parts"] if p["k"] == "rod" and abs(p["a"][2] - p["b"][2]) < 0.001),
                    key=lambda p: abs(p["a"][0] - p["b"][0]) + abs(p["a"][1] - p["b"][1]))
        ends = [_in_wall(plan, {"c": towel[key]}, main) for key in ("a", "b")]
        assert all(out > 0.04 for _, out in ends)  # Outside the cabin.
        bolt = ends[0][0]
        assert (bolt > 0.75) if pane_first else (bolt < 0.25)


@pytest.mark.parametrize("kind,wall", [("swing", "side"), ("swing", "front"), ("sliding_2", "side"), ("sliding_2", "front")])
def test_left_and_right_cabins_are_mirror_images(kind, wall):
    def shape(side):
        plan = build(details(shape="Г-образная", shape_side=side, width_a=1.1, width_b=0.9, partition_type=kind, door_wall=wall))
        turn = (lambda x: 1.1 - x) if side == "left" else (lambda x: x)
        return sorted((p["m"], round(turn(p["c"][0]), 3) + 0.0, round(p["c"][1], 3) + 0.0, round(p["c"][2], 3))
                      for p in plan["parts"] if p["k"] == "box")
    for a, b in zip(shape("left"), shape("right"), strict=True):
        assert a[0] == b[0] and a[1:] == pytest.approx(b[1:], abs=0.003)


def test_place_of_a_shower_door_is_kept_as_its_end_of_the_wall():
    side = {"shape": "Г-образная", "shape_side": "right", "width_b": 1.0, "partition_type": "swing", "door_wall": "side"}
    assert details(**side, door_at="left")["door_at"] == "corner" and details(**side, door_at="right")["door_at"] == "wall"
    # Words that do not say whether the door or the pane goes there are not guessed.
    for wish in ({"door_at": "к стене"}, {"door_at": ""}, {"door_at": None}, {"door_at": "wall", "door_leaves": 2},
                 {"door_at": "wall", "partition_type": "fixed"}, {"door_at": "wall", "partition_type": "sliding_4", "corner_entry": True},
                 {"door_at": "wall", "shape": "Пятиугольная"}, {"door_at": "wall", "shape": "Прямая"},
                 {"door_at": "left", "shape": "Прямая", "on_bath": True}):  # 1.2 m: a leaf with a free end.
        assert "door_at" not in details(**{**side, **wish}), wish
    assert "door_at" not in details("office", **{**OFFICE, "door_at": "wall"})
    RenderPartitionAction(**details(**side, door_at="corner"))
    assert job_payload({"details_json": details(**side, door_at="wall"), "price": None})["details"]["door_at"] == "wall"


def test_place_of_a_shower_door_is_told_in_words():
    side = {"shape": "Г-образная", "shape_side": "right", "width_b": 1.0, "partition_type": "swing", "door_wall": "side"}
    before, after = details(**side), details(**side, door_at="corner")
    assert door_place(before) == "на боковой стене"
    assert door_place(after) == "на боковой стене, у стеклянного угла, неподвижное стекло у стены комнаты"
    price = {"details": {}}
    assert "дверь на боковой стене, у стеклянного угла" in difference(before, price, after, price)
    order = {"details_json": before, "price": {}}
    assert "у стены комнаты" in changed_wishes(order, {"door_at": "wall"}, {}) and not changed_wishes(order, {}, {})
    niche = details(shape="Прямая", partition_type="sliding_2", door_at="left")
    assert door_place(niche) == "слева, неподвижное стекло справа"


def test_wide_bath_has_a_pane_and_a_door_that_may_change_places():
    bath = {"shape": "Прямая", "on_bath": True, "partition_type": "swing", "width_a": 1.7, "height": 1.5}
    assert details(**bath, door_at="left")["door_at"] == "left"
    assert (_fixed_beside_door(details(**bath)), _fixed_beside_door(details(**bath, door_at="left"))) == ("left", "right")


def test_a_named_pane_is_drawn_on_a_short_wall_and_never_promised_in_vain():
    short = {"shape": "Г-образная", "shape_side": "right", "width_b": 0.8, "partition_type": "swing", "door_wall": "side"}
    panes = lambda order: sum(p["m"] == "glass" for p in build(order)["parts"])  # noqa: E731
    assert panes(details(**short)) == 2, "a wall of 0.8 m is one door"
    asked = details(**short, door_at="corner")
    assert panes(asked) == 3 and _fixed_beside_door(asked) == "right"
    assert "неподвижное стекло у стены комнаты" in door_place(asked)
    # The door is as wide as the wall: nothing is left for a pane, and the words say so.
    full = details(**short, door_at="corner", door_width=0.8)
    assert panes(full) == 2
    assert door_place(full) == "на боковой стене, открывается от стеклянного угла, ширина 0,8 м"


def test_master_hears_of_another_door_only_when_the_client_changed_it():
    """The dialogue keeps the words of the model, the order keeps them in its own form."""
    side = {"shape": "Г-образная", "shape_side": "right", "width_b": 1.0, "partition_type": "swing", "door_wall": "side"}
    for said in ({**side, "door_at": "left"}, {**side, "door_at": "у угла"}, {**side, "door_at": "corner", "door_leaves": 2},
                 {**side, "door_at": "corner", "partition_type": "sliding_3"},
                 {**side, "shape": "П-образная", "width_c": 1.0, "door_wall": "front", "door_at": "wall"}):
        assert not changed_wishes({"details_json": details(**said), "price": {}}, {**BASE, **said}, {}), said


def test_left_is_forgotten_with_its_wall_and_the_end_at_the_corner_is_not():
    from src.llm.actions_applier import _forget_end_of_another_wall

    three = {"place": "bathroom", "partition_type": "swing", "shape": "П-образная", "door_wall": "front", "door_at": "left"}
    side = {"place": "bathroom", "partition_type": "swing", "shape": "Г-образная", "shape_side": "right", "door_wall": "side"}
    for state, told, stays in (
            (three, {"door_wall": "left", "door_at": "left"}, False), (three, {"door_wall": "right"}, False),
            (three, {"door_at": "right", "door_wall": "right"}, True), (three, {"glass_type": "2"}, True),
            ({**three, "shape": "Прямая"}, {"shape": "Г-образная", "shape_side": "left"}, False),
            ({**side, "door_at": "wall"}, {"door_wall": "front"}, True), ({**side, "door_at": "wall"}, {"door_wall": "right"}, True),
            ({"door_at": "wall", "door_wall": "side"}, side, True), ({"door_at": None}, side, True), ({}, side, True)):
        saved, patch, action = dict(state), dict(told), dict(told)
        _forget_end_of_another_wall(saved, patch, action)
        assert ("door_at" in saved) == (stays and "door_at" in state), (state, told)
        assert action == (told if stays else {key: value for key, value in told.items() if key != "door_at"})
    # The same for the master when only the wishes were written down.
    order = {"details_json": details(**{**three, "width_b": 1.0, "width_c": 1.0}), "price": {}}
    assert changed_wishes(order, {"door_wall": "left"}, {}) == "дверь на левой стене"
