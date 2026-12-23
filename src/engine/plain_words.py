"""Ordinary answers of a client in a chat.

Booking, moving and cancelling a visit depend on these rules and not on the language model.
"""
import re

_YES = set("""да ага угу ок окей оке хорошо хорош давайте давай конечно подходит согласен согласна верно
удобно пойдет можно ладно супер отлично устраивает годится договорились нравится красиво класс
ооба макул болот жарайт жакты yes yep yeah ok okay sure fine""".split())
_NO = set("нет неа не неудобно оставьте оставим оставь жок no nope".split())
_FILLER = set("""все это мне нас нам время тогда вполне спасибо пожалуйста очень так и меня будет рахмат thanks
please да""".split())
_AFTER_NO = _FILLER | set("""надо нужно подходит могу смогу сможем удобно получится получается выйдет отменяйте
отменяй отменить отменяем как есть было пусть прежнее старое лучше буду хочу устраивает к сожалению""".split())

_VISIT = re.compile(r"\b(замер\w*|мастер\w*|приех\w+|приезжа\w+|өлчө\w+|уста\w*|measur\w+|visit\w*)")
_WISH = re.compile(r"\b(хо(?:чу|тим|тел\w*)|дава\w+|запи\w+|можно|нуж\w+|соглас\w+|надо|готов\w*|приезжа\w+|приех\w+"
                   r"|пусть|жд\w+|когда|удобно|керек|кел\w+|жаз\w+|want|need|book|please|when)\b")
_DOUBT = re.compile(r"\b(не|нет|без|позже|потом|сколько|стоит|платн\w*|бесплатн\w*|зачем|отмен\w*|жок|not|no|later|how much)\b")
_WHEN = re.compile(r"\b(сегодня|завтра|послезавтра|понедельник\w*|вторник\w*|сред[ауы]|четверг\w*|пятниц\w*|суббот\w*"
                   r"|утр(?:а|о|ом|у)|вечер(?:а|ом|у)?|днем|обед(?:а|ом|у)?|выходн\w*|эртең|бүгүн|today|tomorrow|morning|evening"
                   r"|\d{1,2}:\d\d|в \d{1,2}(?=\s*(?:$|[.,!?:]|час|утра|дня|вечера))"
                   r"|\d{1,2} (?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря))(?!\w)")


def _low(text: str) -> str:
    return text.casefold().replace("ё", "е")


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W\d_]+", _low(text))


def _short(text: str) -> bool:
    # A number or a question means that the client adds something of their own.
    return len(_words(text)) <= 6 and not re.search(r"[\d?]", text)


def says_yes(text: str) -> bool:
    words = _words(text)
    if not words:
        return bool(re.fullmatch(r"[\s+👍👌✅🏻-🏿!.]+", text)) and any(sign in text for sign in "+👍👌✅")
    return _short(text) and any(word in _YES for word in words) and all(word in _YES | _FILLER for word in words)


def says_no(text: str) -> bool:
    words = _words(text)
    return _short(text) and any(word in _NO for word in words) and all(word in _NO | _AFTER_NO for word in words)


def wants_visit(text: str, asked: str = "") -> bool:
    """The client agrees to a visit of the master. ``asked`` is the last message that they got from us."""
    low = _low(text)
    if _DOUBT.search(low):
        return False
    if _VISIT.search(low) and _WISH.search(low):
        return True
    if re.search(r"\bзапи(?:ши|сать|саться)", low) and _WHEN.search(low):
        return True
    question = re.split(r"[.!?\n]", _low(asked).rstrip().removesuffix("?"))[-1] if asked.rstrip().endswith("?") else ""
    offered = re.search(r"замер|мастер|запис|время|приех|удобн|өлчө|уста|убакыт|ыңгайлуу|measur|visit", question)
    offered = offered and not re.search(r"3d|покаж|показ|посчит|пересчит|перенос|отмен", question)
    return bool(offered and (says_yes(text) or _WHEN.search(low)))


_ASK = {
    "place": "Куда будем ставить: в комнату, в офис или в ванную?",
    "shape": "Перегородка будет прямая или с углом?",
    "shape_side": "Боковая стенка слева или справа?",
    "partition_type": "Как она должна открываться: раздвигаться, как обычная дверь, или без двери?",
    "height": "Какая нужна высота?",
    "width_a": "Какая нужна ширина?",
    "width_b": "Какой ширины боковая стенка?",
    "width_c": "Какой ширины правая стенка?",
    "glass_type": "Какое стекло хотите?",
    "frame_color": "Какого цвета сделать профиль?",
    "matting": "Стекло оставим прозрачным или сделаем матовым?",
    "add_handle": "Ручка нужна?",
    "handle_sections": "На какой створке поставить ручку?",
    "handle_wall": "На какой стороне поставить ручку?",
}


def ask_missing(fields: list[str]) -> str:
    """One question about the first unknown thing. The rest are rows and columns of the glazing bars."""
    return _ASK.get(fields[0], "Стекло оставим цельным или разделим перемычками?")
