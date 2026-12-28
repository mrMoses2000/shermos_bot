"""The owner adds and changes a colour in the cabinet. The requests are the ones that the form sends, the database is real."""
import httpx
import pytest

from src.api.app import create_app
from src.api.auth import require_auth
from src.api.deps import get_pool
from src.config import settings
from src.engine.pricing_cache import pricing_cache
from tests.test_natural_chat import _workday, chat  # noqa: F401
from tests.test_one_order import shop  # noqa: F401

pytestmark = pytest.mark.integration
URL = "/api/pricing/materials"


@pytest.fixture
async def cabinet(shop, monkeypatch):  # noqa: F811
    async def clean():
        for table, column in (("price_history", "price_id"), ("prices", "id"), ("material_history", "material_id")):
            await shop.pool.execute(f"DELETE FROM {table} WHERE {column} IN (SELECT {'p.id' if 'price' in table else 'm.id'} "
                                    "FROM materials m LEFT JOIN prices p ON p.metadata->>'material' = m.id "
                                    "WHERE m.created_via = 'cms_master')")
        await shop.pool.execute("DELETE FROM materials WHERE created_via = 'cms_master'")
        await pricing_cache.reload(shop.pool)

    monkeypatch.setattr(settings, "waha_url", "http://waha")
    app = create_app()
    app.dependency_overrides[require_auth] = lambda: {"role": "master"}
    app.dependency_overrides[get_pool] = lambda: shop.pool
    await clean()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client
    await clean()


async def test_new_profile_colour_is_sold_at_once(cabinet, shop):  # noqa: F811
    answer = await cabinet.post(URL, json={"kind": "frame", "name": "Мокрый асфальт", "color": [0.2, 0.2, 0.22, 1], "percent": 5})
    assert answer.status_code == 200, answer.text
    made = answer.json()
    code = made["id"].split("_", 1)[1]
    assert not made["pending_codegen"], "nobody has to write code for it"
    await pricing_cache.reload(shop.pool)
    assert f'{code} — "Мокрый асфальт" (+5% к цене)' in pricing_cache.catalog_text()

    await shop.ask("посчитайте с профилем «мокрый асфальт»", change={"frame_color": code})
    order = (await shop.orders())[0]
    assert order["details_json"]["frame_color"] == code
    assert order["price"]["details"]["frame_surcharge"] > 0
    # The picture worker paints the profile with the colour that is kept in the order.
    assert order["price"]["materials"][made["id"]] == {
        "name": "Мокрый асфальт", "color": [0.2, 0.2, 0.22, 1], "look": "matte"}


async def test_colour_is_changed_taken_off_and_returned(cabinet, shop):  # noqa: F811
    new = {"kind": "frame", "name": "Мокрый асфальт", "color": [0.2, 0.2, 0.22, 1], "percent": 0}
    made = (await cabinet.post(URL, json=new)).json()
    changed = await cabinet.patch(f"{URL}/{made['id']}", json={"name": "Асфальт матовый", "color": [0.3, 0.3, 0.3, 1]})
    assert changed.status_code == 200 and changed.json()["color"] == [0.3, 0.3, 0.3, 1]
    assert (await cabinet.post(f"{URL}/{made['id']}/active", json={"is_active": False})).status_code == 200
    await pricing_cache.reload(shop.pool)
    assert "Асфальт матовый" not in pricing_cache.catalog_text()
    back = await cabinet.post(URL, json={**new, "name": "Асфальт матовый"})
    assert back.status_code == 200 and back.json()["_restored"] and back.json()["id"] == made["id"]


async def test_new_glass_keeps_an_unnamed_price_unknown(cabinet, shop):  # noqa: F811
    answer = await cabinet.post(URL, json={"kind": "glass", "name": "Морская волна", "color": [0, 0.5, 0.5, 0.3], "roughness": 0.05,
                                           "framed": 15, "frameless": None})
    assert answer.status_code == 200, answer.text
    code = answer.json()["id"].split("_", 1)[1]
    await pricing_cache.reload(shop.pool)
    assert pricing_cache.glass_surcharge(code, framed=True) == 15
    assert pricing_cache.glass_surcharge(code, framed=False) is None
