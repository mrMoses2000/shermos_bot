"""Glass and profile colours are drawn by the colour and the look that the owner has chosen, not by their code. Invented orders."""
import ast
import json
from math import pi
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from src.engine import photo_jobs, render_engine
from src.engine.pricing_cache import pricing_cache
from src.models import RenderPartitionAction
from src.render.catalog import glass_texture
from src.render.photo.layout import build, look_of, shade, tuned
from src.render.photo.quick import meshes

ORDER = {"place": "room", "system": "framed", "shape": "Прямая", "partition_type": "sliding_2", "height": 2.5, "width_a": 2.4, "rows": 1, "cols": 2,
         "glass_type": "ab12cd34", "frame_color": "1"}
SATIN = {"looks": {"glass_ab12cd34": "matte"}}


# ---------------------------------------------------------------- colour

@pytest.mark.parametrize("kind, code, color", [
    ("frame", "3", (0.03, 0.03, 0.03)), ("frame", "2", (0.28, 0.31, 0.34)), ("frame", "4", (0.03, 0.03, 0.03)), ("frame", "5", (0.28, 0.31, 0.34)),
    ("frame", "1", (0.95, 0.95, 0.93)), ("glass", "4", (0.45, 0.5, 0.55)), ("glass", "3", (0.4, 0.7, 0.5))])
def test_another_colour_looks_like_the_same_colour_of_a_new_material(kind, code, color):
    """Aluminium made black was light grey, gold made black was blue."""
    assert shade(kind, code, color) == shade(kind, "ab12cd34", color)


def test_grey_glass_made_darker_stays_a_natural_grey():
    before, after = shade("glass", "2", None), shade("glass", "2", (0.278, 0.310, 0.341))
    assert all(0.45 * a < b < 0.65 * a for a, b in zip(before, after))
    assert max(after) - min(after) < 0.06 and after[0] < after[1] < after[2]


@pytest.mark.parametrize("kind, code", [("glass", str(n)) for n in range(1, 5)] + [("frame", str(n)) for n in range(1, 6)])
def test_a_small_change_of_shade_does_not_jump(kind, code):
    from src.render.photo.layout import _TUNED

    first, look = _TUNED[kind][code]
    assert shade(kind, code, None) == shade(kind, code, (*first, 0.3)) == look
    last = look
    for step in range(1, 60):
        color = [max(0.0, part - step / 100) for part in first]
        now = shade(kind, code, color)
        assert all(-0.001 <= a - b < 0.045 for a, b in zip(last, now)), (step, last, now)  # Darker by a little, never lighter.
        last = now


# ---------------------------------------------------------------- frost

def test_a_matte_glass_is_frosted_from_edge_to_edge():
    plain = build(ORDER)
    solid = build({**ORDER, "matting": "matting_solid"})
    assert not any(part["m"] == "matte" for part in plain["parts"])
    for matting in ({}, {"matting": "none"}, {"matting": "matting_solid"}, {"matting": "matting_stripes", "matting_style": "band"}):
        assert build({**ORDER, **SATIN, **matting}) == solid
    assert build({**ORDER, "looks": {"frame_ab12cd34": "matte"}}) == plain


def _plan(glass, panes):
    leaf = {"width": 1000, "opens": "fixed", "cols": [40, 440, 40, 440, 40], "rows": [40, 2320, 40], "panes": panes, "handle": "none"}
    return {"kind": "loft", "walls": [{"side": "front", "tiers": [{"height": 2400, "leaves": [leaf]}]}], "base": 0, "above": None, "glass": glass,
            "frame": "1", "room": "", "count": 1, "view": "closed"}


def test_matte_glass_in_a_design_project():
    def names(glass, panes, looks=None):
        plan = build({"plan": _plan(glass, panes), "looks": looks or {}})
        return plan["glass"], [part["m"] for part in plan["parts"] if part["m"] != "metal"]

    looks = {"glass_ab12cd34": "matte", "frame_1": "matte"}
    assert names("ab12cd34", {}, looks) == ("ab12cd34", ["glass", "matte"])  # The code stays for the tint.
    assert names("ab12cd34", {"1-1": "1"}, looks) == ("ab12cd34", ["glass:1", "glass", "matte"])
    assert names("1", {"1-2": "ab12cd34"}, looks) == ("1", ["glass", "glass:ab12cd34", "matte"])
    assert names("matte", {}) == ("1", ["glass", "matte"]) and names("ab12cd34", {}) == ("ab12cd34", ["glass"])


# ---------------------------------------------------------------- quick picture

def _alpha(**params):
    return glass_texture({"glass_color": [0.65, 0.45, 0.28, 0.3], **params}, 3, 2.4, 0)


def test_quick_picture_goes_by_the_look():
    clear = _alpha(glass_type_id="ab12cd34")
    np.testing.assert_array_equal(_alpha(glass_type_id="ab12cd34", looks={"glass_ab12cd34": "fluted"}), _alpha(glass_type_id="4"))
    np.testing.assert_array_equal(_alpha(glass_type_id="4", looks={"glass_4": "clear"}), clear)
    satin = _alpha(glass_type_id="ab12cd34", matting="matting_stripes", **SATIN)
    np.testing.assert_array_equal(satin, _alpha(glass_type_id="1", matting="matting_solid"))
    red, _, blue = satin[:, :, :3].reshape(-1, 3).mean(0)
    assert (satin[:, :, 3] > 220).all() and red > blue + 40, "the frost keeps a hint of the tint"


def test_quick_picture_of_matte_plain_glass_and_of_six_leaves():
    params = {**ORDER, "system": "frameless", "glass_type_id": "ab12cd34", "frame_color_id": "1", **SATIN}
    meshes(params)
    assert params["frost_zones"] == [(0.0, 1.0)]
    params = {**ORDER, "partition_type": "sliding_6", "cols": 6, "width_a": 4.0, "glass_type_id": "1", "frame_color_id": "1", "add_handle": True}
    from src.render.create_partition import create_partition_mesh

    frame, panes, _ = create_partition_mesh(params)
    assert len(panes.split()) == 6 and frame.extents[0] == pytest.approx(4.0)


def test_quick_picture_gets_the_looks_and_not_the_row_of_the_price_list(monkeypatch):
    monkeypatch.setattr(type(pricing_cache), "look", lambda self, kind, code: {"4": "clear", "5": "gloss"}[code])
    params = render_engine._render_params(RenderPartitionAction(shape="Прямая", height=2.5, width_a=3, glass_type="4", frame_color="5", kind="own_ab12"))
    assert params["looks"] == {"glass_4": "clear", "frame_5": "gloss"}
    assert "kind" not in params and "kind_name" not in params


# ---------------------------------------------------------------- picture of the room

def _scene(details, materials=None, place="room", kind="sliding_2"):
    """The functions of scene.py that make glass and metal, without Blender: what they ask it for."""
    tree = ast.parse((Path(__file__).parents[1] / "src/render/photo/scene.py").read_text(encoding="utf-8"))

    def nodes(m):
        m.ribs = True
        return MagicMock(), MagicMock(), MagicMock(), None

    wanted = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in ("listed", "seen", "glass", "metal")]
    made = {"JOB": {"details": details, "materials": materials or {}}, "P": {"metal": details.get("frame_color", "1"), "place": place, "kind": kind},
            "material": lambda name, color, rough=0.5, metal=0.0, **_: SimpleNamespace(color=color, rough=rough, metal=metal, ribs=False),
            "pass_light": lambda m, tint: m, "shade": shade, "tuned": tuned, "look_of": look_of, "pi": pi,
            "nodes": nodes}
    exec(compile(ast.Module(wanted, []), "scene.py", "exec"), made)
    return made


def test_room_picture_draws_ribs_by_the_look():
    looks = {"glass_ab12cd34": "fluted", "glass_4": "clear"}
    assert _scene({"looks": looks})["glass"]("ab12cd34").ribs and not _scene({"looks": looks})["glass"]("4").ribs
    assert _scene({})["glass"]("4").ribs and not _scene({})["glass"]("1").ribs


def test_room_picture_takes_the_colour_of_every_pane_from_the_order():
    materials = {"glass_ab12cd34": {"color": [0.4, 0.7, 0.5, 0.3]}}
    assert _scene({}, materials)["glass"]("ab12cd34").color == shade("glass", "ab12cd34", (0.4, 0.7, 0.5))


def test_frost_behind_a_tinted_pane_keeps_only_a_hint_of_it():
    blue = {"glass_ab12cd34": {"color": [0.45, 0.65, 0.8, 0.4]}}
    clear = shade("glass", "1", None)
    satin, plain = _scene(SATIN, blue)["glass"]("ab12cd34").color, _scene({}, blue)["glass"]("ab12cd34").color
    assert all(a < b < c for a, b, c in zip(plain, satin, clear)) and satin[2] > satin[0] + 0.1
    assert _scene({"looks": {"glass_1": "matte"}})["glass"]("1").color == pytest.approx(clear)


@pytest.mark.parametrize("code, rough, metal", [("1", 0.36, 0.2), ("2", 0.22, 0.0), ("3", 0.32, 1.0), ("4", 0.30, 1.0), ("5", 0.20, 1.0)])
def test_the_first_colours_keep_their_finish(code, rough, metal):
    for looks in ({}, {f"frame_{code}": look_of({}, "frame", code)}):
        made = _scene({"frame_color": code, "looks": looks})["metal"]()
        assert (made.rough, made.metal, made.color) == (rough, metal, shade("frame", code, None))


def test_a_new_profile_is_paint_or_metal_as_the_owner_says():
    def made(code, look):
        return _scene({"frame_color": code, "looks": {f"frame_{code}": look}})["metal"]()

    for code in ("ab12cd34", "5"):
        matte, gloss = made(code, "matte"), made(code, "gloss")
        assert matte.metal == gloss.metal == 0 and matte.rough > gloss.rough + 0.2
    assert made("ab12cd34", "metal").metal == 1.0 and _scene({"frame_color": "ab12cd34"})["metal"]().metal == 0
    assert _scene({"frame_color": "3"}, place="bathroom")["metal"]().rough == 0.10


def test_the_dark_bronze_of_design_projects_goes_away_with_the_colour():
    def made(color, **looks):
        return _scene({"frame_color": "4", "looks": looks}, {"frame_4": {"color": color}}, kind="plan")["metal"]()

    assert made([0.5, 0.32, 0.18, 1]).color == made(None).color == (0.20, 0.145, 0.10)
    assert made([0.03, 0.03, 0.03, 1]).color == shade("frame", "4", (0.03, 0.03, 0.03))
    assert made([0.5, 0.32, 0.18, 1], frame_4="matte").metal == 0


# ---------------------------------------------------------------- job and caption

def test_the_job_carries_the_looks_and_not_the_row_of_the_price_list():
    materials = {"glass_ab12cd34": {"name": "Сатин", "color": [0.9, 0.9, 0.9, 0.4], "roughness": 0.05, "look": "matte"},
                 "frame_1": {"name": "Чёрный", "color": [0.05, 0.05, 0.05, 1]}}
    job = photo_jobs.job_payload({"details_json": {**ORDER, "kind": "own_ab12", "kind_name": "Лофт"}, "price": {"materials": materials}})
    assert job["materials"] == materials and job["details"]["looks"] == {"glass_ab12cd34": "matte"}
    assert not {"kind", "kind_name"} & job["details"].keys()
    json.dumps(job)
    assert "looks" not in photo_jobs.job_payload({"details_json": ORDER, "price": None})["details"]


@pytest.mark.parametrize("paths, first", [({"photo": "a"}, photo_jobs.CAPTION), ({"photo": "a", "photo_open": "b"}, photo_jobs.CLOSED)])
async def test_the_caption_says_that_a_pattern_is_not_drawn(monkeypatch, paths, first):
    async def sent(**details):
        pool, sender = MagicMock(), SimpleNamespace(send_photo=AsyncMock())
        pool.fetchrow = AsyncMock(side_effect=[{"request_id": "one", "send_attempts": 1, "sent_pictures": 0},
                                               {"chat_id": 1, "render_paths": paths, "current": True, "details_json": {**ORDER, **details}}])
        pool.fetchval, pool.execute = AsyncMock(return_value=True), AsyncMock()
        await photo_jobs.send_next(pool, sender)
        assert "details_json" in pool.fetchrow.await_args.args[0]
        return [call.kwargs["caption"] for call in sender.send_photo.await_args_list]

    async def as_it_is(pool, chat, text):
        return text

    monkeypatch.setattr(photo_jobs, "in_client_language", as_it_is)
    monkeypatch.setattr(photo_jobs.postgres, "insert_chat_message", AsyncMock())
    monkeypatch.setattr(photo_jobs, "settings", SimpleNamespace(waha_send_images=True))
    rest = [photo_jobs.OPEN] * (len(paths) - 1)
    assert await sent() == await sent(matting="matting_solid", complex_pattern=False) == [first, *rest]
    for wish in ({"matting": "matting_logo"}, {"complex_pattern": True}):
        caption, *others = await sent(**wish)
        assert "стекло" not in caption and "Размеры из вашего заказа" in caption and "Рисунок на картинке не показан" in caption
        assert others == rest
