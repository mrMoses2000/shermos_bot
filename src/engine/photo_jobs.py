"""Queue of realistic pictures. A separate computer with Blender takes the work and returns a file."""
from __future__ import annotations

import asyncio
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from src.config import settings
from src.db import postgres
from src.llm.quota import clock
from src.llm.translate import in_client_language
from src.models import RenderPartitionAction
from src.render.photo.layout import opens
from src.utils.logger import setup_logger

logger = setup_logger(__name__)
MAX_ATTEMPTS = 3
CAPTION = "Так это может выглядеть у вас. Размеры и стекло из вашего заказа, обстановка условная."
CLOSED = "Так это может выглядеть у вас, в закрытом виде. Размеры и стекло из вашего заказа, обстановка условная."
OPEN = "И то же самое в открытом виде."
NO_PATTERN = " Рисунок на картинке не показан, в заказе он учтён."

# After this time the client learns that the picture is late.
LATE_MINUTES = 15


async def add(conn, request_id: str) -> None:
    """A changed order gets a new picture. Attempts go on, so an answer about the previous design is refused."""
    await conn.execute(f"""
        INSERT INTO photo_jobs AS job (request_id) VALUES ($1)
        ON CONFLICT (request_id) DO UPDATE SET status='pending', last_attempt=job.attempts + {MAX_ATTEMPTS},
            send_attempts=0, sent_pictures=0, error=NULL, created_at=now(), updated_at=now()
    """, request_id)


async def add_open_view(pool, order: dict) -> str:
    """The client asks to see the partition open, or closed, and has only one picture. "added": both are drawn now. "soon": they
    are on their way already. "": there is no door, or he has both.
    """
    if not opens(order["details_json"]):
        return ""
    if {"photo", "photo_open"} <= order["render_paths"].keys():
        # Both are drawn. Did WhatsApp fail before the second one went out? Then it goes now.
        return "soon" if await pool.fetchval("""
            UPDATE photo_jobs SET status='ready', send_attempts=0, updated_at=now()
            WHERE request_id=$1 AND status IN ('sent', 'failed') AND sent_pictures < 2 RETURNING true""", order["request_id"]) else ""
    # After a day nobody draws an old job any more, see `claim`.
    if await pool.fetchval("""
            SELECT true FROM photo_jobs WHERE request_id=$1 AND status IN ('pending', 'rendering', 'ready', 'sending')
              AND created_at > now() - interval '1 day'""", order["request_id"]):
        return "soon"
    await add(pool, order["request_id"])
    return "added"


def job_payload(order: dict) -> dict:
    """Only geometry and colours leave the server. No names, phones or addresses."""
    details = order["details_json"]
    fields = {key: details[key] for key in RenderPartitionAction.model_fields
              if key not in ("services", "kind", "kind_name") and details.get(key) is not None}
    fields.update({key: value for key, value in details.items()
                   if key.startswith(("rows_", "cols_")) and isinstance(value, int)})
    room = str(details.get("object_type") or "").lower()
    # The client's own words stay here. The scene needs the kind of room only.
    fields["object_type"] = "Кухня" if "кух" in room else "Спальня" if "спал" in room else ""
    materials = (order.get("price") or {}).get("materials") or {}
    if looks := {key: item["look"] for key, item in materials.items() if item.get("look")}:
        fields["looks"] = looks
    return {"details": fields, "materials": materials}


async def claim(pool) -> dict | None:
    """Take the oldest open job. A job stuck for 15 minutes is given out again."""
    row = await pool.fetchrow("""
        UPDATE photo_jobs SET status='rendering', attempts=attempts+1, updated_at=now()
        WHERE request_id = (
            SELECT request_id FROM photo_jobs
            WHERE attempts < last_attempt AND created_at > now() - interval '1 day'
              AND (status='pending' OR (status='rendering' AND updated_at < now() - interval '15 minutes'))
            ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING request_id, attempts, extract(epoch FROM now() - created_at)::int AS waited
    """)
    if not row:
        return None
    order = await postgres.get_order(pool, row["request_id"])
    # The computer that draws leaves out its last step when the client has waited for long.
    task = {"id": row["request_id"], "attempt": row["attempts"], "waited": row["waited"], "job": job_payload(order)}
    return {**task, "views": ["closed", "open"]} if opens(order["details_json"]) else task


async def is_current(pool, request_id: str, attempt: int) -> bool:
    return bool(await pool.fetchval(
        "SELECT true FROM photo_jobs WHERE request_id=$1 AND attempts=$2 AND status='rendering'", request_id, attempt))


async def complete(pool, request_id: str, attempt: int, path: str, open_path: str = "") -> bool:
    """Without ``open_path`` an open view of the previous design must not stay beside the new picture."""
    async with pool.acquire() as conn, conn.transaction():
        done = await conn.fetchval("""
            UPDATE photo_jobs SET status='ready', sent_pictures=0, error=NULL, updated_at=now()
            WHERE request_id=$1 AND attempts=$2 AND status='rendering' RETURNING true
        """, request_id, attempt)
        if done:
            await conn.execute("""
                UPDATE orders SET render_paths = (render_paths - 'photo_open') || $2::jsonb WHERE request_id=$1
            """, request_id, {"photo": path, **({"photo_open": open_path} if open_path else {})})
    return bool(done)


async def fail(pool, request_id: str, attempt: int, error: str) -> None:
    await pool.execute("""
        UPDATE photo_jobs SET status=CASE WHEN attempts >= last_attempt THEN 'failed' ELSE 'pending' END,
            error=$3, updated_at=now()
        WHERE request_id=$1 AND attempts=$2 AND status='rendering'
    """, request_id, attempt, error[:500])


def _pictures(paths: dict, details: dict) -> list[tuple[str, str, str]]:
    """File, caption and what the model that talks reads about it. A door with one picture only may stand in it either way."""
    first = CLOSED if "photo_open" in paths else CAPTION
    if details.get("matting") == "matting_logo" or details.get("complex_pattern"):  # Nobody draws them.
        first = first.replace("Размеры и стекло", "Размеры") + NO_PATTERN
    if "photo_open" in paths:
        return [(paths["photo"], first, "вид в интерьере, закрыто"), (paths["photo_open"], OPEN, "вид в интерьере, открыто")]
    return [(paths["photo"], first, "вид в интерьере")] if "photo" in paths else []


async def send_next(pool, sender) -> bool:
    """Send the pictures of one order. A closed order keeps them on its page only."""
    row = await pool.fetchrow("""
        UPDATE photo_jobs SET status='sending', send_attempts=send_attempts+1, updated_at=now()
        WHERE request_id = (SELECT request_id FROM photo_jobs WHERE status='ready'
                            ORDER BY updated_at LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING request_id, send_attempts, sent_pictures
    """)
    if not row:
        return False
    order = await pool.fetchrow("""
        SELECT chat_id, render_paths, details_json, status IN ('new', 'confirmed', 'in_progress') AS current FROM orders WHERE request_id=$1
    """, row["request_id"])
    status, error, sent, pictures = "skipped", None, row["sent_pictures"], _pictures(order["render_paths"], order["details_json"])
    if settings.waha_send_images and order["current"] and pictures:
        try:
            for path, caption, about in pictures[sent:]:
                await sender.send_photo("", order["chat_id"], path, caption=await in_client_language(pool, order["chat_id"], caption))
                sent += 1
                same = await pool.fetchval("""UPDATE photo_jobs SET sent_pictures=$2, updated_at=now()
                                              WHERE request_id=$1 AND status='sending' RETURNING true""", row["request_id"], sent)
                await postgres.insert_chat_message(pool, order["chat_id"], "assistant", f"[Картинка: {about}] {caption}")
                if not same:
                    break
            status = "sent"
        except Exception as exc:
            # Who has one of two pictures must not hear that there is none, see `admit_delay`.
            status = "ready" if row["send_attempts"] < MAX_ATTEMPTS else "sent" if sent else "failed"
            error = type(exc).__name__
            logger.warning("photo_send_failed", extra={"request_id": row["request_id"], "error_type": error})
    # The client may have changed the design in the meantime. Then the job is open again and stays so.
    await pool.execute(
        "UPDATE photo_jobs SET status=$2, error=$3, updated_at=now() WHERE request_id=$1 AND status='sending'",
        row["request_id"], status, error)
    return status != "ready"


async def admit_delay(pool) -> int:
    """We promised a picture. When it is late or impossible, say so once and let the owners know."""
    rows = await pool.fetch("""
        SELECT j.request_id, j.last_attempt, j.status, o.chat_id FROM photo_jobs j JOIN orders o USING (request_id)
        WHERE o.status IN ('new', 'confirmed') AND j.created_at > now() - interval '1 day'
          AND (j.status='failed' OR j.status IN ('pending', 'rendering')
               AND j.created_at < now() - $1::int * interval '1 minute')
          AND NOT EXISTS (SELECT FROM outbound_events e
                          WHERE e.idempotency_key = concat_ws(':', 'photo_late', j.request_id, j.last_attempt))
    """, LATE_MINUTES)
    for row in rows:
        key = f"photo_late:{row['request_id']}:{row['last_attempt']}"
        failed = row["status"] == "failed"
        async with pool.acquire() as conn, conn.transaction():
            await postgres.insert_outbound_event(
                conn, row["chat_id"], (
                    "Картинку в интерьере сейчас нарисовать не получилось. " if failed else
                    "Картинка в интерьере рисуется дольше обычного, пришлю её, как только будет готова. ")
                + "Расчёт верный, он по ссылке выше.",
                channel="whatsapp", external_chat_id=str(row["chat_id"]), idempotency_key=key)
            for phone in settings.manager_whatsapp_numbers_list:
                await postgres.insert_outbound_event(
                    conn, int(phone), f"Клиент +{row['chat_id']} ждёт картинку к расчёту {row['request_id'].split('-')[0]}. "
                    + ("Нарисовать её не удалось." if failed else f"Её нет уже {LATE_MINUTES} минут.")
                    + " Клиента я предупредил. Проверьте компьютер, который рисует.",
                    channel="whatsapp", bot_type="manager", external_chat_id=str(phone), idempotency_key=f"{key}:{phone}")
    return len(rows)


_PAINTERS = {"agy": "agy", "codex": "Codex"}
_AT = r"\d{4}-\d\d-\d\dT\d\d:\d\dZ"
_OUT = re.compile(rf"(agy|codex);({_AT})?;({_AT});(agy|codex)?")


async def tell_owners_who_paints(pool, out: str) -> None:
    """The limit of the first painter is spent. Owners hear it once, as when the second model takes over the answers, and once
    more if nobody is left who can paint.

    ``out`` comes from ``news`` in deploy/photo/finish.py: who is out, when it returns (may be empty), a time that marks this
    outage, who painted this picture instead (empty: nobody can).
    """
    if not (found := _OUT.fullmatch(out)):
        return
    first, back, mark, spare = found.groups()
    text = f"Лимит картинок у основной программы, {_PAINTERS[first]}, закончился"
    if back:
        text += f", он обновится {clock(datetime.fromisoformat(back.replace('Z', '+00:00')).astimezone(ZoneInfo(settings.timezone)))}"
    text += (f". Пока фотографии из кадров делает запасная, {_PAINTERS[spare]}. На основную вернусь сам." if spare else
             ". Заменить её сейчас некому, поэтому клиенты пока получают обычные картинки. Когда лимит вернётся, фотографии "
             "начнутся сами.")
    # «quota» at the start: src/projects/mode.py and last_said() know by it that this message needs no answer.
    once = f"quota_painter:{first}:{mark[:13]}:{spare or 'nobody'}"
    for phone in settings.manager_whatsapp_numbers_list:
        await postgres.insert_outbound_event(
            pool, int(phone), text, channel="whatsapp", bot_type="manager", external_chat_id=str(phone), idempotency_key=f"{once}:{phone}")


async def resume(pool) -> None:
    """The bot stopped while it was sending, as every update does. Nobody else sends, so the job is free again. Old ones stay."""
    await pool.execute("UPDATE photo_jobs SET status='ready' WHERE status='sending' AND updated_at > now() - interval '1 hour'")


async def send_loop(pool, sender) -> None:
    try:
        await resume(pool)
    except Exception as exc:
        logger.exception("photo_resume_failed", extra={"error": str(exc)})
    while True:
        try:
            if await send_next(pool, sender):
                continue
            if settings.waha_send_images:
                await admit_delay(pool)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("photo_send_loop_error", extra={"error": str(exc)})
        await asyncio.sleep(10)
