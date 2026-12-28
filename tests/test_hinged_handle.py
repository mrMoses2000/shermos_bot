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
from src.llm import hinged_handle
from src.llm.actions_applier import _changes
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
    # A door that was drawn without a handle has none on its card, and the change tells where the new one is.
    old = {**right, "add_handle": False}
    assert difference(old, price, right, price) == "добавили ручку (справа, петли слева)"
    assert "ручк" not in describe({"details_json": old, "price": price}).lower()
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
    "пусть открывается вправо", "дверь открывается с левой стороны", "на левой стороне двери ручка", "тутка сол жакта", "handle on the left",
    "Ручку, пожалуйста, слева", "слева должна быть ручка", "левого открывания", "левое открывание", "петли, думаю, справа", "навесы справа",
    "шарниры справа", "рукоятка слева", "открывается на себя влево", "ручка сол жакта болсун", "door opens left", "ручка на двери слева",
    "тұтқа оң жақта", "ручка слева, дверь справа", "дверь откроется налево"])
def test_words_about_the_side_are_heard(said):
    assert hinged_handle.tells_side(said)


@pytest.mark.parametrize("said", [
    "дверь справа с ручкой", "дверь слева", "хочу распашную", "вместо ручки замок", "в левой стене дверь, ручка чёрная", "вторая створка слева",
    "давайте откроем замер вправду", "дайте с ручкой", "ручки с двух сторон", "ручки с обеих сторон", "handle please", "справа окно, ручка чёрная",
    "дверь должна быть справа, ручка чёрная", "3 на 2,7, прозрачное, чёрный профиль"])
def test_place_of_the_door_is_not_the_side_of_the_handle(said):
    assert not hinged_handle.tells_side(said)


@pytest.mark.parametrize("said, asked, told", [
    ("распашную, 2 метра", "Какую дверь делаем?", False), ("ручку справа", "Какую дверь делаем?", True), ("справа", QUESTION, True),
    ("справа", "Дверь где поставить?", False), ("справа", "Ручку сделать слева или справа?", True), ("на ваше усмотрение", "Какую?", True),
    ("слева", "В какую сторону должна открываться дверь: влево или вправо?", True), ("просто цену скажите", "Какую?", True),
    ("да", "Ручку сделаю справа, до потолка. Считаю?", True), ("не знаю", QUESTION, True), ("не знаю", "Какое стекло хотите?", False),
    ("цвет любой", "Какого цвета профиль?", False), ("ручка без разницы где", "Какую?", True), ("а сколько ждать?", QUESTION, False),
    ("вот фото [Картинка клиента: дверь. Коды: handle_position=Право]", "", True), ("вот фото [Картинка клиента: дверь справа]", "", False)])
def test_guess_of_the_model_is_no_answer(said, asked, told):
    assert hinged_handle.is_told([], said, asked) is told
    patch, action = {"handle_position": "Право"}, {**DOOR, "handle_position": "Право"}
    hinged_handle.settle({}, patch, action, told, said)
    assert ("handle_position" in patch, "handle_position" in action) == (told, told)


def test_answer_is_heard_over_other_messages():
    def line(role, text):
        return {"role": role, "text": text}

    talk = [line("assistant", QUESTION), line("user", "а сколько ждать?"), line("assistant", "Около двух недель.")]
    assert hinged_handle.is_told(talk, "справа") and not hinged_handle.is_told(talk, "хорошо") and not hinged_handle.is_told(talk, "справа окно")
    # He has said it two questions ago, and the calculation has stopped at the colour since then.
    assert hinged_handle.is_told([line("user", "распашную, ручка слева"), line("assistant", "Какого цвета профиль?")], "чёрный")


def test_side_named_for_the_drawing_outlives_another_question():
    patch, action = {}, {**DOOR, "handle_position": "слева"}
    hinged_handle.settle({}, patch, action, True, "слева")
    assert patch == {"handle_position": "Лево"} and action["handle_position"] == "Лево"


def test_side_of_another_door_is_no_answer():
    for other in ({"door_leaves": 2}, {"place": "bathroom", "system": "frameless"}):
        state, patch, action = {**DOOR, **other, "handle_position": "Право"}, {"handle_position": "Право"}, {**DOOR, **other, "handle_position": "Право"}
        hinged_handle.settle(state, patch, action, True, "считайте")
        assert not any("handle_position" in place for place in (state, patch, action))
        state = {**DOOR, **other, "handle_position": "Право"}
        hinged_handle.settle(state, {"door_leaves": 1, "place": "room", "system": "framed"}, {}, False, "одну створку")
        assert "handle_position" not in state


def test_no_handle_in_the_middle_of_a_hinged_door():
    wish = {**DOOR, "handle_position": "Центр"}
    assert hinged_handle.settle({}, {}, dict(wish), True, "посередине")
    assert not hinged_handle.settle({}, {}, dict(wish), True, "спасибо")
    assert "у края" in ask_missing(["handle_edge"]) and ask_missing(["handle_edge"]) != QUESTION


@pytest.mark.parametrize("old, said, changed", [
    ({"add_handle": False}, "спасибо", []), ({"add_handle": False}, "ручку всё-таки сделайте", ["add_handle"]),
    ({"handle_position": "Центр"}, "спасибо", []), ({"door_leaves": 2, "handle_position": "Лево"}, "спасибо", []),
    ({"place": "bathroom", "system": "frameless", "handle_position": "Лево"}, "спасибо", []), ({"handle_position": "Лево"}, "спасибо", ["handle_position"])])
def test_old_order_is_not_changed_by_the_new_rule(old, said, changed):
    wish = {**DOOR, **{key: value for key, value in old.items() if key not in ("add_handle", "handle_position")}, "handle_position": "Право"}
    drawn = {**normalize_render_params(wish), **old}
    assert _changes({"details_json": drawn, "price": {}}, wish, said) == changed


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


@pytest.mark.integration
async def test_thanks_do_not_touch_an_agreed_order_from_before_the_rule(shop):  # noqa: F811
    await shop.ask("ручка справа, посчитайте", change={**SWING, "handle_position": "Право"})
    for old in ({"add_handle": False}, {"handle_position": "Центр"}):
        await shop.pool.execute("UPDATE orders SET status='confirmed', details_json = details_json || $1::jsonb", old)
        await postgres.upsert_conversation_state(shop.pool, CHAT, "idle", None, {**await _saved(shop), **old})
        news = await shop.staff()
        await shop.ask("спасибо", reply="Пожалуйста", change={**SWING, "handle_position": "Право", **old})
        (order,) = await shop.orders()
        assert order["status"] == "confirmed" and order["versions"] in ([], "[]") and await shop.staff() == news
        assert shop.sent[-1] == "Пожалуйста"
    await shop.ask("серое стекло", change={**SWING, "glass_type": "2", "handle_position": "Центр"})
    (order,) = await shop.orders()
    assert (order["details_json"]["glass_type"], order["details_json"]["handle_position"]) == ("2", "Право")


@pytest.mark.integration
@pytest.mark.parametrize("said", [
    "дверь должна открываться в другую сторону", "не в ту сторону открывается", "перевесьте на другую сторону", "сделайте наоборот", "лучше слева",
    "с другого края"])
async def test_door_turns_when_the_client_says_so(shop, said):  # noqa: F811
    await shop.ask("ручка справа, посчитайте", change={**SWING, "handle_position": "Право"})
    # «Спасибо» is no such word, whatever the model makes of it.
    await shop.ask("спасибо", reply="Пожалуйста", change={**SWING, "handle_position": "Лево"})
    (order,) = await shop.orders()
    assert order["details_json"]["handle_position"] == "Право" and len(shop.chat.sender.send_message.await_args_list) == len(shop.sent)
    await shop.ask(said, change={**SWING, "handle_position": "Лево"})
    (order,) = await shop.orders()
    assert order["details_json"]["handle_position"] == "Лево" and "ручка слева, петли справа" in (await shop.staff())[-1]


@pytest.mark.integration
async def test_named_side_is_not_asked_twice(shop):  # noqa: F811
    # The colour is unknown yet, so the turn ends with another question.
    await shop.ask("распашную, ручка слева", change={**SWING, "frame_color": None, "handle_position": "Лево"})
    assert not await shop.orders() and QUESTION not in shop.sent[-1]
    await shop.ask("чёрный", change={**SWING, "handle_position": "Лево"})
    (order,) = await shop.orders()
    assert order["details_json"]["handle_position"] == "Лево" and QUESTION not in "".join(shop.sent)


@pytest.mark.integration
async def test_answer_after_another_question_of_the_client(shop):  # noqa: F811
    await shop.ask("распашную, посчитайте", change={**SWING, "handle_position": "Право"})
    assert QUESTION in shop.sent[-1]
    await shop.ask("а сколько ждать?", reply="Около двух недель.")
    await shop.ask("справа", change={**SWING, "handle_position": "Право"})
    (order,) = await shop.orders()
    assert order["details_json"]["handle_position"] == "Право" and "".join(shop.sent).count(QUESTION) == 1


@pytest.mark.integration
async def test_middle_gets_an_explanation_and_not_the_same_question(shop):  # noqa: F811
    await shop.ask("распашную, посчитайте", change={**SWING, "handle_position": None})
    await shop.ask("посередине", change={**SWING, "handle_position": "Центр"})
    assert not await shop.orders() and "ручка стоит у края" in shop.sent[-1] and QUESTION not in shop.sent[-1]


@pytest.mark.integration
async def test_first_variant_comes_back_with_its_side(shop):  # noqa: F811
    await shop.ask("ручка слева, посчитайте", change={**SWING, "handle_position": "Лево"})
    await shop.ask("лучше раздвижную", change={})
    await shop.ask("верните первый вариант", change={**SWING, "handle_position": "Лево"})
    (order,) = await shop.orders()
    assert (order["details_json"]["partition_type"], order["details_json"]["handle_position"]) == ("swing", "Лево")
    assert QUESTION not in "".join(shop.sent)


@pytest.mark.integration
async def test_one_more_of_the_same_keeps_the_side(shop):  # noqa: F811
    await shop.ask("ручка слева, посчитайте", change={**SWING, "handle_position": "Лево"})
    await shop.ask("нужна ещё одна такая же в спальню", reply="Какая там ширина?", another_partition=True,
                   state_patch={"mode": "collecting", "step": "dims", "collected_params": {"object_type": "Спальня"}})
    await shop.ask("2 метра", change={**SWING, "width_a": 2, "handle_position": None})
    assert [row["details_json"]["handle_position"] for row in await shop.orders()] == ["Лево", "Лево"]
    assert QUESTION not in "".join(shop.sent)
