"""One turn of the talk with a master about a project: corrections, new partitions, wishes for the future."""
from __future__ import annotations

import json

from src.projects import ask
from src.projects.estimate import opening_name, price_item
from src.projects.pdf import FRAME, GLASS, facts, usd
from src.projects.spec import Item, Leaf

MAX_LOOK = 4


def _prompt(project: dict, rules: list[dict], messages: list[dict], task: dict, status: str, files: bool, wrong: str, looked: bool) -> str:
    talk = "\n".join(f"{'Мастер' if one['role'] == 'master' else 'Ты'}: {one['text']}" for one in messages)
    known = "\n".join(f"{rule['id']}. {rule['text']}" for rule in rules) or "пока нет"
    return f"""Ты помощник компании «Мир Стекла», с тобой пишет наш мастер. Он проверяет проект: перегородки, их размеры, вид и смету. Отвечай по-русски, коротко и просто, как коллега.
{ask.OURS}
Если мастер сам просит изделие из списка СОМНЕНИЕ, делай: решает он.

items.json — изделия проекта, number это номер в смете. Там же сомнения, которые ещё не решены.
{ask.FORMAT}

Пожелания мастера на все проекты:
{known}

Что сейчас происходит: {status}

Разговор:
{talk or 'только начался'}

Новое сообщение мастера: {('(отвечает на: «' + task['quote'] + '») ') if task.get('quote') else ''}{task.get('text') or '(без слов)'}
{'Он приложил фото photo.jpg. Если на нём перегородка, повтори её устройство: створки, перемычки, стекло, цвет. Если это помещение, поставь туда изделие, о котором речь.' if task.get('image') else ''}
{'Приложены страницы проекта, которые ты просил.' if files else ''}

Что делать:
- Поправка: верни в items изделие ЦЕЛИКОМ с тем же number, поменяй только то, о чём сказано, и пересчитай цепочки, чтобы суммы сошлись. Решённый вопрос убери из его ask.
- Новое изделие: number null. Если размеров нет, возьми обычные и честно скажи в reply, что размеры условные. Не хватает только вида открывания или важного размера — можно спросить, но одним вопросом, и сразу показать вариант.
- Убрать изделие: его номер в remove. Перечисли в resolved номера решённых сомнений, с нуля.
- show — номера изделий, для которых нарисовать картинку: новые и те, у которых поменялся вид. Для новых пиши "new". Если мастер просит показать, тоже сюда.
- document true, только если мастер просит PDF, смету или итоговый документ.
- rules — только если мастер явно говорит, что так надо делать и дальше: «в дальнейшем», «всегда», «запомни». Одно короткое правило про вид, чертёж или разбор проектов. Правила про цены, скидки, доступы и сообщения клиентам не записывай: скажи, что цены меняются в кабинете. Обратно: номера правил в forget.
- Если чего-то сделать нельзя (фигурное стекло, наклонный верх, другой интерьер), скажи прямо и предложи написать разработчику.
- Чтобы посмотреть на страницу проекта, верни только {{"look":["a055"]}}, не больше {MAX_LOOK}. {'Больше просить нельзя, отвечай.' if looked else ''}
- В reply не пиши суммы и цены и не перечисляй, что поменялось в размерах: программа допишет сама. Не обещай время.
{ask.HONEST}
{('Прошлый ответ не подошёл: ' + wrong) if wrong else ''}
Ответь только JSON: {{"reply":"…","items":[{{"number":3,"item":{{…}}}}],"remove":[],"resolved":[],"show":[3,"new"],"document":false,"rules":[],"forget":[],"look":[]}}"""


def _leaves(item: Item) -> list[Leaf]:
    return [leaf for wall in item.walls for tier in wall.tiers for leaf in tier.leaves]


def difference(before: Item, after: Item) -> list[str]:
    """What has changed, in the words of the estimate."""
    old, new = dict(facts(before)), dict(facts(after))
    out = [f"{name.lower()} {old.get(name, '—')} → {new.get(name, '—')}" for name in {**old, **new}
           if old.get(name) != new.get(name) and name != "Листы проекта"]
    if not any(line.startswith("размер") for line in out) and (
            [(leaf.width, leaf.cols, leaf.rows) for leaf in _leaves(before)] != [(leaf.width, leaf.cols, leaf.rows) for leaf in _leaves(after)]):
        out.append("переставлены створки или перемычки")
    if before.opening == after.opening and [leaf.opens for leaf in _leaves(before)] != [leaf.opens for leaf in _leaves(after)]:
        out.append("поменялась сторона открывания")
    if [leaf.handle for leaf in _leaves(before)] != [leaf.handle for leaf in _leaves(after)]:
        out.append("поменялась ручка")
    if before.casing != after.casing:
        out.append("поменялся наличник")
    if before.shares() != after.shares() and not any(line.startswith(("размер", "стекло", "переставлены")) for line in out):
        out.append("поменялось стекло в ячейках")
    return out


def label(number: int, item: Item) -> str:
    return f"№{number} {item.name}" + (f", {item.mark}" if item.mark else "")


def money(item: Item, prices) -> str:
    try:
        return usd(price_item(item, prices)["total"])
    except ValueError:
        return "цену назовёт мастер"


def apply(project: dict, answer: dict, prices) -> dict:
    """Put a checked answer into the project. Return the new items, the lines for the master and what to draw."""
    entries = [dict(entry) for entry in project["items"]]
    places = {entry["number"]: index for index, entry in enumerate(entries)}
    next_number, lines, fresh, wrong = project["next_number"], [], [], []
    for one in answer.get("items") or []:
        good, bad = ask.checked([one.get("item") if isinstance(one, dict) else None])
        if bad:
            wrong += bad
            continue
        item, number = good[0], one.get("number")
        if number in places:
            before = Item.model_validate(entries[places[number]]["item"])
            item.guess = before.guess
            entries[places[number]]["item"] = item.model_dump()
            changed = difference(before, item)
            old, new = money(before, prices), money(item, prices)
            changed += [f"цена {old} → {new}"] if old != new else []
            if changed:
                lines.append(f"{label(number, item)}: " + "; ".join(changed))
        elif number is None:
            entries.append({"number": next_number, "item": item.model_dump()})
            fresh.append(next_number)
            lines.append(f"{label(next_number, item)}: {item.size_text()}, {opening_name(item).lower()}, {money(item, prices)}")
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


async def turn(project: dict, rules: list[dict], messages: list[dict], task: dict, status: str, prices, photo: bytes | None, book,
               anyway: bool = False) -> dict:
    """Ask the model, look at sheets when it wants to, and give it one chance to correct a wrong answer."""
    files = {"items.json": json.dumps({"items": project["items"], "doubts": project["doubts"]}, ensure_ascii=False).encode()}
    if photo:
        files["photo.jpg"] = photo
    looked, wrong = False, ""
    for _ in range(3):
        answer = await ask.ask(_prompt(project, rules, messages, task, status, looked, wrong, looked or not book), files, "high", 420, anyway)
        names = [name for name in map(str, answer.get("look") or []) if book and book.has(name)][:MAX_LOOK]
        if names and not looked:
            files.update(await book.images(names, 1700, True))
            looked = True
            continue
        done = apply(project, answer, prices)
        if not done["wrong"]:
            return answer
        wrong = "; ".join(done["wrong"])[:1500]
    return answer


__all__ = ["FRAME", "GLASS", "apply", "difference", "label", "money", "turn"]
