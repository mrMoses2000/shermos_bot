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
    r"^\W*(?:согласен|согласна|могу|не\s+могу|беру|принимаю|отказ\w*)\W*$"
    r"|\bподтвержд|\bподтверд|\bотклон|\bперенес|\bперенос|\bсмогу\b|\bуспе[юе]|^(?=.*\bотмен)(?=.*\bзамер)", re.I | re.S)
# «Да» belongs to the message that he read last. After ours it sends the conversation that we offered, and never confirms a visit.
_SHORT = re.compile(r"\W*(?:да|нет|ок|окей|хорошо|ладно|ага|угу|не\s+надо|не\s+нужно)\W*", re.I)
_YES = re.compile(r"\W*(?:(?:да|ага|угу|ок|окей|хорошо|ладно|конечно|давай(?:те)?|пришли(?:те)?|присылай(?:те)?|скинь(?:те)?|пожалуйста|всю|целиком)\W*)+", re.I)
_THANKS = re.compile(r"\W*(?:(?:большое\s+)?спасибо|понял|поняла|понятно|ясно|отлично|супер|рахмат)\W*", re.I)
_LEAD = rf"\W*(?:(?:покажи|открой|дай|скинь|пришли|давай|хочу|мне|всю|{WORD}|диалог|с|со|по|клиент\w*)\s+)*"
_NUMBER = re.compile(rf"{_LEAD}(?:№|номер(?:ом)?)?\s*(\d{{1,2}})(?:\s*-?\s*(?:й|я|ю|го|ую|ый|ого|ой|м|ым))?\W*", re.I)
_PHONE = re.compile(rf"{_LEAD}(?:номер\w*\s+)?(\+?\d[\d\s()-]{{4,20}}\d)\W*", re.I)
_ASKS = re.compile(rf"\W*(?:а\s+|и\s+)?(?:покажи|открой|дай|скинь|пришли|хочу|можно|отправь)\w*\s+(?:\S+\s+){{0,2}}{WORD}", re.I)
_THIS_ONE = re.compile(r"переп[иы]ску\W*$", re.I)  # «Покажи переписку» after a talk about one person means his.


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


async def _ours_was_last(pool, chat_id: int) -> bool:
    """The mode is over, but the last thing on his screen is still an answer about conversations."""
    return bool(await pool.fetchval("""
        SELECT starts_with(coalesce(idempotency_key, ''), $2) FROM outbound_events WHERE chat_id=$1 AND bot_type='manager'
          AND created_at > now() - interval '1 day' AND coalesce(idempotency_key, '') !~ '^(decision:|quota)' ORDER BY id DESC LIMIT 1""", chat_id, KEY))


async def _answers_us(pool, chat_id: int, quote: str) -> bool:
    """He pressed «Ответить». Is it a message of this mode?"""
    quote = re.sub(r"[*_~]", "", quote)
    return quote.startswith("Переписка с ") or bool(await pool.fetchval("""
        SELECT true FROM outbound_events WHERE chat_id=$1 AND bot_type='manager' AND starts_with(idempotency_key, $3)
          AND starts_with(regexp_replace(reply_text, '<[^>]+>|[*_~]', '', 'g'), $2) LIMIT 1""", chat_id, quote[:60], KEY))


def _list(title: str, people: list[dict], whole: bool = True) -> str:
    if not people:
        return f"<b>{title}:</b> никого" + (". Спросите иначе или напишите «переписки», покажу последние." if whole else
                                            f" среди последних {ask.ROWS}. Назовите имя, улицу или телефон, найду и более старую переписку.")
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
    found = _PHONE.fullmatch(said)
    digits = re.sub(r"\D", "", found[1]) if found else ""
    if len(digits) == 10 and digits.startswith("0"):  # 0700 000 101 is how people write it at home.
        digits = digits[1:]
    return [person for person in people if str(person["chat_id"]).endswith(digits)] if len(digits) >= 6 else []


async def handle(job, pool, redis, sender, sure: bool = False) -> bool:
    """Answer about conversations. False: the message is about something else. ``sure``: the model found that it is about them."""
    if job.channel != "whatsapp" or str(job.chat_id) not in settings.manager_whatsapp_numbers_list or not settings.waha_url:
        return False
    said = without_quote(job.text or "").strip()
    if job.msg_type not in ("text", "command") or not said:
        return False
    if not is_owner(job.chat_id):  # Only a clear request is refused. «Подтверждаю, переписку прочитал» is his answer to a client.
        return bool((sure or OPENS.fullmatch(said) or _ASKS.match(said) and not _WORK.search(said)) and await _say(
            pool, sender, job, "Переписки с клиентами открывает владелец. Переписку по своему замеру вы найдёте в кабинете, "
                               f"под замером: {_cabinet()}/#measurements"))
    kept = await redis.get_cached(_state(job.chat_id))
    named = sure or bool(_ABOUT.search(said))
    if kept is None and not named and not (_SHORT.fullmatch(said) and await _ours_was_last(pool, job.chat_id)):
        return False
    if not sure and (said.startswith("/") or staff_mode(said) or STARTS.match(said)):
        await redis.delete_cached(_state(job.chat_id))
        return False
    state = json.loads(kept or "{}")
    shown, last = state.get("shown") or [], state.get("last") or []
    newest, other = await _newest(pool, job.chat_id)
    quote = str((job.raw_update or {}).get("reply_to") or "").strip()
    ours = bool(quote) and await _answers_us(pool, job.chat_id, quote)
    foreign = bool(quote) and not ours
    # What he read last is ours. Otherwise «10» may be the hour for a visit that he was asked about a minute ago.
    here = ours if quote else newest <= (state.get("seen") or 0) if kept else await _ours_was_last(pool, job.chat_id)
    work = bool(_WORK.search(said)) and not sure
    if not named and (work or foreign or not here and (_SHORT.fullmatch(said) or _YES.fullmatch(said))):
        return False

    async def stay(people: list[dict], about: list[dict] | None = None, offer: bool = False, ids: list[int] | None = None) -> None:
        """The mode goes on. A number means a line of this list, «он» means the people of the last answer."""
        await redis.set_cached(_state(job.chat_id), json.dumps({
            "shown": ids or [person["chat_id"] for person in people[:SHOWN]] or shown, "seen": newest, "offer": offer,
            "last": last if about is None else [person["chat_id"] for person in about[:3]]}), SECONDS)

    if _END.fullmatch(said) and not foreign:
        await redis.delete_cached(_state(job.chat_id))
        return await _say(pool, sender, job, "Вышел из переписок. Снова жду команды по заказам и замерам.")
    people = await store.people(pool)
    talked = [person for person in people if person["chat_id"] in last]
    chosen: list[dict] = []
    if _YES.fullmatch(said) and state.get("offer") and talked:
        chosen = talked
    elif _THANKS.fullmatch(said) and here:
        await stay([])
        return await _say(pool, sender, job, "Пожалуйста. Можно спросить о другом клиенте или написать «закончить».")
    elif _SHORT.fullmatch(said):
        await stay([])
        waits = await pool.fetchval("SELECT true FROM measurements WHERE status IN ('scheduled', 'confirmed') AND scheduled_time > now() LIMIT 1")
        return await _say(pool, sender, job, (
            "Если это ответ по замеру, напишите «подтверждаю», «отклоняю» или другое время. Если о переписках, напишите номер из списка." if waits
            else "Хорошо. Можно спросить о другом клиенте или написать «закончить»."))
    elif OPENS.fullmatch(said) and not foreign:
        if talked and here and _THIS_ONE.search(said):
            chosen = talked
        else:
            clients = [person for person in people if not person["colleague"]]
            await redis.delete_cached(as_client_key(job.phone_e164 or str(job.chat_id)))
            await stay(clients, [])
            return await _say(pool, sender, job, (_list("Последние переписки", clients) + (
                "\n\nНапишите номер, и я пришлю всю переписку файлом. Можно спросить и словами: «кто писал сегодня», «кто получил расчёт и пропал», "
                "«чего хотел второй». Выйти: «закончить».")) if clients else "Клиенты ещё не писали.")
    elif named or here:
        number = _NUMBER.fullmatch(said)
        if number and 1 <= int(number[1]) <= len(shown):
            chosen = [person for person in people if person["chat_id"] == shown[int(number[1]) - 1]]
        elif len(found := _by_phone(said, people)) == 1:
            chosen = found
    if chosen:
        await stay([], chosen)
        return await _show(pool, sender, job, chosen)
    try:
        action, chosen, title = await ask.choose(said, people, shown, other, quote, last)
        if action == "other" and not sure:
            return False
        if action == "about" and chosen:
            answer = await ask.about(pool, said, chosen)
            chosen = chosen[:3]
            # Somebody outside the list gets the next free number, the numbers on his screen stay as they are.
            lines = [*shown, *(person["chat_id"] for person in chosen if person["chat_id"] not in shown)]
            await stay([], chosen, offer=True, ids=lines)
            names = ", ".join(person["name"] or person["phone"] for person in chosen)
            numbers = " или ".join(f"«{lines.index(person['chat_id']) + 1}»" for person in chosen)
            return await _say(pool, sender, job, f"<b>{names}.</b> {answer}\n\nВсю переписку пришлю, если напишете {numbers}.")
        if action == "show" and chosen:
            await stay([] if shown else chosen, chosen)
            return await _show(pool, sender, job, chosen)
    except Exception as exc:
        if not sure and (work or foreign):
            return False  # It may be an answer to a client. The usual way reads it or says that it could not.
        await stay([])
        if isinstance(exc, OutOfQuota):
            return await _say(pool, sender, job, f"Лимит закончился, вопросы словами снова пойму около {clock(until(exc.seconds))}. Сейчас работает "
                                                 "простое: «переписки», номер из списка или телефон клиента.")
        logger.warning("chats_question_failed", extra={"error_type": type(exc).__name__, "error": str(exc)[:200]})
        return await _say(pool, sender, job, "Не получилось ответить. Напишите ещё раз, или номер из списка, или телефон клиента.")
    if action == "other":  # The model of the commands sent him here, and still nothing fits: the plain list helps more than «не понял».
        chosen, title = [person for person in people if not person["colleague"]], "Последние переписки"
    await stay(chosen, [])
    return await _say(pool, sender, job, _list(title or "Нашёл", chosen, len(people) <= ask.ROWS) + ("\n\nНапишите номер, и я пришлю всю переписку." if chosen else ""))
