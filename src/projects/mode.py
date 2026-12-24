"""«Тест визуализации»: a colleague works on a design project in WhatsApp.

Only quick answers live here. Reading, talking to the model and drawing take minutes, they go to src/projects/worker.py.
"""
from __future__ import annotations

import json
import re

from src.bot.sender_common import send_and_record
from src.bot.whatsapp_ingress import as_client_key, staff_mode
from src.config import settings
from src.engine.visit_decisions import says_no, says_yes
from src.llm.dialogue import without_quote
from src.projects import store
from src.projects.words import STARTS, pieces

KEY = "project:"
_WAIT_SECONDS = 3600
_END = re.compile(r"\W*(?:(?:закончи\w*|заверши\w*|закрой|закрыть|выйти|выйди|выход|стоп|хватит|конец)(?:\s+из)?"
                  r"(?:\s+(?:тест\w*|проект\w*|режим\w*|визуализаци\w*)){0,3})\W*", re.I)
_NEW = re.compile(r"\W*(?:начн\w+\s+|начать\s+|давай\s+)?новый\s+проект\W*", re.I)
_ANYWAY = re.compile(r"\W*(?:вс[её][\s-]+равно|продолжай\s+(?:сейчас|вс[её][\s-]+равно)|не\s+жди)\b.*", re.I | re.S)
# These words belong to orders and visits of clients, also while a project is open. A visit must never get lost here.
_OTHER = re.compile(
    r"^/|(?:последние|новые|покажи)\s+заказы|(?=.*\bзамер)(?=.*(?:\d|как|подтверд|подтвержд|перенес|отмен|сегодня|завтра))"
    r"|\bподтвержда|\bотклоня|\bсмогу\b|\bне\s+успе|\b\d{1,2}:\d\d\b|^\W*давай(?:те)?\s+в\s+\d{1,2}\b(?!\s*(?:мм|см|м|створ|стекл))",
    re.I | re.S)
# Right after a message about a visit these are about the visit too.
_VISIT = re.compile(r"\bзамер|подтверд|отказ|перенес|перенос|завтра|сегодня|\bв\s+\d{1,2}\b|\bпозже|\bраньше|\bприеду|\bзанят", re.I)

_HELLO = (
    "Режим проекта включён. Пришлите PDF проекта, фото или просто размеры словами. "
    "Найду лофт и душевые, нарисую по размерам и посчитаю смету.\n\n"
    "Правки пишите обычными словами: «у третьей сделай бронзовый профиль», «убери пятую». Если хотите, чтобы так было всегда, "
    "добавьте «в дальнейшем». Закончить: «закончить проект».")


async def _say(pool, sender, job, text: str) -> bool:
    await send_and_record(pool, sender, "", job.chat_id, text, bot_type="manager",
                          idempotency_key=f"{KEY}{job.update_id}")
    return True


async def _last_was_ours(pool, chat_id: int, quote: str = "") -> bool:
    """Is the message before this one, or the one that he answers with «Ответить», about the project?"""
    key = await pool.fetchrow("""
        SELECT coalesce(idempotency_key, '') AS key FROM outbound_events WHERE chat_id=$1 AND bot_type='manager'
          AND ($2 = '' OR starts_with(regexp_replace(reply_text, '<[^>]+>', '', 'g'), $2)) ORDER BY id DESC LIMIT 1""", chat_id, quote[:120])
    return bool(quote) if key is None else key["key"].startswith(KEY)  # Our pictures are not in this table.


async def handle(job, pool, redis, sender) -> bool:
    """Answer or plan the work. False: the message is about something else."""
    if not settings.project_inference_url or job.channel != "whatsapp":
        return False
    attached = job.msg_type in ("image", "document")
    said = without_quote(str(job.raw_update.get("text") or "") if attached else job.text).strip()
    document = job.raw_update.get("document") if job.msg_type == "document" else None
    waiting = f"project_wait:{job.chat_id}"
    project = await store.open_project(pool, job.chat_id)
    begins = STARTS.match(said)
    if begins:
        await redis.delete_cached(as_client_key(job.phone_e164 or str(job.chat_id)))
        project = await store.start(pool, job.chat_id)
        kept = [*json.loads(await redis.get_cached(waiting) or "[]"), *([document] if document else [])]
        await redis.delete_cached(waiting)
        rest = begins[1].strip()
        for number, one in enumerate(kept):
            await store.add_task(pool, project["id"], "fetch", {"document": one, "key": f"{job.update_id}-{number}"})
            if one.get("caption") and one is not document:
                await store.add_task(pool, project["id"], "talk", {"text": one["caption"], "key": f"{job.update_id}-caption-{number}"})
        if len(rest) > 3 or job.msg_type == "image":
            await _talk(pool, project, job, rest)
        if kept:
            return await _say(pool, sender, job, f"Режим проекта включён. Открываю {_files(kept)}. "
                                                 "Если есть ещё файлы этого проекта, присылайте сразу.")
        if project["items"]:
            return await _say(pool, sender, job, (
                f"Режим проекта включён, продолжаем{_named(project)}: в нём {pieces(len(project['items']))}. "
                "Начать с чистого листа: «новый проект»."))
        return await _say(pool, sender, job, "Режим проекта включён, рисую." if len(rest) > 3 or job.msg_type == "image" else _HELLO)
    if not project:
        if not document:
            return False
        kept = json.loads(await redis.get_cached(waiting) or "[]")
        await redis.set_cached(waiting, json.dumps([*kept, document][-6:]), _WAIT_SECONDS)
        return await _say(pool, sender, job, f"Получил {_files([document])}. Разобрать как проект? Тогда напишите «тест визуализации».")
    if document:
        await store.add_task(pool, project["id"], "fetch", {"document": document, "key": str(job.update_id)})
        await store.touch(pool, project["id"])
        if said:
            await _talk(pool, project, job, said)
        return await _say(pool, sender, job, f"Получил {_files([document])}, открываю. Если есть ещё файлы этого проекта, присылайте сразу.")
    if job.msg_type == "image":
        return await _talk(pool, project, job, said)
    unsure = f"project_unsure:{job.chat_id}"
    if asked := await redis.get_cached(unsure):  # The answer to «Это про проект или про замер?».
        await redis.delete_cached(unsure)
        if re.search(r"\bзамер", said, re.I) and len(said) < 40:
            job.text = asked
            return False
        if re.search(r"\bпроект", said, re.I) and len(said) < 40:
            return await _talk(pool, project, job, asked)
    if _OTHER.search(said) or staff_mode(said):
        return False
    quote = str(job.raw_update.get("reply_to") or "").strip()
    ours = await _last_was_ours(pool, job.chat_id, quote)
    if not ours and (quote or _VISIT.search(said)):
        return False
    if _END.fullmatch(said):
        await store.leave(pool, project["id"])
        return await _say(pool, sender, job, "Вышел из режима проекта. Всё сохранил, вернуться можно словами «тест визуализации».")
    if _NEW.fullmatch(said):
        await store.close(pool, project["id"])
        await store.start(pool, job.chat_id)
        return await _say(pool, sender, job, "Начал новый проект. Пришлите PDF, фото или размеры словами.")
    if _ANYWAY.fullmatch(said) and await store.go_on_anyway(pool, project["id"]):
        return await _say(pool, sender, job, "Хорошо, продолжаю сейчас.")
    if (says_yes(said) or says_no(said)) and not ours:
        await redis.set_cached(unsure, said, _WAIT_SECONDS)
        return await _say(pool, sender, job, "Это про проект или про замер клиента? Напишите «проект» или «замер».")
    return await _talk(pool, project, job, said)


async def _talk(pool, project: dict, job, said: str) -> bool:
    await store.touch(pool, project["id"])
    quote = str(job.raw_update.get("reply_to") or "")[:600]
    await store.add_task(pool, project["id"], "talk", {
        "key": str(job.update_id), "text": said[:4000], **({"quote": quote} if quote else {}),
        **({"image": job.media_path} if job.msg_type == "image" and job.media_path else {})})
    return True


def _named(project: dict) -> str:
    return f" «{project['title']}»" if project["title"] else ""


def _files(documents: list[dict]) -> str:
    return " и ".join(f"«{one['title']}»" for one in documents)
