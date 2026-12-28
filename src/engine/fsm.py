"""Finite State Machine for parameter collection."""

from __future__ import annotations

from typing import Any

from src.render.photo.layout import draws_from_layout, one_hinged_leaf, product
from src.utils.json_tools import ensure_json_object

VALID_TRANSITIONS = {
    "idle": {"idle", "collecting", "scheduling"},
    "collecting": {"collecting", "confirming", "idle"},
    "confirming": {"rendering", "collecting", "idle"},
    "rendering": {"idle", "collecting", "confirming", "scheduling"},
    "scheduling": {"scheduling", "idle"},
}


def is_valid_transition(current_mode: str, next_mode: str) -> bool:
    return next_mode in VALID_TRANSITIONS.get(current_mode or "idle", set())


def _is_truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "да", "нужна", "нужен", "нужно", "хочу"}
    return bool(value)


def get_missing_params(collected_params: dict[str, Any], shape: str | None = None) -> list[str]:
    collected_params = ensure_json_object(collected_params)
    shape_value = shape or collected_params.get("shape")
    # Hinged doors end where the partition ends, so the client has to say whether that is the ceiling.
    # An order drawn before this question existed is not stopped by it.
    drawn = collected_params.get("_rendered_order_id") and not collected_params.get("_another")
    ceiling = ["ceiling_gap_mm"] if (
        collected_params.get("partition_type") == "swing" and collected_params.get("door_full_height") is not False
        and product(collected_params)[0] != "bathroom" and collected_params.get("place") and not drawn) else []
    # Glass that closes off a part of a room needs a way in. Without a door is the client's own choice, never a guess.
    door = ["no_door"] if (
        collected_params.get("partition_type") == "fixed" and product(collected_params)[0] != "bathroom"
        and collected_params.get("place") and not _is_truthy(collected_params.get("no_door"))) else []
    # A hinged door always has a handle, the client chooses the side. For sliding leaves the question is whether they want one.
    handle = [] if collected_params.get("partition_type") == "swing" else ["add_handle"]
    side = ["handle_position"] if collected_params.get("place") and one_hinged_leaf(collected_params) and not drawn else []
    if not collected_params.get("place") or product(collected_params)[1] == "frameless":
        # Bars, sections and grips are questions for framed partitions only.
        required = ["place", "shape", "partition_type", *door, "height", *ceiling, "width_a", "glass_type", "frame_color", "matting", *side]
        required += {"Г-образная": ["width_b", "shape_side"], "П-образная": ["width_b", "width_c"],
                     "Пятиугольная": ["width_b", "shape_side"]}.get(shape_value, [])
        return [key for key in required if key in door or collected_params.get(key) in (None, "")]
    required = [
        "shape",
        "partition_type",
        *door,
        "height",
        *ceiling,
        "width_a",
        "glass_type",
        "frame_color",
        "matting",
        *handle,
        *side,
    ]
    # Section grids depend on shape:
    #   - Прямая: top-level rows + cols
    #   - Г-образная: rows_front + cols_front + rows_side + cols_side (+ width_b, shape_side)
    #   - П-образная: rows_front/cols_front + rows_left/cols_left + rows_right/cols_right (+ width_b, width_c)
    if shape_value == "Прямая":
        required.extend(["rows", "cols"])
    elif shape_value == "Г-образная":
        required.extend([
            "rows_front", "cols_front",
            "rows_side", "cols_side",
            "width_b", "shape_side",
        ])
    elif shape_value == "П-образная":
        required.extend([
            "rows_front", "cols_front",
            "rows_left", "cols_left",
            "rows_right", "cols_right",
            "width_b", "width_c",
        ])
    elif shape_value == "Пятиугольная":
        required.extend(["width_b", "shape_side"])
    # Other types have one obvious place for the handle.
    if _is_truthy(collected_params.get("add_handle")) and not draws_from_layout(collected_params):
        required.append("handle_sections")
        if shape_value in {"Г-образная", "П-образная"}:
            required.append("handle_wall")
        # handle_side is NOT required: render falls back to "inside" if missing.
        # The LLM is encouraged to ask the client (especially for showers, where
        # "outside" is more comfortable), but no need to block the render.
    return [key for key in required if key in door or collected_params.get(key) in (None, "")]


def format_summary(collected_params: dict[str, Any]) -> str:
    collected_params = ensure_json_object(collected_params)
    labels = {
        "place": "Где стоит",
        "system": "Конструкция",
        "on_bath": "На борту ванны",
        "corner_entry": "Вход с угла",
        "matting_style": "Вид полос",
        "shape": "Форма",
        "shape_side": "Боковая сторона",
        "kind": "Изделие из каталога",
        "partition_type": "Тип перегородки",
        "no_door": "Клиент подтвердил, что двери не будет",
        "height": "Высота",
        "ceiling_gap_mm": "Отступ от потолка, мм",
        "width_a": "Ширина A (основная/центральная)",
        "width_b": "Ширина B (боковая/левая)",
        "width_c": "Ширина C (правая боковая)",
        "glass_type": "Стекло",
        "frame_color": "Профиль",
        "matting": "Матировка",
        "complex_pattern": "Сложный рисунок вставок",
        "rows": "Ряды",
        "cols": "Колонки",
        "rows_front": "Ряды основной стены",
        "cols_front": "Колонки основной стены",
        "rows_side": "Ряды боковой стены",
        "cols_side": "Колонки боковой стены",
        "rows_left": "Ряды левой стены",
        "cols_left": "Колонки левой стены",
        "rows_right": "Ряды правой стены",
        "cols_right": "Колонки правой стены",
        "frame_thickness": "Толщина рамы",
        "add_handle": "Ручка",
        "door_at": "Дверь душевой у угла или у стены",
        "handle_position": "Ручка у края",
        "handle_side": "Сторона ручки",
        "handle_wall": "Стена ручки",
        "handle_sections": "Секции ручки",
        "services": "Услуги",
    }
    lines = ["<b>Параметры перегородки:</b>"]
    for key, label in labels.items():
        if key in collected_params and collected_params[key] not in (None, ""):
            lines.append(f"{label}: {collected_params[key]}")
    return "\n".join(lines)
