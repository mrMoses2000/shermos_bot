"""On which side of a hinged door the handle is. Only the client knows, so a guess of the model is dropped and he gets the question.

An answer that is lost is worse than a guess that passes: the client has to say it twice. So everything he has said since the
last drawing counts, in any order of words, and a side that is already known is never thrown away.
"""

from __future__ import annotations

import re
from datetime import datetime

from src.db import postgres
from src.render.photo.layout import one_hinged_leaf
from src.utils.query_parser import normalize_render_params

SIDES = ("Лево", "Право")
_SIDE = re.compile(r"\b(с|на|в|по)?(лев|прав)(а|о|ой|ую|ая|ый|ое|ее|ей|ом|ого|ым|ому|ых|ые)?\b"
                   r"|\b(сол|оң)(\b|до\w*|го|ғ\w+|дон|жа[кқ]\w*)|\b(left|right)\b", re.I)
_GRIP = re.compile(r"\bруч(к|ек|ечк)\w*|\bрукоят\w*|\bпет(л|ел)\w*|\bнавес\w*|\bшарнир\w*|\bтутк[аы]\w*|\bтұтқа\w*|\b(handle|hinge|knob)", re.I)
_HANDLE = re.compile(r"\bруч(к|ек|ечк)\w*|\bрукоят\w*|\bтутк[аы]\w*|\bтұтқа\w*|\b(handle|knob)", re.I)
_MOVES = re.compile(r"\bоткр\w+|\bраскр\w+|\bраспах[ин]\w*|\b[аa]чыл\w*|\bашыл\w*|\bopen", re.I)
# «Дверь справа», «в левой стене», «вторая слева», «справа окно» say where something stands, not where its handle is.
_WHERE = r"(слева|справа|с\s+(левой|правой)\s+сторон\w*|(в|на)\s+(левой|правой)\s+(части|половин\w*))"
_PLACE = re.compile(
    rf"\b(двер|створк|стен|секци|окн|угл|угол)\w*\s+((должн\w+|буд\w+|сто\w+|быть|нужн\w+|поставь\w*|сдела\w+)\s+)*{_WHERE}"
    r"|\b(в|на|у|с)\s+(левой|правой|левую|правую|левом|правом)\s+(бокова\w+\s+)?(стен|створк|секци|угл)\w*"
    r"|\b(перв|втор|трет|четв|крайн|средн)\w*\s+(створк\w*\s+)?(слева|справа)"
    r"|\b(слева|справа)\s+(\w+\s+)?(стен\w*|окн\w*|дверь|угол|шкаф|диван|кухн\w*|коридор|проход)\b", re.I)
_ON_DOOR = re.compile(rf"\b(ручк|петл)\w*\s+(на|у|в)\s+двер\w*\s+{_WHERE}|\b(на|у)\s+двер\w*\s+{_WHERE}\s+(ручк|петл)", re.I)
# «На ваше усмотрение», «просто цену скажите»: the client leaves everything to us.
_YOUR_CHOICE = re.compile(r"усмотрени|на\s+ваш\w*\s+(вкус|выбор|взгляд)|как\s+(обычно|у\s+всех)|\bсам\w*\s+(реш|выб|подбер)|просто\s+(\w+\s+)?цен", re.I)
# These may be about the glass or a size as well, so they need the handle beside them or our question before them.
_ANY = re.compile(r"как\s+(вам\s+|вы\s+)?(лучше|удобн\w*|правильн\w*|считаете|хотите)|не\s+(знаю|важно|принципиальн\w*)|без\s+разниц|вс[её]\s+равно"
                  r"|\bлюб(ая|ую|ой)\b", re.I)
# «Не в ту сторону», «наоборот», «перевесьте», «как было»: with a word like these the door may turn. After «спасибо» it may not.
_TURNS = re.compile(r"\bсторон|\bкра[йяею]\w*|\bнаоборот|\bзеркал\w*|\bпереве[сш]\w*|\bпереставь\w*|\bпомен\w*|\bверн\w*|\bвариант|\bпрежн\w+"
                    r"|как\s+(было|раньше)|\bдруг\w+|\bне\s+(так|туда|та)\b|\bside|\bopposite|\bжак\w*|\bжақ\w*|\bтерс\w*|\bтескер\w*", re.I)
_MIDDLE = re.compile(r"\b(по\s*)?(середин|центр)\w*|\bпосред\w*|\bmiddle|\bcent(er|re)|\bорто\w*|\bортас\w*", re.I)
_PICTURE = re.compile(r"\[Картинка клиента[^\]]*\]")


def side_of(details: dict) -> str | None:
    """The side in this design, when its door is one hinged leaf."""
    if not one_hinged_leaf(normalize_render_params(details)):
        return None
    return next((side for side in SIDES if side == normalize_render_params(details).get("handle_position")), None)


def drawn_side(details: dict) -> str | None:
    """Where the handle of an ordered door is. Until 29 December every picture had it on the right, whatever the order said."""
    return (side_of(details) or "Право") if one_hinged_leaf(details) else None


def about_handle(text: str) -> bool:
    return bool(_HANDLE.search(_PICTURE.sub("", text or "")))


def asks_side(text: str) -> bool:
    """Our question «слева или справа?», and our proposal «ручка справа, до потолка. Считаю?»."""
    return "?" in (text or "") and bool((_GRIP.search(text) or _MOVES.search(text)) and (_SIDE.search(text) or re.search(r"\bсторон", text, re.I)))


def _own_side(text: str) -> bool:
    """He names left or right, and it is not the place of the door."""
    return bool(_SIDE.search(_PLACE.sub(" ", _PICTURE.sub("", text))))


def tells_side(text: str) -> bool:
    if any("handle_position=" in note for note in _PICTURE.findall(text or "")):  # The picture that he wants shows it.
        return True
    words = _PICTURE.sub("", text or "")
    return bool(_ON_DOOR.search(words) or _own_side(words) and (_GRIP.search(words) or _MOVES.search(words)))


def _answers(text: str, asked: list[str]) -> bool:
    """``asked``: what we wrote before this message, the latest last."""
    if tells_side(text) or _YOUR_CHOICE.search(text) or _ANY.search(text) and about_handle(text):
        return True
    if any(map(asks_side, asked)) and _own_side(text):
        return True  # «А сколько ждать?» may stand between our question and «справа».
    return bool(asked and asks_side(asked[-1]) and not text.rstrip().endswith("?"))


def is_told(talk: list[dict], said: str, asked: str = "") -> bool:
    """Has the client answered anywhere in this talk? ``asked``: our last message, also when it is not in the talk yet."""
    ours: list[str] = []
    for line in talk:
        if line["role"] == "assistant":
            ours.append(line["text"] or "")
        elif _answers(line["text"] or "", ours[-4:]):
            return True
    return _answers(said, [*ours[-4:], *([asked] if asked else [])])


def _drawn_at(order: dict) -> datetime | None:
    versions = order.get("versions") or []
    return datetime.fromisoformat(str(versions[-1]["at"])) if versions else order.get("created_at")


def _may_turn(said: str, asked: str) -> bool:
    return bool(_TURNS.search(said) or _SIDE.search(said) or _GRIP.search(said) or _MOVES.search(said) or asks_side(asked)
                or any("handle_position=" in note for note in _PICTURE.findall(said)))


async def is_known(pool, chat_id: int, collected: dict, named: str, said: str, asked: str) -> bool:
    """May the side that the model names be true? It is, when the client has said it for this very partition or for this order."""
    if side := side_of({**collected, "partition_type": collected.get("partition_type") or "swing"}):
        return named == side or _may_turn(said, asked)
    order_id = collected.get("_rendered_order_id") or collected.get("_last_order_id")
    order = await postgres.get_order(pool, order_id) if order_id else None
    if order and not collected.get("_another"):
        if side := drawn_side(order["details_json"]):
            return named == side or _may_turn(said, asked)
        if any(drawn_side(version["details"]) for version in order.get("versions") or []) and _may_turn(said, asked):
            return True  # «Верните распашную, как было».
    since = _drawn_at(order) if order else None
    talk = [line for line in await postgres.get_dialogue(pool, chat_id) if not since or line["created_at"] > since]
    return is_told(talk[-24:], said, asked)


def settle(collected: dict, patch: dict, action: dict, known: bool, said: str) -> bool:
    """Keep the side only when somebody has chosen it. True: the client wants the handle in the middle, where such a door has none."""
    now = normalize_render_params({**collected, **patch, **action})
    if now["partition_type"] != "swing":
        return False
    if collected.get("partition_type") and not one_hinged_leaf(normalize_render_params(collected)):
        collected.pop("handle_position", None)  # It was about a sliding leaf, about two leaves or about a shower.
    if not one_hinged_leaf(now):  # It means nothing here and must not turn into an answer when the door gets one leaf.
        for place in (collected, patch, action):
            place.pop("handle_position", None)
        return False
    named = action.get("handle_position") or patch.get("handle_position")
    side = side_of({**now, "handle_position": named}) if named else None
    for place in (patch, action):
        place.pop("handle_position", None)
    if side and known:
        # Named only for the drawing, it has to outlive a question about something else.
        patch["handle_position"] = side
        if action:
            action["handle_position"] = side
    return bool(named and not side and _MIDDLE.search(said))
