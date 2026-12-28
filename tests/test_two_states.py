"""One partition in two pictures: doors closed and doors open. And the picture without a view, which stays as it was."""
import json
from hashlib import sha256
from math import cos, hypot, radians, sin

import pytest

from src.render.photo.layout import build, draws_from_layout, more_doors, on_wall, opens

ROOM = {"place": "room", "system": "framed", "shape": "Прямая", "height": 2.6, "width_a": 2.4, "rows": 2, "cols": 4, "add_handle": True}
OFFICE = {**ROOM, "place": "office", "system": "frameless", "width_a": 3.2}
SHOWER = {**ROOM, "place": "bathroom", "system": "frameless", "height": 2.0, "width_a": 1.6}
CORNER = {**SHOWER, "shape": "Г-образная", "shape_side": "right", "width_a": 1.0, "width_b": 0.9}
THREE = {"shape": "П-образная", "partition_type": "swing", "width_a": 3.0, "width_b": 2.4, "width_c": 2.0}

SLIDING = {
    **{f"{name} {count}": {**base, "partition_type": f"sliding_{count}"}
       for name, base in (("room", ROOM), ("office", OFFICE), ("shower", SHOWER)) for count in range(2, 7)},
    "room, handle on the first leaf": {**ROOM, "partition_type": "sliding_2", "handle_sections": [1]},
    "room, handle on the third leaf": {**ROOM, "partition_type": "sliding_3", "handle_sections": [3]},
    "room, handle on the second of five leaves": {**ROOM, "partition_type": "sliding_5", "handle_sections": [2]},
    "room without handles": {**ROOM, "partition_type": "sliding_4", "add_handle": False},
    "shower, door on the left": {**SHOWER, "partition_type": "sliding_2", "door_at": "left"},
    "corner shower": {**CORNER, "partition_type": "sliding_2"},
    "corner shower, door at the wall": {**CORNER, "partition_type": "sliding_2", "door_at": "wall"},
    "corner shower, door in the side": {**CORNER, "partition_type": "sliding_2", "door_wall": "side"},
    "shower at three walls": {**SHOWER, "shape": "П-образная", "partition_type": "sliding_2", "width_b": 0.9, "width_c": 0.9},
    "bath": {**SHOWER, "partition_type": "sliding_2", "on_bath": True, "height": 1.5},
}
ENTRY = {
    "shower": {**CORNER, "partition_type": "sliding_4", "corner_entry": True},
    "shower on the left": {**CORNER, "partition_type": "sliding_4", "corner_entry": True, "shape_side": "left"},
    "room": {**ROOM, "shape": "Г-образная", "width_b": 2.0, "partition_type": "sliding_2", "corner_entry": True},
}
ON_WALL = {
    f"{base['place']} {count}{' under the ceiling' if gap == 0 else ''}":
        {**base, "partition_type": f"sliding_{count}", "slide_on_wall": True, **({} if gap is None else {"ceiling_gap_mm": gap})}
    for base in (ROOM, OFFICE) for count in range(2, 7) for gap in (None, 0)
}
HINGED = {
    **{f"{base['place']}, {leaves} leaves": {**base, "partition_type": "swing", "door_leaves": leaves}
       for base in (ROOM, OFFICE, SHOWER) for leaves in (1, 2)},
    "door is the whole opening": {**ROOM, "partition_type": "swing", "width_a": 0.9},
    "low door": {**ROOM, "partition_type": "swing", "door_full_height": False},
    "office, left wall": {**OFFICE, **THREE, "door_wall": "left"},
    "corner shower": {**CORNER, "partition_type": "swing"},
    "corner shower, door in the side": {**CORNER, "partition_type": "swing", "door_wall": "side"},
    "shower, hinge on the right": {**SHOWER, "partition_type": "swing", "door_at": "left"},
    "cut corner": {**CORNER, "shape": "Пятиугольная", "partition_type": "swing", "width_b": 1.0},
    "bath screen": {**SHOWER, "partition_type": "swing", "on_bath": True, "height": 1.5, "width_a": 0.8},
    "long bath screen": {**SHOWER, "partition_type": "swing", "on_bath": True, "height": 1.5, "width_a": 1.1},
    "three doors": {**OFFICE, **THREE, "more_doors": ["left", "right"]},
    "three framed doors": {**ROOM, **THREE, "more_doors": ["left", "right"]},
    **{f"{base['place']}, handle on the left": {**base, "partition_type": "swing", "handle_position": "Лево"} for base in (ROOM, OFFICE)},
    "door is the whole opening, handle on the left": {**ROOM, "partition_type": "swing", "width_a": 0.9, "handle_position": "Лево"},
    "three framed doors, handles on the left": {**ROOM, **THREE, "more_doors": ["left", "right"], "handle_position": "Лево"},
}
ALL = [*SLIDING.values(), *ENTRY.values(), *ON_WALL.values(), *HINGED.values()]


def both(order):
    return build({**order, "view": "closed"}), build({**order, "view": "open"})


def glass(plan):
    return [part for part in plan["parts"] if part["m"] == "glass"]


def edge(pane):
    """Both ends of a pane, seen from above."""
    half, turn = pane["s"][0] / 2, radians(pane["yaw"])
    return [(pane["c"][0] + side * half * cos(turn), pane["c"][1] + side * half * sin(turn)) for side in (-1, 1)]


def free(panes, length):
    """The widest place without glass in a front wall from 0 to `length`. A leaf beside or before the opening leaves it free."""
    taken = sorted((max(0.0, min(x for x, _ in edge(p))), min(length, max(x for x, _ in edge(p)))) for p in panes)
    at, widest = 0.0, 0.0
    for start, end in [*taken, (length, length)]:
        widest, at = max(widest, start - at), max(at, end)
    return widest


# Taken before the views existed: the catalogue, old orders and the check of old pictures rely on exactly these parts.
# On 29 December the hinged doors in a profile got a longer handle beside the profile, everything else in them stayed.
OLD = {"room": "056897fc19b744ff", "office": "e3c0ce4b57659acb", "office, framed": "e384e16500993671",
       "bathroom": "1035539242978f43", "bath": "57f8e9e45ef6e8b5"}


def _old_orders():
    looks = {"room": {**ROOM, "matting": "matting_stripes", "cols": 3}, "office": {**OFFICE, "width_b": 2.4, "pane_width": 1.0},
             "office, framed": {**OFFICE, "system": "framed", "width_b": 2.4, "width_c": 1.8, "handle_sections": [2]},
             "bathroom": {**SHOWER, "width_b": 0.9, "matting": "matting_solid"},
             "bath": {**SHOWER, "width_b": 0.8, "on_bath": True, "height": 1.5}}
    more = [{}, {"door_leaves": 2, "shape_side": "left"}, {"door_wall": "left", "door_section": 2}, {"corner_entry": True, "door_at": "wall"},
            {"add_handle": False, "door_width": 0.8, "ceiling_gap_mm": 0, "door_full_height": False}]
    for name, look in looks.items():  # A hinged door has had a handle in every picture since 29 December.
        yield name, [{**look, "shape": shape, "partition_type": kind, **extra, **({"add_handle": True} if kind == "swing" else {})}
                     for extra in more
                     for shape in ("Прямая", "Г-образная", "П-образная", "Пятиугольная")
                     for kind in ("fixed", "swing", "sliding_2", "sliding_3", "sliding_4")]


@pytest.mark.parametrize("name,orders", _old_orders())
def test_picture_without_a_view_is_the_old_one(name, orders):
    assert sha256(json.dumps([build(order) for order in orders]).encode()).hexdigest()[:16] == OLD[name]


@pytest.mark.parametrize("order", ALL)
def test_both_pictures_show_the_same_partition(order):
    closed, opened = both(order)
    assert opens(order)
    # Only leaves and what is mounted on them have moved: the same parts of the same size in the same order.
    assert [(p["k"], p["m"], p.get("s")) for p in closed["parts"]] == [(p["k"], p["m"], p.get("s")) for p in opened["parts"]]
    assert closed["parts"] != opened["parts"]
    assert {**closed, "parts": 0} == {**opened, "parts": 0}  # Room, points and place of the viewer.


@pytest.mark.parametrize("order", SLIDING.values())
def test_closed_sliding_doors_stand_as_always(order):
    assert build({**order, "view": "closed"}) == build(order)


@pytest.mark.parametrize("order", HINGED.values())
def test_closed_leaves_stand_in_the_wall(order):
    plan = build({**order, "view": "closed"})
    walls = list(zip(plan["points"], plan["points"][1:]))
    seen = {number: [] for number in range(len(walls))}
    for pane in glass(plan):
        for number, ((x0, y0), (x1, y1)) in enumerate(walls):
            length = hypot(x1 - x0, y1 - y0)
            along = [((x - x0) * (x1 - x0) + (y - y0) * (y1 - y0)) / length for x, y in edge(pane)]
            away = [abs((x - x0) * (y1 - y0) - (y - y0) * (x1 - x0)) / length for x, y in edge(pane)]
            if max(away) < 0.001 and min(along) > -0.001 and max(along) < length + 0.001:
                seen[number].append((min(along), max(along), pane["c"][2]))
    assert sum(map(len, seen.values())) == len(glass(plan))
    for panes in seen.values():
        panes = sorted(panes)
        for (_, end, z), (start, _, other) in zip(panes, panes[1:]):
            assert z != pytest.approx(other, abs=0.2) or 0 <= start - end < 0.06  # Two profiles are between the panes.


@pytest.mark.parametrize("order", HINGED.values())
def test_open_leaves_stand_far_out_and_do_not_touch(order):
    closed, opened = both(order)
    leaves = [(one, other) for one, other in zip(glass(closed), glass(opened)) if one != other]
    assert len(leaves) == int(order.get("door_leaves") or 1) * (1 + len(more_doors(order)))
    for one, other in leaves:
        assert 70 <= abs(one["yaw"] - other["yaw"]) <= 90
        assert min(hypot(a[0] - b[0], a[1] - b[1]) for a, b in zip(edge(one), edge(other))) < 0.04  # It turns on its hinges.
    if order["shape"] == "Прямая":
        fixed = [pane for pane in glass(opened) if pane["yaw"] == 0 and pane["c"][2] < 1.5]
        door = sum(one["s"][0] for one, _ in leaves)
        assert free(fixed, order["width_a"]) >= door
        assert all(y <= 0.001 for _, other in leaves for _, y in edge(other))  # To the viewer, out of the shower.
        assert all(0 <= x <= order["width_a"] for _, other in leaves for x, _ in edge(other))  # Not into the walls beside.


@pytest.mark.parametrize("base", [ROOM, OFFICE])
@pytest.mark.parametrize("extra", [{}, {"door_width": 0.9, "door_section": 2}, {"width_a": 0.9}, {"add_handle": False}])
def test_handle_is_on_the_side_that_the_client_named(base, extra):
    """29 December, the owner: a hinged door always has a handle, and the client says where."""
    order = {**base, "partition_type": "swing", "add_handle": True, **extra}
    for side, sign in (("Право", 1), ("Лево", -1)):
        closed, opened = both({**order, "handle_position": side})
        moved = [(one, other) for one, other in zip(closed["parts"], opened["parts"]) if one != other]
        (pane,) = [one for one, _ in moved if one["m"] == "glass"]
        rods = [one["a"][0] for one, _ in moved if one["k"] == "rod"]
        assert rods and all(0.25 * pane["s"][0] < sign * (x - pane["c"][0]) for x in rods), "the handle is at the named edge"
        assert opened.get("hinge") == ("right" if side == "Лево" else None), "the viewer stands on the side of the free edge"
        assert build({**order, "handle_position": side, "add_handle": False}) == build({**order, "handle_position": side})
    assert build({**order, "handle_position": "Право"}) == build(order), "orders without the answer look as before"


def test_handle_of_a_door_in_a_profile_stands_in_front_of_the_glass():
    """In front of the profile a black bar is not seen, and the closed door looks as if it had none."""
    for extra in ({}, {"handle_position": "Лево"}, {"door_leaves": 2}, {"width_a": 0.9}):
        plan = build({**ROOM, "partition_type": "swing", "view": "closed", **extra})
        bars = [p for p in plan["parts"] if p["k"] == "rod" and p["a"][2] != p["b"][2]]
        uprights = [(p["c"][0] - p["s"][0] / 2, p["c"][0] + p["s"][0] / 2) for p in plan["parts"]
                    if p["m"] == "metal" and p["k"] == "box" and p["s"][2] > 1]
        assert len(bars) == 2 * int(extra.get("door_leaves", 1))
        assert all(bar["a"][0] + bar["r"] < start or bar["a"][0] - bar["r"] > end for bar in bars for start, end in uprights)
    for height in (1.0, 1.25, 2.5):  # A low door carries it lower, and never over its own top.
        plan = build({**ROOM, "partition_type": "swing", "view": "closed", "height": height})
        assert max(p["b"][2] for p in plan["parts"] if p["k"] == "rod") == pytest.approx(min(1.22, height - 0.12), abs=0.03)


@pytest.mark.parametrize("order", [order for order in SLIDING.values() if order["shape"] == "Прямая"])
def test_open_sliding_doors_leave_the_passage_free(order):
    closed, opened = both(order)
    length = order["width_a"]
    assert free(glass(closed), length) < 0.04
    leaves = len(glass(closed))
    # One leaf of two, three or five stands over its neighbour, of four or six both middle ones do. The strips with the handles stay.
    door = {2: 0.5, 3: 0.32, 4: 0.49, 5: 0.22, 6: 0.345}[leaves] * length
    assert door - 0.24 < free(glass(opened), length) < door + 0.04
    assert all(-0.001 <= x <= length + 0.001 for pane in glass(opened) for x, _ in edge(pane))


@pytest.mark.parametrize("order", SLIDING.values())
def test_handle_and_wheels_move_with_the_sliding_door(order):
    closed, opened = both(order)
    moved = [[b - a for a, b in zip(one.get("c") or one["a"], other.get("c") or other["a"])]
             for one, other in zip(closed["parts"], opened["parts"]) if one != other]
    far = [hypot(x, y) for x, y, _ in moved]
    assert max(far) - min(far) < 0.003 and not any(up for _, _, up in moved)
    assert len({x > 0 for x, _, _ in moved}) == (2 if order["partition_type"] in ("sliding_4", "sliding_6") else 1)
    rods = [one != other for one, other in zip(closed["parts"], opened["parts"]) if one["k"] == "rod"]
    assert any(rods) or not order["add_handle"]


@pytest.mark.parametrize("order", ENTRY.values())
def test_doors_go_away_from_the_corner(order):
    closed, opened = both(order)
    corner = closed["points"][1]
    away = [min(hypot(x - corner[0], y - corner[1]) for pane in glass(plan) for x, y in edge(pane)) for plan in (closed, opened)]
    assert away[0] < 0.08 and away[1] > 0.3


@pytest.mark.parametrize("order", ON_WALL.values())
def test_leaves_run_in_front_of_the_wall(order):
    assert on_wall(order) and draws_from_layout(order)
    closed, opened = both(order)
    length, count = order["width_a"], int(order["partition_type"][-1])
    assert build(order) == closed and closed["reach"]
    for plan in (closed, opened):
        assert len(glass(plan)) == count
        assert all(pane["c"][1] < -0.12 for pane in glass(plan))  # The wall and its skirting board end at 0.104.
    xs = [x for pane in glass(closed) for x, _ in edge(pane)]
    assert -0.08 < min(xs) < -0.02 and length + 0.02 < max(xs) < length + 0.08
    assert free(glass(closed), length) < 0.05
    middles = [pane["c"][0] for pane in glass(opened)]
    assert (sum(x < 0 for x in middles), sum(x > length for x in middles)) == (count // 2, count - count // 2)
    assert free(glass(opened), length) > length - 0.22  # Two strips with the handles are left.
    rail = max((part for part in closed["parts"] if part["m"] == "metal" and part["k"] == "box"), key=lambda part: part["s"][0])
    assert rail["s"][0] / 2 > max(abs(x - length / 2) for pane in glass(opened) for x, _ in edge(pane))
    # Two leaves of one side need a rail each, they pass in front of each other.
    assert len({pane["c"][1] for pane in glass(opened)}) == count - count // 2


@pytest.mark.parametrize("count, named, doors", [(5, [], [2]), (6, [], [2, 3]), (5, [2], [1]), (6, [2, 5], [1]), (6, [4, 5], [3, 4]), (5, [1], [0]), (6, [6], [5])])
def test_five_and_six_framed_leaves(count, named, doors):
    """The leaf with the handle goes over a fixed one. Two that stand side by side open to both sides."""
    order = {**ROOM, "width_a": 4.0, "rows": 1, "cols": count, "partition_type": f"sliding_{count}", "handle_sections": named}
    assert draws_from_layout(order)
    closed, opened = both(order)
    assert [number for number, (one, other) in enumerate(zip(glass(closed), glass(opened))) if one != other] == doors
    for plan in (closed, opened):
        for track in {pane["c"][1] for pane in glass(plan)}:
            ends = sorted((min(x for x, _ in edge(pane)), max(x for x, _ in edge(pane))) for pane in glass(plan) if pane["c"][1] == track)
            assert all(end < start for (_, end), (start, _) in zip(ends, ends[1:])), "two leaves in one place"
    grips = {round(part["a"][0], 1) for part in closed["parts"] if part["k"] == "rod"}
    assert len(grips) == len(named or doors) - (named == [4, 5] or doors == [2, 3]), "handles of two leaves that meet are side by side"


@pytest.mark.parametrize("base", [OFFICE, SHOWER])
@pytest.mark.parametrize("count", [5, 6])
def test_doors_of_plain_glass_are_in_the_middle_and_have_the_knobs(base, count):
    closed, opened = both({**base, "partition_type": f"sliding_{count}"})
    panes, length = glass(closed), base["width_a"]
    moved = [pane for pane, other in zip(panes, glass(opened)) if pane != other]
    assert len(panes) == count and len(moved) == 2 - count % 2
    assert sum(pane["c"][0] for pane in moved) / len(moved) == pytest.approx(length / 2, abs=0.01)
    knobs = {round(part["a"][0], 3) for part in closed["parts"] if part["k"] == "rod" and part["a"][2] < 1.3}  # The others hold the rail.
    assert len(knobs) == len(moved) and all(any(a < x < b for (a, _), (b, _) in map(edge, moved)) for x in knobs)


@pytest.mark.parametrize("kind, cols, inside", [("sliding_2", 2, 0), ("sliding_2", 4, 2), ("sliding_3", 3, 0), ("sliding_4", 4, 0),
                                                ("sliding_5", 5, 0), ("sliding_6", 6, 0)])
@pytest.mark.parametrize("wall", [True, False])
@pytest.mark.parametrize("view", ["closed", "open"])
def test_bars_are_counted_across_the_whole_wall(kind, cols, inside, wall, view):
    """In front of the wall every leaf got all bars of the wall: two leaves looked like four narrow panes."""
    order = {"place": "room", "system": "framed", "shape": "Прямая", "partition_type": kind, "width_a": 3.6, "height": 2.5, "cols": cols,
             "slide_on_wall": wall, "view": view}
    upright = [part for part in build(order)["parts"] if part["m"] == "metal" and part["k"] == "box" and abs(part["s"][0] - 0.018) < 1e-6]
    assert len(upright) == inside


def test_only_a_straight_partition_in_a_room_slides_along_the_wall():
    for other in ({"place": "bathroom"}, {"shape": "Г-образная"}, {"partition_type": "swing"}, {"slide_on_wall": False}):
        order = {**ROOM, "partition_type": "sliding_2", "slide_on_wall": True, **other}
        assert not on_wall(order) and "reach" not in build(order)


@pytest.mark.parametrize("base", [ROOM, OFFICE])
@pytest.mark.parametrize("cols", [2, 4])
def test_every_named_wall_gets_its_door_in_the_middle(base, cols):
    order = {**base, **THREE, "cols": cols, "more_doors": ["left", "right"]}
    assert more_doors(order) == [0, 2]
    for view in (None, "closed", "open"):
        plan = build({**order, **({"view": view} if view else {})})
        assert plan["more"] == [0, 2] and plan["side_door"] is False
    closed, opened = both(order)
    doors, off = {}, 0.36 if cols == 4 and base is ROOM else 0.01  # Three panes as ordered: two before the door, one after it.
    for one, other in zip(glass(closed), glass(opened)):
        if one != other:
            doors[one["yaw"]] = one["c"]
    assert doors[0.0][0] == pytest.approx(1.5, abs=off)
    assert doors[-90.0][1] == pytest.approx(1.2, abs=off)
    assert doors[90.0][1] == pytest.approx(1.0, abs=off)


def test_door_in_one_more_wall_brings_the_viewer_to_that_side():
    order = {**OFFICE, **THREE}
    assert build({**order, "more_doors": ["left"]})["side_door"] == "left"
    assert build({**order, "door_wall": "left", "more_doors": ["right"]})["side_door"] is False
    corner = {**OFFICE, "shape": "Г-образная", "partition_type": "swing", "width_b": 2.4, "more_doors": ["side"]}
    assert more_doors(corner) == [1] and build(corner)["side_door"] == "right"
    named = {**order, "more_doors": ["left"], "door_section": 1}  # The named section is the one of the main door.
    front, = [pane for pane in glass(build({**named, "view": "open"})) if -90 < pane["yaw"] < 0 and pane["c"][1] < 0]
    assert min(x for x, _ in edge(front)) < 0.01


def test_partition_without_a_door_has_one_picture():
    screen = {"plan": {"kind": "screen"}, "partition_type": "swing"}
    for order in ({**ROOM, "partition_type": "fixed"}, {**SHOWER, "partition_type": "fixed"}, screen):
        assert not opens(order)
    fixed = {**OFFICE, "partition_type": "fixed"}
    assert build({**fixed, "view": "open"}) == build(fixed)
