"""The bot talks like a person: plain answers work and messages stay short."""
import json
import re
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from src.config import settings
from src.db import postgres
from src.engine import visit_decisions as visits
from src.engine.business import VISIT_OFFER, quote_text
from src.engine.plain_words import agrees_to_time, ask_missing, may_agree, may_mean_yes, says_no, says_yes, wants_visit
from src.llm.prompt_builder import build_prompt, whatsapp_rules
from src.models import Job
from src.queue import worker


@pytest.mark.parametrize("text, yes, no", [
    ("да", True, False), ("Да, спасибо!", True, False), ("👍🏻", True, False), ("+", True, False),
    ("ооба", True, False), ("Ok", True, False), ("нет", False, True), ("нет, не надо", False, True),
    ("да нет", False, True), ("не отменяйте", False, True), ("да, но в 11", False, False),
    ("можно?", False, False), ("Да, и поменяйте стекло на серое", False, False), ("Здравствуйте", False, False),
    ("", False, False),
])
def test_plain_yes_and_no(text, yes, no):
    assert (says_yes(text), says_no(text)) == (yes, no)


OFFER = VISIT_OFFER


@pytest.mark.parametrize("text, asked, agreed", [
    ("хочу замер", "", True), ("Когда мастер может приехать?", "", True), ("запишите меня на завтра", "", True),
    ("өлчөө керек", "", True), ("I want to book a visit", "", True),
    ("да", OFFER, True), ("завтра после обеда", OFFER, True), ("в 15", OFFER, True), ("24 декабря", OFFER, True),
    ("да", "Показать в 3D и посчитать?", False), ("да", "Отменить замер 24 декабря в 10:00?", False),
    ("сколько стоит замер?", OFFER, False), ("замер пока не нужен", OFFER, False),
    ("рисовать не надо, и так понятно. давайте замер в субботу после обеда, адрес тот же", "Показать в 3D?", True),
    ("а пораньше, в полдесятого, свободно? если да, запишите", OFFER, True), ("запишите", OFFER, True),
    ("в половине третьего", OFFER, True), ("запишите в полдесятого", "Хорошо.", True), ("запишите мой номер", "Хорошо.", False),
    ("да, в два норм", OFFER, True), ("👍", OFFER, True), ("не против, к трём подойдёт", OFFER, True), ("норм", OFFER, True),
    ("не рисуйте", OFFER, False), ("картинку не надо, замер тоже не нужен", OFFER, False), ("давайте потом", OFFER, False),
    ("а можно в 3 створки?", OFFER, False), ("высота 2.70", OFFER, False), ("размер 3 на 2,5", "", False),
])
def test_consent_to_a_visit(text, asked, agreed):
    assert wants_visit(text, asked) is agreed


@pytest.mark.parametrize("text, asked, possible", [
    ("валяйте, жду", OFFER, True), ("тогда ближе к вечеру", OFFER, True), ("валяйте", "Показать в 3D?", False),
    ("свободно у вас? давайте тогда", OFFER, True), ("не, пока подумаю", OFFER, False), ("а сколько ждать заказ?", OFFER, False), ("валяйте", "Хорошо.", False),
])
def test_model_may_read_a_consent_only_after_our_offer(text, asked, possible):
    assert not wants_visit(text, asked) or possible
    assert may_agree(text, asked) is possible


@pytest.mark.parametrize("text, agrees", [
    ("ну ок, в 4 тоже нормально", True), ("в 16:00 подходит", True), ("давайте в четыре", True), ("в 4", True),
    ("да, в субботу в 16", True), ("26 декабря в 4 часа дня хорошо", True), ("к четырем норм", True),
    ("в 4:30 подходит", False), ("давайте в 5", False), ("в 14 лучше", False), ("не в 4", False), ("в пятницу в 4", False),
    ("27 декабря в 4", False), ("а в 4 точно?", False), ("давайте 25 в 4", False), ("завтра в 4", False),
])
def test_consent_that_names_the_proposed_time(text, agrees):
    assert agrees_to_time(text, datetime(2026, 12, 26, 16, 0)) is agrees


def test_proposed_time_with_minutes_and_around_noon():
    assert agrees_to_time("в 12 хорошо", datetime(2026, 12, 26, 12, 0))
    assert agrees_to_time("в час удобно", datetime(2026, 12, 26, 13, 0))
    assert not agrees_to_time("в два удобно", datetime(2026, 12, 26, 13, 0))
    assert agrees_to_time("в 4:30 ок", datetime(2026, 12, 26, 16, 30))
    assert not agrees_to_time("в 4 ок", datetime(2026, 12, 26, 16, 30))


@pytest.mark.parametrize("text, possible", [
    ("валяйте, я как раз дома", True), ("не против", True), ("не смогу", False), ("подумаю", False), ("а почему?", False), ("", False),
])
def test_model_reads_a_consent_only_without_doubts(text, possible):
    assert may_mean_yes(text) is possible


def test_master_learns_what_changed_after_the_drawing():
    from src.engine.business import changed_wishes, describe

    order = {"details_json": {"place": "bathroom", "partition_type": "sliding_2", "shape": "Г-образная", "width_a": 1.1,
                              "width_b": 0.9, "height": 2.0, "glass_type": "1", "frame_color": "1",
                              "matting": "matting_stripes", "matting_style": "fade"},
             "price": {"materials": {"glass_1": {"name": "Прозрачное"}, "frame_1": {"name": "Чёрный матовый"}}}}
    names = {"glass_1": {"name": "Прозрачное"}, "glass_2": {"name": "Серое"}, "frame_1": {"name": "Чёрный матовый"}}
    assert describe(order) == ("Душевая раздвижная, стены 1,1 и 0,9 м, высота 2 м, прозрачное, чёрный матовый, "
                               "матовая полоса с переходом")
    same = {**order["details_json"], "height": "2", "glass_type": 1}
    assert changed_wishes(order, same, names) == changed_wishes(order, {}, names) == ""
    assert changed_wishes(order, {**same, "matting_style": None}, names) == ""
    assert changed_wishes(order, {**same, "glass_type": "2", "height": 2.1, "matting": "none"}, names) == (
        "стекло серое, без матировки, высота 2,1 м")
    assert changed_wishes(order, {"partition_type": "swing", "matting": "matting_stripes", "matting_style": "band"}, names) == (
        "широкая матовая полоса, душевая с распашной дверью")


def test_quote_reads_like_a_message():
    price = {"total_price": 1215.5, "currency": "USD", "usd_kgs": 87.45, "total_kgs": 106295.48, "details": {
        "area_sq_m": 8.1, "base_rate_per_sqm": 150, "base_price": 1215, "matting": "matting_stripes",
        "matting_price": 97.2, "handle_price": 80, "volume_discount": 73.0}}
    text = quote_text("Раздвижная, 2 створки", price, "https://x/o/1")
    assert "https://x/o/1" in text
    assert "Раздвижная, 2 створки, 8,1 м². Предварительно выходит 1 215,5 $, это 106 295 сом." in text
    assert "Сюда входит: 8,1 м² по 150 $, матовые полосы 97,2 $, ручка 80 $. Скидка за объём 73 $ уже учтена." in text
    # A «да» to this very message starts the booking.
    assert wants_visit("да", text)
    simple = quote_text("Раздвижная, 2 створки", {"total_price": 780, "details": {
        "area_sq_m": 6, "base_rate_per_sqm": 130}}, "")
    assert "выходит 780 $.\n" in simple and "Сюда входит" not in simple and "сом" not in simple
    later = quote_text("Душевая", {"on_request": True, "total_price": None, "details": {"area_sq_m": 3.1}}, "")
    assert "цену мастер назовёт после замера" in later and "None" not in later


def test_question_under_the_quote_knows_the_named_time():
    day = datetime.now() + timedelta(days=2)
    params = {"measurement_date": f"{day:%Y-%m-%d}", "measurement_time": "15:00"}
    question = worker._quote_question(params)
    assert re.fullmatch(rf"Записать вас на замер {day.day} \w+ в 15:00\?", question)
    assert question in quote_text("Душевая", {"on_request": True}, "", question) and wants_visit("да", question)
    for other in ({}, {**params, "measurement_date": "2020-01-01"}, {**params, "measurement_time": "после обеда"}):
        assert worker._quote_question(other) == VISIT_OFFER
    assert not wants_visit("да", worker._quote_question({**params, "_measurement_id": 1}))


def test_missing_things_are_asked_one_at_a_time():
    assert ask_missing(["height", "glass_type"]) == "Какая нужна высота?"
    assert "перемычками" in ask_missing(["rows", "cols"])


def test_prompt_asks_for_short_speech_and_knows_the_moment():
    prompt = build_prompt("привет", None, None, [])
    assert "Рендерить?" not in prompt.replace("рендерить?", "") and "до 35 слов" in prompt
    now = datetime(2026, 12, 23, 14, 5)
    assert "среда, 2026-12-23 14:05" in whatsapp_rules(None, 996, now)
    assert "только после расчёта" in whatsapp_rules({"collected_params": {}}, 996, now)
    params = {"_rendered_order_id": "a"}
    assert "«Записать вас на замер?»" in whatsapp_rules({"collected_params": params}, 996, now)
    agreed = whatsapp_rules({"collected_params": {**params, "_visit_consent": "a"}}, 996, now)
    assert "measurement_phone = +996" in agreed
    booked = whatsapp_rules({"collected_params": params}, 996, now, "У клиента записан замер")
    assert "У клиента записан замер" in booked and "Записать вас" not in booked


async def test_yes_answers_only_the_question_on_the_screen(monkeypatch):
    now = datetime.now(UTC)
    visit = {"id": 3, "status": "confirmed", "scheduled_time": now + timedelta(days=1),
             "pending_reschedule_at": now + timedelta(days=2)}
    pool = AsyncMock()
    pool.fetch.return_value = [visit]

    async def answer(said, text):
        pool.fetchval.return_value = said
        return visits.as_command(await visits.open_question(pool, 88), text)

    ask_cancel, ask_move = visits.cancel_question(visit), visits.move_question(visit)
    assert await answer("Жаль. " + ask_cancel, "да") == visits.cancellation(visit)
    assert await answer(ask_cancel, "Да, отмените") == visits.cancellation(visit)
    # «не отменяйте» must not look like a request to cancel.
    assert await visits.client_change(pool, 88, await answer(ask_cancel, "нет, не отменяйте")) is None
    assert await answer("Мастер предлагает. " + ask_move, "подходит") == visits.acceptance(visit)
    assert await answer(ask_move, "нет") == visits.rejection(visit)
    for said in ("Показать в 3D?", ask_cancel + " Напишите.", "Отменить замер 1 января в 10:00?", None):
        assert await answer(said, "да") == "да"
    assert await answer(ask_move, "какая цена?") == "какая цена?"
    assert await answer(ask_cancel, "ну да, отменяйте") == visits.cancellation(visit)


def test_master_prompt_knows_the_request_and_the_day():
    from src.llm.manager_prompt_builder import build_manager_prompt

    ask = "Клиент просит перенести замер №2 с 24 декабря в 11:00 на 25 декабря в 15:00."
    prompt = build_manager_prompt("да, смогу", [], ask)
    assert ask in prompt and f"{datetime.now():%Y-%m}" in prompt
    assert "ПОСЛЕДНИМ" not in build_manager_prompt("да", [])


async def test_long_message_with_a_word_about_refusal_goes_to_the_model():
    pool = AsyncMock()
    assert await visits.client_change(
        pool, 88, "Я не смогу сейчас сказать точную ширину, замерю вечером и напишу") is None
    pool.fetch.assert_not_awaited()


# --- Whole dialogue with a real database -------------------------------------------------

CHAT = 70000000003


@pytest.fixture
async def chat(reset_integration_db, pg_pool_integration, redis_client_integration, monkeypatch):
    from src.bot import waha
    from src.llm import live_catalog

    for key, value in {"waha_url": "http://waha:3000", "waha_api_key": "x", "manager_whatsapp_numbers": "70000000002",
                       "timezone": "Asia/Bishkek", "message_pause_seconds": 0.01, "manual_confirmation": True}.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(waha, "audience_includes", lambda phone: True)
    monkeypatch.setattr(live_catalog, "_catalog_text", AsyncMock(return_value="каталог"))
    sent = []
    sender = AsyncMock(channel="whatsapp")
    sender.send_message.side_effect = lambda token, phone, text, **rest: sent.append(text) or "m"
    monkeypatch.setattr(worker, "whatsapp_sender", sender)
    model = AsyncMock(return_value='{"reply_text": "Ответ", "actions": null}')
    monkeypatch.setattr(worker, "call_llm", model)
    pool = pg_pool_integration
    await postgres.create_client(pool, CHAT, "Тест", "")
    counter = iter(range(1, 100))

    async def arrive(text, **payload):
        uid = next(counter)
        await postgres.mark_external_update_received(pool, "whatsapp", f"e{uid}", uid)
        await postgres.insert_inbound_event(pool, uid, CHAT, CHAT, text, {"msg_type": "text", **payload},
                                            channel="whatsapp", external_message_id=f"e{uid}",
                                            media_path=payload.get("media_path"))
        return Job(update_id=uid, chat_id=CHAT, user_id=CHAT, text=text, channel="whatsapp",
                   external_message_id=f"e{uid}", msg_type=payload.get("msg_type", "text"))

    async def handle(job):
        await worker.process_client_job(job, pool, redis_client_integration)

    return type("Chat", (), dict(pool=pool, sent=sent, model=model, arrive=staticmethod(arrive),
                                 handle=staticmethod(handle), sender=sender))


@pytest.mark.integration
async def test_messages_sent_in_a_row_get_one_answer(chat):
    jobs = [await chat.arrive(text) for text in ("Здравствуйте", "нужна перегородка", "3 на 2,7")]
    command = await chat.arrive("Отмена 5 24.12.2026 10:00")
    late = await chat.arrive("ещё вопрос")
    for job in jobs:
        await chat.handle(job)
    assert chat.sent == ["Ответ"] and chat.model.await_count == 1
    assert chat.model.await_args.args[0].count("Здравствуйте\nнужна перегородка\n3 на 2,7") == 1
    assert [await postgres.get_update_status(chat.pool, job.update_id) for job in jobs] == ["completed"] * 3
    for job in (command, late):
        assert await postgres.get_update_status(chat.pool, job.update_id) == "received"
    assert [call.args[1:] for call in chat.sender.mark_read.await_args_list] == [("e1",), ("e2", "e3")]
    assert chat.sender.send_chat_action.await_args.kwargs == {"action": "paused"}


@pytest.mark.integration
async def test_message_sent_while_the_model_thinks_gets_into_the_answer(chat):
    late = []

    async def think(prompt):
        if len(late) < 1:
            late.append(await chat.arrive("3 на 2,7"))
            return '{"reply_text": "Какой размер?", "actions": null}'
        return '{"reply_text": "Подойдут две створки", "actions": null}'

    chat.model.side_effect = think
    first = await chat.arrive("нужна перегородка")
    await chat.handle(first)
    await chat.handle(late[0])
    assert chat.sent == ["Подойдут две створки"] and chat.model.await_count == 2
    assert "нужна перегородка\n3 на 2,7" in chat.model.await_args.args[0]


@pytest.mark.integration
async def test_interrupted_answer_leaves_joined_messages_in_the_queue(chat):
    import asyncio

    first, second = await chat.arrive("Здравствуйте"), await chat.arrive("нужна душевая")
    chat.model.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await chat.handle(first)
    chat.model.side_effect = None
    await chat.handle(second)
    assert chat.sent == ["Ответ"]


@pytest.mark.integration
async def test_unreadable_model_answer_is_asked_again(chat):
    chat.model.side_effect = ["мусор", '{"reply_text": "Со второго раза", "actions": null}']
    await chat.handle(await chat.arrive("Здравствуйте"))
    assert chat.sent == ["Со второго раза"]


@pytest.mark.integration
async def test_visit_is_booked_and_cancelled_with_ordinary_words(chat, monkeypatch):
    pool = chat.pool
    monkeypatch.setattr("src.llm.actions_applier.current_quote", lambda order: True)
    monkeypatch.setattr("src.llm.live_catalog.current_quote", lambda order: True)
    monkeypatch.setattr("src.llm.actions_applier.pricing_cache.reload", AsyncMock())
    monkeypatch.setattr("src.llm.actions_applier.pricing_cache.unavailable_fields", lambda params: [])
    monkeypatch.setattr("src.llm.live_catalog.pricing_cache.unavailable_fields", lambda params: [])
    await postgres.create_order(pool, request_id="q", chat_id=CHAT, details_json={"shape": "Прямая"},
                                render_paths={}, price={"total_price": 780, "currency": "USD"})
    await postgres.upsert_conversation_state(pool, CHAT, "collecting", "confirm", {"_rendered_order_id": "q"})
    await postgres.insert_outbound_event(pool, CHAT, quote_text("Раздвижная", {"total_price": 780}, "x"),
                                         channel="whatsapp", external_chat_id=str(CHAT), idempotency_key="quote:q")
    day = datetime.now(UTC) + timedelta(days=2)
    day += timedelta(days=day.weekday() == 6 or (day + timedelta(hours=6)).weekday() == 6)
    params = {"measurement_date": day.strftime("%Y-%m-%d"), "measurement_time": "10:00", "measurement_name": "Айбек",
              "measurement_phone": f"+{CHAT}", "measurement_address": "Бишкек, Манаса 1"}
    chat.model.return_value = json.dumps({"reply_text": "Записываю", "actions": {
        "schedule_measurement": {"date": params["measurement_date"], "time": "10:00", "client_name": "Айбек",
                                 "phone": f"+{CHAT}", "address": "Бишкек, Манаса 1"},
        "state_patch": {"mode": "scheduling", "step": "measurement", "collected_params": params}}})
    await chat.handle(await chat.arrive("Да, давайте"))
    assert "Клиент согласен на замер" in chat.model.await_args.args[0]
    assert re.match(r"Записал вас на \d+ \w+ в 10:00, Бишкек, Манаса 1\. ", chat.sent[-1]), chat.sent
    calls = chat.model.await_count

    await chat.handle(await chat.arrive("Здравствуйте, хочу отменить замер"))
    assert re.search(r"перенести.* Отменить замер \d+ \w+ в 10:00\?$", chat.sent[-1])
    assert await pool.fetchval("SELECT status FROM measurements") == "scheduled"
    await chat.handle(await chat.arrive("да"))
    assert await pool.fetchval("SELECT status FROM measurements") == "cancelled"
    assert chat.model.await_count == calls
    text = await visits.last_said(pool, CHAT)
    assert text.startswith("Замер ") and "отменил" in text and "№" not in text


@pytest.mark.integration
async def test_consent_in_other_words_books_and_tells_the_master_about_new_glass(chat, monkeypatch):
    pool = chat.pool
    for name in ("src.llm.actions_applier.current_quote", "src.llm.live_catalog.current_quote"):
        monkeypatch.setattr(name, lambda order: True)
    monkeypatch.setattr("src.llm.actions_applier.pricing_cache.reload", AsyncMock())
    monkeypatch.setattr("src.llm.actions_applier.pricing_cache.unavailable_fields", lambda params: [])
    await postgres.create_order(pool, request_id="q", chat_id=CHAT, render_paths={},
                                details_json={"shape": "Прямая", "partition_type": "sliding_2", "glass_type": "1",
                                              "width_a": 3, "height": 2.7}, price={"total_price": 780, "currency": "USD"})
    await postgres.upsert_conversation_state(pool, CHAT, "collecting", "confirm", {
        "_rendered_order_id": "q", "glass_type": "2", "width_a": 3, "height": 2.7})
    await postgres.insert_outbound_event(pool, CHAT, "Записать вас на замер?", channel="whatsapp",
                                         external_chat_id=str(CHAT))
    day = f"{_workday(2):%Y-%m-%d}"
    params = {"measurement_date": day, "measurement_time": "14:00", "measurement_name": "Айбек",
              "measurement_phone": f"+{CHAT}", "measurement_address": "Манаса 1"}
    actions = {"schedule_measurement": {"date": day, "time": "14:00", "client_name": "Айбек", "phone": f"+{CHAT}",
                                        "address": "Манаса 1"},
               "state_patch": {"mode": "scheduling", "step": "measurement", "collected_params": params}}
    chat.model.return_value = json.dumps({"reply_text": "Записываю", "actions": actions})
    await chat.handle(await chat.arrive("валяйте, жду"))
    assert "Ты только что предложил замер" in chat.model.await_args.args[0]
    assert await pool.fetchval("SELECT count(*) FROM measurements") == 0, "the model did not say that the client agrees"

    await postgres.insert_outbound_event(pool, CHAT, "Записать вас на замер?", channel="whatsapp",
                                         external_chat_id=str(CHAT))
    chat.model.return_value = json.dumps({"reply_text": "Записываю вас. Про образцы мастеру передал.", "actions": {
        **actions, "visit_agreed": True, "tell_master": "Взять образцы серого стекла"}})
    await chat.handle(await chat.arrive("валяйте, жду, и образцы пусть возьмёт"))
    assert chat.sent[-1].endswith("просто скажите.\n\nПро образцы мастеру передал.")
    visit = await pool.fetchrow("SELECT status, notes FROM measurements")
    assert visit["status"] == "scheduled" and "стекло серое" in visit["notes"]
    told = await visits.last_said(pool, 70000000002, "manager")
    assert "Что: Раздвижная, 2 створки, 3 на 2,7 м" in told and "После расчёта клиент выбрал другое: стекло серое" in told
    assert "Клиент просит: взять образцы серого стекла." in told and "Клиент просит" in visit["notes"]


@pytest.mark.integration
async def test_client_reads_only_human_words_when_the_master_confirms_in_whatsapp(chat):
    from src.llm.manager_tools import cancel_measurement, confirm_measurement

    when = _workday(2)
    mid = await chat.pool.fetchval("""
        INSERT INTO measurements(client_chat_id, scheduled_time, status, address)
        VALUES ($1,$2,'scheduled','Манаса 1') RETURNING id""", CHAT, when)
    await confirm_measurement(chat.pool, {"measurement_id": mid})
    assert await visits.last_said(chat.pool, CHAT) == (
        f"Мастер подтвердил: приедет {visits.fmt_day(when)}. Если что-то поменяется, просто напишите.")
    await cancel_measurement(chat.pool, {"measurement_id": mid})
    assert await visits.last_said(chat.pool, CHAT) == (
        f"Замер {visits.fmt_day(when)} отменён. Если понадобится другое время, напишите.")


@pytest.mark.integration
async def test_client_agrees_to_another_time_in_any_words(chat):
    # 11:00 in Bishkek.
    pool, new = chat.pool, _workday(3).replace(hour=5, minute=0, second=0, microsecond=0)

    async def ask():
        await pool.execute("TRUNCATE measurements CASCADE")
        mid = await pool.fetchval("""
            INSERT INTO measurements(client_chat_id, scheduled_time, status, address)
            VALUES ($1,$2,'scheduled','Манаса 1') RETURNING id""", CHAT, new - timedelta(hours=2))
        await visits.decide(pool, mid, "proposal", date=f"{new:%Y-%m-%d}", time="11:00", reason="в другое время не успеет")
        assert "В другое время не успеет. Если" in await visits.last_said(pool, CHAT)

    async def moved():
        return await pool.fetchval("SELECT status='confirmed' AND scheduled_time=$1 FROM measurements", new)

    await ask()
    await chat.handle(await chat.arrive("ну ок, в 11 тоже нормально"))
    assert await moved()
    waiting = [event["reply_text"] for event in await postgres.get_pending_outbound(pool)]
    assert any(text.startswith("Договорились") for text in waiting), "the client must not wait for this notice"
    chat.model.assert_not_awaited()

    await ask()
    chat.model.return_value = json.dumps({"reply_text": "Переношу", "actions": {"answer_yes": True}})
    await chat.handle(await chat.arrive("валяйте, я как раз дома"))
    assert "Ты только что спросил «Переносим на" in chat.model.await_args.args[0]
    assert await moved()
    assert "Договорились, мастер приедет" in await visits.last_said(pool, CHAT)

    await ask()
    await chat.handle(await chat.arrive("подумаю пока"))
    assert "Ты только что спросил" not in chat.model.await_args.args[0]
    assert not await moved(), "a doubt is not a consent, whatever the model says"


def _workday(days):
    day = datetime.now(UTC) + timedelta(days=days, hours=6)
    return day + timedelta(days=day.weekday() == 6)


@pytest.mark.integration
async def test_client_asks_for_another_time_and_the_master_agrees(chat, monkeypatch):
    pool = chat.pool
    old = _workday(2).replace(hour=5, minute=0, second=0, microsecond=0)
    mid = await pool.fetchval(
        "INSERT INTO measurements (client_chat_id, scheduled_time, client_name, address, status) "
        "VALUES ($1, $2, 'Айбек', 'Манаса 1', 'confirmed') RETURNING id", CHAT, old)
    await postgres.upsert_conversation_state(
        pool, CHAT, "scheduling", "measurement_scheduled", {"_measurement_id": mid, "_rendered_order_id": "q"})
    new = _workday(4)
    chat.model.return_value = json.dumps({"reply_text": "Спрошу", "actions": {
        "update_measurement": {"date": f"{new:%Y-%m-%d}", "time": "12:00"}}})
    await chat.handle(await chat.arrive("а можно в другой день в 12?"))
    assert chat.sent[-1].startswith("Спрошу мастера, сможет ли он") and "12:00" in chat.sent[-1]
    asked = await visits.last_said(pool, 70000000002, "manager")
    assert f"№{mid} с {old.day} " in asked and "в 12:00" in asked and "Сможете?" in asked

    await visits.decide(pool, mid, "proposal", date=f"{new:%Y-%m-%d}", time="12:00")
    calls = chat.model.await_count
    await chat.handle(await chat.arrive("да, подходит"))
    row = await pool.fetchrow("SELECT status, scheduled_time FROM measurements WHERE id=$1", mid)
    assert row["status"] == "confirmed" and row["scheduled_time"].hour == 6 and row["scheduled_time"].day == new.day
    assert chat.model.await_count == calls


@pytest.mark.integration
async def test_drawing_is_announced_before_the_picture(chat, monkeypatch):
    order = []

    async def apply(parsed, *args, before_render, **kwargs):
        await before_render()
        order.extend(chat.sent)
        return {"render_paths": {"front": "/tmp/a.png"}, "order": {"request_id": "q", "details_json": {}},
                "price": {"total_price": 780, "currency": "USD", "details": {}}}

    monkeypatch.setattr(worker, "apply_actions", apply)
    monkeypatch.setattr("src.api.portal.order_link", lambda rid: "https://x/o/secret")
    monkeypatch.setattr(settings, "waha_send_images", False)
    chat.model.return_value = '{"reply_text": "Рисую, минуту.", "actions": {"render_partition": {"shape": "Прямая"}}}'
    await chat.handle(await chat.arrive("показывайте"))
    assert order == ["Рисую, минуту."] and len(chat.sent) == 2 and "https://x/o/secret" in chat.sent[1]
    history = [row["text"] for row in await postgres.get_dialogue(chat.pool, CHAT)]
    assert any("780 $" in text for text in history) and not any("secret" in text for text in history)


# --- The bot remembers the whole dialogue -------------------------------------------------


@pytest.mark.integration
async def test_model_reads_the_whole_dialogue_and_our_notices(chat):
    pool, start = chat.pool, datetime.now(UTC) - timedelta(days=3)
    await postgres.create_order(pool, request_id="q", chat_id=CHAT, render_paths={},
                                details_json={"shape": "Прямая", "partition_type": "sliding_2", "width_a": 3, "height": 2.7},
                                price={"total_price": 1142.1, "currency": "USD"})
    for number in range(30):
        role = "assistant" if number % 2 else "user"
        await postgres.insert_chat_message(pool, CHAT, role, f"реплика {number}.", start + timedelta(minutes=number))
    notice = await postgres.insert_outbound_event(pool, CHAT, "Мастер приедет во вторник", channel="whatsapp",
                                                  external_chat_id=str(CHAT), idempotency_key="visit:1:x")
    repeated = await postgres.insert_outbound_event(pool, CHAT, "реплика 29.", channel="whatsapp",
                                                    external_chat_id=str(CHAT))
    link = await postgres.insert_outbound_event(pool, CHAT, "https://x/o/secret", channel="whatsapp",
                                                external_chat_id=str(CHAT), idempotency_key="quote:q")
    await pool.execute("UPDATE outbound_events SET created_at=$1 WHERE id = ANY($2::bigint[])",
                       start + timedelta(minutes=29, seconds=5), [notice, repeated, link])
    staff = await postgres.insert_outbound_event(pool, CHAT, "только для мастера", bot_type="manager", channel="whatsapp",
                                                 external_chat_id=str(CHAT))
    assert staff

    await chat.handle(await chat.arrive("а сколько выходило в первый раз?"))
    prompt = chat.model.await_args.args[0]
    earlier, latest = prompt.index("РАНЬШЕ В ЭТОЙ ПЕРЕПИСКЕ"), prompt.index("ПОСЛЕДНИЕ СООБЩЕНИЯ (они главнее)")
    assert earlier < prompt.index("Клиент: реплика 0.") < latest < prompt.index("Ты: реплика 29.")
    assert prompt.index("Ты: реплика 29.") < prompt.index("Ты: Мастер приедет во вторник")
    assert prompt.count("реплика 29.") == 1 and "secret" not in prompt and "только для мастера" not in prompt
    assert "Раздвижная" in prompt and "3 на 2,7 м" in prompt and "1142.1 USD" in prompt
    assert "Прошлое сообщение было 3 дн. назад" in prompt

    await chat.handle(await chat.arrive("спасибо"))
    prompt = chat.model.await_args.args[0]
    assert "Прошлое сообщение было" not in prompt
    assert prompt.index("Клиент: а сколько выходило в первый раз?") < prompt.index("Ты: Ответ")


@pytest.mark.integration
async def test_wish_of_the_client_reaches_the_master_once(chat):
    pool, when = chat.pool, _workday(2)
    chat.model.return_value = json.dumps({"reply_text": "Передал мастеру.", "actions": {
        "tell_master": "Взять образцы <b>серого</b> стекла https://example.com"}})
    await chat.handle(await chat.arrive("пусть мастер образцы возьмёт"))
    assert await visits.last_said(pool, 70000000002, "manager") == "", "there is no visit yet"
    assert chat.sent[-1].startswith("Запомнил, передам мастеру вместе с записью."), "it must not say that the master knows"

    await pool.execute("INSERT INTO measurements(client_chat_id, scheduled_time, status, address, notes) "
                       "VALUES ($1, $2, 'confirmed', 'Манаса 1', 'Стекло серое.')", CHAT, when)
    for _ in range(2):
        await chat.handle(await chat.arrive("пусть мастер образцы возьмёт"))
    assert "tell_master" in chat.model.await_args.args[0]
    assert await pool.fetchval("SELECT notes FROM measurements") == (
        "Стекло серое. Клиент просит: взять образцы серого стекла.")
    told = await pool.fetch("SELECT reply_text FROM outbound_events WHERE bot_type='manager'")
    assert len(told) == 1 and "Манаса 1. Клиент просит: взять образцы" in told[0]["reply_text"]
    assert chat.sent[-1] == "Передал мастеру."


@pytest.mark.integration
async def test_model_sees_the_free_time_of_two_weeks(chat):
    from src.queue.worker import _load_available_slots

    when = _workday(8).replace(hour=5, minute=0, second=0, microsecond=0)
    await chat.pool.execute("INSERT INTO measurements(client_chat_id, scheduled_time, status, address) "
                            "VALUES ($1, $2, 'confirmed', 'Манаса 1')", CHAT, when)
    slots = await _load_available_slots(chat.pool)
    assert len(slots) == 14
    day = slots[f"{when:%Y-%m-%d}"]
    assert "09:00" in day and "11:00" not in day


@pytest.mark.integration
async def test_yes_to_an_older_question_is_understood_by_its_quote(chat):
    pool = chat.pool
    when = _workday(2).replace(hour=4, minute=0, second=0, microsecond=0)
    await pool.execute("INSERT INTO measurements(client_chat_id, scheduled_time, status, address) "
                       "VALUES ($1, $2, 'confirmed', 'Манаса 1')", CHAT, when)
    await chat.handle(await chat.arrive("хочу отменить замер"))
    question = chat.sent[-1]
    assert "Отменить замер" in question
    await chat.handle(await chat.arrive("а сколько ждать заказ?"))
    assert chat.sent[-1] == "Ответ"

    job = await chat.arrive("да")
    job.raw_update = {"reply_to": question}
    await chat.handle(job)
    assert await pool.fetchval("SELECT status FROM measurements") == "cancelled"
    said = [row["text"] for row in await postgres.get_dialogue(pool, CHAT)]
    assert "да" in said and any("отменил" in text for text in said)


@pytest.mark.integration
async def test_quoted_message_reaches_the_model(chat):
    first = await chat.arrive("вот эта нравится")
    first.raw_update = {"reply_to": "Душевая с полосами\nhttps://x/o/secret"}
    await chat.arrive("и такая", reply_to="Душевая без двери")
    await chat.handle(first)
    prompt = chat.model.await_args.args[0]
    assert "[Клиент отвечает на сообщение «Душевая с полосами (ссылка на страницу заказа)»]\nвот эта нравится" in prompt
    assert "[Клиент отвечает на сообщение «Душевая без двери»]\nи такая" in prompt


@pytest.mark.integration
async def test_message_that_broke_the_bot_is_not_forgotten(chat):
    chat.model.side_effect = RuntimeError("нет связи")
    await chat.handle(await chat.arrive("стена 3 на 2,7"))
    assert "сломалось" in chat.sent[-1]
    said = await postgres.get_dialogue(chat.pool, CHAT)
    assert [row["role"] for row in said] == ["user", "assistant"] and said[0]["text"] == "стена 3 на 2,7"


def test_transcript_and_pause():
    from zoneinfo import ZoneInfo

    from src.llm.dialogue import clean, pause_note, transcript, with_quote, without_quote

    zone = ZoneInfo("Asia/Bishkek")
    now = datetime(2026, 12, 23, 13, 0, tzinfo=zone)
    talk = [{"role": "user", "text": "<b>привет</b>", "created_at": now - timedelta(days=1)},
            {"role": "assistant", "text": "x < 3 https://x/o/abc?k=1", "created_at": now}]
    assert transcript(talk) == ("", "— 22 декабря, вторник —\n13:00 Клиент: привет\n— 23 декабря, среда —\n"
                                    "13:00 Ты: x < 3 (ссылка на страницу заказа)")
    assert pause_note(talk, now) == pause_note([], now) == ""
    assert "вчера" in pause_note(talk[:1], now) and "5 дн. назад" in pause_note(talk[1:], now + timedelta(days=5))
    assert "несколько часов назад" in pause_note(talk[1:], now + timedelta(hours=9))
    assert without_quote(with_quote("да", "Отменить «замер»?\nДа?")) == "да"
    assert clean("а" * 2000).endswith(" …")


@pytest.mark.integration
async def test_client_of_an_interrupted_answer_does_not_wait_for_the_old_lock(chat, redis_client_integration):
    """24 December: the worker was replaced in the middle of an answer, and the client waited for eight minutes."""
    from src.queue.worker import CLIENT_PROCESSING_QUEUE, CLIENT_QUEUE

    job = await chat.arrive("Здравствуйте")
    redis = redis_client_integration
    await redis.enqueue_job(CLIENT_PROCESSING_QUEUE, job)  # The stopped worker left its message here
    assert await redis.acquire_user_lock(CHAT) and await redis.acquire_user_lock(CHAT + 1)
    assert await redis.release_locks_of(CLIENT_PROCESSING_QUEUE) == 1
    assert await redis.recover_stuck_jobs(CLIENT_PROCESSING_QUEUE, CLIENT_QUEUE) >= 1
    assert await redis.acquire_user_lock(CHAT) and not await redis.acquire_user_lock(CHAT + 1)
    await redis.release_user_lock(CHAT)
    await redis.release_user_lock(CHAT + 1)
    await chat.handle(job)
    assert chat.sent == ["Ответ"]
