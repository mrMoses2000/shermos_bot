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


@pytest.mark.parametrize("jid", ["70000000004@c.us", "70000000002@g.us", "status@broadcast", "70000000001@c.us"])
async def test_no_unwanted_replies(pilot, jid):
    pilot["payload"]["from"] = jid
    assert await waha.normalize(pilot) is None


async def test_portal_limits(pilot, monkeypatch):
    order = {"status": "new", "request_id": "order1", "chat_id": 123, "price": {"total_price": 99, "currency": "USD"},
             "details_json": {"shape": "Прямая", "address": "private"},
             "render_paths": {"0deg": "secret", "90deg": "duplicate"}}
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
