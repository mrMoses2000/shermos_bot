"""What a type of partition costs: steps by size, each with a sum per item, per square metre or both.

A step holds only its upper limit. The first step whose limit is not smaller than the size counts; a step without a limit is
for everything larger. No such step, or a step without sums: the master names the price. The same rule in SQL is in
docs/PRICES.md, and a test compares the two.
"""
from __future__ import annotations

from src.render.photo.layout import PENTAGON, glass_width

_LIMIT = {"width": ("ширина до", "м", "шире"), "side": ("большая сторона до", "м", "больше"), "area": ("площадь до", "м²", "больше")}
_WALLS = {"Г-образная": ("width_a", "width_b"), "П-образная": ("width_a", "width_b", "width_c")}


def area_of(params: dict) -> float | None:
    """Square metres of glass. None: a size is not known yet."""
    if not params.get("height") or not params.get("width_a"):
        return None
    height = float(params["height"])
    if params.get("shape") == PENTAGON:
        return round(glass_width(params) * height, 3)
    width = 0.0
    for wall in _WALLS.get(params.get("shape"), ("width_a",)):
        width += float(params.get(wall) or 0)  # sum() rounds in another way, and an issued order would differ by some cents.
    return round(width * height, 3)


def size_of(measure: str, params: dict) -> float | None:
    """The size that chooses the step. None: it is not known yet."""
    if measure == "none":
        return 0.0
    if measure == "area":
        return area_of(params)
    sides = [float(params[wall]) for wall in ("width_a", "width_b")[:2 if measure == "side" else 1] if params.get(wall)]
    return round(max(sides), 3) if sides else None


def step_for(kind: dict, params: dict) -> dict | None:
    """The step of a type for these sizes. None: the size is not known, or it is larger than the last step."""
    size = size_of(kind["measure"], params)
    if size is None:
        return None
    return next((step for step in ordered(kind["steps"]) if step["up_to"] is None or size <= step["up_to"]), None)


def ordered(steps: list[dict]) -> list[dict]:
    return sorted(steps, key=lambda step: (step["up_to"] is None, step["up_to"] or 0))


def named(step: dict | None) -> bool:
    """Whether the owner has named a sum. Zero is no price of a partition."""
    return bool(step and (step["per_item"] or step["per_sqm"]))


def extra_sqm(step: dict, area: float) -> float:
    """Square metres that are paid on top of the price per item."""
    return round(max(0.0, area - step["sqm_included"]), 3) if step["per_sqm"] else 0.0


def base_price(step: dict, area: float) -> float:
    return round((step["per_item"] or 0) + round(extra_sqm(step, area) * (step["per_sqm"] or 0), 2), 2)


def sum_words(step: dict, currency: str = "$") -> str:
    """«400 $ за изделие и 130 $ за каждый м² сверх 3 м²»"""
    if not named(step):
        return "цену называет мастер"
    item = f"{_number(step['per_item'])} {currency} за изделие" if step["per_item"] else ""
    rate = f"{_number(step['per_sqm'])} {currency} за " if step["per_sqm"] else ""
    if rate:
        rate += f"каждый м² сверх {_number(step['sqm_included'])} м²" if step["sqm_included"] else "м²"
    return " и ".join(filter(None, (item, rate)))


def words(kind: dict, currency: str = "$") -> str:
    """All steps in one line: «ширина до 1,2 м: 250 $ за изделие; до 1,6 м: 260 $ за изделие; шире: цену называет мастер»."""
    steps = ordered(kind["steps"])
    limited = [step for step in steps if step["up_to"] is not None]
    rest = next((step for step in steps if step["up_to"] is None), {"per_item": None, "per_sqm": None})
    if not limited:
        return sum_words(rest, currency)
    first, unit, more = _LIMIT[kind["measure"]]
    parts = [f"{'до' if number else first} {_number(step['up_to'])} {unit}: {sum_words(step, currency)}"
             for number, step in enumerate(limited)]
    return "; ".join([*parts, f"{more}: {sum_words(rest, currency)}"])


def _number(value) -> str:
    return f"{float(value):.3f}".rstrip("0").rstrip(".").replace(".", ",")
