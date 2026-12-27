"""Questions that are not about a partition, its price or a measurement go to the master."""
from __future__ import annotations

import re

from src.config import settings
from src.db import postgres


def phone_label(phone: str) -> str:
    """+996 700 000 004, +7 701 020 30 40"""
    if phone.startswith("996") and len(phone) == 12:
        return f"+996 {phone[3:6]} {phone[6:9]} {phone[9:]}"
    if phone.startswith("7") and len(phone) == 11:
        return f"+7 {phone[1:4]} {phone[4:7]} {phone[7:9]} {phone[9:]}"
    return "+" + phone


def contacts() -> str:
    """Phones of the masters, the Kyrgyz ones first: a call to them costs the client less."""
    phones = sorted(settings.manager_whatsapp_numbers_list, key=lambda phone: not phone.startswith("996"))
    return " или ".join(phone_label(phone) for phone in phones)


async def ask_master(pool, chat_id: int, question, update_id: int, urgent: bool = False) -> str:
    """Pass the question on. Return a line with the phones, but do not repeat them all day long."""
    text = " ".join(re.sub(r"</?\w+>|[<>]", " ", question if isinstance(question, str) else "").split())[:500]
    phones = settings.manager_whatsapp_numbers_list
    if not text or not phones:
        return ""
    line = f"Можно написать или позвонить и напрямую: {contacts()}."
    known = await pool.fetchval("""
        SELECT true FROM outbound_events WHERE chat_id=$1 AND bot_type='client' AND strpos(reply_text, $2) > 0
          AND created_at > now() - interval '1 day' LIMIT 1
    """, chat_id, line)
    name = await pool.fetchval("SELECT coalesce(nullif(name, ''), first_name) FROM clients WHERE chat_id=$1", chat_id)
    for phone in phones:
        await postgres.insert_outbound_event(
            pool, int(phone), f"Вопрос клиента{', срочно' if urgent else ''}: «{text}»\nКлиент: {name + ', ' if name else ''}+{chat_id}\n"
            + ("Он недоволен и ждёт вас. " if urgent else "")
            + f"Я сказал, что ответите вы. Напишите ему сами: https://wa.me/{chat_id}",
            channel="whatsapp", bot_type="manager", external_chat_id=str(phone),
            idempotency_key=f"ask_master:{update_id}:{phone}",
        )
    return "" if known else line
