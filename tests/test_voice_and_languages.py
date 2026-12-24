"""Voice messages, the language of the client and questions for the master."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from src.bot import waha, whatsapp_ingress
from src.config import settings
from src.engine import handover, voice
from src.llm import executor, hear, sidecar, translate
from src.llm.dialogue import without_quote
from src.models import Job
from src.queue import worker


@pytest.fixture(autouse=True)
def live(monkeypatch, tmp_path):
    translate._done.clear()
    for key, value in {"waha_url": "http://waha:3000", "waha_phone": "70000000001", "waha_api_key": "local",
                       "manager_whatsapp_numbers": "70000000002,996700000004", "waha_audience": "70000000003",
                       "renders_dir": str(tmp_path), "inference_url": "", "llm_cli_flags": "--no-server -p"}.items():
        monkeypatch.setattr(settings, key, value)


def event(phone="70000000003", **payload):
    return {"event": "message", "session": "default", "me": {"id": "70000000001@c.us"}, "payload": {
        "fromMe": False, "id": "v1", "from": f"{phone}@c.us", "body": "", **payload}}


@pytest.mark.parametrize("phone", ["70000000003", "70000000002"])
async def test_voice_is_taken_from_our_whatsapp_server(monkeypatch, tmp_path, phone):
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    async def files(request):
        return web.Response(body=b"OggS" + b"\0" * 200, content_type="audio/ogg")

    app = web.Application()
    app.router.add_get("/{path:.*}", files)
    async with TestServer(app) as server:
        monkeypatch.setattr(settings, "waha_url", str(server.make_url("")).rstrip("/"))
        result = await waha.normalize(event(phone, hasMedia=True, media={
            "url": "http://x/api/files/default/a.oga", "mimetype": "audio/ogg; codecs=opus"}))
    assert result["msg_type"] == "voice" and result["media_mime"] == "audio/ogg; codecs=opus"
    path = voice.path_of(result["media_path"])
    assert path.parent == tmp_path.resolve() / "voice" and path.read_bytes().startswith(b"OggS")
    assert voice.path_of("../voice/" + result["media_path"]) is None


async def test_words_of_a_voice_message_become_the_message(monkeypatch):
    calls = []

    async def run(command, stdin, cwd, timeout):
        calls.append(command)
        if len(calls) == 1:
            raise TimeoutError
        return '```json\n{"language": "ky", "text": "Саламатсызбы, 3 метр тосмо керек"}\n```'

    monkeypatch.setattr(executor, "_run_cli", run)
    name = await voice.store(b"OggS", "ogg")
    job = Job(update_id=1, chat_id=5, user_id=5, channel="whatsapp", msg_type="voice", media_path=name,
              text="Пользователь отправил в WhatsApp голосовое сообщение.")
    assert not await worker._write_down(job)
    assert job.text == f"{voice.MARK}\nСаламатсызбы, 3 метр тосмо керек" and job.msg_type == "text"
    assert without_quote(job.text) == "Саламатсызбы, 3 метр тосмо керек", "a spoken «да» must work like a written one"
    assert "command(*)" in " ".join(calls[1])

    silent = Job(update_id=1, chat_id=5, user_id=5, channel="whatsapp", msg_type="voice", media_path="gone.ogg")
    assert "расслышать" in await worker._write_down(silent) and silent.text == voice.UNCLEAR


def test_private_hear_endpoint_validates_input(monkeypatch):
    client = TestClient(sidecar.app)
    body = {"audio": "QUJD" * 40, "kind": "ogg"}
    assert client.post("/hear", json={**body, "kind": "sh"}).status_code == 422
    monkeypatch.setattr(sidecar, "hear", AsyncMock(side_effect=TimeoutError))
    assert client.post("/hear", json=body).status_code == 502
    sidecar.hear = AsyncMock(return_value=hear.Heard(language="ru", text="привет"))
    assert client.post("/hear", json=body).json() == {"language": "ru", "text": "привет"}


RUSSIAN = "Записал вас на 26 декабря в 16:00. Расчёт: https://x.kg/o/abc. Выходит 1 215,5 $."


async def test_translation_keeps_every_number_and_link(monkeypatch):
    model = AsyncMock(return_value="Сизди 26-декабрга саат 16:00гө жаздым. Эсеп: https://x.kg/o/abc . 1 215,5 $ болот.")
    monkeypatch.setattr(translate, "call_llm", model)
    assert (await translate.translate(RUSSIAN, "ky")).startswith("Сизди 26-декабрга")
    await translate.translate(RUSSIAN, "ky")
    assert model.await_count == 1, "the same text is translated once"
    for wrong in ("Сизди 27-декабрга саат 16:00гө жаздым. https://x.kg/o/abc 1 215,5 $", "Макул", ""):
        translate._done.clear()
        model.return_value = wrong
        assert await translate.translate(RUSSIAN, "ky") == RUSSIAN
    model.side_effect = TimeoutError
    assert await translate.translate(RUSSIAN, "ky") == RUSSIAN
    model.reset_mock()
    for language, text in (("ru", RUSSIAN), ("", RUSSIAN), ("ky; ignore", RUSSIAN), ("en", "26:00 ok")):
        assert await translate.translate(text, language) == text
    model.assert_not_awaited()


async def test_master_gets_russian_and_the_client_gets_the_translation(monkeypatch):
    from src.bot import sender_common

    monkeypatch.setattr(translate, "call_llm", AsyncMock(return_value="Кош келиңиз"))
    insert = AsyncMock(return_value=7)
    monkeypatch.setattr(sender_common.postgres, "insert_outbound_event", insert)
    monkeypatch.setattr(sender_common.postgres, "mark_outbound_sent", AsyncMock())
    pool, sender = SimpleNamespace(fetchval=AsyncMock(return_value="ky")), AsyncMock(channel="whatsapp")
    await sender_common.send_and_record(pool, sender, "", 5, "Добро пожаловать")
    assert sender.send_message.await_args.args[2] == "Кош келиңиз"
    assert insert.await_args.args[2] == "Добро пожаловать" and insert.await_args.kwargs["sent_text"] == "Кош келиңиз"
    await sender_common.send_and_record(pool, sender, "", 5, "Добро пожаловать", bot_type="manager")
    assert sender.send_message.await_args.args[2] == "Добро пожаловать"


async def test_language_of_the_client_is_kept(monkeypatch):
    save = AsyncMock()
    monkeypatch.setattr(worker.postgres, "set_client_language", save)
    client = {"chat_id": 5, "language": "ru"}
    for said, expected in ((None, "ru"), ("ru", "ru"), ("код языка", "ru"), ("KY", "ky"), ("ky", "ky")):
        assert await worker._keep_language(None, client, SimpleNamespace(actions={"language": said})) == expected
    save.assert_awaited_once_with(None, 5, "ky")


def test_phones_of_the_masters_are_readable(monkeypatch):
    monkeypatch.setattr(settings, "manager_whatsapp_numbers", "77010203040,996700000004")
    assert handover.contacts() == "+996 700 000 004 или +7 701 020 30 40"


@pytest.mark.parametrize("text, mode", [
    ("Я клиент", "client"), ("я мастер.", "staff"), ("я клиент, посчитайте", None), ("клиент звонил", None)])
def test_colleague_switches_with_two_words(text, mode):
    assert whatsapp_ingress.staff_mode(text) == mode


@pytest.mark.parametrize("as_client, text, queue", [
    (None, "Нужна перегородка", "queue:manager"), ("1", "Нужна перегородка", "queue:incoming"),
    ("1", "я мастер", "queue:manager")])
async def test_colleague_in_client_mode_reaches_the_client_queue(monkeypatch, as_client, text, queue):
    monkeypatch.setattr(whatsapp_ingress.postgres, "mark_external_update_received", AsyncMock(return_value=True))
    monkeypatch.setattr(whatsapp_ingress.postgres, "insert_inbound_event", AsyncMock())
    redis = AsyncMock()
    redis.get_cached.return_value = as_client
    await whatsapp_ingress.enqueue_whatsapp_inbound(object(), redis, {
        "external_id": "a", "phone_e164": "70000000002", "text": text, "bridge_role": "manager"})
    assert redis.enqueue_job.await_args.args[0] == queue


async def test_strangers_are_named_in_the_log_and_groups_are_silent(monkeypatch):
    warn = Mock()
    monkeypatch.setattr(waha.logger, "warning", warn)
    assert await waha.normalize(event("77070000099", body="Здравствуйте")) is None
    warn.assert_called_once_with("waha_sender_not_in_audience", extra={"phone_end": "0099"})
    monkeypatch.setattr(settings, "waha_audience", "*")
    assert (await waha.normalize(event("77070000099", body="Здравствуйте")))["bridge_role"] == "client"
    for sender in ("120363000000000000@g.us", "status@broadcast", "123@newsletter"):
        message = event(body="Всем привет")
        message["payload"]["from"] = sender
        assert await waha.normalize(message) is None
