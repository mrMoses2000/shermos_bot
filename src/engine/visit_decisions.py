"""Atomic calendar decisions and their WhatsApp notifications."""
import re
from datetime import datetime, UTC
from zoneinfo import ZoneInfo

import asyncpg

from src.config import settings
from src.db import postgres
from src.engine import measurement_service as visits, visit_alerts
from src.utils.datetime_format import fmt_local


async def notify(conn, visit, text, *, staff=False):
    recipients = settings.manager_whatsapp_numbers_list if staff else [visit["client_chat_id"]]
    if staff and text.startswith("СРОЧНО.") and settings.mini_app_url and "/#measurements" not in text:
        text += f" Откройте замеры {settings.mini_app_url}/#measurements"
    kind = "address-request" if staff and visit.get("pending_address") and visit["status"] in visits.ACTIVE_STATUSES else "visit"
    for phone in recipients:
        await postgres.insert_outbound_event(
            conn, int(phone), f"Замер №{visit['id']}. {text}", channel="whatsapp",
            bot_type="manager" if staff else "client", external_chat_id=str(phone),
            idempotency_key=f"{kind}:{visit['id']}:{visit['updated_at'].isoformat()}:{phone}",
        )


def acceptance(visit):
    return f"Согласен {visit['id']} {fmt_local(visit['pending_reschedule_at'], '%d.%m.%Y %H:%M')}"


async def decide(pool, mid, status, *, reason="", date=None, time=None):
    async with pool.acquire() as conn, conn.transaction():
        current = await conn.fetchrow("SELECT * FROM measurements WHERE id=$1 FOR UPDATE", mid)
        if not current or current["status"] not in visits.ACTIVE_STATUSES:
            raise ValueError("Замер уже закрыт или не найден.")
        if current.get("pending_address") and status not in ("cancelled", "rejected"):
            raise ValueError("Сначала примите или отклоните новый адрес.")
        if status == "proposal":
            await visit_alerts.resolve(conn, mid, "proposal_declined")
            visit = await visits.propose_reschedule(
                conn, mid, new_date=date, new_time=time, timezone=settings.timezone, reason=reason
            )
            if visit["pending_reschedule_at"] == visit["scheduled_time"]:
                raise ValueError("Выберите другое время.")
            text = (f"Мастер предлагает {fmt_local(visit['pending_reschedule_at'])}. {reason}\n"
                    f"Для переноса ответьте «{acceptance(visit)}». "
                    f"Для отказа от переноса ответьте «{rejection(visit)}». "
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
            if status == "confirmed":
                text += " " + change_help(visit)
            else:
                await _close(conn, visit)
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
            if visit.get("pending_address"):
                raise ValueError("Дождитесь ответа мастера по адресу перед переносом.")
            local = visit["pending_reschedule_at"].astimezone(ZoneInfo(settings.timezone))
            updated = await visits.update_measurement(
                conn, mid, date=local.strftime("%Y-%m-%d"), time=local.strftime("%H:%M"),
                timezone=settings.timezone,
            )
            if updated["status"] == "scheduled":
                updated = await visits.update_measurement_status(conn, mid, "confirmed")
            await conn.execute("UPDATE measurements SET reminder_sent_at=NULL, reminder_version=reminder_version+1 WHERE id=$1", mid)
            await postgres.insert_chat_message(
                conn, chat_id, "assistant", f"Замер №{mid} перенесён на {fmt_local(local)}."
            )
            notice = f"Новое время подтверждено — {fmt_local(local)}."
            await notify(conn, updated, notice + " " + change_help(updated))
            await notify(conn, updated, notice, staff=True)
        return True
    except asyncpg.ExclusionViolationError as exc:
        raise ValueError("Это время уже занято. Выберите другое.") from exc


def cancellation(visit):
    return f"Отмена {visit['id']} {fmt_local(visit['scheduled_time'], '%d.%m.%Y %H:%M')}"


def change_help(visit):
    return (f"Для отмены отправьте «{cancellation(visit)}». "
            f"Для смены адреса напишите «Адрес {visit['id']}» и новый адрес в одном сообщении.")


def urgency(visit):
    seconds = (visit["scheduled_time"] - datetime.now(UTC)).total_seconds()
    return "СРОЧНО. " if seconds <= 7200 else ""


async def _audit(conn, visit, action, address=None):
    if action.startswith("address_"):
        await visit_alerts.resolve(conn, visit["id"], "address_requested")
    elif action == "proposal_declined":
        await visit_alerts.resolve(conn, visit["id"], action)
    slot = visit["scheduled_time"] if action in visit_alerts.LABELS and urgency(visit) else None
    await conn.execute("""
        INSERT INTO visit_history(measurement_id, action, previous_address, proposed_address, alert_slot)
        VALUES ($1,$2,$3,$4,$5)
    """, visit["id"], action, visit["address"], address, slot)


async def _close(conn, visit):
    # After a cancelled visit the quote stays in the dialogue, so «Хочу замер» works again.
    forget = ["_measurement_id", "_visit_consent"]
    if visit["status"] == "completed":
        forget.append("_rendered_order_id")
    await visit_alerts.resolve(conn, visit["id"])
    await conn.execute("""
        UPDATE measurements SET pending_address=NULL, pending_reschedule_at=NULL,
            pending_reschedule_reason=NULL WHERE id=$1
    """, visit["id"])
    await conn.execute("""
        UPDATE conversation_state SET mode='idle', step=NULL,
            collected_params=collected_params - $3::text[]
        WHERE chat_id=$1 AND collected_params->>'_measurement_id'=$2
    """, visit["client_chat_id"], str(visit["id"]), forget)


async def _owned(conn, mid, chat_id):
    visit = await conn.fetchrow("""
        SELECT * FROM measurements WHERE id=$1 AND client_chat_id=$2
        AND status IN ('scheduled','confirmed') AND scheduled_time>now() FOR UPDATE
    """, mid, chat_id)
    if not visit:
        raise ValueError("Нет такой предстоящей записи. Проверьте номер замера.")
    return visit


async def request_address(pool, mid, chat_id, address):
    address = " ".join(address.split())
    if not 5 <= len(address) <= 300 or any(ch in address for ch in "<>"):
        raise ValueError(f"Напишите «Адрес {mid}» и укажите улицу и номер дома.")
    async with pool.acquire() as conn, conn.transaction():
        visit = await _owned(conn, mid, chat_id)
        if visit["address"] == address:
            raise ValueError("Это текущий адрес. Уточните новый адрес.")
        if visit["pending_address"] == address:
            return "Запрос уже у мастера. Дождитесь ответа."
        await _audit(conn, visit, "address_requested", address)
        updated = await conn.fetchrow("""
            UPDATE measurements SET pending_address=$2, updated_at=now()
            WHERE id=$1 RETURNING *
        """, mid, address)
        await notify(conn, updated, (
            f"{urgency(visit)}Клиент просит изменить адрес выезда {fmt_local(visit['scheduled_time'])}. "
            f"Было «{visit['address']}». Новый адрес «{address}». Не выезжайте до согласования. "
            f"Проверьте маршрут и ответьте в кабинете {settings.mini_app_url}/#measurements"
        ), staff=True)
    return (f"Замер №{mid}. Передал новый адрес мастеру. Дождитесь подтверждения. "
            "Если выезд уже скоро, позвоните нам.")


async def decide_address(pool, mid, address, accept):
    async with pool.acquire() as conn, conn.transaction():
        visit = await conn.fetchrow("SELECT * FROM measurements WHERE id=$1 FOR UPDATE", mid)
        if (not visit or visit["status"] not in visits.ACTIVE_STATUSES or not address
                or visit["pending_address"] != address or visit["scheduled_time"] <= datetime.now(UTC)):
            raise ValueError("Запрос изменился или время вышло. Обновите список.")
        await _audit(conn, visit, "address_accepted" if accept else "address_declined", address)
        updated = await conn.fetchrow("""
            UPDATE measurements SET pending_address=NULL, updated_at=now(),
                address=CASE WHEN $2 THEN pending_address ELSE address END,
                reminder_version=reminder_version+1, reminder_sent_at=NULL
            WHERE id=$1 RETURNING *
        """, mid, accept)
        text = (f"Мастер принял новый адрес «{address}»." if accept else
                "Мастер отклонил новый адрес. Сохранён прежний адрес. Свяжитесь с мастером до выезда.")
        if updated["status"] == "scheduled":
            text += " Время ещё не подтверждено."
        await notify(conn, updated, text)
        await notify(conn, updated, urgency(visit) + text, staff=True)
        return dict(updated)


async def client_change(pool, chat_id, text):
    """Only an exact command for the sender's current time can cancel a visit."""
    text = " ".join(text.split())
    address = re.fullmatch(r"адрес №?(\d{1,18})[,:]? (.+)", text, re.I)
    if address:
        return await request_address(pool, int(address[1]), chat_id, address[2])
    command = re.fullmatch(r"(отмена|отклоняю) (\d{1,18}) \d\d\.\d\d\.\d{4} \d\d:\d\d", text.casefold())
    if not command:
        if re.search(r"\b(?:перенес|перенос|сдвин|перезапиш)", text.casefold()):
            return None
        if not re.search(r"\b(?:отмен\w*|не смогу|откаж\w*|отказываюсь)\b", text.casefold()) and text.split(" ", 1)[0] != "/cancel":
            return None
        return await cancellation_help(pool, chat_id)
    mid = int(command[2])
    async with pool.acquire() as conn, conn.transaction():
        visit = await _owned(conn, mid, chat_id)
        if command[1] == "отклоняю":
            if not visit["pending_reschedule_at"] or rejection(visit).casefold() != text.casefold():
                raise ValueError("Предложение уже недействительно.")
            updated = await conn.fetchrow("""
                UPDATE measurements SET pending_reschedule_at=NULL, pending_reschedule_reason=NULL,
                updated_at=now() WHERE id=$1 RETURNING *
            """, mid)
            await _audit(conn, visit, "proposal_declined")
            msg = f"Перенос отклонён. Сохранили запись на {fmt_local(visit['scheduled_time'])}."
            await notify(conn, updated, urgency(visit) + msg, staff=True)
        else:
            if cancellation(visit).casefold() != text.casefold():
                raise ValueError("Время изменилось. Запись сохранена. " + change_help(visit))
            updated = await visits.update_measurement_status(conn, mid, "cancelled", reason="Отменён клиентом")
            await _close(conn, updated)
            await _audit(conn, visit, "client_cancelled")
            msg = f"Запись на {fmt_local(visit['scheduled_time'])} отменена."
            await notify(conn, updated, urgency(visit) + msg + " Не выезжайте.", staff=True)
        await notify(conn, updated, msg)
        await postgres.insert_chat_message(conn, chat_id, "assistant", f"Замер №{mid}. {msg}")
    return True


def rejection(visit):
    return acceptance(visit).replace("Согласен", "Отклоняю")


async def cancellation_help(pool, chat_id):
    upcoming = await pool.fetch("""
        SELECT id, scheduled_time FROM measurements WHERE client_chat_id=$1
          AND status IN ('scheduled','confirmed') AND scheduled_time>now()
        ORDER BY scheduled_time LIMIT 5
    """, chat_id)
    if upcoming:
        return "Запись пока сохранена. Время указано по Бишкеку.\n" + "\n".join(
            change_help(row) for row in upcoming
        )


async def obsolete_notice(pool, key):
    """Recheck current address/time immediately before delivering delayed events."""
    parts = (key or "").split(":")
    if len(parts) == 3 and parts[0] == "escalation" and parts[1].isdigit():
        return not await visit_alerts.still_open(pool, int(parts[1]))
    if len(parts) < 2 or not parts[1].isdigit() or parts[0] not in {
        "reminder", "new_measurement", "request-change", "visit", "address-request"
    }:
        return False
    row = await pool.fetchrow("""
        SELECT status, scheduled_time, pending_address, reminder_version, updated_at
        FROM measurements WHERE id=$1
    """, int(parts[1]))
    if parts[0] == "visit":
        # A cancellation supersedes earlier pending instructions to drive to this address.
        if not row:
            return True
        return (row["status"] in ("cancelled", "rejected", "completed")
                and ":".join(parts[2:-1]) != row["updated_at"].isoformat())
    if not row or row["status"] not in visits.ACTIVE_STATUSES or row["scheduled_time"] <= datetime.now(UTC):
        return True
    if parts[0] == "address-request":
        return not row["pending_address"] or ":".join(parts[2:-1]) != row["updated_at"].isoformat()
    if parts[0] == "new_measurement":
        return row["status"] != "scheduled" or bool(row["pending_address"])
    if parts[0] == "reminder":
        version = parts[2][1:] if len(parts) > 2 and parts[2].startswith("v") else "0"
        return (row["status"] != "confirmed" or bool(row["pending_address"])
                or version != str(row["reminder_version"]))
    return False
