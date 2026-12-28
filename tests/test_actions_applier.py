from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.llm import actions_applier
from src.models import ActionsJson


@pytest.mark.asyncio
async def test_apply_actions_no_actions_returns_empty_result():
    result = await actions_applier.apply_actions(
        ActionsJson(reply_text="ok", actions=None),
        1,
        None,
        None,
        object(),
        object(),
        SimpleNamespace(),
    )

    assert result == {"render_paths": None, "price": None, "measurement": None, "order": None}


@pytest.mark.asyncio
async def test_apply_actions_updates_profile_and_state(monkeypatch):
    calls = []

    async def fake_update_client(_pool, chat_id, **fields):
        calls.append(("client", chat_id, fields))

    async def fake_upsert_state(_pool, chat_id, mode, step, collected_params):
        calls.append(("state", chat_id, mode, step, collected_params))

    async def fake_upsert_draft(_pool, chat_id, collected_params, status="collecting", request_id=None):
        calls.append(("draft", chat_id, collected_params, status, request_id))
        return {"request_id": request_id or "draft-1", "collected_params": collected_params}

    monkeypatch.setattr(actions_applier.postgres, "update_client", fake_update_client)
    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", fake_upsert_draft)

    actions = ActionsJson(
        reply_text="ok",
        actions={
            "update_client_profile": {"name": "Анна", "phone": "+1", "address": "Addr"},
            "state_patch": {
                "mode": "collecting",
                "step": "ask_glass",
                "collected_params": {"shape": "Прямая"},
            },
        },
    )

    await actions_applier.apply_actions(actions, 10, None, {"mode": "idle"}, object(), object(), SimpleNamespace())

    assert calls[0] == ("client", 10, {"name": "Анна", "phone": "+1", "address": "Addr"})
    assert calls[1] == ("state", 10, "collecting", "ask_glass", {"shape": "Прямая"})
    assert calls[2] == ("draft", 10, {"shape": "Прямая"}, "collecting", None)


@pytest.mark.asyncio
async def test_apply_actions_render_creates_order_and_notifies_manager(monkeypatch):
    calls = []

    async def fake_render_partition(params, request_id, settings):
        calls.append(("render", params.shape, request_id))
        return {"render_paths": {"0deg": "/tmp/a.png"}}

    async def fake_create_order(_pool, request_id, chat_id, details_json, render_paths, price):
        calls.append(("order", request_id, chat_id, details_json, render_paths, price))
        return {"request_id": request_id}

    async def fake_insert_outbound_event(_pool, *, chat_id, channel="telegram", reply_text="", reply_markup=None, bot_type="client", inbound_event_id=None, external_chat_id=None, idempotency_key=None):
        calls.append(("manager_message", channel, chat_id, reply_text))
        return 1

    async def fake_ensure_loaded(_pool):
        calls.append(("cache",))

    async def fake_get_active_draft(_pool, chat_id):
        calls.append(("get_draft", chat_id))
        return {"request_id": "request-1", "collected_params": {}}

    async def fake_get_rendered_draft(_pool, chat_id):
        calls.append(("get_rendered_draft", chat_id))
        return None

    async def fake_upsert_draft(_pool, chat_id, collected_params, status="collecting", request_id=None):
        calls.append(("draft", chat_id, collected_params, status, request_id))
        return {"request_id": request_id or "request-1", "collected_params": collected_params}

    async def fake_mark_draft_rendered(_pool, chat_id, request_id):
        calls.append(("draft_rendered", chat_id, request_id))

    async def fake_upsert_state(_pool, chat_id, mode, step, collected_params):
        calls.append(("state", chat_id, mode, step, collected_params))

    monkeypatch.setattr(actions_applier, "render_partition", fake_render_partition)
    monkeypatch.setattr(actions_applier.pricing_cache, "reload", fake_ensure_loaded)
    monkeypatch.setattr(actions_applier.postgres, "create_order", fake_create_order)
    monkeypatch.setattr(actions_applier.postgres, "get_rendered_order_draft", fake_get_rendered_draft)
    monkeypatch.setattr(actions_applier.postgres, "get_active_order_draft", fake_get_active_draft)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", fake_upsert_draft)
    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "mark_active_order_draft_rendered", fake_mark_draft_rendered)
    monkeypatch.setattr(actions_applier.postgres, "insert_outbound_event", fake_insert_outbound_event)
    monkeypatch.setattr(actions_applier, "uuid4", lambda: "request-1")

    settings = SimpleNamespace(manager_whatsapp_numbers_list=["77001000100"])
    actions = ActionsJson(
        reply_text="ok",
        actions={
            "render_partition": {
                "place": "room", "shape": "Прямая",
                "height": 2.5,
                "width_a": 3,
                "partition_type": "sliding_2",
                "glass_type": "1",
                "frame_color": "1",
                "matting": "none",
                "add_handle": False,
                "rows": 1,
                "cols": 2,
            }
        },
    )

    result = await actions_applier.apply_actions(actions, 10, None, None, object(), object(), settings)

    assert result["order"]["request_id"] == "request-1"
    assert result["price"]["total_price"] > 0
    assert any(call[0] == "manager_message" for call in calls)
    assert ("draft_rendered", 10, "request-1") in calls
    assert ("get_rendered_draft", 10) in calls


@pytest.mark.asyncio
async def test_apply_actions_reuses_existing_rendered_order(monkeypatch):
    calls = []

    async def fake_render_partition(*_args, **_kwargs):
        calls.append("render")
        return {"render_paths": {"0deg": "/tmp/a.png"}}

    async def fake_create_order(*_args, **_kwargs):
        calls.append("order")
        return {"request_id": "new-order"}

    async def fake_get_rendered_draft(_pool, chat_id):
        assert chat_id == 10
        from src.llm.actions_applier import normalize_render_params
        from src.models import RenderPartitionAction
        return {
            "request_id": "draft-1",
            "chat_id": 10,
            "status": "rendered",
            "rendered_order_id": "order-1",
            "order_status": "new",
            "details_json": normalize_render_params(RenderPartitionAction(
                shape="Прямая",
                height=2.5,
                width_a=3,
                partition_type="sliding_2",
                glass_type="1",
                frame_color="1",
                matting="none",
                add_handle=False,
                rows=1,
                cols=2,
            ).model_dump(exclude_none=True)),
            "render_paths": {"0deg": "/tmp/a.png"},
            "price": {"total_price": 100, "currency": "USD"},
            "collected_params": {"shape": "Прямая"},
        }

    async def fake_upsert_state(_pool, chat_id, mode, step, collected_params):
        calls.append(("state", chat_id, mode, step, collected_params))

    async def fake_upsert_draft(*_args, **_kwargs):
        calls.append("draft")
        return {}

    monkeypatch.setattr(actions_applier, "render_partition", fake_render_partition)
    monkeypatch.setattr(actions_applier.postgres, "create_order", fake_create_order)
    monkeypatch.setattr(actions_applier.postgres, "get_rendered_order_draft", fake_get_rendered_draft)
    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", fake_upsert_draft)

    actions = ActionsJson(
        reply_text="ok",
        actions={
            "render_partition": {
                "place": "room", "shape": "Прямая",
                "height": 2.5,
                "width_a": 3,
                "partition_type": "sliding_2",
                "glass_type": "1",
                "frame_color": "1",
                "matting": "none",
                "add_handle": False,
                "rows": 1,
                "cols": 2,
            },
            "state_patch": {"mode": "scheduling", "step": "ask_time", "collected_params": {}},
        },
    )

    result = await actions_applier.apply_actions(
        actions,
        10,
        None,
        {"mode": "rendering", "collected_params": {"shape": "Прямая"}},
        object(),
        object(),
        SimpleNamespace(),
    )

    assert result["render_reused"] is True
    # render_paths must NOT be populated on reuse — the user already received
    # this exact render in the original turn; re-sending the same images on
    # every "ничего не меняли" turn was spamming the chat (see commit msg).
    assert result["render_paths"] is None
    assert result["price"] == {"total_price": 100, "currency": "USD"}
    assert "render" not in calls


@pytest.mark.asyncio
async def test_render_reuse_rejects_stale_rendered_order_when_params_changed(monkeypatch):
    calls = []

    async def fake_render_partition(*_args, **_kwargs):
        calls.append("render")
        return {"render_paths": {"0deg": "/tmp/new.png"}}

    async def fake_create_order(*_args, **_kwargs):
        calls.append("order")
        return {"request_id": "new-order"}

    async def fake_get_rendered_draft(_pool, chat_id):
        return {
            "request_id": "draft-1",
            "chat_id": 10,
            "status": "rendered",
            "rendered_order_id": "order-1",
            "order_status": "new",
            "details_json": {
                "place": "room", "shape": "Прямая",
                "height": 2.5,
                "width_a": 3,
                "partition_type": "sliding_2",
                "glass_type": "1",
                "frame_color": "1",
                "matting": "none",
                "add_handle": False,
                "rows": 1,
                "cols": 2,
            },
            "render_paths": {"0deg": "/tmp/a.png"},
            "price": {"total_price": 100, "currency": "USD"},
            "collected_params": {"shape": "Прямая"},
        }

    async def fake_get_active_draft(*_args, **_kwargs):
        return {"request_id": "draft-1"}

    async def fake_upsert_state(_pool, chat_id, mode, step, collected_params):
        calls.append(("state", chat_id, mode, step, collected_params))

    async def fake_upsert_draft(*_args, **_kwargs):
        calls.append("draft")
        return {}

    async def fake_mark_draft_rendered(*_args, **_kwargs):
        pass

    async def fake_reload(*args, **kwargs):
        pass

    def fake_calculate_price(*args, **kwargs):
        return {"total_price": 200, "currency": "USD"}

    async def fake_insert_outbound_event(*_args, **_kwargs):
        return 1

    monkeypatch.setattr(actions_applier, "render_partition", fake_render_partition)
    monkeypatch.setattr(actions_applier.postgres, "create_order", fake_create_order)
    monkeypatch.setattr(actions_applier.postgres, "get_rendered_order_draft", fake_get_rendered_draft)
    monkeypatch.setattr(actions_applier.postgres, "get_active_order_draft", fake_get_active_draft)
    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", fake_upsert_draft)
    monkeypatch.setattr(actions_applier.postgres, "mark_active_order_draft_rendered", fake_mark_draft_rendered)
    monkeypatch.setattr(actions_applier.pricing_cache, "reload", fake_reload)
    monkeypatch.setattr(actions_applier, "calculate_price", fake_calculate_price)
    monkeypatch.setattr(actions_applier.postgres, "insert_outbound_event", fake_insert_outbound_event)
    settings = SimpleNamespace(manager_whatsapp_numbers_list=[])

    actions = ActionsJson(
        reply_text="ok",
        actions={
            "render_partition": {
                "place": "room", "shape": "Г-образная", # CHANGED PARAMETER
                "height": 2.5,
                "width_a": 3,
                "width_b": 1,
                "shape_side": "left",
                "partition_type": "sliding_2",
                "glass_type": "1",
                "frame_color": "1",
                "matting": "none",
                "add_handle": False,
                # Per-wall grids replace top-level rows/cols for L/U shapes.
                "rows_front": 1, "cols_front": 2,
                "rows_side": 1, "cols_side": 1,
            },
            "state_patch": {"mode": "rendering", "step": "ask_time", "collected_params": {"_rendered_order_id": "order-1"}},
        },
    )

    result = await actions_applier.apply_actions(
        actions,
        10,
        None,
        {"mode": "rendering", "collected_params": {"_rendered_order_id": "order-1"}},
        object(),
        object(),
        settings,
    )

    assert result.get("render_reused") is not True
    assert result["render_paths"] == {"0deg": "/tmp/new.png"}
    assert "render" in calls
    # Make sure stale binding is removed from state patch if any
    for call in calls:
        if call[0] == "state":
            assert "_rendered_order_id" not in call[4] or call[4]["_rendered_order_id"] != "order-1"
    assert result["order"]["request_id"] == "new-order"
    assert "render" in calls
    assert "order" in calls


@pytest.mark.asyncio
async def test_render_geometry_diff_is_logged_with_changed_keys(monkeypatch, caplog):
    """Telemetry: when Gemini's render_partition args differ from the previous
    rendered order, we log exactly which geometry fields changed. This lets
    ops spot cases where the LLM mutated a param the client didn't ask for
    (e.g. 2026-05-12 chat 996550924327: glass_type went 1→2 on a bare 'Ок').
    """
    import logging

    async def fake_render_partition(*_args, **_kwargs):
        return {"render_paths": {"0deg": "/tmp/new.png"}}

    async def fake_create_order(*_args, **_kwargs):
        return {"request_id": "new-order"}

    async def fake_get_rendered_draft(_pool, chat_id):
        return {
            "request_id": "draft-1",
            "chat_id": 10,
            "status": "rendered",
            "rendered_order_id": "order-1",
            "order_status": "new",
            "details_json": {
                "place": "room", "shape": "Прямая", "height": 2.5, "width_a": 3,
                "partition_type": "sliding_2", "glass_type": "1",
                "frame_color": "1", "matting": "none",
                "add_handle": False, "rows": 1, "cols": 2,
            },
            "render_paths": {"0deg": "/tmp/a.png"},
            "price": {"total_price": 100, "currency": "USD"},
            "collected_params": {"shape": "Прямая"},
        }

    async def _noop(*_a, **_k): return None
    async def _passthrough(*_a, **_k): return {"request_id": "draft-1"}

    monkeypatch.setattr(actions_applier, "render_partition", fake_render_partition)
    monkeypatch.setattr(actions_applier.postgres, "create_order", fake_create_order)
    monkeypatch.setattr(actions_applier.postgres, "get_rendered_order_draft", fake_get_rendered_draft)
    monkeypatch.setattr(actions_applier.postgres, "get_active_order_draft", _passthrough)
    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", _noop)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", _noop)
    monkeypatch.setattr(actions_applier.postgres, "mark_active_order_draft_rendered", _noop)
    monkeypatch.setattr(actions_applier.pricing_cache, "reload", _noop)
    monkeypatch.setattr(actions_applier, "calculate_price",
                        lambda *a, **k: {"total_price": 200, "currency": "USD"})
    monkeypatch.setattr(actions_applier.postgres, "insert_outbound_event", _noop)

    actions = ActionsJson(
        reply_text="ok",
        actions={
            "render_partition": {
                "place": "room", "shape": "Прямая", "height": 2.5, "width_a": 3,
                "partition_type": "sliding_2",
                "glass_type": "2",       # <-- mutated by Gemini without client asking
                "frame_color": "1", "matting": "none",
                "add_handle": False, "rows": 1, "cols": 2,
            },
            "state_patch": {"mode": "rendering", "step": "ask_time",
                            "collected_params": {"_rendered_order_id": "order-1"}},
        },
    )
    # Make caplog see the actions_applier logger (setup_logger sets propagate=False)
    import logging as _logging
    log = _logging.getLogger("src.llm.actions_applier")
    prev = log.propagate
    log.propagate = True
    try:
        with caplog.at_level(_logging.INFO, logger="src.llm.actions_applier"):
            await actions_applier.apply_actions(
                actions, 10, None,
                {"mode": "rendering",
                 "collected_params": {"_rendered_order_id": "order-1"}},
                object(), object(),
                SimpleNamespace(manager_whatsapp_numbers_list=[]),
            )
    finally:
        log.propagate = prev

    diff_records = [r for r in caplog.records if r.message == "render_geometry_diff"]
    assert diff_records, "Expected a render_geometry_diff telemetry record"
    rec = diff_records[-1]
    assert getattr(rec, "chat_id", None) == 10
    assert "glass_type" in getattr(rec, "changed_keys", [])


@pytest.mark.asyncio
async def test_apply_actions_blocks_render_until_required_fields(monkeypatch):
    calls = []

    async def fake_render_partition(*_args, **_kwargs):
        calls.append("render")
        return {"render_paths": {"0deg": "/tmp/a.png"}}

    async def fake_get_rendered_draft(*_args, **_kwargs):
        return None

    monkeypatch.setattr(actions_applier, "render_partition", fake_render_partition)
    monkeypatch.setattr(actions_applier.postgres, "get_rendered_order_draft", fake_get_rendered_draft)

    actions = ActionsJson(
        reply_text="ok",
        actions={
            "render_partition": {
                "place": "room", "shape": "Г-образная",
                "height": 2.5,
                "width_a": 3,
                "width_b": 1,
                "partition_type": "sliding_2",
                "glass_type": "1",
                "frame_color": "1",
                "matting": "none",
                "add_handle": False,
                "rows": 1,
                "cols": 2,
            }
        },
    )

    result = await actions_applier.apply_actions(actions, 10, None, None, object(), object(), SimpleNamespace())

    assert "shape_side" in result["render_missing_params"]
    assert calls == []


@pytest.mark.asyncio
async def test_apply_actions_schedule_measurement(monkeypatch):
    calls = []
    from datetime import datetime
    from zoneinfo import ZoneInfo

    fake_measurement = {
        "id": 1,
        "client_chat_id": 10,
        "scheduled_time": datetime(2026, 4, 14, 10, 0, tzinfo=ZoneInfo("Asia/Bishkek")),
        "address": "Addr",
        "client_name": "Анна",
        "client_phone": "+1",
        "status": "scheduled",
    }

    async def fake_schedule_measurement(**kwargs):
        calls.append(("schedule", kwargs))
        return fake_measurement

    async def fake_update_client(_pool, chat_id, **fields):
        calls.append(("client", chat_id, fields))

    async def fake_insert_outbound_event(_pool, *, chat_id, channel="telegram", reply_text="", reply_markup=None, bot_type="client", inbound_event_id=None, external_chat_id=None, idempotency_key=None):
        calls.append(("msg", channel, chat_id))
        return 1

    async def fake_get_rendered_draft(_pool, chat_id):
        assert chat_id == 10
        return None

    monkeypatch.setattr(actions_applier, "schedule_measurement", fake_schedule_measurement)
    monkeypatch.setattr(actions_applier.postgres, "update_client", fake_update_client)
    monkeypatch.setattr(actions_applier.postgres, "get_rendered_order_draft", fake_get_rendered_draft)
    monkeypatch.setattr(actions_applier.postgres, "insert_outbound_event", fake_insert_outbound_event)
    settings = SimpleNamespace(
        manager_whatsapp_numbers_list=["77001000100"],
        timezone="Asia/Bishkek",
    )
    actions = ActionsJson(
        reply_text="ok",
        actions={
            "schedule_measurement": {
                "date": "2026-04-14",
                "time": "10:00",
                "client_name": "Анна",
                "phone": "+1",
                "address": "Addr",
            },
            "state_patch": {
                "mode": "scheduling",
                "step": "measurement_ready",
                "collected_params": {
                    "measurement_date": "2026-04-14",
                    "measurement_time": "10:00",
                    "measurement_name": "Анна",
                    "measurement_phone": "+1",
                    "measurement_address": "Addr",
                },
            },
        },
    )

    async def fake_upsert_state(*_args, **_kwargs):
        return None

    async def fake_upsert_draft(*_args, **_kwargs):
        return {"request_id": "draft-1", "collected_params": {}}

    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", fake_upsert_draft)

    result = await actions_applier.apply_actions(actions, 10, None, None, object(), object(), settings)

    assert result["measurement"]["id"] == 1
    assert any(c[0] == "schedule" for c in calls)
    assert any(c[0] == "msg" for c in calls)  # manager was notified


@pytest.mark.asyncio
async def test_apply_actions_schedule_measurement_links_existing_rendered_order(monkeypatch):
    calls = []
    from datetime import datetime
    from zoneinfo import ZoneInfo

    async def fake_schedule_measurement(**kwargs):
        calls.append(("schedule", kwargs))
        return {
            "id": 9,
            "client_chat_id": 10,
            "scheduled_time": datetime(2026, 4, 23, 11, 0, tzinfo=ZoneInfo("Asia/Bishkek")),
            "address": "Addr",
            "client_name": "Анна",
            "client_phone": "+1",
            "status": "scheduled",
            "order_request_id": kwargs.get("order_request_id"),
        }

    async def fake_get_rendered_draft(_pool, chat_id):
        assert chat_id == 10
        from src.llm.actions_applier import normalize_render_params
        from src.models import RenderPartitionAction
        return {
            "request_id": "draft-1",
            "chat_id": 10,
            "status": "rendered",
            "rendered_order_id": "order-1",
            "order_status": "new",
            "details_json": normalize_render_params(RenderPartitionAction(
                shape="Прямая",
                height=2.5,
                width_a=3,
                partition_type="sliding_2",
                glass_type="1",
                frame_color="1",
                matting="none",
                add_handle=False,
                rows=1,
                cols=2,
            ).model_dump(exclude_none=True)),
            "render_paths": {"0deg": "/tmp/a.png"},
            "price": {"total_price": 100, "currency": "USD"},
            "collected_params": {"shape": "Прямая"},
        }

    async def fake_update_client(*_args, **_kwargs):
        return None

    async def fake_insert_outbound_event(_pool, *, chat_id, channel="telegram", reply_text="", reply_markup=None, bot_type="client", inbound_event_id=None, external_chat_id=None, idempotency_key=None):
        calls.append(("msg", chat_id, reply_text))
        return 1

    async def fake_upsert_state(*_args, **_kwargs):
        return None

    async def fake_upsert_draft(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(actions_applier, "schedule_measurement", fake_schedule_measurement)
    monkeypatch.setattr(actions_applier.postgres, "get_rendered_order_draft", fake_get_rendered_draft)
    monkeypatch.setattr(actions_applier.postgres, "update_client", fake_update_client)
    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", fake_upsert_draft)
    monkeypatch.setattr(actions_applier.postgres, "insert_outbound_event", fake_insert_outbound_event)
    settings = SimpleNamespace(manager_whatsapp_numbers_list=["77001000100"], timezone="Asia/Bishkek")
    actions = ActionsJson(
        reply_text="ok",
        actions={
            "schedule_measurement": {
                "date": "2026-04-23",
                "time": "11:00",
                "client_name": "Анна",
                "phone": "+1",
                "address": "Addr",
            },
            "state_patch": {
                "mode": "scheduling",
                "step": "measurement_ready",
                "collected_params": {
                    "measurement_date": "2026-04-23",
                    "measurement_time": "11:00",
                    "measurement_name": "Анна",
                    "measurement_phone": "+1",
                    "measurement_address": "Addr",
                },
            },
        },
    )

    result = await actions_applier.apply_actions(
        actions,
        10,
        None,
        {"mode": "scheduling", "collected_params": {}},
        object(),
        object(),
        settings,
    )

    schedule_call = next(call for call in calls if call[0] == "schedule")
    assert schedule_call[1]["order_request_id"] == "order-1"
    assert result["measurement"]["order_request_id"] == "order-1"
    assert any(call[0] == "msg" and "Номер заказа: order" in call[2] for call in calls)


@pytest.mark.asyncio
async def test_apply_actions_suppresses_render_during_measurement_flow(monkeypatch):
    calls = []
    from datetime import datetime
    from zoneinfo import ZoneInfo

    async def fake_render_partition(*_args, **_kwargs):
        calls.append("render")
        return {"render_paths": {"0deg": "/tmp/a.png"}}

    async def fake_create_order(*_args, **_kwargs):
        calls.append("order")
        return {"request_id": "order-1"}

    async def fake_schedule_measurement(**kwargs):
        calls.append(("schedule", kwargs))
        return {
            "id": 5,
            "client_chat_id": 10,
            "scheduled_time": datetime(2026, 4, 23, 11, 0, tzinfo=ZoneInfo("Asia/Bishkek")),
            "address": "Addr",
            "client_name": "Анна",
            "client_phone": "+1",
            "status": "scheduled",
        }

    async def fake_update_client(_pool, chat_id, **fields):
        calls.append(("client", chat_id, fields))
    async def fake_insert_outbound_event(_pool, *, chat_id, channel="telegram", reply_text="", reply_markup=None, bot_type="client", inbound_event_id=None, external_chat_id=None, idempotency_key=None):
        calls.append("manager_msg")
        return 1

    async def fake_upsert_state(_pool, chat_id, mode, step, collected_params):
        calls.append(("state", chat_id, mode, step, collected_params))

    async def fake_upsert_draft(_pool, chat_id, collected_params, status="collecting", request_id=None):
        calls.append(("draft", chat_id, collected_params, status, request_id))
        return {"request_id": request_id or "draft-1", "collected_params": collected_params}

    async def fake_get_rendered_draft(_pool, chat_id):
        assert chat_id == 10
        return None

    monkeypatch.setattr(actions_applier, "render_partition", fake_render_partition)
    monkeypatch.setattr(actions_applier.postgres, "create_order", fake_create_order)
    monkeypatch.setattr(actions_applier, "schedule_measurement", fake_schedule_measurement)
    monkeypatch.setattr(actions_applier.postgres, "get_rendered_order_draft", fake_get_rendered_draft)
    monkeypatch.setattr(actions_applier.postgres, "update_client", fake_update_client)
    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", fake_upsert_draft)
    monkeypatch.setattr(actions_applier.postgres, "insert_outbound_event", fake_insert_outbound_event)
    settings = SimpleNamespace(
        manager_whatsapp_numbers_list=[],
        timezone="Asia/Bishkek",
    )
    actions = ActionsJson(
        reply_text="ok",
        actions={
            "render_partition": {
                "place": "room", "shape": "Прямая",
                "height": 2.5,
                "width_a": 3,
                "partition_type": "sliding_2",
                "glass_type": "1",
                "frame_color": "1",
                "matting": "none",
                "add_handle": False,
                "rows": 1,
                "cols": 2,
            },
            "schedule_measurement": {
                "date": "2026-04-23",
                "time": "11:00",
                "client_name": "Анна",
                "phone": "+1",
                "address": "Addr",
            },
            "state_patch": {
                "mode": "scheduling",
                "step": "collecting_contact_info",
                "collected_params": {
                    "measurement_date": "2026-04-23",
                    "measurement_time": "11:00",
                    "measurement_name": "Анна",
                    "measurement_phone": "+1",
                    "measurement_address": "Addr",
                },
            },
        },
    )

    result = await actions_applier.apply_actions(
        actions,
        10,
        None,
        {"mode": "rendering", "collected_params": {"shape": "Прямая"}},
        object(),
        object(),
        settings,
    )

    assert result["measurement"]["id"] == 5
    assert result["order"] is None
    assert "render" not in calls
    assert "order" not in calls
    assert any(c[0] == "state" and c[2] == "scheduling" for c in calls)

@pytest.mark.asyncio
async def test_apply_actions_blocks_measurement_without_explicit_schedule_state(monkeypatch):
    async def fake_update_client(*_args, **_kwargs):
        return None

    async def fake_get_rendered_draft(*_args, **_kwargs):
        return None

    monkeypatch.setattr(actions_applier.postgres, "update_client", fake_update_client)
    monkeypatch.setattr(actions_applier.postgres, "get_rendered_order_draft", fake_get_rendered_draft)

    settings = SimpleNamespace(manager_whatsapp_numbers_list=[], timezone="Asia/Bishkek")
    actions = ActionsJson(
        reply_text="ok",
        actions={
            "schedule_measurement": {
                "date": "2026-04-23",
                "time": "11:00",
                "client_name": "Анна",
                "phone": "+1",
                "address": "Addr",
            },
            "state_patch": {"mode": "scheduling", "step": "collecting_contact_info", "collected_params": {}},
        },
    )

    with pytest.raises(ValueError, match="осталось узнать дату, время"):
        await actions_applier.apply_actions(
            actions,
            10,
            None,
            {"mode": "scheduling", "collected_params": {"shape": "Прямая"}},
            object(),
            object(),
            settings,
        )


@pytest.mark.asyncio
async def test_apply_actions_invalid_state_transition_stays_current(monkeypatch):
    calls = []

    async def fake_upsert_state(_pool, chat_id, mode, step, collected_params):
        calls.append((chat_id, mode, step, collected_params))

    async def fake_upsert_draft(_pool, chat_id, collected_params, status="collecting", request_id=None):
        return {"request_id": request_id or "draft-1", "collected_params": collected_params}

    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", fake_upsert_draft)
    actions = ActionsJson(reply_text="ok", actions={"state_patch": {"mode": "rendering", "step": "bad"}})

    await actions_applier.apply_actions(actions, 10, None, {"mode": "idle"}, object(), object(), SimpleNamespace())

    assert calls == [(10, "idle", "bad", {})]


@pytest.mark.asyncio
async def test_apply_actions_state_patch_merges_existing_collected_params(monkeypatch):
    calls = []

    async def fake_upsert_state(_pool, chat_id, mode, step, collected_params):
        calls.append((chat_id, mode, step, collected_params))

    async def fake_upsert_draft(_pool, chat_id, collected_params, status="collecting", request_id=None):
        return {"request_id": request_id or "draft-1", "collected_params": collected_params}

    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", fake_upsert_draft)
    actions = ActionsJson(
        reply_text="ok",
        actions={"state_patch": {"mode": "collecting", "step": "dims", "collected_params": {"width_a": 2}}},
    )

    await actions_applier.apply_actions(
        actions,
        10,
        None,
        {"mode": "collecting", "collected_params": '{"shape": "Г-образная"}'},
        object(),
        object(),
        SimpleNamespace(),
    )

    assert calls == [(10, "collecting", "dims", {"shape": "Г-образная", "width_a": 2})]

@pytest.mark.asyncio
async def test_apply_actions_blocks_hallucinated_measurement_during_materials(monkeypatch):
    calls = []
    
    async def fake_schedule_measurement(**kwargs):
        calls.append(("schedule", kwargs))
        return {"id": 1}

    async def fake_insert_outbound_event(*_args, **_kwargs):
        return 1

    async def fake_upsert_state(_pool, chat_id, mode, step, collected_params):
        calls.append(("state", chat_id, mode, step, collected_params))

    monkeypatch.setattr(actions_applier, "schedule_measurement", fake_schedule_measurement)
    monkeypatch.setattr(actions_applier.postgres, "insert_outbound_event", fake_insert_outbound_event)
    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    
    actions = ActionsJson(
        reply_text="ok",
        actions={
            "schedule_measurement": {
                "date": "2026-04-23",
                "time": "11:00",
                "client_name": "Анна",
                "phone": "+1",
                "address": "Addr",
            },
            "state_patch": {"mode": "collecting", "step": "dims"}
        },
    )

    result = await actions_applier.apply_actions(
        actions,
        10,
        None,
        {"mode": "collecting", "step": "materials", "collected_params": {}},
        object(),
        object(),
        SimpleNamespace(),
    )

    assert result.get("measurement") is None
    assert "schedule" not in [c[0] for c in calls if isinstance(c, tuple)]
    assert ("state", 10, "collecting", "dims", {}) in calls


@pytest.mark.asyncio
async def test_schedule_measurement_routes_outbox_per_channel(monkeypatch):
    """WhatsApp manager → channel='whatsapp' with external_chat_id."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    outbox_rows = []

    fake_measurement = {
        "id": 42,
        "client_chat_id": 10,
        "scheduled_time": datetime(2026, 6, 1, 11, 0, tzinfo=ZoneInfo("Asia/Bishkek")),
        "address": "Addr",
        "client_name": "Тест",
        "client_phone": "+7900",
        "status": "scheduled",
    }

    async def fake_schedule_measurement(**kwargs):
        return fake_measurement

    async def fake_update_client(*_args, **_kwargs):
        return None

    async def fake_get_rendered_draft(_pool, chat_id):
        return None

    async def fake_upsert_state(*_args, **_kwargs):
        return None

    async def fake_upsert_draft(*_args, **_kwargs):
        return {"request_id": "draft-1", "collected_params": {}}

    async def fake_insert_outbound_event(_pool, *, chat_id, channel="telegram", reply_text="", reply_markup=None, bot_type="client", inbound_event_id=None, external_chat_id=None, idempotency_key=None):
        outbox_rows.append({
            "chat_id": chat_id,
            "channel": channel,
            "reply_text": reply_text,
            "reply_markup": reply_markup,
            "bot_type": bot_type,
            "external_chat_id": external_chat_id,
            "idempotency_key": idempotency_key,
        })
        return len(outbox_rows)

    monkeypatch.setattr(actions_applier, "schedule_measurement", fake_schedule_measurement)
    monkeypatch.setattr(actions_applier.postgres, "update_client", fake_update_client)
    monkeypatch.setattr(actions_applier.postgres, "get_rendered_order_draft", fake_get_rendered_draft)
    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", fake_upsert_draft)
    monkeypatch.setattr(actions_applier.postgres, "insert_outbound_event", fake_insert_outbound_event)

    settings = SimpleNamespace(
        manager_whatsapp_numbers_list=["77001234567"],
        timezone="Asia/Bishkek",
    )

    actions = ActionsJson(
        reply_text="ok",
        actions={
            "schedule_measurement": {
                "date": "2026-06-01",
                "time": "11:00",
                "client_name": "Тест",
                "phone": "+7900",
                "address": "Addr",
            },
            "state_patch": {
                "mode": "scheduling",
                "step": "measurement_ready",
                "collected_params": {
                    "measurement_date": "2026-06-01",
                    "measurement_time": "11:00",
                    "measurement_name": "Тест",
                    "measurement_phone": "+7900",
                    "measurement_address": "Addr",
                },
            },
        },
    )

    result = await actions_applier.apply_actions(actions, 10, None, None, object(), object(), settings)

    assert result["measurement"]["id"] == 42
    assert len(outbox_rows) == 1

    wa_row = next(r for r in outbox_rows if r["channel"] == "whatsapp")
    assert wa_row["chat_id"] == int("77001234567")
    assert wa_row["bot_type"] == "manager"
    assert wa_row["external_chat_id"] == "77001234567@s.whatsapp.net"
    assert wa_row["idempotency_key"] == f"new_measurement:42:77001234567"


@pytest.mark.asyncio
async def test_update_measurement_uses_state_id_and_notifies_managers(monkeypatch):
    """When _measurement_id is in state, address change goes through update_measurement
    (no schedule_measurement call → no self-conflict 'time taken' error)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    outbox_rows = []
    schedule_calls = []
    update_calls = []

    fake_measurement = {
        "id": 42,
        "client_chat_id": 10,
        "scheduled_time": datetime(2026, 6, 1, 11, 0, tzinfo=ZoneInfo("Asia/Bishkek")),
        "updated_at": datetime(2026, 6, 1, 11, 0, tzinfo=ZoneInfo("Asia/Bishkek")),
        "address": "Новый адрес 76",
        "client_name": "Тест",
        "client_phone": "+7900",
        "status": "scheduled",
    }

    async def fake_schedule_measurement(**kwargs):
        schedule_calls.append(kwargs)
        return fake_measurement

    async def fake_update_measurement(**kwargs):
        update_calls.append(kwargs)
        return fake_measurement

    async def fake_update_client(*_args, **_kwargs):
        return None

    async def fake_upsert_state(*_args, **_kwargs):
        return None

    async def fake_get_active(_pool, _chat_id):
        return None  # we won't fall through here — measurement_id comes from state

    async def fake_insert_outbound_event(_pool, *, chat_id, channel="telegram", reply_text="", reply_markup=None, bot_type="client", inbound_event_id=None, external_chat_id=None, idempotency_key=None):
        outbox_rows.append({
            "chat_id": chat_id,
            "channel": channel,
            "reply_text": reply_text,
            "bot_type": bot_type,
            "external_chat_id": external_chat_id,
            "idempotency_key": idempotency_key,
        })
        return len(outbox_rows)

    monkeypatch.setattr(actions_applier, "schedule_measurement", fake_schedule_measurement)
    monkeypatch.setattr(actions_applier, "update_measurement", fake_update_measurement)
    monkeypatch.setattr(actions_applier, "get_active_measurement_for_chat", fake_get_active)
    monkeypatch.setattr(actions_applier.postgres, "update_client", fake_update_client)
    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "insert_outbound_event", fake_insert_outbound_event)

    settings = SimpleNamespace(
        manager_whatsapp_numbers_list=["77001234567"],
        timezone="Asia/Bishkek",
    )

    actions = ActionsJson(
        reply_text="Адрес обновлён.",
        actions={
            "update_measurement": {"address": "Новый адрес 76"},
            "state_patch": {
                "mode": "scheduling", "step": "confirming",
                "collected_params": {"_measurement_id": 42},
            },
        },
    )

    # state.collected_params contains _measurement_id=42 — applier must use it
    state = {"mode": "scheduling", "collected_params": {"_measurement_id": 42}}

    result = await actions_applier.apply_actions(actions, 10, None, state, object(), object(), settings)

    assert result["measurement"]["id"] == 42
    assert len(schedule_calls) == 0, "schedule_measurement must NOT be called when updating"
    assert len(update_calls) == 1
    assert update_calls[0]["measurement_id"] == 42
    assert update_calls[0]["address"] == "Новый адрес 76"
    # Manager notified about the change
    wa = next(r for r in outbox_rows if r["channel"] == "whatsapp" and r["bot_type"] == "manager")
    assert "обновлён" in wa["reply_text"].lower()
    assert "Новый адрес 76" in wa["reply_text"]


@pytest.mark.asyncio
async def test_render_partition_routes_outbox_per_channel(monkeypatch):
    """new_order: WhatsApp manager → channel='whatsapp'."""
    outbox_rows = []

    async def fake_render_partition(params, request_id, settings):
        return {"render_paths": {"0deg": "/tmp/a.png"}}

    async def fake_create_order(_pool, request_id, chat_id, details_json, render_paths, price):
        return {"request_id": request_id}

    async def fake_insert_outbound_event(_pool, *, chat_id, channel="telegram", reply_text="", reply_markup=None, bot_type="client", inbound_event_id=None, external_chat_id=None, idempotency_key=None):
        outbox_rows.append({
            "chat_id": chat_id,
            "channel": channel,
            "reply_text": reply_text,
            "bot_type": bot_type,
            "external_chat_id": external_chat_id,
            "idempotency_key": idempotency_key,
        })
        return len(outbox_rows)

    async def fake_ensure_loaded(_pool):
        pass

    async def fake_get_active_draft(_pool, chat_id):
        return {"request_id": "request-1", "collected_params": {}}

    async def fake_get_rendered_draft(_pool, chat_id):
        return None

    async def fake_upsert_draft(_pool, chat_id, collected_params, status="collecting", request_id=None):
        return {"request_id": request_id or "request-1", "collected_params": collected_params}

    async def fake_mark_draft_rendered(_pool, chat_id, request_id):
        pass

    async def fake_upsert_state(_pool, chat_id, mode, step, collected_params):
        pass

    monkeypatch.setattr(actions_applier, "render_partition", fake_render_partition)
    monkeypatch.setattr(actions_applier.pricing_cache, "reload", fake_ensure_loaded)
    monkeypatch.setattr(actions_applier.postgres, "create_order", fake_create_order)
    monkeypatch.setattr(actions_applier.postgres, "get_rendered_order_draft", fake_get_rendered_draft)
    monkeypatch.setattr(actions_applier.postgres, "get_active_order_draft", fake_get_active_draft)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", fake_upsert_draft)
    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", fake_upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "mark_active_order_draft_rendered", fake_mark_draft_rendered)
    monkeypatch.setattr(actions_applier.postgres, "insert_outbound_event", fake_insert_outbound_event)
    monkeypatch.setattr(actions_applier, "uuid4", lambda: "request-1")

    settings = SimpleNamespace(
        manager_whatsapp_numbers_list=["77001234567"],
    )

    actions = ActionsJson(
        reply_text="ok",
        actions={
            "render_partition": {
                "place": "room", "shape": "Прямая",
                "height": 2.5,
                "width_a": 3,
                "partition_type": "sliding_2",
                "glass_type": "1",
                "frame_color": "1",
                "matting": "none",
                "add_handle": False,
                "rows": 1,
                "cols": 2,
            }
        },
    )

    result = await actions_applier.apply_actions(actions, 10, None, None, object(), object(), settings)

    assert result["order"]["request_id"] == "request-1"
    assert len(outbox_rows) == 1

    wa_row = next(r for r in outbox_rows if r["channel"] == "whatsapp")
    assert wa_row["chat_id"] == int("77001234567")
    assert wa_row["bot_type"] == "manager"
    assert wa_row["external_chat_id"] == "77001234567@s.whatsapp.net"
    assert wa_row["idempotency_key"] == "new_order:request-1:77001234567"


OLD_KITCHEN = {"shape": "Прямая", "height": 2.6, "width_a": 3.0, "object_type": "Кухня", "glass_type": "1",
               "partition_type": "sliding_2", "_rendered_order_id": "old", "_example": "photo.jpg"}


async def _saved_state(monkeypatch, collected, actions, **state):
    saved = []

    async def upsert_state(_pool, _chat, mode, step, params):
        saved.append((mode, step, params))

    async def ignore(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(actions_applier.postgres, "upsert_conversation_state", upsert_state)
    monkeypatch.setattr(actions_applier.postgres, "upsert_order_draft", ignore)
    monkeypatch.setattr(actions_applier.postgres, "abandon_current_order_draft", ignore)
    monkeypatch.setattr(actions_applier.hinged_handle, "talk_from", AsyncMock(return_value=None))
    await actions_applier.apply_actions(
        ActionsJson(reply_text="ok", actions=actions), 10, None,
        {"mode": "idle", "step": "rendering", "collected_params": dict(collected), **state},
        object(), object(), SimpleNamespace())
    # One more partition is written down before its calculation too, see apply_actions.
    assert len(saved) == 1 or len(saved) == 2 and saved[0][2] == saved[1][2] and saved[1][2]["_another"]
    return saved[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("new_photo", [True, False])
async def test_new_order_forgets_the_previous_partition(monkeypatch, new_photo):
    # The model repeats the old sizes and the old room next to the new answers.
    patch = {"place": "bathroom", "shape": "Пятиугольная", "partition_type": "swing",
             "height": 2.6, "width_a": 3.0, "object_type": "Кухня"}
    _mode, _step, params = await _saved_state(monkeypatch, OLD_KITCHEN, {
        "cancel_order": True, "state_patch": {"mode": "collecting", "collected_params": patch},
    }, new_example=new_photo)
    expected = {"place": "bathroom", "shape": "Пятиугольная", "partition_type": "swing"}
    assert params == (expected | {"_example": "photo.jpg"} if new_photo else expected)


@pytest.mark.asyncio
async def test_cancel_without_a_state_patch_also_clears_the_state(monkeypatch):
    assert await _saved_state(monkeypatch, OLD_KITCHEN, {"cancel_order": True}) == ("idle", None, {})


@pytest.mark.asyncio
async def test_another_room_after_the_calculation_starts_with_empty_sizes(monkeypatch):
    # Repeated old values go away. The client chooses them again for the new opening.
    patch = {**{key: value for key, value in OLD_KITCHEN.items() if not key.startswith("_")},
             "place": "bathroom", "height": 2.0}
    _mode, _step, params = await _saved_state(monkeypatch, OLD_KITCHEN, {
        "state_patch": {"mode": "collecting", "collected_params": patch}})
    assert params == {"place": "bathroom", "height": 2.0, "_rendered_order_id": "old", "_example": "photo.jpg", "_another": True}


@pytest.mark.asyncio
async def test_corrected_room_before_the_calculation_keeps_the_sizes(monkeypatch):
    before = {"place": "room", "height": 2.6, "width_a": 3.0}
    _mode, _step, params = await _saved_state(monkeypatch, before, {
        "state_patch": {"mode": "collecting", "collected_params": {"place": "office"}}}, mode="collecting")
    assert params == before | {"place": "office"}


@pytest.mark.asyncio
async def test_new_order_keeps_the_sizes_that_the_client_names_again(monkeypatch):
    from src.llm.actions_applier import _start_over

    old = {"place": "room", "height": 2.7, "width_a": 3, "door_width": 0.8, "glass_type": "2"}
    _collected, fresh = _start_over(old, dict(old), said="Начнём заново. Комната, 300 на 2,7")
    assert fresh == {"place": "room", "height": 2.7, "width_a": 3}
