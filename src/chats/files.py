"""The conversation as a file, for the cabinet and for WhatsApp."""
from __future__ import annotations

import asyncio
import re
import tempfile
from pathlib import Path

from src.chats import store
from src.chats.pdf import build


def file_name(person: dict) -> str:
    who = re.sub(r"[^\w +-]", "", person["name"] or person["phone"]).strip()[:60] or person["phone"]
    return f"Переписка, {who}.pdf"


async def make(pool, person: dict) -> tuple[Path, int]:
    """A temporary file and the number of messages in it. Who asked for the file deletes it."""
    messages = await store.timeline(pool, person["chat_id"])
    names = {name for message in messages for name in message["images"]}
    pictures = {name: path for name in names if (path := await store.media_file(pool, person["chat_id"], name))}
    with tempfile.NamedTemporaryFile(prefix="chat-", suffix=".pdf", delete=False) as file:
        path = Path(file.name)
    try:
        await asyncio.to_thread(build, str(path), person, messages, pictures)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path, len(messages)
