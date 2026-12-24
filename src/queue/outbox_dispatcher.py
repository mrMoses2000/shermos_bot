"""Retry loop for pending WhatsApp outbound events."""

from __future__ import annotations

import asyncio

from src.bot.errors import PermanentSendError
from src.bot.whatsapp_sender import manager_whatsapp_sender, whatsapp_sender
from src.config import settings
from src.db import postgres
from src.llm.translate import in_client_language
from src.utils.logger import setup_logger
from src.utils.metrics import outbound_events_total

logger = setup_logger(__name__)


async def dispatch_once(pg_pool) -> int:
    events = await postgres.get_pending_outbound(pg_pool, limit=20)
    sent = 0
    for event in events:
        channel = event.get("channel") or "whatsapp"
        if channel == "whatsapp" and event.get("external_message_id"):
            await postgres.mark_outbound_sent(
                pg_pool,
                int(event["id"]),
                external_message_id=str(event["external_message_id"]), generation=event.get("send_generation", 0),
            )
            continue
        if channel != "whatsapp":
            # Telegram events are no longer dispatched — mark as dead
            await postgres.mark_outbound_dead(pg_pool, int(event["id"]), "telegram_decommissioned", generation=event.get("send_generation", 0))
            outbound_events_total.labels(channel=channel, status="dead").inc()
            continue
        text = event.get("reply_text") or " "
        if settings.waha_url and event.get("bot_type") != "manager":
            # Before the claim, because the lease is short.
            text = event.get("sent_text") or await in_client_language(pg_pool, event["chat_id"], text)
        generation = await postgres.claim_outbound(pg_pool, int(event["id"]))
        if generation is None:
            continue
        if settings.waha_url:
            from src.engine.visit_decisions import obsolete_notice
            if await obsolete_notice(pg_pool, event.get("idempotency_key")):
                await postgres.mark_outbound_dead(pg_pool, int(event["id"]), "visit_changed", generation=generation)
                continue
        active_sender = manager_whatsapp_sender if event.get("bot_type") == "manager" else whatsapp_sender
        token = ""
        chat_id = event.get("external_chat_id") or event["chat_id"]
        try:
            msg_id = await active_sender.send_message(
                token,
                chat_id,
                text,
                reply_markup=event.get("reply_markup"),
                idempotency_key=event.get("idempotency_key"),
            )
            await postgres.mark_outbound_sent(
                pg_pool,
                int(event["id"]),
                external_message_id=str(msg_id) if msg_id is not None else None, generation=generation,
            )
            outbound_events_total.labels(channel=channel, status="sent").inc()
            sent += 1
            if text != (event.get("reply_text") or " ") and not event.get("sent_text"):
                await postgres.keep_translation(pg_pool, int(event["id"]), text)
        except PermanentSendError as exc:
            await postgres.mark_outbound_dead(pg_pool, int(event["id"]), str(exc), generation=generation)
            outbound_events_total.labels(channel=channel, status="dead").inc()
            logger.info("outbox_send_permanent_fail", extra={"event_id": event.get("id"), "error": str(exc)})
        except Exception as exc:
            await postgres.mark_outbound_failed(pg_pool, int(event["id"]), str(exc), generation=generation)
            outbound_events_total.labels(channel=channel, status="failed").inc()
            logger.warning("outbox_send_failed", extra={"event_id": event.get("id"), "error": str(exc)})
    return sent


async def run_outbox_dispatcher(pg_pool, interval: int = 2) -> None:
    # Direct senders reserve their row first (see send_and_record), so a fresh row is always free to send.
    while True:
        if settings.waha_url:
            from src.engine.visit_alerts import escalate
            try:
                await escalate(pg_pool)
            except Exception:
                logger.exception("visit_alert_escalation_failed")
        try:
            await dispatch_once(pg_pool)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("outbox_dispatcher_error", extra={"error": str(exc)})
        await asyncio.sleep(interval)
