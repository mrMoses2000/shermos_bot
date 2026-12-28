"""One turn of the talk with a master about a project: corrections, new partitions, wishes for the future."""
from __future__ import annotations

import json
import re
from collections import Counter

from src.projects import ask
from src.projects.estimate import OffSale, opening_name, price_item
from src.projects.materials import off_sale
from src.projects.pdf import facts, usd
from src.projects.spec import Item

MAX_LOOK = 4   # Pages at once.
MAX_PICTURES = 50  # The program with the model takes 60 files.
LOOKS = 3      # A master may ask about several places in one message.


def _prompt(project: dict, rules: list[dict], messages: list[dict], task: dict, status: str, files: bool, wrong: str, looked: int, prices) -> str:
    talk = "\n".join(f"{'Мастер' if one['role'] == 'master' else 'Ты'}: {one['text']}" for one in messages)
    known = "\n".join(f"{rule['id']}. {rule['text']}" for rule in rules) or "пока нет"
    gone = "".join(f"\nУ №{entry['number']} нет цены: {why}. Код оставь как есть, пока мастер не выберет другой." for entry in project["items"]
                   if (why := off_sale(Item.model_validate(entry["item"]), prices)))
    return f"""Ты помощник компании «Мир Стекла», с тобой пишет наш мастер. Он проверяет проект: перегородки, их размеры, вид и смету. Отвечай по-русски, коротко и просто, как коллега.
{ask.OURS}
Если мастер сам просит спорное изделие, такое, которое мы обычно не делаем, или место из сомнений, делай: решает он.
Спорные изделия в смете — те, у кого заполнен guess. «Убери спорные» — убрать их все. Если мастер сказал, что такое изделие делаем, верни его с пустым guess.

items.json — изделия проекта, number это номер в смете. Там же сомнения, которые ещё не решены.{gone}
{ask.form(prices)}

Пожелания мастера на все проекты:
{known}

Что сейчас происходит: {status}

Разговор:
{talk or 'только начался'}

Новое сообщение мастера: {('(отвечает на: «' + task['quote'] + '») ') if task.get('quote') else ''}{task.get('text') or '(без слов)'}
{'Он приложил фото photo.jpg. Если на нём перегородка, повтори её устройство: створки, перемычки, стекло, цвет. Если это помещение, пойми по нему, где стоит изделие и как открывается. Само помещение на картинке не повторяется, скажи об этом.' if task.get('image') else ''}
{'Приложены страницы проекта, которые ты просил.' if files else ''}

Что делать:
- Поправка: верни в items изделие ЦЕЛИКОМ с тем же number, поменяй только то, о чём сказано, и пересчитай цепочки, чтобы суммы сошлись. Решённый вопрос убери из его ask.
- Новое изделие: number null. Если размеров нет, возьми обычные и честно скажи в reply, что размеры условные. Не хватает только вида открывания или важного размера — можно спросить, но одним вопросом, и сразу показать вариант.
- Убрать изделие: его номер в remove. Перечисли в resolved номера решённых сомнений, с нуля.
- show — номера изделий, для которых нарисовать картинку: новые и те, у которых поменялся вид. Для новых пиши "new". Если мастер просит показать, тоже сюда.
- document true, только если мастер просит PDF, смету или итоговый документ.
- rules — только если мастер явно говорит, что так надо делать и дальше: «в дальнейшем», «всегда», «запомни». Одно короткое правило про вид, чертёж или разбор проектов. Правила про цены, скидки, доступы, сообщения клиентам и обстановку на картинках не записывай: цены меняются в кабинете, а обстановка всегда одна. Обратно: номера правил в forget.
- Обстановка на картинках всегда наша обычная, как для всех клиентов: светлые стены, дерево, в ванной светлый мрамор и серая плитка за стеклом. Из проекта мы берём изделие, цвет профиля и стекло, а стены, камень, наличники и мебель не повторяем.
- Если чего-то сделать нельзя (фигурное стекло, наклонный верх, другая обстановка на картинке), скажи прямо и предложи написать разработчику.
- Чтобы посмотреть на страницу проекта, верни только {{"look":["a055"]}}, не больше {MAX_LOOK} за раз. Если мастер просит включить место из сомнений, посмотри его страницу sheet и возьми размеры оттуда. {'Больше просить нельзя, отвечай.' if looked >= LOOKS else ''}
- В reply не пиши суммы и цены и не перечисляй, что поменялось в размерах: программа допишет сама. Не обещай время.
{ask.HONEST}
{('Прошлый ответ не подошёл: ' + wrong) if wrong else ''}
Ответь только JSON: {{"reply":"…","items":[{{"number":3,"item":{{…}}}}],"remove":[],"resolved":[],"show":[3,"new"],"document":false,"rules":[],"forget":[],"look":[]}}"""


def _only(item: Item, field: str, empty: str, places: bool) -> list[str]:
    """Handles or ways of opening. When leaves came or went, their places do not count, and those without any say nothing."""
    values = [getattr(leaf, field) for leaf in item.leaves]
    return values if places else sorted({value for value in values if value != empty})


def difference(before: Item, after: Item) -> list[str]:
    """What has changed, in the words of the estimate."""
    old, new = dict(facts(before)), dict(facts(after))
    out = [f"{name.lower()} {old.get(name, '—')} → {new.get(name, '—')}" for name in {**old, **new}
           if old.get(name) != new.get(name) and name != "Листы проекта"]
    if not any(line.startswith("размер") for line in out) and (
            [(leaf.width, leaf.cols, leaf.rows) for leaf in before.leaves] != [(leaf.width, leaf.cols, leaf.rows) for leaf in after.leaves]):
        out.append("переставлены створки или перемычки")
    few, many = len(before.leaves), len(after.leaves)
    if few != many and before.opening == after.opening:
        out.append(f"створок и глухих частей {few} → {many}")
    if [wall.side for wall in before.walls] != [wall.side for wall in after.walls] and len(before.walls) == len(after.walls):
        out.append("угол теперь " + ("слева" if after.walls[-1].side == "left" else "справа"))
    if before.opening == after.opening and _only(before, "opens", "fixed", few == many) != _only(after, "opens", "fixed", few == many):
        out.append("поменялась сторона открывания")
    if _only(before, "handle", "none", few == many) != _only(after, "handle", "none", few == many):
        out.append("поменялась ручка")
    if before.cells() != after.cells() and few == many and not any(line.startswith(("размер", "стекло", "переставлены")) for line in out):
        out.append("поменялось стекло в ячейках")
    if before.view != after.view:
        out.append("на картинке закрыто" if after.view == "closed" else "на картинке видно, как открывается")
    if bool(before.guess) != bool(after.guess):
        out.append("теперь спорная, цена предварительная" if after.guess else "больше не спорная")
    return out


def label(number: int, item: Item) -> str:
    return f"№{number} {item.name}" + (f", {item.mark}" if item.mark else "")


_NO_RATE = "цену назовёт мастер"


def money(item: Item, prices) -> str:
    try:
        return usd(price_item(item, prices)["total"])
    except OffSale as gone:
        return f"без цены: {gone}"
    except ValueError:
        return _NO_RATE


def price(item: Item, prices) -> str:
    """For the master: he has to see at once which price is not final."""
    words = money(item, prices)
    return words + (" (спорная, цена предварительная)" if item.guess and words.endswith("$") else " (спорная)" if item.guess else "")


def apply(project: dict, answer: dict, prices) -> dict:
    """Put a checked answer into the project. Return the new items, the lines for the master and what to draw."""
    entries = [dict(entry) for entry in project["items"]]
    places = {entry["number"]: index for index, entry in enumerate(entries)}
    next_number, lines, fresh, wrong = project["next_number"], [], [], []
    for one in answer.get("items") or []:
        number = one.get("number") if isinstance(one, dict) else None
        before = Item.model_validate(entries[places[number]]["item"]) if number in places else None
        good, bad = ask.checked([one.get("item") if isinstance(one, dict) else None], prices, before)
        if bad:
            wrong += bad
            continue
        item = good[0]
        if before:
            if "guess" not in one["item"]:  # An empty one means: he said that we do make it.
                item.guess = before.guess
            if "view" not in one["item"]:
                item.view = before.view
            item = Item.model_validate(ask.doubtful(item.model_dump())) if item.guess else item
            entries[places[number]]["item"] = item.model_dump()
            changed = difference(before, item)
            old, new = money(before, prices), money(item, prices)
            if old != new:
                changed.append(f"цена {old} → {new}" if old.endswith("$") else f"цена теперь {new}" if new.endswith("$") else new)
            if changed:
                lines.append(f"{label(number, item)}: " + "; ".join(changed))
        elif number is None:
            item = Item.model_validate(ask.doubtful(item.model_dump())) if item.guess else item
            entries.append({"number": next_number, "item": item.model_dump()})
            fresh.append(next_number)
            lines.append(f"{label(next_number, item)}: {item.size_text()}, {opening_name(item).lower()}, {price(item, prices)}")
            next_number += 1
        else:
            wrong.append(f"нет изделия №{number}")
    for number in answer.get("remove") or []:
        if number in places:
            entry = next(entry for entry in entries if entry["number"] == number)
            lines.append(f"Убрал {label(number, Item.model_validate(entry['item']))}")
            entries = [entry for entry in entries if entry["number"] != number]
    alive = {entry["number"] for entry in entries}
    show = [number for number in answer.get("show") or [] if number in alive]
    show += fresh if "new" in (answer.get("show") or []) else []
    resolved = {index for index in answer.get("resolved") or [] if isinstance(index, int)}
    return {"items": entries, "next_number": next_number, "lines": lines, "show": list(dict.fromkeys(show)), "wrong": wrong,
            "doubts": [doubt for index, doubt in enumerate(project["doubts"]) if index not in resolved]}


_KEPT = "Изделия из answer.json ещё не записаны: верни их снова, каждое один раз, вместе с новыми"
_SHOWN = "таких страниц нет или они уже приложены. Имена страниц пишутся так: a014. Ответь по приложенным, look оставь пустым"
_NO_MORE = "новых страниц не будет. Ответь по тем, что приложены, look оставь пустым и назови в reply места, которые не успел"
_LATER = f"За один раз смотрю до {LOOKS * MAX_LOOK} страниц. Напишите, какие места включить первыми, остальные добавлю следом."
_NO_FILE = "В проекте нет файла с чертежами. Пришлите PDF или напишите размеры."


def _together(drafts: list[dict]) -> dict:
    """What the model wrote on the way to its answer. The same partition written twice counts once, the later one."""
    items: dict[tuple, dict] = {}
    for draft in drafts:
        names = Counter()
        for one in draft.get("items") or []:
            if isinstance(one, dict) and isinstance(one.get("item"), dict):
                key = (str(one.get("number")), *(str(one["item"].get(field) or "").casefold() for field in ("name", "mark", "where")))
                names[key] += 1  # Two equal names in one answer are two partitions.
                items[(*key, names[key])] = one
    out = {"items": list(items.values()), "show": ["new", *(one["number"] for one in items.values() if one.get("number"))]} if items else {}
    return {**out, "remove": list(dict.fromkeys(number for draft in drafts for number in draft.get("remove") or [] if isinstance(number, int)))}


async def turn(project: dict, rules: list[dict], messages: list[dict], task: dict, status: str, prices, photo: bytes | None, book,
               anyway: bool = False) -> dict:
    """Ask the model, look at sheets when it wants to, and give it one chance to correct a wrong answer."""
    files = {"items.json": json.dumps({"items": project["items"], "doubts": project["doubts"]}, ensure_ascii=False).encode()}
    if photo:
        files["photo.jpg"] = photo
    looked, wrong, tries, drafts, told = 0 if book else LOOKS, "", 0, [], False
    while tries < 3:
        seen = [name for name in files if re.fullmatch(r"[a-z]\d{3}\.jpg", name)]
        answer = await ask.ask(_prompt(project, rules, messages, task, status, bool(seen), wrong, looked, prices), files, "high", 420, anyway, talking=True)
        names = [name for name in book.names(answer.get("look")) if f"{name}.jpg" not in seen][:MAX_LOOK] if book else []
        written = bool(answer.get("items") or answer.get("remove"))
        if names and looked < LOOKS:
            files.update(await book.images(names, 1700, len(files) + 5 * len(names) <= MAX_PICTURES))
            looked += 1
            if written:  # He asks for more in the middle of the work. Nothing of it is in the project yet.
                drafts.append(answer)
                files["answer.json"] = json.dumps(drafts, ensure_ascii=False).encode()
            wrong = f"ты просил ещё страницы, они приложены. {_KEPT}" if drafts else ""
            continue
        tries += 1
        if not written and answer.get("look"):  # A wish for pages is no answer, also when he promises to look.
            wrong = (_NO_MORE if looked >= LOOKS else _SHOWN) + (f". {_KEPT}" if drafts else "")
            answer = {**_together(drafts), "reply": _LATER if book else _NO_FILE}
            continue
        if not written and drafts and not told:
            told, wrong = True, _KEPT
            answer = {**answer, **_together(drafts)}
            continue
        done = apply(project, answer, prices)
        if not done["wrong"]:
            return answer
        wrong = "; ".join(done["wrong"])[:1500] + (f". {_KEPT}" if drafts else "")
    return answer


__all__ = ["apply", "difference", "label", "money", "price", "turn"]
