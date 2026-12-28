"""Ordinary answers of a client in a chat.

Booking, moving and cancelling a visit depend on these rules and not on the language model.
"""
import re

_YES = set("""да ага угу ок окей оке хорошо хорош давайте давай конечно подходит согласен согласна верно
удобно пойдет идет можно ладно супер отлично отл норм нормально го устраивает годится договорились нравится красиво класс
ооба макул болот жарайт жакты yes yep yeah ok okay sure fine""".split())
_NO = set("нет неа не неудобно оставьте оставим оставь жок no nope".split())
_FILLER = set("""все это мне нас нам время тогда вполне спасибо пожалуйста очень так и меня будет рахмат thanks
please да ну тоже смогу сможем буду будем жду ждем""".split())
_AFTER_NO = _FILLER | set("""надо нужно подходит могу смогу сможем удобно получится получается выйдет отменяйте
отменяй отменить отменяем как есть было пусть прежнее старое лучше буду хочу устраивает к сожалению""".split())

# «Свободно? Если да, запишите» asks and agrees at the same time.
_BOOK = re.compile(r"\bзапи(?:ши|шите|сывай|сывайте)\b")
_VISIT = re.compile(r"\b(замер\w*|мастер\w*|приех\w+|приезжа\w+|өлчө\w+|уста\w*|measur\w+|visit\w*)")
_WISH = re.compile(r"\b(хо(?:чу|тим|тел\w*)|дава\w+|запи\w+|можно|нуж\w+|соглас\w+|надо|готов\w*|приезжа\w+|приех\w+"
                   r"|пусть|жд\w+|когда|удобно|керек|кел\w+|жаз\w+|want|need|book|please|when)\b")
_DOUBT = re.compile(r"\b(не|нет|без|позже|потом|сколько|стоит|платн\w*|бесплатн\w*|зачем|отмен\w*|жок|not|no|later|how much)\b")
_WHEN = re.compile(r"\b(сегодня|завтра|послезавтра|понедельник\w*|вторник\w*|сред[ауы]|четверг\w*|пятниц\w*|суббот\w*"
                   r"|утр(?:а|о|ом|у)|вечер(?:а|ом|у)?|днем|обед(?:а|ом|у)?|выходн\w*|эртең|бүгүн|today|tomorrow|morning|evening"
                   r"|\d{1,2}:\d\d|(?:в|к|на) (?:\d{1,2}|час|два|три|четыре|пять|шесть|семь|восемь|девять|десять|одиннадцать|двенадцать"
                   r"|двум|трем|четырем|пяти|шести|семи|восьми|девяти|десяти)"
                   r"(?=\s*(?:$|[.,!?:]|час|утра|дня|вечера|норм|ок|удобно|подойдет|подходит|пойдет|можно|давай|буду|жд))"
                   r"|(?:в )?пол(?:овин[еу] )? ?(?:перв|втор|четверт|пят|шест|седьм|восьм|девят|десят|одиннадцат|двенадцат)ого"
                   r"|(?:в )?пол(?:овин[еу] )? ?третьего"
                   r"|\d{1,2} (?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря))(?!\w)")


# «Рисовать не надо, давайте замер» is a refusal of the picture and a consent to the visit.
_OTHER = re.compile(r"рису|рисов|3d|3д|показыв|покаж|посчит|считат|пересч|картин|визуал|звон|draw|picture")
_NO_OBJECTION = re.compile(r"\b(не вопрос|без проблем|не против|не возражаю)\b")


def _low(text: str) -> str:
    return text.casefold().replace("ё", "е")


def names_time(text: str) -> bool:
    """«давай в три часа», «завтра утром», «на 15»."""
    return bool(_WHEN.search(_low(text)))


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


_HOURS = ("двенадцать|двенадцати|час|два|двум|три|трем|четыре|четырем|пять|пяти|шесть|шести|семь|семи|восемь|восьми"
          "|девять|девяти|десять|десяти|одиннадцать|одиннадцати").split("|")
_WEEK = ("понедельник", "вторник", "сред[ау]", "четверг", "пятниц[ау]", "суббот[ау]", "воскресенье")


def agrees_to_time(text: str, when) -> bool:
    """«В 4 тоже нормально» after «Переносим на 26 декабря в 16:00?». Another hour or day is not a consent."""
    hour = when.hour % 12
    names = [str(when.hour), str(hour or 12)] + (["час"] if hour == 1 else _HOURS[:2] if not hour else _HOURS[2 * hour - 1:2 * hour + 1])
    minutes = r"(?:[:.]00)?" if not when.minute else rf"[:.]{when.minute:02d}"
    low = _low(text)
    rest = re.sub(rf"\b{when.day} (?:числа|января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\b"
                  rf"|\b(?:в |во )?{_WEEK[when.weekday()]}\b", " ", low)
    rest, found = re.subn(rf"\b(?:в |к |на )?(?:{'|'.join(names)}){minutes}(?!\w|[:.]\d)(?: час(?:а|ов)?\b)?(?: дня\b| вечера\b| утра\b)?",
                          " ", rest)
    return says_yes(rest) or bool(found and _short(rest) and all(word in _YES | _FILLER for word in _words(rest)))


def may_mean_yes(text: str) -> bool:
    """Nothing here speaks against a consent, so the model may read one in any words."""
    low = _NO_OBJECTION.sub("хорошо", _low(text))
    return bool(low.strip()) and not re.search(r"\?|\b(не|нет|неа|жок|not|no|nope|позже|потом|подума\w+|сколько|зачем|почему)\b", low)


def says_no(text: str) -> bool:
    words = _words(text)
    return _short(text) and any(word in _NO for word in words) and all(word in _NO | _AFTER_NO for word in words)


def _about_the_visit(text: str) -> str:
    """The message without its refusals of something else."""
    parts = re.split(r"[;!\n]+|[.,](?!\d)|\bно\b|\bа\b", _NO_OBJECTION.sub("хорошо", _low(text)))
    return ", ".join(part.strip() for part in parts if part.strip() and not (
        _DOUBT.search(part) and _OTHER.search(part) and not _VISIT.search(part)))


def _offers_visit(asked: str) -> bool:
    question = re.split(r"[.!?\n]", _low(asked).rstrip().removesuffix("?"))[-1] if asked.rstrip().endswith("?") else ""
    offered = re.search(r"замер|мастер|запис|время|приех|удобн|өлчө|уста|убакыт|ыңгайлуу|measur|visit", question)
    return bool(offered and not re.search(r"3d|покаж|показ|посчит|пересчит|перенос|отмен", question))


def may_agree(text: str, asked: str) -> bool:
    """We have just offered a visit and the answer is not a refusal. Then the model may read a consent in any words."""
    low = _about_the_visit(text)
    asks_only = "?" in low and not re.search(r"\b(давай\w*|приезжай\w*|жд[уе]\w*)\b", low)
    return bool(low and not asks_only and not _DOUBT.search(low) and _offers_visit(asked))


def wants_visit(text: str, asked: str = "") -> bool:
    """The client agrees to a visit of the master. ``asked`` is the last message that they got from us."""
    low = _about_the_visit(text)
    if not low or _DOUBT.search(low):
        # A thumbs up has no words.
        return not low and says_yes(text) and _offers_visit(asked)
    if _VISIT.search(low) and _WISH.search(low):
        return True
    if re.search(r"\bзапи(?:ши|сать|саться)", low) and _WHEN.search(low):
        return True
    return _offers_visit(asked) and bool(says_yes(low) or _WHEN.search(low) or _BOOK.search(low))


_ASK = {
    "place": "Куда будем ставить: в комнату, в офис или в ванную?",
    "shape": "Перегородка будет прямая или с углом?",
    "shape_side": "Боковая стенка слева или справа?",
    "partition_type": "Как она должна открываться: раздвигаться, как обычная дверь, или без двери?",
    "no_door": "Как будете проходить внутрь: сделать раздвижную дверь, распашную или нужно глухое стекло, совсем без двери?",
    "height": "Какая нужна высота?",
    "ceiling_gap_mm": "Перегородка будет до потолка или сверху нужен отступ?",
    "width_a": "Какая нужна ширина?",
    "width_b": "Какой ширины боковая стенка?",
    "width_c": "Какой ширины правая стенка?",
    "glass_type": "Какое стекло хотите?",
    "frame_color": "Какого цвета сделать профиль?",
    "matting": "Стекло оставим прозрачным или сделаем матовым?",
    "add_handle": "Ручка нужна?",
    "swing_handle": "С какой стороны двери сделать ручку, если смотреть снаружи: слева или справа?",
    "handle_edge": "На распашной двери ручка стоит у края, напротив петель. Сделать её слева или справа, если смотреть снаружи?",
    "handle_sections": "На какой створке поставить ручку?",
    "handle_wall": "На какой стороне поставить ручку?",
}


def ask_missing(fields: list[str]) -> str:
    """One question about the first unknown thing. The rest are rows and columns of the glazing bars."""
    return _ASK.get(fields[0], "Стекло оставим цельным или разделим перемычками?")
