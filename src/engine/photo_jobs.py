"""Queue of realistic pictures. A separate computer with Blender takes the work and returns a file."""
from __future__ import annotations

import asyncio

from src.config import settings
from src.db import postgres
from src.models import RenderPartitionAction
from src.utils.logger import setup_logger

logger = setup_logger(__name__)
MAX_ATTEMPTS = 3
CAPTION = "Так это может выглядеть у вас. Размеры и стекло из вашего заказа, обстановка условная."


async def add(conn, request_id: str) -> None:
    await conn.execute("INSERT INTO photo_jobs(request_id) VALUES($1) ON CONFLICT DO NOTHING", request_id)


def job_payload(order: dict) -> dict:
    """Only geometry and colours leave the server. No names, phones or addresses."""
    details = order["details_json"]
    fields = {key: details[key] for key in RenderPartitionAction.model_fields if details.get(key) is not None}
    fields.update({key: value for key, value in details.items()
                   if key.startswith(("rows_", "cols_")) and isinstance(value, int)})
    room = str(details.get("object_type") or "").lower()
    # The client's own words stay here. The scene needs the kind of room only.
    fields["object_type"] = "Кухня" if "кух" in room else "Спальня" if "спал" in room else ""
    return {"details": fields, "materials": (order.get("price") or {}).get("materials") or {}}


async def claim(pool) -> dict | None:
    """Take the oldest open job. A job stuck for 15 minutes is given out again."""
    row = await pool.fetchrow("""
        UPDATE photo_jobs SET status='rendering', attempts=attempts+1, updated_at=now()
        WHERE request_id = (
            SELECT request_id FROM photo_jobs
            WHERE attempts < $1 AND created_at > now() - interval '1 day'
              AND (status='pending' OR (status='rendering' AND updated_at < now() - interval '15 minutes'))
            ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING request_id, attempts
    """, MAX_ATTEMPTS)
    if not row:
        return None
    order = await postgres.get_order(pool, row["request_id"])
    return {"id": row["request_id"], "attempt": row["attempts"], "job": job_payload(order)}


async def is_current(pool, request_id: str, attempt: int) -> bool:
    return bool(await pool.fetchval(
        "SELECT true FROM photo_jobs WHERE request_id=$1 AND attempts=$2 AND status='rendering'", request_id, attempt))


async def complete(pool, request_id: str, attempt: int, path: str) -> bool:
    async with pool.acquire() as conn, conn.transaction():
        done = await conn.fetchval("""
            UPDATE photo_jobs SET status='ready', error=NULL, updated_at=now()
            WHERE request_id=$1 AND attempts=$2 AND status='rendering' RETURNING true
        """, request_id, attempt)
        if done:
            await conn.execute("""
                UPDATE orders SET render_paths = render_paths || jsonb_build_object('photo', $2::text)
                WHERE request_id=$1
            """, request_id, path)
    return bool(done)


async def fail(pool, request_id: str, attempt: int, error: str) -> None:
    await pool.execute("""
        UPDATE photo_jobs SET status=CASE WHEN attempts >= $3 THEN 'failed' ELSE 'pending' END,
            error=$4, updated_at=now()
        WHERE request_id=$1 AND attempts=$2 AND status='rendering'
    """, request_id, attempt, MAX_ATTEMPTS, error[:500])


async def send_next(pool, sender) -> bool:
    """Send one finished picture. An order that is closed or replaced by a newer one keeps it on its page only."""
    row = await pool.fetchrow("""
        UPDATE photo_jobs SET status='sending', send_attempts=send_attempts+1, updated_at=now()
        WHERE request_id = (SELECT request_id FROM photo_jobs WHERE status='ready'
                            ORDER BY updated_at LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING request_id, send_attempts
    """)
    if not row:
        return False
    order = await pool.fetchrow("""
        SELECT chat_id, render_paths->>'photo' AS path, status IN ('new', 'scheduled') AND NOT EXISTS (
            SELECT FROM orders newer WHERE newer.chat_id=o.chat_id AND newer.created_at > o.created_at) AS current
        FROM orders o WHERE request_id=$1
    """, row["request_id"])
    status, error = "skipped", None
    if settings.waha_send_images and order["current"]:
        try:
            await sender.send_photo("", order["chat_id"], order["path"], caption=CAPTION)
            status = "sent"
            await postgres.insert_chat_message(pool, order["chat_id"], "assistant", f"[Картинка: вид в интерьере] {CAPTION}")
        except Exception as exc:
            status, error = "ready" if row["send_attempts"] < MAX_ATTEMPTS else "failed", type(exc).__name__
            logger.warning("photo_send_failed", extra={"request_id": row["request_id"], "error_type": error})
    await pool.execute("UPDATE photo_jobs SET status=$2, error=$3, updated_at=now() WHERE request_id=$1",
                       row["request_id"], status, error)
    return status != "ready"


async def send_loop(pool, sender) -> None:
    while True:
        try:
            if await send_next(pool, sender):
                continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("photo_send_loop_error", extra={"error": str(exc)})
        await asyncio.sleep(10)
