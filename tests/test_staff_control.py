"""Only simulated users and queued notifications. No external sends."""
import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from src.api.app import create_app
from src.api.auth import create_access_token
from src.bot import waha
from src.config import settings
from src.db import postgres
from src.engine import visit_alerts, visit_decisions as visits
from src.models import Job
from src.queue import worker
from tests.helpers import FakeRedis

OWNER = "70000000001"
MASTER = "70000000002"


@pytest.mark.parametrize("role", ["client", "manager"])
async def test_stop_preserves_unfinished_job(monkeypatch, role):
    redis = AsyncMock()
    redis.move_due_jobs.return_value = 0
    job = Job(update_id=1, user_id=3, chat_id=3, text="Отмена")
    redis.dequeue_job_safe.return_value = job
    monkeypatch.setattr(worker, f"process_{role}_job", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await getattr(worker, f"_{role}_loop")(None, redis, None)
    redis.ack_job.assert_not_awaited()


async def test_late_change_waits_for_lock():
    redis = FakeRedis(locked=True)
    job = Job(update_id=1, user_id=3, chat_id=3, text="Отмена", attempt=24)
    await worker.process_client_job(job, None, redis)
    assert redis.scheduled[0][1].update_id == 1
    assert redis.scheduled[0][2] == 15


async def test_device_and_unresolved_lid(monkeypatch):
    assert waha.phone_of(f"{MASTER}:2@s.whatsapp.net") == MASTER
    assert not waha.phone_of(f"{MASTER}:2@g.us")
    monkeypatch.setattr(settings, "waha_phone", OWNER)
    monkeypatch.setattr(waha, "get", AsyncMock(return_value=[]))
    with pytest.raises(ValueError, match="Unresolved"):
        await waha.normalize({"event": "message", "session": "default", "me": {"id": OWNER + "@c.us"},
                              "payload": {"from": "111@lid", "fromMe": False, "id": "1"}})


@pytest.fixture
async def cabinet(reset_integration_db, pg_pool_integration, monkeypatch):
    pool = pg_pool_integration
    for key, value in {"waha_url": "http://invalid.test", "owner_numbers": OWNER,
                       "manager_whatsapp_numbers": f"{OWNER},{MASTER}", "timezone": "Asia/Bishkek",
                       "jwt_secret": "t" * 40}.items():
        monkeypatch.setattr(settings, key, value)
    for phone in (OWNER, MASTER):
        await postgres.upsert_manager(pool, phone)
    app = create_app()
    app.state.pg_pool = pool
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client, pool


def auth(phone):
    return {"Authorization": "Bearer " + create_access_token({"sub": phone})}


@pytest.mark.integration
async def test_last_minute_change_and_cancellation(cabinet):
    client, pool = cabinet
    await postgres.create_client(pool, 88, "Тест", "")
    row = await pool.fetchrow("""
        INSERT INTO measurements(client_chat_id,scheduled_time,address,status)
        VALUES(88, date_trunc('minute',now()) + interval '58 minutes','А','confirmed') RETURNING *
    """)
    mid = row["id"]
    await visits.request_address(pool, mid, 88, "Новый адрес")
    path = "/api/measurements/alerts"
    alert, = (await client.get(path, headers=auth(MASTER))).json()["items"]
    assert alert["measurement_id"] == mid and alert["kind"] == "address_requested"
    assert await visit_alerts.escalate(pool) == 0
    ack = f"{path}/{alert['id']}/ack"
    assert (await client.post(ack, headers=auth(MASTER))).status_code == 200
    assert (await client.post(ack, headers=auth(OWNER))).status_code == 409
    assert await pool.fetchval("SELECT pending_address FROM measurements WHERE id=$1", mid) == "Новый адрес"
    assert not await visit_alerts.outstanding(pool)
    await visits.request_address(pool, mid, 88, "Другой адрес")
    await pool.execute("UPDATE visit_history SET created_at=now()-interval '6 minutes'")
    assert sum(await asyncio.gather(visit_alerts.escalate(pool), visit_alerts.escalate(pool))) == 1
    event, = await pool.fetch("SELECT * FROM outbound_events WHERE idempotency_key LIKE 'escalation:%'")
    assert event["external_chat_id"] == OWNER
    assert not await visits.obsolete_notice(pool, event["idempotency_key"])
    await visits.client_change(pool, 88, visits.cancellation(row))
    assert await visits.obsolete_notice(pool, event["idempotency_key"])
    latest, = await visit_alerts.outstanding(pool)
    assert latest["kind"] == "client_cancelled"
    assert await visit_alerts.escalate(pool) == 0


@pytest.mark.integration
async def test_owner_price_restore_once(cabinet):
    client, pool = cabinet
    history = "/api/pricing/history"
    assert (await client.get(history, headers=auth(MASTER))).status_code == 403
    client.headers.update(auth(OWNER))
    created = await client.post("/api/pricing/prices", json={"name": "Монтаж", "unit": "piece", "amount": 10})
    assert created.status_code == 200, created.text
    price = created.json()
    path = "/api/pricing/prices/" + price["id"]
    try:
        patch = {"amount": 12.70, "expected_version": price["updated_at"]}
        assert (await client.patch(path, json=patch)).status_code == 200
        assert (await client.patch(path, json=patch)).status_code == 409
        assert (await client.patch(path, json={"amount": 12.70})).status_code == 200
        item, first = (await client.get(history)).json()["items"][:2]
        assert item["actor"] == "••• 0001" and item["can_restore"]
        assert item["old_amount"] == 10 and item["new_amount"] == 12.70
        assert not first["can_restore"]
        restore = f"{history}/{item['id']}/restore"
        responses = await asyncio.gather(client.post(restore), client.post(restore))
        assert sorted(r.status_code for r in responses) == [200, 409]
        latest, older = (await client.get(history)).json()["items"][:2]
        assert latest["new_amount"] == 10 and latest["old_amount"] == 12.70
        assert not older["can_restore"]
    finally:
        await pool.execute("DELETE FROM price_history WHERE price_id=$1", price["id"])
        await pool.execute("DELETE FROM prices WHERE id=$1", price["id"])


@pytest.mark.integration
async def test_one_sender_at_a_time(reset_integration_db, pg_pool_integration):
    pool = pg_pool_integration
    eid = await postgres.insert_outbound_event(pool, 88, "Тест", channel="whatsapp", sending=True)
    await pool.execute("UPDATE outbound_events SET created_at=now()-interval '25 seconds'")
    assert not await postgres.get_pending_outbound(pool)
    await pool.execute("UPDATE outbound_events SET reserved_until=now()-interval '1 second'")
    assert len(await postgres.get_pending_outbound(pool)) == 1
    claims = await asyncio.gather(*(postgres.claim_outbound(pool, eid) for _ in range(2)))
    assert set(claims) == {1, None}
    await postgres.mark_outbound_dead(pool, eid, "old attempt")
    assert await pool.fetchval("SELECT status FROM outbound_events WHERE id=$1", eid) == "pending"
    await postgres.mark_outbound_failed(pool, eid, "timeout", generation=1)
    assert not await postgres.claim_outbound(pool, eid)
    await postgres.mark_outbound_sent(pool, eid, external_message_id="ok", generation=1)
    await postgres.mark_outbound_failed(pool, eid, "late failure", generation=1)
    await postgres.mark_outbound_dead(pool, eid, "late failure", generation=1)
    assert await pool.fetchval("SELECT status FROM outbound_events WHERE id=$1", eid) == "sent"
