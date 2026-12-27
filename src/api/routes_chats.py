"""Conversations with clients. The list is for the owner, see require_auth. A master opens the one that belongs to a visit."""
from __future__ import annotations

from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from src.api.auth import require_auth
from src.api.deps import get_pool
from src.api.portal import PRIVATE, picture
from src.chats import files, store
from src.config import settings
from src.utils.logger import setup_logger

logger = setup_logger(__name__)
router = APIRouter(tags=["chats"], dependencies=[Depends(require_auth)])


async def _by_client(chat_id: int) -> int:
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


@router.get("/api/chats")
async def list_chats(pool=Depends(get_pool)):
    return {"items": await store.people(pool), "timezone": settings.timezone}


def _add(path: str, whose) -> None:
    """The same three addresses for a client and for a visit."""

    @router.get(path)
    async def conversation(request: Request, chat_id: int = Depends(whose), pool=Depends(get_pool)):
        person = await _person(pool, chat_id)
        user = getattr(request.state, "user", None) or {}
        logger.info("conversation_opened", extra={"by_end": str(user.get("phone") or "admin")[-4:], "client_end": str(chat_id)[-4:]})
        return {"person": person, "messages": await store.timeline(pool, chat_id), "timezone": settings.timezone}

    @router.get(path + "/file")
    async def document(chat_id: int = Depends(whose), pool=Depends(get_pool)):
        person = await _person(pool, chat_id)
        target, _ = await files.make(pool, person)
        name = files.file_name(person)
        return FileResponse(target, media_type="application/pdf", background=BackgroundTask(target.unlink, missing_ok=True),
                            headers={**PRIVATE, "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})

    @router.get(path + "/media/{name}")
    async def media(name: str, w: Literal["320", "960"] | None = None, chat_id: int = Depends(whose), pool=Depends(get_pool)):
        found = await store.media_file(pool, chat_id, name)
        if not found:
            raise HTTPException(404)
        return await picture(found, w) if found.suffix == ".jpg" else FileResponse(found, headers=PRIVATE)


_add("/api/chats/{chat_id}", _by_client)
_add("/api/measurements/{measurement_id}/chat", _by_visit)
