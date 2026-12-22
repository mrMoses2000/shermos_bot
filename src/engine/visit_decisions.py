"""Atomic calendar decisions and their WhatsApp notifications."""
import re
from datetime import datetime, UTC
from zoneinfo import ZoneInfo

import asyncpg

from src.config import settings
from src.db import postgres
from src.engine import measurement_service as visits
from src.utils.datetime_format import fmt_local


async def notify(conn, visit, text, *, staff=False):
    recipients = settings.manager_whatsapp_numbers_list if staff else [visit["client_chat_id"]]
    for phone in recipients:
        await postgres.insert_outbound_event(
            conn, int(phone), f"Замер №{visit['id']}. {text}", channel="whatsapp",
            bot_type="manager" if staff else "client", external_chat_id=str(phone),
            idempotency_key=f"visit:{visit['id']}:{visit['updated_at'].isoformat()}:{phone}",
        )


def acceptance(visit):
    return f"Согласен {visit['id']} {fmt_local(visit['pending_reschedule_at'], '%d.%m.%Y %H:%M')}"


async def decide(pool, mid, status, *, reason="", date=None, time=None):
    async with pool.acquire() as conn, conn.transaction():
        current = await conn.fetchrow("SELECT * FROM measurements WHERE id=$1 FOR UPDATE", mid)
        if not current or current["status"] not in visits.ACTIVE_STATUSES:
            raise ValueError("Замер уже закрыт или не найден.")
        if status == "proposal":
            visit = await visits.propose_reschedule(
                conn, mid, new_date=date, new_time=time, timezone=settings.timezone, reason=reason
            )
            if visit["pending_reschedule_at"] == visit["scheduled_time"]:
                raise ValueError("Выберите другое время.")
            text = (f"Мастер предлагает {fmt_local(visit['pending_reschedule_at'])}. {reason}\n"
                    f"Для переноса ответьте «{acceptance(visit)}». "
                    "До согласования сохраняем прежнее время.")
        else:
            if status == "confirmed" and (
                current["pending_reschedule_at"] or current["scheduled_time"] <= datetime.now(UTC)
            ):
                raise ValueError("Нельзя подтвердить прошедший замер или незавершённый перенос.")
            if status not in {"confirmed", "cancelled", "rejected", "completed"}:
                raise ValueError("Недоступное действие.")
            visit = await visits.update_measurement_status(conn, mid, status, reason=reason)
            text = {"confirmed": f"Мастер подтвердил выезд на {fmt_local(visit['scheduled_time'])}.",
                    "cancelled": "Запись отменена.", "rejected": "Время отклонено. Подберём другое?",
                    "completed": "Замер выполнен. Спасибо!"}[status]
            text = f"{text} {reason}".strip()
        await notify(conn, visit, text)
        return visit


async def accept_proposal(pool, chat_id, text):
    match = re.fullmatch(r"согласен (\d{1,18}) \d\d\.\d\d\.\d{4} \d\d:\d\d", text.strip().lower())
    if not match:
        return False
    mid = int(match[1])
    try:
        async with pool.acquire() as conn, conn.transaction():
            visit = await conn.fetchrow("""
                SELECT * FROM measurements WHERE id=$1 AND client_chat_id=$2
                  AND status IN ('scheduled','confirmed') AND pending_reschedule_at IS NOT NULL
                FOR UPDATE
            """, mid, chat_id)
            if not visit or acceptance(visit).lower() != text.strip().lower():
                raise ValueError("Предложение уже недействительно. Уточните время у мастера.")
            local = visit["pending_reschedule_at"].astimezone(ZoneInfo(settings.timezone))
            updated = await visits.update_measurement(
                conn, mid, date=local.strftime("%Y-%m-%d"), time=local.strftime("%H:%M"),
                timezone=settings.timezone,
            )
            if updated["status"] == "scheduled":
                updated = await visits.update_measurement_status(conn, mid, "confirmed")
            await conn.execute("UPDATE measurements SET reminder_sent_at=NULL WHERE id=$1", mid)
            await postgres.insert_chat_message(
                conn, chat_id, "assistant", f"Замер №{mid} перенесён на {fmt_local(local)}."
            )
            notice = f"Новое время подтверждено — {fmt_local(local)}."
            await notify(conn, updated, notice)
            await notify(conn, updated, notice, staff=True)
        return True
    except asyncpg.ExclusionViolationError as exc:
        raise ValueError("Это время уже занято. Выберите другое.") from exc
