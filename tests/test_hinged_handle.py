"""29 December, the owner: «Если делаешь распашную перегородку, то ручка всегда нужна, поэтому про неё надо спрашивать».

A client had asked for a lock instead of a handle, the order was saved without one, and both pictures showed a door that nobody can open.
"""
import json

import pytest

from src.api.portal_page import _specs
from src.db import postgres
from src.engine.business import about, describe, difference
from src.engine.fsm import get_missing_params
from src.engine.plain_words import ask_missing
from src.engine.pricing_cache import PricingCache
from src.engine.render_requirements import missing_render_params
from src.llm.actions_applier import _HANDLE_SIDE, _YOUR_CHOICE, _settle_handle
from src.llm.look import Seen, describe as saw
from src.utils.query_parser import normalize_render_params
from tests.test_natural_chat import CHAT, _workday, chat  # noqa: F401
from tests.test_one_order import DESIGN, shop  # noqa: F401

QUESTION = "С какой стороны двери сделать ручку: слева или справа?"
DOOR = {"place": "room", "system": "framed", "shape": "Прямая", "partition_type": "swing", "height": 2.5, "width_a": 1.5, "rows": 2,
        "cols": 2, "glass_type": "1", "frame_color": "1", "matting": "none", "ceiling_gap_mm": 0}


@pytest.mark.parametrize("more, missing", [
    ({}, ["handle_position"]), ({"add_handle": False}, ["handle_position"]), ({"handle_position": "Центр"}, ["handle_position"]),
    ({"handle_position": "слева"}, []), ({"handle_position": "Право", "add_handle": "нет"}, []), ({"door_leaves": 2}, []),
    ({"system": "frameless"}, ["handle_position"]), ({"place": "office", "system": "frameless", "handle_position": "right"}, []),
    ({"place": "bathroom"}, []), ({"partition_type": "sliding_2"}, ["add_handle"]),
])
def test_side_of_the_handle_is_asked_and_its_need_is_not(more, missing):
    assert [key for key in missing_render_params({**DOOR, **more}) if "handle" in key] == missing
    params = normalize_render_params({**DOOR, **more})
    assert params.get("add_handle") is (True if params["partition_type"] == "swing" else None)
    if missing == ["handle_position"]:
        assert ask_missing(missing) == QUESTION


def test_drawn_order_is_not_stopped_by_the_new_question():
    assert get_missing_params({**DOOR, "_rendered_order_id": "a"}) == []
    assert get_missing_params({**DOOR, "_rendered_order_id": "a", "_another": True}) == ["handle_position"]


def test_everybody_reads_on_which_side_the_handle_is():
    left, right = ({**normalize_render_params({**DOOR, "handle_position": side})} for side in ("Лево", "Право"))
    price = {"materials": {}}
    assert "ручка слева, петли справа" in describe({"details_json": left, "price": price})
    assert "Ручка справа, петли слева" == about({"details_json": right, "price": price})
    assert "<dt>Ручка</dt><dd>Слева, петли справа</dd>" in _specs(left, price)
    assert "<dt>Ручки</dt><dd>На каждой створке, посередине</dd>" in _specs(normalize_render_params({**DOOR, "door_leaves": 2}), price)
    assert difference(right, price, left, price) == "ручка слева, петли справа"
    assert difference({**right, "add_handle": False}, price, right, price) == "добавили ручку"
    sliding = normalize_render_params({**DOOR, "partition_type": "sliding_2", "add_handle": False})
    assert "ручк" not in difference(left, price, sliding, price) and "ручка слева" in difference(sliding, price, left, price)
    for other in ({"door_leaves": 2}, {"place": "bathroom", "system": "frameless"}):
        assert "ручка" not in describe({"details_json": normalize_render_params({**DOOR, **other}), "price": price})


def test_photo_of_a_hinged_door_says_only_what_it_shows():
    def codes(**seen):
        return saw(Seen(**{"place": "room", "frame": "framed", "shape": "straight", "opening": "swing", "subject": "partition", **seen}))

    assert "handle_position=Лево" in codes(handle="yes", handle_edge="left")
    assert "handle_position=Право" in codes(handle="yes", handle_edge="right", frame="frameless")
    assert "handle_position" not in codes(handle="yes", handle_edge="center")
    assert "handle_position" not in codes(handle="yes", handle_edge="left", door_leaves=2)
    assert "add_handle=false" not in codes(handle="no") and "add_handle=false" in codes(handle="no", opening="sliding_2")


@pytest.mark.parametrize("said", [
    "ручку слева", "слева ручка", "ручка с левой стороны", "с правой стороны ручку", "петли справа", "пусть петли будут слева",
    "пусть открывается вправо", "дверь открывается с левой стороны", "на левой стороне двери ручка", "тутка сол жакта", "handle on the left"])
def test_words_about_the_side_are_heard(said):
    assert _HANDLE_SIDE.search(said)


@pytest.mark.parametrize("said", [
    "дверь справа с ручкой", "дверь слева", "хочу распашную", "вместо ручки замок", "в левой стене дверь, ручка чёрная", "вторая створка слева",
    "давайте откроем замер вправду", "дайте с ручкой"])
def test_place_of_the_door_is_not_the_side_of_the_handle(said):
    assert not _HANDLE_SIDE.search(said)


@pytest.mark.parametrize("said, asked, kept", [
    ("распашную, 2 метра", "Какую дверь делаем?", False), ("ручку справа", "Какую дверь делаем?", True), ("справа", QUESTION, True),
    ("справа", "Дверь где поставить?", False), ("справа", "Ручку сделать слева или справа?", True), ("на ваше усмотрение", "Какую?", True),
    ("просто цену скажите", "Какую?", True), ("такую же", "Что ещё?", True), ("да", "Ручку сделаю справа, до потолка. Считаю?", True),
    ("вот фото [Картинка клиента: дверь. Коды: handle_position=Право]", "", True), ("вот фото [Картинка клиента: дверь справа]", "", False)])
def test_guess_of_the_model_is_no_answer(said, asked, kept):
    patch, action = {"handle_position": "Право"}, {**DOOR, "handle_position": "Право"}
    _settle_handle({}, patch, action, said, asked)
    assert ("handle_position" in patch, "handle_position" in action) == (kept, kept)
    # What he has said before stays, whatever he writes now.
    patch, action = {"handle_position": "Право"}, {**DOOR, "handle_position": "Право"}
    _settle_handle({"handle_position": "Право"}, patch, action, said, asked)
    assert "handle_position" in patch and "handle_position" in action


def test_choice_left_to_us_is_understood():
    for said in ("как вам удобнее", "как обычно", "сами решайте", "мне всё равно", "без разницы", "любую", "не принципиально", "не знаю"):
        assert _YOUR_CHOICE.search(said), said


def test_hinged_door_costs_the_same_with_the_handle():
    cache = PricingCache()
    assert not cache.pays_handle(normalize_render_params(DOOR))


async def _saved(shop):  # noqa: F811
    return json.loads(await shop.pool.fetchval("SELECT collected_params::text FROM conversation_state WHERE chat_id=$1", CHAT))


SWING = {"partition_type": "swing", "ceiling_gap_mm": 0, "rows": 1, "cols": 2, "handle_sections": None, "handle_side": None}


@pytest.mark.integration
async def test_bot_asks_before_it_draws_a_hinged_door(shop):  # noqa: F811
    await shop.ask("распашную, вместо ручки замок. Посчитайте", change={**SWING, "add_handle": False, "handle_position": "Право"})
    assert not await shop.orders() and shop.sent == [shop.sent[-1]] and QUESTION in shop.sent[-1], shop.sent
    assert "handle_position" not in await _saved(shop)
    await shop.ask("слева", change={**SWING, "add_handle": False, "handle_position": "Лево"})
    (order,) = await shop.orders()
    assert (order["details_json"]["add_handle"], order["details_json"]["handle_position"]) == (True, "Лево")
    assert (await _saved(shop))["handle_position"] == "Лево"
    assert "ручка слева, петли справа" in (await shop.staff())[-1]
    # From now on nobody asks again, and the side stays when the model forgets it.
    await shop.ask("сделайте серое стекло", change={**SWING, "glass_type": "2", "handle_position": None})
    (order,) = await shop.orders()
    assert (order["details_json"]["glass_type"], order["details_json"]["handle_position"]) == ("2", "Лево")
    await shop.ask("ручку переставьте направо", change={**SWING, "glass_type": "2", "handle_position": "Право"})
    (order,) = await shop.orders()
    assert order["details_json"]["handle_position"] == "Право" and "ручка справа, петли слева" in (await shop.staff())[-1]


@pytest.mark.integration
async def test_sliding_door_that_became_hinged_needs_a_new_answer(shop):  # noqa: F811
    await shop.ask("посчитайте", change={})  # Its handle is on the left edge of the third leaf.
    await shop.ask("лучше распашную", change=SWING)
    (order,) = await shop.orders()
    assert order["details_json"]["partition_type"] == "sliding_3" and QUESTION in shop.sent[-1]
    await shop.ask("на ваше усмотрение", change={**SWING, "handle_position": "Право"})
    (order,) = await shop.orders()
    assert (order["details_json"]["partition_type"], order["details_json"]["handle_position"]) == ("swing", "Право")


@pytest.mark.integration
async def test_order_drawn_without_a_handle_gets_it_with_the_next_change(shop):  # noqa: F811
    await shop.ask("ручка справа, посчитайте", change={**SWING, "handle_position": "Право"})
    await shop.pool.execute("""UPDATE orders SET details_json = details_json || '{"add_handle": false}'""")
    state = {key: value for key, value in (await _saved(shop)).items() if key != "handle_position"} | {"add_handle": False}
    await postgres.upsert_conversation_state(shop.pool, CHAT, "idle", None, state)
    await shop.ask("серое стекло", change={**SWING, "glass_type": "2", "add_handle": False, "handle_position": None})
    (order,) = await shop.orders()
    assert order["details_json"]["add_handle"] is True and order["details_json"]["handle_position"] == "Право"
    assert "добавили ручку" in (await shop.staff())[-1] and QUESTION not in "".join(shop.sent)


@pytest.mark.integration
async def test_one_more_hinged_partition_keeps_the_side_only_when_it_is_the_same(shop):  # noqa: F811
    await shop.ask("ручка справа, посчитайте", change={**SWING, "handle_position": "Право"})
    await shop.ask("нужна ещё одна, в спальню", reply="Какая?", another_partition=True,
                   state_patch={"mode": "collecting", "step": "dims", "collected_params": {"object_type": "Спальня"}})
    await shop.ask("ширина 2 метра, распашная, посчитайте", change={**SWING, "width_a": 2, "handle_position": "Право"})
    assert len(await shop.orders()) == 1 and QUESTION in shop.sent[-1]
    await shop.ask("справа", change={**SWING, "width_a": 2, "handle_position": "Право"})
    assert [row["details_json"]["handle_position"] for row in await shop.orders()] == ["Право", "Право"]
