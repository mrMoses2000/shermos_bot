"""Works on design projects: fetches files, reads them, talks with the master, waits for pictures and sends the document.

A service of its own, so that hours of reading never hold up a client. Start: python -m src.projects.worker
"""
from __future__ import annotations

import asyncio
import filecmp
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp

from src.bot.sender_common import send_and_record
from src.bot.whatsapp_sender import WhatsAppSender
from src.config import settings
from src.db import postgres
from src.engine import example
from src.engine.business import get_policy
from src.engine.pricing_cache import pricing_cache
from src.llm.quota import OutOfQuota, clock, until
from src.projects import ask, inbox, materials, reader, sheets, store, talk
from src.projects.ask import Reserved, Unreachable
from src.projects.estimate import price_project
from src.projects.materials import small
from src.projects.pdf import build, usd
from src.projects.spec import Item, clip
from src.projects.words import pieces, sheets as sheets_word
from src.utils.logger import setup_logger

logger = setup_logger(__name__)
PAUSE = 2
MORE_FILES_SECONDS = 60      # Time to send the second file of the same project.
PICTURE_SECONDS = 15
PATIENCE = 3 * 3600          # After that a document goes out without the pictures that are missing.
MAX_TRIES = 3
AWAY_SECONDS = 300
STRANGER_SECONDS = 1800      # The project of somebody who is not in the staff list waits.
_LASTING = re.compile(r"дальнейш|всегда|запомн|впредь|на\s+будущее|теперь|кажд|больше\s+(?:так\s+)?не|забудь|отмени|правил|постоянно|никогда|по\s+умолчанию", re.I)
_MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()


class Later(Exception):
    """Nothing is wrong, the task only has to wait."""

    def __init__(self, seconds: float):
        self.seconds = seconds


async def say(pool, sender, project: dict, text: str, key: str) -> None:
    """Once per key, also after a restart in the middle."""
    try:
        new = await send_and_record(pool, sender, "", project["chat_id"], text, bot_type="manager",
                                    idempotency_key=f"project:{project['id']}:{key}")
    except (RuntimeError, OSError, TimeoutError, aiohttp.ClientError) as exc:
        logger.info("project_message_later", extra={"key": key, "error_type": type(exc).__name__})
        new = True  # The row is in the outbox, the bot sends it itself.
    if new:
        await store.say(pool, project["id"], "assistant", text)


class Closed(Exception):
    """The master began another project, nobody needs this work any more."""


async def _deliver(pool, task: dict, mark: str, send) -> bool:
    """Send a picture or a document. ``send`` makes the call.

    The mark comes after the sending: when the program is stopped in between, the master gets the same file twice, and not never.
    """
    if task["state"].get(mark):
        return False
    await send()
    return await _once(pool, task, mark)


async def _once(pool, task: dict, mark: str) -> bool:
    """True for the first time only."""
    if task["state"].get(mark):
        return False
    task["state"][mark] = True
    await store.keep_state(pool, task["id"], task["state"])
    return True


# Files

def _same_file(folder, new, files: list[dict]) -> str | None:
    return next((one["name"] for one in files if one["name"] != new.name and (folder / one["name"]).is_file()
                 and filecmp.cmp(folder / one["name"], new, shallow=False)), None)


async def fetch(pool, sender, task: dict, project: dict) -> None:
    document = task["payload"].get("document")
    if not document:  # Done before a restart.
        return None
    folder, name = store.folder(project["id"]), f"{task['id']}.pdf"
    if len([file for file in await store.files(pool, project["id"]) if file["name"] != name]) >= reader.MAX_FILES:
        return await say(pool, sender, project, (
            f"Файл «{document['title']}» не взял: в проекте уже {reader.MAX_FILES} файлов, больше не открою. "
            "Соедините оставшиеся листы в один PDF и начните с ним «новый проект»."), f"file:{task['id']}")
    try:
        size = await inbox.fetch(document, folder / name)
        pages = await asyncio.to_thread(sheets.texts, folder / name)
    except ValueError as exc:
        (folder / name).unlink(missing_ok=True)
        logger.warning("project_file_refused", extra={"task": task["id"], "error": str(exc)[:200]})
        reason = ("он больше 150 МБ. Разделите его на части" if "too big" in str(exc) else
                  "в нём слишком много страниц, больше 400. Разделите его на части" if "too many pages" in str(exc) else
                  "он не открывается. Проверьте, что это обычный PDF без пароля, и пришлите ещё раз")
        return await say(pool, sender, project, f"Не могу взять файл «{document['title']}»: {reason}.", f"file:{task['id']}")
    if twin := await asyncio.to_thread(_same_file, folder, folder / name, await store.files(pool, project["id"])):
        (folder / name).unlink(missing_ok=True)
        again = await store.read_again(pool, project["id"], twin)
        return await say(pool, sender, project, f"Файл «{document['title']}» уже есть в проекте. " + (
            "Продолжаю читать с места остановки." if again else "Второй раз не читаю. Если нужно с чистого листа, напишите «новый проект» и пришлите его снова."),
            f"file:{task['id']}")
    (folder / f"{name}.json").write_text(json.dumps(pages, ensure_ascii=False))
    await store.add_file(pool, project["id"], "pdf", name, document["title"], len(pages))
    logger.info("project_file_stored", extra={"project": project["id"], "pages": len(pages), "size": size})
    await say(pool, sender, project, f"Открыл «{document['title']}», {sheets_word(len(pages))}. Начинаю искать перегородки и душевые.", f"file:{task['id']}")
    if not await pool.fetchval("""UPDATE project_tasks SET run_after=now() + $2 * interval '1 second'
                                  WHERE project_id=$1 AND kind='read' AND status='pending' AND NOT state ? 'files'
                                  RETURNING true""", project["id"], float(MORE_FILES_SECONDS)):
        await store.add_task(pool, project["id"], "read", delay=MORE_FILES_SECONDS)


async def read(pool, sender, task: dict, project: dict) -> None:
    files = await store.files(pool, project["id"])
    if "files" not in task["state"]:  # A file that comes later is read by a task of its own.
        taken = {name for row in await pool.fetch("""SELECT state->'files' AS names FROM project_tasks
                 WHERE project_id=$1 AND kind='read' AND status<>'failed' AND id<>$2""", project["id"], task["id"]) for name in row["names"] or []}
        task["state"]["files"] = [file["name"] for file in files if file["name"] not in taken]
        await store.keep_state(pool, task["id"], task["state"])
    if not task["state"]["files"]:
        return None
    book = reader.Book(store.folder(project["id"]), files, task["state"]["files"])
    await materials.reload(pool)

    async def keep(state: dict) -> None:
        for told in ("told_limit", "told_away"):  # The next pause is a new one, the master hears about it again.
            state.pop(told, None)
        if not await store.went_on(pool, task["id"], state):
            raise Closed
        task["attempts"] = 1
        await materials.reload(pool)  # Reading takes hours, every question names what is on sale now.

    async def tell(_key: str, total: int, groups: list[dict]) -> None:
        places = "; ".join(dict.fromkeys(group["place"] for group in groups))
        await say(pool, sender, project, (
            f"Просмотрел {sheets_word(total)}. Подробно читаю: {places}. Каждое место проверяю дважды, это может занять "
            f"{max(1, round(len(groups) * 8 / 60))}–{max(2, round(len(groups) * 16 / 60))} ч. Напишу сам."), f"sorted:{task['id']}")

    async def known() -> list[dict]:
        return (await store.get(pool, project["id"]))["items"]

    rules = [rule["text"] for rule in await store.rules(pool)]
    rules += [f"только в этом проекте: {words}" for words in await _wishes(pool, task, project)]
    found = await reader.read(book, task["state"], keep, tell, rules, bool(task["payload"].get("anyway")), known)
    if not task["state"].get("saved"):
        async with pool.acquire() as conn, conn.transaction():
            project = await store.locked(conn, project["id"])
            number, entries, added, same = project["next_number"], [dict(entry) for entry in project["items"]], [], []
            for index, item in enumerate(found["items"]):
                twin = next((entry for entry in entries if entry["number"] == found["twins"].get(index)), None)
                if twin and twin["number"] not in added:
                    same.append(_same(twin, Item.model_validate(item)))
                    continue
                item = _suspect(ask.doubtful(item, rules), number, [entry for entry in entries if entry["number"] not in (*task["state"].get("known", []), *added)])
                entries.append({"number": number, "item": item})
                added.append(number)
                number += 1
            await store.save_items(conn, project["id"], entries, number, [*project["doubts"], *found["doubts"]])
            if found["title"] and not project["title"]:
                await conn.execute("UPDATE projects SET title=$2 WHERE id=$1", project["id"], found["title"])
            task["state"].update(saved=True, added=added, same=same)
            await store.keep_state(conn, task["id"], task["state"])
    project = await store.get(pool, project["id"])
    await report(pool, sender, task, project, found, book)


async def _wishes(pool, task: dict, project: dict) -> list[str]:
    """What the master wrote with these files, and before there was anything to correct.

    Later words are corrections of the list («убери вторую»). They must not reach the sheets that are still unread.
    """
    kept = task["state"].setdefault("wishes", [row["words"] for row in await pool.fetch(
        """SELECT payload->>'caption' AS words FROM project_tasks WHERE project_id=$1 AND kind='fetch' AND id::text || '.pdf' = ANY($2::text[])
           AND coalesce(payload->>'caption', '') <> '' ORDER BY id""", project["id"], task["state"]["files"])])
    if not project["items"]:
        kept += [one["text"] for one in await store.talk(pool, project["id"]) if one["role"] == "master" and one["text"] not in kept]
        del kept[:-10]
    await store.keep_state(pool, task["id"], task["state"])
    return kept


def _suspect(item: dict, number: int, others: list[dict]) -> dict:
    """The master added something in words while the sheets were read. Maybe it is the same partition."""
    new = Item.model_validate(item)
    for entry in others:
        old = Item.model_validate(entry["item"])
        if (new.mark and new.mark.casefold() == old.mark.casefold()) or (new.kind, new.size_text()) == (old.kind, old.size_text()):
            new.ask = [*new.ask, f"Похоже на {talk.label(entry['number'], old)}. Если это одно и то же изделие, напишите «убери №{number}»."]
            return new.model_dump()
    return item


def _same(entry: dict, new: Item) -> str:
    """The same partition in another file is not counted twice. A different size becomes a question."""
    old = Item.model_validate(entry["item"])
    # Whether we make it and how it is shown is the master's word, a sheet cannot change it.
    changed = "; ".join(talk.difference(old, new.model_copy(update={"guess": old.guess, "view": old.view})))
    if changed:
        old.ask = [*old.ask, f"В другом файле{f' (лист {new.sheets})' if new.sheets else ''} иначе: {clip(changed, 300)}. Что верно?"]
        entry["item"] = old.model_dump()
    return talk.label(entry["number"], old) + (f": в новом файле {changed}" if changed else "")


async def report(pool, sender, task: dict, project: dict, found: dict, book) -> None:
    if not found["items"]:
        text = "В этих файлах не нашёл ни лофта, ни душевых."
        text += " Есть места, про которые не уверен, пришлю их картинками." if found["doubts"] else " Если они там есть, напишите, на каком листе."
        await say(pool, sender, project, text, f"found:{task['id']}")
    else:
        await materials.reload(pool)
        rows = [f"{talk.label(number, item)} — {item.size_text()}" + (f", {item.count} шт." if item.count > 1 else "") + f", {talk.price(item, pricing_cache)}"
                for number, item in store.positions(project) if number in task["state"]["added"]]
        total, more = usd(sum(_totals(project))), len(project["items"]) > len(rows)
        text = f"Нашёл {'ещё ' if more else ''}{pieces(len(rows))}:\n\n" + "\n".join(rows) if rows else "Новых изделий в этом файле нет."
        if task["state"]["same"]:
            text += "\n\nУже есть в проекте, второй раз не считаю:\n" + "\n".join(task["state"]["same"])
        star = f"\n\n{words}" if (words := _unsure(project)) else ""
        await say(pool, sender, project, f"{text[:3400 - len(star)]}{star}\n\nВсего {'в проекте ' if more else ''}{total}. Рисую каждое и пришлю PDF с чертежами и сметой. "
                  "Если что-то не так, пишите сразу, поправлю.", f"found:{task['id']}")
        questions = [f"№{number}. {question}" for number, item in store.positions(project) for question in item.ask]
        if questions:
            await say(pool, sender, project, "Что нужно уточнить:\n\n" + "\n".join(questions)[:3500], f"ask:{task['id']}")
        for _, item in store.positions(project):
            await store.order_picture(pool, item)
        await store.add_task(pool, project["id"], "document", {"key": f"read-{task['id']}"})
    if rest := found["doubts"][8:]:
        await say(pool, sender, project, "Ещё не вошли в смету эти места, напишите, если что-то из них делаем:\n\n" + "\n".join(
            f"• {doubt['what']}" + (f" (страница {doubt['sheet']})" if doubt["sheet"] else "") for doubt in rest)[:3500], f"rest:{task['id']}")
    for index, doubt in enumerate(found["doubts"][:8]):
        words = f"Не вошло в смету: {doubt['what'].rstrip('. ')}." + (f" {why}." if (why := doubt["why"].replace(", в смету не вошло", "").rstrip(". ")) else "") + " Делаем? Напишите, добавлю."
        if sheet := book.name(doubt["sheet"]):
            image = await book.images([sheet], 1700, False)
            path = store.folder(project["id"]) / f"doubt-{task['id']}-{index}.jpg"
            path.write_bytes(image[f"{sheet}.jpg"])
            if await _deliver(pool, task, f"doubt{index}", lambda: sender.send_photo("", project["chat_id"], str(path), caption=words)):
                await store.say(pool, project["id"], "assistant", f"[Страница {sheet}] {words}")
        else:
            await say(pool, sender, project, words, f"doubt:{task['id']}:{index}")


def _unsure(project: dict) -> str:
    """What the master has to decide: the disputed products and what they cost."""
    rows = [(number, sum(_totals({"items": [entry]}))) for entry in project["items"] for number in [entry["number"]] if Item.model_validate(entry["item"]).guess]
    if not rows:
        return ""
    priced, bare = [row for row in rows if row[1]], ", ".join(f"№{number}" for number, cost in rows if not cost)
    end = "Если {} не делаем, напишите «убери спорные».".format("её" if len(rows) == 1 else "их")
    if not priced:
        return f"{'Спорная позиция' if len(rows) == 1 else 'Спорные позиции'} {bare}, в прайсе такой ставки нет. {end}"
    names, cost = ", ".join(f"№{number}" for number, _ in priced), usd(sum(cost for _, cost in priced))
    first = (f"Спорная позиция {names}, цена предварительная: {cost}." if len(rows) == 1 else
             f"Спорные позиции {names}, цена предварительная{', вместе' if len(priced) > 1 else ''}: {cost}.")
    return f"{first} {f'Без цены {bare}. ' if bare else ''}{end}"


def _totals(project: dict) -> list:
    out = []
    for _, item in store.positions(project):
        try:
            out.append(price_project([item], pricing_cache)["total"])
        except ValueError:
            pass
    return out


# Talk

async def converse(pool, sender, task: dict, project: dict) -> None:
    payload = task["payload"]
    await sender.send_chat_action("", project["chat_id"])
    if await _once(pool, task, "heard"):
        await store.say(pool, project["id"], "master", (payload.get("text") or "") + (" [прислал фото]" if payload.get("image") else ""))
    if "answer" not in task["state"]:
        await materials.reload(pool)
        files = await store.files(pool, project["id"])
        book = reader.Book(store.folder(project["id"]), files) if files else None
        photo = example.path_of(payload.get("image")) if payload.get("image") else None
        messages = (await store.talk(pool, project["id"]))[:-1]
        answer = await talk.turn(project, await store.rules(pool), messages, payload, await _status(pool, project), pricing_cache,
                                       photo.read_bytes() if photo else None, book, bool(payload.get("anyway")))
        await materials.reload(pool)  # The answer took minutes.
        # Together: a restart after this must not add the same partition twice. Reading may have found more in the meantime.
        async with pool.acquire() as conn, conn.transaction():
            done = talk.apply(await store.locked(conn, project["id"]), answer, pricing_cache)
            await store.save_items(conn, project["id"], done["items"], done["next_number"], done["doubts"])
            lasting = bool(_LASTING.search(payload.get("text") or ""))  # Only the master makes rules, not a sheet or a quote.
            kept = [str(rule).strip()[:400] for rule in answer.get("rules") or [] if len(str(rule).strip()) >= 5][:3] if lasting else []
            for rule in kept:
                await store.add_rule(conn, rule, project["chat_id"])
            forgotten = [text for number in (answer.get("forget") or [] if lasting else []) if isinstance(number, int) and (text := await store.forget_rule(conn, number))]
            text = str(answer.get("reply") or "").strip() or ("Готово." if done["lines"] else "Не понял, напишите чуть подробнее.")
            text += ("\n\n" + "\n".join(done["lines"])) if done["lines"] else ""
            text += "".join(f"\n\nЗапомнил на все проекты: {rule}" for rule in kept) + "".join(f"\n\nБольше так не делаю: {rule}" for rule in forgotten)
            text += "\n\nЧасть правок не получилась: " + "; ".join(done["wrong"])[:300] if done["wrong"] else ""
            task["state"]["answer"] = {"text": text[:4000], "show": done["show"], "document": bool(answer.get("document"))}
            await store.keep_state(conn, task["id"], task["state"])
            by_number = {entry["number"]: Item.model_validate(entry["item"]) for entry in done["items"]}
            for number in done["show"]:
                await store.order_picture(conn, by_number[number])
            if done["show"]:
                await store.add_task(conn, project["id"], "show", {"numbers": done["show"]})
            if answer.get("document") and done["items"]:
                for item in by_number.values():
                    await store.order_picture(conn, item)
                await store.add_task(conn, project["id"], "document")
    await say(pool, sender, project, task["state"]["answer"]["text"], f"talk:{task['id']}")


async def _status(pool, project: dict) -> str:
    out = []
    if await store.has_task(pool, project["id"], "fetch"):
        out.append("открываю присланный файл")
    row = await pool.fetchrow("""SELECT t.state, t.status, (SELECT count(*) FROM project_tasks o WHERE o.kind='read' AND o.status='running'
                                   AND o.project_id<>t.project_id) AS others
                                 FROM project_tasks t WHERE t.project_id=$1 AND t.kind='read' AND t.status IN ('pending', 'running')
                                 ORDER BY t.id LIMIT 1""", project["id"])
    if row and row["status"] == "pending" and row["state"].get("told_limit"):
        out.append(f"лимит модели кончился, чтение листов продолжу сам около {row['state'].get('limit_at') or 'его обновления'}")
    elif row and row["status"] == "pending" and row["others"]:
        out.append("файл в очереди, сейчас читаю другой проект, потом сразу этот")
    elif row:
        state = row["state"]
        ready = sum("second" in one for one in state.get("read", {}).values())
        out.append(f"читаю листы, готово мест {ready} из {len(state['groups'])}" if state.get("groups") else "просматриваю страницы проекта")
    if await store.has_task(pool, project["id"], "show", "document"):
        out.append("рисую картинки")
    return ", ".join(out) or "ничего не рисую и не читаю, жду сообщений"


# Pictures and the document

async def show(pool, sender, task: dict, project: dict) -> None:
    await materials.reload(pool)
    now = dict(store.positions(project))
    waiting, missing = 0, []
    for number in task["payload"]["numbers"]:
        if number not in now or task["state"].get(str(number)):
            continue
        item = now[number]
        picture = (await store.pictures(pool, [key := store.picture_key(store.picture_job(item))])).get(key)
        if not picture:  # Changed again in the meantime.
            await store.order_picture(pool, item)
            waiting += 1
        elif picture["status"] == "ready":
            caption = f"{talk.label(number, item)}. {item.size_text()}, {talk.price(item, pricing_cache)}"
            if await _deliver(pool, task, str(number), lambda: sender.send_photo("", project["chat_id"], picture["path"], caption=caption)):
                await store.say(pool, project["id"], "assistant", f"[Картинка] {caption}")
        elif picture["status"] == "failed":
            if await _once(pool, task, str(number)):
                await say(pool, sender, project, f"{talk.label(number, item)}: картинку нарисовать не получилось. Размеры и смета от этого не меняются. "
                                                 "Если нужна именно картинка, напишите разработчику.", f"show:{task['id']}:{number}")
        else:
            waiting += 1
        if not task["state"].get(str(number)):
            missing.append(number)
    if waiting and _age(task) < PATIENCE:
        raise Later(PICTURE_SECONDS)
    if waiting:
        names = ", ".join(f"№{number}" for number in missing)
        await say(pool, sender, project, f"Картинки {names} всё ещё нет: компьютер, который рисует, не отвечает. Размеры и смета от этого не меняются. "
                                         f"Напишите позже «покажи {names}».", f"show:{task['id']}:late")


def _age(task: dict) -> float:
    return (datetime.now(task["created_at"].tzinfo) - task["created_at"]).total_seconds()


def _outside() -> str:
    """What the sum does not hold, by the price list: the handle when it has a price, and services that every client pays."""
    handle = pricing_cache.get_addon_price("handle")
    names = ["доставка", "установка", *(["ручка"] if handle else []), *(
        small(row["name"]) for row in pricing_cache.services() if (row.get("metadata") or {}).get("mode") == "always" and float(row["amount"]))]
    *first, last = dict.fromkeys(names)
    words = f"{', '.join(first)} и {last} в смету не входят."
    return ("" if handle else "Ручка входит в цену. ") + words[0].upper() + words[1:]


async def document(pool, sender, task: dict, project: dict) -> None:
    if await pool.fetchval("""SELECT true FROM project_tasks WHERE project_id=$1 AND kind='document' AND status='pending' AND id > $2
                              LIMIT 1""", project["id"], task["id"]):
        return None  # A newer one says everything.
    items = [item for _, item in store.positions(project)]
    if not items:
        return None
    await materials.reload(pool)
    jobs = [store.picture_key(store.picture_job(item)) for item in items]
    pictures = await store.pictures(pool, jobs)
    missing = [index for index, key in enumerate(jobs) if key not in pictures]
    for index in missing:
        await store.order_picture(pool, items[index])
    if (missing or any(one["status"] in ("pending", "rendering") for one in pictures.values())) and _age(task) < PATIENCE:
        raise Later(PICTURE_SECONDS)
    priced, left, keys = [], [], []
    for (number, item), key in zip(store.positions(project), jobs):
        try:
            priced.append((number, item, price_project([item], pricing_cache)["total"]))
            keys.append(key)
        except ValueError as why:
            left.append(f"{talk.label(number, item)}, {why}")
    if not priced:
        return await say(pool, sender, project, "Смету собрать не из чего, цены нет:\n\n" + "\n".join(left)[:3400]
                         + "\n\nНазовите цену за м² в кабинете или напишите, на что заменить материал.", f"doc:{task['id']}")
    chosen = [item for _, item, _ in priced]
    result = price_project(chosen, pricing_cache)
    ready = {index: Path(pictures[key]["path"]) for index, key in enumerate(keys, 1) if key in pictures and pictures[key]["status"] == "ready"}
    today = datetime.now(ZoneInfo(settings.timezone))
    percent, threshold = pricing_cache.get_volume_discount()
    notes = ["Размеры взяты с листов проекта. Перед изготовлением каждый проём нужно замерить.", _outside(),
             f"Цены по прайсу от {today.day} {_MONTHS[today.month - 1]} {today.year} года."
             + (f" Скидка {percent * 100:g} % действует на изделие больше {threshold:g} м².".replace(".", ",", ("." in f"{percent * 100:g}")) if percent else "")]
    if unsure := [(number, total) for number, item, total in priced if item.guess]:
        names, cost = ", ".join(f"№{number}" for number, _ in unsure), usd(sum(total for _, total in unsure))
        notes.append(f"* Спорная позиция {names}: цена предварительная, {cost}, в итог вошла." if len(unsure) == 1 else
                     f"* Спорные позиции {names}: цена предварительная, вместе {cost}, в итог вошли.")
    if left:
        notes.append("Без цены, в сумму не вошли: " + "; ".join(left) + ".")
    title = project["title"] or "Перегородки по проекту"
    target = store.folder(project["id"]) / f"result-{task['id']}.pdf"
    cover = ready.get(max(ready, key=lambda index: chosen[index - 1].area)) if ready else None
    await asyncio.to_thread(build, str(target), title, "Проект", f"{today.day} {_MONTHS[today.month - 1]} {today.year}", chosen, result, ready, notes,
                            cover, (await get_policy(pool))["usd_kgs"], [number for number, _, _ in priced])
    if not task["state"].get("sent"):
        caption = f"{pieces(len(chosen))}, всего {usd(result['total'])}. Чертежи, как это будет выглядеть, и смета."
        caption += f" Без картинки: {', '.join('№' + str(priced[index][0]) for index in range(len(chosen)) if index + 1 not in ready)}." if len(ready) < len(chosen) else ""
        caption += clip(f" Без цены, в сумму не вошли: {'; '.join(left)}.", 500) if left else ""
        await _deliver(pool, task, "sent", lambda: sender.send_document(project["chat_id"], target, "Перегородки и смета.pdf", caption))
        await store.say(pool, project["id"], "assistant", f"[PDF] {caption}")


KINDS = {"fetch": fetch, "read": read, "talk": converse, "show": show, "document": document}


async def once(pool, sender, long: bool) -> bool:
    task = await store.take_task(pool, long)
    if not task:
        return False
    project = await store.get(pool, task["project_id"])
    if project["status"] == "open" and not store.is_staff(project["chat_id"]):
        # He has left the company, or it is a client's number, or the list has a mistake. Nothing is said and nothing is lost.
        logger.warning("project_of_a_stranger_waits", extra={"project": project["id"]})
        await store.later(pool, task["id"], STRANGER_SECONDS)
        return True
    if project["status"] == "closed":
        await store.finish(pool, task["id"], "closed")
        return True
    try:
        await KINDS[task["kind"]](pool, sender, task, project)
        await store.finish(pool, task["id"])
    except Closed:
        await store.finish(pool, task["id"], "closed")
    except Later as exc:
        await store.later(pool, task["id"], exc.seconds)
    except OutOfQuota as limit:
        kept = isinstance(limit, Reserved)
        # Look again every half hour: the owner may have bought more.
        await store.later(pool, task["id"], min(limit.seconds + 60, 1800))
        at = clock(until(limit.seconds))
        task["state"]["limit_at"] = at
        if await _once(pool, task, "told_limit"):
            await say(pool, sender, project, (
                f"Остановился: {'недельный' if limit.name == 'Weekly' else 'пятичасовой'} лимит почти кончился, осталось {limit.left} %. Его оставляю клиентам, "
                f"чтобы бот им отвечал. Продолжу сам около {at}.{' Если проект важнее, напишите «продолжай сейчас».' if limit.anyway else ''}" if kept else
                f"У меня закончился лимит, продолжу сам около {at}. Ничего присылать заново не нужно."), f"limit:{task['id']}:{until(limit.seconds):%d%H}{':anyway' if task['payload'].get('anyway') else ''}")
    except Unreachable as exc:  # Not a failure of the task, however long it lasts.
        logger.warning("project_model_away", extra={"task": task["id"], "error": str(exc)[:200]})
        await store.later(pool, task["id"], AWAY_SECONDS)
        if await _once(pool, task, "told_away"):
            await say(pool, sender, project, "Модель сейчас недоступна. Пробую каждые 5 минут и продолжу сам, присылать ничего не нужно.", f"away:{task['id']}:{datetime.now():%d%H%M}")
    except Exception as exc:
        logger.exception("project_task_failed", extra={"task": task["id"], "kind": task["kind"], "attempt": task["attempts"], "error": str(exc)[:300]})
        if task["attempts"] < MAX_TRIES:
            # Hours of reading are worth a longer patience than one message.
            await store.later(pool, task["id"], (300 if task["kind"] == "read" else 30) * task["attempts"], counted=True)
        else:
            await store.finish(pool, task["id"], f"{type(exc).__name__}: {exc}")
            await say(pool, sender, project, {
                "fetch": "Не получилось скачать файл из WhatsApp. Пришлите его, пожалуйста, ещё раз.",
                "read": "Разобрать проект до конца не получилось. Пришлите этот же файл ещё раз, продолжу с места остановки. Если не поможет, "
                        "напишите разработчику, ему видно, где остановилось.",
                "talk": "Не получилось обработать последнее сообщение. Напишите его, пожалуйста, другими словами.",
            }.get(task["kind"], "Не получилось отправить готовое. Напишите «пришли PDF», попробую ещё раз."), f"failed:{task['id']}:{datetime.now():%d%H%M}")
    return True


async def lane(pool, sender, long: bool) -> None:
    clean = False
    while True:
        try:
            if not clean:
                await store.recover(pool, long)
                clean = True
            if await once(pool, sender, long):
                continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("project_lane_error", extra={"error": str(exc)[:300]})
            clean = False
            await asyncio.sleep(10)
        await asyncio.sleep(PAUSE)


async def main() -> None:
    pool = await postgres.create_pool(settings)
    sender = WhatsAppSender(role="manager")
    await sender.start()
    logger.info("project_worker_started")
    try:
        await asyncio.gather(lane(pool, sender, True), lane(pool, sender, False))
    finally:
        await sender.close()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
