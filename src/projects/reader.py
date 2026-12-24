"""Find our partitions in a design project of hundreds of sheets.

1. The model looks at every page: small pictures and the words of the page. 2. Pages of one place come together.
3. Each place is read with large pictures and the printed sizes. 4. A second, stricter look corrects the first one.
5. Doubles go away. After every answer the state is saved, so a restart goes on from there.
"""
from __future__ import annotations

import asyncio
import json
import re
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from src.projects import ask, sheets
from src.projects.spec import Item, clip, human

THUMB = 430          # Width of one page on an overview.
PER_OVERVIEW = 12
OVERVIEWS = 14       # Pictures in one question.
MAX_GROUPS = 16
NOT_WRITTEN = "Размеры на листе не сошлись, изделие не записано."
NOT_CONFIRMED = "При проверке не подтвердилось, в смету не вошло."
MAX_FILES = 26           # A letter for each.
MAX_SHEETS, MAX_PICTURES = 5, 4
MAX_PLANS = 10           # Plans and lists of doors that are looked at again when pages come together.


def sheet_id(letter: str, page: int) -> str:
    return f"{letter}{page:03d}"


class Book:
    """All files of one project. Pages are called a001, a002 … b001."""

    def __init__(self, folder: Path, files: list[dict], only: list[str] | None = None):
        """``only`` names the files that have to be read. The letters stay the same for the whole project."""
        self.folder = folder
        self.files = {chr(ord("a") + index): file for index, file in enumerate(files[:MAX_FILES])}
        self.pages = {letter: json.loads((folder / f"{file['name']}.json").read_text()) for letter, file in self.files.items()}
        self.wanted = [letter for letter, file in self.files.items() if only is None or file["name"] in only]

    def name(self, raw) -> str:
        """The exact name of a page that the model wrote as «a55», «A055.jpg» or «a055». Empty: there is no such page."""
        match = re.fullmatch(r"\W*([a-z])0*(\d{1,3})(?:-[1-4])?(?:\.\w+)?\W*", str(raw or "").lower())
        return sheet_id(match[1], int(match[2])) if match and 1 <= int(match[2]) <= len(self.pages.get(match[1], ())) else ""

    def names(self, raw) -> list[str]:
        return list(dict.fromkeys(name for one in (raw if isinstance(raw, list) else [raw]) if (name := self.name(one))))

    def numbers(self, name: str) -> list[list]:
        return sheets.numbers(self.pages[name[0]][int(name[1:]) - 1])

    async def images(self, names: list[str], width: int, tiles: bool) -> dict[str, bytes]:
        out = {}
        for letter in sorted({name[0] for name in names}):
            pages = [int(name[1:]) for name in names if name[0] == letter]
            folder = self.folder / f"{letter}-{width}"
            missing = [page for page in pages if not (folder / f"{page:03d}{'-4' if tiles else ''}.jpg").exists()]
            if missing:
                await asyncio.to_thread(sheets.pictures, self.folder / self.files[letter]["name"], folder, missing, width, tiles)
            for page in pages:
                for part in ("", "-1", "-2", "-3", "-4") if tiles else ("",):
                    out[f"{sheet_id(letter, page)}{part}.jpg"] = (folder / f"{page:03d}{part}.jpg").read_bytes()
        return out

    async def overviews(self, letter: str, pages: list[int]) -> dict[str, bytes]:
        """Many small pages on one picture, each with its name."""
        out = {}
        for index in range(0, len(pages), PER_OVERVIEW):
            names = [sheet_id(letter, page) for page in pages[index:index + PER_OVERVIEW]]
            small = await self.images(names, THUMB, False)
            out[f"overview-{names[0]}.jpg"] = await asyncio.to_thread(_overview, names, small)
        return out


def _overview(names: list[str], small: dict[str, bytes]) -> bytes:
    images = [Image.open(BytesIO(small[f"{name}.jpg"])) for name in names]
    height, columns = max(image.height for image in images) + 26, 3
    board = Image.new("RGB", (THUMB * columns, height * ((len(images) + columns - 1) // columns)), "white")
    pen, font = ImageDraw.Draw(board), ImageFont.load_default(22)
    for index, (name, image) in enumerate(zip(names, images)):
        x, y = index % columns * THUMB, index // columns * height
        pen.text((x + 6, y), name, fill="red", font=font)
        board.paste(image, (x, y + 26))
    data = BytesIO()
    board.save(data, "JPEG", quality=82)
    return data.getvalue()


def _rules(rules: list[str]) -> str:
    return "\nПожелания мастера, их выполняй, если они не спорят с размерами на листе:\n" + "\n".join(f"- {rule}" for rule in rules) if rules else ""


def _sort_prompt(names: list[str]) -> str:
    return f"""В папке обзорные картинки overview-*.jpg: страницы дизайн-проекта, над каждой красным её имя. В words.txt слова каждой страницы.
{ask.OURS}

Просмотри ВСЕ картинки до одной ({', '.join(names)}) и words.txt. Выпиши страницы, на которых есть или могут быть наши изделия:
чертежи и ведомости дверей и перегородок, планы, где они отмечены, развёртки стен санузлов и других комнат, где видно стекло в раме, душ или экран у ванны, и визуализации таких мест.
Лучше взять лишнюю страницу, чем пропустить нужную. Развёртки ВСЕХ санузлов с душем или ванной бери всегда.
Ответь только JSON: {{"pages":[{{"page":"a055","kind":"drawing|list|plan|picture","place":"1 этаж, зал","sees":"П-1, раздвижная 3 створки"}}]}}
{ask.HONEST}"""


def _plans(pages: list[dict]) -> list[str]:
    """They show between which rooms a partition stands. Lists of doors first, then plans that name doors or partitions."""
    ranks = {one["page"]: (one["kind"] != "list", not re.search(r"двер|перегород|про[её]м", f"{one['place']} {one['sees']}", re.I))
             for one in pages if one["kind"] in ("list", "plan")}
    return sorted(sorted(ranks, key=ranks.get)[:MAX_PLANS])


def _group_prompt(plans: list[str]) -> str:
    seen = f"\nКартинки {', '.join(name + '.jpg' for name in plans)} — планы и ведомости: посмотри на них, между какими помещениями стоит каждое изделие." if plans else ""
    return f"""В found.json страницы дизайн-проекта, на которых могут быть наши изделия. В words.txt слова ВСЕХ страниц, по ним видно, чья это развёртка.{seen}
{ask.OURS}

Собери их в группы для подробного чтения: в группе одно место или несколько похожих изделий, которые начерчены на одних листах.
- sheets: чертежи, ведомости и развёртки, по которым берут размеры, от 1 до {MAX_SHEETS}. Один лист может быть в нескольких группах.
- Перегородку и дверь видно на развёртках обоих помещений, между которыми они стоят, и размеры часто только на одной из них. Бери развёртки с обеих сторон, даже если такой страницы нет в found.json: найди её по названию помещения в words.txt.
- pictures: визуализации этого места, до {MAX_PICTURES}.
- Групп не больше {MAX_GROUPS}. Каждое изделие должно попасть хотя бы в одну группу. Самые важные листы ставь первыми.
Ответь только JSON: {{"groups":[{{"place":"1 этаж, зал и веранда","look_for":"П-1, П-2","sheets":["a055","a077"],"pictures":["b012"]}}]}}"""


def _files_words(group: dict) -> str:
    return (f"Листы: {', '.join(group['sheets'])}. У каждого листа есть общая картинка, например {group['sheets'][0]}.jpg, четыре увеличенные части "
            f"-1 (верх слева), -2 (верх справа), -3 (низ слева), -4 (низ справа) и файл с напечатанными размерами {group['sheets'][0]}.txt: "
            "в строке x, y в тысячных долях листа от левого верхнего угла и само число."
            + (f" Визуализации: {', '.join(name + '.jpg' for name in group['pictures'])}." if group["pictures"] else ""))


_ONLY_HERE = "Листы других комнат читают отдельно. Если комната видна только на плане, а её вида среди приложенных листов нет, про неё в doubts не пиши."


def _read_prompt(group: dict, rules: list[str]) -> str:
    return f"""Ты замерщик и читаешь листы дизайн-проекта. Место: {group['place']}. Здесь ждём: {group['look_for']}.
{_files_words(group)}
{ask.OURS}

Открой каждый файл. Найди на этих листах ВСЕ наши изделия, даже если их не ждали, и запиши каждое один раз.
Проверь каждую цепочку размеров: сумма частей равна общему размеру. Сверь размеры и открывание на плане, на виде и в ведомости. Цвет стекла и профиля сверь с визуализацией.
{_ONLY_HERE}
{ask.FORMAT}
{ask.HONEST}{_rules(rules)}
Ответь только JSON: {{"items":[…],"doubts":[{{"what":"что это и где","sheet":"a055","why":"почему непонятно"}}]}}"""


def _check_prompt(group: dict, rules: list[str]) -> str:
    return f"""Проверь чужую работу по листам дизайн-проекта. Место: {group['place']}. В items.json изделия, которые выписал помощник. not_written там — изделия, у которых не сошлись размеры: найди каждое на листах и запиши правильно. Проект дорогой, ошибка в размере стоит денег.
{_files_words(group)}
{ask.OURS}

Старайся найти ошибку. Для каждого изделия заново прочитай с листа ширину, высоту, каждую цепочку, число створок, куда они открываются, стекло в каждой ячейке, цвет профиля, расстояние до потолка, поддон и количество. Потом посмотри, не пропущено ли изделие и нет ли лишнего.
{_ONLY_HERE}
{ask.FORMAT}
{ask.HONEST}{_rules(rules)}
Верни полный исправленный список и что поменял: {{"items":[…],"doubts":[…как в items.json…],"changes":["П-2: высота 2400, было 2300, лист 14"]}}. Ответь только JSON."""


def _merge_prompt(known: bool) -> str:
    more = """
В already.json изделия из других файлов, они уже есть в смете. Если новое изделие — то же самое, что одно из них (то же место на том же этаже, обычно та же марка, размер мог поменяться), добавь в ответ "twins":[{"id":7,"already":3}]: id нового и number того. Не уверен — не добавляй.""" if known else ""
    return """В all.json изделия, выписанные с разных листов одного дизайн-проекта, у каждого есть id, и список сомнений. Одно и то же изделие могло попасть туда дважды: та же марка и то же место на том же этаже.
Одинаковые двери в РАЗНЫХ помещениях — это разные изделия, их не объединяй. Если не уверен, не объединяй.
Для повторов назови, какую запись оставить: она точнее и опирается на большее число листов. Сомнения без повторов, и убери те, что уже есть среди изделий.
order — id всех оставшихся изделий по порядку: этаж, потом сначала перегородки, двери, душевые, остальное.
title — короткое имя проекта для обложки, без фамилий, например «Дом у озера».
Ответь только JSON: {"same":[{"keep":3,"drop":[7],"ask":"На листе 10 ширина 3000, на листе 14 — 2950"}],"order":[1,2,3],"doubts":[0,2],"title":""}
doubts — номера сомнений, которые остаются, с нуля. ask пустой, если записи не спорят.""" + more


def _group_files(book: Book, group: dict) -> dict[str, bytes]:
    return {f"{name}.txt": "\n".join(f"{x} {y} {value}" for x, y, value in book.numbers(name)).encode() for name in group["sheets"]}


def unprinted(item: Item, printed: set[int]) -> list[int]:
    """Main sizes that no sheet shows. They were counted, or misread."""
    main = {item.height, *(wall.width for wall in item.walls), *(leaf.width for leaf in item.main_tier.leaves)}
    return sorted(value for value in main if value not in printed)


def _doubts(raw) -> list[dict]:
    return [{key: clip(str(one.get(key) or ""), 300) for key in ("what", "sheet", "why")} for one in raw or [] if isinstance(one, dict) and one.get("what")][:12]


def _names(one) -> list[str]:
    """What tells one partition from another: name, mark and place."""
    return [" ".join(str(one.get(key) or "").casefold().split()) for key in ("name", "mark", "where")] if isinstance(one, dict) else ["?", "", ""]


def _missing(before: list[list[str]], after: list[list[str]], strict: bool = False) -> list[int]:
    """Which of the partitions does the next answer not mention? One entry of it stands for one partition only.

    ``strict``: the same place alone, or the same name alone, is not enough.
    """
    # «П-1» and «П1» are the same mark.
    before, after = ([[name, re.sub(r"[\W_]", "", mark), where] for name, mark, where in some] for some in (before, after))
    rest, free = list(range(len(before))), list(after)
    rules = (lambda a, b: a == b, lambda a, b: a[1] and a[1:] == b[1:], lambda a, b: a[1] and a[1] == b[1],
             lambda a, b: not (a[1] and b[1]) and a[0] == b[0] and a[2] == b[2],  # The mark was found only once.
             lambda a, b: not a[1] and not b[1] and (a[0] == b[0] or a[2] and a[2] == b[2]))
    for same in rules[:-1] if strict else rules:
        for index in list(rest):
            match = next((other for other in free if same(before[index], other)), None)
            if match is not None:
                free.remove(match)
                rest.remove(index)
    return rest


def _split(raw) -> tuple[list[dict], list[str], list[list[str]]]:
    """Partitions that can be drawn, what is wrong with the others, and which ones these are."""
    good, wrong = ask.checked(raw)
    return [item.model_dump() for item in good], wrong, [_names(one) for one in raw or [] if ask.checked([one])[1]] if wrong else []


async def _with_items(prompt: str, files: dict[str, bytes], level: str, anyway: bool) -> dict:
    """An answer whose partitions can be drawn. One chance to correct the sums, and nothing gets lost on the way."""
    answer = await ask.ask(prompt, files, level, 840, anyway)
    (good, wrong, names), doubts = _split(answer.get("items")), _doubts(answer.get("doubts"))
    if wrong:
        again = f"""{prompt}

Ты уже отвечал, ответ в answer.json, но в нём ошибки:
{chr(10).join(wrong)[:4000]}
Вернись к листам, исправь и пришли полный ответ заново, со всеми изделиями."""
        answer = await ask.ask(again, {**files, "answer.json": json.dumps(answer, ensure_ascii=False).encode()}, level, 840, anyway)
        better, still, others = _split(answer.get("items"))
        gone = _missing([_names(item) for item in good] + names, [_names(item) for item in better] + others)
        good, lost = better + [good[index] for index in gone if index < len(good)], [index - len(good) for index in gone if index >= len(good)]
        wrong, names = still + [wrong[index] for index in lost], others + [names[index] for index in lost]
        said = _doubts(answer.get("doubts"))
        doubts = said + [doubt for doubt in doubts if doubt["what"] not in {one["what"] for one in said}]
    return {"items": good, "wrong": wrong, "names": names, "doubts": doubts,
            "changes": [str(one)[:200] for one in answer.get("changes") or []][:20]}


def _compare(first: dict, second: dict, sheet: str) -> None:
    """The check has to say something about every partition of the first look. Nothing disappears silently."""
    old = first.get("names") or [[words, "", ""] for words in first["wrong"]]
    for index in _missing([_names(item) for item in first["items"]] + old, [_names(item) for item in second["items"]] + second["names"]):
        if index < len(first["items"]):
            second["doubts"].append({"what": ask.label(first["items"][index])[:300], "sheet": sheet, "why": NOT_CONFIRMED,
                                     "of": _names(first["items"][index])})
        else:
            second["wrong"].append(first["wrong"][index - len(first["items"])])
            second["names"].append(old[index - len(first["items"])])


async def read(book: Book, state: dict, keep, tell, rules: list[str], anyway: bool = False, known=None) -> dict:
    """``known()`` brings the partitions that are in the project by now, with their numbers. ``keep(state)`` saves the progress, ``tell(key, text)`` writes to the master once per key."""
    found = state.setdefault("found", {})
    for letter in book.wanted:
        pages = book.pages[letter]
        words = sheets.titles(pages)
        for start in range(0, len(pages), PER_OVERVIEW * OVERVIEWS):
            key = f"{letter}{start}"
            if key in found:
                continue
            part = list(range(start + 1, min(len(pages), start + PER_OVERVIEW * OVERVIEWS) + 1))
            files = await book.overviews(letter, part)
            files["words.txt"] = "\n".join(f"{sheet_id(letter, page)}: {words[page - 1]}" for page in part).encode()
            answer = await ask.ask(_sort_prompt([name for name in files if name.endswith(".jpg")]), files, "high", 840, anyway)
            found[key] = [{"page": page, **{name: str(one.get(name) or "")[:160] for name in ("kind", "place", "sees")}}
                          for one in answer.get("pages") or [] if isinstance(one, dict) and (page := book.name(one.get("page")))]
            await keep(state)
    pages = [one for part in found.values() for one in part]
    if not pages:
        return {"items": [], "doubts": [], "title": "", "twins": {}}
    if "groups" not in state:
        words = [f"{sheet_id(letter, page)}: {text[:300]}" for letter in book.wanted for page, text in enumerate(sheets.titles(book.pages[letter]), 1) if text]
        plans = _plans(pages)
        files = {"found.json": json.dumps(pages, ensure_ascii=False).encode(), "words.txt": "\n".join(words).encode(), **await book.images(plans, 1700, False)}
        answer = await ask.ask(_group_prompt(plans), files, "high", 840, anyway)
        state["groups"] = [
            {"place": str(one.get("place") or "")[:120], "look_for": str(one.get("look_for") or "")[:200], "sheets": names[:MAX_SHEETS],
             "pictures": book.names(one.get("pictures"))[:MAX_PICTURES]}
            for one in (answer.get("groups") or [])[:MAX_GROUPS]
            if isinstance(one, dict) and (names := book.names(one.get("sheets")))]
        if not state["groups"]:
            raise ValueError("No groups")
        state["read"] = {}
        await keep(state)
    total = sum(len(book.pages[letter]) for letter in book.wanted)
    await tell("sorted", total, state["groups"])
    for index, group in enumerate(state["groups"]):
        done = state["read"].setdefault(str(index), {})
        if "second" in done:
            continue
        files = {**await book.images(group["sheets"], 1700, True), **await book.images(group["pictures"], 1100, False),
                 **_group_files(book, group)}
        if "first" not in done:
            done["first"] = await _with_items(_read_prompt(group, rules), files, "high", anyway)
            await keep(state)
        first = done["first"]
        if first["items"] or first["doubts"] or first["wrong"]:
            files["items.json"] = json.dumps({"items": first["items"], "doubts": first["doubts"], "not_written": first["wrong"]}, ensure_ascii=False).encode()
            done["second"] = await _with_items(_check_prompt(group, rules), files, "xhigh", anyway)
            _compare(first, done["second"], group["sheets"][0])
        else:
            done["second"] = first
        printed = {value for name in group["sheets"] for _, _, value in book.numbers(name)}
        for item in done["second"]["items"]:
            if missing := unprinted(Item.model_validate(item), printed):
                item["ask"] = [*item["ask"], f"На листах нет подписи {', '.join(map(str, missing))}: размер посчитан, проверьте."][:6]
        await keep(state)
    items = [item for done in state["read"].values() for item in done["second"]["items"]]
    doubts = [{"what": words, "sheet": state["groups"][int(index)]["sheets"][0], "why": NOT_WRITTEN}
              for index, done in state["read"].items() for words in done["second"]["wrong"]]
    doubts += [doubt for done in state["read"].values() for doubt in done["second"]["doubts"]]
    if "merged" not in state:
        # Only now: in the hours of reading the master may have added or removed something.
        known = await known() if known else []
        state["known"] = [entry["number"] for entry in known]
        if len(items) + len(doubts) < 2 and not (items and known):
            return {"items": items, "doubts": [_plain(doubt) for doubt in doubts], "title": "", "twins": {}}
        everything = {"items": [{"id": number, **item} for number, item in enumerate(items, 1)],
                      "doubts": [_plain(doubt) for doubt in doubts]}
        files = {"all.json": json.dumps(everything, ensure_ascii=False).encode()}
        if known:
            files["already.json"] = json.dumps([{"number": entry["number"], **entry["item"]} for entry in known], ensure_ascii=False).encode()
        answer = await ask.ask(_merge_prompt(bool(known)), files, "high", 600, anyway)
        merge(items, doubts, answer)  # An answer that cannot be used is not kept, the next attempt asks again.
        state["merged"] = answer
        await keep(state)
    return merge(items, doubts, state["merged"])


def _numbers(raw) -> list[int]:
    return [one for one in (raw if isinstance(raw, list) else [raw]) if isinstance(one, int) and not isinstance(one, bool)]


def _dicts(raw) -> list[dict]:
    return [one for one in (raw if isinstance(raw, list) else [raw]) if isinstance(one, dict)]


def _plain(doubt: dict) -> dict:
    return {**{key: human(str(doubt[key])) for key in ("what", "why")}, "sheet": doubt["sheet"]}


def merge(items: list[dict], doubts: list[dict], answer: dict) -> dict:
    """The model names the doubles, the code removes them. Nothing disappears without being named."""
    left = {number: dict(item) for number, item in enumerate(items, 1)}
    twins = {one["id"]: one["already"] for one in _dicts(answer.get("twins")) if _numbers(one.get("id")) and _numbers(one.get("already"))}
    for one in _dicts(answer.get("same")):
        keep = next(iter(_numbers(one.get("keep"))), None)
        drop = [number for number in _numbers(one.get("drop")) if number in left and number != keep]
        if keep not in left:
            continue
        for number in drop:
            other = left.pop(number)
            if number in twins:
                twins.setdefault(keep, twins[number])
            names = [name.strip() for name in f"{left[keep]['sheets']}, {other['sheets']}".split(",") if name.strip()]
            left[keep]["guess"] = left[keep].get("guess") or other.get("guess") or ""  # One look is enough for a doubt.
            left[keep]["sheets"] = ", ".join(dict.fromkeys(names))[:120]
        if drop and one.get("ask"):
            left[keep]["ask"] = [*left[keep]["ask"], clip(str(one["ask"]), 200)][:6]
    order = [number for number in dict.fromkeys(_numbers(answer.get("order"))) if number in left]
    order += [number for number in left if number not in order]
    stay = answer.get("doubts")
    if isinstance(stay, list):  # What the check did not repeat may have been found in another place. Otherwise the master has to hear of it.
        found = [_names(item) for item in items]
        doubts = [doubt for index, doubt in enumerate(doubts) if index in stay or doubt["why"] == NOT_WRITTEN
                  or doubt["why"] == NOT_CONFIRMED and _missing([doubt.get("of") or [doubt["what"].casefold(), "", ""]], found, True)]
    return {"items": [left[number] for number in order], "twins": {index: twins[number] for index, number in enumerate(order) if number in twins}, "title": str(answer.get("title") or "")[:80],
            "doubts": [_plain(doubt) for doubt in doubts]}
