"""Who wrote to the company, and the whole conversation with one person."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from src.chats.words import line, parts
from src.config import settings
from src.engine import example, order_stages, voice
from src.engine.business import describe
from src.engine.handover import phone_label
from src.llm.dialogue import clean
from src.utils.datetime_format import fmt_day

_PICTURE = re.compile(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})-(\d{1,6})(-open)?")
_DRAWN = re.compile(r"photo_(\d{1,6})(_open)?\.jpg")
_LINK = "(ссылка на страницу заказа)"
_NEAR = timedelta(minutes=15)
_SAME = timedelta(seconds=5)  # A message is noted twice: when it arrives, and with the answer to it.
_WAITS = timedelta(hours=12)  # From a drawn picture to the client: the bot may have been off in between.

_PEOPLE = """
    SELECT c.chat_id, coalesce(nullif(c.name, ''), nullif(c.first_name, ''), '') AS name, coalesce(c.address, '') AS address,
           t.first_at, last.at AS last_at, last.role AS last_role, last.text AS last_text, asked.text AS client_text,
           t.days, o.details_json, o.price, o.status AS order_status, v.id AS visit_id, v.status AS visit_status, v.scheduled_time AS visit_at
    FROM clients c
    CROSS JOIN LATERAL (
        SELECT min(at) AS first_at, coalesce(array_agg(DISTINCT (at AT TIME ZONE $1)::date) FILTER (WHERE role = 'user'), '{}') AS days
        FROM (SELECT created_at AS at, role FROM chat_messages WHERE chat_id = c.chat_id
              UNION ALL
              -- What he wrote stays here also after «/clear». A colleague writes commands from his number, they are no conversation.
              SELECT created_at, 'user' FROM inbound_events WHERE chat_id = c.chat_id AND c.chat_id <> ALL ($2::bigint[])) every
    ) t
    -- A notice about a visit and the answer to it are not in the dialogue, and still they are the last words.
    CROSS JOIN LATERAL (
        SELECT * FROM (
            (SELECT created_at AS at, role, text FROM chat_messages WHERE chat_id = c.chat_id ORDER BY created_at DESC, id DESC LIMIT 1)
            UNION ALL
            (SELECT created_at, 'user', text FROM inbound_events WHERE chat_id = c.chat_id AND c.chat_id <> ALL ($2::bigint[])
             ORDER BY created_at DESC LIMIT 1)
            UNION ALL
            (SELECT created_at, 'assistant', reply_text FROM outbound_events WHERE chat_id = c.chat_id AND bot_type = 'client'
             AND status IN ('pending', 'sent') AND reply_text <> '' ORDER BY created_at DESC LIMIT 1)) newest
        ORDER BY at DESC LIMIT 1
    ) last
    LEFT JOIN LATERAL (SELECT text FROM chat_messages WHERE chat_id = c.chat_id AND role = 'user'
                       ORDER BY created_at DESC, id DESC LIMIT 1) asked ON true
    LEFT JOIN LATERAL (SELECT details_json, price, status FROM orders WHERE chat_id = c.chat_id
                       ORDER BY status = 'cancelled', created_at DESC LIMIT 1) o ON true
    LEFT JOIN LATERAL (SELECT id, status, scheduled_time FROM measurements WHERE client_chat_id = c.chat_id
                       ORDER BY status IN ('scheduled', 'confirmed') DESC, status = 'completed' DESC, id DESC LIMIT 1) v ON true
    WHERE t.first_at IS NOT NULL"""


def _stage(row: dict) -> tuple[str, str]:
    """Where the talk stands: a code for filters and plain words."""
    visit, at, order = row["visit_status"], row["visit_at"], row["order_status"]
    if visit in ("scheduled", "confirmed"):
        past = at <= datetime.now(at.tzinfo)
        return "visit", f"замер был назначен на {fmt_day(at)}" if past else f"замер {fmt_day(at)}"
    if order in ("confirmed", "in_progress", "completed"):
        return "order", f"заказ {order_stages.label(order)}"
    if visit == "completed":
        return "visit", "замер выполнен"
    if visit in ("cancelled", "rejected"):
        return "open", "замер отменён"
    if order and order != "cancelled":
        return "open", "есть расчёт, замера нет"
    return "open", "расчёт отменён" if order else "расчёта ещё нет"


def _person(row) -> dict:
    row = dict(row)
    stage, words = _stage(row)
    order = {"details_json": row["details_json"], "price": row["price"] or {}} if row["details_json"] else None
    phone = str(row["chat_id"])
    return {
        "chat_id": row["chat_id"], "name": row["name"], "phone": phone_label(phone), "address": row["address"],
        "colleague": phone in settings.manager_whatsapp_numbers_list,
        "first_at": row["first_at"], "last_at": row["last_at"], "days": sorted(row["days"]),
        "waits": row["last_role"] == "user",  # Nobody has answered his last message.
        "last_words": line(row["last_role"], row["last_text"] or ""), "client_words": line("user", row["client_text"] or "", 160),
        "stage": stage, "stage_words": words, "visit_id": row["visit_id"],
        "order": f"{describe(order)}. {_money(order['price'])}" if order else "",
    }


def _money(price: dict) -> str:
    total = price.get("total_price")
    if price.get("on_request") or total is None:
        return "Цену мастер назовёт после замера"
    # A sum is never broken between two lines.
    return f"{float(total):,.2f} $".replace(",", " ").replace(".00 ", " ").replace(".", ",").replace(" ", "\u00a0")


async def people(pool, limit: int = 300) -> list[dict]:
    """Everybody who wrote to the bot, the latest conversation first."""
    rows = await pool.fetch(f"{_PEOPLE} ORDER BY last.at DESC LIMIT $3", settings.timezone, _staff(), limit)
    return [_person(row) for row in rows]


async def person(pool, chat_id: int) -> dict | None:
    row = await pool.fetchrow(f"{_PEOPLE} AND c.chat_id = $3", settings.timezone, _staff(), chat_id)
    return _person(row) if row else None


def _staff() -> list[int]:
    return [int(phone) for phone in settings.manager_whatsapp_numbers_list]


def _plain(text: str) -> str:
    return " ".join(clean(text, 1_000_000).casefold().split())


def _covers(kept: str, came: dict) -> bool:
    """Is this message that came from WhatsApp a part of the record that holds the client's turn?"""
    if (came["media_mime"] or "").startswith("audio/"):
        return "[Голосовое сообщение" in kept
    said = _plain(str(came["body"] or ""))
    if said:
        return said[:120] in _plain(kept)
    return "[Картинка клиента" in kept or "WhatsApp изображение" in kept


def _drawn(orders: list[str]) -> list[tuple[datetime, bool, str]]:
    """Every picture that was drawn for these orders: when, is the door open, its name for the address."""
    found = []
    for request_id in orders:
        folder = Path(settings.renders_dir).resolve() / request_id
        for path in folder.glob("photo_*.jpg") if folder.is_dir() else ():
            if name := _DRAWN.fullmatch(path.name):
                at = datetime.fromtimestamp(path.stat().st_mtime, ZoneInfo("UTC"))
                found.append((at, bool(name[2]), f"{request_id}-{name[1]}{'-open' if name[2] else ''}"))
    return sorted(found)


async def timeline(pool, chat_id: int) -> list[dict]:
    """Everything both sides wrote, oldest first.

    The records of the dialogue are the base: voices are written down there. Beside them stand messages that the dialogue does
    not keep: notices about visits, answers to them, and what was said before the client asked to forget the conversation.
    """
    kept = [dict(row) for row in await pool.fetch(
        "SELECT id, role, text, created_at AS at FROM chat_messages WHERE chat_id=$1 ORDER BY created_at, id", chat_id)]
    came = [dict(row) for row in await pool.fetch("""
        SELECT id, text, raw_update->>'text' AS body, media_path, media_mime, created_at AS at FROM inbound_events
        WHERE chat_id=$1 AND channel='whatsapp' ORDER BY created_at, id""", chat_id)]
    sent = [dict(row) for row in await pool.fetch("""
        SELECT id, reply_text AS text, created_at AS at, coalesce(idempotency_key, '') LIKE 'quote:%' AS quote FROM outbound_events
        WHERE chat_id=$1 AND bot_type='client' AND status IN ('pending', 'sent') AND reply_text <> '' ORDER BY created_at, id""", chat_id)]
    orders = [row["request_id"] for row in await pool.fetch("SELECT request_id FROM orders WHERE chat_id=$1", chat_id)]

    media: dict[int, list[dict]] = {}
    turns = [record for record in kept if record["role"] == "user"]
    colleague = chat_id in _staff()
    for one in came:
        # The turn begins with its first message. Those that came while the bot was thinking are joined to it.
        before = [turn for turn in turns if turn["at"] <= one["at"] + _SAME][-1:]
        after = [turn for turn in turns if turn["at"] > one["at"] + _SAME][:1]
        turn = next((turn for turn in before + after if _covers(turn["text"], one)), None)
        if turn is None:
            if colleague:  # A command of a colleague, not a word of a client.
                continue
            turn = {"id": -one["id"], "role": "user", "text": one["text"], "at": one["at"]}
            kept.append(turn)
        if one["media_path"]:
            media.setdefault(turn["id"], []).append(one)

    answers = [(record["at"], _plain(record["text"])) for record in kept if record["role"] != "user"]
    for number, one in enumerate(sent):
        said = _plain(one["text"])
        # The dialogue keeps a quote in its own words and without the link.
        if not any(abs(at - one["at"]) <= _NEAR and (text == said or one["quote"] and _LINK in text) for at, text in answers):
            kept.append({"id": f"n{number}", "role": "assistant", "text": one["text"], "at": one["at"]})

    out, ours = [], []
    for record in sorted(kept, key=lambda record: record["at"]):
        files = media.get(record["id"], [])
        pieces = parts(record["role"], record["text"])
        for number, piece in enumerate(pieces):
            item = {"id": f"{record['id']}.{number}", "at": record["at"], "side": "client" if record["role"] == "user" else "company",
                    "text": piece["text"], "quote": piece["quote"], "note": piece["note"], "voice": piece["voice"],
                    "picture": bool(piece["picture"]), "images": [], "audio": None}
            if piece["voice"] and (sound := next((file for file in files if (file["media_mime"] or "").startswith("audio/")), None)):
                files.remove(sound)
                item["audio"] = sound["media_path"] if voice.path_of(sound["media_path"]) else None
            if record["role"] == "user" and (piece["picture"] or number == len(pieces) - 1):
                images = [file for file in files if not (file["media_mime"] or "").startswith("audio/")]
                item["picture"] = item["picture"] or bool(images)
                item["images"] = [file["media_path"] for file in images if example.path_of(file["media_path"])]
                files = [file for file in files if file not in images]
            elif piece["picture"]:
                ours.append((item, "открыто" in piece["picture"]))
            if item["text"] or item["note"] or item["voice"] or item["picture"]:
                out.append(item)
    _find_drawn(ours, _drawn(orders))
    return out


def _find_drawn(sent: list[tuple[dict, bool]], drawn: list[tuple[datetime, bool, str]]) -> None:
    """Which file did he get? The newest one of that moment. Two orders may be ready together, so a file is given out once."""
    for item, opened in reversed(sent):
        fits = [one for one in drawn if one[1] == opened and item["at"] - _WAITS <= one[0] <= item["at"] + _SAME]
        if fits:
            drawn.remove(fits[-1])
            item["images"] = [fits[-1][2]]


async def media_file(pool, chat_id: int, name: str) -> Path | None:
    """A picture or a voice of this conversation. The name from the address is only looked up, never used as a path."""
    if found := _PICTURE.fullmatch(name):
        if not await pool.fetchval("SELECT true FROM orders WHERE request_id=$1 AND chat_id=$2", found[1], chat_id):
            return None
        path = Path(settings.renders_dir).resolve() / found[1] / f"photo_{int(found[2])}{'_open' if found[3] else ''}.jpg"
        return path if path.is_file() else None
    if not await pool.fetchval("SELECT true FROM inbound_events WHERE chat_id=$1 AND media_path=$2 LIMIT 1", chat_id, name):
        return None
    return example.path_of(name) or voice.path_of(name)
