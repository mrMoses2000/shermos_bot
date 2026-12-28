"""Normalization helpers for user-facing LLM/action parameters."""

from __future__ import annotations

import re
from typing import Any

from src.render.photo.layout import (
    LEAVES, PENTAGON, door_leaves, door_walls, free_screen, more_doors, on_wall, one_hinged_leaf, product,
    usual_end)

SHAPE_ALIASES = {
    "прямая": "Прямая",
    "прямой": "Прямая",
    "straight": "Прямая",
    "l": "Г-образная",
    "г": "Г-образная",
    "г-образная": "Г-образная",
    "угловая": "Г-образная",
    "u": "П-образная",
    "п": "П-образная",
    "п-образная": "П-образная",
    "пятиугольная": "Пятиугольная",
    "пятиугольник": "Пятиугольная",
    "трапеция": "Пятиугольная",
}

PLACE_ALIASES = {
    "bathroom": "bathroom", "ванная": "bathroom", "ванна": "bathroom", "душ": "bathroom",
    "душевая": "bathroom", "санузел": "bathroom",
    "room": "room", "комната": "room", "квартира": "room", "дом": "room", "кухня": "room",
    "спальня": "room", "гостиная": "room", "межкомнатная": "room",
    "office": "office", "офис": "office", "магазин": "office", "салон": "office",
}

SYSTEM_ALIASES = {
    "framed": "framed", "в профиле": "framed", "лофт": "framed", "с рамой": "framed",
    "frameless": "frameless", "без рамы": "frameless", "безрамная": "frameless", "цельное стекло": "frameless",
}

MATTING_STYLES = {
    "fade": "fade", "band": "band", "lines": "lines",
    "полосы с переходом": "fade", "широкая полоса": "band", "прозрачные полосы": "lines",
}

_SHAPE_PARENS_RE = re.compile(r"\s*\([^)]*\)\s*$")

HANDLE_POSITION_ALIASES = {
    "left": "Лево",
    "лево": "Лево",
    "слева": "Лево",
    "center": "Центр",
    "центр": "Центр",
    "по центру": "Центр",
    "right": "Право",
    "право": "Право",
    "справа": "Право",
}

SHAPE_SIDE_ALIASES = {
    "left": "left",
    "лево": "left",
    "слева": "left",
    "левая": "left",
    "левой": "left",
    "left side": "left",
    "right": "right",
    "право": "right",
    "справа": "right",
    "правая": "right",
    "правой": "right",
    "right side": "right",
}

PARTITION_TYPE_ALIASES = {
    "стационарная": "fixed",
    "стационарный": "fixed",
    "fixed": "fixed",
    "раздвижная 2": "sliding_2",
    "раздвижная 2 створки": "sliding_2",
    "2 створки": "sliding_2",
    "sliding_2": "sliding_2",
    "sliding2": "sliding_2",
    "раздвижная 3": "sliding_3",
    "раздвижная 3 створки": "sliding_3",
    "3 створки": "sliding_3",
    "sliding_3": "sliding_3",
    "sliding3": "sliding_3",
    "раздвижная 4": "sliding_4",
    "раздвижная 4 створки": "sliding_4",
    "4 створки": "sliding_4",
    "sliding_4": "sliding_4",
    "sliding4": "sliding_4",
    **{alias: f"sliding_{n}" for n in (5, 6) for alias in (f"раздвижная {n}", f"раздвижная {n} створок", f"{n} створок", f"sliding_{n}", f"sliding{n}")},
    "распашная": "swing",
    "распашной": "swing",
    "дверь на петлях": "swing",
    "swing": "swing",
}

# «Распашная, 2 створки» is one hinged door of two leaves, not a sliding partition.
DOUBLE_SWING = {"swing_2", "swing2", "распашная 2", "распашная 2 створки", "распашная двустворчатая", "двустворчатая",
                "двустворчатая распашная", "две распашные створки"}

MATTING_ALIASES = {
    "нет": "none",
    "без": "none",
    "none": "none",
    "сплошная": "matting_solid",
    "сплошное": "matting_solid",
    "матовое": "matting_solid",
    "матовая": "matting_solid",
    "сплошная матировка": "matting_solid",
    "matting_solid": "matting_solid",
    "полосы": "matting_stripes",
    "матовые полосы": "matting_stripes",
    "matting_stripes": "matting_stripes",
    "рисунок": "matting_logo",
    "логотип": "matting_logo",
    "матовый рисунок": "matting_logo",
    "matting_logo": "matting_logo",
}

# Words of clients for the first catalogue. A name that the owner has given comes before them, see PricingCache.resolve.
GLASS_ALIASES = {
    "прозрачное": "1", "clear": "1",
    "серое": "2", "графит": "2", "графитовое": "2", "тонированное": "2", "чёрное": "2", "черное": "2", "тёмное": "2", "темное": "2", "gray": "2",
    "бронза": "3", "бронзовое": "3", "коричневое": "3", "bronze": "3",
    "рифлёное": "4", "рифленое": "4", "fluted": "4",
}

WALL_ALIASES = {
    "front": "front",
    "main": "front",
    "основная": "front",
    "основной": "front",
    "центральная": "front",
    "передняя": "front",
    "side": "side",
    "боковая": "side",
    "боковой": "side",
    "left": "left",
    "слева": "left",
    "левая": "left",
    "левой": "left",
    "right": "right",
    "справа": "right",
    "правая": "right",
    "правой": "right",
}


# The end of a shower wall where the door is. The narrow fixed pane takes the other end.
DOOR_AT = {
    "corner": "corner", "угол": "corner", "у угла": "corner", "от угла": "corner",
    "wall": "wall", "стена": "wall", "у стены": "wall",
    "left": "left", "слева": "left", "лево": "left", "right": "right", "справа": "right", "право": "right",
}


def normalize_shape(value: str | None) -> str:
    if not value:
        return "Прямая"
    # Strip trailing parentheticals like "П-образная (ниша)" — Gemini sometimes
    # appends descriptive suffixes that survive into render params and break
    # exact-match validation downstream.
    stripped = _SHAPE_PARENS_RE.sub("", value.strip())
    return SHAPE_ALIASES.get(stripped.lower(), stripped)


def normalize_handle_position(value: str | None) -> str:
    if not value:
        return "Право"
    stripped = value.strip()
    return HANDLE_POSITION_ALIASES.get(stripped.lower(), stripped)


def normalize_shape_side(value: str | None) -> str | None:
    if not value:
        return None
    stripped = value.strip()
    return SHAPE_SIDE_ALIASES.get(stripped.lower(), stripped.lower())


def normalize_partition_type(value: str | None) -> str:
    if not value:
        return "sliding_2"
    stripped = value.strip()
    return PARTITION_TYPE_ALIASES.get(stripped.lower(), stripped)


def normalize_matting(value: str | None) -> str:
    if not value:
        return "none"
    stripped = value.strip()
    return MATTING_ALIASES.get(stripped.lower(), stripped)


def normalize_wall(value: str | None) -> str | None:
    if not value:
        return None
    stripped = value.strip()
    return WALL_ALIASES.get(stripped.lower(), stripped.lower())


def is_frameless(params: dict[str, Any]) -> bool:
    """Showers are always frameless. An office may choose, a room has a profile unless asked otherwise."""
    return product(params)[1] == "frameless"


def _alias(params: dict[str, Any], key: str, aliases: dict[str, str]) -> None:
    value = str(params.get(key) or "").strip().lower()
    if value:
        params[key] = aliases.get(value, value)
    else:
        params.pop(key, None)


def _door_at(params: dict[str, Any]) -> str | None:
    """Only a shower door beside one fixed pane has two possible ends. In other places door_section names the pane."""
    value, kind = DOOR_AT.get(str(params.get("door_at") or "").strip().lower()), params["partition_type"]
    if (not value or product(params)[0] != "bathroom" or params["shape"] == PENTAGON or params.get("corner_entry")
            or not (kind == "sliding_2" or (kind == "swing" and door_leaves(params) == 1))):
        return None
    main, _, last = door_walls(params)
    if not last or 0 < main < last:  # Both ends are alike: two walls of a niche or two glass corners.
        return value if value in ("left", "right") and not free_screen(params) else None
    if value in ("left", "right"):  # Said for one wall, it would turn over when the door moves to the other one.
        return "corner" if value == usual_end(main, last) else "wall"
    return value


def _doors_and_rails(params: dict[str, Any]) -> None:
    """Doors in several walls, and leaves that slide along the wall. What does not fit the partition is not written down."""
    if str(params.get("slide_on_wall")).strip().lower() in ("true", "1", "yes", "да"):
        params["slide_on_wall"] = True
    if not on_wall(params):
        params.pop("slide_on_wall", None)
    asked = params.pop("more_doors", None)
    asked = re.split(r"[,;\s]+", asked) if isinstance(asked, str) else asked if isinstance(asked, (list, tuple)) else []
    params["more_doors"] = [WALL_ALIASES.get(str(name).strip().lower(), "") for name in asked]
    names = {2: ("left", "front", "right"), 1: ("front", "side") if door_walls(params)[1] == 0 else ("side", "front")}
    found = more_doors(params)
    if found:
        params["more_doors"] = [names[door_walls(params)[2]][number] for number in found]
    else:
        del params["more_doors"]


def _millimetres(value: Any) -> int | None:
    """Distance from the partition to the ceiling. 0 is an answer: up to the ceiling. What is not clear is asked again."""
    text = str("" if value is None or value is True else value).strip().lower().replace(",", ".")
    if text in ("0", "0.0", "false", "нет", "до потолка"):
        return 0
    found = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(мм|mm|см|cm|м|m)?", text)
    if not found:
        return None
    number, unit = float(found[1]), found[2]
    scale = {"мм": 1, "mm": 1, "см": 10, "cm": 10, "м": 1000, "m": 1000}.get(unit, 1000 if number < 1 else 1)
    size = round(number * scale)
    return size if size <= 2500 else None


def split_matting(name: str | None) -> dict[str, str]:
    """Order fields of a price key: every kind of stripes is `matting_stripes` with a style of its own."""
    key = str(name or "none").strip().lower().removeprefix("addon_")
    if key in ("matting_fade", "matting_band", "matting_lines"):
        return {"matting": "matting_stripes", "matting_style": key.removeprefix("matting_")}
    return {"matting": key}


def normalize_render_params(params: dict[str, Any]) -> dict[str, Any]:
    normalized = {**params, **split_matting(params.get("matting"))}
    for key, aliases in (("place", PLACE_ALIASES), ("system", SYSTEM_ALIASES), ("matting_style", MATTING_STYLES)):
        _alias(normalized, key, aliases)
    normalized["shape"] = normalize_shape(normalized.get("shape"))
    if "shape_side" in normalized:
        normalized["shape_side"] = normalize_shape_side(normalized.get("shape_side"))
    normalized["handle_position"] = normalize_handle_position(normalized.get("handle_position"))
    if str(normalized.get("partition_type") or "").strip().lower() in DOUBLE_SWING:
        normalized["partition_type"] = "swing"
        normalized["door_leaves"] = 2
    normalized["partition_type"] = normalize_partition_type(normalized.get("partition_type"))
    if str(normalized.get("door_leaves") or "").strip().lower() in ("2", "2.0", "две", "двустворчатая"):
        normalized["door_leaves"] = 2
    # One leaf and a door as high as the partition are not written down, so old orders stay equal to the new ones.
    if door_leaves(normalized) == 1:
        normalized.pop("door_leaves", None)
    low = str(normalized.pop("door_full_height", "")).strip().lower() in ("false", "0", "no", "нет")
    if low and normalized["partition_type"] == "swing" and product(normalized)[0] != "bathroom":
        normalized["door_full_height"] = False
    if normalized["partition_type"] == "swing":  # Such a door always has a handle. On which side, the client says.
        normalized["add_handle"] = True
        if not one_hinged_leaf(normalized):
            normalized["handle_position"] = "Право"
        elif params.get("handle_position") in (None, "") or normalized["handle_position"] not in ("Лево", "Право"):
            normalized.pop("handle_position")
    gap = _millimetres(normalized.pop("ceiling_gap_mm", None))
    if gap is not None and product(normalized)[0] != "bathroom":
        normalized["ceiling_gap_mm"] = gap
    normalized["matting"] = normalize_matting(normalized.get("matting"))
    if "handle_wall" in normalized:
        normalized["handle_wall"] = normalize_wall(normalized.get("handle_wall"))
    if "door_wall" in normalized:
        normalized["door_wall"] = normalize_wall(normalized.get("door_wall"))
    glass = str(normalized.get("glass_type") or "1")
    normalized["glass_type"] = GLASS_ALIASES.get(glass.strip().lower(), glass)
    normalized["frame_color"] = str(normalized.get("frame_color") or "1")
    if normalized.get("width_b") in ("", 0):
        normalized["width_b"] = None
    if normalized.get("width_c") in ("", 0):
        normalized["width_c"] = None

    for key, widest in (("door_width", 2.5), ("pane_width", 3.5)):
        if key in normalized:
            try:
                width = float(str(normalized[key]).replace(",", "."))
            except ValueError:
                width = 0
            width = width / 1000 if width >= 400 else width / 100 if width >= 40 else width
            # An impossible width is left to the usual proportions, the master measures the opening anyway.
            normalized[key] = width if 0.4 <= width <= widest else None
    if normalized.get("door_leaves") == 2 and normalized.get("door_width"):
        # The width is that of the whole door. Less than a metre can only be the width of one leaf.
        width = normalized["door_width"]
        normalized["door_width"] = None if width < 0.5 else width * 2 if width < 1 else width
    if "door_section" in normalized:
        try:
            normalized["door_section"] = int(normalized["door_section"]) or None
        except (TypeError, ValueError):
            normalized["door_section"] = None

    if is_frameless(normalized):
        # Whole panes have no glazing bars and the grip is a part of the door. The place of the door is the client's choice.
        has_door = normalized["partition_type"] != "fixed"
        if has_door and not normalized.get("door_wall") and normalized.get("handle_wall"):
            normalized["door_wall"] = normalized["handle_wall"]
        if not has_door or normalized["shape"] == "Пятиугольная" or normalized.get("corner_entry"):
            normalized.pop("door_wall", None)
        if normalized["partition_type"] != "swing" or product(normalized)[0] == "bathroom":
            normalized.pop("door_section", None)
        if product(normalized)[0] == "bathroom":
            normalized.pop("pane_width", None)
        for name in ("rows", "cols", "handle_sections", "handle_wall", "door_sections",
                     "mullion_positions", "vertical_mullions", "horizontal_mullions"):
            for suffix in ("", "_front", "_side", "_left", "_right"):
                normalized.pop(name + suffix, None)
        normalized["add_handle"] = has_door
    else:
        normalized.pop("pane_width", None)  # Sections of a metal profile are counted by cols.
    if normalized.get("place") == "bathroom" and normalized.get("system"):
        normalized["system"] = "frameless"
    if normalized.get("corner_entry"):
        # Two doors meet at the corner: a fixed pane and a door on each wall.
        fits = normalized["shape"] == "Г-образная" and normalized["partition_type"].startswith("sliding")
        normalized["corner_entry"] = fits
        if fits:
            normalized["partition_type"] = "sliding_4"
    if normalized.get("matting") != "matting_stripes":
        normalized.pop("matting_style", None)

    if normalized.get("shape") == "Прямая":
        normalized.pop("width_b", None)
        normalized.pop("width_c", None)
        normalized.pop("shape_side", None)
        for wall in ("front", "side", "left", "right"):
            normalized.pop(f"rows_{wall}", None)
            normalized.pop(f"cols_{wall}", None)
        # "No glazing bars" means one pane per leaf, not one fixed pane for the whole opening.
        leaves = 0 if is_frameless(normalized) else LEAVES.get(normalized["partition_type"], 0)
        custom = normalized.get("mullion_positions") or normalized.get("vertical_mullions")
        if normalized.get("cols") and int(normalized["cols"]) < leaves and not custom:
            normalized["cols"] = leaves
        if normalized.get("handle_wall") not in ("front", "main", None):
            normalized["handle_wall"] = "front"
        if normalized.get("door_wall") not in ("front", "main", None):
            normalized["door_wall"] = "front"

    if (end := _door_at(normalized)) is None:
        normalized.pop("door_at", None)
    else:
        normalized["door_at"] = end
    if normalized.get("door_section") is not None:
        normalized["door_sections"] = [int(normalized["door_section"])]
    _doors_and_rails(normalized)
    return normalized
