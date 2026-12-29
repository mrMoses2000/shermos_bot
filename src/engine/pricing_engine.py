"""Price calculation engine."""

from __future__ import annotations

from typing import Any

from src.engine import steps
from src.engine.pricing_cache import PricingCache, matting_addon, pricing_cache


def service_lines(pc: PricingCache, area: float, asked: dict[str, int] | None) -> list[dict[str, Any]]:
    """Services in this calculation: the constant ones and those that the client asked for."""
    lines = []
    for row in pc.services():
        meta = row.get("metadata") or {}
        count = (asked or {}).get(row["id"]) or (1 if meta.get("mode") == "always" else 0)
        if count:
            times = area if meta.get("unit") == "sqm" else count if meta.get("unit") == "piece" else 1
            lines.append({"id": row["id"], "name": row["name"], "amount": round(float(row["amount"]) * times, 2),
                          **({"count": count} if meta.get("unit") == "piece" else {})})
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
    kind: str | None = None,
    on_bath: bool = False,
    corner_entry: bool = False,
    slide_on_wall: bool = False,
) -> dict[str, Any]:
    pc = cache or pricing_cache
    params = {"place": place, "system": system, "shape": shape, "partition_type": partition_type,
              "glass_type": glass_type, "shape_side": shape_side, "door_width": door_width,
              "height": height, "width_a": width_a, "width_b": width_b, "width_c": width_c, "door_leaves": door_leaves, "add_handle": add_handle,
              "kind": kind, "on_bath": on_bath, "corner_entry": corner_entry, "slide_on_wall": slide_on_wall}
    area = steps.area_of(params) or 0.0
    row, step = pc.price_step(params)
    product = {"id": row["id"], "name": row["name"]} if row else None
    # The volume discount is for the partition itself, not for delivery and other services.
    extra = service_lines(pc, area, services)
    if pc.is_on_request(params):
        return {"total_price": None, "currency": "USD", "on_request": True,
                "details": {"area_sq_m": area, "partition_type": partition_type, "matting": matting, "product": product,
                            "services": extra}}

    # Every part is rounded by itself, so that the lines that the client sees add up to the total.
    base_price = steps.base_price(step, area)
    type_id = row["id"]
    glass_price = round(area * pc.glass_surcharge(glass_type, pc.framed(params), type_id), 2)

    matting_price = 0.0
    if matting != "none":
        matting_price = round(area * pc.get_addon_price(matting_addon(matting, matting_style), type_id), 2)

    pattern_price = 0.0
    if complex_pattern:
        pattern_price = round(area * pc.get_addon_price("complex_pattern", type_id), 2)

    handle_price = pc.get_addon_price("handle") if pc.pays_handle(params) else 0.0

    subtotal = base_price + glass_price + matting_price + pattern_price

    frame_surcharge = round(subtotal * (pc.frame_percent(frame_color, type_id) or 0.0) / 100, 2)

    subtotal_with_frame = subtotal + frame_surcharge
    discount_rate, discount_threshold = pc.get_volume_discount()
    discount = round(subtotal_with_frame * discount_rate, 2) if area > discount_threshold else 0.0
    total = subtotal_with_frame - discount + handle_price + sum(line["amount"] for line in extra)

    return {
        "total_price": round(total, 2),
        "currency": "USD",
        "details": {
            "area_sq_m": area,
            "partition_type": partition_type,
            "product": product,
            # A sum per item and per square metre are two lines for the client.
            **({"base_rate_per_sqm": step["per_sqm"]} if step["per_sqm"] else {}),
            **({"item_price": step["per_item"], "extra_sqm": steps.extra_sqm(step, area)} if step["per_item"] and step["per_sqm"] else {}),
            "base_price": base_price,
            "glass_price": glass_price,
            "matting": matting,
            "matting_price": matting_price,
            "complex_pattern_price": pattern_price,
            "frame_surcharge": frame_surcharge,
            "volume_discount": discount,
            "handle_price": handle_price,
            "services": extra,
            "rows": rows,
            "cols": cols,
        },
    }
