"""The document for a project: drawing with sizes, picture and price of every partition, then the estimate."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.lib.colors import HexColor

from src.projects.drawing import INK, INK2, LINE, draw
from src.projects.estimate import opening_name
from src.projects.spec import KINDS, Item

TAPE, SOFT = HexColor("#ffcf1a"), HexColor("#f3f5f6")
W, H = A4
M = 16 * mm
FONTS = ((Path("/usr/share/fonts/truetype/paratype"), "PTS55F.ttf", "PTS75F.ttf"),)
MAC_FONTS = Path("/System/Library/Fonts/Supplemental/PTSans.ttc")
GLASS = {"1": "прозрачное", "2": "серое", "3": "бронза", "4": "рифлёное", "matte": "матовое", "panel": "глухая вставка"}
FRAME = {"1": "чёрный", "2": "белый", "3": "алюминий", "4": "бронза", "5": "золото"}


def _fonts():
    if "R" in pdfmetrics.getRegisteredFontNames():
        return
    for folder, regular, bold in FONTS:
        if (folder / regular).is_file():
            pdfmetrics.registerFont(TTFont("R", str(folder / regular)))
            pdfmetrics.registerFont(TTFont("B", str(folder / bold)))
            return
    for index in range(8):
        try:
            name = TTFont("probe", str(MAC_FONTS), subfontIndex=index).face.name
        except Exception:  # noqa: BLE001 - the collection has no more fonts
            break
        name = name.decode() if isinstance(name, bytes) else name
        for alias, wanted in (("R", "PTSans-Regular"), ("B", "PTSans-Bold")):
            if name == wanted:
                pdfmetrics.registerFont(TTFont(alias, str(MAC_FONTS), subfontIndex=index))


def wrap(text: str, font: str, size: float, width: float) -> list[str]:
    lines = []
    for paragraph in str(text).split("\n"):
        line = ""
        for word in paragraph.split(" "):
            longer = (line + " " + word).strip()
            if line and pdfmetrics.stringWidth(longer, font, size) > width:
                lines.append(line)
                line = word
            else:
                line = longer
        lines.append(line)
    return lines


def usd(value) -> str:
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " $"


def number(value) -> str:
    return f"{value:f}".rstrip("0").rstrip(".").replace(".", ",") if "." in f"{value:f}" else f"{value:f}"


class Document:
    def __init__(self, target, title: str, running: str):
        _fonts()
        self.c = canvas.Canvas(target, pagesize=A4)
        self.c.setTitle(title)
        self.c.setAuthor("Мир Стекла")
        self.running, self.number, self.y = running, 0, 0.0

    def page(self):
        if self.number:
            self.c.showPage()
        self.number += 1
        c, x, y, a = self.c, M, H - 15 * mm, 4.6 * mm
        c.setStrokeColor(INK)
        c.setLineWidth(1.3)
        c.rect(x, y, a, a)
        c.line(x + a / 2, y, x + a / 2, y + a)
        c.line(x, y + a * .66, x + a, y + a * .66)
        c.setFillColor(INK)
        c.setFont("B", 11)
        c.drawString(x + a + 2.4 * mm, y + 1.1 * mm, "Мир Стекла")
        c.setFillColor(INK2)
        c.setFont("R", 9)
        c.drawRightString(W - M, y + 1.1 * mm, self.running)
        c.drawRightString(W - M, 9 * mm, str(self.number))
        self.y = H - 24 * mm

    def text(self, text, font="R", size=10.5, color=INK, x=M, width=None, lead=1.34, y=None, right=False) -> float:
        at = self.y if y is None else y
        width = width or W - M - x
        self.c.setFont(font, size)
        self.c.setFillColor(color)
        for line in wrap(text, font, size, width):
            at -= size * lead
            (self.c.drawRightString(x + width, at + size * .32, line) if right else self.c.drawString(x, at + size * .32, line))
        if y is None:
            self.y = at
        return at

    def rule(self, y, x=M, width=None, heavy=False):
        self.c.setStrokeColor(INK if heavy else LINE)
        self.c.setLineWidth(1.0 if heavy else .6)
        self.c.line(x, y, x + (width or W - 2 * M), y)

    def picture(self, source, x, y, w, h, cover=False, pixels=1400):
        """Into the box with the upper left corner x, y."""
        image = Image.open(source).convert("RGB")
        iw, ih = image.size
        if cover:
            k = max(w / iw, h / ih)
            cut = (int((iw - w / k) / 2), int((ih - h / k) / 2))
            image = image.crop((*cut, iw - cut[0], ih - cut[1]))
            dw, dh = w, h
        else:
            k = min(w / iw, h / ih)
            dw, dh = iw * k, ih * k
        if image.size[0] > pixels:
            image = image.resize((pixels, round(image.size[1] * pixels / image.size[0])), Image.LANCZOS)
        data = BytesIO()
        image.save(data, "JPEG", quality=88)
        data.seek(0)
        self.c.drawImage(ImageReader(data), x + (w - dw) / 2, y - dh, dw, dh)
        return dh


def facts(item: Item) -> list[tuple[str, str]]:
    kinds = {kind for wall in item.walls for tier in wall.tiers for leaf in tier.leaves
             for kind in ([item.glass] if len(leaf.panes) < (len(leaf.rows) // 2) * (len(leaf.cols) // 2) else []) + list(leaf.panes.values())}
    glass = ", ".join(GLASS[kind] for kind in ("3", "2", "1", "4", "matte", "panel") if kind in kinds)
    out = [("Размер", item.size_text()), ("Открывание", opening_name(item)),
           ("Стекло", glass[:1].upper() + glass[1:]), ("Профиль", FRAME[item.frame][:1].upper() + FRAME[item.frame][1:])]
    if item.above is not None:
        out.append(("До потолка", f"{item.above} мм" if item.above else "Вплотную"))
    if item.base:
        out.append(("Под стеклом", f"{item.base} мм"))
    if item.count > 1:
        out.append(("Количество", f"{item.count} шт."))
    if item.sheets:
        out.append(("Листы проекта", item.sheets))
    return out


def item_page(doc: Document, number_: int, item: Item, line: dict, picture):
    doc.page()
    c = doc.c
    title = f"{number_}. {item.name}" + (f" · {item.mark}" if item.mark else "")
    doc.text(title, "B", 17, lead=1.15)
    doc.text(item.where, size=10.5, color=INK2)
    side_x, side_w = M + 141 * mm, 37 * mm
    top = doc.y - 4 * mm
    draw(c, item, M, top, 135 * mm, 96 * mm)
    y = top + 1 * mm
    for label, value in facts(item):
        y = doc.text(label, size=8.5, color=INK2, x=side_x, width=side_w, y=y)
        y = doc.text(value, "B", 10, x=side_x, width=side_w, y=y + 1) - 1.7 * mm
    top -= 101 * mm
    notes = (["* " + item.guess] if item.guess else []) + ([] if item.profile_known else ["Толщина профиля в проекте не указана, на чертеже она условная."]) + item.ask
    words = sum(len(wrap(note, "R", 9, W - 2 * M)) for note in notes) * 9 * 1.34
    high = max(78 * mm, min(108 * mm, top - 3 * mm - 14 * mm - words))  # A few lines more are no reason for one more page.
    if picture:
        doc.picture(picture, M, top, 135 * mm, high)
    y = top + 1 * mm
    y = doc.text("Цена", "B", 12, x=side_x, width=side_w, y=y) - 1 * mm
    rows = [(name, f"{number(rate)} $/м²") for name, rate in line["rates"]]
    rows.append(("Площадь", f"{number(line['area'])} м²"))
    if line["frame_percent"]:
        rows.append((f"Профиль «{FRAME[item.frame]}», +{number(line['frame_percent'])} %", "+" + usd(line["frame_sum"])))
    if line["discount"]:
        rows.append((f"Скидка за объём, {number(line['discount_percent'])} %", "−" + usd(line["discount"])))
    for name, value in rows:
        y = doc.text(name, size=8.5, color=INK2, x=side_x, width=side_w, y=y)
        y = doc.text(value, size=10, x=side_x, width=side_w, y=y + 1) - 1.2 * mm
    if line["count"] > 1:
        y = doc.text("За одну", size=8.5, color=INK2, x=side_x, width=side_w, y=y)
        y = doc.text(usd(line["one"]), size=10, x=side_x, width=side_w, y=y + 1) - 1.2 * mm
    c.setFillColor(TAPE)
    c.rect(side_x, y - 1.6 * mm, side_w, 1.2 * mm, stroke=0, fill=1)
    doc.text(usd(line["total"]) + ("*" if item.guess else ""), "B", 15, x=side_x, width=side_w + 6 * mm, y=y - 2.6 * mm)
    doc.y = min(top - high - 3 * mm, y - 12 * mm)
    for note in notes:
        if doc.y - len(wrap(note, "R", 9, W - 2 * M)) * 9 * 1.34 < 14 * mm:
            doc.page()
            doc.text(f"{title}, продолжение", "B", 11)
        doc.text(note, size=9, color=INK2)


def estimate_pages(doc: Document, items: list[Item], result: dict, notes: list[str], kgs: float | None, numbers: list[int]):
    X = [M, M + 7 * mm, M + 80 * mm, M + 108 * mm, M + 118 * mm, M + 133 * mm, M + 152 * mm]
    wide = [6 * mm, 71 * mm, 27 * mm, 8 * mm, 13 * mm, 17 * mm, 26 * mm]

    def head():
        y = doc.y
        for index, name in enumerate(("№", "Изделие", "Размер, мм", "Шт.", "м²", "$ за м²", "Сумма")):
            doc.text(name, size=8.5, color=INK2, x=X[index], width=wide[index], y=y, right=index > 2)
        doc.y = y - 5.5 * mm
        doc.rule(doc.y, heavy=True)
    doc.page()
    doc.text("Смета", "B", 24, lead=1.15)
    doc.y -= 3 * mm
    head()
    for index, (item, line) in enumerate(zip(items, result["lines"]), 1):
        # The last three rows go over to the next page together with the total.
        if doc.y < 34 * mm or (index > 3 and index == len(items) - 2 and doc.y < 60 * mm + 3 * 11.5 * mm):
            doc.page()
            head()
        top = doc.y - 0.8 * mm
        extra = [f"профиль +{number(line['frame_percent'])} %"] if line["frame_percent"] else []
        extra += [f"скидка {number(line['discount_percent'])} %"] if line["discount"] else []
        y1 = doc.text(item.name + (f" · {item.mark}" if item.mark else "") + ("*" if item.guess else ""), "B", 9.5, x=X[1], width=wide[1], y=top)
        y1 = doc.text(item.where, size=8.5, color=INK2, x=X[1], width=wide[1], y=y1 + 1)
        y2 = doc.text(item.size_text().replace(" мм", ""), size=9.5, x=X[2], width=wide[2] + 1 * mm, y=top)
        if extra:
            doc.text(", ".join(extra), size=8, color=INK2, x=X[3], width=X[6] - X[3] - 2 * mm, y=top - 4.4 * mm, right=True)
        doc.text(str(numbers[index - 1]), size=9.5, x=X[0], width=wide[0], y=top)
        for column, value in ((3, str(line["count"])), (4, number(line["area"] * line["count"])), (5, number(line["rate"]))):
            doc.text(value, size=9.5, x=X[column], width=wide[column], y=top, right=True)
        doc.text(usd(line["total"]), "B", 9.5, x=X[6], width=wide[6], y=top, right=True)
        doc.y = min(y1, y2, top - (9 * mm if extra else 0)) - 1.2 * mm
        doc.rule(doc.y)
    if doc.y < 60 * mm:
        doc.page()
    doc.rule(doc.y, heavy=True)
    top = doc.y - 2 * mm
    doc.text("Итого", "B", 15, x=X[1], y=top)
    doc.text(usd(result["total"]), "B", 15, x=X[5] - 20 * mm, width=X[6] + wide[6] - X[5] + 20 * mm, y=top, right=True)
    y = top - 8 * mm
    summary = f"{result['pieces']} шт., {number(result['area'])} м²"
    doc.text(summary, size=10, color=INK2, x=X[1], y=y)
    if kgs:
        som = f"{round(float(result['total']) * kgs):,}".replace(",", " ")
        doc.text(f"≈ {som} сом по курсу {number(kgs)}", size=10, color=INK2, x=X[5] - 30 * mm, width=X[6] + wide[6] - X[5] + 30 * mm, y=y, right=True)
    doc.y = y - 9 * mm
    for note in notes:
        top = doc.y
        doc.c.setFillColor(INK2)
        doc.c.setFont("R", 9.5)
        doc.c.drawString(M, top - 9.5 * 1.34 + 3, "—")
        doc.text(note, size=9.5, x=M + 5 * mm)
        doc.y -= 0.8 * mm


def build(target, title: str, place: str, date: str, items: list[Item], result: dict, pictures: dict[int, Path],
          notes: list[str], cover: Path | None = None, kgs: float | None = None, numbers: list[int] | None = None):
    """``numbers`` are the numbers the master knows from the talk, when some positions were removed."""
    numbers = numbers or list(range(1, len(items) + 1))
    doc = Document(target, title, f"{place} · {date}")
    doc.page()
    doc.text(title, "B", 27, lead=1.14)
    doc.c.setFillColor(TAPE)
    doc.c.rect(M, doc.y - 4.6 * mm, 26 * mm, 1.6 * mm, stroke=0, fill=1)
    doc.y -= 11 * mm
    doc.text("Чертежи с размерами, как это будет выглядеть, цена каждой перегородки и общая смета. Обстановка на картинках условная.", size=12, color=INK2)
    doc.y -= 5 * mm
    if cover:
        doc.picture(cover, M, doc.y, W - 2 * M, 118 * mm, cover=True, pixels=1800)
        doc.y -= 125 * mm
    top = doc.y
    groups: dict[str, list] = {}
    for item, line in zip(items, result["lines"]):
        groups.setdefault(KINDS[item.kind] if item.kind != "door" or item.glass != "matte" else "Матовая дверь", []).append((item, line))
    for name, rows in groups.items():
        y = doc.y
        doc.text(name, size=11, x=M, y=y)
        doc.text(f"{sum(line['count'] for _, line in rows)} шт.", size=11, color=INK2, x=M + 80 * mm, width=30 * mm, y=y, right=True)
        doc.text(usd(sum(line["total"] for _, line in rows)), size=11, x=W - M - 45 * mm, width=45 * mm, y=y, right=True)
        doc.y = y - 7 * mm
        doc.rule(doc.y)
    doc.rule(top)
    y = doc.y - 1.5 * mm
    doc.text("Всего", "B", 15, y=y)
    doc.text(f"{result['pieces']} шт.", "B", 15, x=M + 70 * mm, width=40 * mm, y=y, right=True)
    doc.text(usd(result["total"]), "B", 15, x=W - M - 60 * mm, width=60 * mm, y=y, right=True)
    for index, (item, line) in enumerate(zip(items, result["lines"]), 1):
        item_page(doc, numbers[index - 1], item, line, pictures.get(index))
    estimate_pages(doc, items, result, notes, kgs, numbers)
    doc.c.save()
    return doc.number
