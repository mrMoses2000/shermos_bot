"""One conversation as a document: who said what and when, with the pictures in their places."""
from __future__ import annotations

import unicodedata
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics

from src.chats.words import period
from src.config import settings
from src.projects.drawing import INK, INK2
from src.projects.pdf import M, TAPE, W, Document
from src.utils.datetime_format import fmt_date

CLIENT, COMPANY, QUOTE = HexColor("#eef1f3"), HexColor("#fff4c7"), HexColor("#aab4bd")
WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
SIZE, LEAD, PAD = 10, 13.6, 3.2 * mm
WIDE = 118 * mm  # A bubble
FOOT = 18 * mm


def printable(text: str) -> str:
    """The font has Russian, Kyrgyz and Kazakh letters and no smileys. A sign that it does not know must not become a black box."""
    known, out = pdfmetrics.getFont("R").face.charToGlyph, []
    for sign in unicodedata.normalize("NFC", text):
        if sign == "\n" or ord(sign) in known:
            out.append(sign)
        elif sign.isspace():
            out.append(" ")
        elif sign == "→":
            out.append("—")
        elif sign.isalnum():
            simple = [part for part in unicodedata.normalize("NFKD", sign) if ord(part) in known]
            out.append("".join(simple) or "?")
        elif unicodedata.category(sign) == "So" and not (out and out[-1] == "☺"):
            out.append("☺")
    said = "".join(out).replace("☺", "" if any(sign.isalnum() for sign in out) else "(смайлик)")
    return "\n".join(" ".join(row.split(" ")).strip() for row in said.split("\n")).strip()


def lines(text: str, font: str, size: float, width: float) -> list[str]:
    """Break by words, and a word that is wider than the bubble, an address for example, by letters."""
    out = []
    for paragraph in text.split("\n"):
        row = ""
        for word in paragraph.split(" "):
            longer = f"{row} {word}".strip()
            if pdfmetrics.stringWidth(longer, font, size) <= width:
                row = longer
                continue
            if row:
                out.append(row)
            while pdfmetrics.stringWidth(word, font, size) > width:
                cut = len(word)
                while cut > 1 and pdfmetrics.stringWidth(word[:cut], font, size) > width:
                    cut -= 1
                out.append(word[:cut])
                word = word[cut:]
            row = word
        out.append(row)
    return out


class _Chat:
    def __init__(self, target: str, title: str, running: str):
        self.doc = Document(target, title, running)
        self.doc.page()
        self.c = self.doc.c

    def _room(self, height: float) -> None:
        if self.doc.y - height < FOOT:
            self.doc.page()
            self.doc.y -= 2 * mm

    def day(self, at: datetime) -> None:
        self._room(24 * mm)
        self.doc.y -= 4 * mm
        self.c.setFont("B", 9.5)
        self.c.setFillColor(INK2)
        self.c.drawCentredString(W / 2, self.doc.y - 9, f"{fmt_date(at)}, {WEEKDAYS[at.weekday()]}")
        self.doc.y -= 9 + 3 * mm

    def bubble(self, message: dict, at: datetime, pictures: list[Path], who: str) -> None:
        """Rows go down one by one, so a long message simply goes on on the next page."""
        client = message["side"] == "client"
        inner = WIDE - 2 * PAD
        rows: list[tuple[str, str, float, object]] = [("B", f"{who}, {at:%H:%M}", 8.5, INK2)]
        if message["voice"]:
            rows.append(("R", "Голосовое сообщение" + (", записано словами:" if message["text"] else ""), 8.5, INK2))
        if message["quote"]:
            rows += [("R", row, 8.5, INK2) for row in lines(f"В ответ на: «{printable(message['quote'])}»", "R", 8.5, inner)]
        if text := printable(message["text"]):
            rows += [("R", row, SIZE, INK) for row in lines(text, "R", SIZE, inner)]
        if message["picture"] and not pictures:
            rows.append(("R", "Картинка, файл не сохранился", 8.5, INK2))
        if message["note"]:
            rows += [("R", row, 8.5, INK2) for row in lines(f"Бот увидел: {printable(message['note'])}" if message["picture"]
                                                           else printable(message["note"]), "R", 8.5, inner)]
        wide = max([pdfmetrics.stringWidth(row, font, size) for font, row, size, _ in rows]
                   + [self._size(path)[0] for path in pictures]) + 2 * PAD
        x = M if client else W - M - wide
        color = CLIENT if client else COMPANY
        tall = [size * LEAD / SIZE for _, _, size, _ in rows]
        self._room(min(2 * PAD + sum(tall), 80 * mm))  # A short message stays in one piece.
        first = True
        while rows:
            fits, height = 0, 0.0
            while fits < len(rows) and height + tall[fits] + 2 * PAD <= self.doc.y - FOOT:
                height += tall[fits]
                fits += 1
            last = fits == len(rows)
            self._box(x, wide, height + (PAD if first else PAD * .6) + (PAD * .8 if last and not pictures else 0), color)
            y = self.doc.y - (PAD if first else PAD * .6)
            for (font, row, size, ink), step in zip(rows[:fits], tall):
                y -= step
                self.c.setFont(font, size)
                self.c.setFillColor(ink)
                self.c.drawString(x + PAD, y + step * .28, row)
            self.doc.y = y - (PAD * .8 if last and not pictures else 0)
            rows, tall, first = rows[fits:], tall[fits:], False
            if rows:
                self.doc.page()
                self.doc.y -= 2 * mm
        for number, path in enumerate(pictures):
            w, h = self._size(path)
            if self.doc.y - h - 2 * PAD < FOOT:
                self.doc.page()
                self.doc.y -= 2 * mm
            self._box(x, wide, h + PAD * (1.8 if number == len(pictures) - 1 else 1), color)
            self.doc.picture(str(path), x + PAD, self.doc.y - PAD * .8, w, h, pixels=900)
            self.doc.y -= h + PAD * (1.8 if number == len(pictures) - 1 else 1)
        self.doc.y -= 2.2 * mm

    def _box(self, x: float, w: float, h: float, color) -> None:
        self.c.setFillColor(color)
        self.c.rect(x, self.doc.y - h, w, h, stroke=0, fill=1)

    @staticmethod
    def _size(path: Path) -> tuple[float, float]:
        with Image.open(path) as image:
            k = min(86 * mm / image.width, 78 * mm / image.height)
            return image.width * k, image.height * k


def _opens(path: Path) -> bool:
    try:
        with Image.open(path) as image:
            image.verify()
        return True
    except (OSError, SyntaxError, ValueError):
        return False


def build(target: str, person: dict, messages: list[dict], pictures: dict[str, Path]) -> None:
    """``pictures``: the files behind the names in the messages."""
    zone = ZoneInfo(settings.timezone)
    name = person["name"] or person["phone"]
    chat = _Chat(target, f"Переписка: {name}", "Переписка с клиентом")
    doc = chat.doc
    doc.text(printable(name) or person["phone"], "B", 19, lead=1.2)
    facts = [person["phone"]] if person["name"] else []
    if messages:
        facts.append(f"{period(messages[0]['at'], messages[-1]['at'])} {messages[-1]['at'].astimezone(zone).year}")
    facts.append(person["stage_words"])
    doc.text(". ".join(fact[:1].upper() + fact[1:] for fact in facts) + ".", size=10, color=INK2)
    for fact in (person["order"], f"Адрес: {person['address']}" if person["address"] else ""):
        if fact:
            doc.text(printable(fact), size=10, color=INK2)
    doc.y -= 2 * mm
    chat.c.setFillColor(TAPE)
    chat.c.rect(M, doc.y - 1.2 * mm, W - 2 * M, 1.2 * mm, stroke=0, fill=1)
    doc.y -= 3 * mm
    if not messages:
        doc.text("Сообщений нет.")
    day = None
    good = {name: path for name, path in pictures.items() if _opens(path)}
    short = (printable(person["name"]).split() or ["Клиент"])[0]
    for message in messages:
        at = message["at"].astimezone(zone)
        if at.date() != day:
            day = at.date()
            chat.day(at)
        chat.bubble(message, at, [good[name] for name in message["images"] if name in good], short if message["side"] == "client" else "Бот")
    doc.c.save()
