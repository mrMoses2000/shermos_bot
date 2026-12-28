"""Conversations with clients. The owner opens all of them. A master opens the one that belongs to a visit."""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response

from src.api.auth import require_auth
from src.api.deps import get_pool
from src.api.portal import PRIVATE, picture
from src.chats import files, store
from src.config import settings
from src.engine.business import due_followups
from src.utils.logger import setup_logger

logger = setup_logger(__name__)
NEWEST = 300
LATE = timedelta(minutes=10)  # The bot needs a minute. When nobody has answered for this long, something is wrong.
router = APIRouter(tags=["chats"], dependencies=[Depends(require_auth)])


async def _owner(request: Request) -> None:
    """Asked here once more, beside the general rule about paths in require_auth."""
    phone = (getattr(request.state, "user", None) or {}).get("phone")
    if phone and phone not in settings.owner_numbers.replace(" ", "").split(","):
        raise HTTPException(403, "Только для владельца")


async def _by_client(chat_id: int, _=Depends(_owner)) -> int:
    return chat_id


async def _by_visit(measurement_id: int, pool=Depends(get_pool)) -> int:
    chat_id = await pool.fetchval("SELECT client_chat_id FROM measurements WHERE id=$1", measurement_id)
    if chat_id is None:
        raise HTTPException(404, "Замер не найден.")
    return chat_id


async def _person(pool, chat_id: int) -> dict:
    person = await store.person(pool, chat_id)
    if not person:
        raise HTTPException(404, "Переписки с этим клиентом нет.")
    return person


def _new(answer: dict, seen: str) -> dict:
    """The page asks every few seconds. It gets the whole answer only when something in it is not what it has ``seen``."""
    mark = hashlib.blake2b(json.dumps(answer, default=str, ensure_ascii=False).encode(), digest_size=12).hexdigest()
    return {"same": True} if seen == mark else {**answer, "mark": mark}


@router.get("/api/chats", dependencies=[Depends(_owner)])
async def list_chats(q: str = Query("", max_length=80), undecided: bool = False, seen: str = Query("", max_length=40), pool=Depends(get_pool)):
    """The newest ones. The page asks again and again, so older ones come only when he looks for them with ``q``.

    Clients without a visit are a list of things to do. ``need`` is what a person has to do about him: «answer», or «word», which
    means to write first. ``task`` is our message that he has left without an answer. These clients come first and are never cut off
    by newer ones."""
    if undecided:
        due = {one["chat_id"]: one["last_id"] for one in await due_followups(pool, 5000)}
        found = await store.people(pool, words=q, undecided=True, also=due)
        for one in found:
            one["task"] = due.get(one["chat_id"])
            late = one["waits"] and datetime.now(UTC) - one["last_at"] > LATE
            one["need"] = "answer" if late else "word" if one["task"] is not None else ""
        found.sort(key=lambda one: ("answer", "word", "").index(one["need"]))
    else:
        found = await store.people(pool, NEWEST + 1, q)
    return _new({"items": found[:NEWEST], "more": len(found) > NEWEST, "timezone": settings.timezone}, seen)


def _add(path: str, whose) -> None:
    """The same three addresses for a client and for a visit."""

    @router.get(path)
    async def conversation(request: Request, seen: str = Query("", max_length=40), chat_id: int = Depends(whose), pool=Depends(get_pool)):
        person = await _person(pool, chat_id)
        answer = _new({"person": person, "messages": await store.timeline(pool, chat_id), "timezone": settings.timezone}, seen)
        if "mark" in answer:  # Who has read what. «The same» holds no words of the client.
            user = getattr(request.state, "user", None) or {}
            logger.info("conversation_opened", extra={"by_end": str(user.get("phone") or "admin")[-4:], "client_end": str(chat_id)[-4:]})
        return answer

    @router.get(path + "/file")
    async def document(chat_id: int = Depends(whose), pool=Depends(get_pool)):
        person = await _person(pool, chat_id)
        target, _ = await files.make(pool, person)
        try:
            content = await asyncio.to_thread(target.read_bytes)
        finally:
            target.unlink(missing_ok=True)  # Before the answer: a broken-off download must not leave it on the disk.
        return Response(content, media_type="application/pdf",
                        headers={**PRIVATE, "Content-Disposition": f"attachment; filename*=UTF-8''{quote(files.file_name(person))}"})

    @router.get(path + "/media/{name}")
    async def media(name: str, w: Literal["320", "960"] | None = None, chat_id: int = Depends(whose), pool=Depends(get_pool)):
        found = await store.media_file(pool, chat_id, name)
        if not found:
            raise HTTPException(404)
        return await picture(found, w) if found.suffix == ".jpg" else FileResponse(found, headers=PRIVATE)


_add("/api/chats/{chat_id}", _by_client)
_add("/api/measurements/{measurement_id}/chat", _by_visit)
