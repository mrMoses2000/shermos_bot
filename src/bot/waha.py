"""Single-number WAHA adapter. Only trust authenticated, direct inbound events."""
import hashlib
import hmac
import re
from urllib.parse import urlsplit

import aiohttp

from src.config import settings
from src.utils.logger import setup_logger

logger = setup_logger(__name__)

UNREADABLE = "[Вложение недоступно. Попроси клиента описать его текстом.]"
_FILE = re.compile(r"/api/files/[A-Za-z0-9._/@=-]{1,300}")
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


async def picture(media: dict) -> str | None:
    """Take a client's picture from WAHA. The address in the event only gives the file name."""
    from src.engine import example

    path = urlsplit(str(media.get("url") or "")).path
    if not _FILE.fullmatch(path) or ".." in path:
        return None
    headers = {"X-Api-Key": settings.waha_api_key}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.get(settings.waha_url + path, headers=headers, allow_redirects=False) as resp:
                resp.raise_for_status()
                return await example.store(await example.read_limited(resp))
    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
        logger.warning("client_picture_not_loaded", extra={"error_type": type(exc).__name__})
        return None


def _quote(msg: dict) -> str:
    """What the client answers with «Ответить». A picture is known by its caption."""
    quote = msg.get("replyTo")
    if not isinstance(quote, dict):
        return ""
    return str(quote.get("body") or ("картинка" if quote.get("hasMedia") else "")).strip()[:1000]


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
    role = "manager" if phone in settings.manager_whatsapp_numbers_list else "client"
    body = (msg.get("body") or "").strip()
    media = msg.get("media") or {}
    name = None
    if msg.get("hasMedia"):
        kind = str(media.get("mimetype") or "")
        if role == "client" and kind.startswith("image/"):
            name = await picture(media)
        if name is None:
            body = f"{body}\n{UNREADABLE}".strip()
    if not body and not name:
        return None
    return {
        "external_id": str(msg["id"]), "text": body[:6000], "phone_e164": phone,
        "jid": jid, "bridge_role": role,
        **({"reply_to": quote} if (quote := _quote(msg)) else {}),
        **({"msg_type": "image", "media_path": name, "media_mime": "image/jpeg"} if name else {}),
    }
