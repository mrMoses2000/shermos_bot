"""Main Redis worker pipeline for client and manager bots."""

from __future__ import annotations

import asyncio
import json
import re
import time

import aiohttp
from typing import Any

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from src.bot.keyboards import gallery_offer_keyboard, manager_measurement_keyboard, open_mini_app_keyboard, rate_render_keyboard
from pathlib import Path
from src.bot.transcribe import TranscriptionError, extract_voice_file_id, transcribe_voice
from src.bot.whatsapp_sender import WhatsAppSender, manager_whatsapp_sender, whatsapp_sender
from src.bot.sender_common import send_and_record
from src.bot.whatsapp_ingress import as_client_key, staff_mode
from src.config import settings
from src.engine import order_stages, photo_jobs, voice
from src.chats import mode as chats_mode
from src.projects import mode as project_mode
from src.engine.business import price_label, product_name, quote_text
from src.engine.plain_words import ask_missing, may_agree, may_mean_yes, wants_visit
from src.db import postgres
from src.db.redis_client import RedisClient
from src.llm.actions_applier import apply_actions, gives_up_second
from src.llm.actions_parser import FALLBACK, parse_actions
from src.llm.conversation_memory import refresh_conversation_memory_if_needed
from src.llm.dialogue import past, pause_note, quoted, with_quote, without_quote
from src.llm.executor import call_llm
from src.llm.health_check import run_gemini_health_check
from src.llm.hear import ATTEMPTS as HEAR_ATTEMPTS, SECONDS as HEAR_SECONDS
from src.llm.look import LONGEST as LONGEST_LOOK
from src.llm.prompt_builder import build_prompt, whatsapp_rules
from src.llm.quota import OutOfQuota, clock, later, tell_owners_of_client, until
from src.llm.translate import CODE as LANGUAGE, in_client_language
from src.models import Job
from src.queue.outbox_dispatcher import run_outbox_dispatcher
from src.utils.logger import setup_logger
from src.utils.metrics import worker_jobs_in_flight

logger = setup_logger(__name__)

CLIENT_QUEUE = "queue:incoming"
CLIENT_PROCESSING_QUEUE = "queue:processing:client"
CLIENT_DELAYED_QUEUE = "queue:delayed:incoming"
# A colleague who tries the bot as a client becomes a master again by the next day.
AS_CLIENT_SECONDS = 12 * 3600
MANAGER_QUEUE = "queue:manager"
MANAGER_PROCESSING_QUEUE = "queue:processing:manager"
# Reading a client's picture comes on top of the usual answer. An unreadable answer is asked for twice.
# The answer is thought over again while the client keeps writing, but only during the first seconds.
RETHINK_SECONDS = 60
CLIENT_LOCK_TTL_SECONDS = (
    max(360, 2 * settings.llm_timeout_seconds + 240) + RETHINK_SECONDS + 2 * LONGEST_LOOK
    + 2 * HEAR_ATTEMPTS * HEAR_SECONDS)
# So many clients get their answers side by side. The rest wait for their turn.
CLIENT_LOOPS = 3


def _lock_retry_delay(attempt: int) -> int:
    return min(2 ** min(max(attempt, 0), 4), 15)


async def _schedule_locked_client_job(redis_client: RedisClient, job: Job) -> None:
    if job.attempt >= 24:
        logger.error("client_job_lock_still_busy", extra={"update_id": job.update_id})
    next_job = job.model_copy(update={"attempt": min(24, job.attempt + 1)})
    delay = _lock_retry_delay(job.attempt)
    await redis_client.schedule_job(CLIENT_DELAYED_QUEUE, next_job, delay)
    logger.info(
        "client_job_delayed_by_lock",
        extra={
            "chat_id": job.chat_id,
            "update_id": job.update_id,
            "attempt": job.attempt,
            "delay_seconds": delay,
        },
    )


async def _hold(job: Job, spoken: str, limit: OutOfQuota, pg_pool, redis_client: RedisClient, sender: WhatsAppSender) -> None:
    """Nobody can think of an answer now. Keep the message until the limit is back and say so once."""
    at = until(limit.seconds)
    # Everybody returns at the same moment, but one client's messages stay in their order.
    await redis_client.schedule_job(CLIENT_DELAYED_QUEUE, job.model_copy(update={"held": True}), limit.seconds + 60)
    logger.warning("client_job_held_by_limit", extra={"chat_id": job.chat_id, "update_id": job.update_id, "seconds": round(limit.seconds)})
    told, lasts = f"quota_told:{job.chat_id}", round(limit.seconds) + 600
    before = float(await redis_client.get_cached(told) or 0)  # The hour that he was told last.
    if before and time.time() < before + 3 * 3600:
        await redis_client.set_cached(told, str(before), lasts)  # The wait may go on in many short steps.
        return
    await redis_client.set_cached(told, str(at.timestamp()), lasts)
    client = await postgres.get_client_by_chat_id(pg_pool, job.chat_id) or {}
    words = later(at, client.get("language") or "ru")
    await send_and_record(pg_pool, sender, "", job.chat_id, words, sent_text=words)
    await postgres.insert_chat_message(pg_pool, job.chat_id, "assistant", words)  # The later answer has to know of it.
    await tell_owners_of_client(pg_pool, job.chat_id, spoken, at)


async def _load_available_slots(pg_pool) -> dict[str, list[str]]:
    """Load the free time of every day that a client can book."""
    from src.engine.measurement_service import MAX_DAYS_AHEAD, get_available_slots

    tz = ZoneInfo(settings.timezone)
    today = datetime.now(tz).date()
    slots = {}
    for i in range(MAX_DAYS_AHEAD):
        day = today + timedelta(days=i)
        date_str = day.strftime("%Y-%m-%d")
        try:
            day_slots = await get_available_slots(pg_pool, date_str, settings.timezone)
            slots[date_str] = day_slots
        except Exception as exc:
            # Without the day the model says nothing about it. An empty list would mean «всё занято».
            logger.warning("slots_not_loaded", extra={"date": date_str, "error": str(exc)})
    return slots


async def _load_pending_reschedule(pg_pool, chat_id: int) -> dict[str, Any] | None:
    """Load pending reschedule info for a client, if any active measurement has a pending proposal."""
    try:
        from src.engine.measurement_service import get_active_measurement_for_chat
        active_meas = await get_active_measurement_for_chat(pg_pool, chat_id)
        if active_meas and active_meas.get("pending_reschedule_at"):
            return {
                "proposed_at": active_meas["pending_reschedule_at"],
                "reason": active_meas.get("pending_reschedule_reason") or "",
                "measurement_id": active_meas["id"],
                "current_scheduled": active_meas["scheduled_time"],
            }
    except Exception as exc:
        logger.warning("pending_reschedule_load_failed", extra={"chat_id": chat_id, "error": str(exc)})
    return None


async def _refresh_memory_best_effort(pg_pool, chat_id: int) -> None:
    try:
        await refresh_conversation_memory_if_needed(pg_pool, chat_id)
    except Exception as exc:
        logger.warning("conversation_memory_refresh_failed", extra={"chat_id": chat_id, "error": str(exc)})


async def _get_memory_best_effort(pg_pool, chat_id: int) -> dict[str, Any] | None:
    try:
        return await postgres.get_conversation_memory(pg_pool, chat_id)
    except Exception as exc:
        logger.warning("conversation_memory_load_failed", extra={"chat_id": chat_id, "error": str(exc)})
        return None


def _start_render_progress_watchdog(
    parsed_actions,
    pg_pool,
    sender: WhatsAppSender,
    chat_id: int,
    settings,
) -> "asyncio.Task[None] | None":
    """If the LLM asked for a render, schedule an interim message.

    Returns the task so the caller can cancel it once apply_actions is
    done. Returns None if no render is pending or if the feature is
    disabled (`render_progress_notify_after_seconds <= 0`).
    """
    actions = getattr(parsed_actions, "actions", None) or {}
    if not actions.get("render_partition"):
        return None
    delay = getattr(settings, "render_progress_notify_after_seconds", 0)
    if not delay or delay <= 0:
        return None

    async def _notify_after_delay():
        try:
            await asyncio.sleep(delay)
            await send_and_record(
                pg_pool,
                sender,
                "",
                chat_id,
                "Ещё считаю, осталось совсем немного. Пришлю сюда, как будет готово.",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # best-effort, must never break the main flow
            logger.warning(
                "render_progress_notify_failed",
                extra={"chat_id": chat_id, "error": str(exc)},
            )

    return asyncio.create_task(_notify_after_delay())


def _telegram_user(job: Job) -> tuple[str, str]:
    message = job.raw_update.get("message") or {}
    user = message.get("from") or {}
    return user.get("first_name", ""), user.get("username", "")


CLIENT_GREETING = (
    "Здравствуйте! 👋\n"
    "Я менеджер компании <b>«Мир Стекла»</b> — помогу подобрать "
    "стеклянную перегородку под ваше помещение.\n\n"
    "<b>Чем я могу быть полезен:</b>\n"
    "• общаюсь на <b>русском, кыргызском и английском</b> — пишите как удобно;\n"
    "• принимаю как <b>текстовые, так и голосовые</b> сообщения;\n"
    "• помогу выбрать форму (прямая / Г-образная / П-образная), размеры, "
    "тип стекла, цвет профиля, матировку и ручку;\n"
    "• создам <b>3D-визуализацию</b> вашей будущей перегородки с разных ракурсов;\n"
    "• рассчитаю <b>ориентировочную стоимость</b>;\n"
    "• покажу <b>примеры реальных работ</b> нашей мастерской;\n"
    "• <b>запишу на замер</b> — мастер приедет в удобное вам время.\n\n"
    "Опишите, какую перегородку вы хотите — куда, какой примерно размер, "
    "какой стиль. Можно прямо сейчас текстом или голосом."
)

CLIENT_COMMANDS = {
    "/start": CLIENT_GREETING,
    "/help": CLIENT_GREETING,
    "/examples": (
        "Примеры запросов:\n"
        "• «Прямая перегородка шириной 3 м, высота 2.7 м, чёрный профиль, прозрачное стекло»\n"
        "• «Г-образная 2.5 на 1.2 м, рифленое стекло, бронзовый профиль»\n"
        "• «Хочу замер завтра в 15:30»\n"
        "• Голосовое сообщение — тоже подойдёт, просто опишите своими словами."
    ),
}


async def _handle_client_command(job: Job, pg_pool, sender: WhatsAppSender) -> bool:
    text = (job.text or "").split()[0].lower()
    if text in ("/clear", "/reset"):
        await postgres.clear_chat_messages(pg_pool, job.chat_id)
        try:
            await postgres.delete_conversation_memory(pg_pool, job.chat_id)
        except Exception as exc:
            logger.warning("conversation_memory_delete_failed", extra={"chat_id": job.chat_id, "error": str(exc)})
        await postgres.abandon_current_order_draft(pg_pool, job.chat_id, cancel_order=True)
        await postgres.upsert_conversation_state(pg_pool, job.chat_id, "idle", None, {})
        reply = (
            "Хорошо, начнём сначала. Что хотите сделать?"
            if text == "/reset"
            else "Готово, переписку забыл. Что хотите сделать?"
        )
        logger.info("command_clear_reset", extra={"chat_id": job.chat_id, "command": text})
        await send_and_record(
            pg_pool,
            sender,
            "",
            job.chat_id,
            reply,
        )
        return True
    if text in {"/cancel", "/cancel_order"}:
        await postgres.abandon_current_order_draft(pg_pool, job.chat_id, cancel_order=True)
        await postgres.upsert_conversation_state(pg_pool, job.chat_id, "idle", None, {})
        await send_and_record(
            pg_pool,
            sender,
            "",
            job.chat_id,
            "Заказ отменил. Захотите вернуться или посчитать другое, просто напишите.",
        )
        return True
    if text == "/status":
        orders = await postgres.list_orders(pg_pool, search=str(job.chat_id), limit=5)
        orders = [o for o in orders if str(o.get("chat_id")) == str(job.chat_id)]
        if not orders:
            reply = "Расчётов пока нет. Расскажите, что хотите сделать, и я посчитаю."
        else:
            lines = ["Вот что мы с вами считали:"]
            for order in orders:
                price = order.get("price") or {}
                lines.append(
                    f"{product_name(order.get('details_json') or {})}, {price_label(price)} — "
                    f"{order_stages.label(order['status'], order.get('visit_status'))}"
                )
            reply = "\n".join(lines)
        await send_and_record(pg_pool, sender, "", job.chat_id, reply)
        return True
    if text in CLIENT_COMMANDS:
        first_name, username = _telegram_user(job)
        await postgres.create_client(pg_pool, job.chat_id, first_name, username)
        await send_and_record(
            pg_pool,
            sender,
            "",
            job.chat_id,
            (CLIENT_COMMANDS[text] if not settings.waha_url else
             "Здравствуйте! Это «Мир Стекла», делаем стеклянные перегородки, душевые и стекло в офисы. "
             "Расскажите, куда нужна и какого примерно размера? Можно прислать фото того, что понравилось."),
        )
        return True
    return False


def _quote_question(params: dict[str, Any]) -> str:
    """The question under a finished calculation."""
    from src.engine.business import VISIT_OFFER
    from src.utils.datetime_format import fmt_day

    if params.get("_measurement_id"):
        return "Так подойдёт?"
    try:
        named = datetime.strptime(f"{params['measurement_date']} {params['measurement_time']}", "%Y-%m-%d %H:%M")
    except (KeyError, ValueError):
        return VISIT_OFFER
    named = named.replace(tzinfo=ZoneInfo(settings.timezone))
    return f"Записать вас на замер {fmt_day(named)}?" if named > datetime.now(named.tzinfo) else VISIT_OFFER


async def _send_render_result(
    job: Job, pg_pool, sender: WhatsAppSender, action_result: dict[str, Any], params: dict[str, Any] | None = None,
) -> str | None:
    """Send the pictures and the price. Return the text for the dialogue history."""
    render_paths = action_result.get("render_paths")
    if not render_paths:
        return None
    order = action_result.get("order") or {}
    price = action_result.get("price") or {}
    details = price.get("details") or {}
    paths = [render_paths[key] for key in sorted(render_paths.keys())]

    name = product_name(order.get("details_json") or details)

    lines = ["<b>Рендер готов</b>"]
    lines.append(f"Заказ: <code>{order.get('request_id', '')}</code>")
    lines.append("")
    lines.append(f"Тип: {name}")
    lines.append(f"Площадь: {details.get('area_sq_m', '—')} м²")
    if not price.get("on_request"):
        lines.append(f"Базовая ставка: {details.get('base_rate_per_sqm', '—')} $/м²")
        lines.append(f"Базовая стоимость: {details.get('base_price', '—')} $")

    if details.get("glass_price"):
        lines.append(f"Цвет и фактура стекла: +{details['glass_price']} $")

    matting_price = details.get("matting_price", 0)
    if matting_price:
        matting_names = {
            "matting_solid": "Сплошная матировка",
            "matting_stripes": "Матовые полосы",
            "matting_logo": "Матовый рисунок",
        }
        mat_name = matting_names.get(details.get("matting", ""), "Матировка")
        lines.append(f"{mat_name}: +{matting_price} $")

    pattern_price = details.get("complex_pattern_price", 0)
    if pattern_price:
        lines.append(f"Сложный рисунок: +{pattern_price} $")

    frame_surcharge = details.get("frame_surcharge", 0)
    if frame_surcharge:
        lines.append(f"Наценка за цвет рамки: +{frame_surcharge} $")

    handle_price = details.get("handle_price", 0)
    if handle_price:
        lines.append(f"Дверная ручка: +{handle_price} $")

    discount = details.get("volume_discount", 0)
    if discount:
        lines.append(f"Скидка за объём: -{discount} $")

    lines.append("")
    lines.append("<b>Цена: мастер назовёт её после замера</b>" if price.get("on_request")
                 else f"<b>Итого: {price_label(price)}</b>")

    caption = "\n".join(lines)

    if settings.waha_url:
        from src.api.portal import examples, order_link

        link = order_link(order["request_id"])
        question = _quote_question(params or {})
        version = len(order.get("versions") or [])
        picture_soon = bool(settings.waha_send_images and settings.photo_worker_token)
        try:
            works = await examples(pg_pool, order["details_json"])
        except Exception as exc:
            logger.warning("examples_not_found", extra={"error_type": type(exc).__name__})
            works = []
        about = {"picture_soon": picture_soon, "changed": version > 0, "works": bool(works)}
        await send_and_record(
            pg_pool, sender, "", job.chat_id, quote_text(name, price, link, question, **about),
            idempotency_key=f"quote:{order['request_id']}" + (f":{version}" if version else ""),
        )
        pictures = []
        # The picture in the interior comes from photo_jobs. The works fit every variant of one order, so they go once.
        if settings.waha_send_images and not version:
            async def send_image(path, caption):
                try:
                    await sender.send_photo("", job.chat_id, path, caption=caption)
                    pictures.append(f"{len(pictures) + 1}) {caption}")
                except Exception as exc:
                    logger.warning("quote_media_failed", extra={"error_type": type(exc).__name__})

            try:
                captions = ["Наша работа: " + (work["title"] or " · ".join(
                    work[k] for k in ("object_type", "shape", "glass_type", "matting") if work[k]) or name).replace("\n", " ")
                    for work in works]
                translated = (await in_client_language(pg_pool, job.chat_id, "\n".join(captions))).split("\n")
                if len(translated) == len(captions):
                    captions = translated
                for work, caption in zip(works, captions):
                    await send_image(str(Path(settings.gallery_dir) / work["file_path"]), caption=caption)
            except Exception as exc:
                logger.warning("quote_media_failed", extra={"error_type": type(exc).__name__})
        # The link opens the order without a login, so it does not go to the model.
        # The captions let the client say «как на второй картинке».
        return quote_text(name, price, "(ссылка на страницу заказа)", question, **about) + (
            f"\n[Следом отправлены картинки: {'; '.join(pictures)}]" if pictures else "")
    if len(paths) == 1:
        await sender.send_photo("", job.chat_id, paths[0], caption=caption)
    else:
        await sender.send_media_group("", job.chat_id, paths, caption=caption)
    collected = order.get("details_json") or order.get("collected_params") or {}
    if isinstance(collected, str):
        import json as _json
        try:
            collected = _json.loads(collected)
        except Exception:
            collected = {}
    shape = collected.get("shape", "")
    await sender.send_message(
        "",
        job.chat_id,
        "Показать 3 реальные работы такого же типа? Это поможет представить результат.",
        reply_markup=gallery_offer_keyboard(order.get("request_id", ""), details.get("partition_type", "sliding_2"), shape),
    )


async def _read_example(job: Job) -> str | None:
    """Turn a picture or an Instagram link into facts in the message. Return the stored picture if it is useful."""
    from src.engine import example
    from src.llm.look import describe, look

    name = job.media_path if job.msg_type == "image" else None
    try:
        if not name:
            if not example.has_link(job.text):
                return None
            url = example.post_url(job.text)
            if not url:
                raise ValueError("Not a link to a post")
            name = await example.store(await example.from_instagram(url))
        path = example.path_of(name)
        if not path:
            raise ValueError("The picture is gone")
        seen = await look(await asyncio.to_thread(path.read_bytes))
    except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
        logger.warning("client_example_not_read", extra={
            "chat_id": job.chat_id, "kind": job.msg_type, "error_type": type(exc).__name__})
        # The master can still look at a stored picture, even if the model could not.
        job.text += ("\n[Картинка клиента получена, но рассмотреть её не удалось. Мастер её увидит.]" if name
                     else "\n[Ссылку клиента открыть не удалось. Нужен снимок экрана.]")
        return name if example.path_of(name) else None
    job.text += "\n" + describe(seen)
    if seen.subject == "other":
        example.remove(name)
        return None
    return name


async def _write_down(job: Job, language: str = "") -> str:
    """Put the words of a voice message into the job. Otherwise return what to tell the one who sent it."""
    sorry = "Не получилось расслышать голосовое. Запишите, пожалуйста, ещё раз или напишите словами."
    try:
        said = await voice.words(job.media_path, language)
    except OutOfQuota as limit:
        if not limit.only_voices:
            raise
        logger.warning("voice_waits_for_nobody", extra={"chat_id": job.chat_id})
        said, sorry = "", (
            f"Слушать голосовые смогу около {clock(until(limit.seconds))}. Напишите, пожалуйста, словами, тогда отвечу сразу.")
    except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError) as exc:
        logger.warning("voice_not_heard", extra={"chat_id": job.chat_id, "error_type": type(exc).__name__})
        said = ""
    job.text, job.msg_type, job.media_path = f"{voice.MARK}\n{said}" if said else voice.UNCLEAR, "text", None
    return "" if said else sorry


async def _speaks(pg_pool, chat_id: int) -> str:
    return (await postgres.get_client_by_chat_id(pg_pool, chat_id) or {}).get("language") or ""


async def _resolve_voice_text(
    job: Job,
    pg_pool,
    sender: WhatsAppSender,
) -> bool:
    """Download and transcribe a voice/audio message, mutating job.text in place.

    Returns True when the job is ready to continue into the LLM pipeline,
    False when the message was rejected (user already notified, update marked).
    """
    file_id: str | None = None
    if job.channel == "whatsapp":
        if not job.media_path:
            await send_and_record(
                pg_pool, sender, "", job.chat_id,
                "Не удалось получить голосовое, не открывается. Напишите, пожалуйста, словами.",
            )
            await postgres.mark_update_status(pg_pool, job.update_id, "failed", "voice_no_media_path")
            return False
    else:
        file_id = extract_voice_file_id(job.raw_update)
        if not file_id:
            await send_and_record(
                pg_pool, sender, "", job.chat_id,
                "Не удалось распознать голосовое. Напишите, пожалуйста, словами.",
            )
            await postgres.mark_update_status(pg_pool, job.update_id, "failed", "voice_no_file_id")
            return False

    if not settings.assemblyai_api_key:
        await send_and_record(
            pg_pool, sender, "", job.chat_id,
            "Голосовые я пока не слышу. Напишите, пожалуйста, словами.",
        )
        await postgres.mark_update_status(pg_pool, job.update_id, "failed", "assemblyai_not_configured")
        return False

    try:
        await sender.send_chat_action("", job.chat_id, action="record_voice")
        if job.channel == "whatsapp":
            audio_bytes = await asyncio.to_thread(Path(job.media_path).read_bytes)
        else:
            file_info = await sender.get_file("", file_id)
            audio_bytes = await sender.download_file("", file_info["file_path"])
        transcript = await transcribe_voice(audio_bytes)
    except TranscriptionError as exc:
        logger.warning("voice_transcription_failed", extra={"chat_id": job.chat_id, "error": str(exc)})
        await send_and_record(
            pg_pool, sender, "", job.chat_id,
            "Не удалось распознать голосовое. Запишите ещё раз или напишите словами.",
        )
        await postgres.mark_update_status(pg_pool, job.update_id, "failed", f"transcription: {exc}")
        return False
    except Exception as exc:
        logger.exception(
            "voice_download_failed", extra={"chat_id": job.chat_id, "error": str(exc)},
        )
        await send_and_record(
            pg_pool, sender, "", job.chat_id,
            "Не удалось получить голосовое. Отправьте, пожалуйста, ещё раз.",
        )
        await postgres.mark_update_status(pg_pool, job.update_id, "failed", f"voice_download: {exc}")
        return False

    if not transcript:
        await send_and_record(
            pg_pool, sender, "", job.chat_id,
            "В голосовом ничего не слышно. Запишите, пожалуйста, ещё раз.",
        )
        await postgres.mark_update_status(pg_pool, job.update_id, "failed", "empty_transcript")
        return False

    # Replace the job text: Pydantic models are frozen-ish, so update attr via __dict__.
    job.text = transcript
    job.msg_type = "text"
    return True


async def _send_gallery_works(job: Job, pg_pool, sender: WhatsAppSender, order_id: str, partition_type: str, shape: str = "") -> None:
    order = await postgres.get_order(pg_pool, order_id)
    bathroom = ((order or {}).get("details_json") or {}).get("place") == "bathroom"
    works = await postgres.pick_random_gallery_works(
        pg_pool, partition_type, shape=shape or None, limit=3, bathroom=bathroom,
    )
    if not works:
        await sender.send_message(
            "", job.chat_id,
            "Скоро пополним базу реальными фотографиями этого типа.",
        )
    else:
        for work in works:
            photos = work.get("photos") or []
            paths = [str(Path(settings.gallery_dir) / p["file_path"]) for p in photos]
            caption = work.get("title") or "Реальная работа"
            if len(paths) >= 2:
                await sender.send_media_group("", job.chat_id, paths, caption=caption)
            elif len(paths) == 1:
                await sender.send_photo("", job.chat_id, paths[0], caption=caption)
    
    await sender.send_message(
        "", job.chat_id,
        "Оцените, пожалуйста, рендер:",
        reply_markup=rate_render_keyboard(order_id),
    )

async def _handle_client_callback(job: Job, pg_pool, sender: WhatsAppSender) -> bool:
    if not job.callback_data:
        return False
        
    parts = job.callback_data.split(":")
    action = parts[0]
    
    if action == "rate_render":
        order_id = parts[1]
        score = parts[2]
        await postgres.insert_chat_message(pg_pool, job.chat_id, "user", f"Оценка рендера {order_id}: {score}")
        return True
        
    if action == "gallery_show":
        order_id = parts[1]
        partition_type = parts[2] if len(parts) > 2 else "sliding_2"
        shape = parts[3] if len(parts) > 3 else ""
        allowed_types = {"swing", "fixed", "sliding_2", "sliding_3", "sliding_4"}
        pt = partition_type if partition_type in allowed_types else "sliding_2"
        await _send_gallery_works(job, pg_pool, sender, order_id, pt, shape)
        return True
        
    if action == "gallery_skip":
        order_id = parts[1]
        await sender.send_message(
            "", job.chat_id,
            "Оцените, пожалуйста, рендер:",
            reply_markup=rate_render_keyboard(order_id),
        )
        return True
        
    return False

async def _show_typing(sender: WhatsAppSender, job: Job) -> None:
    """WhatsApp hides «печатает…» after some seconds, so repeat it until the task is cancelled."""
    await sender.mark_read(job.chat_id, job.external_message_id)
    while True:
        await sender.send_chat_action("", job.chat_id)
        await asyncio.sleep(8)


async def _join_following(job: Job, pg_pool, sender: WhatsAppSender, after: int) -> list[int]:
    """Add what the client wrote after this update to the message. Return the joined updates."""
    if settings.message_pause_seconds <= 0 or job.msg_type not in ("text", "image"):
        return []
    following = await postgres.take_following_messages(pg_pool, job.chat_id, after, **({"minutes": 720} if job.held else {}))
    joined = []
    for message in following:
        words = message["text"]
        if message.get("msg_type") == "voice":
            spoken = job.model_copy(update={"media_path": message["media_path"]})
            await _write_down(spoken, await _speaks(pg_pool, job.chat_id))
            words = spoken.text
        elif message["media_path"]:
            if job.msg_type == "image":
                break
            job.msg_type, job.media_path = "image", message["media_path"]
        job.text += "\n" + with_quote(words, message.get("reply_to") or "")
        joined.append(message["update_id"])
    if joined:
        await sender.mark_read(job.chat_id, *(message["external_message_id"] for message in following))
    return joined


async def _remember(pg_pool, job: Job, *replies: str) -> None:
    """Save the turn. The client's line keeps the time when it arrived, so notices sent meanwhile stay in order."""
    when = {"created_at": job.received_at} if settings.waha_url else {}
    await postgres.insert_chat_message(pg_pool, job.chat_id, "user", job.text, **when)
    for reply in replies:
        await postgres.insert_chat_message(pg_pool, job.chat_id, "assistant", reply)


def _other_answers(parsed, job: Job) -> str:
    """The notice about a booking is ready-made. Keep what the model answered to the rest of the message."""
    if "?" not in without_quote(job.text) and not (parsed.actions or {}).get("tell_master"):
        return ""
    parts = re.split(r"(?<=[.!?])\s+", parsed.reply_text.strip())
    parts = [part for part in parts if not re.search(r"запис|запиш|^(хорошо|отлично|договорились)[.!]?$", part.casefold())]
    return "\n\n" + " ".join(parts) if parts else ""


async def _keep_language(pg_pool, client: dict[str, Any], parsed) -> str:
    """The model names the language of the client. Ready-made messages follow it."""
    known, spoken = client.get("language") or "ru", str((parsed.actions or {}).get("language") or "").strip().lower()
    if spoken == known or not LANGUAGE.fullmatch(spoken):
        return known
    await postgres.set_client_language(pg_pool, client["chat_id"], spoken)
    client["language"] = spoken
    return spoken


async def _save_consent(pg_pool, chat_id: int, state: dict[str, Any]) -> dict[str, Any]:
    collected = state["collected_params"]
    return await postgres.upsert_conversation_state(
        pg_pool, chat_id, "scheduling", "measurement", {**collected, "_visit_consent": collected["_rendered_order_id"]})


NOTHING_CHANGED = """═══ ОТ СЕРВЕРА ═══
На это сообщение ты уже вызвал render_partition, но все параметры совпали с готовым расчётом, поэтому нового расчёта не будет. \
{pictures} Ответь клиенту заново и не обещай, что что-то переделаешь. Если он просит изменить то, чего нет среди параметров, честно \
скажи, что на картинке это не показать, и передай просьбу мастеру через ask_master. Если он ничего не просил изменить, просто \
ответь на его слова. render_partition не вызывай."""
_PICTURES = {
    "": "Новой картинки тоже не будет. Если он просит увидеть перегородку открытой или закрытой и такая картинка есть в переписке выше, "
        "скажи об этом.",
    "soon": "Картинка этого варианта ещё рисуется и придёт сама через несколько минут. Дверь на ней будет и закрытой, и открытой.",
    "added": "Сервер сейчас рисует этот же вариант ещё раз, закрытым и открытым, и сам пришлёт обе картинки через несколько минут. "
             "Если клиент просил показать его открытым или закрытым, скажи ему об этом.",
}


async def _pass_question(pg_pool, job: Job, parsed) -> str:
    """Pass the question to the masters. Return their phones as an addition to the answer."""
    from src.engine.handover import ask_master
    question = (parsed.actions or {}).get("ask_master")
    urgent = (parsed.actions or {}).get("urgent") is True
    phones = await ask_master(pg_pool, job.chat_id, question, job.update_id, urgent) if question else ""
    return "\n\n" + await in_client_language(pg_pool, job.chat_id, phones) if phones else ""


async def _think(job: Job, pg_pool, client: dict[str, Any], picture: str | None, asked: str = "", note: str = ""):
    """Ask the model for an answer. Return the dialogue state, the catalogue and the answer.

    ``asked`` is our question about a booked visit that the client answers now.
    """
    state = await postgres.get_conversation_state(pg_pool, job.chat_id)
    if settings.waha_url and state:
        from src.engine.visit_decisions import last_said
        collected = state.get("collected_params") or {}
        quote = collected.get("_rendered_order_id")
        if quote and collected.get("_visit_consent") != quote and not collected.get("_measurement_id"):
            said, words = quoted(job.raw_update) or await last_said(pg_pool, job.chat_id), without_quote(job.text)
            if wants_visit(words, said):
                state = await _save_consent(pg_pool, job.chat_id, state)
            elif may_agree(words, said):
                state = {**state, "visit_offered": True}
    if picture:
        state = await postgres.upsert_conversation_state(
            pg_pool, job.chat_id, (state or {}).get("mode") or "collecting", (state or {}).get("step"),
            {**((state or {}).get("collected_params") or {}), "_example": picture},
        )
    memory = await _get_memory_best_effort(pg_pool, job.chat_id)
    history = await postgres.get_dialogue(
        pg_pool, job.chat_id, int((memory or {}).get("summarized_until_message_id") or 0))

    available_slots = await _load_available_slots(pg_pool)

    # Check for pending master reschedule proposal
    pending_info = await _load_pending_reschedule(pg_pool, job.chat_id)

    catalog = None
    if settings.waha_url:
        from src.llm.live_catalog import prepare_catalog
        offered = (state or {}).get("visit_offered")
        state, catalog = await prepare_catalog(pg_pool, job.chat_id, state)
        if offered and (state.get("collected_params") or {}).get("_rendered_order_id"):
            state = {**state, "visit_offered": True}
    if picture:
        state = {**(state or {}), "new_example": True}
    prompt = build_prompt(
        job.text,
        client,
        state,
        history,
        available_slots=available_slots,
        conversation_memory=memory,
        pending_reschedule_info=None if settings.waha_url else pending_info,
        **({"catalog": catalog, "past": await past(pg_pool, job.chat_id)} if catalog is not None else {}),
    )
    if settings.waha_url:
        from src.engine.visit_decisions import prompt_notes
        now = datetime.now(ZoneInfo(settings.timezone))
        prompt += "\n\n" + whatsapp_rules(
            state, job.chat_id, now, await prompt_notes(pg_pool, job.chat_id), pause_note(history, now),
            asked if may_mean_yes(without_quote(job.text)) else "")
    if note:
        prompt += "\n\n" + note
    parsed = parse_actions(await call_llm(prompt))
    if parsed is FALLBACK and settings.waha_url:
        logger.warning("llm_answer_unreadable", extra={"chat_id": job.chat_id})
        parsed = parse_actions(await call_llm(prompt))
    return state, catalog, parsed


async def process_client_job(
    job: Job,
    pg_pool,
    redis_client: RedisClient,
    sender: WhatsAppSender = whatsapp_sender,
) -> None:
    if job.channel == "whatsapp":
        sender = whatsapp_sender
    # Voice and pictures change the text. The queue finds a finished job by its original content.
    original, job = job, job.model_copy()

    # A second copy of an answered message must not wait for the chat, or it comes back again and again.
    status = await postgres.get_update_status(pg_pool, job.update_id)
    if status in ("completed", "failed"):
        logger.info("skipping_already_processed", extra={"update_id": job.update_id, "status": status})
        return
    locked = await redis_client.acquire_user_lock(job.chat_id, ttl=CLIENT_LOCK_TTL_SECONDS)
    if not locked:
        await _schedule_locked_client_job(redis_client, job)
        return

    worker_jobs_in_flight.labels(queue="client").inc()
    typing_task, joined, question = None, [], None
    try:
        existing_status = await postgres.get_update_status(pg_pool, job.update_id)
        if existing_status in ("completed", "failed"):
            logger.info("skipping_already_processed", extra={"update_id": job.update_id, "status": existing_status})
            return
        await postgres.mark_update_status(pg_pool, job.update_id, "processing")
        if settings.send_typing_indicator:
            if settings.waha_url:
                typing_task = asyncio.create_task(_show_typing(sender, job))
            else:
                await sender.send_chat_action("", job.chat_id)

        if settings.waha_url:
            from src.engine.visit_decisions import accept_proposal, as_command, client_change, open_question
            if job.msg_type == "voice" and (sorry := await _write_down(job, await _speaks(pg_pool, job.chat_id))):
                await send_and_record(pg_pool, sender, "", job.chat_id, sorry)
                await _remember(pg_pool, job, sorry)
                await postgres.mark_update_status(pg_pool, job.update_id, "completed")
                return
            if quote := quoted(job.raw_update):
                job.raw_update = {**job.raw_update, "reply_to": await postgres.original_text(pg_pool, job.chat_id, quote)}
            question = await open_question(pg_pool, job.chat_id, quoted(job.raw_update))
            command = as_command(question, without_quote(job.text))
            changed = await client_change(pg_pool, job.chat_id, command)
            if isinstance(changed, str):
                await send_and_record(pg_pool, sender, "", job.chat_id, changed)
                await _remember(pg_pool, job, changed)
            if changed or await accept_proposal(pg_pool, job.chat_id, command):
                if not isinstance(changed, str):
                    # The answer goes to the client as a notice, see visit_decisions.
                    await _remember(pg_pool, job)
                await postgres.mark_update_status(pg_pool, job.update_id, "completed")
                return
            # People split one thought into several messages. Wait a little for the rest of it.
            if job.msg_type in ("text", "image"):
                job.text = with_quote(job.text, quoted(job.raw_update))
                await asyncio.sleep(settings.message_pause_seconds)
            joined = await _join_following(job, pg_pool, sender, job.update_id)

        if job.msg_type == "callback_query" and await _handle_client_callback(job, pg_pool, sender):
            await postgres.mark_update_status(pg_pool, job.update_id, "completed")
            return

        if job.msg_type == "command" and await _handle_client_command(job, pg_pool, sender):
            await postgres.mark_update_status(pg_pool, job.update_id, "completed")
            return

        if job.msg_type == "voice":
            ok = await _resolve_voice_text(job, pg_pool, sender)
            if not ok:
                return

        picture = await _read_example(job) if settings.waha_url else None

        first_name, username = _telegram_user(job)
        client = await postgres.get_client_by_chat_id(pg_pool, job.chat_id)
        if not client:
            client = await postgres.create_client(pg_pool, job.chat_id, first_name, username)
        thinking_since = time.monotonic()
        while True:
            state, catalog, parsed = await _think(job, pg_pool, client, picture, question["text"] if question else "")
            if not settings.waha_url or time.monotonic() - thinking_since > RETHINK_SECONDS:
                break
            late = job.model_copy(update={"text": "", "msg_type": "text", "media_path": None})
            if not (added := await _join_following(late, pg_pool, sender, joined[-1] if joined else job.update_id)):
                break
            joined += added
            picture = await _read_example(late) or picture
            job.text += "\n" + late.text.strip()
        language = await _keep_language(pg_pool, client, parsed) if settings.waha_url else "ru"
        # The model writes in the language of the client. Texts that replace its answer are Russian.
        own_words = parsed.reply_text
        if question and (parsed.actions or {}).get("answer_yes") is True and may_mean_yes(without_quote(job.text)):
            # The answer goes to the client as a notice, see visit_decisions.
            if (await client_change(pg_pool, job.chat_id, question["yes"])
                    or await accept_proposal(pg_pool, job.chat_id, question["yes"])):
                await _remember(pg_pool, job)
                await postgres.mark_update_status(pg_pool, job.update_id, "completed")
                return
        if (state or {}).get("visit_offered") and (parsed.actions or {}).get("visit_agreed") is True:
            state = await _save_consent(pg_pool, job.chat_id, state)
        if catalog is not None:
            from src.engine.visit_decisions import cancellation_help, request_address
            from src.llm.live_catalog import check_catalog_reply
            actions = parsed.actions or {}
            if actions.get("cancel_order") and not gives_up_second((state or {}).get("collected_params") or {}, actions):
                instructions = await cancellation_help(pg_pool, job.chat_id)
                if instructions:
                    raise ValueError(instructions)
                order = await postgres.get_rendered_order_draft(pg_pool, job.chat_id)
                if order and order["order_status"] != "new":
                    number = order["rendered_order_id"].split("-")[0]
                    actions = parsed.actions = {"ask_master": f"Просит отменить заказ {number}. Он уже у вас, поэтому сам я его не отменил."}
                    parsed.reply_text = "Этот заказ уже у мастера, отменить его может только он. Я передал вашу просьбу, он вам напишет."
            change = actions.get("update_measurement") or {}
            if change.get("address"):
                mid = change.get("measurement_id") or ((state or {}).get("collected_params") or {}).get("_measurement_id")
                if not mid:
                    raise ValueError("Не вижу у вас записи на замер. Записать?")
                parsed.reply_text = await request_address(pg_pool, int(mid), job.chat_id, change["address"])
                if change.get("date") or change.get("time"):
                    parsed.reply_text += " Время перенесём следом, когда он согласует адрес."
                parsed.actions = {}
            else:
                await check_catalog_reply(pg_pool, catalog, parsed.actions)
            if actions.get("tell_master") and not actions.get("schedule_measurement"):
                from src.engine.visit_decisions import tell_master
                if not await tell_master(pg_pool, job.chat_id, actions["tell_master"]):
                    logger.warning("wish_without_visit", extra={"chat_id": job.chat_id})
                    parsed.reply_text = "Запомнил, передам мастеру вместе с записью. На какой день вас записать?"

            phones = await _pass_question(pg_pool, job, parsed)
            if parsed.reply_text == own_words:
                parsed.reply_text = own_words = own_words + phones

        # If LLM asked to render, kick off a watchdog task that warns the
        # user after `render_progress_notify_after_seconds` so the chat
        # does not feel stuck on heavy П-/Г-shapes.
        progress_task = _start_render_progress_watchdog(
            parsed, pg_pool, sender, job.chat_id, settings
        )
        reply_sent = False

        async def say(text: str):
            visible = {}
            if settings.waha_url and text == own_words:
                from src.engine.visit_decisions import for_client
                visible["sent_text"] = await for_client(pg_pool, job.chat_id, text, language)
            await send_and_record(pg_pool, sender, "", job.chat_id, text, **visible)

        async def say_before_render():
            # «Сейчас нарисую» makes sense before the picture, not together with it.
            nonlocal reply_sent
            await say(parsed.reply_text)
            reply_sent = True

        try:
            actions = parsed.actions or {}
            if settings.waha_url and actions.get("schedule_measurement"):
                if actions.get("render_partition"):
                    raise ValueError("Сначала посмотрим новый вариант, потом выберем время. Посчитать его?")
                async with pg_pool.acquire() as conn, conn.transaction():
                    action_result = await apply_actions(
                        parsed, job.chat_id, client, state, conn, redis_client, settings
                    )
            else:
                action_result = await apply_actions(
                    parsed, job.chat_id, client, state, pg_pool, redis_client, settings,
                    **({"before_render": say_before_render, "said": without_quote(job.text)} if settings.waha_url else {}),
                )
        finally:
            if progress_task is not None:
                progress_task.cancel()

        if settings.waha_url and action_result.get("render_reused") and not reply_sent:
            # The answer may promise a new picture, and there will be none.
            _, _, again = await _think(job, pg_pool, client, None, note=NOTHING_CHANGED.format(
                pictures=_PICTURES[action_result.get("pictures") or ""]))
            if again is not FALLBACK:
                again.reply_text += await _pass_question(pg_pool, job, again)
                parsed.reply_text = own_words = again.reply_text

        if settings.manual_confirmation and action_result.get("measurement"):
            from src.utils.datetime_format import fmt_day
            visit = action_result["measurement"]
            day = fmt_day(visit["scheduled_time"])
            if not (parsed.actions or {}).get("schedule_measurement"):
                parsed.reply_text = ("Поправил. " + (f"Мастер приедет {day}." if visit["status"] == "confirmed" else
                                                     f"Время прежнее, {day}, жду подтверждения от мастера."))
            else:
                where = f", {visit['address']}" if visit.get("address") else ""
                parsed.reply_text = (f"Записал вас на {day}{where}. Сейчас мастер проверит время, и я напишу, как только он "
                                     "подтвердит. Если планы поменяются, просто скажите." + _other_answers(parsed, job))
        elif settings.waha_url and action_result.get("render_missing_params"):
            parsed.reply_text = ask_missing(action_result["render_missing_params"])
        if not reply_sent:
            await say(parsed.reply_text)
        patch = (parsed.actions or {}).get("state_patch") or {}
        known = {**((state or {}).get("collected_params") or {}), **(patch.get("collected_params") or {})}
        quote_message = await _send_render_result(job, pg_pool, sender, action_result, known)
        await _remember(pg_pool, job, parsed.reply_text, *([quote_message] if quote_message else []))
        await _refresh_memory_best_effort(pg_pool, job.chat_id)
        await postgres.mark_update_status(pg_pool, job.update_id, "completed")
    except ValueError as exc:
        logger.info("client_job_validation_failed", extra={"update_id": job.update_id, "error": str(exc)})
        await send_and_record(
            pg_pool,
            sender,
            "",
            job.chat_id,
            str(exc),
        )
        await _remember(pg_pool, job, str(exc))
        await _refresh_memory_best_effort(pg_pool, job.chat_id)
        await postgres.mark_update_status(pg_pool, job.update_id, "completed")
    except OutOfQuota as limit:
        await _hold(original, job.text, limit, pg_pool, redis_client, sender)
    except TimeoutError as exc:
        timeout_reply = (
            "Простите, не успел ответить. Ваше сообщение вижу. Напишите что угодно, и продолжим с него."
        )
        await send_and_record(pg_pool, sender, "", job.chat_id, timeout_reply)
        await _remember(pg_pool, job, timeout_reply)
        await _refresh_memory_best_effort(pg_pool, job.chat_id)
        await postgres.mark_update_status(pg_pool, job.update_id, "failed", str(exc))
    except Exception as exc:
        logger.exception("client_job_failed", extra={"update_id": job.update_id, "error": str(exc)})
        try:
            await send_and_record(
                pg_pool,
                sender,
                "",
                job.chat_id,
                "Простите, у нас что-то сломалось. Повторите, пожалуйста, последнее сообщение через минуту.",
            )
            if settings.waha_url:
                await _remember(pg_pool, job)
        finally:
            await postgres.mark_update_status(pg_pool, job.update_id, "failed", str(exc))
    finally:
        worker_jobs_in_flight.labels(queue="client").dec()
        if typing_task:
            typing_task.cancel()
            await sender.send_chat_action("", job.chat_id, action="paused")
        try:
            if joined:
                await postgres.close_following_messages(pg_pool, job.update_id, joined)
        finally:
            await redis_client.release_user_lock(job.chat_id)


async def pool_fetchrow_safe(pg_pool, measurement_id: int) -> dict | None:
    row = await pg_pool.fetchrow("SELECT * FROM measurements WHERE id=$1", measurement_id)
    return dict(row) if row else None


async def _handle_measurement_callback(
    text: str,
    job: Job,
    pg_pool,
    sender: WhatsAppSender,
) -> None:
    """Handle meas_confirm:{id} and meas_reject:{id} callbacks from manager."""
    from src.engine.measurement_service import update_measurement_status

    parts = text.split(":")
    action = parts[0]  # meas_confirm or meas_reject
    meas_id = int(parts[1])
    new_status = "confirmed" if action == "meas_confirm" else "rejected"

    try:
        measurement = await update_measurement_status(
            pg_pool, meas_id, new_status, manager_chat_id=job.chat_id
        )
    except ValueError as exc:
        if action == "meas_reject":
            current = await pool_fetchrow_safe(pg_pool, meas_id)
            if current and current.get("status") == "confirmed":
                try:
                    measurement = await update_measurement_status(
                        pg_pool,
                        meas_id,
                        "cancelled",
                        manager_chat_id=job.chat_id,
                        reason="Мастер отменил ранее подтверждённый замер",
                    )
                    new_status = "cancelled"
                except ValueError as cancel_exc:
                    await send_and_record(
                        pg_pool, sender, "", job.chat_id,
                        f"Ошибка: {cancel_exc}", bot_type="manager",
                    )
                    return
            else:
                await send_and_record(
                    pg_pool, sender, "", job.chat_id,
                    f"Ошибка: {exc}", bot_type="manager",
                )
                return
        else:
            await send_and_record(
                pg_pool, sender, "", job.chat_id,
                f"Ошибка: {exc}", bot_type="manager",
            )
            return

    from src.utils.datetime_format import fmt_local
    m_time = fmt_local(measurement["scheduled_time"], "%d.%m.%Y %H:%M")
    status_text = {
        "confirmed": "подтверждён",
        "rejected": "отклонён",
        "cancelled": "отменён",
    }.get(new_status, new_status)

    # Notify manager
    manager_text = f"Замер #{meas_id} ({m_time}) — <b>{status_text}</b>."
    if new_status in {"rejected", "cancelled"}:
        await postgres.upsert_conversation_state(
            pg_pool,
            job.chat_id,
            "scheduling",
            f"measurement_alt:{meas_id}",
            {"measurement_id": meas_id},
        )
        manager_text += (
            "\n\nНапишите удобный день и время, например: <b>завтра 11:00</b>. "
            "Я сохраню это как открытый слот для замеров."
        )

    await send_and_record(
        pg_pool, sender, "", job.chat_id,
        manager_text,
        bot_type="manager",
    )

    # Notify CLIENT about the decision
    client_chat_id = measurement["client_chat_id"]
    last_event = await postgres.get_last_inbound_event(pg_pool, client_chat_id)
    is_whatsapp = last_event and last_event.get("channel") == "whatsapp"
    client_sender = whatsapp_sender if is_whatsapp else whatsapp_sender
    client_external_chat_id = last_event.get("external_chat_id") if is_whatsapp else client_chat_id

    if new_status == "confirmed":
        client_msg = (
            f"<b>Ваш замер подтверждён!</b>\n\n"
            f"Дата: <b>{m_time}</b>\n"
            f"Адрес: {measurement.get('address', '—')}\n\n"
            f"Мастер приедет в указанное время. "
            f"Если нужно перенести — напишите нам."
        )
    else:
        client_msg = (
            f"К сожалению, замер на <b>{m_time}</b> не может быть проведён.\n\n"
            f"Пожалуйста, выберите другое время для записи."
        )

    await send_and_record(
        pg_pool, client_sender, "", client_external_chat_id,
        client_msg, bot_type="client",
    )


async def _handle_manager_slot_proposal(
    text: str,
    job: Job,
    pg_pool,
    sender: WhatsAppSender,
) -> bool:
    """Handle manager free-text alternative slot after rejecting/cancelling a measurement."""
    from src.engine.measurement_service import parse_slot_proposal, upsert_measurement_slot

    parsed = parse_slot_proposal(text, settings.timezone)
    if not parsed:
        return False

    state = await postgres.get_conversation_state(pg_pool, job.chat_id)
    if not state or state.get("mode") != "scheduling" or not str(state.get("step") or "").startswith("measurement_alt:"):
        return False

    date, time = parsed
    try:
        slot = await upsert_measurement_slot(
            pg_pool,
            date,
            time,
            settings.timezone,
            manager_chat_id=job.chat_id,
        )
    except ValueError as exc:
        await send_and_record(
            pg_pool, sender, "", job.chat_id,
            f"Не могу сохранить слот: {exc}",
            bot_type="manager",
        )
        return True

    await postgres.upsert_conversation_state(pg_pool, job.chat_id, "idle", None, {})
    slot_time = slot["slot_start"].astimezone(ZoneInfo(settings.timezone)).strftime("%d.%m.%Y %H:%M")
    await send_and_record(
        pg_pool, sender, "", job.chat_id,
        f"Открытый слот сохранён: <b>{slot_time}</b>.",
        bot_type="manager",
    )
    return True


async def _notify_auto_confirmed_measurements(pg_pool, sender: WhatsAppSender, measurements: list[dict]) -> None:
    from src.utils.datetime_format import fmt_local
    for measurement in measurements:
        m_time = fmt_local(measurement["scheduled_time"], "%d.%m.%Y %H:%M")
        
        client_chat_id = measurement["client_chat_id"]
        last_event = await postgres.get_last_inbound_event(pg_pool, client_chat_id)
        is_whatsapp = last_event and last_event.get("channel") == "whatsapp"
        client_sender = whatsapp_sender if is_whatsapp else sender
        external_chat_id = last_event.get("external_chat_id") if is_whatsapp else client_chat_id

        try:
            await send_and_record(
                pg_pool,
                client_sender,
                "" if not is_whatsapp else "",
                external_chat_id,
                (
                    "<b>Ваш замер автоматически подтверждён.</b>\n\n"
                    f"Дата: <b>{m_time}</b>\n"
                    f"Адрес: {measurement.get('address', '—')}\n\n"
                    "Мастер не отклонил запись в течение 15 минут, поэтому время закреплено."
                ),
                bot_type="client",
            )
        except Exception as exc:
            logger.warning("auto_confirm_client_notify_failed", extra={"chat_id": client_chat_id, "error": str(exc)})

        _auto_confirm_text = f"Замер #{measurement['id']} на <b>{m_time}</b> автоматически подтверждён."
        _m_id = int(measurement["id"])
        for manager_phone in settings.manager_whatsapp_numbers_list:
            await postgres.insert_outbound_event(
                pg_pool,
                chat_id=int(manager_phone),
                channel="whatsapp",
                external_chat_id=f"{manager_phone}@s.whatsapp.net",
                reply_text=_auto_confirm_text,
                reply_markup=manager_measurement_keyboard(_m_id),
                bot_type="manager",
                idempotency_key=f"auto_confirm:{measurement['id']}:{manager_phone}",
            )


async def recover_stuck_jobs_periodic_loop(
    redis_client: RedisClient,
    interval_seconds: int = 300,
    max_age_seconds: int = 600,
) -> None:
    """Periodically requeue stuck jobs from processing queues.

    Runs every *interval_seconds*; only moves jobs older than *max_age_seconds*
    so that jobs currently being processed are not accidentally requeued.
    """
    while True:
        try:
            client_recovered = await redis_client.recover_stuck_jobs(
                CLIENT_PROCESSING_QUEUE,
                CLIENT_QUEUE,
                max_age_seconds=max_age_seconds,
            )
            manager_recovered = await redis_client.recover_stuck_jobs(
                MANAGER_PROCESSING_QUEUE,
                MANAGER_QUEUE,
                max_age_seconds=max_age_seconds,
            )
            total = (client_recovered or 0) + (manager_recovered or 0)
            if total:
                logger.info(
                    "recovered_stuck_jobs",
                    extra={"client": client_recovered, "manager": manager_recovered},
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("recover_loop_error", extra={"error": str(exc)})
        await asyncio.sleep(interval_seconds)


async def _measurement_auto_confirm_loop(pg_pool, sender: WhatsAppSender, interval_seconds: int = 60) -> None:
    from src.engine.measurement_service import auto_confirm_due_measurements

    while True:
        try:
            measurements = await auto_confirm_due_measurements(pg_pool)
            if measurements:
                await _notify_auto_confirmed_measurements(pg_pool, sender, measurements)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("measurement_auto_confirm_error", extra={"error": str(exc)})
        await asyncio.sleep(interval_seconds)


async def _maintenance_loop(pg_pool, interval_seconds: int = 3600) -> None:
    """Hourly housekeeping: close past-due measurements, abandon stale drafts.

    Both ops are idempotent UPDATEs guarded by time-window predicates, so
    duplicate runs are harmless. We log the row counts only when non-zero
    to keep journals quiet on idle systems.
    """
    from src.engine.measurement_service import auto_close_past_measurements

    while True:
        try:
            closed = 0 if settings.manual_confirmation else await auto_close_past_measurements(pg_pool)
            if closed:
                logger.info("measurements_auto_closed", extra={"count": closed})
            if settings.waha_url:
                abandoned = await postgres.abandon_stale_order_drafts(pg_pool, max_age_hours=31 * 24)
            else:
                abandoned = await postgres.abandon_stale_order_drafts(pg_pool)
            if abandoned:
                logger.info("order_drafts_abandoned", extra={"count": abandoned})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("maintenance_loop_error", extra={"error": str(exc)})
        await asyncio.sleep(interval_seconds)


async def _measurement_reminder_loop(pg_pool, interval_seconds: int = 60) -> None:
    """Once a minute: queue WhatsApp reminders for confirmed measurements ~1h away."""
    from src.engine.measurement_service import get_due_reminders, mark_reminder_sent

    while True:
        try:
            due = await get_due_reminders(pg_pool)
            from src.utils.datetime_format import fmt_local
            for m in due:
                try:
                    m_time = fmt_local(m["scheduled_time"], "%H:%M")
                    addr = m.get("address") or "—"
                    client_chat_id = int(m["client_chat_id"])
                    client_text = (
                        "Напоминаем: через час, в "
                        f"<b>{m_time}</b>, к вам приедет мастер на замер.\n"
                        f"📍 Адрес: {addr}\n\n"
                        "Если планы изменились — напишите нам."
                    )
                    if settings.waha_url:
                        client_text = (f"Здравствуйте! Напоминаю, сегодня в {m_time} к вам приедет мастер на замер. "
                                       f"Адрес: {addr}. Если планы поменялись, напишите, пожалуйста.")
                    client_key = f"reminder:{m['id']}"
                    if m.get("reminder_version"):
                        client_key += f":v{m['reminder_version']}"
                    # Clear any prior 'failed' attempt for this key so the
                    # unique idempotency_key constraint doesn't block retry.
                    await postgres.revive_failed_outbound_by_key(pg_pool, client_key)
                    await postgres.insert_outbound_event(
                        pg_pool,
                        channel="whatsapp",
                        chat_id=client_chat_id,
                        external_chat_id=f"{client_chat_id}@s.whatsapp.net",
                        reply_text=client_text,
                        bot_type="client",
                        idempotency_key=client_key,
                    )
                    for manager_phone in settings.manager_whatsapp_numbers_list:
                        manager_text = (
                            f"Сегодня в <b>{m_time}</b>, замер #{m['id']} —\n"
                            f"клиент {m.get('client_name', '?')}, {m.get('client_phone', '?')}\n"
                            f"📍 {addr}"
                        )
                        manager_key = f"{client_key}:{manager_phone}"
                        await postgres.revive_failed_outbound_by_key(pg_pool, manager_key)
                        await postgres.insert_outbound_event(
                            pg_pool,
                            channel="whatsapp",
                            chat_id=int(manager_phone),
                            external_chat_id=f"{manager_phone}@s.whatsapp.net",
                            reply_text=manager_text,
                            bot_type="manager",
                            idempotency_key=manager_key,
                        )
                    # Telemetry only — actual delivery dedup is via the
                    # idempotency_key + status filter in get_due_reminders.
                    await mark_reminder_sent(pg_pool, m["id"])
                    logger.info("measurement_reminder_queued", extra={"measurement_id": m["id"]})
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("measurement_reminder_item_error", extra={"measurement_id": m.get("id"), "error": str(exc)})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("measurement_reminder_error", extra={"error": str(exc)})
        await asyncio.sleep(interval_seconds)


async def _keep_picture(redis_client: RedisClient, job: Job) -> str:
    """A colleague sent a drawing from the number that is for commands. It waits until he writes «я клиент»."""
    key = f"{as_client_key(job.phone_e164 or str(job.chat_id))}:pictures"
    kept = json.loads(await redis_client.get_cached(key) or "[]")
    await redis_client.set_cached(key, json.dumps([*kept, [job.update_id, job.media_path, job.text]][-6:]), AS_CLIENT_SECONDS)
    return ("Картинку получил. С вашего номера я жду команды по заказам и замерам, а считаю и рисую для клиентов. "
            f"Напишите «я клиент», и я сразу займусь {'этими картинками' if kept else 'этой картинкой'}.")


async def process_manager_job(
    job: Job,
    pg_pool,
    redis_client: RedisClient,
    sender: WhatsAppSender = manager_whatsapp_sender,
) -> None:
    if job.channel == "whatsapp":
        sender = manager_whatsapp_sender

    worker_jobs_in_flight.labels(queue="manager").inc()
    try:
        existing_status = await postgres.get_update_status(pg_pool, job.update_id)
        if existing_status in ("completed", "failed"):
            logger.info("skipping_already_processed", extra={"update_id": job.update_id, "status": existing_status})
            return
        await postgres.mark_update_status(pg_pool, job.update_id, "processing")
        if settings.waha_url and job.msg_type == "voice":
            job = job.model_copy()
            if sorry := await _write_down(job):
                await send_and_record(pg_pool, sender, "", job.chat_id, sorry, bot_type="manager")
                await postgres.mark_update_status(pg_pool, job.update_id, "completed")
                return
            job.text = without_quote(job.text)
        if await chats_mode.handle(job, pg_pool, redis_client, sender) or await project_mode.handle(job, pg_pool, redis_client, sender):
            await postgres.mark_update_status(pg_pool, job.update_id, "completed")
            return
        text = (job.text or job.callback_data or "").strip()
        cmd_text = text.lstrip("/")
        if settings.waha_url and (mode := staff_mode(text)):
            key = as_client_key(job.phone_e164 or str(job.chat_id))
            if mode == "client":
                await redis_client.set_cached(key, "1", AS_CLIENT_SECONDS)
                pictures = json.loads(await redis_client.get_cached(f"{key}:pictures") or "[]")
                if job.msg_type == "image" and job.media_path:
                    pictures.append([job.update_id, job.media_path, "Хочу такую перегородку"])
                if pictures:
                    # The colleague sent them a moment ago and waits for an answer to them, not for a new question.
                    await redis_client.delete_cached(f"{key}:pictures")
                    await send_and_record(pg_pool, sender, "", job.chat_id, (
                        f"Хорошо, теперь отвечаю вам как клиенту и начну с {'ваших картинок' if len(pictures) > 1 else 'вашей картинки'}. "
                        "Чтобы вернуться, напишите «я мастер»."), bot_type="manager")
                    await postgres.mark_update_status(pg_pool, job.update_id, "completed")
                    for update_id, path, words in pictures:
                        await postgres.mark_update_status(pg_pool, update_id, "received")
                        await redis_client.enqueue_job("queue:incoming", job.model_copy(update={
                            "update_id": update_id, "bot_type": "client", "msg_type": "image", "media_path": path, "text": words,
                            "raw_update": {}}))
                    return
            else:
                await redis_client.delete_cached(key)
                await redis_client.delete_cached(f"{key}:pictures")
            await send_and_record(pg_pool, sender, "", job.chat_id, (
                "Хорошо, теперь отвечаю вам как клиенту. Напишите, что хотите сделать. Уведомления мастеру тоже будут "
                "приходить сюда. Чтобы вернуться, напишите «я мастер»." if mode == "client" else
                "Вернул. Снова жду от вас команды по заказам и замерам."), bot_type="manager")
        elif settings.waha_url and job.msg_type == "image" and job.media_path and not str(job.raw_update.get("text") or "").strip():
            await send_and_record(pg_pool, sender, "", job.chat_id, await _keep_picture(redis_client, job), bot_type="manager")
        elif text.startswith("/start") or text.startswith("/health"):
            reply_markup = open_mini_app_keyboard(settings.mini_app_url) if settings.mini_app_url else None
            await send_and_record(
                pg_pool,
                sender,
                "",
                job.chat_id,
                "Shermos manager bot работает.",
                bot_type="manager",
                reply_markup=reply_markup,
            )
        elif text.startswith("/orders"):
            orders = await postgres.list_orders(pg_pool, limit=10)
            status_icon = {
                "new": "🆕", "scheduled": "📅", "confirmed": "✅",
                "completed": "🎉", "cancelled": "❌",
            }
            lines = ["<b>Последние заказы:</b>", ""]
            for order in orders:
                created = order["created_at"].astimezone(ZoneInfo(settings.timezone)).strftime("%d.%m %H:%M")
                price_obj = order.get("price") or {}
                if isinstance(price_obj, dict) and price_obj.get("total_price"):
                    price = price_label(price_obj)
                else:
                    price = "—"
                short_id = str(order["request_id"]).split("-")[0]
                icon = status_icon.get(order["status"], "•")
                lines.append(f"{icon} <b>{created}</b> · {order['chat_id']}")
                lines.append(f"   Сумма: {price} · <code>{short_id}</code>")
                lines.append("")
            await send_and_record(
                pg_pool,
                sender,
                "",
                job.chat_id,
                "\n".join(lines) if orders else "Заказов пока нет.",
                bot_type="manager",
            )
        elif settings.waha_url and cmd_text.startswith(("order_status:", "meas_confirm:", "meas_reject:", "codegen")):
            await send_and_record(pg_pool, sender, "", job.chat_id,
                                  f"Откройте кабинет {settings.mini_app_url}/#measurements", bot_type="manager")
        elif cmd_text.startswith("order_status:"):
            _prefix, order_id, status = cmd_text.split(":", 2)
            await postgres.update_order_status(pg_pool, order_id, status)
            await send_and_record(
                pg_pool,
                sender,
                "",
                job.chat_id,
                f"Статус заказа <code>{order_id}</code> обновлен: {status}",
                bot_type="manager",
            )
        elif cmd_text.startswith("meas_confirm:") or cmd_text.startswith("meas_reject:"):
            # Update the original text string for _handle_measurement_callback
            # because it expects the un-slashed string
            await _handle_measurement_callback(cmd_text, job, pg_pool, sender)
        elif cmd_text.startswith("meas_call:"):
            meas_id = int(cmd_text.split(":")[1])
            meas = await pool_fetchrow_safe(pg_pool, meas_id)
            phone = meas.get("client_phone", "") if meas else ""
            reply = f"Телефон клиента: {phone}" if phone else "Телефон не указан."
            await send_and_record(pg_pool, sender, "", job.chat_id, reply, bot_type="manager")
        elif text.startswith("/codegen_dispatch") or text.startswith("/codegen"):
            # Issue codegen prompts for every pending material change made
            # via CMS. Master copies the resulting block(s) into Claude/Codex
            # to update code/config to match the DB.
            from src.utils.codegen_prompt import build_codegen_prompt
            pending = await postgres.list_codegen_tasks(pg_pool, status="pending", limit=10)
            if not pending:
                await send_and_record(
                    pg_pool, sender, "", job.chat_id,
                    "Нет ожидающих codegen-задач. Все изменения CMS уже отражены в коде.",
                    bot_type="manager",
                )
            else:
                # Generate prompts and persist them as 'prompt_issued'.
                prompts: list[str] = []
                for task in pending:
                    prompt_text = build_codegen_prompt(task)
                    await postgres.mark_codegen_task(
                        pg_pool, task["id"], status="prompt_issued",
                        prompt_text=prompt_text,
                    )
                    prompts.append(prompt_text)
                header = (
                    f"<b>Готово {len(prompts)} codegen-промт(ов).</b> "
                    "Скопируйте каждый блок целиком в Claude/Codex.\n\n"
                )
                # WhatsApp 4096-char limit per message — отправляем по одному.
                await send_and_record(pg_pool, sender, "", job.chat_id, header, bot_type="manager")
                for prompt_text in prompts:
                    await send_and_record(
                        pg_pool, sender, "", job.chat_id, f"<pre>{prompt_text}</pre>",
                        bot_type="manager",
                    )
        elif text.startswith("/measurements"):
            measurements = await postgres.list_measurements(pg_pool, upcoming_only=True, limit=10)
            from src.utils.datetime_format import fmt_local
            lines = ["<b>Ближайшие замеры:</b>"]
            for m in measurements:
                t = fmt_local(m["scheduled_time"], "%d.%m %H:%M")
                lines.append(f"• #{m['id']} {t} — {m.get('client_name', '—')} ({m['status']})")
            await send_and_record(
                pg_pool, sender, "", job.chat_id,
                "\n".join(lines) if measurements else "Замеров пока нет.",
                bot_type="manager",
            )
        elif await _handle_manager_slot_proposal(text, job, pg_pool, sender):
            pass
        else:
            # Free text — route through Gemini for NL command parsing
            from src.llm.manager_prompt_builder import build_manager_prompt
            from src.llm.manager_tools import dispatch
            from src.llm.executor import call_llm
            import json as _json
            # Provide LLM with current active measurements so it can resolve
            # implicit references like "не могу в это время" → measurement_id.
            try:
                active_meas = await postgres.list_measurements(
                    pg_pool, upcoming_only=True, limit=10
                )
            except Exception:
                active_meas = []
            try:
                from src.engine.visit_decisions import last_said
                said = await last_said(pg_pool, job.chat_id, "manager") if settings.waha_url else ""
                raw = await call_llm(build_manager_prompt(text, active_measurements=active_meas, last_message=said))
                # Strip ```json fences if present
                cleaned = raw.strip()
                if cleaned.startswith("```"):
                    cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned[3:]
                    cleaned = cleaned.rsplit("```", 1)[0].strip()
                parsed = _json.loads(cleaned)
                tool = parsed.get("tool")
                args = parsed.get("args") or {}
                comment = parsed.get("comment", "")
                # Auto-resolve measurement_id for propose_reschedule / cancel_measurement /
                # confirm_measurement when LLM left it blank but only one active
                # measurement exists.
                if tool in ("propose_reschedule", "cancel_measurement", "confirm_measurement") and not args.get("measurement_id"):
                    if len(active_meas) == 1:
                        args["measurement_id"] = int(active_meas[0]["id"])
                        logger.info("manager_nl_auto_resolved_measurement_id", extra={"id": args["measurement_id"], "tool": tool})
                if tool == "client_chats" and await chats_mode.handle(job, pg_pool, redis_client, sender, sure=True):
                    await postgres.mark_update_status(pg_pool, job.update_id, "completed")
                    return
                if settings.waha_url and tool == "cancel_measurement":
                    reply = f"Отменить можно в кабинете. Там же напишите причину, клиент её увидит: {settings.mini_app_url}/#measurements"
                elif settings.waha_url and job.msg_type == "image" and job.media_path and tool in ("as_client", "hello", "unknown", None):
                    reply = await _keep_picture(redis_client, job)  # «Нарисуй» under a drawing is no command for orders and visits.
                elif settings.waha_url and tool == "hello":
                    reply = ("Здравствуйте! Сюда приходят новые расчёты, замеры и вопросы клиентов. Можно спросить «какие замеры "
                             "завтра», «покажи последние заказы» или «кто сегодня писал». Слово «переписки» открывает разговоры с клиентами.")
                elif settings.waha_url and tool == "as_client":
                    reply = ("Вы пишете с номера мастера, поэтому я жду команды по заказам и замерам. Хотите попробовать "
                             "бота как клиент, напишите «я клиент». Вернуться можно словами «я мастер».")
                elif settings.waha_url and tool in ("unknown", None) and (asked := re.search(
                        r"^Вопрос клиента.*(https://wa\.me/\d+)", said, re.S)):
                    reply = f"Клиенту я это не передаю, ответьте ему, пожалуйста, сами: {asked[1]}"
                elif tool in ("unknown", "client_chats") or not tool:
                    reply = (
                        "Не понял, что сделать. Напишите обычными словами, например: «подтверди замер 5», "
                        "«перенеси замер 5 на 14:00», «какие замеры завтра», «покажи последние заказы» или «переписки»."
                    )
                else:
                    reply = await dispatch(pg_pool, tool, args, by=str(job.chat_id))
                    if reply is None:
                        reply = f"Неизвестная команда: {tool}"
            except OutOfQuota:
                raise
            except Exception as exc:
                logger.warning("manager_nl_routing_failed", extra={"error": str(exc), "text": text[:80]})
                reply = (
                    "Простите, не получилось ответить. Повторите, пожалуйста, через минуту. "
                    "Заказы и замеры можно посмотреть и сразу: /orders, /measurements."
                )
            await send_and_record(
                pg_pool, sender, "", job.chat_id, reply, bot_type="manager",
            )
        await postgres.mark_update_status(pg_pool, job.update_id, "completed")
    except OutOfQuota as limit:
        await send_and_record(
            pg_pool, sender, "", job.chat_id,
            f"У меня закончился лимит, обычные слова и голосовые снова пойму около {clock(until(limit.seconds))}. "
            "Заказы и замеры можно посмотреть и сейчас: /orders, /measurements.", bot_type="manager")
        await postgres.mark_update_status(pg_pool, job.update_id, "completed")
    except Exception as exc:
        logger.exception("manager_job_failed", extra={"update_id": job.update_id, "error": str(exc)})
        await postgres.mark_update_status(pg_pool, job.update_id, "failed", str(exc))
    finally:
        worker_jobs_in_flight.labels(queue="manager").dec()


async def _client_loop(pg_pool, redis_client: RedisClient, sender: WhatsAppSender) -> None:
    while True:
        try:
            moved = await redis_client.move_due_jobs(CLIENT_DELAYED_QUEUE, CLIENT_QUEUE, limit=100)
            if moved:
                logger.info("client_delayed_jobs_requeued", extra={"count": moved})
            job = await redis_client.dequeue_job_safe(CLIENT_QUEUE, CLIENT_PROCESSING_QUEUE, timeout=5)
            if job is not None:
                await process_client_job(job, pg_pool, redis_client, sender)
                await redis_client.ack_job(CLIENT_PROCESSING_QUEUE, job)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("client_loop_error", extra={"error": str(exc)})
            await asyncio.sleep(5)


async def _manager_loop(pg_pool, redis_client: RedisClient, sender: WhatsAppSender) -> None:
    while True:
        try:
            job = await redis_client.dequeue_job_safe(MANAGER_QUEUE, MANAGER_PROCESSING_QUEUE, timeout=5)
            if job is not None:
                await process_manager_job(job, pg_pool, redis_client, sender)
                await redis_client.ack_job(MANAGER_PROCESSING_QUEUE, job)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("manager_loop_error", extra={"error": str(exc)})
            await asyncio.sleep(5)


def _log_startup_config() -> None:
    mgr_wa_numbers = settings.manager_whatsapp_numbers_list
    mgr_wa_bridge = getattr(settings, "manager_whatsapp_bridge_url", None)
    masked_wa = [f"***{n[-4:]}" for n in mgr_wa_numbers]

    logger.info(
        "worker_startup_config",
        extra={
            "manager_whatsapp_numbers": masked_wa,
            "manager_whatsapp_bridge_url": mgr_wa_bridge,
        },
    )
    if not mgr_wa_numbers:
        logger.warning("no_manager_channels_configured")


async def run_worker() -> None:
    _log_startup_config()
    pg_pool = await postgres.create_pool(settings)
    await postgres.run_migrations(pg_pool)
    await postgres.seed_default_prices(pg_pool)
    await postgres.seed_default_materials(pg_pool)
    redis_client = RedisClient(settings.redis_url)
    await redis_client.connect()
    await whatsapp_sender.start()
    await manager_whatsapp_sender.start()
    # Without this the client of an interrupted answer waits until the lock expires, 18 minutes.
    freed = await redis_client.release_locks_of(CLIENT_PROCESSING_QUEUE)
    recovered = await redis_client.recover_stuck_jobs(CLIENT_PROCESSING_QUEUE, CLIENT_QUEUE)
    if recovered:
        logger.info("recovered_stuck_jobs", extra={"count": recovered, "queue": "client", "freed_clients": freed})
    recovered_mgr = await redis_client.recover_stuck_jobs(MANAGER_PROCESSING_QUEUE, MANAGER_QUEUE)
    if recovered_mgr:
        logger.info("recovered_stuck_jobs", extra={"count": recovered_mgr, "queue": "manager"})
    tasks = [
        *(asyncio.create_task(_client_loop(pg_pool, redis_client, whatsapp_sender)) for _ in range(CLIENT_LOOPS)),
        asyncio.create_task(_manager_loop(pg_pool, redis_client, manager_whatsapp_sender)),
        asyncio.create_task(run_outbox_dispatcher(pg_pool)),
        asyncio.create_task(run_gemini_health_check(pool=pg_pool)),
        *([] if settings.manual_confirmation else [asyncio.create_task(_measurement_auto_confirm_loop(pg_pool, whatsapp_sender))]),
        asyncio.create_task(_measurement_reminder_loop(pg_pool)),
        asyncio.create_task(_maintenance_loop(pg_pool)),
        *([asyncio.create_task(photo_jobs.send_loop(pg_pool, whatsapp_sender))] if settings.photo_worker_token else []),
        asyncio.create_task(recover_stuck_jobs_periodic_loop(redis_client)),
    ]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await redis_client.close()
        await whatsapp_sender.close()
        await manager_whatsapp_sender.close()
        await postgres.close_pool(pg_pool)
