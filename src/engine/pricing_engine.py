"""Price calculation engine."""

from __future__ import annotations

from typing import Any

from src.engine.pricing_cache import PricingCache, matting_addon, pricing_cache
from src.render.photo.layout import PENTAGON, glass_width


def _area(shape: str, height: float, width_a: float, width_b: float = 0, width_c: float = 0) -> float:
    total_width = width_a
    if shape in {"Г-образная", "П-образная"}:
        total_width += width_b or 0
    if shape == "П-образная":
        total_width += width_c or 0
    return round(total_width * height, 3)


def service_lines(pc: PricingCache, area: float, asked: dict[str, int] | None) -> list[dict[str, Any]]:
    """Services in this calculation: the constant ones and those that the client asked for."""
    lines = []
    for row in pc.services():
        meta = row.get("metadata") or {}
        count = (asked or {}).get(row["id"]) or (1 if meta.get("mode") == "always" else 0)
        if count:
            times = area if meta.get("unit") == "sqm" else count if meta.get("unit") == "piece" else 1
            lines.append({"id": row["id"], "name": row["name"], "amount": round(float(row["amount"]) * times, 2)})
    return lines


def calculate_price(
    shape: str,
    height: float,
    width_a: float,
    width_b: float = 0,
    width_c: float = 0,
    glass_type: str = "1",
    frame_color: str = "1",
    rows: int = 1,
    cols: int = 2,
    add_handle: bool = False,
    partition_type: str = "sliding_2",
    matting: str = "none",
    complex_pattern: bool = False,
    cache: PricingCache | None = None,
    place: str = "room",
    system: str | None = None,
    shape_side: str | None = None,
    door_width: float | None = None,
    matting_style: str | None = None,
    services: dict[str, int] | None = None,
    door_leaves: int = 1,
) -> dict[str, Any]:
    pc = cache or pricing_cache
    params = {"place": place, "system": system, "shape": shape, "partition_type": partition_type,
              "glass_type": glass_type, "shape_side": shape_side, "door_width": door_width,
              "width_a": width_a, "width_b": width_b, "width_c": width_c}
    area = (round(glass_width(params) * height, 3) if shape == PENTAGON
            else _area(shape, height, width_a, width_b or 0, width_c or 0))
    if pc.is_on_request(params):
        return {"total_price": None, "currency": "USD", "on_request": True,
                "details": {"area_sq_m": area, "partition_type": partition_type, "matting": matting}}

    family = pc.family(params)
    base_rate = pc.get_family_rate(family) if family else pc.get_base_rate(partition_type)
    base_price = area * base_rate

    glass_price = area * (pc.glass_surcharge(glass_type, framed=not family) or 0.0)

    matting_price = 0.0
    if matting != "none":
        matting_price = area * pc.get_addon_price(matting_addon(matting, matting_style))

    pattern_price = 0.0
    if complex_pattern:
        pattern_price = area * pc.get_addon_price("complex_pattern")

    # The extra rates are named "with hardware", so their handle is already paid for.
    # A handle is priced per piece, and a door of two leaves needs two.
    handle_price = pc.get_addon_price("handle") * door_leaves if add_handle and not family else 0.0

    subtotal = base_price + glass_price + matting_price + pattern_price

    frame_surcharge = subtotal * (pc.frame_percent(frame_color) or 0.0) / 100

    subtotal_with_frame = subtotal + frame_surcharge
    discount_rate, discount_threshold = pc.get_volume_discount()
    discount = subtotal_with_frame * discount_rate if area > discount_threshold else 0.0
    # The volume discount is for the partition itself, not for delivery and other services.
    extra = service_lines(pc, area, services)
    total = subtotal_with_frame - discount + handle_price + sum(line["amount"] for line in extra)

    return {
        "total_price": round(total, 2),
        "currency": "USD",
        "details": {
            "area_sq_m": area,
            "partition_type": partition_type,
            "base_rate_per_sqm": base_rate,
            "base_price": round(base_price, 2),
            "glass_price": round(glass_price, 2),
            "matting": matting,
            "matting_price": round(matting_price, 2),
            "complex_pattern_price": round(pattern_price, 2),
            "frame_surcharge": round(frame_surcharge, 2),
            "volume_discount": round(discount, 2),
            "handle_price": handle_price,
            "services": extra,
            "rows": rows,
            "cols": cols,
        },
    }
