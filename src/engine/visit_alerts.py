"""One acknowledgement per incident in the shared crew calendar."""
from src.config import settings
from src.db import postgres
from src.utils.datetime_format import fmt_local

LABELS = {
    "client_cancelled": "Клиент отменил выезд. Не выезжайте.",
    "address_requested": "Клиент меняет адрес. Проверьте маршрут до выезда.",
    "proposal_declined": "Клиент отклонил перенос. Проверьте прежнее время.",
}

OPEN = "alert_slot IS NOT NULL AND acknowledged_at IS NULL AND resolved_at IS NULL"


async def resolve(conn, mid, action=None):
    await conn.execute(f"""
        UPDATE visit_history SET resolved_at=now()
        WHERE measurement_id=$1 AND ($2::text IS NULL OR action=$2) AND {OPEN}
    """, mid, action)


async def outstanding(pool):
    rows = await pool.fetch(f"""
        SELECT id, measurement_id, action AS kind, alert_slot AS scheduled_time,
               created_at, escalated_at
        FROM visit_history WHERE {OPEN} ORDER BY created_at DESC LIMIT 100
    """)
    return [dict(row) for row in rows]


async def acknowledge(pool, alert_id, actor):
    row = await pool.fetchrow(f"""
        UPDATE visit_history SET acknowledged_at=now(), acknowledged_by=$2
        WHERE id=$1 AND {OPEN} RETURNING id, acknowledged_at
    """, alert_id, actor)
    if not row:
        raise ValueError("Уведомление уже закрыто. Обновите список.")
    return dict(row)


async def escalate(pool):
    owners = set(settings.owner_numbers.split(",")) & set(settings.manager_whatsapp_numbers_list)
    if not owners:
        return 0
    async with pool.acquire() as conn, conn.transaction():
        alerts = await conn.fetch(f"""
            SELECT id, measurement_id, action, alert_slot FROM visit_history
            WHERE {OPEN} AND escalated_at IS NULL AND created_at <= now() - interval '5 minutes'
            ORDER BY created_at LIMIT 20 FOR UPDATE SKIP LOCKED
        """)
        for alert in alerts:
            text = (f"Замер №{alert['measurement_id']} · {fmt_local(alert['alert_slot'])} по Бишкеку. "
                    f"{LABELS[alert['action']]} Никто не подтвердил получение за 5 минут. "
                    f"Свяжитесь с мастером. {settings.mini_app_url}/#measurements")
            for phone in sorted(owners):
                await postgres.insert_outbound_event(
                    conn, int(phone), text, channel="whatsapp", bot_type="manager",
                    external_chat_id=phone, idempotency_key=f"escalation:{alert['id']}:{phone}",
                )
            await conn.execute("UPDATE visit_history SET escalated_at=now() WHERE id=$1", alert["id"])
        return len(alerts)


async def still_open(pool, alert_id):
    return await pool.fetchval(f"SELECT EXISTS(SELECT FROM visit_history WHERE id=$1 AND {OPEN})", alert_id)
