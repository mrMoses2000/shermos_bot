"""Work for the rendering computer. It only calls out, so it needs no open port of its own."""
import asyncio
from hmac import compare_digest
from io import BytesIO
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from PIL import Image
from pydantic import BaseModel, Field

from src.api.deps import get_pool
from src.config import settings
from src.engine import photo_jobs
from src.projects import store
from src.utils.logger import setup_logger

logger = setup_logger(__name__)

MAX_BYTES = 12_000_000
PLAN = "plan-"  # Partitions of a design project. A client who waits for a picture always goes first.
PLAN_SECONDS = 300


async def _worker_only(authorization: str = Header(default="")):
    token = settings.photo_worker_token
    if len(token) < 32 or not compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(404)


router = APIRouter(prefix="/api/photo-jobs", dependencies=[Depends(_worker_only)], include_in_schema=False)


class Failure(BaseModel):
    error: str = Field(default="", max_length=2000)


@router.post("/claim")
async def claim(pool=Depends(get_pool)):
    if job := await photo_jobs.claim(pool):
        return job
    if settings.project_inference_url and (job := await store.claim_picture(pool)):
        return {**job, "seconds": PLAN_SECONDS}
    return Response(status_code=204)


def _save(body: bytes, path: Path) -> None:
    """Decode and write again, so that only a real picture of a sane size is stored."""
    with Image.open(BytesIO(body), formats=("PNG", "JPEG")) as image:
        if not (400 <= image.width <= 4000 and 300 <= image.height <= 4000):
            raise ValueError("size")
        copy = image.convert("RGB")
    temporary = path.with_suffix(".tmp")
    copy.save(temporary, "JPEG", quality=90, optimize=True)
    temporary.replace(path)


@router.put("/{request_id}/{attempt}")
async def complete(request_id: str, attempt: int, request: Request, view: Literal["open"] | None = None, pool=Depends(get_pool)):
    """The picture that finishes the job. The same partition with an open door comes before it, as ``view``, and finishes nothing."""
    key = request_id.removeprefix(PLAN) if request_id.startswith(PLAN) else ""
    if key and view:
        raise HTTPException(422, "A project has no views")
    if not await (store.picture_is_current(pool, key, attempt) if key else photo_jobs.is_current(pool, request_id, attempt)):
        raise HTTPException(409)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BYTES:
            raise HTTPException(413)
    # The name comes from our own table: the check above found it there.
    folder = store.pictures_folder() if key else Path(settings.renders_dir).resolve() / request_id
    path, open_path = folder / (f"{key}.jpg" if key else f"photo_{attempt}.jpg"), folder / f"photo_{attempt}_open.jpg"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(_save, bytes(body), open_path if view else path)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "Not a picture") from exc
    if view:
        return {"ok": True}
    if not await (store.picture_done(pool, key, attempt, str(path)) if key else
                  photo_jobs.complete(pool, request_id, attempt, str(path), str(open_path) if open_path.is_file() else "")):
        raise HTTPException(409)
    if out := request.headers.get("x-painter-out"):
        try:
            await photo_jobs.tell_owners_who_paints(pool, out)
        except Exception as exc:  # The picture is stored, that is what counts.
            logger.warning("painter_news_failed", extra={"error": f"{type(exc).__name__}: {str(exc)[:200]}"})
    return {"ok": True}


@router.post("/{request_id}/{attempt}/fail")
async def fail(request_id: str, attempt: int, failure: Failure, pool=Depends(get_pool)):
    if request_id.startswith(PLAN):
        await store.picture_failed(pool, request_id.removeprefix(PLAN), attempt, failure.error)
    else:
        await photo_jobs.fail(pool, request_id, attempt, failure.error)
    return {"ok": True}
