"""«Тест визуализации»: a colleague works on a design project in WhatsApp.

Only quick answers live here. Reading, talking to the model and drawing take minutes, they go to src/projects/worker.py.
"""
from __future__ import annotations

import json
import re

from src.bot.sender_common import send_and_record
from src.bot.whatsapp_ingress import as_client_key, staff_mode
from src.config import settings
from src.engine.plain_words import names_time
from src.llm.dialogue import without_quote
from src.projects import store
from src.projects.words import STARTS, pieces

KEY = "project:"
_WAIT_SECONDS = 3600
_END = re.compile(r"\W*(?:(?:закончи\w*|заверши\w*|закрой|закрыть|выйти|выйди|выход|стоп|хватит|конец)(?:\s+из)?"
                  r"(?:\s+(?:тест\w*|проект\w*|режим\w*|визуализаци\w*)){0,3})\W*", re.I)
_NEW = re.compile(r"\W*(?:начн\w+\s+|начать\s+|давай\s+)?новый\s+проект\W*", re.I)
_ANYWAY = re.compile(r"\W*(?:вс[её][\s-]+равно|продолжай\s+(?:сейчас|вс[её][\s-]+равно)|не\s+жди)\b.*", re.I | re.S)
# These words are commands about orders and visits of clients, also while a project is open.
_COMMAND = re.compile(
    r"^/|(?:последние|новые|покажи)\s+заказы|(?=.*\bзамер)(?=.*(?:как|подтверд|подтвержд|перенес|отмен|сегодня|завтра))"
    r"|(?=.*(?<!по\s)\bзамер)(?=.*\d)|\bподтвержда|\bотклоня", re.I | re.S)
# An answer to a client, unless the message also speaks about a partition.
_ANSWER = re.compile(
    r"\bсмогу\b|\bне\s+успе|\b\d{1,2}:\d\d\b"
    r"|^\W*давай(?:те)?\s+в\s+\d{1,2}\b(?!\s*(?:мм|см|м|створ|стекл|ряд|полот|секц|част|цвет|сторон))", re.I | re.S)
_CLIENT = re.compile(
    r"\bзамер|подтверд|\bотказ|перенес|перенос|\bпозже|\bраньше|\bпри(?:еду|едем|езжа|ехать)|\bзанят|\bприним|\bбер[уё]|\bвозьм"
    r"|\bмогу\b|\bсможем\b|\bвыезд|\bвыех|\bклиент|\bзаказ|\bтелефон|\bадрес|\bпосле\s+(?:\d|обед)|\bчас(?:а|ов|ам)?\b|\bвремя\b", re.I)
_PROJECT = re.compile(
    r"№\s*\d|\b(?:перв|втор|четв[её]рт|пят|шест|седьм|восьм|девят|десят)(?:ая|ую|ой|ый|ое|ого|ом|ые|ых)\b|\bтреть(?:я|ю|ей|ий|его)\b"
    r"|створ|профил|ст[её]к[ло]|перемыч|размер|ручк|\bпетл|перегород|\bдуш(?:ев|а|е)?\b|\bдушев|\bдвер|лофт|\bэкран|\bванн|бронз|\bч[её]рн"
    r"|\bбел(?:ый|ая|ую|ое|ого|ым|ой)\b|золот|матов|рифл|прозрачн|\bсер(?:ый|ая|ую|ое|ым|ой)\b|\bцвет|темнее|светлее|\bсмет|\bpdf\b|\bпдф\b"
    r"|\bлист|страниц|черт[её]ж|картин|\bнарис|\bрису|\bпроект|\bсекци|\bряд(?:а|ов|ы)?\b|полот[ен]|ширин|высот|потол|поддон|наличник|\bмм\b|\bсм\b"
    r"|\bсделай|\bдобав|\bубер|\bувелич|\bуменьш|\bраздели|\bпокаж|\bпришли|\bизделие|\bизделия|зеркальн|наоборот|\bслева\b|\bсправа\b|дальнейш"
    r"|\bвсегда\b|\bзапомни|\bпосчита|\bскидк", re.I)
# The answers to «Это про проект или про замер?».
_ABOUT_VISIT = re.compile(r"\W*(?:это\s+)?(?:про\s+|по\s+|о\s+)?(?:замер\w*|клиент\w*|выезд\w*|втор(?:ое|ой))(?:\s+(?:к\s+)?клиент\w*)?\W*", re.I)
_ABOUT_PROJECT = re.compile(r"\W*(?:это\s+)?(?:про\s+|по\s+|о\s+)?(?:проект\w*|перв(?:ое|ый))\W*", re.I)
_SAME = re.compile(r"\bк\s+(?:нему|этому|тому)|\b(?:этот|тот)\s+же|\bтому\s+же|\bэтому\s+же|\bдобав|\bпродолж|\bстар|\bотсюда\b", re.I)

_HELLO = (
    "Режим проекта включён. Пришлите PDF проекта, фото или просто размеры словами. "
    "Найду лофт и душевые, нарисую по размерам и посчитаю смету.\n\n"
    "Правки пишите обычными словами: «у третьей сделай бронзовый профиль», «убери пятую». Если хотите, чтобы так было всегда, "
    "добавьте «в дальнейшем». Закончить: «закончить проект».")


async def _say(pool, sender, job, text: str) -> bool:
    await send_and_record(pool, sender, "", job.chat_id, text, bot_type="manager",
                          idempotency_key=f"{KEY}{job.update_id}")
    return True


async def _is_ours(pool, chat_id: int, quote: str) -> bool:
    """Does he answer a message about the project with «Ответить»? Our pictures and his own words are not in this table."""
    key = await pool.fetchrow("""
        SELECT coalesce(idempotency_key, '') AS key FROM outbound_events WHERE chat_id=$1 AND bot_type='manager'
          AND starts_with(regexp_replace(reply_text, '<[^>]+>', '', 'g'), $2) ORDER BY id DESC LIMIT 1""", chat_id, quote[:120])
    return key is None or key["key"].startswith(KEY)


async def _waiting(pool, job) -> str | None:
    """The key of a message about a client that he may be answering now, '' for an answer of the bot, None if there is none.

    It is the newest message, or one that came after his previous words: the project writes in between on its own.
    News about a decision of a colleague and about the limit need no answer.
    """
    return await pool.fetchval("""
        WITH told AS (SELECT id, created_at, coalesce(idempotency_key, '') AS key FROM outbound_events WHERE chat_id=$1 AND bot_type='manager'
                        AND NOT coalesce(idempotency_key, '') ~ '^(decision:|quota)' ORDER BY id DESC LIMIT 40)
        SELECT key FROM told WHERE NOT starts_with(key, $3) AND (id = (SELECT max(id) FROM told) OR created_at > (
            SELECT max(created_at) FROM inbound_events WHERE chat_id=$1 AND telegram_update_id <> $2)) ORDER BY key = '', id DESC LIMIT 1""",
        job.chat_id, job.update_id, KEY)


async def _visit_is_open(pool) -> bool:
    return bool(await pool.fetchval("""SELECT true FROM measurements WHERE scheduled_time > now() AND (status='scheduled'
        OR (status='confirmed' AND (pending_reschedule_at IS NOT NULL OR pending_address IS NOT NULL))) LIMIT 1"""))


async def _belongs(pool, job, said: str) -> str:
    """Whom does the message concern: «project», «client», or «unsure». An answer to a client must never get lost in a project."""
    if _COMMAND.search(said):
        return "client"
    project = bool(_PROJECT.search(said))
    client = bool(_ANSWER.search(said) or _CLIENT.search(said) or names_time(said))
    waiting = await _waiting(pool, job)
    if waiting is not None:
        if client != project:
            return "client" if client else "project"
        return "client" if waiting == "" and not project else "unsure"
    if client and not project:
        return "client" if _ANSWER.search(said) else "unsure" if await _visit_is_open(pool) else "project"
    return "project"


async def _ask_which(pool, redis, sender, job, words: str, times: int = 1) -> bool:
    await redis.set_cached(f"project_unsure:{job.chat_id}", json.dumps([words, times]), _WAIT_SECONDS)
    return await _say(pool, sender, job, "Это про проект или про замер клиента? Напишите «проект» или «замер».")


async def _take(pool, job, project: dict, kept: list[dict]) -> None:
    for number, one in enumerate(kept):
        words = str(one.get("caption") or "")
        await store.add_task(pool, project["id"], "fetch", {"document": one, "caption": words[:1000], "key": f"{job.update_id}-{number}"})
        if words:
            await store.add_task(pool, project["id"], "talk", {"text": words, "key": f"{job.update_id}-caption-{number}"})


def _which(project: dict, kept: list[dict]) -> str:
    many = len(kept) > 1
    return (f"У вас уже есть проект{_named(project)}, в нём {pieces(len(project['items']))}. {'Эти файлы' if many else 'Этот файл'} к нему "
            f"или это другой дом? Напишите «к нему» или «новый проект».")


async def handle(job, pool, redis, sender) -> bool:
    """Answer or plan the work. False: the message is about something else."""
    if not settings.project_inference_url or job.channel != "whatsapp":
        return False
    attached = job.msg_type in ("image", "document")
    said = without_quote(str(job.raw_update.get("text") or "") if attached else job.text).strip()
    document = job.raw_update.get("document") if job.msg_type == "document" else None
    if document and said:
        document = {**document, "caption": said}
    waiting, which = f"project_wait:{job.chat_id}", f"project_which:{job.chat_id}"
    project = await store.open_project(pool, job.chat_id)
    begins = STARTS.match(said)
    if begins:
        await redis.delete_cached(as_client_key(job.phone_e164 or str(job.chat_id)))
        old = None if project else await store.open_project(pool, job.chat_id, active=False)
        project = await store.start(pool, job.chat_id)
        rest = begins[1].strip()
        kept = [*json.loads(await redis.get_cached(waiting) or "[]"), *([{**document, "caption": rest}] if document else [])]
        if kept and old and old["items"]:  # Last week's house and a new file: only he knows.
            await redis.set_cached(waiting, json.dumps(kept[-6:]), _WAIT_SECONDS)
            await redis.set_cached(which, "1", _WAIT_SECONDS)
            return await _say(pool, sender, job, _which(project, kept))
        await redis.delete_cached(waiting)
        await _take(pool, job, project, kept)
        if not document and (len(rest) > 3 or job.msg_type == "image"):
            await _talk(pool, project, job, rest)
        if kept:
            return await _say(pool, sender, job, f"Режим проекта включён. Открываю {_files(kept)}. "
                                                 "Если есть ещё файлы этого проекта, присылайте сразу.")
        if project["items"]:
            return await _say(pool, sender, job, (
                f"Режим проекта включён, продолжаем{_named(project)}: в нём {pieces(len(project['items']))}. "
                "Начать с чистого листа: «новый проект»."))
        return await _say(pool, sender, job, "Режим проекта включён, рисую." if len(rest) > 3 or job.msg_type == "image" else _HELLO)
    if document and (not project or await redis.get_cached(which)):
        kept = [*json.loads(await redis.get_cached(waiting) or "[]"), document][-6:]
        await redis.set_cached(waiting, json.dumps(kept), _WAIT_SECONDS)
        return await _say(pool, sender, job, _which(project, kept) if project else
                          f"Получил {_files([document])}. Разобрать как проект? Тогда напишите «тест визуализации».")
    if not project:
        return False
    if document:
        await _take(pool, job, project, [document])
        await store.touch(pool, project["id"])
        return await _say(pool, sender, job, f"Получил {_files([document])}, открываю. " + (
            f"Добавлю к проекту{_named(project)}, в нём уже {pieces(len(project['items']))}. Если это другой дом, напишите «новый проект» и пришлите файл ещё раз."
            if project["items"] else "Если есть ещё файлы этого проекта, присылайте сразу."))
    if job.msg_type == "image":
        return await _talk(pool, project, job, said)
    if said.startswith("/") or staff_mode(said):
        return False
    if quote := str(job.raw_update.get("reply_to") or "").strip():
        if not await _is_ours(pool, job.chat_id, quote):
            return False
    else:
        unsure = f"project_unsure:{job.chat_id}"
        if asked := await redis.get_cached(unsure):  # The answer to «Это про проект или про замер?».
            await redis.delete_cached(unsure)
            words, times = json.loads(asked)
            if _ABOUT_VISIT.fullmatch(said):
                job.text = words
                return False
            if _ABOUT_PROJECT.fullmatch(said):
                return await _talk(pool, project, job, words)
            about, client = _PROJECT.search(said), _ANSWER.search(said) or _CLIENT.search(said) or names_time(said) or _COMMAND.search(said)
            if client and not about:
                return False
            if not about and times < 2:
                return await _ask_which(pool, redis, sender, job, f"{words}. {said}", times + 1)
            return await _talk(pool, project, job, f"{words}. {said}")
        if not (_END.fullmatch(said) or _NEW.fullmatch(said) or _ANYWAY.fullmatch(said)):
            belongs = await _belongs(pool, job, said)
            if belongs == "client":
                return False
            if belongs == "unsure":
                return await _ask_which(pool, redis, sender, job, said)
    if _END.fullmatch(said):
        await store.leave(pool, project["id"])
        return await _say(pool, sender, job, "Вышел из режима проекта. Всё сохранил, вернуться можно словами «тест визуализации».")
    if await redis.get_cached(which):  # The answer to «к нему или новый проект?».
        kept = json.loads(await redis.get_cached(waiting) or "[]")
        fresh = bool(re.search(r"\bнов|\bдруго", said, re.I))
        if not fresh and not _SAME.search(said):
            return await _say(pool, sender, job, _which(project, kept))
        await redis.delete_cached(which)
        await redis.delete_cached(waiting)
        if fresh:
            await store.close(pool, project["id"])
            project = await store.start(pool, job.chat_id)
        await _take(pool, job, project, kept)
        return await _say(pool, sender, job, f"{'Начал новый проект' if fresh else 'Хорошо, добавлю к нему'}. Открываю {_files(kept)}.")
    if _NEW.fullmatch(said):
        await store.close(pool, project["id"])
        await store.start(pool, job.chat_id)
        return await _say(pool, sender, job, "Начал новый проект. Пришлите PDF, фото или размеры словами.")
    if _ANYWAY.fullmatch(said) and await store.go_on_anyway(pool, project["id"]):
        return await _say(pool, sender, job, "Хорошо, продолжаю сейчас.")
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
