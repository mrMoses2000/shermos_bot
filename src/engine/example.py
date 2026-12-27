"""A picture that a client sends as "I want one like this": a photo, a screenshot or an Instagram link."""

from __future__ import annotations

import asyncio
import html
import io
import re
import shutil
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp
from PIL import Image, ImageOps

from src.config import settings

MAX_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 50_000_000
MAX_EDGE = 1920  # The numbers on a drawing are small.
KEEP_SECONDS = 180 * 24 * 3600  # The owner reads old conversations with their pictures.
NAME = re.compile(r"[0-9a-f]{32}\.jpg")
LINK = re.compile(r"(?:https?://)?(?:www\.|m\.)?instagram\.com/\S*", re.I)
_POST = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?instagram\.com/(?:[A-Za-z0-9_.]{1,30}/)?(p|reel|reels|tv)/([A-Za-z0-9_-]{5,40})(?=[/?#\s]|$)", re.I)
_PHOTO = re.compile(r'<img\b[^>]*\bclass="EmbeddedMediaImage"[^>]*>')
_HOSTS = (".cdninstagram.com", ".fbcdn.net")


def _incoming() -> Path:
    return Path(settings.renders_dir).resolve() / "incoming"


def _clean(body: bytes) -> bytes:
    """Decode and write again. Only pixels of a sane size remain, without place and device data."""
    with Image.open(io.BytesIO(body), formats=("JPEG", "PNG", "WEBP")) as image:
        if image.width * image.height > MAX_PIXELS or min(image.size) < 100:
            raise ValueError("Unsuitable picture size")
        image.draft("RGB", (MAX_EDGE, MAX_EDGE))
        copy = ImageOps.exif_transpose(image).convert("RGB")
    copy.thumbnail((MAX_EDGE, MAX_EDGE))
    out = io.BytesIO()
    copy.save(out, "JPEG", quality=88)
    return out.getvalue()


def _store(body: bytes) -> str:
    folder = _incoming()
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.jpg"):
        if time.time() - old.stat().st_mtime > KEEP_SECONDS:
            old.unlink(missing_ok=True)
    name = f"{uuid4().hex}.jpg"
    (folder / name).write_bytes(_clean(body))
    return name


async def store(body: bytes) -> str:
    """Keep a clean copy and return its name. Raises ValueError when this is not a picture."""
    try:
        return await asyncio.to_thread(_store, body)
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("Not a picture") from exc


def path_of(name: str | None) -> Path | None:
    if not name or not NAME.fullmatch(str(name)):
        return None
    path = _incoming() / str(name)
    return path if path.is_file() else None


def remove(name: str) -> None:
    path = path_of(name)
    if path:
        path.unlink(missing_ok=True)


def order_path(request_id: str) -> Path | None:
    if not re.fullmatch(r"[0-9a-f-]{36}", request_id):
        return None
    return Path(settings.renders_dir).resolve() / request_id / "client_example.jpg"


def attach(name: str | None, request_id: str) -> bool:
    """Put the client's picture next to the order's own pictures, so that the master sees it."""
    source, target = path_of(name), order_path(request_id)
    if not source or not target:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return True


def post_url(text: str) -> str | None:
    """Address of the public page for embedding. It is built from the post code, never taken from the client's text."""
    match = _POST.search(text)
    if not match:
        return None
    kind = {"reels": "reel"}.get(match[1].lower(), match[1].lower())
    return f"https://www.instagram.com/{kind}/{match[2]}/embed/"


def has_link(text: str) -> bool:
    return bool(LINK.search(text))


async def read_limited(response: aiohttp.ClientResponse, limit: int = MAX_BYTES) -> bytes:
    body = bytearray()
    async for chunk in response.content.iter_chunked(64 * 1024):
        body += chunk
        if len(body) > limit:
            raise ValueError("Too large")
    return bytes(body)


def photo_address(page: str) -> str:
    """The post's own photo or video cover on the embed page. Only Instagram's picture servers are accepted."""
    tag = _PHOTO.search(page)
    source = re.search(r'\bsrc="([^"]+)"', tag[0]) if tag else None
    url = html.unescape(source[1]) if source else ""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.port or not (parts.hostname or "").endswith(_HOSTS):
        raise ValueError("No public photo in this post")
    return url


async def from_instagram(url: str) -> bytes:
    headers = {"User-Agent": "Mozilla/5.0", "Accept-Language": "ru,en;q=0.8"}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), headers=headers) as session:
        async with session.get(url, allow_redirects=False) as response:
            if response.status != 200:
                raise ValueError("The post is not public")
            page = (await read_limited(response, 5 * 1024 * 1024)).decode("utf-8", "ignore")
        async with session.get(photo_address(page), allow_redirects=False) as response:
            if response.status != 200:
                raise ValueError("The photo is not available")
            return await read_limited(response)
