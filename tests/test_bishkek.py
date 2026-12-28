from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from src.api import routes_measurements as api
from src.api.routes_pricing import PolicyChange, change_policy
from src.config import settings
from src.db import postgres
from src.engine import business, visit_decisions as visits, measurement_service as calendar


async def test_rate_and_followup_limits():
    pool = AsyncMock()
    pool.fetchrow.return_value = {"usd_kgs": 87.45, "followup_hours": 24}
    price = {"currency": "USD", "total_price": 1.1}
    await business.convert_price(pool, price)
    assert price["total_kgs"] == 96.20
    assert "96.20 KGS" in business.price_label(price)
    assert "87.45" in business.price_label(price)
    pool.fetchrow.return_value = {"usd_kgs": None, "followup_hours": 0}
    other = {"currency": "USD", "total_price": 1}
    await business.convert_price(pool, other)
    assert business.price_label(other) == "1 USD"
    assert (await change_policy(PolicyChange(followup_hours=0), pool))["followup_hours"] == 0
    for inputs in [{"usd_kgs": 0}, {"usd_kgs": -1}, {"followup_hours": 721}]:
        with pytest.raises(ValidationError):
            PolicyChange(**inputs)
    pool.fetch.return_value = [{"last_id": 10}]
    assert await api.followups(pool) == {"items": [{"last_id": 10}]}
    assert await api.dismiss(10, pool) == {"ok": True}


@pytest.fixture
def visit(monkeypatch):
    pool, conn = MagicMock(), AsyncMock()
    pool.acquire.return_value = nullcontext(conn)
    conn.transaction = MagicMock(return_value=nullcontext())
    now = datetime.now(UTC)
    row = dict(id=3, scheduled_time=now + timedelta(minutes=59), status="confirmed",
               client_chat_id=88, order_request_id=None, address="Бишкек, улица 1", pending_address=None,
               pending_reschedule_at=None, updated_at=now, reminder_version=0)
    conn.fetchrow.return_value = row
    pool.fetch = AsyncMock(return_value=[row])
    pool.fetchrow = AsyncMock(return_value=row)
    monkeypatch.setattr(settings, "manager_whatsapp_numbers", "12345678")
    monkeypatch.setattr(settings, "timezone", "Asia/Bishkek")
    monkeypatch.setattr(postgres, "insert_outbound_event", AsyncMock())
    monkeypatch.setattr(calendar, "update_measurement_status", AsyncMock(return_value=row))
    return pool, conn, row


async def test_late_cancellation_requires_current_time(visit):
    pool, conn, row = visit
    assert await visits.client_change(pool, 88, "Сколько стоит?") is None
    hint = await visits.client_change(pool, 88, "Можно отменить замер?")
    command = visits.cancellation(row)
    assert hint.endswith(" " + visits.cancel_question(row)) and "перенести" in hint
    with pytest.raises(ValueError, match="уже изменилось"):
        await visits.client_change(pool, 88, "Отмена 3 01.01.2000 12:00")
    calendar.update_measurement_status.assert_not_called()
    assert await visits.client_change(pool, 88, command)
    assert calendar.update_measurement_status.await_count == 1
    manager, customer = postgres.insert_outbound_event.await_args_list
    assert "СРОЧНО" in manager.args[2] and customer.args[1] == 88
    conn.fetchrow.return_value = None
    with pytest.raises(ValueError, match="Не вижу у вас"):
        await visits.client_change(pool, 89, command)


async def test_reject_only_current_proposal(visit):
    pool, conn, row = visit
    row["pending_reschedule_at"] = row["scheduled_time"] + timedelta(hours=3)
    command = visits.rejection(row)
    assert await visits.client_change(pool, 88, command)
    calendar.update_measurement_status.assert_not_called()
    row["pending_reschedule_at"] = None
    with pytest.raises(ValueError):
        await visits.client_change(pool, 88, command)


@pytest.mark.parametrize("accept", [True, False])
async def test_late_address_requires_master_and_matching_address(visit, accept):
    pool, conn, row = visit
    with pytest.raises(ValueError):
        await visits.request_address(pool, 3, 88, "abc")
    with pytest.raises(ValueError):
        await visits.request_address(pool, 3, 88, row["address"])
    address = "Бишкек, улица 2"
    assert "Передал мастеру" in await visits.client_change(pool, 88, "Адрес 3 " + address)
    assert "СРОЧНО" in postgres.insert_outbound_event.await_args.args[2]
    row["pending_address"] = address
    assert "уже" in await visits.request_address(pool, 3, 88, address)
    with pytest.raises(ValueError):
        await visits.decide_address(pool, 3, "старое предложение", True)
    with pytest.raises(ValueError, match="новый адрес"):
        await visits.decide(pool, 3, "completed")
    assert await visits.obsolete_notice(pool, "reminder:3")
    await api.address_decision(3, api.AddressDecision(accept=accept, address=address), pool)
    assert ("принял" if accept else "отклонил") in postgres.insert_outbound_event.await_args.args[2]
    row.update(pending_address=None, reminder_version=1)
    assert await visits.obsolete_notice(pool, "reminder:3")
    assert not await visits.obsolete_notice(pool, "reminder:3:v1:1234")
    assert not await visits.obsolete_notice(pool, "quote:x")
    assert await visits.obsolete_notice(pool, "new_measurement:3:1234")
    row["status"] = "cancelled"
    assert await visits.obsolete_notice(pool, "reminder:3:v1")


@pytest.mark.integration
async def test_visit_changes_and_followups_db(reset_integration_db, pg_pool_integration, monkeypatch):
    pool = pg_pool_integration
    monkeypatch.setattr(settings, "manager_whatsapp_numbers", "12345678")
    monkeypatch.setattr(settings, "timezone", "Asia/Bishkek")
    await postgres.create_client(pool, 88, "Тест", "")
    await postgres.upsert_conversation_state(pool, 88, "collecting", "dims", {})
    await change_policy(PolicyChange(usd_kgs=87.45, followup_hours=24), pool)
    assert (await business.get_policy(pool))["usd_kgs"] == 87.45
    await pool.execute("""INSERT INTO chat_messages(chat_id, role, text, created_at)
                       VALUES (88,'assistant','Размеры?',now()-interval '25 hours')""")
    task, = await business.due_followups(pool)
    await api.dismiss(task["last_id"], pool)
    assert not await business.due_followups(pool)
    await pool.execute("INSERT INTO orders(request_id,chat_id,status) VALUES ('abc',88,'confirmed')")
    row = await pool.fetchrow("""
        INSERT INTO measurements(client_chat_id,scheduled_time,address,status,order_request_id)
        VALUES(88, date_trunc('minute',now()) + interval '58 minutes','А', 'confirmed','abc') RETURNING *
    """)
    mid = row["id"]
    assert await calendar.get_due_reminders(pool)
    with pytest.raises(ValueError):
        await visits.request_address(pool, mid, 89, "Новый адрес")
    await visits.request_address(pool, mid, 88, "Новый адрес")
    assert not await calendar.get_due_reminders(pool)
    changed = await visits.decide_address(pool, mid, "Новый адрес", True)
    assert changed["address"] == "Новый адрес" and not changed["pending_address"]
    assert (await calendar.get_due_reminders(pool))[0]["reminder_version"] == 1
    assert await visits.client_change(pool, 88, visits.cancellation(row))
    assert not await calendar.get_due_reminders(pool)
    assert (await postgres.get_order(pool, "abc"))["status"] == "confirmed"
    assert await pool.fetchval("SELECT count(*) FROM visit_history") == 3
    assert await pool.fetchval("SELECT count(*) FROM outbound_events WHERE reply_text LIKE '%СРОЧНО%'") == 3
    assert (await postgres.get_dashboard_stats(pool))["orders_today"] == 1


async def test_only_current_cancellation_is_delivered(visit):
    pool, _, row = visit
    row["status"] = "cancelled"
    assert await visits.obsolete_notice(pool, "visit:3:old:88")
    assert not await visits.obsolete_notice(pool, f"visit:3:{row['updated_at'].isoformat()}:88")
    assert not await visits.client_change(pool, 88, "Не смогу, перенесите визит на завтра")


async def test_staff_preview_and_private_visit_actions(visit, monkeypatch):
    from src.api import portal, routes_orders
    monkeypatch.setattr(settings, "waha_url", "http://waha")
    monkeypatch.setattr(settings, "waha_phone", "70000000001")
    monkeypatch.setattr(settings, "jwt_secret", "a" * 40)
    row = visit[2]
    row["pending_reschedule_at"] = row["scheduled_time"] + timedelta(days=1)
    pool = AsyncMock()
    pool.fetch.return_value = []
    pool.fetchrow.return_value = row
    order = dict(request_id="abc", chat_id=88, details_json={"width_a":2,"height":2.4,"shape":"Прямая"},
                 render_paths={"0deg":"internal"}, price={"total_price":100,"total_kgs":8745,"usd_kgs":87.45})
    monkeypatch.setattr(postgres, "list_orders", AsyncMock(return_value=[order]))
    monkeypatch.setattr(postgres, "get_order", AsyncMock(return_value=order))
    items = await routes_orders.list_orders(pool=pool)
    token = items["items"][0]["preview"].split("/o/")[1]
    html = (await portal.page(token, pool)).body.decode()
    assert "wa.me/70000000001" in html and "Отменить замер" in html and "Принять перенос" in html
    assert "8 745.00 KGS" in html and "Высота 2.4 м" in html
    assert row["address"] not in html and "internal" not in html
