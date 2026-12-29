"""asyncpg access layer for all local PostgreSQL data."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from uuid import uuid4

import asyncpg

from src.utils.json_tools import ensure_json_array, ensure_json_object


def _json(value: Any) -> Any:
    return value if value is not None else {}


def _normalize_json_fields(
    data: dict[str, Any],
    *,
    object_fields: Iterable[str] = (),
    array_fields: Iterable[str] = (),
) -> dict[str, Any]:
    for field in object_fields:
        if field in data and data[field] is not None:
            data[field] = ensure_json_object(data[field])
    for field in array_fields:
        if field in data and data[field] is not None:
            data[field] = ensure_json_array(data[field])
    return data


def _row_to_dict(
    row: Any,
    *,
    object_fields: Iterable[str] = (),
    array_fields: Iterable[str] = (),
) -> dict[str, Any] | None:
    if row is None:
        return None
    return _normalize_json_fields(dict(row), object_fields=object_fields, array_fields=array_fields)


def _rows_to_dicts(
    rows: Iterable[Any],
    *,
    object_fields: Iterable[str] = (),
    array_fields: Iterable[str] = (),
) -> list[dict[str, Any]]:
    return [
        _normalize_json_fields(dict(row), object_fields=object_fields, array_fields=array_fields)
        for row in rows
    ]


async def _init_connection(conn: asyncpg.Connection) -> None:
    """Register JSON/JSONB codecs so metadata comes back as dict, not str."""
    await conn.set_type_codec(
        "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
    )
    await conn.set_type_codec(
        "json", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
    )


async def create_pool(settings) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        dsn=settings.postgres_dsn,
        min_size=2,
        max_size=10,
        timeout=30,
        init=_init_connection,
    )


async def close_pool(pool: asyncpg.Pool) -> None:
    await pool.close()


async def run_migrations(pool: asyncpg.Pool, migrations_dir: str = "migrations/") -> None:
    migrations_path = Path(migrations_dir)
    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS _migrations (
                filename TEXT PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        for sql_file in sorted(migrations_path.glob("*.sql")):
            already = await conn.fetchval(
                "SELECT 1 FROM _migrations WHERE filename=$1",
                sql_file.name,
            )
            if already:
                continue
            async with conn.transaction():
                await conn.execute(sql_file.read_text(encoding="utf-8"))
                await conn.execute(
                    "INSERT INTO _migrations(filename) VALUES ($1) ON CONFLICT DO NOTHING",
                    sql_file.name,
                )


async def mark_update_received(pool, update_id: int) -> bool:
    row = await pool.fetchrow(
        """
        INSERT INTO processed_updates (telegram_update_id, status)
        VALUES ($1, 'received')
        ON CONFLICT DO NOTHING
        RETURNING telegram_update_id
        """,
        update_id,
    )
    return row is not None


async def mark_external_update_received(
    pool,
    channel: str,
    external_update_id: str,
    synthetic_update_id: int,
) -> bool:
    row = await pool.fetchrow(
        """
        INSERT INTO processed_updates (telegram_update_id, channel, external_update_id, status)
        VALUES ($1, $2, $3, 'received')
        ON CONFLICT DO NOTHING
        RETURNING telegram_update_id
        """,
        synthetic_update_id,
        channel,
        external_update_id,
    )
    return row is not None


async def get_update_status(pool, update_id: int) -> str | None:
    row = await pool.fetchrow(
        "SELECT status FROM processed_updates WHERE telegram_update_id=$1",
        update_id,
    )
    return row["status"] if row else None


async def mark_update_status(pool, update_id: int, status: str, error: str | None = None) -> None:
    await pool.execute(
        """
        UPDATE processed_updates
        SET status=$2,
            error_message=COALESCE($3, error_message),
            completed_at=CASE WHEN $2 IN ('completed', 'failed') THEN now() ELSE completed_at END
        WHERE telegram_update_id=$1
        """,
        update_id,
        status,
        error,
    )


async def insert_inbound_event(
    pool,
    update_id: int,
    chat_id: int,
    user_id: int,
    text: str,
    raw_update: dict,
    *,
    channel: str = "telegram",
    external_message_id: str | None = None,
    external_chat_id: str | None = None,
    phone_e164: str | None = None,
    media_path: str | None = None,
    media_mime: str | None = None,
) -> int:
    return await pool.fetchval(
        """
        INSERT INTO inbound_events (
            telegram_update_id,
            chat_id,
            user_id,
            text,
            raw_update,
            channel,
            external_message_id,
            external_chat_id,
            phone_e164,
            media_path,
            media_mime
        )
        VALUES ($1, $2, $3, $4, $11::jsonb, $5, $6, $7, $8, $9, $10)
        RETURNING id
        """,
        update_id,
        chat_id,
        user_id,
        text or "",
        channel,
        external_message_id,
        external_chat_id,
        phone_e164,
        media_path,
        media_mime,
        _json(raw_update),
    )


async def take_following_messages(pool, chat_id: int, update_id: int, minutes: int = 10) -> list[dict[str, Any]]:
    """What the client sent right after this message, before anyone began to answer.

    Stops at a message that needs its own handling: a command, an answer about a visit, a second picture.
    The caller must hold the lock of this client.
    """
    rows = await pool.fetch(
        """
        SELECT e.telegram_update_id AS update_id, e.external_message_id, e.text, e.media_path,
               e.raw_update->>'reply_to' AS reply_to,
               coalesce(e.raw_update->>'msg_type', 'text') AS msg_type
        FROM inbound_events e JOIN processed_updates p USING (telegram_update_id)
        WHERE e.chat_id=$1 AND p.status IN ('received', 'processing')
          AND e.id > (SELECT max(id) FROM inbound_events WHERE telegram_update_id=$2)
          AND e.created_at > now() - $3::int * interval '1 minute'
        ORDER BY e.id LIMIT 10
        """,
        chat_id,
        update_id,
        minutes,
    )
    taken = []
    for row in rows:
        picture = row["msg_type"] == "image" and row["media_path"]
        voice = row["msg_type"] == "voice" and row["media_path"]
        if (not picture and not voice and row["msg_type"] != "text") or (
                picture and any(t["msg_type"] == "image" for t in taken)):
            break
        if re.match(r"\s*(/|отмен|отклоня|соглас|адрес)", row["text"], re.I):
            break
        taken.append(dict(row))
    if taken:
        await pool.execute(
            "UPDATE processed_updates SET status='processing' WHERE telegram_update_id = ANY($1::bigint[])",
            [row["update_id"] for row in taken],
        )
    return taken


async def close_following_messages(pool, update_id: int, taken: list[int]) -> None:
    """They end the way the answered message ended. An interrupted answer leaves them in the queue."""
    await pool.execute(
        """
        UPDATE processed_updates p SET status=m.status, completed_at=now()
        FROM processed_updates m
        WHERE m.telegram_update_id=$1 AND m.status IN ('completed', 'failed')
          AND p.telegram_update_id = ANY($2::bigint[])
        """,
        update_id,
        taken,
    )


async def get_last_inbound_event(pool, chat_id: int) -> dict[str, Any] | None:
    row = await pool.fetchrow(
        """
        SELECT * FROM inbound_events
        WHERE chat_id=$1
        ORDER BY created_at DESC
        LIMIT 1
        """,
        chat_id,
    )
    return _row_to_dict(row) if row else None


async def insert_outbound_event(
    pool,
    chat_id: int,
    reply_text: str,
    reply_markup: dict | None = None,
    inbound_event_id: int | None = None,
    bot_type: str = "client",
    channel: str = "telegram",
    external_chat_id: str | None = None,
    idempotency_key: str | None = None,
    sending: bool = False,
    sent_text: str | None = None,
) -> int | None:
    return await pool.fetchval(
        """
        INSERT INTO outbound_events (
            chat_id,
            bot_type,
            reply_text,
            reply_markup,
            inbound_event_id,
            channel,
            external_chat_id,
            idempotency_key, reserved_until, sent_text
        )
        VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7, $8,
                CASE WHEN $9 THEN clock_timestamp() + interval '90 seconds' END, $10)
        ON CONFLICT (idempotency_key) WHERE idempotency_key IS NOT NULL
        DO NOTHING
        RETURNING id
        """,
        chat_id,
        bot_type,
        reply_text or "",
        _json(reply_markup) if reply_markup is not None else None,
        inbound_event_id,
        channel,
        external_chat_id,
        idempotency_key,
        sending,
        sent_text,
    )


async def keep_translation(pool, event_id: int, sent_text: str) -> None:
    """``reply_text`` stays Russian for the staff and for the rules. This is what the client got."""
    await pool.execute("UPDATE outbound_events SET sent_text=$2 WHERE id=$1", event_id, sent_text)


async def original_text(pool, chat_id: int, sent_text: str) -> str:
    """Our Russian text behind a message that the client quotes in their own language."""
    return await pool.fetchval(
        "SELECT reply_text FROM outbound_events WHERE chat_id=$1 AND left(sent_text, 1000)=$2 ORDER BY id DESC LIMIT 1",
        chat_id, sent_text) or sent_text


async def revive_failed_outbound_by_key(pool, idempotency_key: str) -> int:
    """Delete a 'failed' outbound row with this idempotency_key so the next
    insert with the same key can succeed.

    Used to retry reminders that died while the WhatsApp bridge was down.
    Only touches rows in terminal 'failed' state — pending or sent rows are
    left alone (returns 0). Returns the number of rows deleted.
    """
    return await pool.fetchval(
        """
        WITH deleted AS (
            DELETE FROM outbound_events
            WHERE idempotency_key = $1 AND status = 'failed'
            RETURNING 1
        )
        SELECT COUNT(*)::int FROM deleted
        """,
        idempotency_key,
    )


async def mark_outbound_sent(
    pool,
    event_id: int,
    telegram_message_id: int | None = None,
    external_message_id: str | None = None,
    generation: int = 0,
) -> None:
    await pool.execute(
        """
        UPDATE outbound_events
        SET status='sent', reserved_until=NULL,
            sent_at=now(),
            telegram_message_id=$2,
            external_message_id=COALESCE($3, external_message_id),
            error_message=NULL
        WHERE id=$1 AND send_generation=$4 AND status='pending'
        """,
        event_id,
        telegram_message_id,
        external_message_id,
        generation,
    )


async def mark_outbound_failed(pool, event_id: int, error: str, generation: int = 0) -> None:
    await pool.execute(
        """
        UPDATE outbound_events
        SET attempts=attempts+1,
            last_attempt_at=now(),
            error_message=LEFT(
                COALESCE(error_message, '') ||
                CASE WHEN error_message IS NULL OR error_message = '' THEN '' ELSE E'\n' END ||
                '[' || (attempts + 1)::text || '] ' || $2,
                2000
            ),
            reserved_until=now() + interval '15 seconds' * (1 << attempts),
            status=CASE WHEN attempts + 1 >= 5 THEN 'failed' ELSE 'pending' END
        WHERE id=$1 AND status='pending' AND send_generation=$3
        """,
        event_id,
        error[:500],
        generation,
    )


async def mark_outbound_dead(pool, event_id: int, error: str, generation: int = 0) -> None:
    """Immediately mark an event as permanently failed (no retry)."""
    await pool.execute(
        """
        UPDATE outbound_events
        SET attempts=attempts+1,
            last_attempt_at=now(),
            error_message=LEFT(
                COALESCE(error_message, '') ||
                CASE WHEN error_message IS NULL OR error_message = '' THEN '' ELSE E'\n' END ||
                '[' || (attempts + 1)::text || '] ' || $2,
                2000
            ),
            status='failed'
        WHERE id=$1 AND status='pending' AND send_generation=$3
        """,
        event_id,
        error[:500],
        generation,
    )


async def claim_outbound(pool, event_id: int) -> int | None:
    """Reserve only the next send. Waiting for earlier HTTP calls must not use its lease."""
    return await pool.fetchval("""
        UPDATE outbound_events SET reserved_until=clock_timestamp() + interval '90 seconds',
            send_generation=send_generation+1
        WHERE id=$1 AND status='pending' AND attempts < 5
          AND (reserved_until IS NULL OR reserved_until <= now())
        RETURNING send_generation
    """, event_id)


async def get_pending_outbound(pool, limit: int = 20) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """
        SELECT *
        FROM outbound_events
        WHERE status='pending' AND attempts < 5
          AND (reserved_until IS NULL OR reserved_until <= now())
        ORDER BY created_at
        LIMIT $1
        """,
        limit,
    )
    return _rows_to_dicts(rows, object_fields=("reply_markup",))


async def get_conversation_state(pool, chat_id: int) -> dict[str, Any] | None:
    row = await pool.fetchrow("SELECT * FROM conversation_state WHERE chat_id=$1", chat_id)
    return _row_to_dict(row, object_fields=("collected_params",))


async def upsert_conversation_state(
    pool,
    chat_id: int,
    mode: str,
    step: str | None,
    collected_params: dict | None,
) -> dict[str, Any]:
    row = await pool.fetchrow(
        """
        INSERT INTO conversation_state (chat_id, mode, step, collected_params, updated_at)
        VALUES ($1, $2, $3, $4::jsonb, now())
        ON CONFLICT (chat_id) DO UPDATE
        SET mode=EXCLUDED.mode,
            step=EXCLUDED.step,
            collected_params=EXCLUDED.collected_params,
            updated_at=now()
        RETURNING *
        """,
        chat_id,
        mode,
        step,
        ensure_json_object(collected_params),
    )
    return _row_to_dict(row, object_fields=("collected_params",)) or {}


async def insert_chat_message(pool, chat_id: int, role: str, text: str, created_at: datetime | None = None) -> int:
    if created_at:
        return await pool.fetchval(
            "INSERT INTO chat_messages (chat_id, role, text, created_at) VALUES ($1, $2, $3, least($4, now())) RETURNING id",
            chat_id, role, text, created_at,
        )
    return await pool.fetchval(
        "INSERT INTO chat_messages (chat_id, role, text) VALUES ($1, $2, $3) RETURNING id",
        chat_id,
        role,
        text,
    )


async def get_dialogue(pool, chat_id: int, after_message_id: int = 0) -> list[dict[str, Any]]:
    """Everything that the client and the company wrote to each other after this message, oldest first.

    Notices about visits and reminders are sent outside the dialogue, so they come from the sent messages.
    """
    rows = await pool.fetch(
        """
        WITH said AS (
            SELECT id, role, text, created_at FROM chat_messages WHERE chat_id=$1 AND id > $2
        )
        SELECT role, text, created_at FROM (
            SELECT id, role, text, created_at FROM said
            UNION ALL
            SELECT 0, 'assistant', o.reply_text, o.created_at FROM outbound_events o
            WHERE o.chat_id=$1 AND o.bot_type='client' AND o.status IN ('pending', 'sent')
              AND o.created_at >= (SELECT min(created_at) FROM said)
              -- The dialogue keeps the text of a quote without its private link.
              AND coalesce(o.idempotency_key, '') NOT LIKE 'quote:%'
              AND NOT EXISTS (
                  SELECT FROM chat_messages m WHERE m.chat_id=$1 AND m.role='assistant' AND m.text=o.reply_text
                    AND m.created_at BETWEEN o.created_at - interval '15 minutes' AND o.created_at + interval '15 minutes')
        ) everything ORDER BY created_at, id
        """,
        chat_id,
        after_message_id,
    )
    return _rows_to_dicts(rows)


async def get_client_past(pool, chat_id: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The latest calculations and visits of this client, oldest first."""
    orders = await pool.fetch(
        "SELECT created_at, status, details_json, price, versions FROM orders WHERE chat_id=$1 ORDER BY created_at DESC LIMIT 8", chat_id)
    visits = await pool.fetch(
        "SELECT scheduled_time, status FROM measurements WHERE client_chat_id=$1 ORDER BY id DESC LIMIT 5", chat_id)
    return _rows_to_dicts(
        reversed(orders), object_fields=("details_json", "price"), array_fields=("versions",)), _rows_to_dicts(reversed(visits))


async def clear_chat_messages(pool, chat_id: int) -> None:
    await pool.execute("DELETE FROM chat_messages WHERE chat_id=$1", chat_id)


async def get_conversation_memory(pool, chat_id: int) -> dict[str, Any] | None:
    row = await pool.fetchrow("SELECT * FROM conversation_memory WHERE chat_id=$1", chat_id)
    return _row_to_dict(row, object_fields=("facts_json",))


async def upsert_conversation_memory(
    pool,
    chat_id: int,
    summary_text: str,
    facts_json: dict | None,
    summarized_until_message_id: int,
) -> dict[str, Any]:
    row = await pool.fetchrow(
        """
        INSERT INTO conversation_memory (
            chat_id,
            summary_text,
            facts_json,
            summarized_until_message_id,
            updated_at
        )
        VALUES ($1, $2, $3::jsonb, $4, now())
        ON CONFLICT (chat_id) DO UPDATE
        SET summary_text=EXCLUDED.summary_text,
            facts_json=EXCLUDED.facts_json,
            summarized_until_message_id=GREATEST(
                conversation_memory.summarized_until_message_id,
                EXCLUDED.summarized_until_message_id
            ),
            updated_at=now()
        RETURNING *
        """,
        chat_id,
        summary_text or "",
        ensure_json_object(facts_json),
        summarized_until_message_id,
    )
    return _row_to_dict(row, object_fields=("facts_json",)) or {}


async def delete_conversation_memory(pool, chat_id: int) -> None:
    await pool.execute("DELETE FROM conversation_memory WHERE chat_id=$1", chat_id)


async def get_chat_messages_after(
    pool,
    chat_id: int,
    after_message_id: int = 0,
    limit: int = 100,
) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """
        SELECT *
        FROM chat_messages
        WHERE chat_id=$1 AND id > $2
        ORDER BY id ASC
        LIMIT $3
        """,
        chat_id,
        after_message_id,
        limit,
    )
    return _rows_to_dicts(rows)


async def get_active_order_draft(pool, chat_id: int) -> dict[str, Any] | None:
    row = await pool.fetchrow(
        """
        SELECT *
        FROM order_drafts
        WHERE chat_id=$1 AND status IN ('collecting', 'confirming', 'rendering')
        ORDER BY updated_at DESC
        LIMIT 1
        """,
        chat_id,
    )
    return _row_to_dict(row, object_fields=("collected_params",))


# The order this conversation is about is the one it names, see mark_active_order_draft_rendered.
# _last_order_id: it can still be changed or cancelled, but a visit needs a new calculation first.
# Without this rule, a client who gave up his last order would have an older one, never mentioned, changed or cancelled.
_OF_THIS_CONVERSATION = """d.rendered_order_id = COALESCE(
    s.collected_params->>'_rendered_order_id', s.collected_params->>'_last_order_id')"""


async def get_rendered_order_draft(pool, chat_id: int) -> dict[str, Any] | None:
    row = await pool.fetchrow(
        f"""
        SELECT
            d.*,
            o.status AS order_status,
            o.details_json,
            o.render_paths,
            o.price
        FROM order_drafts d
        JOIN orders o ON o.request_id = d.rendered_order_id
        JOIN conversation_state s ON s.chat_id = d.chat_id
        WHERE d.chat_id=$1
          AND {_OF_THIS_CONVERSATION}
          AND d.status='rendered'
          AND d.rendered_order_id IS NOT NULL
          AND o.status NOT IN ('cancelled', 'completed')
        ORDER BY d.updated_at DESC
        LIMIT 1
        """,
        chat_id,
    )
    return _row_to_dict(
        row,
        object_fields=("collected_params", "details_json", "render_paths", "price"),
    )


async def upsert_order_draft(
    pool,
    chat_id: int,
    collected_params: dict | None,
    status: str = "collecting",
    request_id: str | None = None,
) -> dict[str, Any]:
    status = status if status in {"collecting", "confirming", "rendering"} else "collecting"
    row = await pool.fetchrow(
        """
        WITH current AS (
            SELECT request_id
            FROM order_drafts
            WHERE chat_id=$1 AND status IN ('collecting', 'confirming', 'rendering')
            ORDER BY updated_at DESC
            LIMIT 1
        ),
        updated AS (
            UPDATE order_drafts
            SET status=$2,
                collected_params=$3::jsonb,
                updated_at=now()
            WHERE request_id = (SELECT request_id FROM current)
            RETURNING *
        ),
        inserted AS (
            INSERT INTO order_drafts (request_id, chat_id, status, collected_params)
            SELECT $4, $1, $2, $3::jsonb
            WHERE NOT EXISTS (SELECT 1 FROM updated)
            RETURNING *
        )
        SELECT * FROM updated
        UNION ALL
        SELECT * FROM inserted
        LIMIT 1
        """,
        chat_id,
        status,
        ensure_json_object(collected_params),
        request_id or str(uuid4()),
    )
    return _row_to_dict(row, object_fields=("collected_params",)) or {}


async def abandon_current_order_draft(
    pool, chat_id: int, cancel_order: bool = True, keep_drawn: bool = False
) -> dict[str, Any] | None:
    """The client gives up what he is talking about now. ``keep_drawn``: only the partition that is not drawn yet."""
    rows = await pool.fetch(
        f"""
        UPDATE order_drafts u
        SET status='abandoned',
            updated_at=now()
        FROM order_drafts d
        LEFT JOIN conversation_state s ON s.chat_id = d.chat_id
        WHERE u.request_id = d.request_id
          AND d.chat_id=$1
          AND (d.status IN ('collecting', 'confirming', 'rendering')
               OR NOT $2 AND d.status='rendered' AND {_OF_THIS_CONVERSATION})
        RETURNING d.request_id, d.rendered_order_id
        """,
        chat_id,
        keep_drawn,
    )
    if not rows:
        return None
    drawn = [row["rendered_order_id"] for row in rows if row["rendered_order_id"]]
    if cancel_order and drawn:
        await pool.execute(
            """
            UPDATE orders
            SET status='cancelled',
                updated_at=now()
            WHERE request_id = ANY($1::text[])
              AND status = 'new'
            """,
            drawn,
        )
    return dict(rows[0])


async def abandon_stale_order_drafts(
    pool,
    *,
    max_age_hours: int = 24,
    rendering_max_age_minutes: int = 30,
) -> int:
    """Mark order_drafts stuck in non-terminal states as abandoned.

    Two distinct windows:
    - 'collecting' / 'confirming': abandoned clients (default 24h since last
      activity).
    - 'rendering': should be short-lived (5 min Blender timeout). If we still
      see one >30 min old, the render task crashed without clearing the
      status — the draft would otherwise sit there forever and block
      get_active_order_draft from picking up a fresh attempt for the same
      chat. Witnessed in the audit on 2026-05-08 (one chat was stuck in
      mode='rendering' for two days).
    """
    return await pool.fetchval(
        """
        WITH abandoned AS (
            UPDATE order_drafts
            SET status='abandoned', updated_at=now()
            WHERE (
                  status IN ('collecting', 'confirming')
                  AND updated_at < now() - ($1 || ' hours')::interval
              )
               OR (
                  status = 'rendering'
                  AND updated_at < now() - ($2 || ' minutes')::interval
              )
            RETURNING 1
        )
        SELECT COUNT(*)::int FROM abandoned
        """,
        str(max_age_hours),
        str(rendering_max_age_minutes),
    )


async def mark_active_order_draft_rendered(pool, chat_id: int, order_request_id: str) -> None:
    """The calculation is ready. The conversation names its order at once: what follows may fail."""
    await pool.execute(
        """
        UPDATE order_drafts
        SET status='rendered',
            rendered_order_id=$2,
            updated_at=now()
        WHERE request_id = (
            SELECT request_id
            FROM order_drafts
            WHERE chat_id=$1 AND status IN ('collecting', 'confirming', 'rendering')
            ORDER BY updated_at DESC
            LIMIT 1
        )
        """,
        chat_id,
        order_request_id,
    )
    await pool.execute(
        """
        INSERT INTO conversation_state (chat_id, collected_params)
        VALUES ($1, jsonb_build_object('_rendered_order_id', $2::text))
        ON CONFLICT (chat_id) DO UPDATE SET updated_at=now(),
            collected_params = (conversation_state.collected_params - '_another' - '_last_order_id' - '_talk_from') || EXCLUDED.collected_params
        """,
        chat_id,
        order_request_id,
    )


async def get_client_by_chat_id(pool, chat_id: int) -> dict[str, Any] | None:
    return _row_to_dict(await pool.fetchrow("SELECT * FROM clients WHERE chat_id=$1", chat_id))


async def set_client_language(pool, chat_id: int, language: str) -> None:
    await pool.execute("UPDATE clients SET language=$2, updated_at=now() WHERE chat_id=$1", chat_id, language)


async def create_client(pool, chat_id: int, first_name: str = "", username: str = "") -> dict[str, Any]:
    row = await pool.fetchrow(
        """
        INSERT INTO clients (chat_id, first_name, username)
        VALUES ($1, $2, $3)
        ON CONFLICT (chat_id) DO UPDATE
        SET first_name=COALESCE(NULLIF(EXCLUDED.first_name, ''), clients.first_name),
            username=COALESCE(NULLIF(EXCLUDED.username, ''), clients.username),
            updated_at=now()
        RETURNING *
        """,
        chat_id,
        first_name or "",
        username or "",
    )
    return dict(row)


async def update_client(pool, chat_id: int, **fields: Any) -> dict[str, Any]:
    allowed = {"first_name", "username", "name", "phone", "address"}
    updates = {key: value for key, value in fields.items() if key in allowed and value is not None}
    if not updates:
        existing = await get_client_by_chat_id(pool, chat_id)
        if existing:
            return existing
        return await create_client(pool, chat_id)
    set_sql = ", ".join(f"{key}=${idx}" for idx, key in enumerate(updates, start=2))
    values = list(updates.values())
    row = await pool.fetchrow(
        f"""
        UPDATE clients
        SET {set_sql}, updated_at=now()
        WHERE chat_id=$1
        RETURNING *
        """,
        chat_id,
        *values,
    )
    if row is None:
        await create_client(pool, chat_id)
        return await update_client(pool, chat_id, **fields)
    return dict(row)


async def list_clients(pool, search: str | None = None, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    if search:
        like = f"%{search}%"
        rows = await pool.fetch(
            """
            SELECT *
            FROM clients
            WHERE name ILIKE $1 OR first_name ILIKE $1 OR username ILIKE $1 OR phone ILIKE $1
            ORDER BY updated_at DESC
            LIMIT $2 OFFSET $3
            """,
            like,
            limit,
            offset,
        )
    else:
        rows = await pool.fetch(
            "SELECT * FROM clients ORDER BY updated_at DESC LIMIT $1 OFFSET $2",
            limit,
            offset,
        )
    return _rows_to_dicts(rows)


async def get_client_with_orders(pool, chat_id: int) -> dict[str, Any] | None:
    client = await get_client_by_chat_id(pool, chat_id)
    if not client:
        return None
    client["orders"] = await list_orders(pool, limit=100, offset=0, search=str(chat_id))
    return client


async def create_order(
    pool,
    request_id: str,
    chat_id: int,
    details_json: dict,
    render_paths: dict,
    price: dict,
) -> dict[str, Any]:
    row = await pool.fetchrow(
        """
        INSERT INTO orders (request_id, chat_id, details_json, render_paths, price)
        VALUES ($1, $2, $3::jsonb, $4::jsonb, $5::jsonb)
        RETURNING *
        """,
        request_id,
        chat_id,
        ensure_json_object(details_json),
        ensure_json_object(render_paths),
        ensure_json_object(price),
    )
    return _row_to_dict(row, object_fields=("details_json", "render_paths", "price")) or {}


async def revise_order(
    pool, request_id: str, details_json: dict, render_paths: dict, price: dict, change: str
) -> dict[str, Any] | None:
    """Put a changed design into the same order and keep the previous variant. None: the order is closed or in work.

    An order that the master has already agreed becomes new again, because it is about something else now.
    With a visit it stays as it is: the master comes to the same place and finds the new variant there.
    """
    row = await pool.fetchrow(
        """
        UPDATE orders SET
            versions = versions || jsonb_build_object(
                'at', now(), 'details', details_json, 'price', price, 'change', $5::text),
            details_json=$2::jsonb, render_paths=$3::jsonb, price=$4::jsonb, updated_at=now(),
            status=CASE WHEN status='scheduled' THEN status ELSE 'new' END
        WHERE request_id=$1 AND status IN ('new', 'scheduled', 'confirmed') RETURNING *
        """,
        request_id, ensure_json_object(details_json), ensure_json_object(render_paths), ensure_json_object(price), change,
    )
    return _row_to_dict(row, object_fields=("details_json", "render_paths", "price"), array_fields=("versions",))


async def get_order(pool, request_id: str) -> dict[str, Any] | None:
    return _row_to_dict(
        await pool.fetchrow("SELECT * FROM orders WHERE request_id=$1", request_id),
        object_fields=("details_json", "render_paths", "price"),
    )


async def list_orders(
    pool,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    search: str | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    values: list[Any] = []
    if status:
        values.append(status)
        clauses.append(f"status=${len(values)}")
    if search:
        values.append(f"%{search}%")
        idx = len(values)
        clauses.append(
            f"(request_id ILIKE ${idx} OR chat_id::text ILIKE ${idx} OR details_json::text ILIKE ${idx})"
        )
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    values.extend([limit, offset])
    rows = await pool.fetch(
        f"""
        SELECT *,
            (SELECT coalesce(nullif(c.name,''), nullif(c.first_name,''))
             FROM clients c WHERE c.chat_id=orders.chat_id) AS client_name,
            (SELECT m.status FROM measurements m WHERE m.order_request_id=orders.request_id
             AND m.client_chat_id=orders.chat_id ORDER BY m.id DESC LIMIT 1) AS visit_status,
            (SELECT m.scheduled_time FROM measurements m WHERE m.order_request_id=orders.request_id
             AND m.client_chat_id=orders.chat_id ORDER BY m.id DESC LIMIT 1) AS visit_time,
            EXISTS (SELECT FROM photo_jobs j WHERE j.request_id=orders.request_id
             AND j.status IN ('pending', 'rendering') AND j.created_at > now() - interval '1 day') AS drawing
        FROM orders
        {where}
        ORDER BY created_at DESC
        LIMIT ${len(values) - 1} OFFSET ${len(values)}
        """,
        *values,
    )
    return _rows_to_dicts(rows, object_fields=("details_json", "render_paths", "price"))


async def update_order_status(pool, request_id: str, status: str, note: str = "") -> dict[str, Any]:
    row = await pool.fetchrow(
        """
        UPDATE orders
        SET status=$2, manager_note=coalesce(nullif($3,''), manager_note), updated_at=now()
        WHERE request_id=$1
        RETURNING *
        """,
        request_id,
        status,
        note or "",
    )
    if row is None:
        raise ValueError(f"Order not found: {request_id}")
    return _row_to_dict(row, object_fields=("details_json", "render_paths", "price")) or {}


async def count_orders_by_status(pool) -> dict[str, int]:
    rows = await pool.fetch("SELECT status, count(*)::int AS count FROM orders GROUP BY status")
    return {row["status"]: row["count"] for row in rows}


async def create_measurement(
    pool,
    client_chat_id: int,
    scheduled_time,
    address: str,
    notes: str = "",
    calendar_event_id: str | None = None,
) -> dict[str, Any]:
    row = await pool.fetchrow(
        """
        INSERT INTO measurements (client_chat_id, scheduled_time, address, notes, calendar_event_id)
        VALUES ($1, $2, $3, $4, $5)
        RETURNING *
        """,
        client_chat_id,
        scheduled_time,
        address or "",
        notes or "",
        calendar_event_id,
    )
    return dict(row)


async def list_measurements(
    pool,
    upcoming_only: bool = True,
    limit: int = 50,
) -> list[dict[str, Any]]:
    if upcoming_only:
        rows = await pool.fetch(
            """
            SELECT *
            FROM measurements
            WHERE scheduled_time >= now()
            ORDER BY scheduled_time ASC
            LIMIT $1
            """,
            limit,
        )
    else:
        rows = await pool.fetch(
            "SELECT * FROM measurements ORDER BY scheduled_time DESC LIMIT $1",
            limit,
        )
    return _rows_to_dicts(rows)


async def confirm_measurement(pool, measurement_id: int) -> dict[str, Any]:
    row = await pool.fetchrow(
        """
        UPDATE measurements
        SET status='confirmed', updated_at=now()
        WHERE id=$1
        RETURNING *
        """,
        measurement_id,
    )
    if row is None:
        raise ValueError(f"Measurement not found: {measurement_id}")
    return dict(row)


async def get_measurements_for_client(pool, chat_id: int) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        "SELECT * FROM measurements WHERE client_chat_id=$1 ORDER BY scheduled_time DESC",
        chat_id,
    )
    return _rows_to_dicts(rows)


async def get_prices(pool) -> list[dict[str, Any]]:
    """Surcharges, services and the discount. What a partition itself costs is in `get_types`."""
    return _rows_to_dicts(
        await pool.fetch("SELECT * FROM prices WHERE category <> 'replaced' ORDER BY category, id"),
        object_fields=("metadata",),
    )


# Limits and sums leave the database as numbers of Python. Each type comes with its steps, from the smallest size to the largest.
_TYPES = """
    SELECT t.id, t.name, t.place, t.opening, t.form, t.measure, t.note, t.is_active, t.updated_at,
           coalesce(jsonb_agg(jsonb_build_object('up_to', s.up_to, 'per_item', s.per_item, 'per_sqm', s.per_sqm,
                                                 'sqm_included', s.sqm_included) ORDER BY s.up_to NULLS LAST)
                    FILTER (WHERE s.id IS NOT NULL), '[]') AS steps
    FROM partition_types t LEFT JOIN type_prices s ON s.type_id = t.id
    WHERE $1::text IS NULL OR t.id = $1 GROUP BY t.id ORDER BY t.id
"""


async def get_types(pool, type_id: str | None = None) -> list[dict[str, Any]]:
    """Types of partitions with the steps of their prices."""
    return [_type(row) for row in _rows_to_dicts(await pool.fetch(_TYPES, type_id), array_fields=("steps",))]


def _type(row: dict[str, Any]) -> dict[str, Any]:
    place, opening, form = (row.pop(key) for key in ("place", "opening", "form"))
    return {**row, "look": {"group": place, "opening": opening, **({"form": form} if form != "any" else {})},
            "steps": [{key: None if value is None else float(value) for key, value in step.items()} for step in row["steps"]]}


async def save_type(conn, item: dict[str, Any]) -> dict[str, Any]:
    """Write a type and all its steps. Needs a transaction: the steps are replaced as a whole."""
    look = item["look"]
    await conn.execute("DELETE FROM type_prices WHERE type_id=$1", item["id"])
    await conn.execute(
        """
        INSERT INTO partition_types (id, name, place, opening, form, measure, note) VALUES ($1, $2, $3, $4, $5, $6, $7)
        ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, opening = EXCLUDED.opening, form = EXCLUDED.form,
            measure = EXCLUDED.measure, note = EXCLUDED.note, updated_at = clock_timestamp()
        """,
        item["id"], item["name"], look["group"], look["opening"], look.get("form") or "any", item["measure"], item["note"],
    )
    await conn.executemany(
        """
        INSERT INTO type_prices (type_id, measure, up_to, per_item, per_sqm, sqm_included)
        VALUES ($1, $2, $3::text::numeric, $4::text::numeric, $5::text::numeric, $6::text::numeric)
        """,
        [(item["id"], item["measure"], *(None if step[key] is None else str(step[key])
                                         for key in ("up_to", "per_item", "per_sqm", "sqm_included"))) for step in item["steps"]],
    )
    return (await get_types(conn, item["id"]))[0]


async def update_price(pool, price_id: str, **fields: Any) -> dict[str, Any]:
    allowed = {"name", "category", "amount", "currency", "metadata"}
    updates = {key: value for key, value in fields.items() if key in allowed and value is not None}
    if not updates:
        row = await pool.fetchrow("SELECT * FROM prices WHERE id=$1", price_id)
        if row is None:
            raise ValueError(f"Price not found: {price_id}")
        return _row_to_dict(row, object_fields=("metadata",)) or {}
    values: list[Any] = []
    fragments: list[str] = []
    for key, value in updates.items():
        values.append(ensure_json_object(value) if key == "metadata" else value)
        cast = "::jsonb" if key == "metadata" else ""
        fragments.append(f"{key}=${len(values) + 1}{cast}")
    row = await pool.fetchrow(
        f"UPDATE prices SET {', '.join(fragments)}, updated_at=clock_timestamp() WHERE id=$1 RETURNING *",
        price_id,
        *values,
    )
    if row is None:
        raise ValueError(f"Price not found: {price_id}")
    return _row_to_dict(row, object_fields=("metadata",)) or {}


async def seed_default_prices(pool) -> None:
    from src.engine.pricing_cache import DEFAULT_PRICES

    for item in DEFAULT_PRICES.values():
        await pool.execute(
            """
            INSERT INTO prices (id, name, category, amount, currency, metadata, material_id)
            VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7)
            -- In a new database the migrations have written some rows before there were materials.
            ON CONFLICT (id) DO UPDATE SET material_id = EXCLUDED.material_id WHERE prices.material_id IS DISTINCT FROM EXCLUDED.material_id
            """,
            item["id"],
            item["name"],
            item["category"],
            item["amount"],
            item["currency"],
            _json(item.get("metadata")),
            item.get("material_id"),
        )


def canonicalize_material_key(kind: str, name: str) -> str:
    """Build the unique canonical_key for a material.

    `kind` is one of frame/glass/work_type, `name` is the master-facing label.
    Lower-cases the name and replaces non-letter/digit runs with `-`,
    matching the SQL backfill in migration 025.
    """
    import re

    slug = re.sub(r"[^a-zа-яё0-9]+", "-", name.strip().lower(), flags=re.UNICODE)
    slug = slug.strip("-") or "noname"
    return f"{kind.strip().lower()}:{slug}"


async def get_materials(
    pool, *, include_inactive: bool = False, kind: str | None = None
) -> list[dict[str, Any]]:
    where: list[str] = []
    args: list[Any] = []
    if not include_inactive:
        where.append("is_active = true")
    if kind:
        args.append(kind)
        where.append(f"kind = ${len(args)}")
    sql = "SELECT * FROM materials"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY kind, id"
    return _rows_to_dicts(
        await pool.fetch(sql, *args),
        object_fields=("metadata",),
        array_fields=("color",),
    )


async def search_materials(pool, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
    """Substring search by name/canonical_key. Used by the 'similar materials'
    suggestion when the master is about to add a new one."""
    if not query.strip():
        return []
    pattern = f"%{query.strip().lower()}%"
    return _rows_to_dicts(
        await pool.fetch(
            """
            SELECT * FROM materials
             WHERE lower(name) LIKE $1 OR canonical_key LIKE $1
             ORDER BY is_active DESC, kind, id
             LIMIT $2
            """,
            pattern,
            limit,
        ),
        object_fields=("metadata",),
        array_fields=("color",),
    )


async def get_material_by_canonical_key(pool, canonical_key: str) -> dict[str, Any] | None:
    row = await pool.fetchrow(
        "SELECT * FROM materials WHERE canonical_key=$1", canonical_key
    )
    return _row_to_dict(row, object_fields=("metadata",), array_fields=("color",))


async def set_material_active(
    pool,
    material_id: str,
    is_active: bool,
    *,
    actor_phone: str | None = None,
) -> dict[str, Any]:
    """Soft-toggle is_active and write to material_history.

    Returns the updated row. Raises ValueError if material doesn't exist.
    """
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                UPDATE materials
                   SET is_active = $2,
                       pending_codegen = pending_codegen AND NOT $2,
                       deactivated_at = CASE WHEN $2 THEN NULL ELSE now() END,
                       updated_at = now()
                 WHERE id = $1
             RETURNING *
                """,
                material_id,
                is_active,
            )
            if row is None:
                raise ValueError(f"Material not found: {material_id}")
            await conn.execute(
                """
                INSERT INTO material_history (material_id, action, actor_phone, payload)
                VALUES ($1, $2, $3, '{}'::jsonb)
                """,
                material_id,
                "restored" if is_active else "deactivated",
                actor_phone,
            )
    return _row_to_dict(row, object_fields=("metadata",), array_fields=("color",)) or {}


class OnSale(ValueError):
    """There is such a material on sale already."""


async def create_material_with_codegen(
    pool,
    *,
    kind: str,
    name: str,
    color: list[float] | None,
    roughness: float | None,
    price_modifier: float | None,
    metadata: dict[str, Any] | None,
    actor_phone: str | None,
    prices: dict[str, float | None] | None = None,
) -> dict[str, Any]:
    """Insert a new material from the master CMS together with its price rows.

    Behavior:
      - A row of the same name that is off sale comes back with what the owner has typed now, marked `_restored`.
        One that is on sale raises OnSale.
      - Otherwise INSERT with pending_codegen=true and queue a codegen_task.
    """
    from src.config import settings
    from src.engine.pricing_cache import material_prices
    price_modifier = 1.0 if price_modifier is None else price_modifier  # Old field: the cabinet sends prices instead.
    direct = bool(settings.waha_url and kind in {"frame", "glass"} and color and len(color) == 4)
    canonical_key = canonicalize_material_key(kind, name)
    async with pool.acquire() as conn:
        async with conn.transaction():
            existing = await conn.fetchrow(
                "SELECT * FROM materials WHERE canonical_key=$1 FOR UPDATE",
                canonical_key,
            )
            if existing is not None:
                if existing["is_active"] and not existing["pending_codegen"]:
                    raise OnSale(f"«{existing['name']}» уже есть в списке. Измените его или введите другое название.")
                await conn.execute("""UPDATE materials SET is_active = true, pending_codegen = false, deactivated_at = NULL
                                      WHERE id = $1""", existing["id"])
                result = await update_material(
                    conn, existing["id"], name=name, color=color, roughness=roughness,
                    look=(metadata or {}).get("look"), actor_phone=actor_phone, action="restored")
                rows = material_prices(result, **(prices or {}))
                await _add_prices(conn, rows, actor_phone)
                await _set_prices(conn, rows, prices or {}, actor_phone)
                return {**result, "_restored": True}

            new_id = f"{kind}_{uuid4().hex[:8]}"
            row = await conn.fetchrow(
                """
                INSERT INTO materials
                    (id, kind, name, color, roughness, metadata, price_modifier,
                     canonical_key, is_active, pending_codegen, created_via)
                VALUES ($1, $2, $3, $4::jsonb, $5, $6::jsonb, $7,
                        $8, true, $9, 'cms_master')
            RETURNING *
                """,
                new_id,
                kind,
                name,
                _json(color),
                roughness,
                _json(metadata or {}),
                price_modifier,
                canonical_key,
                not direct,
            )
            await conn.execute(
                """
                INSERT INTO material_history (material_id, action, actor_phone, payload)
                VALUES ($1, 'created', $2, $3::jsonb)
                """,
                new_id,
                actor_phone,
                _json({
                    "kind": kind,
                    "name": name,
                    "color": color,
                    "roughness": roughness,
                    "price_modifier": price_modifier,
                }),
            )
            if not direct:
                await conn.execute(
                    """
                    INSERT INTO codegen_tasks (kind, material_id, spec, actor_phone, status)
                    VALUES ('add_material', $1, $2::jsonb, $3, 'pending')
                    """,
                    new_id,
                    _json({
                        "material_kind": kind,
                        "name": name,
                        "color": color,
                        "roughness": roughness,
                        "price_modifier": price_modifier,
                        "metadata": metadata or {},
                    }),
                    actor_phone,
                )
            result = _row_to_dict(row, object_fields=("metadata",), array_fields=("color",)) or {}
            result["_restored"] = False
            await _add_prices(conn, material_prices(result, **(prices or {})), actor_phone)
            return result


async def _add_prices(conn, rows: list[dict[str, Any]], actor_phone: str | None) -> None:
    """Price rows that a material needs. Existing ones keep their amounts."""
    for item in rows:
        row = await conn.fetchrow(
            """
            INSERT INTO prices (id, name, category, amount, currency, metadata, material_id)
            VALUES ($1, $2, $3, $4::text::numeric, $5, $6::jsonb, $7)
            ON CONFLICT (id) DO NOTHING RETURNING *
            """,
            item["id"], item["name"], item["category"], str(item["amount"]), item["currency"], item["metadata"], item["material_id"],
        )
        if row and not item["metadata"].get("unset"):
            await conn.execute(
                """
                INSERT INTO price_history (price_id, name, old_amount, new_amount, currency, actor, price_version)
                VALUES ($1, $2, NULL, $3, $4, $5, $6)
                """,
                row["id"], row["name"], row["amount"], row["currency"], actor_phone, row["updated_at"],
            )


async def _set_prices(conn, rows: list[dict[str, Any]], typed: dict[str, float | None], actor_phone: str | None) -> None:
    """New amounts of a material that comes back. An empty field keeps the old price."""
    for item in rows:
        if typed.get(item["metadata"].get("scope", "percent")) is None:
            continue
        old = await conn.fetchrow("SELECT * FROM prices WHERE id=$1 FOR UPDATE", item["id"])
        unset = bool(ensure_json_object(old["metadata"]).get("unset"))
        row = await conn.fetchrow(
            """UPDATE prices SET amount=$2::text::numeric, metadata = metadata - 'unset', updated_at=clock_timestamp()
               WHERE id=$1 RETURNING *""", item["id"], str(item["amount"]))
        if unset or row["amount"] != old["amount"]:
            await conn.execute(
                """
                INSERT INTO price_history (price_id, name, old_amount, new_amount, currency, actor, price_version)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                """,
                row["id"], row["name"], None if unset else old["amount"], row["amount"], row["currency"], actor_phone,
                row["updated_at"],
            )


async def list_codegen_tasks(
    pool, *, status: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM codegen_tasks"
    args: list[Any] = []
    if status:
        args.append(status)
        sql += f" WHERE status=${len(args)}"
    args.append(limit)
    sql += f" ORDER BY created_at DESC LIMIT ${len(args)}"
    return _rows_to_dicts(await pool.fetch(sql, *args), object_fields=("spec",))


async def mark_codegen_task(
    pool,
    task_id: int,
    *,
    status: str,
    prompt_text: str | None = None,
    commit_sha: str | None = None,
) -> dict[str, Any] | None:
    valid = {"pending", "prompt_issued", "merged", "cancelled"}
    if status not in valid:
        raise ValueError(f"Invalid codegen task status: {status}")
    fragments = ["status = $2"]
    args: list[Any] = [task_id, status]
    if prompt_text is not None:
        args.append(prompt_text)
        fragments.append(f"prompt_text = ${len(args)}")
    if status == "prompt_issued":
        fragments.append("issued_at = now()")
    if commit_sha is not None:
        args.append(commit_sha)
        fragments.append(f"commit_sha = ${len(args)}")
    if status in {"merged", "cancelled"}:
        fragments.append("resolved_at = now()")
    sql = f"UPDATE codegen_tasks SET {', '.join(fragments)} WHERE id=$1 RETURNING *"
    row = await pool.fetchrow(sql, *args)
    return _row_to_dict(row, object_fields=("spec",))


async def update_material(
    pool, material_id: str, *, look: str | None = None, actor_phone: str | None = None, action: str = "edited", **fields: Any,
) -> dict[str, Any]:
    allowed = {"kind", "name", "color", "roughness", "metadata", "price_modifier"}
    updates = {key: value for key, value in fields.items() if key in allowed and value is not None}
    old = _row_to_dict(await pool.fetchrow("SELECT * FROM materials WHERE id=$1", material_id),
                       object_fields=("metadata",), array_fields=("color",))
    if not old:
        raise ValueError(f"Material not found: {material_id}")
    if look:
        updates["metadata"] = {**(updates.get("metadata") or old["metadata"]), "look": look}
    if updates.get("name"):
        updates["canonical_key"] = canonicalize_material_key(updates.get("kind") or old["kind"], updates["name"])
    updates = {key: value for key, value in updates.items() if value != old.get(key)}
    if not updates and action == "edited":
        return old
    values = [ensure_json_object(value) if key == "metadata" else ensure_json_array(value) if key == "color" else value
              for key, value in updates.items()]
    fragments = [f"{key}=${number}{'::jsonb' if key in ('color', 'metadata') else ''}" for number, key in enumerate(updates, 2)]
    row = await pool.fetchrow(
        f"UPDATE materials SET {', '.join([*fragments, 'updated_at=now()'])} WHERE id=$1 RETURNING *", material_id, *values)
    result = _row_to_dict(row, object_fields=("metadata",), array_fields=("color",)) or {}
    await pool.execute(
        "INSERT INTO material_history (material_id, action, actor_phone, payload) VALUES ($1, $2, $3, $4::jsonb)",
        material_id, action, actor_phone,
        _json({key: {"old": old.get(key), "new": value} for key, value in updates.items() if key != "canonical_key"}))
    if "name" in updates:
        from src.engine.pricing_cache import material_prices
        for item in material_prices(result):
            await pool.execute("UPDATE prices SET name=$2 WHERE id=$1 OR id LIKE $1 || '@%'", item["id"], item["name"])
        if result["kind"] == "glass":  # The works in the gallery keep the glass by its name.
            await pool.execute("UPDATE gallery_works SET glass_type=$2 WHERE lower(glass_type)=lower($1)", old["name"], result["name"])
    return result


async def seed_default_materials(pool) -> None:
    from src.utils.config_manager import config

    for kind, db_kind in (("frame_colors", "frame"), ("glass_types", "glass")):
        for material_id, data in config.get_all_materials(kind).items():
            price_modifier = 1.0
            if db_kind == "frame" and str(material_id) not in {"1", "3"}:
                price_modifier = 1.04
            name = data.get("name", material_id)
            await pool.execute(
                """
                INSERT INTO materials
                    (id, kind, name, color, roughness, metadata, price_modifier,
                     canonical_key, is_active, pending_codegen, created_via)
                VALUES ($1, $2, $3, $4::jsonb, $5, $6::jsonb, $7,
                        $8, true, false, 'seed')
                ON CONFLICT (id) DO NOTHING
                """,
                f"{db_kind}_{material_id}",
                db_kind,
                name,
                _json(data.get("color")),
                data.get("roughness"),
                _json({"source_id": material_id}),
                price_modifier,
                canonicalize_material_key(db_kind, name),
            )


async def get_dashboard_stats(pool, days: int = 30) -> dict[str, Any]:
    from src.config import settings
    row = await pool.fetchrow(
        """
        SELECT
            count(*)::int AS total_orders,
            COALESCE(sum((price->>'total_price')::numeric), 0)::float AS total_revenue,
            count(*) FILTER (WHERE (created_at AT TIME ZONE $2)::date = (now() AT TIME ZONE $2)::date)::int AS orders_today
        FROM orders
        WHERE created_at >= now() - ($1 * interval '1 day')
        """,
        days, settings.timezone,
    )
    pending_measurements = await pool.fetchval(
        "SELECT count(*)::int FROM measurements WHERE status IN ('scheduled', 'confirmed')"
    )
    stats = dict(row) if row else {"total_orders": 0, "total_revenue": 0.0, "orders_today": 0}
    stats["pending_measurements"] = pending_measurements or 0
    return stats

async def create_gallery_work(
    pool,
    partition_type: str,
    glass_type: str | None,
    matting: str | None,
    title: str,
    notes: str,
    created_by_chat_id: int | None,
    shape: str | None = None,
    object_type: str = "",
    is_published: bool = True,
    place: str | None = None,
) -> dict[str, Any]:
    work_id = uuid4().hex
    row = await pool.fetchrow(
        """
        INSERT INTO gallery_works (id, partition_type, glass_type, matting, title, notes, created_by_chat_id, shape, object_type, is_published, place)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
        RETURNING *
        """,
        work_id,
        partition_type,
        glass_type,
        matting,
        title,
        notes,
        created_by_chat_id,
        shape,
        object_type,
        is_published,
        place,
    )
    return dict(row)

async def list_gallery_works(
    pool,
    partition_type: str | None = None,
    shape: str | None = None,
    published_only: bool = False,
) -> list[dict[str, Any]]:
    where_clauses = []
    args = []
    if partition_type:
        args.append(partition_type)
        where_clauses.append(f"w.partition_type = ${len(args)}")
    if shape:
        args.append(shape)
        where_clauses.append(f"w.shape = ${len(args)}")
    if published_only:
        where_clauses.append("w.is_published = true")
    
    where_sql = ""
    if where_clauses:
        where_sql = "WHERE " + " AND ".join(where_clauses)
    
    query = f"""
        SELECT w.*,
               count(p.id)::int as photo_count,
               (array_agg(p.id ORDER BY p.sort_order, p.id))[1] as cover_id
        FROM gallery_works w
        LEFT JOIN gallery_photos p ON p.work_id = w.id
        {where_sql}
        GROUP BY w.id
        ORDER BY w.created_at DESC
    """
    rows = await pool.fetch(query, *args)
    return [dict(row) for row in rows]

async def get_gallery_work(pool, work_id: str) -> dict[str, Any] | None:
    work_row = await pool.fetchrow("SELECT * FROM gallery_works WHERE id=$1", work_id)
    if not work_row:
        return None
    work = dict(work_row)
    photo_rows = await pool.fetch(
        "SELECT * FROM gallery_photos WHERE work_id=$1 ORDER BY sort_order, id", work_id
    )
    work["photos"] = [dict(row) for row in photo_rows]
    return work

async def update_gallery_work(pool, work_id: str, **fields: Any) -> dict[str, Any]:
    allowed = {"title", "notes", "object_type", "partition_type", "shape", "glass_type", "matting", "is_published", "place"}
    updates = {k: v for k, v in fields.items() if k in allowed and (v is not None or k in {"shape", "glass_type", "matting", "place"})}
    if not updates:
        existing = await pool.fetchrow("SELECT * FROM gallery_works WHERE id=$1", work_id)
        if not existing:
            raise ValueError(f"Gallery work not found: {work_id}")
        return dict(existing)
    
    set_sql = ", ".join(f"{key}=${idx}" for idx, key in enumerate(updates, start=2))
    values = list(updates.values())
    row = await pool.fetchrow(
        f"""
        UPDATE gallery_works
        SET {set_sql}, updated_at=now()
        WHERE id=$1
        RETURNING *
        """,
        work_id,
        *values,
    )
    if not row:
        raise ValueError(f"Gallery work not found: {work_id}")
    return dict(row)

async def set_gallery_cover(pool, work_id: str, photo_id: str) -> None:
    """Keep one ordering for the cabinet, portal and WhatsApp."""
    async with pool.acquire() as conn, conn.transaction():
        await conn.fetchval("SELECT id FROM gallery_works WHERE id=$1 FOR UPDATE", work_id)
        ids = await conn.fetch("""
            SELECT id FROM gallery_photos WHERE work_id=$1
            ORDER BY (id=$2) DESC, sort_order, id FOR UPDATE
        """, work_id, photo_id)
        if not ids or ids[0]["id"] != photo_id:
            raise ValueError("Фотография не найдена в этой работе.")
        await conn.executemany("UPDATE gallery_photos SET sort_order=$2 WHERE id=$1",
                               [(row["id"], i) for i, row in enumerate(ids)])
        await conn.execute("UPDATE gallery_works SET updated_at=now() WHERE id=$1", work_id)


async def delete_gallery_work(pool, work_id: str) -> list[dict[str, Any]]:
    # fetch photos to return so caller can unlink files
    photos = await list_photos_for_work(pool, work_id)
    row = await pool.fetchrow("DELETE FROM gallery_works WHERE id=$1 RETURNING id", work_id)
    if not row:
        raise ValueError(f"Gallery work not found: {work_id}")
    return photos

async def add_gallery_photo(
    pool,
    work_id: str,
    file_path: str,
    sort_order: int,
    width: int | None,
    height: int | None,
    size_bytes: int | None,
) -> dict[str, Any]:
    photo_id = uuid4().hex
    row = await pool.fetchrow(
        """
        INSERT INTO gallery_photos (id, work_id, file_path, sort_order, width, height, size_bytes)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        RETURNING *
        """,
        photo_id,
        work_id,
        file_path,
        sort_order,
        width,
        height,
        size_bytes,
    )
    return dict(row)

async def list_photos_for_work(pool, work_id: str) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        "SELECT * FROM gallery_photos WHERE work_id=$1 ORDER BY sort_order, id", work_id
    )
    return [dict(row) for row in rows]

async def get_gallery_photo(pool, photo_id: str) -> dict[str, Any] | None:
    row = await pool.fetchrow("SELECT * FROM gallery_photos WHERE id=$1", photo_id)
    return dict(row) if row else None

async def delete_gallery_photo(pool, photo_id: str) -> dict[str, Any] | None:
    row = await pool.fetchrow("DELETE FROM gallery_photos WHERE id=$1 RETURNING *", photo_id)
    return dict(row) if row else None

async def pick_random_gallery_works(
    pool,
    partition_type: str,
    shape: str | None = None,
    limit: int = 3,
    bathroom: bool = False,
) -> list[dict[str, Any]]:
    args: list[Any] = [partition_type, limit, bathroom]
    extra_where = ""
    if shape:
        args.append(shape)
        extra_where = " AND w.shape = $4"
    query = f"""
        SELECT w.*
        FROM gallery_works w
        WHERE w.partition_type = $1{extra_where}
          AND w.is_published = true
          AND (w.place IS NOT DISTINCT FROM 'bathroom') = $3
          AND EXISTS (SELECT 1 FROM gallery_photos p WHERE p.work_id = w.id)
        ORDER BY random()
        LIMIT $2
    """
    rows = await pool.fetch(query, *args)
    works = [dict(row) for row in rows]
    if not works:
        return works
    
    work_ids = [w["id"] for w in works]
    photos_query = "SELECT * FROM gallery_photos WHERE work_id = ANY($1) ORDER BY sort_order, id"
    photo_rows = await pool.fetch(photos_query, work_ids)
    
    photos_by_work = {work_id: [] for work_id in work_ids}
    for pr in photo_rows:
        photos_by_work[pr["work_id"]].append(dict(pr))
        
    for w in works:
        w["photos"] = photos_by_work[w["id"]]
        
    return works


async def get_manager(pool, phone_e164: str) -> dict[str, Any] | None:
    row = await pool.fetchrow("SELECT * FROM managers WHERE phone_e164=$1", phone_e164)
    return dict(row) if row else None


async def upsert_manager(pool, phone_e164: str, name: str | None = None, is_active: bool = True) -> None:
    await pool.execute(
        """
        INSERT INTO managers (phone_e164, name, is_active)
        VALUES ($1, $2, $3)
        ON CONFLICT (phone_e164) DO UPDATE
        SET name=COALESCE(EXCLUDED.name, managers.name),
            is_active=EXCLUDED.is_active
        """,
        phone_e164,
        name,
        is_active,
    )


async def store_otp(pool, phone_e164: str, code_hash: str, expires_at: datetime) -> None:
    await pool.execute(
        """
        INSERT INTO auth_otps (phone_e164, code_hash, expires_at, attempts)
        VALUES ($1, $2, $3, 0)
        ON CONFLICT (phone_e164) DO UPDATE
        SET code_hash=EXCLUDED.code_hash,
            expires_at=EXCLUDED.expires_at,
            attempts=0,
            created_at=now()
        """,
        phone_e164,
        code_hash,
        expires_at,
    )


async def get_otp(pool, phone_e164: str) -> dict[str, Any] | None:
    row = await pool.fetchrow("SELECT * FROM auth_otps WHERE phone_e164=$1", phone_e164)
    return dict(row) if row else None


async def increment_otp_attempts(pool, phone_e164: str) -> int:
    return await pool.fetchval(
        "UPDATE auth_otps SET attempts = attempts + 1 WHERE phone_e164=$1 RETURNING attempts",
        phone_e164,
    )


async def delete_otp(pool, phone_e164: str) -> None:
    await pool.execute("DELETE FROM auth_otps WHERE phone_e164=$1", phone_e164)


async def get_otp_rate_limit(pool, phone_e164: str) -> dict[str, Any] | None:
    row = await pool.fetchrow("SELECT * FROM auth_otp_rate_limit WHERE phone_e164=$1", phone_e164)
    return dict(row) if row else None


async def update_otp_rate_limit(pool, phone_e164: str, send_count_1h: int) -> None:
    await pool.execute(
        """
        INSERT INTO auth_otp_rate_limit (phone_e164, last_sent_at, send_count_1h)
        VALUES ($1, now(), $2)
        ON CONFLICT (phone_e164) DO UPDATE
        SET last_sent_at=now(),
            send_count_1h=EXCLUDED.send_count_1h
        """,
        phone_e164,
        send_count_1h,
    )
