"""A changed design stays in the same order. Real database, no renderer and no model."""
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import settings
from src.db import postgres
from src.engine import photo_jobs
from src.engine import visit_decisions as visits
from src.llm import actions_applier, dialogue, translate
from src.queue import worker
from tests.test_natural_chat import CHAT, _workday, chat  # noqa: F401

pytestmark = pytest.mark.integration
OWNER = 70000000002
DESIGN = {"place": "room", "system": "framed", "shape": "Прямая", "partition_type": "sliding_3", "height": 2.7, "width_a": 3,
          "glass_type": "1", "frame_color": "1", "matting": "none", "rows": 5, "cols": 6, "add_handle": True,
          "handle_position": "Лево", "handle_sections": [3], "handle_side": "both"}


@pytest.fixture
async def shop(chat, monkeypatch, tmp_path):  # noqa: F811
    for key, value in {"photo_worker_token": "t" * 40, "waha_send_images": True, "jwt_secret": "s" * 40,
                       "mini_app_url": "https://x.kg", "renders_dir": str(tmp_path)}.items():
        monkeypatch.setattr(settings, key, value)
    await postgres.seed_default_prices(chat.pool)
    await postgres.seed_default_materials(chat.pool)
    monkeypatch.setattr(actions_applier, "render_partition", AsyncMock(
        side_effect=lambda params, folder, _settings: {"render_paths": {"0deg": f"{tmp_path}/{folder}/0.png"}}))

    async def ask(text, reply="Считаю", **actions):
        change = actions.pop("change", None)
        if change is not None:
            actions |= {"render_partition": {**DESIGN, **change},
                        "state_patch": {"mode": "rendering", "step": "confirm", "collected_params": {**DESIGN, **change}}}
        chat.model.return_value = json.dumps({"reply_text": reply, "actions": actions})
        await chat.handle(await chat.arrive(text))

    async def orders():
        return await chat.pool.fetch("SELECT * FROM orders WHERE chat_id=$1 ORDER BY created_at", CHAT)

    async def staff():
        return [row["reply_text"] for row in await chat.pool.fetch(
            "SELECT reply_text FROM outbound_events WHERE bot_type='manager' ORDER BY id")]

    return SimpleNamespace(chat=chat, pool=chat.pool, sent=chat.sent, ask=ask, orders=orders, staff=staff)


async def test_new_glass_and_handle_change_the_same_order(shop):
    await shop.ask("да, посчитайте", change={})
    first = (await shop.orders())[0]
    quote = next(text for text in shop.sent if text.startswith("Готово"))
    assert quote.startswith("Готово! Расчёт здесь: "), "there are no works of this kind to promise"
    assert "Как это будет смотреться в интерьере, пришлю сюда картинкой" in quote
    # The signed link is random letters, "3D" may be among them.
    assert "3D" not in re.sub(r"https?://\S+", "", "".join(shop.sent))
    shop.chat.sender.send_photo.assert_not_awaited()
    assert "Новый расчёт" in (await shop.staff())[-1]

    await shop.ask("давайте серое и без ручки", change={"glass_type": "2", "add_handle": False})
    rows = await shop.orders()
    assert [row["request_id"] for row in rows] == [first["request_id"]], "a second request for the same partition"
    assert rows[0]["details_json"]["glass_type"] == "2" and len(rows[0]["versions"]) == 1
    assert "Готово, поменял. Новый расчёт по той же ссылке" in shop.sent[-1]
    news = (await shop.staff())[-1]
    assert f"Клиент изменил заказ {first['request_id'].split('-')[0]}" in news
    assert "→ серое" in news and "убрали ручку" in news

    past = await dialogue.past(shop.pool, CHAT)
    assert "Вариант 1:" in past and '"glass_type": "1"' in past and '"add_handle": true' in past
    await shop.ask("верните первый вариант", change={})
    rows = await shop.orders()
    assert len(rows) == 1 and rows[0]["details_json"]["glass_type"] == "1" and len(rows[0]["versions"]) == 2

    calls = len(shop.sent)
    await shop.ask("спасибо", reply="Пожалуйста", change={})
    assert shop.sent[calls:] == ["Пожалуйста"] and len((await shop.orders())[0]["versions"]) == 2


async def test_agreed_order_can_be_changed_and_booked(shop):
    await shop.ask("посчитайте", change={})
    rid = (await shop.orders())[0]["request_id"]
    await shop.pool.execute("UPDATE orders SET status='confirmed'")
    # The evening of 23 December: a visit for an agreed order was refused.
    await postgres.insert_outbound_event(shop.pool, CHAT, "Записать вас на замер?", channel="whatsapp", external_chat_id=str(CHAT))
    day = f"{_workday(2):%Y-%m-%d}"
    params = {"measurement_date": day, "measurement_time": "17:00", "measurement_name": "Айбек",
              "measurement_phone": f"+{CHAT}", "measurement_address": "Манаса 1"}
    await shop.ask("могу после обеда, часов в 5 вечера", schedule_measurement={
        "date": day, "time": "17:00", "client_name": "Айбек", "phone": f"+{CHAT}", "address": "Манаса 1"},
        state_patch={"mode": "scheduling", "step": "measurement", "collected_params": params})
    assert shop.sent[-1].startswith("Записал вас на"), shop.sent[-1]

    await shop.ask("поменяйте стекло на бронзу", change={"glass_type": "3"})
    order = (await shop.orders())[0]
    assert order["request_id"] == rid and order["status"] == "new"
    assert "Вы его уже согласовали" in (await shop.staff())[-1]


async def test_order_in_work_and_another_partition_stay_apart(shop):
    await shop.ask("посчитайте", change={})
    first = (await shop.orders())[0]["request_id"]
    await shop.ask("нужна ещё одна такая же в спальню", reply="Какая там ширина?", another_partition=True,
                   state_patch={"mode": "collecting", "step": "dims", "collected_params": {"object_type": "Спальня"}})
    await shop.ask("такая же", change={})
    rows = await shop.orders()
    assert len(rows) == 2 and [row["status"] for row in rows] == ["new", "new"] and rows[0]["request_id"] == first
    assert not rows[0]["versions"]
    # From here on changes belong to the second partition.
    await shop.ask("вторую сделайте серой", change={"glass_type": "2"})
    rows = await shop.orders()
    assert len(rows) == 2 and [len(row["versions"]) for row in rows] == [0, 1]

    await shop.pool.execute("UPDATE orders SET status='in_progress'")
    await shop.ask("а сделайте бронзу", change={"glass_type": "3"})
    rows = await shop.orders()
    assert len(rows) == 3 and rows[1]["details_json"]["glass_type"] == "2", "the master already builds this one"


async def test_changed_order_gets_a_new_picture_and_the_late_old_one_is_refused(shop, tmp_path):
    await shop.ask("посчитайте", change={})
    task = await photo_jobs.claim(shop.pool)
    await shop.ask("серое", change={"glass_type": "2", "services": {"service_a": 1}})
    assert not await photo_jobs.is_current(shop.pool, task["id"], task["attempt"])
    again = await photo_jobs.claim(shop.pool)
    assert (again["id"], again["attempt"]) == (task["id"], 2)
    assert again["job"]["details"]["glass_type"] == "2" and "services" not in again["job"]["details"]
    for attempt in (2, 3, 4):
        await photo_jobs.fail(shop.pool, task["id"], attempt, "нет памяти")
        await photo_jobs.claim(shop.pool)
    assert await shop.pool.fetchval("SELECT status FROM photo_jobs") == "failed"
    assert await photo_jobs.admit_delay(shop.pool) == 1 and await photo_jobs.admit_delay(shop.pool) == 0
    assert "нарисовать не получилось" in await visits.last_said(shop.pool, CHAT)
    assert "Нарисовать её не удалось" in (await shop.staff())[-1]


async def test_moved_door_makes_a_new_picture_in_the_same_order(shop):
    """24 December: the client said twice where the door is, the order lost it and no new picture came."""
    office = {"place": "office", "system": "frameless", "shape": "П-образная", "partition_type": "swing", "width_a": 5,
              "width_b": 3, "width_c": 3, "door_width": 1, "ceiling_gap_mm": 0, "swing_handle": "Лево"}
    await shop.ask("да, ручка слева, покажи", change=office)
    first = (await shop.staff())[-1]
    assert "Новый расчёт" in first and "стены 5, 3 и 3 м, высота" in first and "ширина 1 м" in first
    await photo_jobs.claim(shop.pool)
    await shop.ask("дверь должна быть слева, вторая створка", reply="Переношу дверь",
                   change={**office, "door_wall": "left", "door_section": 2})
    (order,) = await shop.orders()
    assert (order["details_json"]["door_wall"], order["details_json"]["door_section"]) == ("left", 2)
    assert "дверь на левой стене, 2-я створка слева" in (await shop.staff())[-1]
    again = await photo_jobs.claim(shop.pool)
    assert again["attempt"] == 2 and again["job"]["details"]["door_wall"] == "left"


SHOWER = {"place": "bathroom", "system": "frameless", "shape": "Г-образная", "shape_side": "right", "height": 2, "width_a": 1.2,
          "width_b": 1, "partition_type": "swing", "door_wall": "side", "rows": 1, "cols": 1, "add_handle": False}


async def _saved(shop):
    return json.loads(await shop.pool.fetchval("SELECT collected_params::text FROM conversation_state WHERE chat_id=$1", CHAT))


async def test_narrow_pane_of_a_shower_moves_and_the_end_does_not_outlive_its_wall(shop):
    await shop.ask("посчитайте", change=SHOWER)
    await photo_jobs.claim(shop.pool)
    await shop.ask("узкое стекло к углу", change={**SHOWER, "door_at": "right"})
    (order,) = await shop.orders()
    assert order["details_json"]["door_at"] == "wall" == (await _saved(shop))["door_at"]
    assert (await photo_jobs.claim(shop.pool))["job"]["details"]["door_at"] == "wall"
    assert "неподвижное стекло у стеклянного угла" in (await shop.staff())[-1]
    # In three walls «слева» is said about the front. The model repeats it when the door goes to a side wall.
    three = {**SHOWER, "shape": "П-образная", "width_c": 1, "door_wall": "front"}
    await shop.ask("три стенки, дверь спереди слева", change={**three, "door_at": "left"})
    (order,) = await shop.orders()
    assert order["details_json"]["door_at"] == "left" == (await _saved(shop))["door_at"]
    await shop.ask("дверь в левой стенке", change={**three, "door_wall": "left", "door_at": "left"})
    (order,) = await shop.orders()
    assert order["details_json"]["door_wall"] == "left" and "door_at" not in order["details_json"]
    assert "door_at" not in await _saved(shop)


async def test_shower_drawn_with_the_doors_outside_is_drawn_again_once(shop):
    sliding = {**SHOWER, "partition_type": "sliding_2"}
    await shop.ask("посчитайте", change=sliding)
    await photo_jobs.claim(shop.pool)
    # As before 25 December. The master has agreed to the order already.
    await shop.pool.execute("UPDATE orders SET details_json = details_json - 'doors_inside', status='confirmed'")
    told = len(await shop.staff())
    await shop.ask("двери же внутри должны ходить", reply="Вы правы, рисую заново", change=sliding)
    assert shop.sent[-1] == "Вы правы, рисую заново" and (await photo_jobs.claim(shop.pool))["attempt"] == 2
    await shop.ask("двери же внутри должны ходить", change=sliding)
    assert await photo_jobs.claim(shop.pool) is None
    (order,) = await shop.orders()
    assert order["status"] == "confirmed" and not order["versions"] and len(await shop.staff()) == told


async def test_no_picture_is_promised_when_nothing_changes(shop):
    await shop.ask("посчитайте", change={})
    design = {**DESIGN}
    answers = [{"reply_text": "Переделываю, картинка через минуту", "actions": {
                    "render_partition": design, "state_patch": {"mode": "rendering", "step": "confirm", "collected_params": design}}},
               {"reply_text": "На картинке порог не показать, передал мастеру.", "actions": {"ask_master": "Хочет дверь без порога"}}]
    shop.chat.model.side_effect = [json.dumps(answer) for answer in answers]
    before = len(shop.sent)
    await shop.chat.handle(await shop.chat.arrive("сделайте без порога"))
    assert len(shop.sent) == before + 1 and shop.sent[-1].startswith("На картинке порог не показать, передал мастеру.")
    assert "ОТ СЕРВЕРА" in shop.chat.model.await_args.args[0]
    assert "«Хочет дверь без порога»" in (await shop.staff())[-1]
    assert not (await shop.orders())[0]["versions"]


async def test_a_picture_comes_only_when_the_client_asks_to_see_the_door_open(shop, monkeypatch):
    """The model repeats the action after «спасибо», too. Every such answer would draw and send the partition once more."""
    from src.engine import photo_jobs

    monkeypatch.setattr(settings, "photo_worker_token", "x" * 32)
    again = AsyncMock(return_value="added")
    monkeypatch.setattr(photo_jobs, "add_open_view", again)
    await shop.ask("посчитайте", change={})
    design = {**DESIGN}
    for said, asked in (("спасибо, красиво", 0), ("а сколько ждать?", 0), ("покажите с открытой дверью", 1), ("ачык кылып көрсөтүңүзчү", 2),
                        ("можно увидеть раздвинутой", 3), ("покажи закрытую", 4)):
        answers = [{"reply_text": "Хорошо", "actions": {"render_partition": design}}, {"reply_text": "Хорошо", "actions": {}}]
        shop.chat.model.side_effect = [json.dumps(answer) for answer in answers]
        await shop.chat.handle(await shop.chat.arrive(said))
        assert again.await_count == asked, said


async def test_question_about_something_else_goes_to_the_master_with_phones_once(shop, monkeypatch):
    monkeypatch.setattr(settings, "manager_whatsapp_numbers", "77010203040,996700000004")
    await shop.ask("у меня в окне стекло треснуло", reply="Это подскажет мастер, передал ему.",
                   ask_master="Треснуло стекло в окне, можно ли заменить")
    assert shop.sent[-1] == ("Это подскажет мастер, передал ему.\n\nМожно написать или позвонить и напрямую: "
                             "+996 700 000 004 или +7 701 020 30 40.")
    news = await shop.staff()
    assert len(news) == 2 and "«Треснуло стекло в окне, можно ли заменить»" in news[0] and f"wa.me/{CHAT}" in news[0]
    await shop.ask("а зеркала делаете?", reply="Тоже передал мастеру.", ask_master="Делаете ли зеркала")
    assert shop.sent[-1] == "Тоже передал мастеру." and len(await shop.staff()) == 4 and "срочно" not in "".join(await shop.staff())
    await shop.ask("третий день никто не звонит!", reply="Простите, передал мастеру.", ask_master="Ждёт звонка третий день", urgent=True)
    assert all("Вопрос клиента, срочно: «Ждёт звонка третий день»" in text for text in (await shop.staff())[-2:])


async def test_picture_of_the_client_belongs_to_one_order_only(shop, monkeypatch):
    seen = []
    monkeypatch.setattr(actions_applier.example, "attach", lambda name, request_id: seen.append(name) or bool(name))
    await postgres.upsert_conversation_state(shop.pool, CHAT, "collecting", None, {"_example": "a.jpg"})
    await shop.ask("посчитайте", change={})
    assert seen == ["a.jpg"] and "_example" not in await _saved(shop)
    await shop.ask("серое стекло", change={"glass_type": "2"})
    await shop.ask("и ещё одну такую же в спальню", change={"width_a": 2}, another_partition=True)
    first, second = await shop.orders()
    assert seen == ["a.jpg", None, None]
    assert first["details_json"]["client_example"] and "client_example" not in second["details_json"]


async def test_kyrgyz_client_gets_kyrgyz_and_the_rules_stay_russian(shop, monkeypatch):
    translate._done.clear()
    monkeypatch.setattr(translate, "call_llm", AsyncMock(side_effect=lambda prompt: "KY " + prompt.split("\n\n", 1)[1]))
    await shop.ask("эсептеп бериңиз", reply="Азыр эсептейм", language="ky", change={})
    assert shop.sent[0] == "Азыр эсептейм" and shop.sent[1].startswith("KY Готово!")
    assert (await visits.last_said(shop.pool, CHAT)).startswith("Готово!")
    assert not any(text.startswith("KY") for text in await shop.staff())
    # The client quotes our translated message, the rules look at its Russian original.
    assert (await postgres.original_text(shop.pool, CHAT, shop.sent[1])).startswith("Готово!")
    when = _workday(2)
    await shop.pool.execute("INSERT INTO measurements(client_chat_id, scheduled_time, status, address) "
                            "VALUES ($1,$2,'confirmed','Манаса 1')", CHAT, when)
    question = visits.cancel_question({"scheduled_time": when})
    await shop.ask("келбей эле коюңуз", reply=f"Түшүндүм. {question}", language="ky")
    assert shop.sent[-1] == f"Түшүндүм. KY {question}"
    await shop.ask("ооба")
    assert await shop.pool.fetchval("SELECT status FROM measurements") == "cancelled"


async def test_two_voice_messages_get_one_answer(shop, monkeypatch):
    from src.engine import voice

    monkeypatch.setattr(voice, "words", AsyncMock(side_effect=["Нужна перегородка", "Три на два семьдесят"]))
    first = await shop.chat.arrive("голосовое", msg_type="voice", media_path="a.ogg")
    await shop.chat.arrive("голосовое", msg_type="voice", media_path="b.ogg")
    await shop.chat.handle(first.model_copy(update={"media_path": "a.ogg"}))
    prompt = shop.chat.model.await_args.args[0]
    assert f"{voice.MARK}\nНужна перегородка\n{voice.MARK}\nТри на два семьдесят" in prompt
    assert shop.sent == ["Ответ"]
    voice.words.side_effect = RuntimeError
    await shop.chat.handle((await shop.chat.arrive("голосовое", msg_type="voice")).model_copy(update={"media_path": "c.ogg"}))
    assert "Не получилось расслышать" in shop.sent[-1]


CORNER = {"shape": "Г-образная", "shape_side": "right", "width_a": 3, "width_b": 2, "rows_front": 1,
          "cols_front": 3, "rows_side": 1, "cols_side": 2, "add_handle": False, "handle_sections": None}


async def test_a_corner_is_never_closed_without_the_word_of_the_client(shop):
    """28 December: nobody spoke about a door, the bot decided «без двери» and drew a glass box that nobody can enter."""
    await shop.ask("на твоё усмотрение", change={**CORNER, "partition_type": "fixed"})
    assert await shop.orders() == [] and "проходить внутрь" in shop.sent[-1]
    actions_applier.render_partition.assert_not_awaited()

    await shop.ask("без двери, рядом есть проход", change={**CORNER, "partition_type": "fixed", "no_door": True})
    order = (await shop.orders())[0]
    assert order["details_json"]["partition_type"] == "fixed" and "no_door" not in order["details_json"]
    # He has said it once. The next change is not the time to ask again.
    await shop.ask("сделайте стекло серым", change={**CORNER, "partition_type": "fixed", "glass_type": "2"})
    assert (await shop.orders())[0]["details_json"]["glass_type"] == "2" and "проходить" not in shop.sent[-1]


async def test_the_word_is_kept_when_the_model_writes_it_only_into_the_calculation(shop):
    screen = {**DESIGN, "partition_type": "fixed", "add_handle": False, "handle_sections": None}
    patch = {"mode": "rendering", "step": "confirm", "collected_params": screen}
    await shop.ask("глухую, без двери", render_partition={**screen, "no_door": True}, state_patch=patch)
    assert len(await shop.orders()) == 1
    grey = {**screen, "glass_type": "2"}
    await shop.ask("сделайте серое", render_partition=grey, state_patch={**patch, "collected_params": grey})
    assert (await shop.orders())[0]["details_json"]["glass_type"] == "2" and "проходить" not in shop.sent[-1]


async def test_no_door_of_a_straight_screen_says_nothing_about_a_corner(shop):
    await shop.ask("глухую, без двери", change={"partition_type": "fixed", "no_door": True})
    assert len(await shop.orders()) == 1
    # The model repeats the old word, and the picture has its own words about a door.
    corner = {**CORNER, "partition_type": "fixed", "no_door": True}
    await shop.ask("а давайте угловую, боковая 2 метра справа", change=corner)
    order = (await shop.orders())[0]
    assert order["details_json"]["shape"] == "Прямая" and "проходить внутрь" in shop.sent[-1]
    await shop.ask("дверь не нужна", change=corner)
    assert (await shop.orders())[0]["details_json"]["shape"] == "Г-образная"
    # With a door the old word is gone, so it does not come back with the next partition without one.
    await shop.ask("нет, давайте раздвижную", change={**CORNER, "partition_type": "sliding_2"})
    known = (await postgres.get_conversation_state(shop.pool, CHAT))["collected_params"]
    assert (await shop.orders())[0]["details_json"]["partition_type"] == "sliding_2" and "no_door" not in known


async def test_a_variant_without_a_door_comes_back_without_a_question(shop):
    screen = {"partition_type": "fixed", "add_handle": False, "handle_sections": None}
    await shop.ask("глухую, без двери", change={**screen, "no_door": True})
    await shop.ask("а если с раздвижной?", change={})
    past = await dialogue.past(shop.pool, CHAT)
    values = json.loads(re.search(r"передай ({.*})", past).group(1))
    assert values["partition_type"] == "fixed" and values["no_door"] is True
    await shop.ask("верните первый вариант", change={**screen, **values})
    assert (await shop.orders())[0]["details_json"]["partition_type"] == "fixed" and "проходить" not in shop.sent[-1]
    # Also to another shape: the variant itself is the word of the client.
    await shop.ask("давайте угол с дверью", change={**CORNER, "partition_type": "sliding_2"})
    await shop.ask("нет, верните как было", change={**screen, "no_door": True})
    assert (await shop.orders())[0]["details_json"]["shape"] == "Прямая" and "проходить" not in shop.sent[-1]


async def test_a_drawn_order_from_before_the_question_is_left_in_peace(shop):
    screen = {"partition_type": "fixed", "add_handle": False, "handle_sections": None}
    await shop.ask("глухую, без двери", change={**screen, "no_door": True})
    await shop.pool.execute("UPDATE conversation_state SET collected_params = collected_params - 'no_door' WHERE chat_id=$1", CHAT)
    await shop.ask("спасибо", reply="Пожалуйста", change=screen)
    assert shop.sent[-1] == "Пожалуйста"
    # A change is a new calculation, and nobody knows whether the client wanted it without a door.
    await shop.ask("сделайте серое", change={**screen, "glass_type": "2"})
    assert "проходить внутрь" in shop.sent[-1]


async def test_a_short_no_answers_the_question_about_the_door(shop):
    await shop.ask("глухую, без двери", change={"partition_type": "fixed", "no_door": True})
    # The model asks by itself and does not save the new shape yet.
    await shop.ask("а если углом, боковая 2 метра?", reply="Можно. Дверь там нужна?")
    await shop.ask("нет, не нужна", render_partition={**DESIGN, **CORNER, "partition_type": "fixed", "no_door": True})
    assert (await shop.orders())[0]["details_json"]["shape"] == "Г-образная"


async def test_nobody_is_walled_in_by_i_do_not_know(shop):
    corner = {**DESIGN, **CORNER, "partition_type": "fixed"}
    await shop.ask("посчитайте угловую", change={**CORNER, "partition_type": "fixed"})
    assert "проходить внутрь" in shop.sent[-1]
    await shop.ask("не знаю", render_partition={**corner, "no_door": True})
    assert await shop.orders() == []
    await shop.ask("ну давайте раздвижную", change={**CORNER, "partition_type": "sliding_2"})
    known = (await postgres.get_conversation_state(shop.pool, CHAT))["collected_params"]
    assert (await shop.orders())[0]["details_json"]["partition_type"] == "sliding_2" and "no_door" not in known


async def test_no_door_without_a_type_is_never_a_sliding_one(shop):
    corner = {key: value for key, value in {**DESIGN, **CORNER}.items() if key != "partition_type"}
    await shop.ask("посчитайте угловую", change={**CORNER, "partition_type": "fixed"})
    await shop.ask("без двери", render_partition={**corner, "no_door": True})
    assert (await shop.orders())[0]["details_json"]["partition_type"] == "fixed"
    # A drawn order keeps its type, whatever is asked in between.
    await shop.pool.execute("UPDATE conversation_state SET collected_params = collected_params - 'no_door' WHERE chat_id=$1", CHAT)
    await shop.ask("спасибо", render_partition={**corner, "partition_type": "fixed"})
    await shop.ask("сделайте серое", render_partition={"glass_type": "2"})
    assert "проходить внутрь" in shop.sent[-1] and (await shop.orders())[0]["details_json"]["partition_type"] == "fixed"


async def test_a_second_partition_needs_its_own_word(shop):
    await shop.ask("глухую, без двери", change={"partition_type": "fixed", "no_door": True})
    corner = {**DESIGN, **CORNER, "partition_type": "fixed", "no_door": True}
    state = {"mode": "collecting", "step": "confirm", "collected_params": corner}
    await shop.ask("нужна ещё одна, угловая, 3 на 2 метра", another_partition=True, render_partition=corner, state_patch=state)
    assert len(await shop.orders()) == 1 and "проходить внутрь" in shop.sent[-1]
    await shop.ask("тоже без двери", render_partition={**corner, "no_door": None})
    assert len(await shop.orders()) == 2, "the client has said it, the model forgot to write it"


async def test_the_word_about_a_second_partition_is_not_lost(shop):
    await shop.ask("глухую, без двери", change={"partition_type": "fixed", "no_door": True})
    same = {**DESIGN, "partition_type": "fixed", "no_door": True}
    await shop.ask("нужна ещё одна, тоже без двери", reply="Такую же?", another_partition=True,
                   state_patch={"mode": "collecting", "step": "confirm", "collected_params": same})
    known = (await postgres.get_conversation_state(shop.pool, CHAT))["collected_params"]
    assert known["partition_type"] == "fixed" and known["no_door"] is True


async def test_the_same_question_is_not_repeated_when_the_model_saves_nothing(shop):
    await shop.ask("глухую, без двери", change={"partition_type": "fixed", "no_door": True})
    corner = {**DESIGN, **CORNER, "partition_type": "fixed", "no_door": True}
    await shop.ask("а сделайте угловую", render_partition=corner)
    assert "проходить внутрь" in shop.sent[-1]
    await shop.ask("у нас с другой стороны открыто", render_partition=corner)
    assert (await shop.orders())[0]["details_json"]["shape"] == "Г-образная"


async def test_an_order_this_conversation_is_not_about_stays_as_it_is(shop):
    await shop.ask("посчитайте", change={})
    await shop.ask("нужна ещё одна, 2 метра", another_partition=True, change={"width_a": 2})
    first = (await shop.orders())[0]
    # The second one is given up. What comes next is new, the first one was not mentioned.
    await shop.ask("эту отмените", cancel_order=True)
    await shop.ask("хочу новую, 4 метра", change={"width_a": 4})
    old, cancelled, new = await shop.orders()
    assert dict(old) == dict(first), "a new partition has replaced an order that nobody spoke about"
    assert cancelled["status"] == "cancelled" and new["details_json"]["width_a"] == 4
    assert "Готово! Расчёт здесь" in shop.sent[-1]
    # «Отмените» twice is still about one order.
    await shop.ask("отмените", cancel_order=True)
    await shop.ask("да, отмените", cancel_order=True)
    assert [row["status"] for row in await shop.orders()] == ["new", "cancelled", "cancelled"]


async def test_an_order_closed_by_the_owner_does_not_lead_to_an_older_one(shop):
    await shop.ask("посчитайте", change={})
    await shop.ask("нужна ещё одна, 2 метра", another_partition=True, change={"width_a": 2})
    first, second = await shop.orders()
    await postgres.update_order_status(shop.pool, second["request_id"], "cancelled")
    await shop.ask("сделайте серое", change={"width_a": 2, "glass_type": "2"})
    rows = await shop.orders()
    assert dict(rows[0]) == dict(first) and len(rows) == 3 and rows[2]["details_json"]["glass_type"] == "2"


async def test_an_outdated_calculation_is_renewed_in_the_same_order(shop):
    await shop.ask("посчитайте", change={})
    await shop.pool.execute("UPDATE orders SET price = jsonb_set(price, '{total_price}', '1')")
    await shop.ask("а сколько сейчас?")
    known = (await postgres.get_conversation_state(shop.pool, CHAT))["collected_params"]
    assert "_rendered_order_id" not in known and known["_last_order_id"]
    await shop.ask("да, посчитайте заново", change={})
    [order] = await shop.orders()
    assert len(order["versions"]) == 1 and "по той же ссылке" in shop.sent[-1]
    # «Ещё одну» is another order, also when the first price is out of date.
    await shop.pool.execute("UPDATE orders SET price = jsonb_set(price, '{total_price}', '1')")
    await shop.ask("нужна ещё одна, 2 метра", another_partition=True, change={"width_a": 2})
    rows = await shop.orders()
    assert len(rows) == 2 and rows[0]["details_json"]["width_a"] == 3


async def test_giving_up_an_outdated_order_cancels_it(shop):
    await shop.ask("посчитайте", change={})
    await shop.pool.execute("UPDATE orders SET price = jsonb_set(price, '{total_price}', '1')")
    await shop.ask("а сколько сейчас?", state_patch={"mode": "collecting", "step": "confirm", "collected_params": {"width_a": 3}})
    await shop.ask("тогда отмените", cancel_order=True)
    assert [row["status"] for row in await shop.orders()] == ["cancelled"]


async def test_giving_up_the_second_partition_keeps_the_first(shop):
    await shop.ask("посчитайте", change={})
    first = (await shop.orders())[0]
    await shop.ask("нужна ещё одна", reply="Какая ширина?", another_partition=True,
                   state_patch={"mode": "collecting", "step": "dims", "collected_params": {"object_type": "Спальня"}})
    await shop.ask("а нет, вторую не надо, отмените", cancel_order=True)
    assert [dict(row) for row in await shop.orders()] == [dict(first)]
    # What follows is about the first one again.
    await shop.ask("сделайте серое", change={"glass_type": "2"})
    [order] = await shop.orders()
    assert order["request_id"] == first["request_id"] and len(order["versions"]) == 1


async def _second(shop):
    await shop.ask("нужна ещё одна, бронза", reply="Какая ширина?", another_partition=True, state_patch={
        "mode": "collecting", "step": "dims", "collected_params": {"glass_type": "3"}})


async def _book(shop, order, **patch):
    day = f"{_workday(2):%Y-%m-%d}"
    await postgres.insert_outbound_event(shop.pool, CHAT, "Записать вас на замер?", channel="whatsapp", external_chat_id=str(CHAT))
    params = {"measurement_date": day, "measurement_time": "17:00", "measurement_name": "Айбек",
              "measurement_phone": f"+{CHAT}", "measurement_address": "Манаса 1"}
    await shop.ask("давайте в 17:00", schedule_measurement={
        "date": day, "time": "17:00", "client_name": "Айбек", "phone": f"+{CHAT}", "address": "Манаса 1"},
        state_patch={"mode": "scheduling", "step": "measurement", "collected_params": params} | patch)
    visit = await shop.pool.fetchrow("SELECT * FROM measurements ORDER BY id DESC LIMIT 1")
    assert visit and visit["order_request_id"] == order, shop.sent[-1]
    return visit


async def test_giving_up_everything_while_a_second_partition_is_described(shop):
    await shop.ask("посчитайте", change={})
    await _second(shop)
    await shop.ask("передумал, ничего не нужно", cancel_order="all")
    assert [row["status"] for row in await shop.orders()] == ["cancelled"]
    assert (await postgres.get_conversation_state(shop.pool, CHAT))["collected_params"] == {}


@pytest.mark.parametrize("command", ["/cancel", "/reset"])
async def test_a_command_gives_up_the_drawn_order_too(shop, command):
    await shop.ask("посчитайте", change={})
    await _second(shop)
    await shop.chat.handle(await shop.chat.arrive(command, msg_type="command"))
    assert [row["status"] for row in await shop.orders()] == ["cancelled"]


async def test_the_size_found_at_the_visit_goes_into_the_same_order(shop):
    await shop.ask("посчитайте", change={})
    first = (await shop.orders())[0]["request_id"]
    await shop.pool.execute("UPDATE orders SET status='confirmed'")
    visit = await _book(shop, first)
    for status in ("confirmed", "completed"):
        await visits.decide(shop.pool, visit["id"], status)
    known = (await postgres.get_conversation_state(shop.pool, CHAT))["collected_params"]
    assert "_rendered_order_id" not in known and known["_last_order_id"] == first
    await shop.ask("мастер намерил 2,9, поменяйте ширину", change={"width_a": 2.9})
    [order] = await shop.orders()
    assert order["details_json"]["width_a"] == 2.9 and len(order["versions"]) == 1
    assert "Вы его уже согласовали" in (await shop.staff())[-1]


async def test_a_visit_for_the_first_order_says_nothing_about_the_second(shop):
    await shop.ask("посчитайте", change={})
    first = (await shop.orders())[0]["request_id"]
    await _second(shop)
    visit = await _book(shop, first)
    assert "бронза" not in (visit["notes"] or "") + "".join(await shop.staff())
    # The second one is not wanted: this is no question about the visit.
    await shop.ask("вторую не надо", reply="Хорошо, остаётся первая.", cancel_order=True)
    assert shop.sent[-1] == "Хорошо, остаётся первая."
    assert await shop.pool.fetchval("SELECT status FROM measurements") == "scheduled" and len(await shop.orders()) == 1


async def test_the_visit_of_the_first_order_does_not_close_the_second(shop):
    await shop.ask("посчитайте", change={})
    visit = await _book(shop, (await shop.orders())[0]["request_id"])
    await shop.ask("нужна ещё одна, 2 метра", another_partition=True, change={"width_a": 2})
    second = (await shop.orders())[1]["request_id"]
    for status in ("confirmed", "completed"):
        await visits.decide(shop.pool, visit["id"], status)
    known = (await postgres.get_conversation_state(shop.pool, CHAT))["collected_params"]
    assert known["_rendered_order_id"] == second
    await shop.ask("вторую сделайте серой", change={"width_a": 2, "glass_type": "2"})
    rows = await shop.orders()
    assert len(rows) == 2 and rows[1]["details_json"]["glass_type"] == "2"


async def test_the_agreed_visit_is_booked_after_a_talk_about_a_second_partition(shop):
    await shop.ask("посчитайте", change={})
    first = (await shop.orders())[0]["request_id"]
    await postgres.insert_outbound_event(shop.pool, CHAT, "Записать вас на замер?", channel="whatsapp", external_chat_id=str(CHAT))
    await shop.ask("да, хочу замер", reply="На какой день?", visit_agreed=True)
    await _second(shop)
    await shop.ask("а нет, вторую не надо", reply="Хорошо", cancel_order=True)
    await _book(shop, first, mode="collecting")


async def test_moving_the_visit_and_one_more_partition_in_one_message(shop):
    await shop.ask("посчитайте", change={})
    visit = await _book(shop, (await shop.orders())[0]["request_id"])
    await shop.pool.execute("UPDATE orders SET status='confirmed'")
    await shop.ask("нужна ещё одна, 2 метра, а замер давайте в 15:00", another_partition=True, change={"width_a": 2},
                   update_measurement={"measurement_id": visit["id"], "date": f"{_workday(2):%Y-%m-%d}", "time": "15:00"})
    first, second = await shop.orders()
    await shop.ask("спасибо", state_patch={"mode": "collecting", "step": "confirm", "collected_params": {}})
    await shop.ask("вторую сделайте серой", change={"width_a": 2, "glass_type": "2"})
    rows = await shop.orders()
    assert len(rows) == 2 and dict(rows[0]) == dict(first) and rows[1]["details_json"]["glass_type"] == "2"


async def test_a_second_calculation_that_failed_does_not_touch_the_first_order(shop, monkeypatch):
    await shop.ask("посчитайте", change={})
    first = (await shop.orders())[0]
    draw = actions_applier.render_partition
    monkeypatch.setattr(actions_applier, "render_partition", AsyncMock(side_effect=ValueError("Не получилось. Повторим?")))
    await shop.ask("нужна ещё одна, 2 метра", another_partition=True, change={"width_a": 2})
    assert shop.sent[-1] == "Не получилось. Повторим?"
    monkeypatch.setattr(actions_applier, "render_partition", draw)
    await shop.ask("давайте", change={"width_a": 2})
    rows = await shop.orders()
    assert len(rows) == 2 and dict(rows[0]) == dict(first), "the answer to a question went into the first order"

    monkeypatch.setattr(actions_applier, "render_partition", AsyncMock(side_effect=ValueError("Не получилось. Повторим?")))
    await shop.ask("и третья, 1 метр", another_partition=True, change={"width_a": 1})
    await shop.ask("нет, тогда не надо", cancel_order=True)
    assert [row["status"] for row in await shop.orders()] == ["new", "new"]


async def test_the_first_order_is_known_again_after_the_second_is_given_up(shop):
    office = {"place": "office", "object_type": "Переговорная"}
    await shop.ask("посчитайте", render_partition={**DESIGN, **office},
                   state_patch={"mode": "rendering", "step": "confirm", "collected_params": {**DESIGN, **office}})
    first = (await shop.orders())[0]["request_id"]
    await _second(shop)
    await shop.ask("а нет, вторую не надо", cancel_order=True)
    known = (await postgres.get_conversation_state(shop.pool, CHAT))["collected_params"]
    assert (known["place"], known["width_a"], known["glass_type"], known["object_type"]) == ("office", 3, "1", "Переговорная")
    await shop.ask("сделайте стекло серым", render_partition={"glass_type": "2"}, state_patch={
        "mode": "collecting", "step": "confirm", "collected_params": {"place": "office", "glass_type": "2"}})
    [order] = await shop.orders()
    assert order["request_id"] == first and order["details_json"]["glass_type"] == "2"
    # Both wishes in one message.
    await _second(shop)
    await shop.ask("вторую не надо, а первую верните с прозрачным", cancel_order=True, render_partition={"glass_type": "1"})
    [order] = await shop.orders()
    assert order["details_json"]["glass_type"] == "1" and len(order["versions"]) == 2


async def test_an_order_without_its_picture_task_is_not_left_behind(shop, monkeypatch):
    add = photo_jobs.add
    monkeypatch.setattr(photo_jobs, "add", AsyncMock(side_effect=ValueError("Не получилось. Повторим?")))
    await shop.ask("посчитайте", change={})
    assert await shop.orders() == []
    monkeypatch.setattr(photo_jobs, "add", add)
    await shop.ask("давайте", change={})
    assert len(await shop.orders()) == 1 and "Готово! Расчёт здесь" in shop.sent[-1]


async def test_a_change_after_booking_stays_in_the_order_of_the_visit(shop):
    await shop.ask("посчитайте", change={})
    visit = await _book(shop, (await shop.orders())[0]["request_id"])
    await shop.ask("давайте всё-таки серое", change={"glass_type": "2"})
    [order] = await shop.orders()
    assert (order["status"], order["details_json"]["glass_type"]) == ("scheduled", "2")
    assert "Клиент изменил заказ" in (await shop.staff())[-1]
    # After the visit the same: the master may have found another size.
    for status in ("confirmed", "completed"):
        await visits.decide(shop.pool, visit["id"], status)
    await shop.ask("мастер намерил 2,9", change={"glass_type": "2", "width_a": 2.9})
    [order] = await shop.orders()
    assert order["details_json"]["width_a"] == 2.9


async def test_an_agreed_order_is_cancelled_by_the_master_only(shop):
    await shop.ask("посчитайте", change={})
    await shop.pool.execute("UPDATE orders SET status='confirmed'")
    await shop.ask("отмените заказ", reply="Хорошо, отменил.", cancel_order=True)
    [order] = await shop.orders()
    assert order["status"] == "confirmed" and "передал вашу просьбу" in shop.sent[-1]
    assert f"Просит отменить заказ {order['request_id'].split('-')[0]}" in (await shop.staff())[-1]
    known = (await postgres.get_conversation_state(shop.pool, CHAT))["collected_params"]
    assert known["_rendered_order_id"] == order["request_id"]


async def test_a_calculation_that_was_not_written_down_is_found_again(shop, monkeypatch):
    save = postgres.upsert_conversation_state
    monkeypatch.setattr(postgres, "upsert_conversation_state", AsyncMock(side_effect=ValueError("Не получилось. Повторим?")))
    await shop.ask("посчитайте", change={})
    monkeypatch.setattr(postgres, "upsert_conversation_state", save)
    await shop.ask("посчитайте с серым", change={"glass_type": "2"})
    [order] = await shop.orders()
    assert order["details_json"]["glass_type"] == "2"


async def test_the_list_of_orders_tells_which_picture_is_being_drawn(shop, tmp_path):
    await shop.ask("посчитайте", change={})
    order = (await shop.orders())[0]["request_id"]

    async def drawing():
        return (await postgres.list_orders(shop.pool))[0]["drawing"]

    assert await drawing() is True
    job = await photo_jobs.claim(shop.pool)
    assert await drawing() is True
    assert await photo_jobs.complete(shop.pool, order, job["attempt"], f"{tmp_path}/photo_1.jpg")
    assert await drawing() is False
    await shop.pool.execute("UPDATE photo_jobs SET status='pending', created_at=now() - interval '2 days'")
    assert await drawing() is False, "after a day nobody draws it any more"
