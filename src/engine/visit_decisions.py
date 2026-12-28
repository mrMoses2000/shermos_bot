"""Atomic calendar decisions and their WhatsApp notifications."""
import hashlib
import re
from datetime import datetime, UTC
from zoneinfo import ZoneInfo

import asyncpg

from src.config import settings
from src.db import postgres
from src.engine import measurement_service as visits, visit_alerts
from src.engine.plain_words import agrees_to_time, says_no, says_yes
from src.llm.translate import translate
from src.utils.datetime_format import fmt_day, fmt_local


class Settled(ValueError):
    """Somebody has already answered. The text is complete and needs no «не получилось» before it."""


_CLOSED = {"cancelled": "уже отменён", "rejected": "уже отклонён", "completed": "уже проведён"}


async def _tell_colleagues(conn, visit, status, by):
    """Several people get every request. When one of them answers the client, the others learn it at once."""
    news = {"confirmed": "Уже подтверждён, клиент знает.",
            "cancelled": "Отменён, клиент знает. Не выезжайте.",
            "rejected": "Отклонён, клиент знает. Не выезжайте."}.get(status)
    if status == "proposal":
        news = f"Клиенту уже предложили {fmt_local(visit['pending_reschedule_at'])}, ждём его ответа."
    others = [phone for phone in settings.manager_whatsapp_numbers_list if phone != by]
    if not news or not others:
        return
    if by:
        name = await conn.fetchval("SELECT name FROM managers WHERE phone_e164=$1", by)
        news += f" Клиенту ответил сотрудник {name or '+' + by}."
    for phone in others:
        await postgres.insert_outbound_event(
            conn, int(phone), f"Замер №{visit['id']}, {fmt_local(visit['scheduled_time'])}, "
            f"{visit.get('address') or 'адрес не указан'}. {news} Вам отвечать не нужно.",
            channel="whatsapp", bot_type="manager", external_chat_id=str(phone),
            idempotency_key=f"decision:{visit['id']}:{visit['updated_at'].isoformat()}:{phone}",
        )


async def notify(conn, visit, text, *, staff=False):
    recipients = settings.manager_whatsapp_numbers_list if staff else [visit["client_chat_id"]]
    if staff and text.startswith("СРОЧНО.") and settings.mini_app_url and "/#measurements" not in text:
        text += f" Откройте замеры {settings.mini_app_url}/#measurements"
    kind = "address-request" if staff and visit.get("pending_address") and visit["status"] in visits.ACTIVE_STATUSES else "visit"
    for phone in recipients:
        await postgres.insert_outbound_event(
            conn, int(phone), f"Замер №{visit['id']}. {text}" if staff else text, channel="whatsapp",
            bot_type="manager" if staff else "client", external_chat_id=str(phone),
            idempotency_key=f"{kind}:{visit['id']}:{visit['updated_at'].isoformat()}:{phone}",
        )


def acceptance(visit):
    return f"Согласен {visit['id']} {fmt_local(visit['pending_reschedule_at'], '%d.%m.%Y %H:%M')}"


def cancel_question(visit):
    return f"Отменить замер {fmt_day(visit['scheduled_time'])}?"


def move_question(visit):
    return f"Переносим на {fmt_day(visit['pending_reschedule_at'])}?"


async def last_said(pool, chat_id, role="client"):
    """The last message that this client, or master, got from us.

    News about a colleague's decision and about limits needs no answer, so a short «да» is about the message before it.
    """
    return (await pool.fetchval("""
        SELECT reply_text FROM outbound_events
        WHERE chat_id=$1 AND bot_type=$2 AND coalesce(idempotency_key, '') NOT LIKE 'decision:%'
          AND coalesce(idempotency_key, '') NOT LIKE 'project:%' AND coalesce(idempotency_key, '') NOT LIKE 'quota%'
          AND coalesce(idempotency_key, '') NOT LIKE 'chats:%'
        ORDER BY id DESC LIMIT 1
    """, chat_id, role) or "").strip()


async def open_question(pool, chat_id, quote=""):
    """Our question about a booked visit that the client has just read, with the exact command for each answer.

    The question names the date and time. An answer to an outdated question therefore changes nothing.
    A client can answer an older message, then its text comes as the quote.
    """
    said = quote or await last_said(pool, chat_id)
    if not said.endswith("?"):
        return None
    for visit in await _upcoming(pool, chat_id):
        if said.endswith(cancel_question(visit)):
            return {"text": cancel_question(visit), "yes": cancellation(visit), "no": "нет", "time": None}
        if visit["pending_reschedule_at"] and said.endswith(move_question(visit)):
            return {"text": move_question(visit), "yes": acceptance(visit), "no": rejection(visit),
                    "time": visit["pending_reschedule_at"].astimezone(ZoneInfo(settings.timezone))}
    return None


def as_command(question, text):
    """Turn a plain «да» or «нет» into the exact command for the question from ``open_question``."""
    if not question:
        return text
    if says_yes(text) or (agrees_to_time(text, question["time"]) if question["time"] else
                          re.fullmatch(r"(ну )?(да,? )?(отмен\w+)( пожалуйста)?[.!]?", " ".join(text.casefold().split()))):
        return question["yes"]
    return question["no"] if says_no(text) else text


async def _upcoming(pool, chat_id):
    return await pool.fetch("""
        SELECT id, status, scheduled_time, pending_reschedule_at FROM measurements WHERE client_chat_id=$1
          AND status IN ('scheduled','confirmed') AND scheduled_time>now()
        ORDER BY scheduled_time LIMIT 5
    """, chat_id)


async def prompt_notes(pool, chat_id):
    """What the model may say about booked visits. The questions must stay word for word, see as_command."""
    lines = []
    for visit in await _upcoming(pool, chat_id):
        status = "мастер подтвердил время" if visit["status"] == "confirmed" else "мастер ещё не подтвердил время"
        lines.append(f"У клиента записан замер на {fmt_day(visit['scheduled_time'])}, {status}. Если он хочет отменить его, "
                     f"закончи ответ ровно этой фразой по-русски: «{cancel_question(visit)}»")
        if visit["pending_reschedule_at"]:
            lines.append(f"Мастер предложил другое время, {fmt_day(visit['pending_reschedule_at'])}. Если клиент не против, закончи ответ ровно этой фразой по-русски: "
                         f"«{move_question(visit)}» Если хочет своё время, передай его в update_measurement.")
    return "\n".join(lines)


async def for_client(pool, chat_id, text, language):
    """The model ends its answer with our Russian question, see prompt_notes. The client gets it in their language."""
    if language != "ru":
        for visit in await _upcoming(pool, chat_id):
            questions = [cancel_question(visit)] + ([move_question(visit)] if visit["pending_reschedule_at"] else [])
            for question in questions:
                if text.endswith(question):
                    return text.removesuffix(question) + await translate(question, language)
    return text


def _sentence(reason):
    """The master types the reason in a hurry: «в два не успею»."""
    reason = reason.strip()
    return reason[0].upper() + reason[1:] + ("" if reason[-1] in ".!?" else ".")


async def decide(pool, mid, status, *, reason="", date=None, time=None, by=""):
    """Save the answer of the staff member with the phone ``by``, then tell the client and the colleagues."""
    async with pool.acquire() as conn, conn.transaction():
        current = await conn.fetchrow("SELECT * FROM measurements WHERE id=$1 FOR UPDATE", mid)
        if not current:
            raise ValueError("Такого замера нет.")
        if current["status"] not in visits.ACTIVE_STATUSES:
            raise Settled(f"Замер №{mid} {_CLOSED.get(current['status'], 'уже закрыт')}.")
        if current.get("pending_address") and status not in ("cancelled", "rejected"):
            raise ValueError("Сначала примите или отклоните новый адрес.")
        if status == "proposal":
            await visit_alerts.resolve(conn, mid, "proposal_declined")
            visit = await visits.propose_reschedule(
                conn, mid, new_date=date, new_time=time, timezone=settings.timezone, reason=reason
            )
            if visit["pending_reschedule_at"] == visit["scheduled_time"]:
                raise Settled(f"Замер №{mid} уже стоит на {fmt_local(visit['scheduled_time'])}.")
            if visit["pending_reschedule_at"] == current["pending_reschedule_at"]:
                raise Settled(f"Клиенту уже предложили {fmt_local(visit['pending_reschedule_at'])}, ждём его ответа.")
            why = f" {_sentence(reason)}" if reason.strip() else ""
            text = (f"Мастер предлагает приехать {fmt_day(visit['pending_reschedule_at'])}.{why} "
                    f"Если не подходит, пока остаётся {fmt_day(visit['scheduled_time'])}. {move_question(visit)}")
        else:
            if status == "confirmed":
                if current["pending_reschedule_at"]:
                    raise Settled(f"Клиенту уже предложили {fmt_local(current['pending_reschedule_at'])}, ждём его ответа.")
                if current["status"] == "confirmed":
                    raise Settled(f"Замер №{mid} уже подтверждён, клиент знает.")
                if current["scheduled_time"] <= datetime.now(UTC):
                    raise ValueError("Время этого замера уже прошло.")
            if status not in {"confirmed", "cancelled", "rejected", "completed"}:
                raise ValueError("Недоступное действие.")
            visit = await visits.update_measurement_status(conn, mid, status, reason=reason)
            day, why = fmt_day(visit["scheduled_time"]), f" {_sentence(reason)}" if reason.strip() else ""
            text = {"confirmed": f"Мастер подтвердил: приедет {day}.{why} Если что-то поменяется, просто напишите.",
                    "cancelled": f"Замер {day} отменён.{why} Если понадобится другое время, напишите.",
                    "rejected": f"К сожалению, {day} мастер приехать не сможет.{why} Подберём другое время?",
                    "completed": f"Замер сделан, спасибо!{why} Появятся вопросы, пишите сюда."}[status]
            if status != "confirmed":
                await _close(conn, visit)
        await notify(conn, visit, text)
        await _tell_colleagues(conn, visit, status, by)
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
                raise ValueError("Это предложение уже неактуально. На какое время вам удобно?")
            if visit.get("pending_address"):
                raise ValueError("Мастер ещё смотрит новый адрес. Как только ответит, договоримся о времени.")
            local = visit["pending_reschedule_at"].astimezone(ZoneInfo(settings.timezone))
            updated = await visits.update_measurement(
                conn, mid, date=local.strftime("%Y-%m-%d"), time=local.strftime("%H:%M"),
                timezone=settings.timezone,
            )
            if updated["status"] == "scheduled":
                updated = await visits.update_measurement_status(conn, mid, "confirmed")
            await conn.execute("UPDATE measurements SET reminder_sent_at=NULL, reminder_version=reminder_version+1 WHERE id=$1", mid)
            msg = f"Договорились, мастер приедет {fmt_day(local)}."
            await postgres.insert_chat_message(conn, chat_id, "assistant", msg)
            await notify(conn, updated, msg)
            await notify(conn, updated, f"Новое время подтверждено — {fmt_local(local)}.", staff=True)
        return True
    except asyncpg.ExclusionViolationError as exc:
        raise ValueError("Это время только что заняли. Какое другое подойдёт?") from exc


def cancellation(visit):
    return f"Отмена {visit['id']} {fmt_local(visit['scheduled_time'], '%d.%m.%Y %H:%M')}"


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
    # The date goes too, or the next quote offers the cancelled time again.
    forget = ["_measurement_id", "_visit_consent", "measurement_date", "measurement_time"]
    await visit_alerts.resolve(conn, visit["id"])
    await conn.execute("""
        UPDATE measurements SET pending_address=NULL, pending_reschedule_at=NULL,
            pending_reschedule_reason=NULL WHERE id=$1
    """, visit["id"])
    # After the visit, a new one needs a new calculation. The order keeps its name: the master may have found another size.
    await conn.execute("""
        UPDATE conversation_state SET mode='idle', step=NULL,
            collected_params = CASE WHEN $4 AND collected_params->>'_rendered_order_id' = COALESCE($5, collected_params->>'_rendered_order_id')
                THEN (collected_params - $3::text[] - '_rendered_order_id')
                     || jsonb_build_object('_last_order_id', collected_params->'_rendered_order_id')
                ELSE collected_params - $3::text[] END
        WHERE chat_id=$1 AND collected_params->>'_measurement_id'=$2
    """, visit["client_chat_id"], str(visit["id"]), forget, visit["status"] == "completed", visit["order_request_id"])


async def _owned(conn, mid, chat_id):
    visit = await conn.fetchrow("""
        SELECT * FROM measurements WHERE id=$1 AND client_chat_id=$2
        AND status IN ('scheduled','confirmed') AND scheduled_time>now() FOR UPDATE
    """, mid, chat_id)
    if not visit:
        raise ValueError("Не вижу у вас предстоящей записи на замер. Записать?")
    return visit


async def request_address(pool, mid, chat_id, address):
    address = " ".join(address.split())
    if not 5 <= len(address) <= 300 or any(ch in address for ch in "<>"):
        raise ValueError("Напишите, пожалуйста, улицу и номер дома, я передам мастеру.")
    async with pool.acquire() as conn, conn.transaction():
        visit = await _owned(conn, mid, chat_id)
        if visit["address"] == address:
            raise ValueError("Этот адрес у мастера уже есть. Если нужен другой, напишите улицу и номер дома.")
        if visit["pending_address"] == address:
            return "Этот адрес уже у мастера. Напишу, как только он ответит."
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
    return (f"Передал мастеру новый адрес: {address}. Напишу, как только он ответит. "
            "Если выезд уже совсем скоро, лучше позвоните нам.")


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
        asks = re.search(r"\bотмен\w*\b", text.casefold()) and not re.search(r"\bне отмен", text.casefold())
        # In a long message these words are often about something else. The model reads those.
        asks = asks or (len(text.split()) <= 6 and re.search(r"\b(?:не смогу|откаж\w*|отказываюсь)\b", text.casefold()))
        if not asks and text.split(" ", 1)[0] != "/cancel":
            return None
        return await cancellation_help(pool, chat_id)
    mid = int(command[2])
    async with pool.acquire() as conn, conn.transaction():
        visit = await _owned(conn, mid, chat_id)
        if command[1] == "отклоняю":
            if not visit["pending_reschedule_at"] or rejection(visit).casefold() != text.casefold():
                raise ValueError("Это предложение уже неактуально. На какое время вам удобно?")
            updated = await conn.fetchrow("""
                UPDATE measurements SET pending_reschedule_at=NULL, pending_reschedule_reason=NULL,
                updated_at=now() WHERE id=$1 RETURNING *
            """, mid)
            await _audit(conn, visit, "proposal_declined")
            await notify(conn, updated, urgency(visit) + "Перенос отклонён. Сохранили запись на "
                         f"{fmt_local(visit['scheduled_time'])}.", staff=True)
            msg = (f"Хорошо, пока оставляем {fmt_day(visit['scheduled_time'])}. "
                   "Если удобнее другое время, напишите, я спрошу мастера.")
        else:
            if cancellation(visit).casefold() != text.casefold():
                raise ValueError("Время замера уже изменилось. " + cancel_question(visit))
            updated = await visits.update_measurement_status(conn, mid, "cancelled", reason="Отменён клиентом")
            await _close(conn, updated)
            await _audit(conn, visit, "client_cancelled")
            await notify(conn, updated, urgency(visit) + f"Запись на {fmt_local(visit['scheduled_time'])} отменена. "
                         "Не выезжайте.", staff=True)
            msg = f"Замер {fmt_day(visit['scheduled_time'])} отменил. Если понадобится другое время, напишите."
        await notify(conn, updated, msg)
        await postgres.insert_chat_message(conn, chat_id, "assistant", msg)
    return True


def wish(text):
    """What the client asks the master to do, as one plain sentence without links or markup."""
    text = " ".join(re.sub(r"https?://\S+|</?\w+>|[<>]", " ", str(text or "")).split())[:300].rstrip(" .")
    return f"Клиент просит: {text[0].lower()}{text[1:]}." if text else ""


async def tell_master(pool, chat_id, text):
    """Add a wish of the client to the next visit and send it to the master. False when there is no visit."""
    line, rows = wish(text), await _upcoming(pool, chat_id)
    if not line or not rows:
        return False
    async with pool.acquire() as conn, conn.transaction():
        visit = await _owned(conn, rows[0]["id"], chat_id)
        if line in (visit["notes"] or ""):
            return True
        # updated_at stays: an address request that still waits for sending depends on it.
        await conn.execute("UPDATE measurements SET notes=left(concat_ws(' ', nullif(notes,''), $2::text), 2000) WHERE id=$1",
                           visit["id"], line)
        for phone in settings.manager_whatsapp_numbers_list:
            await postgres.insert_outbound_event(
                conn, int(phone), f"{urgency(visit)}Замер №{visit['id']}, {fmt_local(visit['scheduled_time'])}, "
                f"{visit['address']}. {line}", channel="whatsapp", bot_type="manager", external_chat_id=str(phone),
                idempotency_key=f"wish:{visit['id']}:{hashlib.sha256(line.encode()).hexdigest()[:16]}:{phone}",
            )
    return True


def rejection(visit):
    return acceptance(visit).replace("Согласен", "Отклоняю")


async def cancellation_help(pool, chat_id):
    upcoming = await _upcoming(pool, chat_id)
    if len(upcoming) == 1:
        return f"Понял вас. Могу и перенести, если скажете, когда удобно. {cancel_question(upcoming[0])}"
    if upcoming:
        return f"У вас записано несколько замеров: {', '.join(fmt_day(row['scheduled_time']) for row in upcoming)}. Какой отменить?"


async def obsolete_notice(pool, key):
    """Recheck current address/time immediately before delivering delayed events."""
    parts = (key or "").split(":")
    if len(parts) == 3 and parts[0] == "escalation" and parts[1].isdigit():
        return not await visit_alerts.still_open(pool, int(parts[1]))
    if len(parts) < 2 or not parts[1].isdigit() or parts[0] not in {
        "reminder", "new_measurement", "request-change", "visit", "decision", "address-request"
    }:
        return False
    row = await pool.fetchrow("""
        SELECT status, scheduled_time, pending_address, reminder_version, updated_at
        FROM measurements WHERE id=$1
    """, int(parts[1]))
    if parts[0] in ("visit", "decision"):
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
