"""«Переписки»: the owner asks in WhatsApp who wrote to the bot, and gets a conversation as a file."""
from __future__ import annotations

import json
import re

from src.bot.sender_common import send_and_record
from src.bot.whatsapp_ingress import as_client_key, staff_mode
from src.chats import ask, files, store
from src.chats.words import OPENS, WORD, period
from src.config import settings
from src.llm.dialogue import without_quote
from src.llm.quota import OutOfQuota, clock, until
from src.projects.words import STARTS, plural
from src.utils.logger import setup_logger

logger = setup_logger(__name__)
KEY = "chats:"
SECONDS = 30 * 60  # Without a word about conversations for so long, his messages are commands again.
SHOWN = 12
_ABOUT = re.compile(rf"\b{WORD}\b|\bдиалог(?:а|и|ов|ом|е)?\b", re.I)
# Checked after OPENS, so «все переписки» is a list and «всё» is the end.
_END = re.compile(rf"\W*(?:законч\w*|заверш\w*|выйти|выйди|выход|стоп|хватит|конец|закрой|закрыть|всё|все)(?:\s+(?:из\s+)?(?:режим\w*|{WORD})){{0,2}}\W*", re.I)
# Answers to a question about a visit and commands. They must reach the client, also while this mode is on.
_WORK = re.compile(
    r"^\W*(?:да|нет|ок|окей|хорошо|ладно|согласен|согласна|могу|не\s+могу|беру|принимаю|отказ\w*)\W*$"
    r"|\bподтвержд|\bподтверд|\bотклон|\bперенес|\bперенос|\bсмогу\b|\bуспе[юе]|^(?=.*\bотмен)(?=.*\bзамер)", re.I | re.S)
_NUMBER = re.compile(r"\W*(?:(?:покажи|открой|дай|скинь|пришли|давай|хочу|мне)\s+)*(?:№|номер)?\s*(\d{1,2})(?:\s*-?\s*(?:й|я|ю|го|ую|ый|ого|ой))?\W*", re.I)
_PHONE = re.compile(r"\+?\d[\d\s()-]{4,20}\d")


def _state(chat_id: int) -> str:
    return f"chats_mode:{chat_id}"


def _cabinet() -> str:
    return settings.mini_app_url.rstrip("/")


def is_owner(chat_id: int) -> bool:
    phone = str(chat_id)
    return phone in settings.manager_whatsapp_numbers_list and phone in settings.owner_numbers.replace(" ", "").split(",")


async def _say(pool, sender, job, text: str, key: str = "") -> bool:
    await send_and_record(pool, sender, "", job.chat_id, text, bot_type="manager", idempotency_key=f"{KEY}{job.update_id}{key}")
    return True


async def _newest(pool, chat_id: int) -> tuple[int, str]:
    """The last message that he got from other parts of the bot: a visit to confirm, a question of a client, news of a project."""
    row = await pool.fetchrow("""
        SELECT id, reply_text FROM outbound_events WHERE chat_id=$1 AND bot_type='manager' AND created_at > now() - interval '3 hours'
          AND coalesce(idempotency_key, '') !~ '^(chats:|decision:|quota)' ORDER BY id DESC LIMIT 1""", chat_id)
    return (row["id"], row["reply_text"] or "") if row else (0, "")


async def _answers_us(pool, chat_id: int, quote: str) -> bool:
    """He pressed «Ответить». Is it a message of this mode?"""
    quote = re.sub(r"[*_~]", "", quote)
    return quote.startswith("Переписка с ") or bool(await pool.fetchval("""
        SELECT true FROM outbound_events WHERE chat_id=$1 AND bot_type='manager' AND starts_with(idempotency_key, $3)
          AND starts_with(regexp_replace(reply_text, '<[^>]+>|[*_~]', '', 'g'), $2) LIMIT 1""", chat_id, quote[:60], KEY))


def _list(title: str, people: list[dict]) -> str:
    if not people:
        return f"<b>{title}:</b> никого. Спросите иначе или напишите «переписки», покажу последние."
    rows = [f"<b>{title}:</b> {len(people)} {plural(len(people), 'человек', 'человека', 'человек')}"]
    for number, person in enumerate(people[:SHOWN], 1):
        name = person["name"] or "Имя не назвал"
        rows.append(
            f"{number}. <b>{name}</b>, {person['phone']}{' (сотрудник)' if person['colleague'] else ''}\n"
            f"{ask.when(person)}, {person['stage_words']}{', ждёт ответа' if person['waits'] else ''}"
            + (f"\n«{person['client_words'][:90]}{'…' if len(person['client_words']) > 90 else ''}»" if person["client_words"] else ""))
    if len(people) > SHOWN:
        rows.append(f"И ещё {len(people) - SHOWN}. Уточните день или имя, или посмотрите всех в кабинете: {_cabinet()}/#chats")
    return "\n\n".join(rows)


async def _show(pool, sender, job, people: list[dict]) -> bool:
    for person in people[:3]:
        await sender.send_chat_action("", job.chat_id)
        link = f"{_cabinet()}/#chats/{person['chat_id']}"
        path = None
        try:
            path, count = await files.make(pool, person)
            caption = (f"Переписка с {person['name'] or person['phone']}{', ' + person['phone'] if person['name'] else ''}: {count} "
                       f"{plural(count, 'сообщение', 'сообщения', 'сообщений')}, {period(person['first_at'], person['last_at'])}, {person['stage_words']}.\n\n"
                       f"В кабинете с голосовыми: {link}")
            await sender.send_document(job.chat_id, path, files.file_name(person), caption)
        except Exception as exc:
            logger.warning("conversation_not_sent", extra={"error_type": type(exc).__name__, "error": str(exc)[:200]})
            await _say(pool, sender, job, f"Файл отправить не получилось. Эта переписка открыта в кабинете: {link}", f":{person['chat_id']}")
        finally:
            if path:
                path.unlink(missing_ok=True)
    return True


def _by_phone(said: str, people: list[dict]) -> list[dict]:
    found = _PHONE.search(said)
    digits = re.sub(r"\D", "", found[0]) if found else ""
    if len(digits) == 10 and digits.startswith("0"):  # 0700 000 101 is how people write it at home.
        digits = digits[1:]
    return [person for person in people if str(person["chat_id"]).endswith(digits)] if len(digits) >= 6 else []


async def handle(job, pool, redis, sender, sure: bool = False) -> bool:
    """Answer about conversations. False: the message is about something else. ``sure``: the model found that it is about them."""
    if job.channel != "whatsapp" or str(job.chat_id) not in settings.manager_whatsapp_numbers_list or not settings.waha_url:
        return False
    said = without_quote(job.text or "").strip()
    kept = await redis.get_cached(_state(job.chat_id))
    named = sure or bool(_ABOUT.search(said))
    if job.msg_type not in ("text", "command") or not said or not named and kept is None:
        return False
    if not is_owner(job.chat_id):
        return named and await _say(pool, sender, job, "Переписки с клиентами открывает владелец. Переписку по своему замеру вы найдёте в кабинете, "
                                                       f"под замером: {_cabinet()}/#measurements")
    state = json.loads(kept or "{}")
    shown, seen = state.get("shown") or [], state.get("seen") or 0
    newest, other = await _newest(pool, job.chat_id)
    quote = str((job.raw_update or {}).get("reply_to") or "").strip()
    ours = bool(quote) and await _answers_us(pool, job.chat_id, quote)
    work = bool(_WORK.search(said)) and not sure
    if not named:
        if said.startswith("/") or staff_mode(said) or STARTS.match(said):
            await redis.delete_cached(_state(job.chat_id))
            return False
        if work or quote and not ours:
            return False

    async def stay(people: list[dict]) -> None:
        """The mode goes on, and a number means a line of this list."""
        await redis.set_cached(_state(job.chat_id), json.dumps(
            {"shown": [person["chat_id"] for person in people[:SHOWN]] or shown, "seen": newest}), SECONDS)

    people = await store.people(pool)
    clients = [person for person in people if not person["colleague"]]
    if OPENS.fullmatch(said):
        await redis.delete_cached(as_client_key(job.phone_e164 or str(job.chat_id)))
        await stay(clients)
        return await _say(pool, sender, job, (_list("Последние переписки", clients) + (
            "\n\nНапишите номер, и я пришлю всю переписку файлом. Можно спросить и словами: «кто писал сегодня», «кто получил расчёт и пропал», "
            "«чего хотел второй». Выйти: «закончить».")) if clients else "Клиенты ещё не писали.")
    if _END.fullmatch(said):
        await redis.delete_cached(_state(job.chat_id))
        return await _say(pool, sender, job, "Вышел из переписок. Снова жду команды по заказам и замерам.")
    chosen: list[dict] = []
    if named or ours or newest <= seen:  # Otherwise «10» may be the hour for a visit that he was asked about a minute ago.
        number = _NUMBER.fullmatch(said)
        if number and 1 <= int(number[1]) <= len(shown):
            chosen = [person for person in people if person["chat_id"] == shown[int(number[1]) - 1]]
        elif len(found := _by_phone(said, people)) == 1:
            chosen = found
    if chosen:
        await stay([])
        return await _show(pool, sender, job, chosen)
    try:
        action, chosen, title = await ask.choose(said, people, shown, other)
        if action == "other" and (work or not named):
            return False
        if action == "about" and chosen:
            answer = await ask.about(pool, said, chosen)
            await stay(chosen if not shown else [])
            place = next((shown.index(person["chat_id"]) + 1 for person in chosen if person["chat_id"] in shown), 1)
            return await _say(pool, sender, job, f"{answer}\n\nВсю переписку пришлю, если напишете «{place}».")
        if action == "show" and chosen:
            await stay(chosen if not shown else [])
            return await _show(pool, sender, job, chosen)
    except OutOfQuota as limit:
        await stay([])
        return await _say(pool, sender, job, f"Лимит закончился, вопросы словами снова пойму около {clock(until(limit.seconds))}. Сейчас работает "
                                             "простое: «переписки», номер из списка или телефон клиента.")
    except Exception as exc:
        logger.warning("chats_question_failed", extra={"error_type": type(exc).__name__, "error": str(exc)[:200]})
        await stay([])
        return await _say(pool, sender, job, "Не получилось ответить. Напишите ещё раз, или номер из списка, или телефон клиента.")
    if action == "other":  # He named conversations, and still nothing fits: the plain list helps more than «не понял».
        chosen, title = clients, "Последние переписки"
    await stay(chosen)
    return await _say(pool, sender, job, _list(title or "Нашёл", chosen) + ("\n\nНапишите номер, и я пришлю всю переписку." if chosen else ""))
