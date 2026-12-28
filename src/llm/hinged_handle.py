"""On which side of a hinged door the handle is (``swing_handle``). Only the client knows, so a guess of the model is dropped
and he gets the question.

His answer counts in any order of words, over other messages, and outlives a question about something else. Where the door or a
window stands, a side of another partition and «спасибо» are no answers. One question too many is cheaper than a wrong door, but
after two of them the word of the model is enough: nobody has to answer the same thing a third time.
"""

from __future__ import annotations

import re
from datetime import datetime

from src.db import postgres
from src.llm.dialogue import without_quote
from src.render.photo.layout import one_hinged_leaf
from src.utils.query_parser import normalize_render_params

_LEFT, _RIGHT = r"(?:с|на|в|по)?лев(?:а|о|ой|ую|ая|ый|ое|ее|ей|ом|ого|ым|ому|ых|ые)?|сол(?:до|го|дон)?|left", (
    r"(?:с|на|в|по)?прав(?:а|о|ой|ую|ая|ый|ое|ее|ей|ом|ого|ым|ому|ых|ые)?|оң(?:до|го|дон|ға)?|right")
_SIDE = re.compile(rf"\b(?:(?P<left>{_LEFT})|(?P<right>{_RIGHT}))\b", re.I)
_GRIP_WORD = r"(?:руч(?:к|ек|ечк)|рукоят|пет(?:л|ел)|навес|шарнир|тутк[аы]|тұтқа|handle|hinge|knob)"
_MOVE_WORD = r"(?:откр[оыу]|раскр|распах[ин]|[аa]чыл|ашыл|open)"
_GRIP = re.compile(rf"\b{_GRIP_WORD}\w*|\b(?:лево|право)сторонн\w*", re.I)
_HANDLE = re.compile(r"\b(?:руч(?:к|ек|ечк)|рукоят|тутк[аы]|тұтқа|handle|knob)\w*", re.I)
_MOVES = re.compile(rf"\b{_MOVE_WORD}\w*", re.I)
# «Дверь у нас справа», «в левой стене», «слева 1,5 метра», «справа от двери» say where something stands, not where its handle is.
_THING = (r"(?:двер|вход|проход|про[её]м|створк|стен|секци|окн|угл|угол|бок|перегород|эши[кг]|есі[кг]|терезе|дубал|қабырға"
          r"|door\b|window|wall|entrance)\w*")
_FURNITURE = r"(?:шкаф|диван|кроват|кухн|коридор|холодильник|стол|лестниц|телевизор|санузел|ванн)\w*"
_GAP = rf"(?:\s+(?!{_GRIP_WORD}|{_MOVE_WORD})[\w-]+)"
_WHERE = (r"(?:слева|справа|(?:с|на|в|по)\s+(?:лев|прав)(?:ой|ую|ом|ый)(?:\s+(?:сторон|част|половин|кра|угл|бок)\w*)?"
          r"|(?:сол|оң)\s*жа[кқғ]\w*|(?:on\s+|at\s+|to\s+)?(?:the\s+)?(?:left|right)(?:\s+side)?)\b")
_PLACE = re.compile(
    rf"\b{_THING}{_GAP}{{0,2}}\s+{_WHERE}"
    r"|\b(?:слева|справа)\s+(?:от\b|(?:по\s+)?\d)"
    rf"|\b(?:слева|справа){_GAP}{{0,2}}\s+(?:{_THING}|{_FURNITURE})"
    rf"|\b(?:лев|прав)\w+\s+(?:(?:бокова\w+\s+)?{_THING}|(?:сторон\w*\s+)?(?:по\s+)?\d)"
    r"|\b(?:перв|втор|трет|четв|крайн|средн)\w*\s+(?:створк\w*\s+)?(?:слева|справа)", re.I)
_ON_DOOR = re.compile(rf"\b{_GRIP_WORD}\w*(?:\s+\w+)?\s+(?:(?:на|у|в)\s+)?двер\w*\s+{_WHERE}|\b(?:на|у)\s+двер\w*\s+{_WHERE}\s+{_GRIP_WORD}", re.I)
# Between commas: «ручку, пожалуйста, слева», but not «справа кухня, ручка чёрная».
_FILLER = re.compile(r"пожалуйст\w*|пожалуй|думаю|наверно\w*|лучше|давайте|должн\w+|быть|буд\w+|пусть|хочу|хотим|нужн\w+|надо|можно|если|конечно"
                     r"|чтобы?|был\w*|ну|да|вот|то|так|сделайте|сделать|поставьте|смотреть|снаружи|изнутри|\w+(?:ая|ую|ые|ых)|please|think", re.I)
# «На ваше усмотрение», «просто цену скажите»: the client leaves the choice to us. «Цвет сама выберу» is the opposite.
_PRICE_ONLY = re.compile(r"просто\s+(?:\w+\s+)?цен", re.I)
_YOUR_CHOICE = re.compile(r"усмотрени|на\s+ваш\w*\s+(?:вкус|выбор|взгляд)|как\s+(?:обычно|у\s+всех)|\bсам(?:и|а)?\s+(?:реша|реши|выбер[иё]т?е?\b|выбира|подбер[иё]|подбира)"
                          r"|\b(?:реша|реши|выбер|выбира|подбер|подбира)\w*\s+сам", re.I)
_ANY = re.compile(r"как\s+(?:вам\s+|вы\s+)?(?:лучше|удобн\w*|правильн\w*|считаете|хотите)|не\s+(?:знаю|важно|принципиальн\w*)|без\s+разниц"
                  r"|вс[её]\s+равно|\bлюб(?:ая|ую|ой)\b|айырмасы\s+жок|баары\s+бир|бәрібір", re.I)
_TOPIC = re.compile(r"стекл|цвет|профил|\bрам[ауке]|матир|матов|прозрачн|перемыч|размер|высот|ширин|дизайн", re.I)
_BY_PLACE = re.compile(r"ближе|дальше|напротив|противополож|\bс[ои]?\s+сторон|\b(?:у|от|к)\s+(?:стен|окн|угл)|как\s+на|\bкра[йяею]|удобн|посередин|центр", re.I)
_AGREES = re.compile(r"\s*(?:да|ага|угу|ок|окей|хорошо|давай\w*|можно|ооба|макул|иә|жарайды|подходит|верно|(?:по|рас)?считайте|yes|ok(?:ay)?|sure)\b", re.I)
_DECLINES = re.compile(r"\s*(?:нет|не\s+(?:надо|нужно|нада)|спасибо|рахмат|благодар\w+|подума\w+|жок|жоқ|no|thanks?|thank\s+you)\b", re.I)
_ASKS = re.compile(r"\?\s*$|^\s*(?:а\s+|и\s+)?(?:сколько|когда|где|как(?:ой|ая|ие|ое)?|почему|зачем|можно\s+ли|есть\s+ли|канча|қанша|качан|қашан|how|when|what)\b", re.I)
_MIDDLE = re.compile(r"\b(?:по\s*)?(?:середин|центр)\w*|\bпосред\w*|\bmiddle|\bcent(?:er|re)|\bорто\w*|\bортас\w*", re.I)
# With a word like these a drawn door may turn. After «спасибо» or «стекло серое» it may not.
_TURNS = re.compile(
    r"\bсторон|\bкра[йяею]\w*|\bна\s*оборот|зеркал|\b(?:пере|раз|по|об|от|за)?в[её]р(?:н[иуёя]|т)\w*|\bпереве[сш]\w*|\bпереста[вн]\w*|\bпомен\w*|\bперекин\w*|\bвариант|\bпрежн\w+"
    r"|\bобратн\w*|противополож|перепут|напута|\bкак\s+(?:было|раньше)|\bдруг\w+|\bне\s+(?:так|туда|та|тот|в\s+ту)\b|\b(?:двер|створк|эши[кг]|есі[кг])\w*"
    r"|(?:лево|право)сторонн|\bтарап\w*|\bжа[кқ]\w*|\bтерс\w*|\bтескер\w*|керісінше|\bside|\bopposite|\bflip|\bmirror|\breverse|\bswap|\bway\b|\bdoor", re.I)
_VISIT = re.compile(r"\bзамер\w*|\bмастер\w*\s+(?:при|подъ|выех)|\bвыезд\w*", re.I)
_DOOR = re.compile(r"\bдвер\w*|распашн|раздвижн|\bоткры[вт]\w*|\bэши[кг]|\bесі[кг]|\bdoor", re.I)
# «Стекло такое же» compares the glass, not the partition.
_SAME_DETAIL = re.compile(rf"(?:{_TOPIC.pattern})\w*\s+(?:\w+\s+)?так\w+\s+же|так\w+\s+же\s+(?:{_TOPIC.pattern})\w*", re.I)
_SAME = re.compile(r"(?:так|тако|таку|таки)\w*\s+же|ушундай|дәл\s+сондай", re.I)
_PICTURE = re.compile(r"\[Картинка клиента[^\]]*\]")


def side_of(details: dict) -> str | None:
    """The side in this design, when its door is one hinged leaf."""
    return normalize_render_params(details).get("swing_handle")


def drawn_side(details: dict) -> str | None:
    """Where the handle of an ordered door is. Until 29 December nobody was asked and every picture had it on the right."""
    return (side_of(details) or "Право") if one_hinged_leaf(details) else None


def about_handle(text: str) -> bool:
    return bool(_HANDLE.search(_PICTURE.sub("", text or "")))


def same_again(text: str) -> bool:
    return bool(_SAME.search(_SAME_DETAIL.sub(" ", text or "")))


def _near(text: str) -> bool:
    """A side stands beside a word about the handle, the hinges or the opening."""
    marks = [*_GRIP.finditer(text), *_MOVES.finditer(text)]
    if any(re.match(r"(?:лево|право)сторонн", mark[0], re.I) for mark in marks):
        return True
    for side in _SIDE.finditer(text):
        for mark in marks:
            first, last = sorted((side, mark), key=lambda found: found.start())
            between = text[first.end():last.start()]
            words = re.findall(r"[\w-]+", between)
            if len(words) <= 6 and not re.search(r"[.!?;\n]", between) and (
                    "," not in between or all(_FILLER.fullmatch(word) for word in words)):
                return True
    return False


def _own_side(text: str) -> bool:
    """He names left or right, and it is not the place of something else."""
    return bool(_SIDE.search(_PLACE.sub(" ", text)))


def _asked(text: str) -> str:
    """«open» for «слева или справа?», «offer» for «ручка справа, до потолка. Считаю?»."""
    words = _PLACE.sub(" ", _PICTURE.sub("", text or ""))
    if "?" not in words:
        return ""
    if re.search(r"\b(?:как|котор)\w+\s+сторон", words, re.I) and (_GRIP.search(words) or _MOVES.search(words)):
        return "open"
    if not _near(words):
        return ""
    return "open" if {"left", "right"} <= {found.lastgroup for found in _SIDE.finditer(words)} and re.search(r"\bили\b", words, re.I) else "offer"


def tells_side(text: str) -> bool:
    if any("swing_handle=" in note for note in _PICTURE.findall(text or "")):  # The door on his picture shows it.
        return True
    words = _PICTURE.sub("", without_quote(text or ""))
    return bool(_ON_DOOR.search(words) or _near(_PLACE.sub(" ", words)))


def _answers(text: str, ours: list[str]) -> bool:
    """``ours``: what we wrote before this message, the latest last."""
    words = _PICTURE.sub("", without_quote(text))
    if tells_side(text) or _PRICE_ONLY.search(words):
        return True
    recent, last = [_asked(line) for line in ours[-4:]], ours[-1] if ours else ""
    now = recent[-1] if recent else ""
    if any(recent) and _own_side(words):
        return True  # «А сколько ждать?» may stand between our question and «справа».
    if not now and any(recent) and "?" in last and _own_side(last):
        now = "offer"  # «Обычно справа. Сделать справа?» after the question about the handle.
    if (_YOUR_CHOICE.search(words) and not _TOPIC.search(words + last)) or (_YOUR_CHOICE.search(words) or _ANY.search(words)) and (
            now or about_handle(words)):
        return True
    if not now or _DECLINES.match(words) or _ASKS.search(words):
        return False
    return bool(now == "offer" and _AGREES.match(words) or now == "open" and _BY_PLACE.search(words) or recent.count("open") > 1)


def is_told(talk: list[dict], said: str, asked: str = "") -> bool:
    """Has the client answered anywhere in this talk? ``asked``: our last message, also when it is not in the talk yet."""
    ours: list[str] = []
    for line in talk:
        if line["role"] == "assistant":
            ours.append(line["text"] or "")
        elif _answers(line["text"] or "", ours):
            return True
    return _answers(said, ours if not asked or ours and ours[-1] == asked else [*ours, asked])


def _may_turn(said: str, asked: str) -> bool:
    return bool(_TURNS.search(said) or _SIDE.search(said) or _GRIP.search(said) or _MOVES.search(said) or _asked(asked)
                and not _DECLINES.match(said))


async def talk_from(pool, chat_id: int) -> str | None:
    """The end of the talk so far. What comes later is about the next partition."""
    last = await pool.fetchval("SELECT max(created_at) FROM chat_messages WHERE chat_id=$1", chat_id)
    return last.isoformat() if isinstance(last, datetime) else None


async def _about_this_door(pool, chat_id: int, collected: dict) -> list[dict]:
    """The lines since the last drawing, the last cancelled order and the beginning of a second partition."""
    since = await pool.fetchval(
        """SELECT max(greatest(created_at, (versions->-1->>'at')::timestamptz, CASE WHEN status='cancelled' THEN updated_at END))
           FROM orders WHERE chat_id=$1""", chat_id)
    marks = [mark for mark in (since, collected.get("_talk_from") and datetime.fromisoformat(collected["_talk_from"]))
             if isinstance(mark, datetime)]
    return [line for line in await postgres.get_dialogue(pool, chat_id) if not marks or line["created_at"] > max(marks)][-24:]


async def is_known(pool, chat_id: int, collected: dict, named: str, said: str, asked: str) -> bool:
    """May the side that the model names be true? It is, when the client has said it for this very partition or for this order."""
    said = without_quote(said)
    side = normalize_render_params({**collected, "partition_type": "swing", "door_leaves": 1, "place": "room"}).get("swing_handle")
    order_id = collected.get("_rendered_order_id") or collected.get("_last_order_id")
    order = await postgres.get_order(pool, order_id) if order_id and not collected.get("_another") else None
    if side := side or order and drawn_side(order["details_json"]):
        return named == side or _may_turn(said, asked)
    if order and any(drawn_side(version["details"]) == named for version in order.get("versions") or []) and _may_turn(said, asked):
        return True  # «Верните распашную, как было».
    talk = await _about_this_door(pool, chat_id, collected)
    if is_told(talk, said, asked):
        return True
    # «Перегородка 4 на 2,8. Можно замерщика завтра?»: he gets an example with the usual door, the master settles it on the spot.
    return bool(named == "Право" and _VISIT.search(said)
                and not any(_DOOR.search(line) for line in (said, *(line["text"] or "" for line in talk if line["role"] == "user"))))


def settle(collected: dict, patch: dict, action: dict, known: bool, said: str) -> bool:
    """Keep the side only when somebody has chosen it. True: the client wants the handle in the middle, where such a door has none."""
    named = action.get("swing_handle") or patch.get("swing_handle")
    side = side_of({**collected, **patch, **action, "swing_handle": named}) if named else None
    for place in (patch, action):
        place.pop("swing_handle", None)
    if side and known:
        # Named only for the drawing, it has to outlive a question about something else.
        patch["swing_handle"] = side
        if action:
            action["swing_handle"] = side
    return bool(not side and _MIDDLE.search(said) and one_hinged_leaf(normalize_render_params({**collected, **patch, **action})))
