"""Our own front view of a partition with every size of the sheet. Draws on a ReportLab canvas, sizes in millimetres."""
from __future__ import annotations

from reportlab.lib.colors import Color, HexColor
from reportlab.pdfbase import pdfmetrics

from src.projects.materials import card
from src.projects.spec import Item, Leaf

INK, INK2, LINE = HexColor("#14181c"), HexColor("#525c66"), HexColor("#d5dbe0")
SMALL, NORMAL = 5.6, 7.4


def paper(kind: str, code: str) -> Color:
    """The colour of the price list as it looks on white paper: glass is pale, metal is almost as it is."""
    depth = 0.43 if kind == "glass" and code != "panel" else 0.9
    return Color(*(1 - depth * (1 - part) for part in card(kind, code)["color"][:3]))


def _spread(places: list[float], step: float, low: float, high: float) -> list[float]:
    """Labels of narrow segments are pushed apart, in their order, so that every figure can be read."""
    out = []
    for place in places:
        out.append(max(place, out[-1] + step) if out else max(place, low))
    limit = high
    for index in reversed(range(len(out))):
        out[index] = min(out[index], limit)
        limit = out[index] - step
    return out


def _dash(c, x0, y0, x1, y1):
    c.setDash(2.2, 1.8)
    c.line(x0, y0, x1, y1)
    c.setDash()


def _chain(c, sizes: list[int], start: float, scale: float, at: float, upright: bool, size=SMALL, font="R"):
    """A size chain: along x at the height `at`, or upwards along y at the distance `at`. The first size is the left or the top one."""
    c.setStrokeColor(INK2)
    c.setLineWidth(0.4)
    edges = [start]
    for value in sizes:
        edges.append(edges[-1] + (-value if upright else value) * scale)
    draw = (lambda u, v, u2, v2: c.line(v, u, v2, u2)) if upright else c.line
    draw(edges[0], at, edges[-1], at)
    for edge in edges:
        draw(edge - 1.3, at - 1.3, edge + 1.3, at + 1.3)
    middles = [(a + b) / 2 for a, b in zip(edges, edges[1:])]
    texts = [str(value) for value in sizes]
    wide = [pdfmetrics.stringWidth(text, font, size) + 2 > abs(b - a) for text, a, b in zip(texts, edges, edges[1:])]
    c.setFillColor(INK)
    c.setFont(font, size)
    if upright:
        ordered = list(reversed(middles))
        placed = list(reversed(_spread(ordered, size * 0.98, min(edges) + size * 0.3, max(edges) - size * 0.3)))
        for text, middle, place in zip(texts, middles, placed):
            if abs(place - middle) > 0.8:
                c.setLineWidth(0.25)
                c.line(at, middle, at - 3.2, place)
            c.drawRightString(at - 3.8, place - size * 0.35, text)
    elif any(wide):
        placed = _spread(middles, size * 0.98, min(edges) + size * 0.3, max(edges) - size * 0.3)
        for text, middle, place in zip(texts, middles, placed):
            if abs(place - middle) > 0.8:
                c.setLineWidth(0.25)
                c.line(middle, at, place, at - 3.2)
            c.saveState()
            c.translate(place + size * 0.35, at - 3.8)
            c.rotate(90)
            c.drawRightString(0, 0, text)
            c.restoreState()
    else:
        for text, middle in zip(texts, middles):
            c.drawCentredString(middle, at - size - 1.2, text)


def _hatch(c, x, y, w, h, step, color, slant):
    c.saveState()
    path = c.beginPath()
    path.rect(x, y, w, h)
    c.clipPath(path, stroke=0, fill=0)
    c.setStrokeColor(color)
    c.setLineWidth(0.3)
    at = x - (h if slant else 0)
    while at < x + w:
        c.line(at, y, at + (h if slant else 0), y + h)
        at += step
    c.restoreState()


def _leaf(c, item: Item, leaf: Leaf, x, top, height, scale):
    """One leaf, `top` is its upper edge."""
    c.setStrokeColor(INK)
    c.setLineWidth(0.35)
    c.setFillColor(paper("frame", item.frame))
    c.rect(x, top - height * scale, leaf.width * scale, height * scale, stroke=1, fill=1)
    y = top
    for row, down in enumerate(leaf.rows):
        if row % 2:
            u = x
            for column, across in enumerate(leaf.cols):
                if column % 2:
                    kind = leaf.panes.get(f"{row // 2 + 1}-{column // 2 + 1}", item.glass)
                    c.setFillColor(paper("glass", kind))
                    box = (u, y - down * scale, across * scale, down * scale)
                    c.setLineWidth(0.25)
                    c.rect(*box, stroke=1, fill=1)
                    if card("glass", kind)["look"] == "fluted":
                        _hatch(c, *box, 1.6, HexColor("#9fb0b3"), False)
                    if kind == "panel":
                        _hatch(c, *box, 2.0, HexColor("#777d82"), True)
                u += across * scale
        y -= down * scale


def _opening(c, leaf: Leaf, x, top, height, scale):
    w, h = leaf.width * scale, height * scale
    c.setStrokeColor(INK)
    c.setFillColor(INK)
    c.setLineWidth(0.6)
    if leaf.opens.startswith("swing"):  # As on the sheets: the corner of the sign points to the handle.
        hinge, free = (x, x + w) if leaf.opens == "swing_left" else (x + w, x)
        _dash(c, hinge, top, free, top - h * 0.6)
        _dash(c, free, top - h * 0.6, hinge, top - h)
    elif leaf.opens.startswith("slide"):
        way = 1 if leaf.opens == "slide_right" else -1
        middle, y, half = x + w / 2, top - h * 0.52, min(9, w * 0.3)
        c.line(middle - half, y, middle + half, y)
        tip = middle + way * half
        path = c.beginPath()
        path.moveTo(tip, y)
        path.lineTo(tip - way * 4, y + 1.7)
        path.lineTo(tip - way * 4, y - 1.7)
        path.close()
        c.drawPath(path, stroke=0, fill=1)
    elif w > 26 and height > 1200:
        c.setFont("R", SMALL)
        c.setFillColor(INK2)
        c.drawCentredString(x + w / 2, top - h * 0.54, "глухая")


def draw(c, item: Item, x: float, y: float, w: float, h: float) -> float:
    """The view in the box with the upper left corner x, y. Returns the scale: points for one millimetre."""
    order = {"left": 0, "front": 1, "right": 2}
    walls = sorted(item.walls, key=lambda wall: order[wall.side])
    chains = item.profile_known
    known = chains and len(item.main_tier.leaves[0].cols) >= 3
    left = 30 if chains or len(item.front.tiers) > 1 else 18
    left += 16 if chains or len(item.front.tiers) > 1 else 0
    bottom = (28 if known else 0) + 32 + (10 if len(walls) > 1 else 0)
    right, gap = 40 if item.base or item.above else 8, 34
    tall = item.height + item.base + (item.above or 0)
    scale = min((w - left - right - gap * (len(walls) - 1)) / sum(wall.width for wall in walls), (h - bottom - 8) / tall)
    used = left + sum(wall.width for wall in walls) * scale + gap * (len(walls) - 1) + right
    x += (w - used) / 2 + left
    floor = y - h + bottom
    top = floor + (item.base + item.height) * scale
    begin = x
    for index, wall in enumerate(walls):
        wide = wall.width * scale
        if item.base:
            c.setFillColor(HexColor("#e3e6e8"))
            c.setStrokeColor(INK2)
            c.setLineWidth(0.4)
            c.rect(x, floor, wide, item.base * scale, stroke=1, fill=1)
        at = top
        for tier in wall.tiers:
            u = x
            for leaf in tier.leaves:
                _leaf(c, item, leaf, u, at, tier.height, scale)
                u += leaf.width * scale
            u = x
            for leaf in tier.leaves:
                _opening(c, leaf, u, at, tier.height, scale)
                u += leaf.width * scale
            at -= tier.height * scale
        below, leaves = floor - 7, wall.tiers[-1].leaves
        if known and wall.side == "front":
            _chain(c, leaves[0].cols, x, scale, below, False)
            below -= 26
        if len(leaves) > 1:
            _chain(c, [leaf.width for leaf in leaves], x, scale, below, False, NORMAL)
            below -= 14
        _chain(c, [wall.width], x, scale, below, False, NORMAL, "B")
        if len(walls) > 1:
            c.setFont("R", NORMAL)
            c.setFillColor(INK2)
            c.drawCentredString(x + wide / 2, below - 20, "спереди" if wall.side == "front" else "сбоку")
        x += wide + gap
    end = x - gap
    c.setStrokeColor(INK)
    c.setLineWidth(0.9)
    c.line(begin - 6, floor, end + 6, floor)
    ceiling = floor + tall * scale
    if item.above is not None:
        c.line(begin - 6, ceiling, end + 6, ceiling)
    tiers = item.front.tiers
    at = begin - 8
    if chains:
        rows = [size for tier in tiers for size in tier.leaves[0].rows]
        if len(tiers) == 1:
            _chain(c, rows, top, scale, at, True)
            at -= 20
    if len(tiers) > 1:
        _chain(c, [tier.height for tier in tiers], top, scale, at, True, NORMAL)
        at -= 24
    _chain(c, [item.height], top, scale, at, True, NORMAL, "B")
    if item.base or item.above:
        _chain(c, [value for value in (item.above, item.height, item.base) if value], ceiling, scale, end + 32, True, NORMAL)
    return scale
