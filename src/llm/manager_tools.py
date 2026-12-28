"""Tool implementations for the manager NL flow.

Each tool takes a pg_pool + args dict and returns a Russian text response
ready to send via outbox to the manager.
"""
from __future__ import annotations

from functools import partial
from typing import Any
from src.db import postgres
from src.config import settings
from src.engine import order_stages
from src.engine.business import describe, price_label, product_name
from src.engine.visit_decisions import Settled, decide
from src.utils.datetime_format import fmt_local


_STATUS_ICON = {
    "new": "🆕", "scheduled": "📅", "confirmed": "✅",
    "completed": "🎉", "cancelled": "❌",
}


async def list_recent_orders(pg_pool, args: dict[str, Any]) -> str:
    limit = max(1, min(50, int(args.get("limit", 10))))
    status_filter = args.get("status")
    orders = await postgres.list_orders(pg_pool, status=status_filter, limit=limit)
    if not orders:
        return "Заказов пока нет." if not status_filter else f"Заказов со статусом {status_filter} нет."
    lines = ["<b>Последние заказы:</b>", ""]
    for order in orders:
        created = fmt_local(order["created_at"])
        price_obj = order.get("price") or {}
        price = (
            price_label(price_obj)
            if isinstance(price_obj, dict) and price_obj
            else "—"
        )
        short = str(order["request_id"]).split("-")[0]
        icon = _STATUS_ICON.get(order["status"], "•")
        lines.append(f"{icon} <b>{created}</b> · {order['chat_id']}")
        lines.append(f"   {product_name(order.get('details_json') or {})}")
        lines.append(f"   Сумма: {price} · <code>{short}</code>")
        lines.append("")
    return "\n".join(lines).rstrip()


async def list_upcoming_measurements(pg_pool, args: dict[str, Any]) -> str:
    limit = max(1, min(20, int(args.get("limit", 10))))
    rows = await postgres.list_measurements(pg_pool, upcoming_only=True, limit=limit)
    if not rows:
        return "Ближайших замеров нет."
    lines = ["<b>Ближайшие замеры:</b>", ""]
    for m in rows:
        when = fmt_local(m["scheduled_time"])
        name = m.get("client_name") or "—"
        phone = m.get("client_phone") or "—"
        lines.append(f"📅 <b>{when}</b> · #{m['id']}")
        lines.append(f"   {name} · {phone} · {m.get('status','')}")
        lines.append("")
    return "\n".join(lines).rstrip()


async def get_order_details(pg_pool, args: dict[str, Any]) -> str:
    rid_input = str(args.get("request_id") or "").strip()
    if not rid_input:
        return "Какой заказ показать? Напишите его номер."
    # Allow both full UUID and first-8-char prefix; resolve via list_orders search.
    matched = await postgres.list_orders(pg_pool, search=rid_input, limit=2)
    if not matched:
        return f"Заказ <code>{rid_input}</code> не найден."
    if len(matched) > 1:
        listing = "\n".join(f"• <code>{o['request_id'].split('-')[0]}</code>" for o in matched)
        return f"Нашёл несколько заказов. Какой показать?\n{listing}"
    order = matched[0]
    price = order.get("price") if isinstance(order.get("price"), dict) else {}
    price_str = (
        price_label(price)
        if isinstance(price, dict) and price
        else "—"
    )
    what = describe({"details_json": order.get("details_json") or {}, "price": price})
    return (
        f"<b>Заказ <code>{str(order['request_id']).split('-')[0]}</code></b>\n\n"
        f"Этап: {order_stages.label(order['status'], order.get('visit_status'))}\n"
        f"Создан: {fmt_local(order['created_at'], '%d.%m.%Y %H:%M')}\n"
        f"Клиент: <code>{order['chat_id']}</code>\n"
        f"Что: {what}\n"
        f"Сумма: <b>{price_str}</b>"
    )


async def confirm_measurement(pg_pool, args: dict[str, Any]) -> str:
    """Confirm a measurement on the master's behalf (sets status='confirmed').

    Pairs with the auto-confirm fallback: if the master doesn't react within
    15 min the measurement auto-confirms anyway, but a manual confirmation
    short-circuits that and gives the client a definitive answer faster.
    """
    raw_id = args.get("measurement_id")
    if raw_id in (None, ""):
        # Fall back to the single active measurement if there is exactly one.
        upcoming = await postgres.list_measurements(pg_pool, upcoming_only=True, limit=2)
        if len(upcoming) == 1:
            mid = int(upcoming[0]["id"])
        elif not upcoming:
            return "Сейчас нет замеров, которые ждут подтверждения."
        else:
            return (
                "Замеров несколько. Какой подтвердить? Напишите номер, например: «подтверди замер 5»."
            )
    else:
        try:
            mid = int(raw_id)
        except (TypeError, ValueError):
            return "Не понял номер замера."

    from src.engine.measurement_service import update_measurement_status
    if settings.waha_url:
        update_measurement_status = partial(decide, by=args.get("_by", ""))
    try:
        m = await update_measurement_status(
            pg_pool, mid, "confirmed", reason="" if settings.waha_url else "Подтверждён мастером",
        )
    except Settled as exc:
        return str(exc)
    except ValueError as exc:
        return f"Не удалось подтвердить замер #{mid}: {exc}"
    when = fmt_local(m["scheduled_time"])
    return f"✅ Замер #{mid} ({when}) подтверждён."


async def cancel_measurement(pg_pool, args: dict[str, Any]) -> str:
    try:
        mid = int(args.get("measurement_id"))
    except (TypeError, ValueError):
        return "Не понял номер замера."
    from src.engine.measurement_service import update_measurement_status
    if settings.waha_url:
        update_measurement_status = partial(decide, by=args.get("_by", ""))
    try:
        m = await update_measurement_status(
            pg_pool, mid, "cancelled", reason="" if settings.waha_url else "Отменён мастером")
    except Settled as exc:
        return str(exc)
    except ValueError as exc:
        return f"Не удалось отменить замер #{mid}: {exc}"
    when = fmt_local(m["scheduled_time"])
    return f"❌ Замер #{mid} ({when}) отменён."


async def propose_reschedule(pg_pool, args: dict[str, Any]) -> str:
    from src.engine.measurement_service import propose_reschedule as _propose
    from src.config import settings

    raw_id = args.get("measurement_id")
    mid: int
    if raw_id in (None, ""):
        # Fallback — if exactly one upcoming measurement exists, use it.
        upcoming = await postgres.list_measurements(pg_pool, upcoming_only=True, limit=2)
        if len(upcoming) == 1:
            mid = int(upcoming[0]["id"])
        elif not upcoming:
            return "Сейчас нет записей на замер, переносить нечего."
        else:
            return (
                "Замеров несколько. Какой перенести? Напишите номер, например: «перенеси замер 5 на 14:00»."
            )
    else:
        try:
            mid = int(raw_id)
        except (TypeError, ValueError):
            return "Не понял номер замера."
    new_time = str(args.get("new_time") or "").strip()
    if not new_time:
        return "На какое время перенести? Напишите, например: 14:00."
    new_date = args.get("new_date")
    new_date = str(new_date).strip() if new_date else None
    reason = str(args.get("reason") or "").strip()

    try:
        if settings.waha_url:
            await decide(pg_pool, mid, "proposal", date=new_date, time=new_time, reason=reason, by=args.get("_by", ""))
            return f"Предложил клиенту это время, замер №{mid}. Как только он ответит, напишу."
        m = await _propose(
            pg_pool,
            mid,
            new_date=new_date,
            new_time=new_time,
            timezone=settings.timezone,
            reason=reason,
        )
    except Settled as exc:
        return str(exc)
    except ValueError as exc:
        return f"Не получилось: {exc}"

    # Notify the client via outbox
    proposed = m["pending_reschedule_at"]
    # asyncpg returns TIMESTAMPTZ in UTC; format in the local zone for users.
    proposed_str = fmt_local(proposed)
    old_str = fmt_local(m["scheduled_time"])
    client_chat_id = int(m["client_chat_id"])

    from src.engine.visit_decisions import move_question
    from src.utils.datetime_format import fmt_day

    why = f" {reason.strip().rstrip('.')}." if reason and reason.strip() else ""
    client_text = (f"Здравствуйте! Мастер не сможет приехать {fmt_day(m['scheduled_time'])}.{why} "
                   f"Если предложенное время неудобно, напишите своё. {move_question(m)}")

    await postgres.insert_outbound_event(
        pg_pool,
        chat_id=client_chat_id,
        channel="whatsapp",
        external_chat_id=f"{client_chat_id}@s.whatsapp.net",
        reply_text=client_text,
        bot_type="client",
        idempotency_key=f"reschedule_proposal:{mid}:{int(proposed.timestamp())}",
    )

    return (
        f"✅ Клиенту отправлено предложение перенести замер #{mid}\n"
        f"с <b>{old_str}</b> на <b>{proposed_str}</b>.\n"
        "Жду подтверждения от клиента."
    )


TOOLS = {
    "list_recent_orders": list_recent_orders,
    "list_upcoming_measurements": list_upcoming_measurements,
    "get_order_details": get_order_details,
    "confirm_measurement": confirm_measurement,
    "cancel_measurement": cancel_measurement,
    "propose_reschedule": propose_reschedule,
}


async def dispatch(pg_pool, tool: str, args: dict[str, Any], by: str = "") -> str | None:
    """Returns the response text, or None if the tool is unknown. ``by`` is the phone of the master who writes."""
    fn = TOOLS.get(tool)
    if not fn:
        return None
    return await fn(pg_pool, {**args, "_by": by})
