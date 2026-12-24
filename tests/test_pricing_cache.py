import time
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from src.api import routes_pricing
from src.api.app import create_app
from src.api.deps import get_pool
from src.engine.pricing_cache import DEFAULT_MATERIALS, DEFAULT_PRICES, PricingCache
from src.engine.pricing_engine import calculate_price
from src.api.auth import create_access_token


def _rows(data):
    return [deepcopy(row) for row in data.values()]


@pytest.mark.asyncio
async def test_cache_loads_from_db(monkeypatch):
    async def fake_get_prices(_pool):
        return _rows(DEFAULT_PRICES)

    async def fake_get_materials(_pool):
        return _rows(DEFAULT_MATERIALS)

    monkeypatch.setattr("src.engine.pricing_cache.postgres.get_prices", fake_get_prices)
    monkeypatch.setattr("src.engine.pricing_cache.postgres.get_materials", fake_get_materials)

    cache = PricingCache()
    await cache.reload(object())

    assert cache.get_base_rate("sliding_2") == 150
    assert cache.get_frame_color("1") == DEFAULT_MATERIALS["frame_1"]["color"]


@pytest.mark.asyncio
async def test_cache_ttl_expired_reloads(monkeypatch):
    calls = 0
    cache = PricingCache(ttl=1)
    cache._loaded_at = time.monotonic() - 10

    async def fake_reload(_pool):
        nonlocal calls
        calls += 1
        cache._loaded_at = time.monotonic()

    monkeypatch.setattr(cache, "reload", fake_reload)

    await cache.ensure_loaded(object())

    assert calls == 1


def test_get_base_rate_matrix():
    cache = PricingCache()

    assert cache.get_base_rate("sliding_2") == 150
    assert cache.get_base_rate("fixed") == 130
    assert cache.get_base_rate("sliding_3") == 160
    assert cache.get_base_rate("sliding_4") == 160


def test_default_price_catalog_matches_price_pdf():
    expected_amounts = {
        "base_sliding2_standard": 150,
        "base_sliding3_standard": 160,
        "base_sliding4_standard": 160,
        "base_fixed_standard": 130,
        "addon_matting_solid": 7,
        "addon_matting_stripes": 12,
        "addon_matting_logo": 19,
        "addon_complex_pattern": 3,
        "glass_framed_2": 0,
        "glass_framed_3": 0,
        "glass_framed_4": 20,
        "frame_price_1": 0,
        "frame_price_2": 4,
        "frame_price_3": 0,
        "frame_price_4": 4,
        "frame_price_5": 4,
        "mod_volume_discount": 6,
    }

    for price_id, amount in expected_amounts.items():
        assert DEFAULT_PRICES[price_id]["amount"] == amount


def test_default_material_modifiers_match_price_pdf():
    for material_id in ("glass_1", "glass_2", "glass_3", "glass_4", "frame_1", "frame_3"):
        assert DEFAULT_MATERIALS[material_id]["price_modifier"] == 1.0

    for material_id in ("frame_2", "frame_4", "frame_5"):
        assert DEFAULT_MATERIALS[material_id]["price_modifier"] == 1.04


def test_get_base_rate_fallback():
    cache = PricingCache()

    assert cache.get_base_rate("unknown") == 150


def test_addon_price():
    cache = PricingCache()

    assert cache.get_addon_price("matting_solid") == 7
    # The owner, 24 December: a handle for 80 USD is a relic. It is a part of the price until the owner names a sum.
    assert cache.get_addon_price("handle") == 0 and "addon_handle \"Дверная ручка\" — входит в цену" in cache.catalog_text()
    cache._prices["addon_handle"]["amount"] = 15
    assert cache.get_addon_price("handle") == 15 and "addon_handle \"Дверная ручка\" — 15 USD/шт." in cache.catalog_text()


def test_frame_modifier():
    cache = PricingCache()

    assert [cache.frame_percent(code) for code in ("1", "2", "unknown")] == [0, 4, None]


def test_volume_discount():
    cache = PricingCache()

    assert cache.get_volume_discount() == (0.06, 8.0)


def test_calculate_price_fixed_standard():
    price = calculate_price(
        shape="Прямая",
        height=2,
        width_a=3,
        glass_type="1",
        frame_color="1",
        partition_type="fixed",
    )

    assert price["total_price"] == 780
    assert price["details"]["base_rate_per_sqm"] == 130


def test_calculate_price_sliding2_textured_with_matting():
    price = calculate_price(
        shape="Прямая",
        height=2,
        width_a=3,
        glass_type="4",
        frame_color="2",
        add_handle=True,
        partition_type="sliding_2",
        matting="matting_solid",
        complex_pattern=True,
    )

    assert price["details"]["base_price"] == 900
    assert price["details"]["glass_price"] == 120
    assert price["details"]["matting_price"] == 42
    assert price["details"]["complex_pattern_price"] == 18
    assert price["details"]["frame_surcharge"] == 43.2
    assert price["details"]["handle_price"] == 0
    assert price["total_price"] == 1123.2


def test_api_invalidates_cache(monkeypatch):
    async def fake_update_price(_pool, price_id, **fields):
        return {"id": price_id, **fields}

    monkeypatch.setattr(routes_pricing.postgres, "update_price", fake_update_price)
    routes_pricing.pricing_cache._loaded_at = 12345

    app = create_app()
    app.state.pg_pool = object()
    app.dependency_overrides[get_pool] = lambda: object()
    client = TestClient(app)

    response = client.patch(
        "/api/pricing/prices/base_fixed_standard",
        headers={"Authorization": f"Bearer {create_access_token({'sub': 'test-manager'})}"},
        json={"amount": 131},
    )

    assert response.status_code == 200
    assert routes_pricing.pricing_cache._loaded_at == 0
