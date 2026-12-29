"""Partitions from a design project: size chains, drawing of the parts, prices and the document."""
from decimal import Decimal
from io import BytesIO

import pytest
from pydantic import ValidationError

from src.engine.pricing_cache import PricingCache
from src.projects import store
from src.projects.estimate import price_item, price_project
from src.projects.pdf import build as build_pdf
from src.projects.spec import Item, Leaf, Tier, Wall, problems
from src.projects.talk import difference
from src.render.photo.layout import _tracks, build
from tests.price_list import step


def item(*leaves, height=2800, tiers=None, sides=(), **extra) -> Item:
    walls = [{"side": "front", "tiers": tiers or [{"height": height, "leaves": list(leaves)}]}]
    walls += [{"side": side, "tiers": [{"height": height, "leaves": [{"width": width}]}]} for side, width in sides]
    return Item(**{"kind": "loft", "name": "Пробная", "walls": walls, **extra})


BARS = {"cols": [50, 90, 20, 480, 20, 90, 50], "rows": [50, 90, 20, 1810, 20, 650, 20, 90, 50]}
SIX = [{"width": 800, "opens": way, **BARS} for way in ("fixed", "slide_left", "slide_left", "slide_right", "slide_right", "fixed")]


def extent(parts, axis, *materials):
    sizes = [(p["c"][axis] - p["s"][axis] / 2, p["c"][axis] + p["s"][axis] / 2)
             for p in parts if p["k"] == "box" and p["m"].split(":")[0] in materials]
    return min(a for a, _ in sizes), max(b for _, b in sizes)


def test_a_misread_figure_is_noticed_before_anything_is_drawn():
    assert problems(item(*SIX)) == []
    wrong = [dict(leaf) for leaf in SIX]
    wrong[2] = {**wrong[2], "cols": [50, 90, 20, 470, 20, 90, 50]}
    assert problems(item(*wrong)) == ["створка 3: цепочка по ширине 50+90+20+470+20+90+50 = 790, а размер 800"]
    assert "нет стекла 9-1" in problems(item({"width": 800, **BARS, "panes": {"9-1": "3"}}))[0]


def test_transom_and_second_wall_have_to_agree_with_the_leaves():
    tiers = [{"height": 400, "leaves": [{"width": 1000}]}, {"height": 2100, "leaves": [{"width": 600}, {"width": 500, "opens": "swing_left"}]}]
    assert problems(item(tiers=tiers)) == ["фрамуга шириной 1000, а створки под ней 1100"]
    corner = Item(kind="shower", name="Угол", walls=[
        Wall(tiers=[Tier(height=2700, leaves=[Leaf(width=1400)])]), Wall(side="right", tiers=[Tier(height=2600, leaves=[Leaf(width=1100)])])])
    assert problems(corner) == ["правая сторона: высота 2600, а у передней 2700"]
    with pytest.raises(ValidationError):
        Item(kind="shower", name="Без передней", walls=[Wall(side="left", tiers=[Tier(height=2600, leaves=[Leaf(width=1100)])])])


def test_opening_is_the_price_group():
    assert item(*SIX).opening == "sliding_6"
    assert item({"width": 600, "opens": "slide_left"}).opening == "sliding_2"
    assert item({"width": 600, "opens": "swing_right"}, {"width": 600}).opening == "swing"
    assert item({"width": 600}).opening == "fixed"


@pytest.mark.parametrize("ways, expected", [
    (("fixed", "slide_left", "slide_left", "slide_right", "slide_right", "fixed"), [0, 1, 2, 2, 1, 0]),
    (("fixed", "slide_left", "slide_right", "fixed"), [0, 1, 1, 0]),
    (("slide_right", "fixed"), [1, 0]),
])
def test_leaves_that_pass_each_other_have_their_own_track(ways, expected):
    assert _tracks([{"opens": way} for way in ways]) == expected


def test_parts_repeat_the_sizes_of_the_sheet():
    plan = build({"plan": item(*SIX).plan(), "place": "room"})
    metal, glass = extent(plan["parts"], 0, "metal"), extent(plan["parts"], 0, "glass")
    assert metal == pytest.approx((0, 4.8)) and extent(plan["parts"], 2, "metal") == pytest.approx((0, 2.8))
    assert metal[0] <= glass[0] and glass[1] <= metal[1]
    # Eight upright profiles 20 or 50 mm wide per leaf would be wrong: the sheet has four.
    uprights = [p for p in plan["parts"] if p["m"] == "metal" and p["k"] == "box" and p["s"][2] == pytest.approx(2.8)]
    assert len(uprights) == 24 and {round(p["s"][0], 3) for p in uprights} == {0.02, 0.05}


def test_podium_ceiling_and_hinges_reach_the_picture():
    door = item({"width": 800, "opens": "swing_right", "handle": "plate"}, height=2600, base=120, above=250)
    plan = build({"plan": door.plan(), "place": "bathroom"})
    assert (plan["base"], plan["top"], plan["gap"], plan["hinge"]) == (0.12, pytest.approx(2.72), 0.25, "right")
    assert build({"plan": item({"width": 800}).plan()})["gap"] is None


def test_price_is_the_owners_rate_with_visible_surcharges():
    pc = PricingCache()
    line = price_item(item(*SIX, pattern=True), pc)
    assert line["area"] == Decimal("13.440") and line["rate"] == 163
    assert line["discount"] == Decimal("131.44") and line["total"] == Decimal("2059.28")
    swing = price_item(item({"width": 700, "opens": "swing_left"}, height=2400, kind="door", glass="matte", frame="4", count=3), pc)
    assert [int(rate) for _, rate in swing["rates"]] == [150, 7]
    assert swing["one"] == Decimal("274.31") and swing["total"] == Decimal("822.93")
    both = price_project([item(*SIX, pattern=True), item({"width": 700, "opens": "swing_left"}, height=2400)], pc)
    assert both["total"] == sum(line["total"] for line in both["lines"]) and both["pieces"] == 2


def test_corner_counts_both_walls():
    line = price_item(item({"width": 600}, {"width": 800, "opens": "slide_left"}, height=2700, sides=[("right", 1000)], frame="4", kind="shower"), PricingCache())
    assert line["area"] == Decimal("6.480") and line["total"] == Decimal("1010.88")


def test_steps_of_the_owner_count_in_an_estimate_too():
    cache = PricingCache()
    cache._types["base_sliding2_standard"].update(measure="area", steps=[step(per_item=400, up_to=3), step(per_item=400, per_sqm=130, included=3)])
    small, big = (price_item(item({"width": w, "opens": "slide_left"}, {"width": w}, height=2500), cache) for w in (500, 1000))
    assert (small["total"], big["total"]) == (400, 660)


def test_ten_equal_items_cost_ten_times_the_price_of_the_list():
    cache = PricingCache()
    cache._types["base_sliding2_standard"]["steps"] = [step(per_item=1000)]
    line = price_item(item({"width": 1000, "opens": "slide_left"}, {"width": 1000}, height=2700, count=10), cache)
    assert (line["one"], line["total"], line["rate"]) == (1000, 10000, Decimal("185.19"))


def test_price_of_a_straight_one_is_none_for_a_corner():
    cache = PricingCache()
    cache._types["base_sliding2_standard"].update(look={"group": "framed", "opening": "sliding_2", "form": "straight"}, measure="width",
                                                  steps=[step(per_item=900, up_to=2.5)])
    leaves = ({"width": 1200, "opens": "slide_left"}, {"width": 1200})
    assert price_item(item(*leaves, height=2500), cache)["total"] == 900
    with pytest.raises(ValueError, match="нет ставки"):
        price_item(item(*leaves, height=2500, sides=[("left", 1800)]), cache)


def test_own_surcharge_of_the_type_counts_in_an_estimate():
    cache = PricingCache()
    general = next(row for row in cache._prices.values() if row.get("material_id") == "glass_4" and row["metadata"]["scope"] == "framed")
    cache._own[general["id"], "base_sliding2_standard"] = {**general, "id": "own", "amount": 35, "type_id": "base_sliding2_standard"}
    leaves = ({"width": 1000, "opens": "slide_left"}, {"width": 1000})
    assert price_item(item(*leaves, height=2500, glass="4"), cache)["total"] == 5 * (150 + 35)
    assert price_item(item({"width": 2000}, height=2500, glass="4"), cache)["total"] == 5 * (130 + 20)


def test_project_rates_stay_out_of_the_client_chat():
    text = PricingCache().catalog_text()
    assert "роект" not in text and "5–6" not in text


def test_document_has_a_page_for_every_partition(monkeypatch):
    items = [item(*SIX, pattern=True, ask=["Проверить размер на месте"]),
             item({"width": 700, "opens": "swing_left"}, height=2400, count=2, guess="Ставка предположительная")]
    target = BytesIO()
    pages = build_pdf(target, "Перегородки", "Проба", "24.12.2026", items, price_project(items, PricingCache()), {}, ["Замер обязателен"], kgs=87.45)
    body = target.getvalue()
    assert pages == 4 and body.startswith(b"%PDF") and body.count(b"/Type /Page\n") == 4


def test_ordinary_orders_do_not_go_through_the_plan():
    order = {"shape": "Прямая", "place": "room", "partition_type": "sliding_2", "height": 2.5, "width_a": 2.0, "cols": 2, "rows": 1,
             "glass_type": "1", "frame_color": "1", "matting": "none"}
    drawn = build(order)
    assert drawn.get("kind") != "plan" and build({**order, "plan": None}) == drawn


def test_pictures_of_a_project_have_our_interior_and_not_the_one_of_the_house():
    """Projects read before 25 December 2026 still hold the walls, stone and casings of the house."""
    leaf = {"width": 800, "opens": "swing_left", "panes": {"1-1": "3"}}
    plain = item(leaf, kind="door", frame="4", room="hall")
    house = Item.model_validate({**plain.model_dump(), "look": "dark", "stone": "green", "casing": "stone"})
    assert store.picture_job(house) == store.picture_job(plain)
    assert not {"look", "stone", "casing"} & set(store.picture_job(house)["details"]["plan"])
    drawn = build(store.picture_job(house)["details"])
    assert drawn["metal"] == "4" and {part["m"].partition(":")[0] for part in drawn["parts"]} == {"metal", "glass"}
    assert item(leaf, room="terrace").room == ""


@pytest.mark.parametrize("ways", [("slide_right", "fixed"), ("fixed", "slide_left")])
def test_sliding_door_of_a_shower_runs_inside(ways):
    leaves = [{"width": 600, "opens": way} for way in ways]
    for kind, inside in (("shower", True), ("loft", False)):
        plan = build(store.picture_job(item(*leaves, kind=kind))["details"])
        depths = sorted({round(part["c"][1], 3) for part in plan["parts"] if part["m"].startswith("glass")}, key=abs)
        assert depths[0] == 0 and (depths[1] > 0.03) is inside and (depths[1] < -0.03) is not inside


def test_words_of_a_sheet_do_not_reach_the_drawing_computer():
    assert item({"width": 800}, room="Санузел Анны").plan()["room"] == "" and item({"width": 800}, room="hall").plan()["room"] == "hall"


def test_a_very_long_page_is_drawn_smaller_and_the_child_knows_no_passwords(tmp_path, monkeypatch):
    from PIL import Image
    from reportlab.pdfgen import canvas

    from src.projects import sheets
    monkeypatch.setenv("POSTGRES_PASSWORD", "x")
    page = canvas.Canvas(str(tmp_path / "long.pdf"), pagesize=(1000, 14000))
    page.drawString(100, 400, "2400")
    page.save()
    run, seen = sheets.subprocess.run, []
    monkeypatch.setattr(sheets.subprocess, "run", lambda *args, **more: seen.append(more["env"]) or run(*args, **more))
    sheets.pictures(tmp_path / "long.pdf", tmp_path / "out", [1], 2400, True)
    with Image.open(tmp_path / "out" / "001-1.jpg") as part:
        assert part.width * part.height < 14_000_000
    assert "POSTGRES_PASSWORD" not in seen[0]


def test_special_glass_costs_only_its_own_part():
    """One of two equal panes is fluted: half of the surcharge, and the document says so."""
    pc = PricingCache()
    half = {"width": 1000, "cols": [40, 440, 40, 440, 40], "rows": [40, 1920, 40]}
    plain = price_item(item(half, height=2000), pc)
    mixed = price_item(item({**half, "panes": {"1-2": "4"}}, height=2000), pc)
    whole = price_item(item(half, height=2000, glass="4"), pc)
    assert (plain["rate"], mixed["rate"], whole["rate"]) == (130, 140, 150)
    assert mixed["rates"][1] == ("Стекло «Рифлёное», 50 % стекла", Decimal("10.00")) and whole["rates"][1][0] == "Стекло «Рифлёное»"
    frosted = price_item(item({**half, "panes": {"1-1": "matte"}}, height=2000), pc)
    assert frosted["rate"] == Decimal("133.50")
    assert price_item(item({**half, "panes": {"1-1": "panel"}}, height=2000), pc)["rate"] == 130


def test_no_rate_is_invented_for_more_leaves_than_the_owner_named():
    many = item(*[{"width": 700, "opens": "slide_left"}] * 8)
    assert many.opening == "sliding_8"
    with pytest.raises(ValueError):
        price_item(many, PricingCache())
    side = Item(kind="shower", name="Угол", walls=[
        Wall(tiers=[Tier(height=2000, leaves=[Leaf(width=900)])]),
        Wall(side="right", tiers=[Tier(height=2000, leaves=[Leaf(width=500, opens="slide_left"), Leaf(width=500), Leaf(width=500)])])])
    assert side.opening == "sliding_3"


def test_chain_has_to_begin_and_end_with_a_profile():
    for chain in ([800], [40, 760]):
        assert "должна идти профиль, стекло, профиль" in problems(item({"width": 800, "cols": chain}))[0]


def test_handle_of_a_sliding_leaf_stands_on_that_leaf():
    plan = build({"plan": item({"width": 900, "opens": "slide_left", "handle": "pull"}, {"width": 900, "opens": "slide_left", "handle": "pull"},
                               {"width": 900, "opens": "slide_left", "handle": "pull"}).plan()})
    depth = {round((p["a"][1] + p["b"][1]) / 2, 3) for p in plan["parts"] if p["k"] == "rod" and abs(p["a"][2] - p["b"][2]) > 0.2}
    leaves = {round(p["c"][1], 3) for p in plan["parts"] if p["k"] == "box" and p["m"] == "metal"}
    assert len(leaves) == 3 and all(round(at + side, 3) in depth for at in leaves for side in (-0.045, 0.045))


def test_frosted_door_with_an_insert_stays_frosted_in_the_picture():
    leaf = {"width": 900, "opens": "swing_left", "cols": [40, 820, 40], "rows": [40, 1000, 40, 300, 40, 940, 40], "panes": {"2-1": "panel"}}
    parts = build({"plan": item(leaf, height=2400, kind="door", glass="matte").plan()})["parts"]
    assert sum(p["m"] == "matte" for p in parts) == 2 and sum(p["m"] == "panel" for p in parts) == 1
    solid = build({"plan": item({"width": 900}, height=2400, kind="door", glass="panel").plan()})["parts"]
    assert [p["m"] for p in solid].count("panel") == 1 and not any(p["m"].startswith("glass") for p in solid)


def test_every_question_is_on_a_page(tmp_path):
    one = item({"width": 800}, ask=[f"Вопрос {number}: " + "сверить ширину проёма на этом листе и на плане этажа " * 4 for number in range(1, 9)])
    build_pdf(str(tmp_path / "a.pdf"), "Дом", "Проект", "1 мая 2027", [one], price_project([one], PricingCache()), {}, [], None, None)
    from src.projects import sheets
    rows = [row for page in sheets.texts(tmp_path / "a.pdf") for row in page]
    assert all(any(f"Вопрос {number}" in text and 0 < y < 985 for _, y, text in rows) for number in range(1, 9))


def test_corrections_name_the_podium():
    from src.projects.talk import difference
    before = item({"width": 800}, base=100)
    assert difference(before, item({"width": 800}, base=150)) == ["под стеклом 100 мм → 150 мм"]


def test_changes_name_only_what_changed():
    def door(*leaves, **more):
        return item(*leaves, **more)

    plain = {"width": 600}
    assert not any("ручка" in line or "сторона" in line for line in difference(
        door({"width": 600, "opens": "swing_left"}), door({"width": 600, "opens": "swing_left"}, plain)))
    assert any("сторона" in line for line in difference(door({"width": 600, "opens": "swing_left"}), door({"width": 600, "opens": "swing_right"})))
    left = door({"width": 600, "cols": [20, 270, 20, 270, 20], "rows": [20, 2360, 20], "panes": {"1-1": "3"}})
    right = door({"width": 600, "cols": [20, 270, 20, 270, 20], "rows": [20, 2360, 20], "panes": {"1-2": "3"}})
    assert difference(left, right) == ["поменялось стекло в ячейках"]


def test_right_hinged_leaf_keeps_its_cells_from_left_to_right():
    """The insert is on the left in the drawing, so it has to be on the left in the picture."""
    from src.render.photo.layout import build_plan
    leaf = {"width": 1000, "cols": [50, 600, 20, 280, 50], "rows": [50, 2300, 50], "panes": {"1-1": "panel"}}
    for way in ("swing_left", "swing_right", "fixed"):
        parts = build_plan(item({**leaf, "opens": way}).plan())["parts"]
        panel, glass = (next(part for part in parts if part["m"] == kind) for kind in ("panel", "glass"))
        assert panel["c"][0] < glass["c"][0] and panel["s"][0] > glass["s"][0], way


def test_wardrobe_shows_its_first_pair_open_and_has_a_side_between_the_pairs():
    leaves = [{"width": width, "opens": way} for width, way in ((530, "swing_left"), (520, "swing_right"), (510, "swing_left"), (540, "swing_right"))]
    plan = build({"plan": item(*leaves, kind="front", height=2500, base=100, glass="4", frame="4").plan()})
    assert (plan["room"], plan["sections"], plan["glass"]) == ("closet", [0.0, 1.05, 2.1], "4")
    assert {part["yaw"] for part in plan["parts"] if part["k"] == "box"} == {-98, 62, 0}
    closed = build({"plan": item(*leaves, kind="front", height=2500, base=100, glass="4", frame="4", view="closed").plan()})
    assert all(part.get("yaw", 0) == 0 for part in closed["parts"])
    odd = build({"plan": item(*leaves[:3], kind="front").plan()})
    assert odd["sections"] == [0.0, 1.05, 1.56]
    assert "sections" not in build({"plan": item(*leaves).plan()})


def test_remarks_are_words_for_people_not_names_of_fields():
    asked = item({"width": 800}, ask=[
        "Взяты ручка none и профиль 20.", "Петли не отмечены, взято swing_right. Уточнить.", "Принято 20 мм, cols/rows пустые.", "Ручка knob, above null, марка Base-1"])
    assert asked.ask == ["Взяты без ручки и профиль 20.", "Петли не отмечены, взято «петли справа». Уточнить.", "Принято 20 мм, деление на ячейки не указано.",
                         "Ручка кнопка, до потолка неизвестно, марка Base-1"]


@pytest.mark.parametrize(("lines", "pages"), ((2, 1), (9, 1), (30, 2)))
def test_a_few_more_remarks_do_not_begin_a_new_page(lines, pages):
    one = item({"width": 800}, ask=[f"Вопрос {n}: уточнить размер на замере" for n in range(lines)])
    assert build_pdf(BytesIO(), "Дом", "", "", [one], price_project([one], PricingCache()), {}, []) == 2 + pages  # The cover and the estimate.


@pytest.mark.parametrize("count", (12, 17, 19, 20, 21, 22, 23, 30))
def test_total_of_the_estimate_never_stands_alone(monkeypatch, count):
    from src.projects import pdf
    items = [item({"width": 800}, frame="4", where="1 этаж") for _ in range(count)]
    seen, page, text = [], pdf.Document.page, pdf.Document.text
    monkeypatch.setattr(pdf.Document, "page", lambda self: (seen.append([]), page(self))[1])
    monkeypatch.setattr(pdf.Document, "text", lambda self, words, *a, **k: (seen[-1].append(words) if seen else None, text(self, words, *a, **k))[1])
    build_pdf(BytesIO(), "Дом", "", "", items, price_project(items, PricingCache()), {}, [])
    last = next(words for words in seen if "Итого" in words)
    assert last.count("Пробная") >= 3


def test_long_remarks_end_at_a_word():
    from src.projects.spec import clip
    assert clip("коротко", 300) == "коротко"
    cut = clip("нарисована как ванна без стекла и без дуги открывания двери", 50)
    assert cut == "нарисована как ванна без стекла и без дуги…" and len(cut) <= 50


def _panes(*ways, **extra):
    """Where the glass of 1000 mm wide leaves begins, in metres, and how far each pane stands out."""
    plan = build({"plan": item(*({"width": 1000, "opens": way} for way in ways), **extra).plan()})
    return [(part["c"][0] - part["s"][0] / 2, round(-part["c"][1], 3)) for part in plan["parts"] if part["m"].startswith("glass")]


@pytest.mark.parametrize("ways,begins", [
    (("slide_right", "slide_right", "slide_right", "fixed"), [1.2, 1.8, 2.4, 3]),
    (("fixed", "slide_left", "slide_left", "slide_right", "slide_right", "fixed"), [0, 0.5, 1, 4, 4.5, 5]),
    (("slide_right", "fixed", "slide_left"), [0.55, 1, 2]),  # Both would stand over the middle pane.
    (("slide_right", "slide_left"), [0.55, 1]),  # They pass each other: one stays.
    (("slide_left", "slide_left"), [0, 0.45]),
    (("fixed", "fixed"), [0, 1]),
])
def test_a_sliding_partition_is_drawn_slid_aside(ways, begins):
    panes = _panes(*ways)
    assert [begin for begin, _ in panes] == pytest.approx(begins, abs=0.06)
    # Panes that overlap run on tracks of their own.
    for (a, n), (b, other) in zip(panes, panes[1:]):
        assert b - a > 0.95 or n != other
    assert [begin for begin, _ in _panes(*ways, view="closed")] == pytest.approx(range(len(ways)), abs=0.06)


def test_a_slid_leaf_never_leaves_the_opening():
    for ways, widths in ((("slide_right", "fixed"), (1000, 400)), (("fixed", "slide_left"), (400, 900)), (("slide_left", "slide_left", "fixed"), (900, 700, 500))):
        plan = build({"plan": item(*({"width": width, "opens": way} for way, width in zip(ways, widths))).plan()})
        assert min(extent(plan["parts"], 0, "metal")) >= -0.001 and max(extent(plan["parts"], 0, "metal")) <= sum(widths) / 1000 + 0.001


@pytest.mark.parametrize("way", ["slide_left", "slide_right"])
def test_a_door_of_a_corner_stays_in_its_wall(way):
    """There is no flat wall beside it to run along."""
    corner = item({"width": 900}, {"width": 900}, sides=[("right", 900)])
    corner.walls[1].tiers[0].leaves[0].opens = way
    plan = build({"plan": corner.plan()})
    low, high = extent(plan["parts"], 1, "metal")
    assert low >= -0.05 and high <= 0.95


@pytest.mark.parametrize(("side", "way"), [("right", "swing_left"), ("left", "swing_right")])
def test_open_door_of_a_corner_wardrobe_does_not_vanish_in_the_wall(side, way):
    plan = build({"plan": item({"width": 500, "opens": way}, kind="front", sides=[(side, 600)]).plan()})
    door = next(part for part in plan["parts"] if part["m"] == "glass" and abs(abs(part["yaw"]) - 75) < 0.1)
    assert 0 < door["c"][0] < 0.5 and door["c"][1] < 0


def test_rail_under_a_ceiling_is_a_box_that_is_seen():
    for above, seen in ((0, True), (100, True), (None, True), (400, True)):
        plan = build({"plan": item({"width": 1000, "opens": "slide_right"}, above=above).plan()})
        ceiling = plan["top"] + (0.30 if above is None else max(0.015, above / 1000))
        rail = [part for part in plan["parts"] if part["m"] == "metal" and part["k"] == "box" and part["s"][0] > 1.9]
        assert bool(rail) is seen and all(part["c"][2] + part["s"][2] / 2 <= ceiling for part in rail)


def test_a_door_without_a_neighbour_runs_on_a_rail_in_front_of_the_wall():
    (begin, out), = _panes("slide_right")
    assert begin == pytest.approx(0.55, abs=0.06) and out > 0.115  # In front of the wall.
    plan = build({"place": "bathroom", "plan": item({"width": 1000, "opens": "slide_right"}, kind="shower").plan()})
    assert next(-part["c"][1] for part in plan["parts"] if part["m"].startswith("glass")) == 0


@pytest.mark.parametrize("side", ["left", "right"])
def test_closed_sliding_doors_at_a_shower_corner_do_not_cross(side):
    fixed, left, right = {"width": 500}, {"width": 600, "opens": "slide_left"}, {"width": 600, "opens": "slide_right"}
    front, beside = ([right, fixed], [fixed, left]) if side == "left" else ([fixed, left], [right, fixed])
    for other in (beside, [{"width": 1100}]):
        shower = Item(kind="shower", name="Угол", view="closed", walls=[
            {"side": "front", "tiers": [{"height": 2000, "leaves": front}]}, {"side": side, "tiers": [{"height": 2000, "leaves": other}]}])
        panes = [part for part in build(store.picture_job(shower)["details"])["parts"] if part["m"] == "metal" and part["s"][2] > 1.5]
        away = [(part["c"][0] if side == "left" else 1.1 - part["c"][0], part["c"][1], part["yaw"] == 0) for part in panes]  # From the corner.
        assert min(x for x, y, along in away if along and y > 0.02) - 0.01 >= 0.0159 + 0.042 * (other is beside)
        if other is beside:
            assert min(y for x, y, along in away if not along and x > 0.02) - 0.01 >= 0.0579


def test_towel_bar_of_a_sliding_shower_door_does_not_reach_the_fixed_glass():
    door = {"width": 500, "opens": "slide_right", "handle": "towel"}
    plan = build(store.picture_job(item(door, {"width": 500}, kind="shower"))["details"])
    bars = [part for part in plan["parts"] if part["k"] == "rod"]
    assert bars and all(min(part["a"][1], part["b"][1]) > 0.03 for part in bars)
