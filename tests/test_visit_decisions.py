from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import asyncpg
import pytest

from src.config import settings
from src.db import postgres
from src.engine import visit_decisions as decisions
from src.engine.measurement_service import schedule_measurement

pytestmark = pytest.mark.integration


async def test_calendar_and_outbox(pg_pool_integration, reset_integration_db, monkeypatch):
    pool = pg_pool_integration
    monkeypatch.setattr(settings, "manager_whatsapp_numbers", "70000000002")
    client = 70000000003
    tomorrow = datetime.now(ZoneInfo(settings.timezone)) + timedelta(days=1)
    if tomorrow.weekday() == 6:
        tomorrow += timedelta(days=1)
    day = tomorrow.strftime("%Y-%m-%d")
    await postgres.create_client(pool, client, "pilot", "")
    visit = await schedule_measurement(pool, client, day, "10:00", "Pilot", str(client),
                                       "Test", timezone=settings.timezone)
    mid = visit["id"]
    await decisions.decide(pool, mid, "confirmed")
    with pytest.raises(ValueError):
        await decisions.decide(pool, mid, "confirmed")
    pending = await decisions.decide(pool, mid, "proposal", date=day, time="11:00")
    reply = decisions.acceptance(pending)
    with pytest.raises(ValueError):
        await decisions.accept_proposal(pool, client + 1, reply)
    assert await decisions.accept_proposal(pool, client, reply)
    with pytest.raises(ValueError):
        await decisions.accept_proposal(pool, client, reply)
    assert await pool.fetchval("SELECT count(*) FROM outbound_events WHERE idempotency_key LIKE 'visit:%'") == 4
    with pytest.raises(asyncpg.ExclusionViolationError):
        await pool.execute("""INSERT INTO measurements(client_chat_id, scheduled_time)
           SELECT client_chat_id, scheduled_time + interval '15 minutes' FROM measurements WHERE id=$1""", mid)
