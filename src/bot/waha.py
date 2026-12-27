"""Single-number WAHA adapter. Only trust authenticated, direct inbound events."""
import hashlib
import hmac
import re
from urllib.parse import urlsplit

import aiohttp

from src.config import settings
from src.projects.inbox import document_of
from src.utils.logger import setup_logger

logger = setup_logger(__name__)

UNREADABLE = ("[Вложение открыть не удалось: такие файлы здесь не открываются. Если это чертёж или фото, попроси прислать его картинкой "
              "или снимком экрана, остальное описать словами.]")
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


async def attachment(media: dict) -> tuple[str, str] | None:
    """Take a picture or a voice message from WAHA. The address in the event only gives the file name.

    Return the message type and the name of the stored file.
    """
    from src.engine import example, voice

    mimetype = str(media.get("mimetype") or "")
    sound = voice.kind_of(mimetype)
    path = urlsplit(str(media.get("url") or "")).path
    if not (sound or mimetype.startswith("image/")) or not _FILE.fullmatch(path) or ".." in path:
        return None
    headers = {"X-Api-Key": settings.waha_api_key}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.get(settings.waha_url + path, headers=headers, allow_redirects=False) as resp:
                resp.raise_for_status()
                if sound:
                    return "voice", await voice.store(await example.read_limited(resp, voice.MAX_BYTES), sound)
                return "image", await example.store(await example.read_limited(resp))
    except (aiohttp.ClientError, TimeoutError, ValueError, OSError) as exc:
        logger.warning("attachment_not_loaded", extra={"mimetype": mimetype[:40], "error_type": type(exc).__name__})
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
        if phone and phone != me:
            # Without this line nobody can tell a silent bot from a closed one.
            logger.warning("waha_sender_not_in_audience", extra={"phone_end": phone[-4:]})
        return None
    role = "manager" if phone in settings.manager_whatsapp_numbers_list else "client"
    body = (msg.get("body") or "").strip()
    media = msg.get("media") or {}
    file, document = await attachment(media) if msg.get("hasMedia") else None, None
    if role == "manager" and settings.project_inference_url and not file:
        document = document_of((msg.get("_data") or {}).get("message") or {})
    if msg.get("hasMedia") and not file and not document:
        if role == "manager":  # Names only, the values hold keys.
            logger.info("staff_file_not_understood", extra={"mimetype": str(media.get("mimetype") or "")[:60], "fields": sorted(
                (msg.get("_data") or {}).get("message") or {})[:10]})
        body = f"{body}\n{UNREADABLE}".strip()
    if document:
        body = body if body != document["title"] else ""
    if not body and not file and not document:
        return None
    return {
        "external_id": str(msg["id"]), "text": body[:6000], "phone_e164": phone,
        "jid": jid, "bridge_role": role,
        **({"reply_to": quote} if (quote := _quote(msg)) else {}),
        **({"msg_type": "document", "document": document} if document else {}),
        **({"msg_type": file[0], "media_path": file[1],
            "media_mime": "image/jpeg" if file[0] == "image" else str(media["mimetype"])[:80]} if file else {}),
    }
