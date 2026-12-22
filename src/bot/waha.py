"""Single-number WAHA adapter. Only trust authenticated, direct inbound events."""
import hashlib
import hmac
import re

import aiohttp

from src.config import settings

_PHONE = re.compile(r"([1-9][0-9]{6,14})(?::[0-9]{1,5})?@(c\.us|s\.whatsapp\.net)")


def valid_signature(body: bytes, signature: str) -> bool:
    key = settings.bridge_shared_secret
    return bool(key and settings.waha_url) and hmac.compare_digest(
        hmac.new(key.encode(), body, hashlib.sha512).hexdigest(), signature
    )


def phone_of(jid: str) -> str:
    match = _PHONE.fullmatch(jid)
    return match[1] if match else ""


def audience_includes(phone: str) -> bool:
    return bool(phone) and (
        settings.waha_audience == "*"
        or phone in settings.manager_whatsapp_numbers_list
        or phone in settings.waha_audience.replace(" ", "").split(",")
    )


async def get(path: str) -> dict:
    headers = {"X-Api-Key": settings.waha_api_key}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
        async with session.get(f"{settings.waha_url}/api/{path}", headers=headers) as resp:
            resp.raise_for_status()
            return await resp.json()


async def normalize(event: dict) -> dict | None:
    if event.get("event") != "message" or event.get("session") != "default":
        return None
    me = phone_of((event.get("me") or {}).get("id", ""))
    if not me or me != settings.waha_phone:
        return None
    msg = event.get("payload") or {}
    jid = msg.get("from") or ""
    if msg.get("fromMe") is not False or not msg.get("id") or msg.get("participant"):
        return None
    if re.fullmatch(r"[0-9]+@lid", jid):
        # WhatsApp sends a hidden id. NOWEB puts the phone next to it. The lookup API needs the NOWEB store.
        key = (msg.get("_data") or {}).get("key") or {}
        jid = str(key.get("remoteJidAlt") or "") if key.get("remoteJid") in (None, jid) else ""
        if not phone_of(jid):
            mapping = await get(f"default/lids/{msg['from']}")
            jid = (mapping.get("pn") or "") if isinstance(mapping, dict) else ""
        if not phone_of(jid):
            raise ValueError("Unresolved WhatsApp LID")
    phone = phone_of(jid)
    if not audience_includes(phone) or phone == me:
        return None
    body = (msg.get("body") or "").strip()
    if not body:
        if not msg.get("hasMedia"):
            return None
        body = "[Вложение недоступно. Попроси клиента описать его текстом.]"
    return {
        "external_id": str(msg["id"]), "text": body[:6000], "phone_e164": phone,
        "jid": jid, "bridge_role": "manager" if phone in settings.manager_whatsapp_numbers_list else "client",
    }
