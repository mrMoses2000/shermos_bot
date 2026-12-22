"""Normalization helpers for user-facing LLM/action parameters."""

from __future__ import annotations

import re
from typing import Any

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
}

MATTING_ALIASES = {
    "нет": "none",
    "без": "none",
    "none": "none",
    "сплошная": "matting_solid",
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


LEAVES = {"sliding_2": 2, "sliding_3": 3, "sliding_4": 4}


def normalize_render_params(params: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(params)
    normalized["shape"] = normalize_shape(normalized.get("shape"))
    if "shape_side" in normalized:
        normalized["shape_side"] = normalize_shape_side(normalized.get("shape_side"))
    normalized["handle_position"] = normalize_handle_position(normalized.get("handle_position"))
    normalized["partition_type"] = normalize_partition_type(normalized.get("partition_type"))
    normalized["matting"] = normalize_matting(normalized.get("matting"))
    if "handle_wall" in normalized:
        normalized["handle_wall"] = normalize_wall(normalized.get("handle_wall"))
    if "door_wall" in normalized:
        normalized["door_wall"] = normalize_wall(normalized.get("door_wall"))
    normalized["glass_type"] = str(normalized.get("glass_type") or "1")
    normalized["frame_color"] = str(normalized.get("frame_color") or "1")
    if normalized.get("width_b") in ("", 0):
        normalized["width_b"] = None
    if normalized.get("width_c") in ("", 0):
        normalized["width_c"] = None

    if normalized.get("shape") == "Прямая":
        normalized.pop("width_b", None)
        normalized.pop("width_c", None)
        normalized.pop("shape_side", None)
        for wall in ("front", "side", "left", "right"):
            normalized.pop(f"rows_{wall}", None)
            normalized.pop(f"cols_{wall}", None)
        # "No glazing bars" means one pane per leaf, not one fixed pane for the whole opening.
        leaves = LEAVES.get(normalized["partition_type"], 0)
        custom = normalized.get("mullion_positions") or normalized.get("vertical_mullions")
        if normalized.get("cols") and int(normalized["cols"]) < leaves and not custom:
            normalized["cols"] = leaves
        if normalized.get("handle_wall") not in ("front", "main", None):
            normalized["handle_wall"] = "front"
        if normalized.get("door_wall") not in ("front", "main", None):
            normalized["door_wall"] = "front"

    if normalized.get("door_section") is not None:
        normalized["door_sections"] = [int(normalized["door_section"])]
    return normalized
