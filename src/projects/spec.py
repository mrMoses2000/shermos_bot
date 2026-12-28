"""One partition from a design project, exactly as it is dimensioned on the sheet. Millimetres.

A leaf is described by two chains, the way drawings give them: profile, glass, profile … from the left and from the top.
The sums must agree with the leaf, so a misread figure shows up before anything is drawn or priced.
"""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Opens = Literal["fixed", "slide_left", "slide_right", "swing_left", "swing_right"]  # The hinges are on the named side.
Code = Annotated[str, Field(min_length=1, max_length=60)]  # Of the price list, checked in materials.py: a saved one may be off sale now.
SPECIAL = {"matte", "panel"}  # Frosted glass and a solid insert stand beside the glasses of the price list.
KINDS = {"loft": "Лофт-перегородка", "shower": "Душевая в профиле", "screen": "Экран у ванны", "door": "Лофт-дверь", "fins": "Стеклянные рёбра",
         "front": "Стеклянный фасад шкафа"}

# Names of fields and values that a model lets slip into its remarks. People read them in the document.
_SERVICE = {
    "slide_left": "«сдвигается влево»", "slide_right": "«сдвигается вправо»", "swing_left": "«петли слева»", "swing_right": "«петли справа»",
    "fixed": "глухая", "none": "нет", "null": "неизвестно", "cols": "деление по ширине", "rows": "деление по высоте", "panes": "ячейки",
    "leaves": "створки", "tiers": "ярусы", "handle": "ручка", "profile": "профиль", "frame": "профиль", "glass": "стекло", "opens": "открывание",
    "base": "под стеклом", "above": "до потолка", "matte": "матовое", "panel": "глухая вставка", "plate": "пластина с замком",
    "pull": "вертикальная ручка", "bar": "длинная штанга", "knob": "кнопка", "towel": "полотенцедержатель", "width": "ширина", "height": "высота",
}
_SLIPS = ((re.compile(r"\b(?:cols\s*(?:/|и|,)\s*rows|rows\s*(?:/|и|,)\s*cols)\b(?:\s+(?:пуст\w+|\[\]))?"), "деление на ячейки не указано"),
          (re.compile(r"\bручк\w+[\s:=—-]+none\b"), "без ручки"),
          (re.compile(r"[,;]?\s*\bprofile_known\b[\s:=]*(?:true|false)?"), ""),
          (re.compile(r"\b(" + "|".join(_SERVICE) + r")\b"), lambda found: _SERVICE[found[1]]))


def human(text: str) -> str:
    for slip, words in _SLIPS:
        text = slip.sub(words, text)
    return text


def clip(text: str, limit: int) -> str:
    """Long remarks end at a word, with a sign that something is left out."""
    return text if len(text) <= limit else text[:limit - 1].rsplit(None, 1)[0].rstrip(" ,;:—-") + "…"


class Leaf(BaseModel):
    width: int = Field(ge=30, le=6000)
    opens: Opens = "fixed"
    cols: list[int] = []
    rows: list[int] = []
    panes: dict[str, Code] = {}  # "row-column" from the top left corner, for panes that differ from the glass of the item.
    handle: Literal["none", "pull", "plate", "bar", "knob", "towel"] = "none"


class Tier(BaseModel):
    height: int = Field(ge=30, le=6000)
    leaves: list[Leaf] = Field(min_length=1, max_length=12)


class Wall(BaseModel):
    side: Literal["front", "left", "right"] = "front"
    tiers: list[Tier] = Field(min_length=1, max_length=4)  # From the top: a transom, then the leaves.

    @property
    def width(self) -> int:
        return sum(leaf.width for leaf in self.tiers[-1].leaves)

    @property
    def height(self) -> int:
        return sum(tier.height for tier in self.tiers)


class Item(BaseModel):
    kind: Literal["loft", "shower", "screen", "door", "fins", "front"]
    name: str = Field(min_length=2, max_length=90)
    mark: str = Field("", max_length=30)
    where: str = Field("", max_length=120)
    sheets: str = Field("", max_length=120)
    count: int = Field(1, ge=1, le=99)
    walls: list[Wall] = Field(min_length=1, max_length=3)
    base: int = Field(0, ge=0, le=1500)     # Podium or bath rim under the glass.
    above: int | None = Field(None, ge=0, le=3000)  # From the top of the product to the ceiling.
    profile: int = Field(20, ge=5, le=150)  # Used only where the sheet gives no chain.
    profile_known: bool = True
    glass: Code = "1"
    frame: Code = "1"
    room: Literal["", "hall", "kitchen", "bedroom", "bathroom"] = ""  # Drawn as for every client: the interior of the project is not copied.
    view: Literal["open", "closed"] = "open"  # The picture shows how it opens, unless the master wants it closed.
    pattern: bool = False                   # Bars that are not an even grid: a surcharge of the price list.
    guess: str = Field("", max_length=300)  # Why the price is an assumption: the price list has no exact row.
    ask: list[str] = []                     # What has to be settled before the order.
    notes: list[str] = []

    @field_validator("sheets", mode="before")
    @classmethod
    def _sheets(cls, value):
        return ", ".join(map(str, value)) if isinstance(value, list) else value

    @field_validator("ask", "notes")
    @classmethod
    def _remarks(cls, value):
        return [human(text) for text in value]

    @field_validator("room", mode="before")
    @classmethod
    def _room(cls, value):
        """The words of a sheet, also names of the people who live there, must not reach the drawing computer."""
        return value if value in ("hall", "kitchen", "bedroom", "bathroom") else ""

    @model_validator(mode="after")
    def _walls(self):
        sides = [wall.side for wall in self.walls]
        if sides[0] != "front" or len(set(sides)) != len(sides):
            raise ValueError("the first wall is the front one and every side is named once")
        for wall in self.walls:
            for tier in wall.tiers:
                for leaf in tier.leaves:
                    edge = self.profile
                    leaf.cols = leaf.cols or [edge, leaf.width - 2 * edge, edge]
                    leaf.rows = leaf.rows or [edge, tier.height - 2 * edge, edge]
        return self

    @property
    def front(self) -> Wall:
        return self.walls[0]

    @property
    def height(self) -> int:
        return self.front.height

    @property
    def area(self) -> float:
        """Square metres of one piece, by the size on the sheet."""
        return round(sum(wall.width * wall.height for wall in self.walls) / 1e6, 3)

    @property
    def main_tier(self) -> Tier:
        return self.front.tiers[-1]

    @property
    def leaves(self) -> list[Leaf]:
        return [leaf for wall in self.walls for tier in wall.tiers for leaf in tier.leaves]

    @property
    def opening(self) -> str:
        """The price group: fixed, swing, sliding_2 … sliding_6."""
        kinds = [leaf.opens for leaf in self.leaves]
        if any(kind.startswith("slide") for kind in kinds):
            return "sliding_" + str(max(2, *(len(tier.leaves) for wall in self.walls for tier in wall.tiers
                                             if any(leaf.opens.startswith("slide") for leaf in tier.leaves))))
        return "swing" if any(kind.startswith("swing") for kind in kinds) else "fixed"

    def cells(self) -> list[str]:
        """The glass of every pane, leaf by leaf."""
        return [leaf.panes.get(f"{row}-{column}", self.glass) for leaf in self.leaves
                for row in range(1, len(leaf.rows) // 2 + 1) for column in range(1, len(leaf.cols) // 2 + 1)]

    def shares(self) -> dict[str, float]:
        """Which part of the glass is of which kind. Prices of special glass count only its own part."""
        out: dict[str, float] = {}
        sizes = [high * wide for leaf in self.leaves for high in leaf.rows[1::2] for wide in leaf.cols[1::2]]
        for kind, size in zip(self.cells(), sizes):
            out[kind] = out.get(kind, 0) + size
        return {kind: size / sum(out.values()) for kind, size in out.items()}

    def size_text(self) -> str:
        return f"{' + '.join(str(wall.width) for wall in self.walls)} × {self.height} мм"

    def plan(self) -> dict:
        """What the drawing of the parts needs, without Pydantic: the picture server has the standard library only."""
        return self.model_dump(include={"kind", "walls", "base", "above", "glass", "frame", "room", "count", "view"})


def problems(item: Item) -> list[str]:
    """Sums that do not agree, in words for the master."""
    found = []
    for wall in item.walls:
        at = {"front": "", "left": "левая сторона: ", "right": "правая сторона: "}[wall.side]
        if wall.height != item.height:
            found.append(f"{at}высота {wall.height}, а у передней {item.height}")
        for tier in wall.tiers:
            width = sum(leaf.width for leaf in tier.leaves)
            if width != wall.width:
                found.append(f"{at}фрамуга шириной {width}, а створки под ней {wall.width}")
            for number, leaf in enumerate(tier.leaves, 1):
                for chain, size, label in ((leaf.cols, leaf.width, "по ширине"), (leaf.rows, tier.height, "по высоте")):
                    if len(chain) < 3 or len(chain) % 2 == 0:
                        found.append(f"{at}створка {number}: цепочка {label} должна идти профиль, стекло, профиль, а в ней {len(chain)}")
                    elif min(chain) <= 0 or sum(chain) != size:
                        found.append(f"{at}створка {number}: цепочка {label} {'+'.join(map(str, chain))} = {sum(chain)}, а размер {size}")
                for key in leaf.panes:
                    row, _, column = key.partition("-")
                    if not (row.isdigit() and column.isdigit() and 1 <= int(row) <= len(leaf.rows) // 2
                            and 1 <= int(column) <= len(leaf.cols) // 2):
                        found.append(f"{at}створка {number}: нет стекла {key}")
    return found
