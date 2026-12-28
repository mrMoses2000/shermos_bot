"""The whole conversation with one client, written out for the model."""
from __future__ import annotations

import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from src.config import settings
from src.db import postgres
from src.engine.business import describe, price_label
from src.models import RenderPartitionAction
from src.render.photo.layout import product
from src.utils.datetime_format import fmt_date

# The end of the conversation goes to the model as a separate part, next to the new message.
RECENT_MESSAGES = 12
MESSAGE_CHARS = {"user": 1500, "assistant": 700}
WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
_STATUS = {"new": "ждёт решения клиента", "scheduled": "записан на замер", "confirmed": "принят в работу",
           "in_progress": "в работе", "completed": "готов", "cancelled": "отменён"}
_VISIT = {"scheduled": "ждёт подтверждения мастера", "confirmed": "подтверждён", "completed": "состоялся",
          "cancelled": "отменён", "rejected": "мастер не смог"}


def clean(text: str, limit: int = 1500) -> str:
    """No tags and no order links: a link opens the order without a login."""
    text = re.sub(r"https?://\S+/o/\S+", "(ссылка на страницу заказа)", str(text or ""))
    text = re.sub(r"</?(?:b|i|u|s|code|pre)>", "", text).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def quoted(raw_update: dict | None) -> str:
    """The message that the client answers with WhatsApp's «Ответить»."""
    return str((raw_update or {}).get("reply_to") or "").strip()


def with_quote(text: str, quote: str) -> str:
    return f"[Клиент отвечает на сообщение «{' '.join(clean(quote, 300).split())}»]\n{text}" if quote else text


def without_quote(text: str) -> str:
    """Only the client's own words."""
    return re.sub(r"^\[(?:Клиент отвечает на сообщение «.*»|Голосовое сообщение, записано словами)\]\n", "", text, flags=re.M)


def transcript(messages: list[dict]) -> tuple[str, str]:
    """The earlier part and the latest messages, with days and times when they are known."""
    zone, day, parts = ZoneInfo(settings.timezone), None, ([], [])
    for number, message in enumerate(messages):
        lines = parts[number >= len(messages) - RECENT_MESSAGES]
        role = "user" if message.get("role") == "user" else "assistant"
        at = message.get("created_at")
        stamp = ""
        if isinstance(at, datetime):
            at = at.astimezone(zone)
            if at.date() != day or not lines:
                day = at.date()
                lines.append(f"— {fmt_date(at)}, {WEEKDAYS[at.weekday()]} —")
            stamp = f"{at:%H:%M} "
        lines.append(f"{stamp}{'Клиент' if role == 'user' else 'Ты'}: {clean(message.get('text'), MESSAGE_CHARS[role])}")
    return "\n".join(parts[0]), "\n".join(parts[1])


def pause_note(messages: list[dict], now: datetime) -> str:
    """People pick up an old talk differently from one that never stopped."""
    last = messages[-1].get("created_at") if messages else None
    if not isinstance(last, datetime) or (hours := (now - last).total_seconds() / 3600) < 8:
        return ""
    days = (now.date() - last.astimezone(now.tzinfo).date()).days
    ago = "Вчера" if days == 1 else f"{days} дн. назад" if days else "Несколько часов назад"
    return (f"Прошлое сообщение было {ago.lower()}. Коротко поздоровайся и продолжи с того места, где остановились, "
            "как со знакомым человеком.")


def _order_line(order: dict) -> str:
    return (f"{fmt_date(order['created_at'])}: {describe(order)}. Цена: {price_label(order['price'])}. "
            f"{_STATUS.get(order['status'], order['status'])}")


def _earlier_variants(order: dict) -> list[str]:
    """Variants that this order had before, with the values that bring each of them back."""
    now, lines = order["details_json"], []
    for number, version in enumerate(order.get("versions") or [], 1):
        old = version["details"]
        codes = {key: old.get(key, field.default) for key, field in RenderPartitionAction.model_fields.items()
                 if old.get(key, field.default) != now.get(key, field.default)}
        if old.get("partition_type") == "fixed" and product(old)[0] != "bathroom":
            codes["no_door"] = True  # The client has already chosen it once.
        lines.append(f"   Вариант {number}: {describe({'details_json': old, 'price': version['price']})}. "
                     f"Цена: {price_label(version['price'])}. Потом поменяли: {version.get('change') or '—'}. "
                     f"Чтобы вернуть его, передай {json.dumps(codes, ensure_ascii=False)}")
    if lines:
        lines.append(f"   Сейчас в заказе вариант {len(lines) + 1}.")
    return lines


async def past(pool, chat_id: int) -> str:
    """What this client has already calculated and booked."""
    orders, visits = await postgres.get_client_past(pool, chat_id)
    lines = [line for number, order in enumerate(orders, 1)
             for line in (f"{number}. {_order_line(order)}", *_earlier_variants(order))]
    lines += [f"Замер {fmt_date(visit['scheduled_time'], time=True)}: {_VISIT.get(visit['status'], visit['status'])}"
              for visit in visits]
    return "\n".join(lines)
