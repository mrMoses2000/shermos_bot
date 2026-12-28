"""The owner writes down the kinds of showers with prices. The bot does not count with them until they are matched."""
import httpx
import pytest

from src.api.app import create_app
from src.api.auth import require_auth
from src.api.deps import get_pool
from src.config import settings
from src.db import postgres
from src.engine.pricing_cache import pricing_cache
from src.engine.pricing_engine import calculate_price

pytestmark = pytest.mark.integration
URL = "/api/pricing/showers"


@pytest.fixture
async def cabinet(pg_pool_integration, monkeypatch):
    async def clean():
        await pg_pool_integration.execute("DELETE FROM price_history WHERE price_id LIKE 'shower\\_%'")
        await pg_pool_integration.execute("DELETE FROM prices WHERE category='shower'")
        await pricing_cache.reload(pg_pool_integration)

    monkeypatch.setattr(settings, "waha_url", "http://waha")
    await postgres.seed_default_prices(pg_pool_integration)
    await postgres.seed_default_materials(pg_pool_integration)
    app = create_app()
    app.dependency_overrides[require_auth] = lambda: {"role": "master"}
    app.dependency_overrides[get_pool] = lambda: pg_pool_integration
    await clean()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client
    await clean()


async def listed(cabinet):
    return {row["name"]: row for row in (await cabinet.get("/api/pricing/prices")).json()["items"] if row["category"] == "shower"}


async def test_shower_is_written_down_with_its_price_and_changed_later(cabinet):
    made = await cabinet.post(URL, json={"name": "  Угловая   с двумя дверями ", "note": "стекло 8 мм", "amount": 210.5, "unit": "sqm"})
    assert made.status_code == 200, made.text
    row = made.json()
    assert (row["name"], float(row["amount"])) == ("Угловая с двумя дверями", 210.5)
    assert row["metadata"] == {"unit": "sqm", "note": "стекло 8 мм"}

    row = (await cabinet.patch(f"/api/pricing/prices/{row['id']}", json={"amount": 230})).json()
    row = (await cabinet.patch(f"{URL}/{row['id']}", json={"name": "Угловая, две двери", "note": "", "unit": "piece"})).json()
    assert (row["name"], float(row["amount"]), row["metadata"]) == ("Угловая, две двери", 230, {"unit": "piece", "note": ""})
    history = (await cabinet.get("/api/pricing/history")).json()["items"]
    assert [(one["old_amount"], one["new_amount"]) for one in history if one["price_id"] == row["id"]] == [(210.5, 230), (None, 210.5)]


async def test_list_keeps_the_order_in_which_it_was_written(cabinet):
    names = ["Прямая", "Угловая, одна дверь", "Угловая, две двери", "Шторка на ванну", "Ниша", "Без двери"]
    for name in names:
        assert (await cabinet.post(URL, json={"name": name})).status_code == 200
    rows = [row for row in (await cabinet.get("/api/pricing/prices")).json()["items"] if row["category"] == "shower"]
    assert [row["name"] for row in rows] == names


async def test_price_may_be_named_later(cabinet):
    row = (await cabinet.post(URL, json={"name": "Шторка на ванну", "amount": None})).json()
    assert row["metadata"]["unset"] is True
    row = (await cabinet.patch(f"/api/pricing/prices/{row['id']}", json={"amount": 0})).json()
    assert "unset" not in row["metadata"], "zero that the owner typed is a price"


async def test_same_name_is_refused_and_a_removed_one_comes_back(cabinet):
    row = (await cabinet.post(URL, json={"name": "Прямая раздвижная", "amount": 100})).json()
    twice = await cabinet.post(URL, json={"name": "прямая  РАЗДВИЖНАЯ", "amount": 120})
    assert twice.status_code == 409 and twice.json()["detail"] == "«Прямая раздвижная» уже есть в списке."
    assert (await cabinet.patch(f"{URL}/{row['id']}", json={"name": "Прямая раздвижная", "is_active": False})).status_code == 200
    assert (await listed(cabinet))["Прямая раздвижная"]["is_active"] is False
    assert "её можно вернуть" in (await cabinet.post(URL, json={"name": "Прямая раздвижная"})).json()["detail"]
    assert (await cabinet.patch(f"{URL}/{row['id']}", json={"is_active": True})).json()["is_active"] is True


async def test_wrong_requests_change_nothing(cabinet):
    assert (await cabinet.post(URL, json={"name": "   "})).status_code == 422
    assert (await cabinet.post(URL, json={"name": "Угловая", "amount": -1})).status_code == 422
    assert (await cabinet.patch(f"{URL}/rate_shower_sliding", json={"name": "Другая"})).status_code == 404
    assert await listed(cabinet) == {}


async def test_the_bot_neither_sees_nor_counts_the_list(cabinet, pg_pool_integration):
    await pricing_cache.reload(pg_pool_integration)
    shower = {"place": "bathroom", "shape": "Г-образная", "partition_type": "sliding_2", "height": 2, "width_a": 1, "width_b": 1,
              "glass_type": "1", "frame_color": "1", "matting": "none"}
    before = pricing_cache.catalog_text(), calculate_price(**shower, cache=pricing_cache)
    await cabinet.post(URL, json={"name": "Угловая с двумя дверями", "amount": 210})
    await pricing_cache.reload(pg_pool_integration)
    assert (pricing_cache.catalog_text(), calculate_price(**shower, cache=pricing_cache)) == before
