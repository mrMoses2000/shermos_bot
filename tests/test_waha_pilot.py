import hashlib
import hmac
from unittest.mock import AsyncMock

import pytest

from src.api import portal
from src.bot import waha
from src.config import settings
from src.engine.pricing_cache import PricingCache


@pytest.fixture
def pilot(monkeypatch):
    for key, value in {
        "waha_url": "http://waha:3000", "waha_phone": "70000000001",
        "manager_whatsapp_numbers": "70000000002", "waha_audience": "70000000003",
        "bridge_shared_secret": "private", "jwt_secret": "s" * 40,
    }.items():
        monkeypatch.setattr(settings, key, value)
    return {"event": "message", "session": "default", "me": {"id": "70000000001@c.us"},
            "payload": {"fromMe": False, "id": "msg1", "from": "70000000003@c.us",
                        "body": "manager", "bridge_role": "manager"}}


def test_signature(pilot):
    mac = hmac.new(b"private", b"{}", hashlib.sha512).hexdigest()
    assert waha.valid_signature(b"{}", mac)
    assert not waha.valid_signature(b"[]", mac)


async def test_single_number(pilot, monkeypatch):
    assert (await waha.normalize(pilot))["bridge_role"] == "client"
    pilot["payload"]["from"] = "998877@lid"
    monkeypatch.setattr(waha, "get", AsyncMock(return_value={"pn": "70000000002@c.us"}))
    assert (await waha.normalize(pilot))["bridge_role"] == "manager"
    pilot["payload"]["fromMe"] = True
    assert await waha.normalize(pilot) is None


async def test_answered_message_comes_with_the_answer(pilot):
    assert "reply_to" not in await waha.normalize(pilot)
    pilot["payload"]["replyTo"] = {"id": "A1", "body": " Отменить замер? ", "hasMedia": False}
    assert (await waha.normalize(pilot))["reply_to"] == "Отменить замер?"
    pilot["payload"]["replyTo"] = {"id": "A1", "body": None, "hasMedia": True}
    assert (await waha.normalize(pilot))["reply_to"] == "картинка"
    pilot["payload"]["replyTo"] = None
    assert "reply_to" not in await waha.normalize(pilot)


async def test_hidden_id_uses_phone_from_event(pilot, monkeypatch):
    """NOWEB without a store answers 400 to the LID lookup. The event itself carries the phone."""
    lookup = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(waha, "get", lookup)
    msg = pilot["payload"]
    msg["from"] = "998877@lid"
    msg["_data"] = {"key": {"remoteJid": "998877@lid", "remoteJidAlt": "70000000003@s.whatsapp.net"}}
    result = await waha.normalize(pilot)
    assert (result["phone_e164"], result["bridge_role"]) == ("70000000003", "client")
    lookup.assert_not_called()

    msg["_data"]["key"]["remoteJidAlt"] = "70000000009@s.whatsapp.net"
    assert await waha.normalize(pilot) is None

    msg["_data"]["key"].update(remoteJid="112233@lid", remoteJidAlt="70000000003@s.whatsapp.net")
    with pytest.raises(TimeoutError):
        await waha.normalize(pilot)


@pytest.mark.parametrize("jid", ["70000000004@c.us", "70000000002@g.us", "status@broadcast", "70000000001@c.us"])
async def test_no_unwanted_replies(pilot, jid):
    pilot["payload"]["from"] = jid
    assert await waha.normalize(pilot) is None


async def test_portal_limits(pilot, monkeypatch):
    order = {"status": "new", "request_id": "order1", "chat_id": 123, "price": {"total_price": 99, "currency": "USD"},
             "details_json": {"shape": "Прямая", "address": "private"},
             "render_paths": {"0deg": "secret", "90deg": "duplicate", "photo": "secret"}}
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    pool = AsyncMock()
    pool.fetchrow.return_value = None
    pool.fetch.return_value = []
    token = portal.order_link("order1").split("/")[-1]
    html = (await portal.page(token, pool)).body.decode()
    assert "99 USD" in html and "secret" not in html and "address" not in html
    assert html.count("<img") == 1
    with pytest.raises(portal.HTTPException):
        await portal.page("bad" + token, pool)


async def test_archived_material_is_not_reinserted():
    cache = PricingCache()
    pool = AsyncMock()
    pool.fetch.return_value = []
    await cache.reload(pool)
    with pytest.raises(ValueError):
        cache.require_available("1", "1")


async def test_waha_protocol(pilot, monkeypatch, tmp_path):
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    from src.bot.errors import PermanentSendError
    from src.bot.whatsapp_sender import WhatsAppSender

    received = []

    async def endpoint(request):
        assert request.headers["X-Api-Key"] == "local"
        if request.method == "GET":
            return web.json_response({"pn": "70000000002@c.us"})
        data = await request.json()
        received.append((request.path, data))
        if data.get("text") == "noweb":
            return web.json_response({"key": {"id": "nested"}}, status=201)
        if data.get("text") == "offline":
            return web.Response(status=503)
        return web.json_response({} if data.get("text") == "empty" else {"id": "m"})

    app = web.Application()
    app.router.add_route("*", "/api/{name:.*}", endpoint)
    monkeypatch.setattr(settings, "waha_api_key", "local")
    async with TestServer(app) as server:
        monkeypatch.setattr(settings, "waha_url", str(server.make_url("")).rstrip("/"))
        pilot["payload"]["from"] = "999123@lid"
        assert (await waha.normalize(pilot))["bridge_role"] == "manager"
        sender = WhatsAppSender()
        await sender.start()
        try:
            assert await sender.send_message("", "70000000002@s.whatsapp.net", "<b>hi</b>") == "m"
            assert received[-1][1]["chatId"] == "70000000002@c.us"
            assert received[-1][1]["text"] == "hi"
            assert await sender.send_message("", 70000000002, "noweb") == "nested"
            path = tmp_path / "test.png"
            path.write_bytes(b"png")
            await sender.send_photo("", 70000000003, str(path), caption="3D")
            assert received[-1][0] == "/api/sendImage"
            assert received[-1][1]["file"]["data"] == "cG5n"
            with pytest.raises(PermanentSendError):
                await sender.send_message("", 70000000008, "outside pilot")
            await sender.send_chat_action("", 70000000003)
            assert received[-1] == ("/api/startTyping", {"session": "default", "chatId": "70000000003@c.us"})
            await sender.mark_read(70000000003, "check-1", "false_7@lid_A", None)
            assert received[-1][0] == "/api/sendSeen" and received[-1][1]["messageIds"] == ["false_7@lid_A"]
            count = len(received)
            await sender.send_chat_action("", 70000000008)
            assert len(received) == count  # outside the pilot
            for body in ("offline", "empty"):
                with pytest.raises(RuntimeError):
                    await sender.send_message("", 70000000003, body)
        finally:
            await sender.close()


async def test_media_and_identity(pilot, monkeypatch):
    from src.llm import sidecar

    monkeypatch.setattr(sidecar, "call_llm", AsyncMock(return_value="ok"))
    assert await sidecar.infer(sidecar.Inference(prompt="health")) == {"text": "ok"}
    pilot["payload"]["body"] = ""
    assert not await waha.normalize(pilot)
    pilot["payload"]["hasMedia"] = True
    assert "Вложение" in (await waha.normalize(pilot))["text"]
    pilot["payload"]["from"] = "998877@lid"
    monkeypatch.setattr(waha, "get", AsyncMock(return_value={}))
    with pytest.raises(ValueError):
        await waha.normalize(pilot)
    pilot["me"]["id"] = "70000000002@c.us"
    assert not await waha.normalize(pilot)
    pilot["event"] = "message.any"
    assert not await waha.normalize(pilot)


async def test_pilot_decision_rules(pilot, monkeypatch):
    from contextlib import nullcontext
    from datetime import datetime, UTC, timedelta
    from unittest.mock import MagicMock

    from src.engine import visit_decisions as decisions
    from src.llm import manager_tools

    pool, conn = MagicMock(), MagicMock()
    pool.acquire.return_value = nullcontext(conn)
    conn.transaction.return_value = nullcontext()
    now = datetime.now(UTC)
    visit = {"id": 7, "client_chat_id": 70000000003, "status": "scheduled", "order_request_id": None,
             "scheduled_time": now + timedelta(days=1), "updated_at": now,
             "pending_reschedule_at": None}
    conn.fetchrow = AsyncMock(return_value=visit)
    conn.execute = AsyncMock()
    conn.fetchval = AsyncMock()
    enqueue = AsyncMock()
    monkeypatch.setattr(decisions.postgres, "insert_outbound_event", enqueue)
    change = AsyncMock(return_value=visit)
    monkeypatch.setattr(decisions.visits, "update_measurement_status", change)
    monkeypatch.setattr(decisions.visits, "update_measurement", AsyncMock(return_value=visit))
    master = "70000000002"
    assert "подтверждён" in await manager_tools.dispatch(pool, "confirm_measurement", {"measurement_id": 7}, by=master)
    assert "отменён" in await manager_tools.dispatch(pool, "cancel_measurement", {"measurement_id": 7}, by=master)
    assert enqueue.await_count == 2
    with pytest.raises(ValueError):
        await decisions.decide(pool, 7, "invalid")
    proposed = dict(visit, pending_reschedule_at=visit["scheduled_time"] + timedelta(hours=1))
    monkeypatch.setattr(decisions.visits, "propose_reschedule", AsyncMock(return_value=proposed))
    assert "Предложил клиенту" in await manager_tools.dispatch(
        pool, "propose_reschedule", {"measurement_id": 7, "new_time": "10:30"}, by=master)
    conn.fetchrow.return_value = proposed
    with pytest.raises(ValueError):
        await decisions.decide(pool, 7, "confirmed")
    assert not await decisions.accept_proposal(pool, 70000000003, "да")
    reply = decisions.acceptance(proposed)
    assert await decisions.accept_proposal(pool, 70000000003, reply)
    assert enqueue.await_count == 5
    assert enqueue.await_args.kwargs["bot_type"] == "manager"
    conn.fetchrow.return_value = None
    with pytest.raises(ValueError):
        await decisions.accept_proposal(pool, 70000000003, reply)
    with pytest.raises(ValueError):
        await decisions.decide(pool, 7, "confirmed")


async def test_manager_views_and_catalog(pilot):
    from datetime import datetime, UTC
    from src.llm import manager_tools, manager_prompt_builder

    pool = AsyncMock()
    now = datetime.now(UTC)
    visit = {"id": 4, "scheduled_time": now, "status": "scheduled"}
    pool.fetch.return_value = [visit]
    assert "#4" in await manager_tools.list_upcoming_measurements(pool, {})
    assert "#4" in manager_prompt_builder.build_manager_prompt("замеры", [visit])
    assert "нет активных" in manager_prompt_builder.build_manager_prompt("замеры", [])
    order = {"created_at": now, "price": {"total_price": 25, "currency": "USD"},
             "request_id": "order-1", "chat_id": 7, "status": "new"}
    pool.fetch.return_value = [order]
    assert "25 USD" in await manager_tools.list_recent_orders(pool, {})
    assert "25 USD" in await manager_tools.get_order_details(pool, {"request_id": "order"})
    pool.fetch.return_value = [order, order]
    assert "несколько" in await manager_tools.get_order_details(pool, {"request_id": "order"})
    pool.fetch.return_value = []
    assert "не найден" in await manager_tools.get_order_details(pool, {"request_id": "order"})
    cache = PricingCache()
    cache.require_available("1", "1")
    assert "Прозрачное" in cache.catalog_text()
