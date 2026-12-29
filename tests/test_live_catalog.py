"""Catalogue consistency across turns in the WhatsApp pilot."""

import contextlib
import json
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.db import postgres
from src.engine.pricing_cache import DEFAULT_MATERIALS, DEFAULT_PRICES, PricingCache
from src.llm import actions_applier, live_catalog
from src.llm.prompt_builder import build_prompt
from src.models import ActionsJson
from tests.price_list import step


PARAMS = {
    "place": "room", "shape": "Прямая", "width_a": 3, "height": 2, "rows": 1, "cols": 2,
    "partition_type": "fixed", "no_door": True, "glass_type": "1", "frame_color": "1",
    "matting": "none", "add_handle": False,
}
PILOT = SimpleNamespace(waha_url="test")
ORDER = {"status": "new", "chat_id": 7, "details_json": PARAMS,
         "price": {"total_price": 780, "currency": "USD"}}
STATE = {"mode": "scheduling", "collected_params": {
    **PARAMS, "_rendered_order_id": "order", "_visit_consent": "order",
}}


@pytest.fixture
def shop(monkeypatch):
    materials = deepcopy(DEFAULT_MATERIALS)
    cache = PricingCache()
    prices = deepcopy(DEFAULT_PRICES) | deepcopy(cache.types)
    for module in (actions_applier, live_catalog):
        monkeypatch.setattr(module, "pricing_cache", cache)
    monkeypatch.setattr(postgres, "get_prices", AsyncMock(
        side_effect=lambda pool: deepcopy([row for row in prices.values() if "steps" not in row])))
    monkeypatch.setattr(postgres, "get_types", AsyncMock(
        side_effect=lambda pool: deepcopy([row for row in prices.values() if "steps" in row])))
    monkeypatch.setattr(postgres, "get_materials", AsyncMock(side_effect=lambda pool, **_: deepcopy(list(materials.values()))))
    monkeypatch.setattr(postgres, "get_order", AsyncMock(return_value=ORDER))
    monkeypatch.setattr(postgres, "upsert_conversation_state", AsyncMock(
        side_effect=lambda pool, chat_id, mode, step, params: {"mode": mode, "step": step, "collected_params": params}
    ))
    monkeypatch.setattr(postgres, "get_rendered_order_draft", AsyncMock(return_value=None))
    monkeypatch.setattr(postgres, "get_active_order_draft", AsyncMock(return_value=None))
    monkeypatch.setattr(postgres, "upsert_order_draft", AsyncMock())
    monkeypatch.setattr(postgres, "create_order", AsyncMock(return_value={}))
    monkeypatch.setattr(postgres, "mark_active_order_draft_rendered", AsyncMock())
    monkeypatch.setattr(actions_applier, "_together", lambda pool, _live: contextlib.nullcontext(pool))
    return cache, prices, materials


async def test_fresh_prompt_and_consent_reset(shop, monkeypatch):
    _, prices, materials = shop
    policy = AsyncMock(return_value={"usd_kgs": 87.25})
    monkeypatch.setattr("src.engine.business.get_policy", policy)
    state, catalog = await live_catalog.prepare_catalog(None, 7, STATE)
    assert state == STATE and "130 USD за м²" in catalog
    assert "_visit_consent = есть" in build_prompt("да", None, state, [], catalog=catalog)
    prices["base_fixed_standard"]["steps"] = [step(157.33)]
    prices["service_demo"] = {
        "id": "service_demo", "category": "service", "name": "Доставка", "metadata": {"unit": "piece", "mode": "ask"},
        "currency": "USD", "amount": 47,
    }
    materials["glass_4"]["is_active"] = False
    materials["frame_2"]["pending_codegen"] = True
    materials["frame_custom"] = dict(materials["frame_1"], id="frame_custom", name="Медь")
    policy.return_value = {"usd_kgs": 88.1}
    state, catalog = await live_catalog.prepare_catalog(None, 7, STATE)
    prompt = build_prompt("цена?", None, state, [], catalog=catalog)
    assert "157,33 USD за м²" in prompt and "130 USD за м²" not in prompt
    assert "47 USD/шт., только если клиент попросит" in prompt
    assert "Рифлёное" not in prompt and "_textured" not in prompt
    assert "Белый глянцевый" not in prompt and "Медь" in prompt
    assert "Бишкек" in prompt and "88.1 KGS" in prompt
    assert "расчёт устарел" in prompt and state["collected_params"] == {
        **PARAMS, "_last_order_id": "order"}
    assert ORDER["price"]["total_price"] == 780


async def test_before_design_and_after_visit(shop, monkeypatch):
    _, _, materials = shop
    monkeypatch.setattr("src.engine.business.get_policy", AsyncMock(return_value={"usd_kgs": None}))
    del materials["glass_1"]
    state, catalog = await live_catalog.prepare_catalog(None, 7, {"collected_params": PARAMS})
    assert "только USD" in catalog and "Сняты с продажи" in catalog
    assert "glass_type" not in state["collected_params"]
    assert state["collected_params"]["width_a"] == 3
    visit_state = {"collected_params": {**PARAMS, "_measurement_id": 123}}
    state, catalog = await live_catalog.prepare_catalog(None, 7, visit_state)
    assert state == visit_state and "Прозрачное" not in catalog


async def test_no_implicit_material_or_fallback_rate(shop):
    cache, prices, _ = shop
    prices["base_fixed_standard"]["is_active"] = False
    await cache.reload(None)
    assert not live_catalog.current_quote(ORDER)
    with pytest.raises(ValueError, match="сейчас не делаем"):
        cache.require_quotable(PARAMS)
    with pytest.raises(ValueError, match="как открывается"):
        cache.require_quotable(dict(PARAMS, partition_type="unknown"))
    unselected = dict(PARAMS, frame_color=None)
    with pytest.raises(ValueError, match="Какое взять стекло"):
        await actions_applier.apply_actions(
            ActionsJson(reply_text="ok", actions={"render_partition": unselected}),
            7, None, None, None, None, PILOT,
        )
    postgres.upsert_order_draft.assert_not_called()


async def test_withdrawn_before_visit(shop):
    _, _, materials = shop
    materials["glass_1"]["is_active"] = False
    fields = dict(measurement_date="2030-01-02", measurement_time="10:00", measurement_name="A",
                  measurement_phone="123456789", measurement_address="X")
    actions = ActionsJson(reply_text="ok", actions={
        "schedule_measurement": {"address": "X"}, "state_patch": {"collected_params": fields},
    })
    with pytest.raises(ValueError, match="Пересчитать"):
        await actions_applier.apply_actions(actions, 7, None, STATE, None, None, PILOT)
    postgres.upsert_conversation_state.assert_not_called()


@pytest.mark.parametrize("change", ["removed", "color", "price"])
async def test_render_rechecks_catalog(shop, monkeypatch, change):
    cache, prices, materials = shop
    materials["glass_1"]["roughness"] = Decimal("0.023")

    async def render(*_args):
        if change == "removed":
            del materials["glass_1"]
        elif change == "color":
            materials["frame_1"]["color"] = [0.5, 0.5, 0.5, 1]
        else:
            prices["base_fixed_standard"]["steps"] = [step(132)]
        return {"render_paths": {"0deg": "demo.png"}}

    monkeypatch.setattr(actions_applier, "render_partition", render)
    actions = ActionsJson(reply_text="ok", actions={"render_partition": PARAMS})
    operation = actions_applier.apply_actions(actions, 7, None, None, None, None, PILOT)
    if change in ("removed", "color"):
        with pytest.raises(ValueError, match="нет в наличии|оттенок"):
            await operation
        postgres.create_order.assert_not_called()
    else:
        convert = AsyncMock()
        monkeypatch.setattr(actions_applier, "convert_price", convert)
        result = await operation
        price = result["price"]
        assert price["total_price"] == 792
        assert json.loads(json.dumps(price))["materials"]["glass_1"]["roughness"] == 0.023
        convert.assert_awaited_once_with(None, price)
        assert live_catalog.current_quote(dict(ORDER, price=price))
        materials["glass_1"]["name"] = "Другой оттенок"
        await cache.reload(None)
        assert live_catalog.current_quote(dict(ORDER, price=price)), "a new name changes neither the sum nor the picture"
        materials["glass_1"]["color"] = [0.2, 0.4, 0.9, 0.4]
        await cache.reload(None)
        assert not live_catalog.current_quote(dict(ORDER, price=price))
        assert live_catalog.current_quote(dict(ORDER, price=price, status="confirmed")), "the master has agreed on it"


async def test_change_of_prices_during_the_answer_is_noticed(shop, monkeypatch):
    _, prices, _ = shop
    monkeypatch.setattr("src.engine.business.get_policy", AsyncMock(return_value={"usd_kgs": None}))
    prices["base_fixed_standard"]["steps"] = [step(180)]
    _, catalog = await live_catalog.prepare_catalog(None, 7, STATE)
    assert await live_catalog.is_current(None, catalog)
    prices["base_fixed_standard"]["steps"] = [step(182)]
    assert not await live_catalog.is_current(None, catalog)


async def test_catalog_contains_only_applicable_tariffs(shop, monkeypatch):
    cache, prices, materials = shop
    monkeypatch.setattr("src.engine.business.get_policy", AsyncMock(return_value={"usd_kgs": 87.3}))
    state, catalog = await live_catalog.prepare_catalog(None, 7, None)
    assert state is None
    assert "87.3 KGS" in catalog
    assert "Дверная ручка" in catalog
    variant = dict(PARAMS, matting="matting_logo", complex_pattern=True, add_handle=True, frame_color="2")
    cache.require_quotable(variant)
    del prices["addon_handle"]
    del materials["glass_1"]
    await cache.reload(None)
    with pytest.raises(ValueError, match="нет в наличии"):
        cache.require_available("1", "2")
    with pytest.raises(ValueError, match="нет цены"):
        cache.require_quotable(dict(variant, glass_type="2", partition_type="sliding_2"))
    cache.require_quotable(dict(PARAMS, glass_type="2"))
    assert "Дверная ручка" not in cache.catalog_text()


async def test_as_issued_usd_and_kgs_agree_with_server(shop, monkeypatch):
    from src.engine.business import convert_price

    pool = AsyncMock()
    pool.fetchrow.return_value = {"usd_kgs": 87.25, "followup_hours": 24}
    price = deepcopy(ORDER["price"])
    await convert_price(pool, price)
    monkeypatch.setattr(postgres, "get_order", AsyncMock(return_value=dict(ORDER, price=price)))
    pool.fetchrow.return_value = {"usd_kgs": 88.25, "followup_hours": 24}
    state, catalog = await live_catalog.prepare_catalog(pool, 7, STATE)
    assert state == STATE
    assert "88.25 KGS" in catalog and "68 055 сом (1 USD = 87,25 сом)" in catalog
    assert await live_catalog.is_current(pool, catalog)
    monkeypatch.setattr(postgres, "get_order", AsyncMock(return_value=dict(ORDER, chat_id=8)))
    state, catalog = await live_catalog.prepare_catalog(pool, 7, STATE)
    assert "68 055 сом" not in catalog
