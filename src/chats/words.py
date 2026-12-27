"""The dialogue holds notes of the server for the model. People read the same in plain words, without codes."""
from __future__ import annotations

import re
from datetime import datetime

from src.engine.voice import MARK, UNCLEAR
from src.llm.dialogue import clean
from src.utils.datetime_format import fmt_date

WORD = r"переп[иы]с(?:к\w{0,3}|ок)"
OPENS = re.compile(rf"\W*(?:(?:включи|открой|покажи|дай|режим|мои|все|хочу|посмотреть|давай|в)\s+)*{WORD}\W*", re.I)

_ALL = 1_000_000
_QUOTE = re.compile(r"\[Клиент отвечает на сообщение «(.*)»\]")
_SENT = re.compile(r"Пользователь отправил в WhatsApp (изображение|документ|голосовое сообщение|медиа)\.")
_OURS = re.compile(r"\[Картинка: ([^\]]*)\]\s*(.*)", re.S)
# «1.4» has a dot of its own, so the end of the codes is a dot before a space or before the end.
_CODES = re.compile(r"\s*Коды(?: размеров)?: .*?\.(?=\s|$)")


def _seen(note: str) -> str:
    """«[Картинка клиента, чертёж. Видно: форма — Прямая. Коды: shape=Прямая.]»: what the bot made out, without the codes."""
    note = _CODES.sub("", note.strip("[]").removeprefix("Картинка клиента").lstrip(",. "))
    note = note.replace(", переспроси:", ":").replace(" Спроси.", "").strip()
    return f"{note[:1].upper()}{note[1:]}"


def parts(role: str, text: str) -> list[dict]:
    """One record may hold several messages that the client sent one after another. Each part: text, quote, note, voice, picture."""
    if role != "user":
        if ours := _OURS.fullmatch(str(text or "")):
            return [{"text": clean(ours[2], _ALL), "quote": "", "note": "", "voice": False, "picture": ours[1].strip()}]
        return [{"text": clean(text, _ALL), "quote": "", "note": "", "voice": False, "picture": ""}]
    found: list[dict] = []

    def fresh(**values) -> dict:
        found.append({"text": [], "quote": "", "note": [], "voice": False, "picture": "", **values})
        return found[-1]

    now = None
    for line in clean(text, _ALL).split("\n"):
        line = line.strip()
        if quote := _QUOTE.fullmatch(line):
            now = fresh(quote=quote[1])
        elif line in (MARK, UNCLEAR):
            now = now if now and now["quote"] and not now["text"] and not now["voice"] else fresh()
            now["voice"] = True
            if line == UNCLEAR:
                now["note"].append("Бот не расслышал это сообщение.")
        elif sent := _SENT.fullmatch(line):
            if sent[1] == "голосовое сообщение":
                now = fresh(voice=True)
            else:
                now = now if now and not now["voice"] else fresh()
                now["picture"] = now["picture"] or ("файл" if sent[1] == "документ" else "картинка")
        elif line.startswith("[Картинка клиента"):
            # It stands at the end of the turn, also when words or a voice came after the picture.
            about = next((one for one in reversed(found) if one["picture"] and not one["note"]), None) or now or fresh()
            now = now or about
            about["picture"] = "картинка"
            about["note"].append(_seen(line))
        elif line.startswith("[Вложение открыть не удалось"):
            now = now or fresh()
            now["note"].append("Клиент прислал файл, который бот не открывает.")
        elif line.startswith("[Ссылку клиента открыть не удалось"):
            now = now or fresh()
            now["note"].append("Бот не смог открыть эту ссылку.")
        elif line or now:
            now = now or fresh()
            now["text"].append(line)
    return [{**one, "text": "\n".join(one["text"]).strip(), "note": " ".join(one["note"])} for one in found]


def line(role: str, text: str, limit: int = 90) -> str:
    """The message in one line, for a list."""
    said = []
    for one in parts(role, text):
        words = " ".join(one["text"].split())
        said.append(words or ("голосовое сообщение" if one["voice"] else one["picture"] or one["note"]))
    whole = " ".join(word for word in said if word)
    return whole if len(whole) <= limit else whole[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"


def period(first: datetime, last: datetime) -> str:
    """«24 — 27 декабря», «26 декабря»."""
    begin, end = fmt_date(first), fmt_date(last)
    if begin == end:
        return end
    return f"{begin.split()[0] if begin.split()[1] == end.split()[1] else begin} — {end}"
