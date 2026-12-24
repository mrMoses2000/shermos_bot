"""Voice messages on the disk. They are only needed until somebody has written them down."""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from uuid import uuid4

from src.config import settings

MAX_BYTES = 10 * 1024 * 1024
KEEP_SECONDS = 2 * 24 * 3600
KINDS = {"audio/ogg": "ogg", "audio/opus": "ogg", "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "m4a",
         "audio/x-m4a": "m4a", "audio/aac": "aac", "audio/wav": "wav", "audio/x-wav": "wav"}
_NAME = re.compile(r"[0-9a-f]{32}\.(?:ogg|mp3|m4a|aac|wav)")
MARK = "[Голосовое сообщение, записано словами]"
UNCLEAR = "[Голосовое сообщение клиента расслышать не удалось]"


def kind_of(mimetype: str) -> str | None:
    return KINDS.get(mimetype.partition(";")[0].strip().lower())


def _folder() -> Path:
    return Path(settings.renders_dir).resolve() / "voice"


def _store(body: bytes, kind: str) -> str:
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        if time.time() - old.stat().st_mtime > KEEP_SECONDS:
            old.unlink(missing_ok=True)
    name = f"{uuid4().hex}.{kind}"
    (folder / name).write_bytes(body)
    return name


async def store(body: bytes, kind: str) -> str:
    return await asyncio.to_thread(_store, body, kind)


def path_of(name: str | None) -> Path | None:
    if not name or not _NAME.fullmatch(str(name)):
        return None
    path = _folder() / str(name)
    return path if path.is_file() else None


async def words(name: str | None) -> str:
    """What the voice message says. An empty string means that nobody could make it out."""
    from src.llm import hear, transcript

    path = path_of(name)
    if not path:
        return ""
    audio = await asyncio.to_thread(path.read_bytes)
    return await transcript.hear(audio) or (await hear.hear(audio, path.suffix[1:])).text.strip()
