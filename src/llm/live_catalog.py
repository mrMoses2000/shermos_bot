"""Use current CMS data for new offers without editing previously issued quotes."""

from __future__ import annotations

from src.db import postgres
from src.engine.business import price_label
from src.engine.pricing_cache import pricing_cache
from src.engine.pricing_engine import calculate_price
from src.engine.steps import sum_words
from src.render.photo.layout import door_leaves
from src.utils.json_tools import ensure_json_object
from src.utils.query_parser import normalize_render_params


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
        "kind": details.get("kind"),
        "on_bath": bool(details.get("on_bath")),
        "corner_entry": bool(details.get("corner_entry")),
        "slide_on_wall": details.get("slide_on_wall") is True,
    }


def same_materials(before: dict, now: dict) -> bool:
    """Whether a picture still shows the materials of the price list. A new name or the rounding of a colour code changes nothing."""
    def close(a, b):
        return len(a or []) == len(b or []) and all(abs(x - y) < 0.004 for x, y in zip(a or [], b or []))
    return before.keys() == now.keys() and all(
        close(before[key].get("color"), item["color"]) and before[key].get("look", item["look"]) == item["look"]
        for key, item in now.items())


def current_quote(order: dict) -> bool:
    """Whether the sum and the materials still hold. A price that the master has agreed on stays as it is."""
    if order.get("status") == "confirmed":
        return True
    details = ensure_json_object(order.get("details_json"))
    old = ensure_json_object(order.get("price"))
    sold = pricing_cache.sold_row(details, old)
    if sold and sold not in pricing_cache.types:
        return True  # It was counted by a row that has not been moved into the types. Nothing says that its price is another one now.
    details = {**details, "kind": sold}
    try:
        pricing_cache.require_quotable(details)
        if "materials" in old and not same_materials(old["materials"], pricing_cache.material_snapshot(details)):
            return False
        updated = calculate_price(**price_args(details))
        if old.get("on_request") or updated["total_price"] is None:
            return bool(old.get("on_request")) and updated["total_price"] is None
        return old["currency"] == "USD" and abs(float(old["total_price"]) - updated["total_price"]) < 0.05  # Cents of rounding.
    except (KeyError, TypeError, ValueError):
        return False


def _price_for_sizes(params: dict) -> str:
    """The price of the type for the sizes that the client has already named, so that the model does not look for the step itself."""
    if any(not params.get(key) for key in ("place", "shape", "partition_type", "height", "width_a")) or (
            params["shape"] != "Прямая" and not params.get("width_b")) or (
            params["shape"] == "П-образная" and not params.get("width_c")):
        return ""
    if (pricing_cache.kind_look(params.get("kind")) or {}).get("opening") == "other":
        return ""  # Its own line says that the master counts it. A type that fits the old sizes would be another product.
    try:
        params = normalize_render_params(params)
        row, step = pricing_cache.price_step(params)
        known = 0 < float(params["height"]) <= 10 and 0 < float(params["width_a"]) <= 20  # Metres. The model may have kept «2700».
        missing = pricing_cache.missing_price(params)
    except (TypeError, ValueError):
        return ""
    if not known or not row:
        return ""
    price = sum_words(step, "USD") if step else "цену мастер называет после замера"
    return f"По уже названным размерам это «{row['name']}»: {price}. " + (
        "Общую сумму назовёт мастер после замера, в расчёте её не будет." if missing else
        "Доплаты за стекло, цвет, матировку и услуги прибавятся в расчёте.")


async def _catalog_text(pool) -> str:
    from src.engine.business import get_policy

    await pricing_cache.reload(pool)
    rate = (await get_policy(pool))["usd_kgs"]
    catalog = pricing_cache.catalog_text()
    currency = f"1 USD = {rate} KGS" if rate else "Курс не задан. Используй только USD."
    return f"Город Бишкек. Время местное. {currency}\n{catalog}"


async def is_current(pool, context: str) -> bool:
    """Whether the price list is still the one that the model has read. Its answer may name old prices otherwise."""
    # The first paragraph is the public catalogue. A second paragraph, if any,
    # describes the customer's existing selection and is not part of the comparison.
    return context.partition("\n\n")[0] == await _catalog_text(pool)


async def prepare_catalog(pool, chat_id: int, state: dict | None) -> tuple[dict | None, str]:
    context = await _catalog_text(pool)
    params = ensure_json_object((state or {}).get("collected_params"))
    unavailable = pricing_cache.unavailable_fields(params)
    gone_kind = "" if "kind" not in unavailable else (
        f"Изделие {pricing_cache.price_name(params['kind'])} снято с продажи. Заказанное остаётся в силе. Если клиент хочет другое, "
        "предложи вид из списка и передай его kind или kind=null.")
    # An accepted visit must stay editable even if the original product is discontinued.
    if params.get("_measurement_id"):
        return state, "\n\n".join(filter(None, (context, gone_kind)))
    rid = params.get("_rendered_order_id")
    order = await postgres.get_order(pool, rid) if rid else None
    agreed = bool(order) and order["chat_id"] == chat_id and order["status"] == "confirmed"
    notes = [gone_kind] if agreed and gone_kind else []
    if not agreed and (lost := pricing_cache.lost_services(params)):
        params["services"] = {key: count for key, count in params["services"].items() if key not in lost}
        state = await postgres.upsert_conversation_state(pool, chat_id, state.get("mode") or "collecting", state.get("step"), params)
        names = [pricing_cache.price_name(key) for key in lost]
        notes.append("Услуги " + ", ".join(names) + " больше нет в прайсе. Скажи клиенту, что в сумму она не входит.")
    if rid:
        if order and order["chat_id"] == chat_id and order["status"] in ("new", "confirmed"):
            if current_quote(order) and (not unavailable or agreed):
                total = price_label(order["price"])
                return state, "\n\n".join((context, "\n".join(
                    (f"Сумма ранее выданного расчёта по курсу на дату выдачи — {total}.", *notes))))
            notes.append("Предыдущий расчёт устарел. Объясни это и попроси согласие на новый расчёт.")
        else:
            return state, "\n\n".join((context, *notes))
    elif not unavailable:
        return state, "\n\n".join(filter(None, (context, *notes, _price_for_sizes(params))))

    if unavailable:
        names = {row["id"]: row["name"] for row in await postgres.get_materials(pool, include_inactive=True)}
        gone = [f"{label} «{names.get(f'{kind}_{params[field]}', params[field])}»" for field, kind, label in (
            ("glass_type", "glass", "стекло"), ("frame_color", "frame", "цвет профиля")) if field in unavailable]
        if "kind" in unavailable:
            gone.append(f"изделие {pricing_cache.price_name(params['kind'])}")
        notes.append("Сняты с продажи: " + ", ".join(gone) + ". Сначала предложи замену из списка. Сохрани выбор за клиентом.")
    for key in (*unavailable, "_rendered_order_id", "_visit_consent"):
        params.pop(key, None)
    if rid:
        params["_last_order_id"] = rid  # The new calculation belongs to the same order.
    step = "materials" if unavailable else "confirm"
    state = await postgres.upsert_conversation_state(pool, chat_id, "collecting", step, params)
    return state, context + "\n\n" + "\n".join(notes)
