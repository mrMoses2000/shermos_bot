"""Conversations for the owner: in the cabinet, as a file and in WhatsApp. Invented people, a real database, no model."""
import json
import os
import re
from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pypdfium2
import pytest
from PIL import Image

from src.api.app import create_app
from src.api.auth import create_access_token
from src.chats import ask, files, mode, pdf, store, words
from src.config import settings
from src.db import postgres
from src.engine import visit_decisions
from src.engine.business import due_followups
from src.engine.voice import MARK
from src.llm.manager_prompt_builder import build_manager_prompt
from src.llm.quota import OutOfQuota
from src.models import Job
from src.projects import mode as project_mode
from src.queue import worker
from tests.test_project_mode import Redis

OWNER, MASTER = 996700000001, 996700000002
AZAMAT, NURGUL = 996700000101, 996700000202
ORDER = "11111111-2222-4333-8444-555555555555"


# ─── Words ───────────────────────────────────────────────────────────────

def test_notes_for_the_model_are_written_for_people():
    note = ("[Картинка клиента, чертёж. Видно: форма — Прямая; раздвижная дверь. Коды: shape=Прямая, partition_type=sliding_2. Размеры с чертежа: "
            "ширина 1,4 м. Прочитано неуверенно, переспроси: высота 2,3 м. На чертеже нет: длины боковой стены. Спроси. Коды размеров: width_a=1.4, height=2.3.]")
    one, = words.parts("user", f"вот чертёж\n{note}")
    assert one["text"] == "вот чертёж" and one["picture"]
    assert one["note"] == ("Чертёж. Видно: форма — Прямая; раздвижная дверь. Размеры с чертежа: ширина 1,4 м. Прочитано неуверенно: высота 2,3 м. "
                           "На чертеже нет: длины боковой стены.")


def test_messages_that_were_joined_are_shown_one_by_one():
    voice, answer = words.parts("user", "[Голосовое сообщение, записано словами]\nТри метра\n[Клиент отвечает на сообщение «Какая высота?»]\nдва семьдесят")
    assert (voice["voice"], voice["text"]) == (True, "Три метра")
    assert (answer["voice"], answer["quote"], answer["text"]) == (False, "Какая высота?", "два семьдесят")
    unheard, = words.parts("user", "[Голосовое сообщение клиента расслышать не удалось]")
    assert unheard["voice"] and "не расслышал" in unheard["note"] and not unheard["text"]


def test_a_picture_of_the_bot_and_an_order_link():
    one, = words.parts("assistant", "[Картинка: вид в интерьере, открыто] И то же самое в открытом виде.")
    assert one["picture"] == "вид в интерьере, открыто" and one["text"] == "И то же самое в открытом виде."
    link, = words.parts("assistant", "Расчёт здесь: https://shop.test/o/secret-token")
    assert "secret-token" not in link["text"]
    assert words.line("user", "[Голосовое сообщение клиента расслышать не удалось]") == "голосовое сообщение"


@pytest.mark.parametrize("said", ["переписки", "Переписки", "покажи переписки", "Режим переписок", "все переписки", "переписка.", "«переписки»"])
def test_the_word_opens_the_mode(said):
    assert words.OPENS.fullmatch(said)


@pytest.mark.parametrize("said", ["покажи переписку с Азаматом", "закрой переписки", "какие были переписки сегодня"])
def test_a_question_is_not_the_bare_word(said):
    assert not words.OPENS.fullmatch(said)


# ─── The file ────────────────────────────────────────────────────────────

def _message(side="client", text="", **more):
    return {"id": "1", "at": datetime(2026, 12, 24, 4, 5, tzinfo=UTC), "side": side, "text": text, "quote": "", "note": "", "voice": False,
            "picture": False, "images": [], "audio": None, **more}


PERSON = {"chat_id": AZAMAT, "name": "Азамат", "phone": "+996 700 000 101", "address": "", "stage_words": "расчёта ещё нет", "order": ""}


def _pages(path):
    document = pypdfium2.PdfDocument(str(path))
    return [document[index].get_textpage().get_text_range() for index in range(len(document))]


def test_the_file_holds_every_word_also_of_a_very_long_message(tmp_path):
    long = " ".join(f"слово{number}" for number in range(1500))
    target = tmp_path / "a.pdf"
    pdf.build(str(target), PERSON, [_message(text="Өлчөөгө качан келесиздер? 👍"), _message("company", long)], {})
    pages = _pages(target)
    whole = " ".join(" ".join(pages).split())
    assert len(pages) > 1 and "Өлчөөгө качан келесиздер?" in whole
    assert all(f"слово{number}" in whole for number in range(1500))


def test_smileys_and_long_addresses_do_not_break_the_file(tmp_path):
    assert pdf.printable("Хорошо 👍🙂") == "Хорошо"
    assert pdf.printable("👍") == "(смайлик)"
    assert pdf.printable("a → b") == "a — b"
    for row in pdf.lines("https://example.test/" + "x" * 400, "R", 10, 200):
        assert pdf.pdfmetrics.stringWidth(row, "R", 10) <= 200
    broken = tmp_path / "b.jpg"
    broken.write_bytes(b"not a picture")
    pdf.build(str(tmp_path / "b.pdf"), PERSON, [_message(picture=True, images=["b"])], {"b": broken})
    assert "файл не сохранился" in _pages(tmp_path / "b.pdf")[0]


# ─── Everything below needs the database ─────────────────────────────────

@pytest.fixture
async def shop(reset_integration_db, pg_pool_integration, monkeypatch, tmp_path):
    pool = pg_pool_integration
    await pool.execute("TRUNCATE chat_messages, orders, projects RESTART IDENTITY CASCADE")
    for key, value in {"waha_url": "http://waha.test", "owner_numbers": f"{OWNER}, 996700000009", "manager_whatsapp_numbers": f"{OWNER},{MASTER}",
                       "timezone": "Asia/Bishkek", "jwt_secret": "t" * 40, "mini_app_url": "https://cabinet.test/", "renders_dir": str(tmp_path)}.items():
        monkeypatch.setattr(settings, key, value)
    for phone in (OWNER, MASTER):
        await postgres.upsert_manager(pool, str(phone))
    await postgres.create_client(pool, AZAMAT, "Азамат", "")
    await postgres.create_client(pool, NURGUL, "Нургуль", "")
    now = datetime.now(UTC).replace(microsecond=0)
    numbers = iter(range(1, 10_000))

    async def came(chat_id, text, ago, body=None, path=None, mime=None):
        number = next(numbers)
        await pool.execute("INSERT INTO processed_updates(telegram_update_id, status) VALUES ($1, 'completed')", number)
        await pool.execute("""
            INSERT INTO inbound_events(telegram_update_id, chat_id, user_id, text, raw_update, channel, media_path, media_mime, created_at)
            VALUES ($1, $2, $2, $3, $4, 'whatsapp', $5, $6, $7)""",
            number, chat_id, text, {"text": text if body is None else body}, path, mime, now - timedelta(minutes=ago))

    async def talked(chat_id, role, text, ago):
        await pool.execute("INSERT INTO chat_messages(chat_id, role, text, created_at) VALUES ($1, $2, $3, $4)",
                           chat_id, role, text, now - timedelta(minutes=ago))

    async def told(chat_id, text, ago, bot_type="client", key=None):
        await pool.execute("""
            INSERT INTO outbound_events(chat_id, bot_type, reply_text, status, idempotency_key, created_at, channel) VALUES ($1, $2, $3, 'sent', $4, $5, 'whatsapp')""",
            chat_id, bot_type, text, key or f"k{next(numbers)}", now - timedelta(minutes=ago))

    def file(name, ago=0):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (80, 60), "grey").save(path, "JPEG")
        at = (now - timedelta(minutes=ago)).timestamp()
        os.utime(path, (at, at))
        return path

    sender = SimpleNamespace(channel="whatsapp", send_message=AsyncMock(return_value="id"), send_document=AsyncMock(), send_chat_action=AsyncMock())
    redis = Redis()

    def job(text, chat_id=OWNER, **raw):
        return Job(channel="whatsapp", update_id=next(numbers), chat_id=chat_id, user_id=chat_id, phone_e164=str(chat_id), text=text, bot_type="manager",
                   raw_update={"text": text, **raw})

    async def write(text, chat_id=OWNER, **raw):
        return await mode.handle(job(text, chat_id, **raw), pool, redis, sender)

    yield SimpleNamespace(pool=pool, came=came, talked=talked, told=told, file=file, sender=sender, redis=redis, write=write, job=job, now=now,
                          said=lambda: [call.args[2] for call in sender.send_message.await_args_list])


async def _two_people(shop):
    await shop.talked(AZAMAT, "user", "Сколько стоит перегородка?", 200)
    await shop.talked(AZAMAT, "assistant", "Подскажите размеры.", 199)
    await shop.talked(NURGUL, "user", "Когда приедет мастер?", 20)


def _chosen(monkeypatch, *answers):
    fake = AsyncMock(side_effect=list(answers))
    monkeypatch.setattr(ask, "call_llm", fake)
    return fake


@pytest.mark.integration
async def test_nothing_of_the_conversation_is_lost_and_nothing_is_told_twice(shop):
    voice = "a" * 32 + ".ogg"
    (shop.file("voice/" + voice)).write_bytes(b"OggS")
    drawing = "b" * 32 + ".jpg"
    shop.file("incoming/" + drawing)
    await shop.came(AZAMAT, "Пользователь отправил в WhatsApp голосовое сообщение.", 60, body="", path=voice, mime="audio/ogg")
    await shop.talked(AZAMAT, "user", "[Голосовое сообщение, записано словами]\nХочу перегородку\nвот так\n[Картинка клиента. Видно: форма — Прямая. Коды: shape=Прямая.]", 60)
    await shop.came(AZAMAT, "вот так", 59, path=drawing, mime="image/jpeg")
    await shop.talked(AZAMAT, "assistant", "Готово! (ссылка на страницу заказа) Итого 100 $", 58)
    await shop.told(AZAMAT, "Готово! https://cabinet.test/o/token Сюда входит всё. 100 $", 58, key="quote:1")
    await shop.told(AZAMAT, "Мастер предлагает приехать завтра в 15:00. Переносим?", 40)
    await shop.came(AZAMAT, "да, подходит", 39)
    await shop.told(AZAMAT, "Чужое, для мастера", 38, bot_type="manager")
    line = await store.timeline(shop.pool, AZAMAT)
    assert [(one["side"], one["text"]) for one in line] == [
        ("client", "Хочу перегородку\nвот так"), ("company", "Готово! (ссылка на страницу заказа) Итого 100 $"),
        ("company", "Мастер предлагает приехать завтра в 15:00. Переносим?"), ("client", "да, подходит")]
    assert line[0]["audio"] == voice and line[0]["images"] == [drawing] and line[0]["note"] == "Видно: форма — Прямая."
    assert len({one["id"] for one in line}) == len(line)


@pytest.mark.integration
async def test_the_conversation_survives_the_wish_to_forget_it(shop):
    await shop.came(AZAMAT, "Сколько стоит?", 60)
    await shop.talked(AZAMAT, "user", "Сколько стоит?", 60)
    await shop.told(AZAMAT, "Подскажите размеры.", 59)
    await shop.talked(AZAMAT, "assistant", "Подскажите размеры.", 59)
    await postgres.clear_chat_messages(shop.pool, AZAMAT)
    assert [one["text"] for one in await store.timeline(shop.pool, AZAMAT)] == ["Сколько стоит?", "Подскажите размеры."]
    person, = await store.people(shop.pool)
    assert person["name"] == "Азамат" and not person["waits"] and person["last_words"] == "Подскажите размеры."


async def _seen(shop, chat_id=AZAMAT):
    return [(one["side"][:3], one["text"], one["note"], one["voice"], one["audio"], one["images"]) for one in await store.timeline(shop.pool, chat_id)]


@pytest.mark.integration
async def test_what_the_bot_has_not_answered_yet_is_there_too(shop):
    old, new, photo, second = f"{'a' * 32}.ogg", f"{'b' * 32}.ogg", f"{'c' * 32}.jpg", f"{'d' * 32}.jpg"
    for name in (f"voice/{old}", f"voice/{new}", f"incoming/{photo}", f"incoming/{second}"):
        shop.file(name)
    sound, image = "Пользователь отправил в WhatsApp голосовое сообщение.", "Пользователь отправил в WhatsApp изображение."
    await shop.came(AZAMAT, sound, 300, "", old, "audio/ogg")
    await shop.talked(AZAMAT, "user", f"{MARK}\nНужна перегородка. Когда приедет мастер?", 300)
    await shop.came(AZAMAT, image, 290, "", photo, "image/jpeg")
    await shop.talked(AZAMAT, "user", f"{image}\n[Картинка клиента. Видно: дверь.]", 290)
    await shop.talked(AZAMAT, "assistant", "Завтра.", 289)
    for ago, text in ((280, "Здравствуйте"), (30, "Здравствуйте"), (29, "Да")):
        await shop.came(AZAMAT, text, ago)
    await shop.talked(AZAMAT, "user", "Здравствуйте", 280)
    await shop.came(AZAMAT, sound, 20, "", new, "audio/ogg")
    await shop.came(AZAMAT, image, 10, "", second, "image/jpeg")
    seen = await _seen(shop)
    assert [one[1] for one in seen] == ["Нужна перегородка. Когда приедет мастер?", "", "Завтра.", "Здравствуйте", "Здравствуйте", "Да", "", ""]
    assert [one[4] for one in seen if one[3]] == [old, new] and [one[5] for one in seen if one[5]] == [[photo], [second]]


@pytest.mark.integration
async def test_two_turns_of_the_same_seconds_do_not_mix(shop):
    pictures = [f"{letter * 32}.jpg" for letter in "abc"]
    image = "Пользователь отправил в WhatsApp изображение."
    for name in pictures:
        shop.file(f"incoming/{name}")
    for ago, text in ((10, "да"), (10 - 3 / 60, "Спасибо")):
        await shop.came(AZAMAT, text, ago)
        await shop.talked(AZAMAT, "user", text, ago - .001)
    for ago, name in zip((5, 5 - 1 / 60, 5 - 3 / 60), pictures):
        await shop.came(AZAMAT, image, ago, "", name, "image/jpeg")
    await shop.talked(AZAMAT, "user", f"{image}\n{image}\n[Картинка клиента. Видно: первая.]", 5)
    await shop.talked(AZAMAT, "user", f"{image}\n[Картинка клиента. Видно: третья.]", 5 - 3 / 60)
    assert [(one[1], one[2], one[5]) for one in await _seen(shop)] == [
        ("да", "", []), ("Спасибо", "", []), ("", "Видно: первая.", pictures[:2]), ("", "Видно: третья.", pictures[2:])]


@pytest.mark.integration
async def test_a_photo_then_a_voice_in_one_turn(shop):
    photo, sound = f"{'c' * 32}.jpg", f"{'a' * 32}.ogg"
    shop.file(f"incoming/{photo}"), shop.file(f"voice/{sound}")
    image = "Пользователь отправил в WhatsApp изображение."
    await shop.came(AZAMAT, "Здравствуйте", 10)
    await shop.came(AZAMAT, image, 9.9, "", photo, "image/jpeg")
    await shop.came(AZAMAT, "Пользователь отправил в WhatsApp голосовое сообщение.", 9.8, "", sound, "audio/ogg")
    await shop.talked(AZAMAT, "user", f"Здравствуйте\n{image}\n{MARK}\nвот такую хочу\n[Картинка клиента. Видно: чёрный профиль.]", 10)
    assert await _seen(shop) == [("cli", "Здравствуйте", "Видно: чёрный профиль.", False, None, [photo]), ("cli", "вот такую хочу", "", True, sound, [])]


@pytest.mark.integration
async def test_after_the_wish_to_forget_everything_stands_where_it_was(shop):
    sounds = [f"{letter * 32}.ogg" for letter in "abc"]
    text = "Пользователь отправил в WhatsApp голосовое сообщение."
    for name, ago in zip(sounds, (100, 90, 5)):
        shop.file(f"voice/{name}")
        await shop.came(AZAMAT, text, ago, "", name, "audio/ogg")
    await shop.came(AZAMAT, "/clear", 6)
    await shop.talked(AZAMAT, "user", f"{MARK}\nДушевая, метр на два", 5)
    await postgres.create_order(shop.pool, ORDER, AZAMAT, {}, {}, {"total_price": 1, "currency": "USD"})
    shop.file(f"{ORDER}/photo_1.jpg", 80)
    seen = await _seen(shop)
    assert [one[4] for one in seen if one[4]] == sounds and [one[1] for one in seen] == ["", "", "", "/clear", "Душевая, метр на два"]
    assert seen[2][0] == "com" and seen[2][5] == [f"{ORDER}-1"]


@pytest.mark.integration
async def test_a_line_for_the_model_is_not_shown_as_a_message(shop):
    await shop.talked(AZAMAT, "assistant", "Замер №5 перенесён на 21.12 15:00.", 5)
    await shop.told(AZAMAT, "Договорились, мастер приедет 21 декабря в 15:00.", 5, key="visit:5")
    assert [one[1] for one in await _seen(shop)] == ["Договорились, мастер приедет 21 декабря в 15:00."]


@pytest.mark.integration
async def test_old_conversations_are_found_too(shop, cabinet, monkeypatch):
    from src.api import routes_chats
    await _two_people(shop)
    monkeypatch.setattr(routes_chats, "NEWEST", 1)
    listed = (await cabinet("/api/chats")).json()
    assert [one["name"] for one in listed["items"]] == ["Нургуль"] and listed["more"]
    for words in ("азам", "0 101", "996700000101"):
        found = (await cabinet(f"/api/chats?q={words}")).json()
        assert [one["name"] for one in found["items"]] == ["Азамат"] and not found["more"], words
    assert (await cabinet("/api/chats?q=%25")).json()["items"] == []
    monkeypatch.setattr(ask, "ROWS", 1)
    model = _chosen(monkeypatch, '{"action":"list","people":[],"title":"Ждут"}')
    assert await shop.write("кто ждёт в переписках?") and "среди последних 1." in shop.said()[-1]
    monkeypatch.setattr(ask, "ROWS", 2)
    everybody = [dict(PERSON, chat_id=n, name=name) for n, name in enumerate(("А", "Б", "Азамат", "Вера"), 1)]
    assert [one["name"] for one in ask.rows_for("покажи переписку с Азаматом", everybody)] == ["А", "Азамат"]
    assert model.await_count == 1


@pytest.mark.integration
async def test_every_drawn_picture_stands_at_its_own_message(shop):
    await postgres.create_order(shop.pool, ORDER, AZAMAT, {"partition_type": "sliding_2", "width_a": 3, "height": 2.6}, {}, {"total_price": 1170, "currency": "USD"})
    for name, ago in {"photo_1.jpg": 100, "photo_1_open.jpg": 99, "photo_2.jpg": 50}.items():
        shop.file(f"{ORDER}/{name}", ago)
    for text, ago in (("[Картинка: вид в интерьере, закрыто] А", 98), ("[Картинка: вид в интерьере, открыто] Б", 97), ("[Картинка: вид в интерьере] В", 49)):
        await shop.talked(AZAMAT, "assistant", text, ago)
    assert [one["images"] for one in await store.timeline(shop.pool, AZAMAT)] == [[f"{ORDER}-1"], [f"{ORDER}-1-open"], [f"{ORDER}-2"]]
    assert (await store.media_file(shop.pool, AZAMAT, f"{ORDER}-1-open")).name == "photo_1_open.jpg"
    person, = await store.people(shop.pool)
    assert person["stage"] == "open" and person["stage_words"] == "есть расчёт, замера нет" and "1\u00a0170\u00a0$" in person["order"]


@pytest.mark.integration
async def test_waits_only_when_his_words_are_the_last(shop):
    await _two_people(shop)
    assert [(one["name"], one["waits"]) for one in await store.people(shop.pool)] == [("Нургуль", True), ("Азамат", False)]
    await shop.told(NURGUL, "Мастер приедет завтра в 10:00.", 1)  # A notice that the dialogue does not keep.
    assert not (await store.person(shop.pool, NURGUL))["waits"]


@pytest.mark.integration
async def test_commands_of_a_colleague_are_no_conversation(shop):
    await postgres.create_client(shop.pool, OWNER, "Владелец", "")
    await shop.came(OWNER, "подтверди замер 5", 5)
    assert await store.people(shop.pool) == []
    await shop.talked(OWNER, "user", "проверяю бота", 4)
    await shop.came(OWNER, "отмени замер 6", 3)
    person, = await store.people(shop.pool)
    assert person["colleague"] and [one["text"] for one in await store.timeline(shop.pool, OWNER)] == ["проверяю бота"]


@pytest.mark.parametrize("title", ["Войдите mirstekla-login.example/k", "Позвоните 0700 11 22 33", "см. www.evil.test"])
async def test_words_of_a_client_bring_no_address_into_our_message(monkeypatch, title):
    _chosen(monkeypatch, json.dumps({"action": "list", "people": [], "title": title}), "Пишите на wa.me/123 и mirstekla-login.example/k. Проём 1.5 на 2.6 м.")
    assert await ask.choose("кто писал", [], []) == ("list", [], "")
    monkeypatch.setattr(ask.store, "timeline", AsyncMock(return_value=[]))
    said = await ask.about(None, "чего хотел", [{"chat_id": 1, "name": "А", "phone": "+1", "stage_words": "x"}])
    assert "wa.me" not in said and "example" not in said and "Проём 1.5 на 2.6 м." in said


# ─── The cabinet ─────────────────────────────────────────────────────────

@pytest.fixture
async def cabinet(shop):
    app = create_app()
    app.state.pg_pool = shop.pool
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        async def get(path, phone=OWNER, **more):
            return await client.get(path, headers={"Authorization": "Bearer " + create_access_token({"sub": str(phone)}), **more} if phone else {})
        yield get


@pytest.mark.integration
async def test_the_list_is_for_the_owner_and_a_master_reads_through_a_visit(shop, cabinet, monkeypatch):
    await _two_people(shop)
    visit = await shop.pool.fetchval("""INSERT INTO measurements(client_chat_id, scheduled_time, address, status)
                                        VALUES ($1, now() + interval '2 days', 'А', 'confirmed') RETURNING id""", AZAMAT)
    for path in ("/api/chats", f"/api/chats/{AZAMAT}", f"/api/chats/{AZAMAT}/file", f"/api/chats/{AZAMAT}/media/x.jpg"):
        assert (await cabinet(path, MASTER)).status_code == 403, path
        assert (await cabinet(path, MASTER, Host="test/api/measurements")).status_code == 403, path  # The name of the server opens nothing.
        assert (await cabinet(path, None)).status_code == 401, path
    assert [one["name"] for one in (await cabinet("/api/chats")).json()["items"]] == ["Нургуль", "Азамат"]
    talk = await cabinet(f"/api/measurements/{visit}/chat", MASTER)
    assert talk.status_code == 200 and [one["side"] for one in talk.json()["messages"]] == ["client", "company"]
    assert talk.json()["person"]["stage"] == "visit"
    made = []
    real = files.make

    async def make(*args):
        made.append((await real(*args))[0])
        return made[-1], 1
    monkeypatch.setattr(files, "make", make)
    document = await cabinet(f"/api/measurements/{visit}/chat/file", MASTER, Range="bytes=999999999-")
    assert made and not made[0].exists()
    assert document.content.startswith(b"%PDF") and document.headers["cache-control"].startswith("private")
    assert (await cabinet("/api/measurements/999/chat", MASTER)).status_code == 404
    assert (await cabinet("/api/chats/996700000999")).status_code == 404


@pytest.mark.integration
async def test_undecided_are_clients_without_a_visit_and_without_an_agreed_order(shop, cabinet, monkeypatch):
    from src.api import routes_chats

    async def names(more=""):
        reply = (await cabinet("/api/chats?undecided=true" + more)).json()
        return [one["name"] for one in reply["items"]], reply["more"]

    await _two_people(shop)
    await postgres.create_client(shop.pool, OWNER, "Владелец", "")
    await shop.talked(OWNER, "user", "проверяю бота", 4)
    assert (await cabinet("/api/chats?undecided=true", MASTER)).status_code == 403
    assert await names() == (["Нургуль", "Азамат"], False)  # A colleague is no client.
    visit = await shop.pool.fetchval("""INSERT INTO measurements(client_chat_id, scheduled_time, address, status)
                                        VALUES ($1, now() + interval '2 days', 'А', 'confirmed') RETURNING id""", NURGUL)
    monkeypatch.setattr(routes_chats, "NEWEST", 1)
    # Newer people who already have a visit do not push an older one out of the list.
    assert await names() == (["Азамат"], False) and await names("&q=нург") == ([], False)
    await shop.pool.execute("UPDATE measurements SET status='cancelled' WHERE id=$1", visit)
    assert await names() == (["Нургуль"], True)
    order = await postgres.create_order(shop.pool, "11111111-2222-4333-8444-555555555555", NURGUL,
                                        {"shape": "Прямая", "width_a": 3, "height": 2.6}, {}, {"total_price": 1170})
    assert await names() == (["Нургуль"], True)  # A price alone settles nothing.
    await postgres.update_order_status(shop.pool, order["request_id"], "confirmed")
    assert await names() == (["Азамат"], False)


@pytest.mark.integration
async def test_an_open_page_gets_the_whole_answer_only_when_something_is_new(shop, cabinet, monkeypatch):
    from src.api import routes_chats

    await _two_people(shop)
    base = f"/api/chats/{AZAMAT}"
    for path in (base, "/api/chats", "/api/chats?undecided=true"):
        ask_with = path + ("&" if "?" in path else "?") + "seen="
        first = (await cabinet(path)).json()
        assert (await cabinet(ask_with + first["mark"])).json() == {"same": True}, path
        assert (await cabinet(ask_with + "0" * 24)).json() == first, path
    talk = (await cabinet(base)).json()
    said = []
    monkeypatch.setattr(routes_chats.logger, "info", lambda event, extra=None: said.append(event))
    await cabinet(base + "?seen=" + talk["mark"])
    assert not said  # «The same» shows nobody's words, so there is nothing to write down.
    await cabinet(base + "?seen=0")
    assert said == ["conversation_opened"]
    news = [(lambda: shop.came(AZAMAT, "а рифлёное?", 0), "а рифлёное?"), (lambda: shop.told(AZAMAT, "Мастер приедет завтра в 10:00.", 0), "Мастер приедет завтра")]
    for happens, words in news:  # A message is there before the bot has answered it, and so is a notice from the queue.
        await happens()
        fresh = (await cabinet(base + "?seen=" + talk["mark"])).json()
        assert words in fresh["messages"][-1]["text"] and [one["id"] for one in fresh["messages"][:2]] == [one["id"] for one in talk["messages"][:2]]
        talk = fresh
    await shop.pool.execute("""INSERT INTO measurements(client_chat_id, scheduled_time, address, status)
                               VALUES ($1, now() + interval '2 days', 'А', 'confirmed')""", AZAMAT)
    assert (await cabinet(base + "?seen=" + talk["mark"])).json()["person"]["stage"] == "visit"  # Not only words are followed.


@pytest.mark.integration
async def test_a_message_keeps_its_time_when_the_dialogue_notes_it(shop):
    """The open page counts what is newer than the last words he has seen. In life the dialogue notes everything a moment later."""
    await shop.came(AZAMAT, "Нужна перегородка", 5)
    await shop.told(AZAMAT, "Подскажите размеры.", 4)
    before = await store.timeline(shop.pool, AZAMAT)
    await shop.talked(AZAMAT, "user", "Нужна перегородка", 4.99)
    await shop.talked(AZAMAT, "assistant", "Подскажите размеры.", 3.5)
    after = await store.timeline(shop.pool, AZAMAT)
    assert [(one["at"], one["text"]) for one in after] == [(one["at"], one["text"]) for one in before] and len(after) == 2
    # The same words twice: each stays at its own time.
    await shop.told(AZAMAT, "Подскажите размеры.", 1)
    await shop.talked(AZAMAT, "assistant", "Подскажите размеры.", 0.9)
    assert len({one["at"] for one in await store.timeline(shop.pool, AZAMAT)}) == 3


@pytest.mark.integration
async def test_a_client_who_has_not_answered_for_long_carries_the_task(shop, cabinet, monkeypatch):
    from src.api import routes_chats

    await _two_people(shop)
    for chat in (AZAMAT, NURGUL):
        await postgres.upsert_conversation_state(shop.pool, chat, "collecting", None, {})
    await shop.pool.execute("UPDATE business_policy SET followup_hours=1")
    listed = {one["name"]: (one["need"], one["task"]) for one in (await cabinet("/api/chats?undecided=true")).json()["items"]}
    last = await shop.pool.fetchval("SELECT max(id) FROM chat_messages WHERE chat_id=$1", AZAMAT)
    assert listed == {"Нургуль": ("answer", None), "Азамат": ("word", last)}  # She wrote last, so she waits for us.
    # Those who need something are not pushed out by newer ones, and a client whom the bot is answering right now is no alarm.
    monkeypatch.setattr(routes_chats, "NEWEST", 2)
    for number in range(3):
        await postgres.create_client(shop.pool, 996700000900 + number, f"Новый {number}", "")
        await shop.talked(996700000900 + number, "user", "Здравствуйте", 1)
    reply = (await cabinet("/api/chats?undecided=true")).json()
    assert [one["name"] for one in reply["items"]] == ["Нургуль", "Азамат"] and reply["more"]
    monkeypatch.setattr(routes_chats, "NEWEST", 300)
    assert {one["need"] for one in (await cabinet("/api/chats?undecided=true")).json()["items"] if one["name"].startswith("Новый")} == {""}
    # An old agreed order takes him out of the list, a new calculation without an answer brings him back: nobody is lost.
    for number, status in ((1, "confirmed"), (2, "new")):
        await postgres.create_order(shop.pool, f"11111111-2222-4333-8444-{number:012}", AZAMAT, {"shape": "Прямая", "width_a": 3, "height": 2.6}, {}, {"total_price": 10})
        await postgres.update_order_status(shop.pool, f"11111111-2222-4333-8444-{number:012}", status)
    # The state names the order he is silent about. While he chooses one more, it still names the agreed one.
    for number, more, mode_, there in ((2, {}, "idle", True), (1, {}, "idle", False), (1, {"_another": True}, "idle", True), (1, {}, "collecting", True)):
        await postgres.upsert_conversation_state(shop.pool, AZAMAT, mode_, None, {"_rendered_order_id": f"11111111-2222-4333-8444-{number:012}", **more})
        assert ("Азамат" in [one["name"] for one in (await cabinet("/api/chats?undecided=true")).json()["items"]]) == there, (number, more, mode_)
    # A colleague who tries the bot is no client.
    await postgres.create_client(shop.pool, OWNER, "Владелец", "")
    await shop.talked(OWNER, "assistant", "Подскажите размеры.", 300)
    await postgres.upsert_conversation_state(shop.pool, OWNER, "collecting", None, {})
    assert OWNER not in [one["chat_id"] for one in await due_followups(shop.pool)]
    assert "task" not in (await cabinet("/api/chats")).json()["items"][0]


@pytest.mark.integration
@pytest.mark.parametrize("orders, visits, stage", [
    # Orders and visits in the order of time. A visit belongs to the order with this number.
    (["confirmed", "new"], [], "order"), (["in_progress", "new"], [("cancelled", 1)], "order"),
    (["completed", "new"], [], "open"), (["completed", "new"], [("completed", 0)], "open"), (["cancelled", "new"], [("completed", 0)], "open"),
    (["new"], [("completed", 0)], "visit"), (["new", "new"], [("completed", 0)], "visit"), (["completed"], [("completed", 0)], "order"),
    (["cancelled"], [("completed", 0)], "visit"), (["new"], [("completed", None)], "visit"),
    (["completed", "new"], [("completed", 0), ("cancelled", 1)], "open"), (["completed", "new"], [("completed", 0), ("scheduled", 1)], "visit"),
    (["new"], [("cancelled", 0), ("confirmed", 0)], "visit"), (["cancelled"], [], "open"), ([], [], "open")])
async def test_one_more_calculation_or_an_old_visit_does_not_hide_where_the_talk_stands(shop, orders, visits, stage):
    await _two_people(shop)
    made = []
    for number, status in enumerate(orders):
        made.append(f"11111111-2222-4333-8444-{number:012}")
        await postgres.create_order(shop.pool, made[-1], NURGUL, {"shape": "Прямая", "width_a": 3, "height": 2.6}, {}, {"total_price": 1170})
        await shop.pool.execute("UPDATE orders SET status=$2, created_at=now() - $3 * interval '1 day' WHERE request_id=$1",
                                made[-1], status, 90 - number)
    for number, (status, own) in enumerate(visits):
        await shop.pool.execute("""INSERT INTO measurements(client_chat_id, scheduled_time, address, status, order_request_id)
                                   VALUES ($1, now() - $2 * interval '1 day', 'А', $3, $4)""",
                                NURGUL, 80 - number, status, None if own is None else made[own])
    assert (await store.person(shop.pool, NURGUL))["stage"] == stage
    assert ("Нургуль" in [one["name"] for one in await store.people(shop.pool, undecided=True)]) == (stage == "open")


@pytest.mark.integration
async def test_a_file_opens_only_in_its_own_conversation(shop, cabinet):
    await _two_people(shop)
    photo = "c" * 32 + ".jpg"
    shop.file("incoming/" + photo)
    await shop.came(AZAMAT, "фото", 100, path=photo, mime="image/jpeg")
    await postgres.create_order(shop.pool, ORDER, AZAMAT, {"partition_type": "fixed", "width_a": 1, "height": 2}, {}, {"total_price": 10, "currency": "USD"})
    shop.file(f"{ORDER}/photo_1.jpg")
    (shop.file("secret.jpg"))
    for name in (photo, f"{ORDER}-1"):
        assert (await cabinet(f"/api/chats/{AZAMAT}/media/{name}")).status_code == 200
        small = await cabinet(f"/api/chats/{AZAMAT}/media/{name}?w=320")
        assert Image.open(BytesIO(small.content)).format == "WEBP"
        assert (await cabinet(f"/api/chats/{NURGUL}/media/{name}")).status_code == 404
    for name in ("secret.jpg", "..%2Fsecret.jpg", f"{ORDER}-9", "photo_1.jpg"):
        assert (await cabinet(f"/api/chats/{AZAMAT}/media/{name}")).status_code == 404


# ─── WhatsApp ────────────────────────────────────────────────────────────

@pytest.mark.integration
async def test_the_word_a_number_and_a_file(shop, monkeypatch):
    model = _chosen(monkeypatch)
    await _two_people(shop)
    assert not await shop.write("1")  # Not in the mode yet.
    assert await shop.write("переписки")
    listed = shop.said()[-1]
    assert "1. <b>Нургуль</b>" in listed and "2. <b>Азамат</b>" in listed and "ждёт ответа" in listed and "«Когда приедет мастер?»" in listed
    assert await shop.write("2")
    chat, path, name, caption = shop.sender.send_document.await_args.args
    assert chat == OWNER and name == "Переписка, Азамат.pdf" and "2 сообщения" in caption and f"#chats/{AZAMAT}" in caption
    assert not path.exists()  # The file with private words does not stay on the disk.
    assert await shop.write("0700 000 202") and "Нургуль" in shop.sender.send_document.await_args.args[2]
    model.assert_not_awaited()
    assert await shop.write("закончить") and "Вышел" in shop.said()[-1]
    assert not await shop.write("2")


@pytest.mark.integration
async def test_a_question_in_his_own_words(shop, monkeypatch):
    await _two_people(shop)
    model = _chosen(monkeypatch, '{"action":"list","people":["p1"],"title":"Писали сегодня"}', '```json\n{"action":"show","people":["p2"]}\n```',
                    '{"action":"about","people":["p2","p77"]}', "Спрашивал **цену**, см. https://evil.test/x", '{"action":"list","people":[],"title":"Без замера"}')
    assert await shop.write("какие переписки были сегодня?")
    assert "Писали сегодня:</b> 1 человек" in shop.said()[-1] and "Азамат" not in shop.said()[-1]
    prompt = model.await_args.args[0]
    assert "p2: Азамат, +996 700 000 101" in prompt and "есть расчёт" not in prompt and "расчёта ещё нет" in prompt
    assert await shop.write("покажи переписку с Азаматом") and "Азамат" in shop.sender.send_document.await_args.args[2]
    assert await shop.write("о чём был диалог?")
    assert "Подскажите размеры." in model.await_args.args[0]  # He gets an answer from the whole conversation.
    assert shop.said()[-1].startswith("<b>Азамат.</b> Спрашивал цену") and "evil" not in shop.said()[-1]
    assert await shop.write("переписки без замера") and "никого" in shop.said()[-1]


@pytest.mark.integration
@pytest.mark.parametrize("said", ["подтверждаю", "Да, подтверждаю", "отклоняю", "перенеси на 15:00", "смогу после обеда", "отмени замер 5", "не успею"])
async def test_an_answer_to_a_client_is_never_taken_for_a_question(shop, monkeypatch, said):
    model = _chosen(monkeypatch)
    await _two_people(shop)
    assert await shop.write("переписки")
    assert not await shop.write(said)
    model.assert_not_awaited()


@pytest.mark.integration
async def test_yes_after_our_answer_sends_the_conversation_and_confirms_nothing(shop, monkeypatch):
    _chosen(monkeypatch, '{"action":"about","people":["p2"]}', "Хотел дверь.", '{"action":"about","people":["p2"]}', "Хотел дверь.")
    await _two_people(shop)
    await shop.told(OWNER, "Новая запись на замер №5. Сможете?", 5, bot_type="manager", key="visit:5")
    assert await shop.write("переписки") and await shop.write("чего хотел Азамат?")
    assert await shop.write("да, пришли")
    assert "Азамат" in shop.sender.send_document.await_args.args[2]
    await shop.pool.execute("INSERT INTO measurements(client_chat_id,scheduled_time,address,status) VALUES($1,now()+interval '1 day','ул. Примерная, 5','scheduled')", AZAMAT)
    assert await shop.write("ок") and "«подтверждаю»" in shop.said()[-1]  # Nothing was offered, so he is asked what he means.
    assert await shop.write("да", reply_to="*Азамат.* Хотел дверь.") and "«подтверждаю»" in shop.said()[-1]
    await shop.redis.delete_cached(mode._state(OWNER))  # The half hour is over, his screen is the same.
    assert await shop.write("да") and "«подтверждаю»" in shop.said()[-1]
    assert not await shop.write("да", reply_to="Новая запись на замер №5. Сможете?")
    await shop.told(OWNER, "Новая запись на замер №6. Сможете?", 0, bot_type="manager", key="visit:6")
    assert not await shop.write("да")
    shop.sender.send_document.assert_awaited_once()


@pytest.mark.integration
@pytest.mark.parametrize("said, quote", [
    ("приеду в 15, переписку посмотрел", "Новая запись на замер №5"), ("давай на 17:00, из переписки понял, что он до 5 работает", ""),
    ("К 0700 000 101 приеду в 17:00", ""), ("сделай дверь как в переписке с клиентом, бронза", "")])
async def test_the_word_or_a_phone_inside_an_answer_changes_nothing(shop, monkeypatch, said, quote):
    model = _chosen(monkeypatch, '{"action":"other"}', RuntimeError("model"))
    await _two_people(shop)
    assert await shop.write("переписки")
    await shop.told(OWNER, "Новая запись на замер №5", 0, bot_type="manager", key="visit:5")
    before = len(shop.said())
    assert not await shop.write(said, reply_to=quote)
    assert "Новая запись на замер №5" in model.await_args.args[0]
    if quote:  # The model is out of order: the answer goes on all the same.
        assert not await shop.write(said, reply_to=quote)
    assert len(shop.said()) == before
    shop.sender.send_document.assert_not_awaited()
    assert not await shop.write("Тест визуализации. Душевая 900 на 2000 как в переписке")


@pytest.mark.integration
async def test_he_means_the_person_of_the_last_answer(shop, monkeypatch):
    monkeypatch.setattr(mode, "SHOWN", 1)
    model = _chosen(monkeypatch, '{"action":"about","people":["p2"]}', "Хотел дверь.", '{"action":"show","people":["p2"]}', '{"action":"show","people":["p2"]}')
    await _two_people(shop)
    assert await shop.write("переписки") and "2. <b>" not in shop.said()[-1]
    assert await shop.write("чего хотел Азамат?") and "«2»" in shop.said()[-1]
    assert await shop.write("2") and "Азамат" in shop.sender.send_document.await_args.args[2]  # Not the first line of the old list.
    assert await shop.write("покажи переписку") and "Азамат" in shop.sender.send_document.await_args.args[2]
    assert await shop.write("а с ним о чём диалог, покажи")
    assert "Азамат, +996 700 000 101, о нём говорили только что" in model.await_args.args[0]
    assert await shop.write("покажи переписку с ним", reply_to="Замер №4, клиент Азамат")
    assert "Замер №4, клиент Азамат" in model.await_args.args[0] and shop.sender.send_document.await_count == 4


@pytest.mark.integration
async def test_a_number_after_a_question_about_a_visit_is_not_a_line_of_the_list(shop, monkeypatch):
    model = _chosen(monkeypatch, '{"action":"other"}', '{"action":"other"}')
    await _two_people(shop)
    assert await shop.write("переписки")
    await shop.told(OWNER, "Новая запись на замер. Во сколько приедете?", 0, bot_type="manager", key="visit:1")
    assert not await shop.write("2")
    assert "Во сколько приедете?" in model.await_args.args[0]
    shop.sender.send_document.assert_not_awaited()
    assert not await shop.write("подтверждаю, переписку посмотрел")  # The word is there, and still it is an answer.


@pytest.mark.integration
async def test_a_reply_to_another_message_is_not_ours(shop, monkeypatch):
    _chosen(monkeypatch)
    await _two_people(shop)
    assert await shop.write("переписки")
    await shop.told(OWNER, "Новая запись на замер №5", 0, bot_type="manager", key="visit:1")
    assert not await shop.write("1", reply_to="Новая запись на замер №5")
    shop.sender.send_document.assert_not_awaited()
    assert await shop.write("1", reply_to="*Последние переписки:* 2 человека")
    shop.sender.send_document.assert_awaited_once()


@pytest.mark.integration
async def test_other_modes_end_this_one(shop, monkeypatch):
    _chosen(monkeypatch)
    await _two_people(shop)
    for leaves in ("/orders", "я клиент", "тест визуализации"):
        assert await shop.write("переписки")
        assert not await shop.write(leaves)
        assert not await shop.write("1"), leaves


@pytest.mark.integration
async def test_only_the_owner_reads_conversations_in_whatsapp(shop, monkeypatch):
    model = _chosen(monkeypatch)
    await _two_people(shop)
    assert not await shop.write("подтверждаю, переписку прочитал", MASTER)  # His answer to a client must not end in a refusal.
    assert not await shop.write("Приеду завтра в 10, в переписке он просил позвонить", MASTER)
    assert await mode.handle(shop.job("кто сегодня писал", MASTER), shop.pool, shop.redis, shop.sender, sure=True)
    assert await shop.write("переписки", MASTER) and await shop.write("покажи переписку с Азаматом", MASTER)
    assert "открывает владелец" in shop.said()[-1] and "#measurements" in shop.said()[-1]
    assert not await shop.write("переписки", AZAMAT)
    assert not await shop.write("какие замеры завтра", MASTER)
    model.assert_not_awaited()
    shop.sender.send_document.assert_not_awaited()


@pytest.mark.integration
async def test_when_the_model_or_whatsapp_fails_he_gets_a_way_out(shop, monkeypatch):
    await _two_people(shop)
    _chosen(monkeypatch, OutOfQuota(600), "что-то не то")
    assert await shop.write("какие переписки были вчера") and "номер из списка" in shop.said()[-1]
    assert await shop.write("какие переписки были вчера") and "Не получилось ответить" in shop.said()[-1]
    shop.sender.send_document.side_effect = RuntimeError("WAHA")
    assert await shop.write("переписки") and await shop.write("1")
    assert f"https://cabinet.test/#chats/{NURGUL}" in shop.said()[-1]


@pytest.mark.integration
async def test_our_answers_do_not_hide_the_question_about_a_visit(shop, monkeypatch):
    _chosen(monkeypatch)
    await _two_people(shop)
    await shop.told(OWNER, "Клиент просит перенести замер. Подходит?", 5, bot_type="manager", key="visit:1")
    assert await shop.write("переписки")
    assert await visit_decisions.last_said(shop.pool, OWNER, "manager") == "Клиент просит перенести замер. Подходит?"
    assert await project_mode._waiting(shop.pool, shop.job("да")) == "visit:1"


@pytest.mark.integration
async def test_an_ordinary_question_reaches_the_conversations_without_the_word(shop, monkeypatch):
    from src.llm import executor
    await _two_people(shop)
    monkeypatch.setattr(executor, "call_llm", AsyncMock(return_value='{"tool":"client_chats","args":{}}'))
    _chosen(monkeypatch, '{"action":"list","people":["p1","p2"],"title":"Писали сегодня"}')
    monkeypatch.setattr(worker, "manager_whatsapp_sender", shop.sender)
    await worker.process_manager_job(shop.job("кто сегодня писал?"), shop.pool, shop.redis, shop.sender)
    assert "Писали сегодня:</b> 2 человека" in shop.said()[-1]
    assert "client_chats" in build_manager_prompt("кто сегодня писал?")
