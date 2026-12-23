"""Measurement scheduling service — no external calendar dependency.

All data lives in PostgreSQL. Handles:
- Time validation (business hours, 15-min alignment, not in past)
- Conflict detection (active measurement starts must be at least 45 minutes apart)
- Available slots query (for Gemini prompt context)
- Full status lifecycle: scheduled → confirmed/rejected/cancelled/completed
- Manager and client notifications via Telegram
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from src.db import postgres
from src.utils.logger import setup_logger

logger = setup_logger(__name__)

# Business hours
OPENING_HOUR, OPENING_MINUTE = 9, 0
CLOSING_HOUR, CLOSING_MINUTE = 19, 0
DEFAULT_DURATION_MINUTES = 45
MAX_DAYS_AHEAD = 14
SLOT_STEP_MINUTES = 15
MIN_START_GAP_MINUTES = 45
MANAGER_CONFIRM_TIMEOUT_MINUTES = 15

VALID_STATUSES = {"scheduled", "confirmed", "rejected", "cancelled", "completed", "rescheduled"}
ACTIVE_STATUSES = {"scheduled", "confirmed"}

# Status transitions
ALLOWED_TRANSITIONS = {
    "scheduled": {"confirmed", "rejected", "cancelled", "rescheduled"},
    "confirmed": {"completed", "cancelled", "rescheduled"},
}


def validate_time(date: str, time: str, timezone: str) -> datetime:
    """Validate and return measurement datetime."""
    tz = ZoneInfo(timezone)
    start = datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M").replace(tzinfo=tz)

    if start.minute % 15 != 0:
        raise ValueError("Записываем с шагом 15 минут, например на 10:00 или 10:15. Какое время выбрать?")

    if start.weekday() == 6:
        raise ValueError("По воскресеньям замеров нет. Какой другой день подойдёт?")

    opening = start.replace(hour=OPENING_HOUR, minute=OPENING_MINUTE, second=0)
    closing = start.replace(hour=CLOSING_HOUR, minute=CLOSING_MINUTE, second=0)
    if start < opening or start > closing:
        raise ValueError(f"Мастер ездит на замеры с {OPENING_HOUR}:{OPENING_MINUTE:02d} до {CLOSING_HOUR}:{CLOSING_MINUTE:02d}. Какое время подойдёт?")

    now = datetime.now(tz)
    if start < now:
        raise ValueError("Это время уже прошло. На когда записать?")

    if start > now + timedelta(days=MAX_DAYS_AHEAD):
        raise ValueError(f"Записываем максимум на {MAX_DAYS_AHEAD} дней вперёд. Какой день поближе подойдёт?")

    return start


async def check_conflict(
    pool,
    start: datetime,
    duration_minutes: int = DEFAULT_DURATION_MINUTES,
    *,
    exclude_id: int | None = None,
) -> dict | None:
    """Check if requested start is too close to an existing active measurement.

    Returns the conflicting measurement dict, or None if slot is free.
    Pass `exclude_id` to ignore a specific measurement (e.g. when updating
    its own time — don't conflict with self).
    """
    lower_bound = start - timedelta(minutes=MIN_START_GAP_MINUTES)
    upper_bound = start + timedelta(minutes=MIN_START_GAP_MINUTES)
    row = await pool.fetchrow(
        """
        SELECT id, scheduled_time, duration_minutes, client_name, status
        FROM measurements
        WHERE status IN ('scheduled', 'confirmed')
          AND scheduled_time > $1
          AND scheduled_time < $2
          AND ($3::bigint IS NULL OR id <> $3)
        LIMIT 1
        """,
        lower_bound,
        upper_bound,
        exclude_id,
    )
    return dict(row) if row else None


async def get_available_slots(
    pool,
    date: str,
    timezone: str,
    duration_minutes: int = DEFAULT_DURATION_MINUTES,
) -> list[str]:
    """Return available time slots for a given date.

    Used in Gemini prompt context so the model can suggest free times.
    """
    tz = ZoneInfo(timezone)
    day = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=tz)
    if day.weekday() == 6:
        return []
    day_start = day.replace(hour=OPENING_HOUR, minute=OPENING_MINUTE, second=0)
    day_end = day_start.replace(hour=CLOSING_HOUR, minute=CLOSING_MINUTE)
    now = datetime.now(tz)

    # Fetch all active measurements for this date
    rows = await pool.fetch(
        """
        SELECT scheduled_time, duration_minutes
        FROM measurements
        WHERE status IN ('scheduled', 'confirmed')
          AND (scheduled_time AT TIME ZONE $2)::date = $1::date
        ORDER BY scheduled_time
        """,
        day_start.date(), timezone,
    )
    busy_starts = [row["scheduled_time"] for row in rows]

    slots = []
    current = day_start
    while current <= day_end:
        if current > now:  # Don't show past slots
            is_free = all(
                abs((current - busy_start).total_seconds()) >= MIN_START_GAP_MINUTES * 60
                for busy_start in busy_starts
            )
            if is_free:
                slots.append(current.strftime("%H:%M"))
        current += timedelta(minutes=SLOT_STEP_MINUTES)

    return slots


async def schedule_measurement(
    pool,
    chat_id: int,
    date: str,
    time: str,
    client_name: str,
    phone: str,
    address: str,
    timezone: str,
    duration_minutes: int = DEFAULT_DURATION_MINUTES,
    order_request_id: str | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Create a new measurement. Raises ValueError on conflict or invalid time."""
    if not address or not address.strip():
        raise ValueError("По какому адресу приехать мастеру?")

    start = validate_time(date, time, timezone)

    conflict = await check_conflict(pool, start, duration_minutes)
    if conflict:
        tz = ZoneInfo(timezone)
        conflict_time = conflict["scheduled_time"].astimezone(tz).strftime("%H:%M")
        raise ValueError(
            f"Рядом уже есть замер на {conflict_time}. "
            f"Какое другое время подойдёт?"
        )

    row = await pool.fetchrow(
        """
        INSERT INTO measurements
            (
                client_chat_id,
                scheduled_time,
                duration_minutes,
                address,
                client_name,
                client_phone,
                notes,
                status,
                order_request_id,
                auto_confirm_at
            )
        VALUES ($1, $2, $3, $4, $5, $6, $7, 'scheduled', $8, now() + ($9 * interval '1 minute'))
        RETURNING *
        """,
        chat_id,
        start,
        duration_minutes,
        address or "",
        client_name,
        phone,
        notes,
        order_request_id,
        MANAGER_CONFIRM_TIMEOUT_MINUTES,
    )
    measurement = dict(row)
    if order_request_id:
        await pool.execute(
            """
            UPDATE orders
            SET status='scheduled',
                updated_at=now()
            WHERE request_id=$1
              AND status IN ('new', 'scheduled')
            """,
            order_request_id,
        )
    logger.info("measurement_created", extra={"id": measurement["id"], "chat_id": chat_id, "time": start.isoformat()})
    return measurement


async def get_active_measurement_for_chat(pool, client_chat_id: int) -> dict | None:
    """Return the most recent active (scheduled/confirmed) measurement for a client, if any."""
    row = await pool.fetchrow(
        """
        SELECT id, client_chat_id, scheduled_time, duration_minutes, address,
               client_name, client_phone, status, order_request_id,
               pending_reschedule_at, pending_reschedule_reason
        FROM measurements
        WHERE client_chat_id = $1
          AND status IN ('scheduled', 'confirmed')
        ORDER BY scheduled_time DESC
        LIMIT 1
        """,
        client_chat_id,
    )
    return dict(row) if row else None


async def update_measurement(
    pool,
    measurement_id: int,
    *,
    date: str | None = None,
    time: str | None = None,
    timezone: str = "UTC",
    client_name: str | None = None,
    client_phone: str | None = None,
    address: str | None = None,
) -> dict[str, Any]:
    """Patch fields on an existing measurement.

    Time changes re-run validation + check_conflict (excluding self).
    Only provided fields are updated; others stay as-is.
    Raises ValueError on validation/conflict.
    """
    current = await pool.fetchrow(
        "SELECT id, scheduled_time, duration_minutes FROM measurements WHERE id=$1",
        measurement_id,
    )
    if not current:
        raise ValueError(f"Замер #{measurement_id} не найден")

    new_start = current["scheduled_time"]
    if date is not None and time is not None:
        new_start = validate_time(date, time, timezone)
        conflict = await check_conflict(
            pool, new_start, current["duration_minutes"], exclude_id=measurement_id
        )
        if conflict:
            tz = ZoneInfo(timezone)
            conflict_time = conflict["scheduled_time"].astimezone(tz).strftime("%H:%M")
            raise ValueError(
                f"Рядом уже есть замер на {conflict_time}. "
                f"Какое другое время подойдёт?"
            )

    fields: list[str] = []
    values: list[Any] = []

    def _add(col: str, val: Any) -> None:
        values.append(val)
        fields.append(f"{col}=${len(values)}")

    if date is not None and time is not None:
        _add("scheduled_time", new_start)
    if client_name is not None:
        _add("client_name", client_name)
    if client_phone is not None:
        _add("client_phone", client_phone)
    if address is not None:
        _add("address", address)

    if not fields:
        # No-op update — return current row
        row = await pool.fetchrow("SELECT * FROM measurements WHERE id=$1", measurement_id)
        return dict(row)

    fields.append("updated_at=now()")
    values.append(measurement_id)
    sql = f"UPDATE measurements SET {', '.join(fields)} WHERE id=${len(values)} RETURNING *"
    row = await pool.fetchrow(sql, *values)
    measurement = dict(row)
    if date is not None and time is not None:
        # Clear any pending proposal — the change is now applied
        await pool.execute(
            "UPDATE measurements SET pending_reschedule_at = NULL, pending_reschedule_reason = '' WHERE id = $1",
            measurement_id,
        )
    logger.info(
        "measurement_updated",
        extra={
            "id": measurement_id,
            "client_chat_id": measurement.get("client_chat_id"),
            "fields": [f.split("=")[0] for f in fields if "=" in f and "now()" not in f],
        },
    )
    return measurement


async def update_measurement_status(
    pool,
    measurement_id: int,
    new_status: str,
    manager_chat_id: int | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Transition measurement status. Validates allowed transitions."""
    if new_status not in VALID_STATUSES:
        raise ValueError(f"Неизвестный статус: {new_status}")

    current = await pool.fetchrow("SELECT * FROM measurements WHERE id=$1", measurement_id)
    if not current:
        raise ValueError(f"Замер #{measurement_id} не найден")

    current_status = current["status"]
    allowed = ALLOWED_TRANSITIONS.get(current_status, set())
    if new_status not in allowed:
        raise ValueError(f"Нельзя перевести замер из '{current_status}' в '{new_status}'")

    row = await pool.fetchrow(
        """
        UPDATE measurements
        SET status=$2, manager_chat_id=COALESCE($3, manager_chat_id), reason=$4, updated_at=now()
        WHERE id=$1
        RETURNING *
        """,
        measurement_id,
        new_status,
        manager_chat_id,
        reason,
    )
    updated = dict(row)
    order_request_id = updated.get("order_request_id")
    if order_request_id:
        # A visit is one stage of the order. It cannot approve, finish or cancel the order.
        # A closed visit returns the order to the quote, so the client can book again.
        order_status = "new" if new_status in ("rejected", "cancelled") else "scheduled"
        await pool.execute(
            """
            UPDATE orders
            SET status=$2,
                updated_at=now()
            WHERE request_id=$1
              AND status IN ('new', 'scheduled')
            """,
            order_request_id,
            order_status,
        )
    logger.info("measurement_status_changed", extra={"id": measurement_id, "from": current_status, "to": new_status})
    return updated


async def auto_close_past_measurements(pool, *, grace_hours: int = 24) -> int:
    """Move scheduled/confirmed measurements past their slot+duration+grace
    into 'completed' so they stop showing up in pending queries.

    Without this they sit in 'confirmed' forever after the master visits
    the client — there's no auto-completion based on real-world outcome.
    The grace window (default 24h) gives the master time to manually mark
    'no_show' or 'cancelled' if applicable. Anything older than that we
    optimistically assume completed; if the master needs to correct it
    later, they can still do so via CMS.
    """
    return await pool.fetchval(
        """
        WITH closed AS (
            UPDATE measurements
            SET status='completed',
                reason=CASE
                    WHEN reason IS NULL OR reason = '' THEN 'Автозакрытие: прошло >' || $1 || 'ч после времени замера'
                    ELSE reason
                END,
                updated_at=now()
            WHERE status IN ('scheduled', 'confirmed')
              AND scheduled_time + (duration_minutes || ' minutes')::interval
                  + ($1 || ' hours')::interval < now()
            RETURNING 1
        )
        SELECT COUNT(*)::int FROM closed
        """,
        str(grace_hours),
    )


async def auto_confirm_due_measurements(pool) -> list[dict[str, Any]]:
    """Auto-confirm measurements that stayed scheduled past the manager decision deadline.

    Skip rows that have a pending_reschedule_at — those are mid-negotiation
    between master and client, and auto-confirm would race-confirm the OLD
    time while the client is still considering the new one.
    """
    rows = await pool.fetch(
        """
        UPDATE measurements
        SET status='confirmed',
            reason=COALESCE(NULLIF(reason, ''), 'Автоподтверждение: менеджер не ответил за 15 минут'),
            updated_at=now()
        WHERE status='scheduled'
          AND pending_reschedule_at IS NULL
          AND COALESCE(auto_confirm_at, created_at + interval '15 minutes') <= now()
        RETURNING *
        """
    )
    confirmed = [dict(row) for row in rows]
    if confirmed:
        logger.info("measurements_auto_confirmed", extra={"count": len(confirmed)})
    return confirmed


async def upsert_measurement_slot(
    pool,
    date: str,
    time: str,
    timezone: str,
    manager_chat_id: int | None = None,
    duration_minutes: int = DEFAULT_DURATION_MINUTES,
    source: str = "manager",
) -> dict[str, Any]:
    """Store a manager-proposed open slot for calendar/audit purposes."""
    slot_start = validate_time(date, time, timezone)
    conflict = await check_conflict(pool, slot_start, duration_minutes)
    if conflict:
        tz = ZoneInfo(timezone)
        conflict_time = conflict["scheduled_time"].astimezone(tz).strftime("%H:%M")
        raise ValueError(f"Рядом уже есть замер на {conflict_time}. Какое другое время подойдёт?")
    row = await pool.fetchrow(
        """
        INSERT INTO measurement_slots (slot_start, duration_minutes, source, manager_chat_id, status)
        VALUES ($1, $2, $3, $4, 'open')
        ON CONFLICT (slot_start) DO UPDATE
        SET duration_minutes=EXCLUDED.duration_minutes,
            source=EXCLUDED.source,
            manager_chat_id=COALESCE(EXCLUDED.manager_chat_id, measurement_slots.manager_chat_id),
            status='open',
            updated_at=now()
        RETURNING *
        """,
        slot_start,
        duration_minutes,
        source,
        manager_chat_id,
    )
    return dict(row)


def parse_slot_proposal(text: str, timezone: str, now: datetime | None = None) -> tuple[str, str] | None:
    """Parse simple manager messages like 'завтра на 11:00' into (YYYY-MM-DD, HH:MM)."""
    tz = ZoneInfo(timezone)
    base = now.astimezone(tz) if now else datetime.now(tz)
    lowered = (text or "").strip().lower()
    time_matches = list(re.finditer(r"\b([01]?\d|2[0-3])(?::([0-5]\d))?\b", lowered))
    if not time_matches:
        return None
    time_match = time_matches[-1]
    hour = int(time_match.group(1))
    minute = int(time_match.group(2) or "00")

    if "послезавтра" in lowered:
        date_value = (base + timedelta(days=2)).date()
    elif "завтра" in lowered:
        date_value = (base + timedelta(days=1)).date()
    elif "сегодня" in lowered:
        date_value = base.date()
    else:
        iso_match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", lowered)
        dot_match = re.search(r"\b(\d{1,2})\.(\d{1,2})\.(\d{2,4})\b", lowered)
        if iso_match:
            date_value = datetime.strptime(iso_match.group(1), "%Y-%m-%d").date()
        elif dot_match:
            day = int(dot_match.group(1))
            month = int(dot_match.group(2))
            year_raw = dot_match.group(3)
            year = int(year_raw)
            if year < 100:
                year += 2000
            try:
                date_value = datetime(year, month, day, tzinfo=tz).date()
            except ValueError:
                return None
        else:
            return None
    return date_value.strftime("%Y-%m-%d"), f"{hour:02d}:{minute:02d}"


async def get_due_reminders(pool, *, lookahead_minutes: int = 60) -> list[dict[str, Any]]:
    """Return confirmed measurements due for the 1-hour reminder.

    Picks anything scheduled within (now, now + lookahead_minutes] whose
    *client* reminder has not already landed in WhatsApp. We use the
    'reminder:{id}' idempotency_key on outbound_events as the source of
    truth instead of measurements.reminder_sent_at — the previous design
    flipped reminder_sent_at right after queuing the outbound, so a bridge
    outage between insert and delivery left the reminder marked-sent but
    never delivered (witnessed on 2026-05-09). Filtering on
    outbound_events.status='sent' lets the loop retry on the next tick if
    delivery failed; revive_failed_outbound_by_key handles the unique-key
    collision in that retry.
    """
    rows = await pool.fetch(
        """
        SELECT m.id, m.client_chat_id, m.client_name, m.client_phone, m.address, m.scheduled_time, m.reminder_version
        FROM measurements m
        WHERE m.status = 'confirmed' AND m.pending_address IS NULL
          AND m.scheduled_time > now()
          AND m.scheduled_time <= now() + ($1 || ' minutes')::interval
          AND NOT EXISTS (
              SELECT 1 FROM outbound_events o
              WHERE o.idempotency_key = 'reminder:' || m.id::text ||
                    CASE WHEN m.reminder_version=0 THEN '' ELSE ':v'||m.reminder_version::text END
                AND o.status IN ('pending', 'sent')
          )
        ORDER BY m.scheduled_time
        """,
        str(lookahead_minutes),
    )
    return [dict(r) for r in rows]


async def mark_reminder_sent(pool, measurement_id: int) -> None:
    await pool.execute(
        "UPDATE measurements SET reminder_sent_at = now() WHERE id = $1",
        measurement_id,
    )


async def propose_reschedule(
    pool,
    measurement_id: int,
    *,
    new_date: str | None,
    new_time: str,
    timezone: str = "UTC",
    reason: str = "",
) -> dict[str, Any]:
    """Save a pending reschedule proposal on the measurement.

    Does NOT change scheduled_time yet — only records pending_reschedule_at +
    reason. Client confirms via update_measurement, which will clear these
    fields.

    Validates the new slot (15-min, working hours, conflict-excluding-self).
    Raises ValueError on invalid time / conflict.
    """
    current = await pool.fetchrow(
        "SELECT id, scheduled_time, duration_minutes, client_chat_id FROM measurements WHERE id=$1",
        measurement_id,
    )
    if not current:
        raise ValueError(f"Замер #{measurement_id} не найден")

    # Resolve the date — if new_date is None, keep the current measurement date
    if new_date is None:
        tz = ZoneInfo(timezone)
        new_date = current["scheduled_time"].astimezone(tz).strftime("%Y-%m-%d")

    proposed_start = validate_time(new_date, new_time, timezone)
    conflict = await check_conflict(
        pool, proposed_start, current["duration_minutes"], exclude_id=measurement_id
    )
    if conflict:
        tz = ZoneInfo(timezone)
        conflict_time = conflict["scheduled_time"].astimezone(tz).strftime("%H:%M")
        raise ValueError(
            f"Предлагаемое время занято (замер в {conflict_time}). Выберите другое."
        )

    row = await pool.fetchrow(
        """
        UPDATE measurements
        SET pending_reschedule_at = $1,
            pending_reschedule_reason = $2,
            updated_at = now()
        WHERE id = $3
        RETURNING *
        """,
        proposed_start,
        reason or "",
        measurement_id,
    )
    return dict(row)


async def clear_pending_reschedule(pool, measurement_id: int) -> None:
    """Called after client confirms or rejects — clears the pending fields."""
    await pool.execute(
        """
        UPDATE measurements
        SET pending_reschedule_at = NULL,
            pending_reschedule_reason = '',
            updated_at = now()
        WHERE id = $1
        """,
        measurement_id,
    )


async def get_measurements_for_date(pool, date: str, timezone: str) -> list[dict]:
    """Get all measurements for a specific date (for Mini App calendar view)."""
    tz = ZoneInfo(timezone)
    day = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=tz)
    rows = await pool.fetch(
        """
        SELECT m.*, c.name as c_name, c.phone as c_phone
        FROM measurements m
        LEFT JOIN clients c ON c.chat_id = m.client_chat_id
        WHERE (m.scheduled_time AT TIME ZONE $2)::date = $1::date
        ORDER BY m.scheduled_time
        """,
        day.date(), timezone,
    )
    return [dict(r) for r in rows]
