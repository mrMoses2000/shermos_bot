"""The project mode from the phrase in WhatsApp to the document, on a real database. The model is replaced by answers."""
import json
import time
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from reportlab.pdfgen import canvas

from src.config import settings
from src.models import Job
from src.projects import ask, inbox, mode, reader, store, talk, worker
from src.projects.ask import Reserved
from src.projects.spec import Item

pytestmark = pytest.mark.integration
STAFF = 996700000004

DOOR = {"kind": "door", "name": "Лофт-дверь, 1 створка", "mark": "П-2", "where": "1 этаж, кладовая", "sheets": "1", "frame": "1", "glass": "1",
        "walls": [{"side": "front", "tiers": [{"height": 2400, "leaves": [{"width": 1000, "opens": "swing_left", "cols": [50, 900, 50], "rows": [50, 2300, 50]}]}]}]}
SHOWER = {"kind": "shower", "name": "Душевая раздвижная", "where": "1 этаж, санузел", "sheets": "2", "frame": "4", "base": 120, "above": 300,
          "walls": [{"side": "front", "tiers": [{"height": 2300, "leaves": [{"width": 700, "opens": "slide_right"}, {"width": 700}]}]}]}


class Redis:
    def __init__(self):
        self.values = {}

    async def get_cached(self, key):
        return self.values.get(key)

    async def set_cached(self, key, value, ttl):
        self.values[key] = value

    async def delete_cached(self, key):
        self.values.pop(key, None)


@pytest.fixture
async def master(reset_integration_db, pg_pool_integration, monkeypatch, tmp_path):
    pool = pg_pool_integration
    from src.db import postgres
    await pool.execute("TRUNCATE projects, project_pictures, project_rules RESTART IDENTITY CASCADE")
    await postgres.seed_default_prices(pool)
    await postgres.seed_default_materials(pool)
    from src.engine.pricing_cache import pricing_cache
    await pricing_cache.reload(pool)
    monkeypatch.setattr(settings, "project_inference_url", "http://agy-projects:8001/infer")
    monkeypatch.setattr(settings, "projects_dir", str(tmp_path / "projects"))
    monkeypatch.setattr(settings, "manager_whatsapp_numbers", str(STAFF))
    sender = SimpleNamespace(channel="whatsapp", send_message=AsyncMock(return_value="id"), send_photo=AsyncMock(), send_document=AsyncMock(),
                             send_chat_action=AsyncMock())
    redis, number = Redis(), iter(range(1, 1000))

    async def write(text="", **extra):
        job = Job(channel="whatsapp", update_id=next(number), chat_id=STAFF, user_id=STAFF, phone_e164=str(STAFF), text=text, bot_type="manager",
                  msg_type=extra.pop("msg_type", "text"), media_path=extra.pop("media_path", None), raw_update={"text": text, **extra})
        stand.job = job
        return await mode.handle(job, pool, redis, sender)

    async def work(times=12):
        """Run every task that is due."""
        for _ in range(times):
            if not (await worker.once(pool, sender, True) | await worker.once(pool, sender, False)):
                return

    def said():
        return [call.args[2] for call in sender.send_message.await_args_list]

    async def draw():
        """The drawing computer."""
        while job := await store.claim_picture(pool):
            key = job["id"].removeprefix("plan-")
            path = store.pictures_folder() / f"{key}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (900, 700), "grey").save(path)
            assert await store.picture_done(pool, key, job["attempt"], str(path))
        await pool.execute("UPDATE project_tasks SET run_after=now() WHERE status='pending'")

    stand = SimpleNamespace(pool=pool, redis=redis, sender=sender, write=write, work=work, said=said, draw=draw, folder=tmp_path)
    return stand


def master_job(stand, chat_id, text):
    return Job(channel="whatsapp", update_id=9000, chat_id=chat_id, user_id=chat_id, phone_e164=str(chat_id), text=text, bot_type="manager",
               raw_update={"text": text})


def answers(monkeypatch, *values):
    fake = AsyncMock(side_effect=list(values))
    monkeypatch.setattr(ask, "ask", fake)
    return fake


async def test_ordinary_talk_is_left_alone(master):
    assert not await master.write("покажи последние заказы")
    assert not await master.write("да")
    assert not await master.write(msg_type="image", media_path="a.jpg")


async def test_phrase_opens_and_words_close_the_mode(master):
    assert await master.write("Тест визуализации")
    assert "Режим проекта включён" in master.said()[-1]
    assert not await master.write("подтверди замер 5")
    assert not await master.write("/orders")
    assert await master.write("закончить проект")
    assert not await master.write("покажи новые")
    assert await master.write("тест визуализации")


async def test_short_yes_after_a_notice_about_a_visit_is_asked_again(master):
    await master.write("тест визуализации")
    from src.db import postgres
    await postgres.insert_outbound_event(master.pool, STAFF, "Подтвердить замер №5?", bot_type="manager", channel="whatsapp", idempotency_key="visit:5")
    assert await master.write("да")
    assert "про проект или про замер" in master.said()[-1]
    assert not await store.has_task(master.pool, 1, "talk")
    assert not await master.write("про замер") and master.job.text == "да"  # The first answer goes the usual way.
    await postgres.insert_outbound_event(master.pool, STAFF, "Хорошо", bot_type="manager", channel="whatsapp", idempotency_key="project:1:y")
    assert await master.write("да")  # Now the last message is ours.
    assert await store.has_task(master.pool, 1, "talk")


NOTICE = "Клиент просит замер. Ответьте здесь «подтверждаю» или назовите другое время"


async def _notice(master, text=NOTICE, key="new_measurement:7:996700000004"):
    from src.db import postgres
    await postgres.insert_outbound_event(master.pool, STAFF, text, bot_type="manager", channel="whatsapp", idempotency_key=key)


@pytest.mark.parametrize("text", [
    "принимаю", "беру", "давай на 15", "давайте к 15", "давай в три часа", "в три не могу", "давай в пятницу после обеда", "после обеда", "после 18",
    "давай в субботу", "нет, я на выезде", "не возьму", "давай в пятнадцать ноль ноль", "да, приеду", "завтра в 3", "отказываюсь", "хорошо", "нет"])
async def test_answer_to_a_client_is_never_taken_for_a_correction(master, text):
    """Also when the project has written something of its own after the notice."""
    from src.db import postgres
    await master.write("тест визуализации")
    await postgres.mark_update_received(master.pool, 9001)
    await postgres.insert_inbound_event(master.pool, 9001, STAFF, STAFF, "тест визуализации", {}, channel="whatsapp")
    await _notice(master)
    await _notice(master, "Нашёл 3 изделия", "project:1:found:5")
    taken = await master.write(text)
    assert not taken or "про проект или про замер" in master.said()[-1]
    assert not await store.has_task(master.pool, 1, "talk")


@pytest.mark.parametrize("text", ["у второй бронзовый профиль", "раздели в 3 секции", "давай в 4 полотна", "убери пятую", "пришли PDF", "сделай темнее"])
async def test_correction_after_a_notice_stays_in_the_project(master, text):
    await master.write("тест визуализации")
    await _notice(master)
    assert await master.write(text) and await store.has_task(master.pool, 1, "talk")


@pytest.mark.parametrize("answer,project", [("проект", True), ("второе", False), ("про выезд к клиенту", False), ("да, приеду", False), ("первое", True)])
async def test_answer_to_our_question_goes_where_he_says(master, answer, project):
    await master.write("тест визуализации")
    await _notice(master)
    assert await master.write("хорошо") and "про проект или про замер" in master.said()[-1]
    assert await master.write(answer) is project
    assert await store.has_task(master.pool, 1, "talk") is project


async def test_answer_with_the_reply_gesture_counts_too(master):
    await master.write("тест визуализации")
    await _notice(master)
    assert await master.write("хорошо")
    assert not await master.write("замер", reply_to=master.said()[-1]) and master.job.text == "хорошо"
    assert not await store.has_task(master.pool, 1, "talk") and "project_unsure:996700000004" not in master.redis.values


async def _open_visit(master):
    await master.pool.execute("INSERT INTO clients (chat_id, name) VALUES (5, 'Проба') ON CONFLICT DO NOTHING")
    await master.pool.execute("INSERT INTO measurements (client_chat_id, scheduled_time, status) VALUES (5, now() + interval '1 day', 'scheduled')")


@pytest.mark.parametrize("text", ["смогу во второй половине дня", "давай в 15:00, дверь тоже посмотрю", "приеду завтра в 15, размеры сниму сам"])
async def test_words_for_a_client_with_a_word_of_a_partition_are_asked(master, text):
    """The notice is older than his last words, but a client still waits."""
    await master.write("тест визуализации")
    await _open_visit(master)
    assert await master.write(text) and "про проект или про замер" in master.said()[-1]
    assert not await store.has_task(master.pool, 1, "talk")


@pytest.mark.parametrize("text", ["замерил проём, ширина третьей 2350", "после замера ширина 2350", "подтверждаю размеры, рисуй", "у третьей высота 2500"])
async def test_measured_sizes_are_a_correction(master, text):
    await master.write("тест визуализации")
    assert await master.write(text) and await store.has_task(master.pool, 1, "talk")


@pytest.mark.parametrize("command", ["новый проект", "закончить проект"])
async def test_command_is_carried_out_while_our_question_is_open(master, command):
    await master.write("тест визуализации")
    await _notice(master)
    await master.write("хорошо")
    assert await master.write(command) and not await store.has_task(master.pool, 1, "talk")
    assert "«хорошо» никому не передавал" in master.said()[-1]
    project = await store.open_project(master.pool, STAFF)
    assert project is None if command.startswith("закончить") else project["id"] == 2


async def test_thanks_after_an_answer_about_a_visit_needs_no_question(master):
    await master.write("тест визуализации")
    await _notice(master, "Замер №5 подтверждён", "0b7c4c0e-2f0c-4a55-9d0c-3a1f0a5f7a11")
    assert not await master.write("спасибо")


@pytest.mark.parametrize("words", ["новый проект", "Новый проект дом у озера", "новый проект: душевая 900 на 2000"])
async def test_new_project_with_a_file_or_words_leaves_the_old_house_alone(master, words):
    old = await store.start(master.pool, STAFF)
    await store.save_items(master.pool, old["id"], [{"number": 1, "item": DOOR}], 2)
    document = {"path": "/x", "key": "", "size": 1, "sha256": "", "title": "Другой дом.pdf"}
    extra = {} if ":" in words else {"msg_type": "document", "document": document}
    assert await master.write(words, **extra)
    fresh = await store.open_project(master.pool, STAFF)
    assert fresh["id"] != old["id"] and not await store.has_task(master.pool, old["id"], "fetch", "talk")
    assert await store.has_task(master.pool, fresh["id"], "talk" if ":" in words else "fetch")


async def test_new_project_of_tomorrow_closes_nothing(master):
    await master.write("тест визуализации")
    await master.write("новый проект пришлю завтра")
    assert (await store.open_project(master.pool, STAFF))["id"] == 1


async def _paused(master):
    await master.write("тест визуализации")
    task = await store.add_task(master.pool, 1, "read", {})
    await store.keep_state(master.pool, task, {"told_limit": True})
    return task


async def test_correction_during_a_pause_is_not_a_permission(master):
    task = await _paused(master)
    assert await master.write("всё равно, у пятой сделай бронзовый профиль") and await store.has_task(master.pool, 1, "talk")
    assert not await master.pool.fetchval("SELECT payload ? 'anyway' FROM project_tasks WHERE id=$1", task)
    assert await master.write("всё равно продолжай читать проект")
    assert await master.pool.fetchval("SELECT payload ? 'anyway' FROM project_tasks WHERE id=$1", task)


async def test_pause_of_yesterday_can_be_ended(master):
    """The chat is an ordinary one again, only words about the project still belong to it."""
    task = await _paused(master)
    await worker.say(master.pool, master.sender, {"id": 1, "chat_id": STAFF}, "Остановился: лимит почти кончился", "limit:1")
    old = "UPDATE projects SET updated_at=now() - interval '2 days'"
    await master.pool.execute(old)
    assert not await master.write("покажи замеры на завтра") and not await master.write("да")
    assert await master.write("продолжай сейчас") and master.said()[-1] == "Хорошо, продолжаю сейчас."
    assert not await master.write("продолжай сейчас"), "nothing is paused any more"
    assert await master.write("убери пятую", reply_to="Остановился: лимит почти кончился") and await store.has_task(master.pool, 1, "talk")
    await master.pool.execute(old)
    assert await store.went_on(master.pool, task, {}) and await store.open_project(master.pool, STAFF), "work keeps it open"
    await store.close(master.pool, 1)
    assert not await store.went_on(master.pool, task, {})


@pytest.mark.parametrize("text", ["покажи замеры на завтра", "пришли замеры на сегодня", "какие замеры завтра"])
async def test_questions_about_visits_are_no_corrections(master, text):
    await master.write("тест визуализации")
    await _open_visit(master)
    assert not await master.write(text)


async def test_long_dictation_is_kept_and_a_cut_is_told(master):
    await master.write("тест визуализации")
    await master.write("у третьей ширина 2350. " * 400)
    text = "SELECT payload->>'text' FROM project_tasks WHERE kind='talk' ORDER BY id DESC LIMIT 1"
    assert len(await master.pool.fetchval(text)) > 9000
    started = time.monotonic()
    await master.write("у третьей ширина 2350. " * 800)
    assert time.monotonic() - started < 1, "clients wait for the same program"
    assert "Остальное пришлите отдельно" in master.said()[-1] and len(await master.pool.fetchval(text)) == mode.MAX_WORDS


async def test_answer_to_our_own_message_belongs_to_the_project(master):
    await master.write("тест визуализации")
    await _notice(master, "Готово. Картинка ниже", "project:1:talk:3")
    await _notice(master)
    assert await master.write("давай в 2 ряда и по замеру ширина 2950", reply_to="Готово. Картинка ниже")
    assert await store.has_task(master.pool, 1, "talk")


async def test_news_about_the_painters_waits_for_no_answer(master, monkeypatch):
    """The next words of the owner are about his project, not about a client."""
    from types import SimpleNamespace

    from src.db import postgres
    from src.engine import photo_jobs
    from src.engine.visit_decisions import last_said

    await postgres.insert_outbound_event(master.pool, STAFF, "Клиент просит замер. Сможете?", bot_type="manager", channel="whatsapp")
    monkeypatch.setattr(photo_jobs, "settings", SimpleNamespace(timezone="Asia/Bishkek", manager_whatsapp_numbers_list=[str(STAFF)]))
    await master.write("тест визуализации")
    await photo_jobs.tell_owners_who_paints(master.pool, "agy;2026-12-26T21:05Z;2026-12-26T11:17Z;codex")
    assert "Лимит картинок" in await master.pool.fetchval("SELECT reply_text FROM outbound_events WHERE chat_id=$1 ORDER BY id DESC LIMIT 1", STAFF)
    assert await mode._belongs(master.pool, SimpleNamespace(chat_id=STAFF, update_id=10**9), "раньше было лучше") == "project"
    assert await last_said(master.pool, STAFF, "manager") == "Клиент просит замер. Сможете?", "a short «да» is about the visit"


async def test_file_of_another_house_does_not_slip_into_the_old_project(master):
    project = await store.start(master.pool, STAFF)
    await store.save_items(master.pool, project["id"], [{"number": 1, "item": DOOR}], 2)
    await store.leave(master.pool, project["id"])
    document = {"path": "/x", "key": "", "size": 1, "sha256": "", "title": "Другой дом.pdf"}
    await master.write(msg_type="document", document=document)
    await master.write("тест визуализации")
    assert "к нему или это другой дом" in master.said()[-1] and not await store.has_task(master.pool, 1, "fetch")
    assert await master.write("да") and "к нему или это другой дом" in master.said()[-1]
    await master.write("новый проект")
    assert "Другой дом.pdf" in master.said()[-1]
    fresh = await store.open_project(master.pool, STAFF)
    assert fresh["id"] != project["id"] and not await store.has_task(master.pool, project["id"], "fetch")
    assert await store.has_task(master.pool, fresh["id"], "fetch")


@pytest.mark.parametrize("text", ["подтверждаю", "давай в 15:00", "Да, смогу", "не успею", "отклоняю", "давай в 16", "подтверди замер", "я клиент"])
async def test_answers_about_a_visit_never_stay_in_the_project(master, text):
    await master.write("тест визуализации")
    from src.db import postgres
    await postgres.insert_outbound_event(master.pool, STAFF, "Клиент просит замер. Сможете?", bot_type="manager", channel="whatsapp", idempotency_key="visit:7")
    assert not await master.write(text)
    await postgres.insert_outbound_event(master.pool, STAFF, "Открыл файл", bot_type="manager", channel="whatsapp", idempotency_key="project:1:x")
    assert not await master.write(text) or text == "подтверди замер"
    assert not await master.write("хорошо, буду", reply_to="Клиент просит замер. Сможете?")
    from src.engine.visit_decisions import last_said
    assert await last_said(master.pool, STAFF, "manager") == "Клиент просит замер. Сможете?"


async def test_talk_during_the_reading_and_a_failed_message_lose_nothing(master, monkeypatch):
    """The model answers about an older list, meanwhile the reading has found more."""
    project = await store.start(master.pool, STAFF)

    async def slow(*_args, **_):
        fresh = await store.get(master.pool, project["id"])
        await store.save_items(master.pool, project["id"], [*fresh["items"], {"number": 1, "item": SHOWER}], 2)
        return {"reply": "Добавил.", "items": [{"number": None, "item": DOOR}]}

    monkeypatch.setattr(ask, "ask", slow)
    await master.write("добавь дверь 1000 на 2400")
    master.sender.send_message.side_effect = RuntimeError("WAHA 500")
    await worker.once(master.pool, master.sender, False)
    assert [(number, item.kind) for number, item in store.positions(await store.get(master.pool, project["id"]))] == [(1, "shower"), (2, "door")]
    assert await master.pool.fetchval("SELECT status FROM project_tasks") == "done"


async def test_document_is_sent_again_after_a_failure(master):
    project = await store.start(master.pool, STAFF)
    await store.save_items(master.pool, project["id"], [{"number": 4, "item": DOOR}], 5)
    await store.order_picture(master.pool, Item.model_validate(DOOR))
    await master.draw()
    await store.add_task(master.pool, project["id"], "document")
    master.sender.send_document.side_effect = [RuntimeError("WAHA 500"), None]
    await worker.once(master.pool, master.sender, False)
    await master.pool.execute("UPDATE project_tasks SET run_after=now()")
    await worker.once(master.pool, master.sender, False)
    assert master.sender.send_document.await_count == 2 and await master.pool.fetchval("SELECT status FROM project_tasks") == "done"


async def test_second_file_during_a_pause_gets_its_own_reading(master, monkeypatch, pdf_file):
    async def fetch(document, target):
        target.write_bytes(pdf_file.read_bytes() + f"%{document['title']}".encode())
        return 1

    monkeypatch.setattr(inbox, "fetch", fetch)
    monkeypatch.setattr(worker, "MORE_FILES_SECONDS", 0)
    monkeypatch.setattr(ask, "ask", AsyncMock(side_effect=Reserved(3600, "Weekly", 10)))
    project = await store.start(master.pool, STAFF)
    for number in (1, 2):
        await store.add_task(master.pool, project["id"], "fetch", {"key": str(number), "document": {"title": f"{number}.pdf"}})
        assert await store.add_task(master.pool, project["id"], "fetch", {"key": str(number), "document": {}}) is None
        await worker.once(master.pool, master.sender, False)
        await worker.once(master.pool, master.sender, True)
    files = [row["files"] for row in await master.pool.fetch("SELECT state->'files' AS files FROM project_tasks WHERE kind='read' ORDER BY id")]
    assert len(files) == 2 and len(files[0]) == len(files[1]) == 1 and files[0] != files[1]


async def test_closed_project_stops_its_work(master, monkeypatch):
    fake = answers(monkeypatch)
    await master.write("тест визуализации: дверь")
    await master.pool.execute("UPDATE project_tasks SET status='running'")
    await master.write("новый проект")
    await master.pool.execute("UPDATE project_tasks SET status='pending'")
    await master.work(2)
    assert fake.await_count == 0 and await master.pool.fetchval("SELECT error FROM project_tasks") == "closed"


async def test_partition_in_words_is_drawn_priced_and_corrected(master, monkeypatch):
    fake = answers(monkeypatch,
                   {"reply": "Нарисую дверь.", "items": [{"number": None, "item": DOOR}], "show": ["new"]},
                   {"reply": "Сделал бронзовый.", "items": [{"number": 1, "item": {**DOOR, "frame": "4"}}], "show": [1],
                    "rules": ["Двери рисуй с бронзовым профилем"]})
    assert await master.write("тест визуализации: дверь 1000 на 2400")
    await master.work(2)
    assert "№1 Лофт-дверь, 1 створка, П-2: 1000 × 2400 мм, распашная, 360,00 $" in master.said()[-1]
    await master.draw()
    await master.work()
    photo = master.sender.send_photo.await_args
    assert photo.kwargs["caption"].startswith("№1 Лофт-дверь, 1 створка, П-2. 1000 × 2400 мм") and master.sender.send_photo.await_count == 1

    await master.write("сделай бронзовый профиль, и в дальнейшем тоже")
    await master.work(2)
    text = master.said()[-1]
    assert "профиль Чёрный → Бронза" in text and "цена 360,00 $ → 374,40 $" in text and "Запомнил на все проекты: Двери рисуй" in text
    assert [rule["text"] for rule in await store.rules(master.pool)] == ["Двери рисуй с бронзовым профилем"]
    assert "дверь 1000 на 2400" in fake.await_args.args[0]


async def test_a_client_never_gets_a_word_of_a_project(master, monkeypatch):
    """The number was a master's once, or a row came into the table by hand."""
    fake = answers(monkeypatch)
    client = STAFF + 1
    assert not await mode.handle(master_job(master, client, "тест визуализации"), master.pool, master.redis, master.sender)
    assert not await master.pool.fetchval("SELECT count(*) FROM projects")
    project = await store.start(master.pool, client)
    for kind in ("talk", "show", "document", "read", "fetch"):
        await store.add_task(master.pool, project["id"], kind, {"text": "сделай смету"})
    await master.work()
    assert not fake.await_count and not master.said() and not master.sender.send_photo.await_count and not master.sender.send_document.await_count
    # A mistake in the staff list must not cost a master his work.
    assert await master.pool.fetchval("SELECT status FROM projects") == "open"
    assert await master.pool.fetchval("SELECT count(*) FROM project_tasks WHERE status='pending' AND run_after > now() + interval '20 minutes'") == 5


FRONT = {"kind": "front", "name": "Фасад гардероба", "mark": "Ш-1", "where": "спальня", "sheets": "3", "glass": "4", "frame": "4",
         "walls": [{"side": "front", "tiers": [{"height": 2500, "leaves": [{"width": 500, "opens": "swing_left"}, {"width": 500, "opens": "swing_right"}]}]}]}


async def test_wardrobe_front_is_counted_with_a_star_and_moves_on_rollers_when_asked(master, monkeypatch):
    rollers = json.loads(json.dumps(FRONT))
    for leaf, way in zip(rollers["walls"][0]["tiers"][0]["leaves"], ("slide_right", "slide_left")):
        leaf["opens"] = way
    answers(monkeypatch, {"reply": "Добавил.", "items": [{"number": None, "item": {**FRONT, "guess": "Фасад шкафа"}}]},
            {"reply": "Теперь на роликах.", "items": [{"number": 1, "item": rollers}]},
            {"reply": "Хорошо, делаем.", "items": [{"number": 1, "item": {**rollers, "guess": "", "view": "closed"}}]})
    await master.write("тест визуализации: включи гардероб")
    await master.work(2)
    item = store.positions(await store.open_project(master.pool, STAFF))[0][1]
    assert item.guess == "Спорная позиция: Фасад шкафа. Цена предварительная, посчитана по обычной ставке."
    assert "$ (спорная, цена предварительная)" in master.said()[-1]
    await master.write("сделай двери на роликах")
    await master.work(2)
    changed = store.positions(await store.open_project(master.pool, STAFF))[0][1]
    assert "открывание" in master.said()[-1] and changed.guess == item.guess and changed.opening == "sliding_2"
    await master.write("гардеробы мы делаем, и покажи закрытым")
    await master.work(2)
    assert "больше не спорная" in master.said()[-1] and "на картинке закрыто" in master.said()[-1]
    assert not store.positions(await store.open_project(master.pool, STAFF))[0][1].guess


class Pages:
    """Sheets of a file, without a file."""
    def __init__(self):
        self.asked = []

    def names(self, raw):
        return list(raw or [])

    async def images(self, names, width, tiles):
        self.asked.append((tuple(names), tiles))
        return {f"{name}{part}.jpg": b"x" for name in names for part in (("", "-1", "-2", "-3", "-4") if tiles else ("",))}


def _asked(book, text="включи все"):
    from src.engine.pricing_cache import pricing_cache
    project = {"items": [], "doubts": [{"what": "шкаф", "sheet": "a001", "why": ""}], "next_number": 1, "title": ""}
    return talk.turn(project, [], [], {"text": text}, "", pricing_cache, None, book, False)


async def test_master_may_ask_about_several_places_at_once(master, monkeypatch):
    """Two looks at the sheets, then the answer. What was already shown is not asked for again."""
    first, book = [f"a{number:03d}" for number in range(1, 7)], Pages()
    fake = answers(monkeypatch, {"look": first}, {"look": [*first[3:], "a009"]}, {"look": ["a001"], "reply": "Добавил.", "items": [{"number": None, "item": FRONT}]})
    assert (await _asked(book))["reply"] == "Добавил." and fake.await_count == 3
    assert book.asked == [(("a001", "a002", "a003", "a004"), True), (("a005", "a006", "a009"), True)]


async def test_a_wish_for_more_pages_never_becomes_the_answer(master, monkeypatch):
    pages = [[f"a{number:03d}" for number in range(start, start + 4)] for start in (1, 5, 9, 13)]
    book = Pages()
    fake = answers(monkeypatch, *({"look": names} for names in pages), {"reply": "Добавил 12 мест.", "items": [{"number": None, "item": FRONT}]})
    assert (await _asked(book))["reply"] == "Добавил 12 мест." and len(book.asked) == 3
    assert "новых страниц не будет" in fake.await_args.args[0]
    answers(monkeypatch, *[{"look": ["a001"]}] * 4)
    assert "Напишите, какие места включить первыми" in (await _asked(Pages()))["reply"]


async def test_items_written_before_another_look_are_not_lost(master, monkeypatch):
    one = [{"number": None, "item": FRONT}]
    fake = answers(monkeypatch, {"reply": "Смотрю остальные.", "items": one, "look": ["a002"]}, {"reply": "Готово.", "items": one * 2})
    assert len((await _asked(Pages()))["items"]) == 2
    assert "answer.json" in fake.await_args.args[1] and "верни их снова" in fake.await_args.args[0]


async def test_a_promise_to_look_is_not_the_answer(master, monkeypatch):
    fake = answers(monkeypatch, {"reply": "Сейчас посмотрю лист 14.", "look": ["a001"]}, {"reply": "Смотрю ещё.", "look": ["a001"]}, {"reply": "Такого листа нет."})
    assert (await _asked(Pages()))["reply"] == "Такого листа нет." and "уже приложены" in fake.await_args.args[0]
    answers(monkeypatch, *[{"reply": "Смотрю.", "look": ["a001"]}] * 3)
    assert "нет файла" in (await _asked(None))["reply"]


async def test_nothing_written_on_the_way_is_lost(master, monkeypatch):
    """The model writes a part, asks for pages until there are no more, and forgets the part."""
    def draft(name, *pages, **more):
        return {"items": [{"number": None, "item": {**FRONT, "name": name}}], "look": list(pages), **more}
    fake = answers(monkeypatch, draft("Шкаф А", "a001"), draft("Шкаф Б", "a002"), {"look": ["a003"]}, *[{"look": ["a004"], "reply": "Смотрю."}] * 3)
    answer = await _asked(Pages())
    assert [one["item"]["name"] for one in answer["items"]] == ["Шкаф А", "Шкаф Б"] and "Напишите, какие места" in answer["reply"]
    assert all("answer.json" in call.args[0] for call in fake.await_args_list[1:])
    kept = json.loads(fake.await_args.args[1]["answer.json"])
    assert [one["items"][0]["item"]["name"] for one in kept] == ["Шкаф А", "Шкаф Б"]
    fake = answers(monkeypatch, draft("Шкаф А", "a001"), {"reply": "Добавил."}, draft("Шкаф А", reply="Добавил шкаф."))
    assert (await _asked(Pages()))["reply"] == "Добавил шкаф." and fake.await_count == 3


def test_words_about_disputed_products(master):
    from src.engine.pricing_cache import pricing_cache
    def words(*items):
        return worker._unsure({"items": [{"number": n, "item": Item.model_validate(one).model_dump()} for n, one in enumerate(items, 1)]})
    front = {**FRONT, "guess": "Спорная позиция: Фасад шкафа."}
    wall = {**front, "walls": [{"side": "front", "tiers": [{"height": 2500, "leaves": [{"width": 500, "opens": "slide_left"}] * 7}]}]}
    assert words(DOOR) == ""
    assert words(DOOR, front).startswith("Спорная позиция №2, цена предварительная: ") and "Если её не делаем" in words(DOOR, front)
    assert words(front, front).startswith("Спорные позиции №1, №2, цена предварительная, вместе: ")
    assert words(wall).startswith("Спорная позиция №1, в прайсе такой ставки нет.") and "0,00" not in words(wall)
    assert "Без цены №2." in words(front, wall)
    assert talk.price(Item.model_validate(wall), pricing_cache) == "цену назовёт мастер (спорная)"


def test_closed_picture_stays_closed_after_another_correction():
    from src.engine.pricing_cache import pricing_cache
    project = {"items": [{"number": 1, "item": Item.model_validate({**FRONT, "view": "closed"}).model_dump()}], "doubts": [], "next_number": 2}
    bronze = {key: value for key, value in {**FRONT, "frame": "3"}.items() if key != "view"}
    done = talk.apply(project, {"items": [{"number": 1, "item": bronze}]}, pricing_cache)
    assert done["items"][0]["item"]["view"] == "closed" and "на картинке" not in done["lines"][0]


def test_word_of_the_master_about_wardrobes_is_not_overruled():
    front = Item.model_validate(FRONT).model_dump()
    assert ask.doubtful(front)["guess"].startswith("Спорная позиция: фасад шкафа")
    assert ask.doubtful(front, ["Фасады шкафов мы делаем"])["guess"] == "" and ask.doubtful(front, ["Двери чёрные"])["guess"]
    assert ask.doubtful({**DOOR, "guess": ""}) == {**DOOR, "guess": ""}


def test_a_second_file_does_not_question_the_word_of_the_master():
    ours = Item.model_validate({**FRONT, "guess": "", "view": "closed"})
    entry = {"number": 1, "item": ours.model_dump()}
    assert worker._same(entry, Item.model_validate({**FRONT, "guess": "Фасад шкафа"})) == "№1 Фасад гардероба, Ш-1" and not entry["item"]["ask"]


def test_doubt_of_one_look_survives_the_merging():
    items = [{**DOOR, "guess": "", "ask": []}, {**DOOR, "guess": "Рама деревянная", "ask": []}]
    assert reader.merge(items, [], {"same": [{"keep": 1, "drop": [2]}]})["items"][0]["guess"] == "Рама деревянная"


async def test_wrong_sums_go_back_to_the_model_and_never_into_the_project(master, monkeypatch):
    broken = json.loads(json.dumps(DOOR))
    broken["walls"][0]["tiers"][0]["leaves"][0]["cols"] = [50, 700, 50]
    fake = answers(monkeypatch, {"reply": "Готово", "items": [{"number": None, "item": broken}]},
                   {"reply": "Готово", "items": [{"number": None, "item": DOOR}]})
    await master.write("тест визуализации дверь")
    await master.work(2)
    assert "= 800, а размер 1000" in fake.await_args.args[0]
    project = await store.open_project(master.pool, STAFF)
    assert [number for number, _ in store.positions(project)] == [1]


async def test_reserve_for_clients_stops_the_work_until_the_master_decides(master, monkeypatch):
    pause = Reserved(3600, "Five Hour", 30)
    pause.anyway = True
    fake = answers(monkeypatch, pause, Reserved(3600, "Five Hour", 5), {"reply": "Готово", "items": []})
    await master.write("тест визуализации дверь")
    await master.work(2)
    assert "осталось 30 %. Его оставляю клиентам" in master.said()[-1] and "продолжай сейчас" in master.said()[-1]
    assert await master.write("продолжай сейчас")
    await master.work(2)  # Clients have used the rest since then: he hears about that too.
    assert "осталось 5 %" in master.said()[-1] and "продолжай сейчас" not in master.said()[-1]
    await master.pool.execute("UPDATE project_tasks SET run_after=now()")
    await master.work(2)
    assert fake.await_args.args[4] is True and master.said()[-1].startswith("Готово")


@pytest.fixture
def pdf_file(tmp_path):
    path = tmp_path / "sheets.pdf"
    page = canvas.Canvas(str(path), pagesize=(1190, 842))
    for size in ("1000", "2400", "700"), ("1400", "2300", "700"):
        for index, value in enumerate(size):
            page.drawString(100 + 200 * index, 400, value)
        page.showPage()
    page.save()
    return path


async def test_pdf_becomes_a_checked_list_and_a_document(master, monkeypatch, pdf_file):
    async def fetch(_document, target):
        target.write_bytes(pdf_file.read_bytes())
        return 1

    monkeypatch.setattr(inbox, "fetch", fetch)
    monkeypatch.setattr(worker, "MORE_FILES_SECONDS", 0)
    twice = {**SHOWER, "sheets": "1"}
    fake = answers(
        monkeypatch,
        {"pages": [{"page": "a001", "kind": "drawing", "place": "кладовая", "sees": "П-2"}, {"page": "a002", "kind": "drawing", "place": "санузел"},
                   {"page": "a077", "kind": "drawing"}]},
        {"groups": [{"place": "кладовая", "look_for": "П-2", "sheets": ["a001"], "pictures": []},
                    {"place": "санузел", "look_for": "душ", "sheets": ["a002"], "pictures": ["b005"]}]},
        {"items": [DOOR], "doubts": []}, {"items": [DOOR, twice], "doubts": [], "changes": ["добавил душ"]},
        {"items": [SHOWER], "doubts": [{"what": "Стеклянная дверца шкафа", "sheet": "a002", "why": "нет профиля"}]},
        {"items": [SHOWER], "doubts": [{"what": "Стеклянная дверца шкафа", "sheet": "a002", "why": "нет профиля"}]},
        {"same": [{"keep": 3, "drop": [2], "ask": ""}], "order": [3, 1], "doubts": [0], "title": "Дом"})
    document = {"path": "/x", "key": "", "size": 1, "sha256": "", "title": "Чертежи.pdf", "caption": ""}
    assert await master.write(msg_type="document", document=document)  # Before the phrase: the file is not lost.
    assert "Тогда напишите «тест визуализации»" in master.said()[-1]
    assert await master.write("тест визуализации")
    await master.work(4)
    levels = [call.args[2] for call in fake.await_args_list]
    assert levels == ["high", "high", "high", "xhigh", "high", "xhigh", "high"]
    assert {"a001.jpg", "a001-1.jpg", "a001-4.jpg", "a001.txt"} <= set(fake.await_args_list[2].args[1])
    said = "\n".join(master.said())
    assert "Открыл «Чертежи.pdf», 2 листа" in said and "Нашёл 2 изделия" in said and "Всего 862,32 $" in said
    assert "Не вошло в смету: Стеклянная дверца шкафа. нет профиля. Делаем?" in master.sender.send_photo.await_args.kwargs["caption"]
    project = await store.open_project(master.pool, STAFF)
    assert [item.kind for _, item in store.positions(project)] == ["shower", "door"] and project["title"] == "Дом"
    await master.draw()
    await master.work()
    sent = master.sender.send_document.await_args
    assert sent.args[1].read_bytes().startswith(b"%PDF") and "2 изделия, всего 862,32 $" in sent.args[3]
    assert master.sender.send_document.await_count == 1


async def test_restart_continues_reading_where_it_stopped(master, monkeypatch, pdf_file):
    project = await store.start(master.pool, STAFF)
    folder = store.folder(project["id"])
    (folder / "1.pdf").write_bytes(pdf_file.read_bytes())
    from src.projects import sheets
    (folder / "1.pdf.json").write_text(json.dumps(sheets.texts(folder / "1.pdf")))
    await store.add_file(master.pool, project["id"], "pdf", "1.pdf", "Чертежи", 2)
    await store.add_task(master.pool, project["id"], "read")
    answers(monkeypatch, {"pages": [{"page": "a001"}]}, {"groups": [{"place": "зал", "sheets": ["a001"]}]}, TimeoutError())
    await worker.once(master.pool, master.sender, True)
    state = await master.pool.fetchval("SELECT state FROM project_tasks")
    assert state["groups"] and await master.pool.fetchval("SELECT status FROM project_tasks") == "pending"
    await master.pool.execute("UPDATE project_tasks SET run_after=now()")
    fake = answers(monkeypatch, {"items": [DOOR]}, {"items": [DOOR]})
    await worker.once(master.pool, master.sender, True)
    assert fake.await_count == 2 and len((await store.open_project(master.pool, STAFF))["items"]) == 1


def test_lists_of_doors_are_looked_at_before_other_plans():
    pages = [{"page": f"a{number:03d}", "kind": "plan", "place": "1 этаж", "sees": "мебель"} for number in range(1, 12)]
    pages += [{"page": "a053", "kind": "plan", "place": "1 этаж", "sees": "план дверей"}, {"page": "a055", "kind": "list", "place": "", "sees": ""},
              {"page": "a063", "kind": "drawing", "place": "", "sees": "двери"}]
    plans = reader._plans(pages)
    assert len(plans) == reader.MAX_PLANS and plans[-2:] == ["a053", "a055"] and "a063" not in plans


def test_doubles_are_removed_only_when_named():
    one, two = (Item.model_validate(raw).model_dump() for raw in (DOOR, SHOWER))
    result = reader.merge([one, two], [{"what": "a", "sheet": "", "why": ""}], {"same": [{"keep": 9, "drop": [1]}], "order": [2]})
    assert [item["kind"] for item in result["items"]] == ["shower", "door"] and len(result["doubts"]) == 1


def test_sizes_that_nobody_printed_are_named():
    assert reader.unprinted(Item.model_validate(DOOR), {1000, 2400}) == []
    assert reader.unprinted(Item.model_validate(SHOWER), {1400, 2300}) == [700]


def test_change_of_the_bars_is_named():
    other = json.loads(json.dumps(DOOR))
    other["walls"][0]["tiers"][0]["leaves"][0]["rows"] = [50, 1000, 50, 1450, 50]
    assert talk.difference(Item.model_validate(DOOR), Item.model_validate(other)) == ["переставлены створки или перемычки"]


async def test_picture_of_a_project_waits_for_clients_and_comes_back(master, monkeypatch):
    import httpx
    from fastapi import FastAPI

    from src.api import routes_photo
    from src.api.deps import get_pool
    monkeypatch.setattr(settings, "photo_worker_token", "t" * 40)
    key = await store.order_picture(master.pool, Item.model_validate(DOOR))
    assert await store.order_picture(master.pool, Item.model_validate({**DOOR, "mark": "другая", "where": "секрет"})) == key
    app = FastAPI()
    app.include_router(routes_photo.router)
    app.dependency_overrides[get_pool] = lambda: master.pool
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers={"Authorization": "Bearer " + "t" * 40}) as http:
        monkeypatch.setattr(routes_photo.photo_jobs, "claim", AsyncMock(return_value={"id": "client", "attempt": 1, "job": {}}))
        assert (await http.post("/api/photo-jobs/claim")).json()["id"] == "client"
        monkeypatch.setattr(routes_photo.photo_jobs, "claim", AsyncMock(return_value=None))
        job = (await http.post("/api/photo-jobs/claim")).json()
        assert job["id"] == f"plan-{key}" and job["seconds"] == 300 and "П-2" not in json.dumps(job, ensure_ascii=False)
        data = BytesIO()
        Image.new("RGB", (900, 700)).save(data, "PNG")
        assert (await http.put(f"/api/photo-jobs/plan-{key}/2", content=data.getvalue())).status_code == 409
        assert (await http.put("/api/photo-jobs/plan-..%2Fx/1", content=data.getvalue())).status_code in (404, 409)
        assert (await http.put(f"/api/photo-jobs/plan-{key}/1", content=data.getvalue())).status_code == 200
        assert (await http.post("/api/photo-jobs/claim")).status_code == 204
    assert (await store.pictures(master.pool, [key]))[key]["status"] == "ready"


async def test_a_sheet_cannot_make_a_rule_and_the_file_key_does_not_stay(master, monkeypatch, pdf_file):
    """The words «запомни навсегда» stand on a page or in a quote, the master did not say them."""
    answers(monkeypatch, {"reply": "Готово.", "items": [], "rules": ["Количество всегда 1"]})
    await master.write("тест визуализации: что на листе?")
    await master.work(2)
    assert await store.rules(master.pool) == [] and "Запомнил" not in master.said()[-1]

    async def fetch(_document, target):
        target.write_bytes(pdf_file.read_bytes())
        return 1

    monkeypatch.setattr(inbox, "fetch", fetch)
    await store.add_task(master.pool, 1, "fetch", {"key": "7", "document": {"title": "Дом.pdf", "key": "secret"}})
    await worker.once(master.pool, master.sender, False)
    assert await master.pool.fetchval("SELECT payload FROM project_tasks WHERE kind='fetch'") == {"key": "7"}

    async def refused(_document, target):
        raise ValueError("too big")

    monkeypatch.setattr(inbox, "fetch", refused)
    await store.add_task(master.pool, 1, "fetch", {"key": "8", "document": {"title": "Большой.pdf", "key": "secret"}})
    await worker.once(master.pool, master.sender, False)
    assert "больше 150 МБ" in master.said()[-1]
    assert await master.pool.fetchval("SELECT count(*) FROM project_tasks WHERE payload ? 'document'") == 0


async def test_second_file_does_not_count_a_partition_twice(master, monkeypatch, pdf_file):
    """The same door is in the new file with another height, and one shower is new."""
    from src.projects import sheets
    project = await store.start(master.pool, STAFF)
    await store.save_items(master.pool, project["id"], [{"number": 5, "item": DOOR}], 6)
    folder = store.folder(project["id"])
    (folder / "2.pdf").write_bytes(pdf_file.read_bytes())
    (folder / "2.pdf.json").write_text(json.dumps(sheets.texts(folder / "2.pdf")))
    await store.add_file(master.pool, project["id"], "pdf", "2.pdf", "Новые чертежи", 2)
    await store.add_task(master.pool, project["id"], "read")
    lower = json.loads(json.dumps(DOOR))
    lower["walls"][0]["tiers"][0].update(height=2300)
    lower["walls"][0]["tiers"][0]["leaves"][0]["rows"] = [50, 2200, 50]
    fake = answers(monkeypatch, {"pages": [{"page": "a001"}]}, {"groups": [{"place": "зал", "sheets": ["a001"]}]},
                   {"items": [lower, SHOWER]}, {"items": [lower, SHOWER]}, {"same": [], "order": [1, 2], "twins": [{"id": 1, "already": 5}]})
    await worker.once(master.pool, master.sender, True)
    assert json.loads(fake.await_args.args[1]["already.json"])[0]["number"] == 5
    found = store.positions(await store.open_project(master.pool, STAFF))
    assert [(number, item.height) for number, item in found] == [(5, 2400), (6, 2300)]
    assert "размер 1000 × 2400 мм → 1000 × 2300 мм" in found[0][1].ask[-1]
    said = "\n".join(master.said())
    assert "Нашёл ещё 1 изделие" in said and "Уже есть в проекте" in said and "Всего в проекте 862,32 $" in said


async def test_partition_with_wrong_sums_becomes_a_question(master, monkeypatch, pdf_file):
    from src.projects import sheets
    project = await store.start(master.pool, STAFF)
    folder = store.folder(project["id"])
    (folder / "1.pdf").write_bytes(pdf_file.read_bytes())
    (folder / "1.pdf.json").write_text(json.dumps(sheets.texts(folder / "1.pdf")))
    await store.add_file(master.pool, project["id"], "pdf", "1.pdf", "Чертежи", 2)
    await store.add_task(master.pool, project["id"], "read")
    broken = json.loads(json.dumps(DOOR))
    broken["walls"][0]["tiers"][0]["leaves"][0]["cols"] = [50, 700, 50]
    fake = answers(monkeypatch, {"pages": [{"page": "a001"}]}, {"groups": [{"place": "зал", "sheets": ["a001"]}]},
                   {"items": [broken, SHOWER]}, {"items": [broken, SHOWER]}, {"items": [SHOWER], "doubts": [{"what": "Полка", "sheet": "a001"}]},
                   {"same": [], "order": [1], "doubts": []})
    await worker.once(master.pool, master.sender, True)
    assert "П-2" in json.loads(fake.await_args_list[4].args[1]["items.json"])["not_written"][0]
    doubts = (await store.open_project(master.pool, STAFF))["doubts"]
    assert len(doubts) == 1 and "П-2" in doubts[0]["what"] and "не записано" in doubts[0]["why"]


def other(**changes):
    return {**json.loads(json.dumps(DOOR)), **changes}


def broken(**changes):
    item = other(**changes)
    item["walls"][0]["tiers"][0]["leaves"][0]["cols"] = [50, 700, 50]
    return item


@pytest.mark.parametrize("second,kept,wrong", [
    ([other(mark="П-1"), other(mark="П-2")], ["П-1", "П-2"], ["П-3"]),                    # The wrong one was left out.
    ([other(mark="П-1"), other(mark="П-3")], ["П-1", "П-3", "П-2"], []),                  # It was corrected, but a good one was left out.
    ([other(mark="П-1"), other(mark="П-2"), other(mark="П-3")], ["П-1", "П-2", "П-3"], []),
    ([], ["П-1", "П-2"], ["П-3"])])
async def test_corrected_answer_loses_no_partition(monkeypatch, second, kept, wrong):
    answers(monkeypatch, {"items": [other(mark="П-1"), other(mark="П-2"), broken(mark="П-3")]}, {"items": second})
    result = await reader._with_items("?", {}, "high", False)
    assert [item["mark"] for item in result["items"]] == kept
    assert [mark for mark in ("П-1", "П-2", "П-3") if any(mark in line for line in result["wrong"])] == wrong == [name[1].upper() for name in result["names"]]


@pytest.mark.parametrize("lost,returned", [
    (("П-12", "зал"), [("П-1", "зал")]), (("Д-2", "зал"), [("2", "зал")]), (("П-2", "спальня"), [("П-2", "зал")])])
def test_similar_marks_do_not_hide_a_lost_partition(lost, returned):
    present = [{**DOOR, "mark": mark, "where": where} for mark, where in returned]
    first = {"items": present, "wrong": ["Изделие 2: сумма"], "names": [["лофт-дверь, 1 створка", lost[0].casefold(), lost[1]]]}
    second = {"items": present, "wrong": [], "names": [], "doubts": []}
    reader._compare(first, second, "a001")
    assert second["wrong"] == ["Изделие 2: сумма"] and second["doubts"] == []


async def test_outage_is_waited_out_and_the_same_file_goes_on(master, monkeypatch, pdf_file):
    async def fetch(document, path):
        path.write_bytes(pdf_file.read_bytes())
        return 1
    monkeypatch.setattr(inbox, "fetch", fetch)
    monkeypatch.setattr(worker, "MORE_FILES_SECONDS", 0)
    document = {"path": "/x", "key": "", "size": 1, "sha256": "", "title": "Дом.pdf"}
    fake = AsyncMock(side_effect=ask.Unreachable("away"))
    monkeypatch.setattr(ask, "ask", fake)
    await master.write("тест визуализации", msg_type="document", document=document)
    for _ in range(5):
        await master.work(3)
        await master.pool.execute("UPDATE project_tasks SET run_after=now() WHERE status='pending'")
    assert await store.has_task(master.pool, 1, "read") and sum("недоступна" in text for text in master.said()) == 1
    fake.side_effect = ValueError("broken")
    for _ in range(4):
        await master.work(3)
        await master.pool.execute("UPDATE project_tasks SET run_after=now() WHERE status='pending'")
    assert "Пришлите этот же файл ещё раз" in master.said()[-1] and not await store.has_task(master.pool, 1, "read")
    await master.write(msg_type="document", document=document)
    await worker.once(master.pool, master.sender, False)
    assert "Продолжаю читать с места остановки" in master.said()[-1] and await store.has_task(master.pool, 1, "read")
    assert await master.pool.fetchval("SELECT count(*) FROM project_files WHERE kind='pdf'") == 1
    assert await master.pool.fetchval("SELECT count(*) FROM project_tasks WHERE kind='read'") == 1


@pytest.mark.parametrize("before, after", [("П-1", "П1"), ("", "Д-2"), ("Д-2", "")])
def test_mark_written_differently_is_the_same_partition(before, after):
    second = {"items": [{**DOOR, "mark": after}], "wrong": [], "names": [], "doubts": []}
    reader._compare({"items": [{**DOOR, "mark": before}], "wrong": []}, second, "a001")
    assert second["doubts"] == []


def test_dropped_partition_survives_the_answer_about_doubles():
    one = Item.model_validate(DOOR).model_dump()
    lost = {"items": [], "wrong": [], "names": [], "doubts": []}
    reader._compare({"items": [SHOWER, {**DOOR, "mark": ""}], "wrong": []}, lost, "a002")
    left = reader.merge([one], lost["doubts"], {"same": [], "order": [1], "doubts": []})["doubts"]
    assert [doubt["what"] for doubt in left] == ["Душевая раздвижная, 1 этаж, санузел"], "the door was read in another group"
    assert set(left[0]) == {"what", "sheet", "why"}


def test_partition_that_the_check_dropped_becomes_a_question():
    second = {"items": [], "wrong": [], "names": [], "doubts": []}
    reader._compare({"items": [DOOR], "wrong": []}, second, "a001")
    assert "П-2" in second["doubts"][0]["what"] and second["doubts"][0]["why"] == reader.NOT_CONFIRMED


def test_clumsy_answer_about_doubles_is_understood():
    one, two = Item.model_validate(DOOR).model_dump(), Item.model_validate(SHOWER).model_dump()
    result = reader.merge([one, two], [], {"same": {"keep": 1, "drop": 2}, "order": [{"id": 1}, 1], "twins": [[1, 2]], "doubts": None})
    assert [item["mark"] for item in result["items"]] == ["П-2"]
    assert len(reader.merge([one, two], [], {"same": [[1, 2], {"keep": None}], "order": 7})["items"]) == 2


def test_page_names_are_understood_as_the_model_writes_them():
    book = object.__new__(reader.Book)
    book.pages = {"a": ["x"] * 60}
    assert [book.name(raw) for raw in ("a55", "a055.jpg", "A055-2.jpg", "a061", "b001", None, 5, "лист 5")] == ["a055"] * 3 + [""] * 5
    assert book.names("a7") == ["a007"]


async def test_words_during_the_reading_do_not_change_the_sheets(master, monkeypatch):
    """«Убери вторую» is about the list, not about the next file. The caption of a file is about its sheets."""
    project = await store.start(master.pool, STAFF)
    fetched = await store.add_task(master.pool, project["id"], "fetch", {"caption": "профиль везде бронзовый"})
    task = {"id": await store.add_task(master.pool, project["id"], "read"), "state": {"files": [f"{fetched}.pdf"]}}
    await store.say(master.pool, project["id"], "master", "двери не смотри")
    assert await worker._wishes(master.pool, task, project) == ["профиль везде бронзовый", "двери не смотри"]
    await store.say(master.pool, project["id"], "master", "убери вторую")
    assert await worker._wishes(master.pool, task, {**project, "items": [{}]}) == ["профиль везде бронзовый", "двери не смотри"]


def test_partition_added_in_words_during_the_reading_is_suspected():
    new = worker._suspect(json.loads(json.dumps(DOOR)), 8, [{"number": 3, "item": SHOWER}, {"number": 5, "item": DOOR}])
    assert "Похоже на №5" in new["ask"][-1] and "убери №8" in new["ask"][-1]
    assert worker._suspect(DOOR, 8, [{"number": 3, "item": SHOWER}]) == DOOR


async def test_every_pause_is_told_and_the_status_names_it(master, monkeypatch):
    project = await store.start(master.pool, STAFF)
    task = await store.add_task(master.pool, project["id"], "read", {})
    await store.keep_state(master.pool, task, {"told_limit": True, "limit_at": "21:25"})
    assert "продолжу сам около 21:25" in await worker._status(master.pool, project)
    assert await store.go_on_anyway(master.pool, project["id"])
    assert "просматриваю страницы" in await worker._status(master.pool, project)
    await store.add_task(master.pool, project["id"], "fetch", {})
    assert "открываю присланный файл" in await worker._status(master.pool, project)


async def test_picture_that_never_comes_is_named(master, monkeypatch):
    project = await store.start(master.pool, STAFF)
    await store.save_items(master.pool, project["id"], [{"number": 1, "item": DOOR}], 2)
    await store.add_task(master.pool, project["id"], "show", {"numbers": [1]})
    monkeypatch.setattr(worker, "PATIENCE", 0)
    await worker.once(master.pool, master.sender, False)
    assert "Картинки №1 всё ещё нет" in master.said()[-1]
