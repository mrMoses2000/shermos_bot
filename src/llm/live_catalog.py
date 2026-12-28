"""Use current CMS data for new offers without editing previously issued quotes."""

from __future__ import annotations

from src.db import postgres
from src.engine.business import price_label
from src.engine.pricing_cache import pricing_cache
from src.engine.pricing_engine import calculate_price
from src.render.photo.layout import door_leaves
from src.utils.json_tools import ensure_json_object


def price_args(details: dict) -> dict:
    return {
        "shape": details["shape"],
        "height": float(details["height"]),
        "width_a": float(details["width_a"]),
        "width_b": float(details.get("width_b") or 0),
        "width_c": float(details.get("width_c") or 0),
        "glass_type": str(details.get("glass_type") or "1"),
        "frame_color": str(details.get("frame_color") or "1"),
        "rows": int(details.get("rows") or 1),
        "cols": int(details.get("cols") or 2),
        "add_handle": bool(details.get("add_handle")),
        "partition_type": str(details.get("partition_type") or "sliding_2"),
        "matting": str(details.get("matting") or "none"),
        "complex_pattern": bool(details.get("complex_pattern")),
        "cache": pricing_cache,
        "place": str(details.get("place") or "room"),
        "system": details.get("system"),
        "shape_side": details.get("shape_side"),
        "door_width": details.get("door_width"),
        "door_leaves": door_leaves(details),
        "matting_style": details.get("matting_style"),
        "services": details.get("services"),
    }


def current_quote(order: dict) -> bool:
    details = ensure_json_object(order.get("details_json"))
    old = ensure_json_object(order.get("price"))
    try:
        pricing_cache.require_quotable(details)
        if "materials" in old and old["materials"] != pricing_cache.material_snapshot(details):
            return False
        updated = calculate_price(**price_args(details))
        if old.get("on_request") or updated["total_price"] is None:
            return bool(old.get("on_request")) and updated["total_price"] is None
        return old["currency"] == "USD" and float(old["total_price"]) == updated["total_price"]
    except (KeyError, TypeError, ValueError):
        return False


async def _catalog_text(pool) -> str:
    from src.engine.business import get_policy

    await pricing_cache.reload(pool)
    rate = (await get_policy(pool))["usd_kgs"]
    catalog = pricing_cache.catalog_text()
    currency = f"1 USD = {rate} KGS" if rate else "Курс не задан. Используй только USD."
    return f"Город Бишкек. Время местное. {currency}\n{catalog}"


async def check_catalog_reply(pool, context: str, actions: dict | None) -> None:
    """Avoid giving price advice based on a catalogue changed during a long model call."""
    actions = actions or {}
    if actions.get("update_measurement") or actions.get("cancel_order"):
        return
    # The first paragraph is the public catalogue. A second paragraph, if any,
    # describes the customer's existing selection and is not part of the comparison.
    original = context.partition("\n\n")[0]
    if original != await _catalog_text(pool):
        raise ValueError("Пока мы переписывались, у нас обновились цены. Продолжим по новым?")


async def prepare_catalog(pool, chat_id: int, state: dict | None) -> tuple[dict | None, str]:
    context = await _catalog_text(pool)
    params = ensure_json_object((state or {}).get("collected_params"))
    # An accepted visit must stay editable even if the original product is discontinued.
    if params.get("_measurement_id"):
        return state, context
    unavailable = pricing_cache.unavailable_fields(params)
    rid = params.get("_rendered_order_id")
    notes = []
    if rid:
        order = await postgres.get_order(pool, rid)
        if order and order["chat_id"] == chat_id and order["status"] in ("new", "confirmed"):
            if not unavailable and current_quote(order):
                total = price_label(order["price"])
                return state, context + f"\n\nСумма ранее выданного расчёта по курсу на дату выдачи — {total}."
            notes.append("Предыдущий расчёт устарел. Объясни это и попроси согласие на новый расчёт.")
        else:
            return state, context
    elif not unavailable:
        return state, context

    if unavailable:
        notes.append("Сняты с продажи выбранные варианты " + ", ".join(unavailable)
                     + ". Сначала предложи замену из списка. Сохрани выбор за клиентом.")
    for key in (*unavailable, "_rendered_order_id", "_visit_consent"):
        params.pop(key, None)
    if rid:
        params["_outdated_order_id"] = rid  # The new calculation belongs to the same order.
    step = "materials" if unavailable else "confirm"
    state = await postgres.upsert_conversation_state(pool, chat_id, "collecting", step, params)
    return state, context + "\n\n" + "\n".join(notes)
