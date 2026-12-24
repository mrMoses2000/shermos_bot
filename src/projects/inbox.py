"""A document that a colleague sends in WhatsApp.

The gateway has little memory and every client depends on it, so it never loads documents. The event carries the address
and the key of the encrypted file. We fetch it ourselves, piece by piece, straight to the disk.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAX_BYTES = 150 * 1024 * 1024
SECONDS = 600
_HOST = "mmg.whatsapp.net"
_BLOCK = 1 << 20


def _bytes(value) -> bytes:
    """A key arrives as base64, as a Buffer or as an object with numbered bytes."""
    if isinstance(value, dict):
        value = value["data"] if isinstance(value.get("data"), list) else [value[key] for key in sorted(value, key=int)]
    if isinstance(value, list):
        return bytes(value)
    return base64.b64decode(value, validate=True)


def _size(value) -> int:
    """A long number may come as {"low": …, "high": …}."""
    return int(value["low"]) % 2**32 + (int(value.get("high") or 0) << 32) if isinstance(value, dict) else int(value or 0)


def document_of(message: dict) -> dict | None:
    """What is needed to fetch the PDF of an event, or None. ``message`` is `_data.message`."""
    for wrapper in ("ephemeralMessage", "documentWithCaptionMessage", "viewOnceMessage"):
        if isinstance(message.get(wrapper), dict):
            message = message[wrapper].get("message") or {}
    sent = message.get("documentMessage")
    if not isinstance(sent, dict) or "pdf" not in str(sent.get("mimetype") or ""):
        return None
    try:
        path = str(sent.get("directPath") or "")
        if not path:
            parts = urlsplit(str(sent.get("url") or ""))
            path = f"{parts.path}?{parts.query}" if parts.hostname == _HOST else ""
        key = _bytes(sent["mediaKey"])
        if len(key) != 32 or not path.startswith("/"):
            return None
        return {"path": path[:2000], "key": base64.b64encode(key).decode(), "size": _size(sent.get("fileLength")),
                "sha256": base64.b64encode(_bytes(sent["fileSha256"])).decode() if sent.get("fileSha256") else "",
                "title": str(sent.get("fileName") or sent.get("title") or "Проект.pdf")[:200],
                "caption": str(sent.get("caption") or "")[:2000]}
    except (KeyError, TypeError, ValueError, binascii.Error):
        return None


def _keys(media_key: bytes) -> tuple[bytes, bytes, bytes]:
    """HKDF-SHA256: initial vector, cipher key and the key of the signature."""
    secret, out, block = hmac.digest(b"\0" * 32, media_key, "sha256"), b"", b""
    for number in range(1, 5):
        block = hmac.digest(secret, block + b"WhatsApp Document Keys" + bytes([number]), "sha256")
        out += block
    return out[:16], out[16:48], out[48:80]


def decrypt(source: Path, target: Path, key: str, sha256: str = "") -> int:
    """Check the signature first, then write the plain file. Return its size."""
    iv, cipher_key, mac_key = _keys(base64.b64decode(key))
    length = source.stat().st_size - 10
    if length <= 0 or length % 16:
        raise ValueError("The file did not arrive whole")
    signature = hmac.new(mac_key, iv, hashlib.sha256)
    with source.open("rb") as encrypted:
        left = length
        while left:
            block = encrypted.read(min(_BLOCK, left))
            left -= len(block)
            signature.update(block)
        if not hmac.compare_digest(signature.digest()[:10], encrypted.read(10)):
            raise ValueError("The file is damaged")
        encrypted.seek(0)
        opened, plain, size, held, left = Cipher(algorithms.AES(cipher_key), modes.CBC(iv)).decryptor(), hashlib.sha256(), 0, b"", length
        with target.open("wb") as out:
            while left:
                block = encrypted.read(min(_BLOCK, left))
                left -= len(block)
                ready, held = held, opened.update(block)
                out.write(ready)
                plain.update(ready)
                size += len(ready)
            held = held[:-held[-1]]
            out.write(held)
            plain.update(held)
            size += len(held)
    if sha256 and not hmac.compare_digest(plain.digest(), base64.b64decode(sha256)):
        target.unlink()
        raise ValueError("The file is damaged")
    return size


async def fetch(document: dict, target: Path) -> int:
    """Download and open the document. Raises ValueError with words for the log, never with the address."""
    encrypted = target.with_suffix(".enc")
    try:
        timeout = aiohttp.ClientTimeout(total=SECONDS, sock_read=60)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"https://{_HOST}{document['path']}", allow_redirects=False,
                                   headers={"Origin": "https://web.whatsapp.com"}) as response:
                if response.status != 200:
                    raise ValueError(f"WhatsApp answered {response.status}")
                got = 0
                with encrypted.open("wb") as out:
                    async for block in response.content.iter_chunked(_BLOCK):
                        got += len(block)
                        if got > MAX_BYTES:
                            raise ValueError("too big")
                        out.write(block)
        return await asyncio.to_thread(decrypt, encrypted, target, document["key"], document["sha256"])
    finally:
        encrypted.unlink(missing_ok=True)
