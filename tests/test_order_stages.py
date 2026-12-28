from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.api.auth import require_auth
from src.api.deps import get_pool
from src.config import settings
from src.db import postgres
from src.engine import measurement_service, visit_decisions
from src.engine.order_stages import label, progress


@pytest.mark.parametrize("status, visit, position, name", [
    ("new", None, 0, "расчёт"),
    ("scheduled", "scheduled", 0.5, "назначен замер"),
    ("scheduled", "confirmed", 0.5, "назначен замер"),
    ("scheduled", "completed", 1, "замер выполнен"),
    ("new", "cancelled", 0, "расчёт"),
    ("confirmed", "completed", 2, "согласован"),
    ("in_progress", None, 3, "в работе"),
    ("completed", "completed", 4, "готов"),
    ("cancelled", "confirmed", None, "отменён"),
])
def test_stage_uses_the_order_first_and_then_the_visit(status, visit, position, name):
    assert progress(status, visit) == position
    assert label(status, visit) == name


@pytest.fixture
def client(monkeypatch):
    app = create_app()
    app.dependency_overrides[require_auth] = lambda: {"role": "master"}
    app.dependency_overrides[get_pool] = lambda: AsyncMock()
    return TestClient(app)


def test_status_change_accepts_only_known_stages(client, monkeypatch):
    update = AsyncMock(return_value={"request_id": "abc", "status": "in_progress"})
    monkeypatch.setattr(postgres, "update_order_status", update)
    assert client.patch("/api/orders/abc/status", json={"status": "in_progress"}).status_code == 200
    assert client.patch("/api/orders/abc/status", json={"status": "paid"}).status_code == 422
    assert update.await_count == 1
    update.side_effect = ValueError("Order not found: abc")
    missing = client.patch("/api/orders/abc/status", json={"status": "completed"})
    assert missing.status_code == 404 and missing.json()["detail"] == "Заказ не найден."


def test_visit_links_to_the_client_page_only_with_an_order(client, monkeypatch):
    monkeypatch.setattr(settings, "waha_url", "http://waha")
    monkeypatch.setattr(settings, "jwt_secret", "a" * 40)
    monkeypatch.setattr(postgres, "list_measurements", AsyncMock(return_value=[
        {"id": 1, "order_request_id": "abc"}, {"id": 2, "order_request_id": None}]))
    with_order, without = client.get("/api/measurements").json()["items"]
    assert "/o/" in with_order["preview"] and "preview" not in without


@pytest.mark.integration
async def test_visit_moves_only_its_own_stage_db(reset_integration_db, pg_pool_integration, monkeypatch):
    pool = pg_pool_integration
    monkeypatch.setattr(settings, "manager_whatsapp_numbers", "12345678")
    monkeypatch.setattr(settings, "timezone", "Asia/Bishkek")
    await pool.execute("DELETE FROM orders WHERE request_id='stage'")
    await postgres.create_client(pool, 77, "Тест", "")
    await pool.execute("INSERT INTO orders(request_id,chat_id,status,manager_note) VALUES ('stage',77,'new','Код домофона 12')")
    day = datetime.now(UTC).date() + timedelta(days=2)
    slot = (day + timedelta(days=day.weekday() == 6)).isoformat()  # No visits on Sundays.

    async def order():
        return next(row for row in await postgres.list_orders(pool) if row["request_id"] == "stage")

    async def book(time):
        visit = await measurement_service.schedule_measurement(
            pool, 77, slot, time, "Тест", "+996700000101", "ул. Токтогула 1", "Asia/Bishkek", order_request_id="stage")
        await postgres.upsert_conversation_state(
            pool, 77, "scheduling", "measurement",
            {"_measurement_id": visit["id"], "_rendered_order_id": "stage", "_visit_consent": "stage"})
        return visit["id"]

    first = await book("10:15")
    assert (await order())["status"] == "scheduled"
    await visit_decisions.decide(pool, first, "rejected")
    # The master declined the time. The quote stays open and the client can book again.
    assert (await order())["status"] == "new"
    params = (await postgres.get_conversation_state(pool, 77))["collected_params"]
    assert params == {"_rendered_order_id": "stage"}

    second = await book("11:15")
    await visit_decisions.decide(pool, second, "confirmed")
    row = await order()
    assert (row["status"], row["visit_status"], row["client_name"]) == ("scheduled", "confirmed", "Тест")
    await visit_decisions.decide(pool, second, "completed")
    row = await order()
    assert (row["status"], row["visit_status"]) == ("scheduled", "completed")
    # The order can still be changed. Another visit needs a new calculation.
    assert (await postgres.get_conversation_state(pool, 77))["collected_params"] == {"_last_order_id": "stage"}

    await postgres.update_order_status(pool, "stage", "in_progress")
    third = await book("12:15")
    assert (await order())["status"] == "in_progress"
    await visit_decisions.decide(pool, third, "cancelled")
    row = await order()
    assert row["status"] == "in_progress" and row["manager_note"] == "Код домофона 12"
