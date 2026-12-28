"""Gallery API routes."""

import asyncio
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field

from src.api.auth import require_auth
from src.api.gallery_images import prepare_photo, thumbnail
from src.api.portal import PRIVATE, media
from src.api.deps import get_pool
from src.config import settings
from src.db import postgres
from src.utils.logger import setup_logger

logger = setup_logger(__name__)

router = APIRouter(
    prefix="/api/gallery",
    tags=["gallery"],
    dependencies=[Depends(require_auth)],
)

PartitionType = Literal["fixed", "swing", "sliding_2", "sliding_3", "sliding_4", "sliding_5", "sliding_6"]
ShapeType = Literal["Прямая", "Г-образная", "П-образная", "Пятиугольная"]
Place = Literal["room", "office", "bathroom"]

class WorkCreate(BaseModel):
    is_published: bool | None = None
    object_type: str = Field(default="", max_length=80)
    place: Place | None = None
    partition_type: PartitionType
    shape: ShapeType | None = None
    glass_type: str | None = None
    matting: str | None = None
    title: str = Field(default="", max_length=200)
    notes: str = Field(default="", max_length=2000)

class WorkPatch(BaseModel):
    object_type: str | None = Field(default=None, max_length=80)
    title: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    place: Place | None = None
    partition_type: PartitionType | None = None
    shape: ShapeType | None = None
    glass_type: str | None = None
    matting: str | None = None
    is_published: bool | None = None

class CoverChoice(BaseModel):
    photo_id: str = Field(min_length=1, max_length=100)


# Limit peak memory for large phone photos on the shared server.
_image_slots = asyncio.Semaphore(1)
ALLOWED_MIME = {"image/jpeg", "image/png", "image/webp"}

@router.get("/works")
async def list_works(
    partition_type: PartitionType | None = None,
    shape: ShapeType | None = None,
    published_only: bool = False,
    pool=Depends(get_pool),
):
    works = await postgres.list_gallery_works(
        pool, partition_type=partition_type, shape=shape, published_only=published_only
    )
    return {"items": works}

@router.post("/works")
async def create_work(
    data: WorkCreate,
    auth: dict = Depends(require_auth),
    pool=Depends(get_pool),
):
    if data.is_published:
        raise HTTPException(409, "Сначала загрузите фото. Затем опубликуйте работу.")
    work = await postgres.create_gallery_work(
        pool,
        partition_type=data.partition_type,
        # Legacy clients outside the single-number pilot relied on implicit publication.
        is_published=data.is_published is None and not settings.waha_url,
        shape=data.shape,
        glass_type=data.glass_type,
        matting=data.matting,
        title=data.title,
        object_type=data.object_type,
        place=data.place,
        notes=data.notes,
        created_by_chat_id=(auth.get("user_json") or {}).get("id"),
    )
    return work

@router.get("/works/{work_id}")
async def get_work(work_id: str, pool=Depends(get_pool)):
    work = await postgres.get_gallery_work(pool, work_id)
    if not work:
        raise HTTPException(status_code=404, detail="Work not found")
    
    for photo in work.get("photos", []):
        photo["url"] = f"/gallery/{photo['file_path']}"
        
    return work

@router.patch("/works/{work_id}")
async def update_work(work_id: str, data: WorkPatch, pool=Depends(get_pool)):
    fields = data.model_dump(exclude_unset=True)
    try:
        if data.is_published:
            async with pool.acquire() as conn, conn.transaction():
                if not await conn.fetchval("SELECT id FROM gallery_works WHERE id=$1 FOR UPDATE", work_id):
                    raise HTTPException(404, "Работа не найдена.")
                if not await conn.fetchval("SELECT 1 FROM gallery_photos WHERE work_id=$1 LIMIT 1", work_id):
                    raise HTTPException(409, "Сначала загрузите хотя бы одно фото.")
                return await postgres.update_gallery_work(conn, work_id, **fields)
        return await postgres.update_gallery_work(pool, work_id, **fields)
    except ValueError:
        raise HTTPException(404, "Работа не найдена.")


@router.post("/works/{work_id}/cover")
async def change_cover(work_id: str, data: CoverChoice, pool=Depends(get_pool)):
    try:
        await postgres.set_gallery_cover(pool, work_id, data.photo_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"cover_id": data.photo_id}


@router.delete("/works/{work_id}")
async def delete_work(work_id: str, pool=Depends(get_pool)):
    # Fetch work + photos in one round-trip to check existence and collect file paths
    work = await postgres.get_gallery_work(pool, work_id)
    if not work:
        raise HTTPException(status_code=404, detail="Work not found")

    photos = work.get("photos", [])

    # Unlink ALL files before touching DB — if any fail, abort without deleting rows
    base_dir = Path(settings.gallery_dir)
    for photo in photos:
        abs_path = base_dir / photo["file_path"]
        try:
            abs_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.error(
                "gallery_work_photo_unlink_failed",
                extra={"work_id": work_id, "file_path": photo["file_path"], "error": str(exc)},
            )
            raise HTTPException(status_code=500, detail="Не удалось удалить файл")

    # All files unlinked — now delete from DB (CASCADE removes gallery_photos rows)
    try:
        await postgres.delete_gallery_work(pool, work_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Work not found")

    # Try removing empty directory (best-effort)
    try:
        (base_dir / work_id).rmdir()
    except OSError:
        pass

    return {"deleted_photos": len(photos)}

@router.post("/works/{work_id}/photos")
async def upload_photos(
    work_id: str,
    files: list[UploadFile] = File(..., description="Image files"),
    pool=Depends(get_pool),
) -> dict:
    work = await postgres.get_gallery_work(pool, work_id)
    if not work:
        raise HTTPException(status_code=404, detail="Work not found")
        
    added_photos = []
    base_dir = Path(settings.gallery_dir)
    
    # get current max sort order
    current_photos = work.get("photos", [])
    next_order = max([p["sort_order"] for p in current_photos], default=-1) + 1
    
    for i, file in enumerate(files):
        # 2.6.a — early reject by declared Content-Length / UploadFile.size
        declared_size = getattr(file, "size", None)
        if declared_size is not None and declared_size > settings.gallery_photo_max_bytes:
            raise HTTPException(status_code=413, detail="Файл слишком большой")

        # 2.6.b — Content-Type allowlist
        if file.content_type not in ALLOWED_MIME:
            raise HTTPException(status_code=400, detail="Неподдерживаемый формат")

        # 2.6.c — streamed read with hard cap
        buf = bytearray()
        limit = settings.gallery_photo_max_bytes
        while True:
            chunk = await file.read(64 * 1024)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > limit:
                raise HTTPException(status_code=413, detail="Файл слишком большой")
        async with _image_slots:
            data, ext, width, height = await asyncio.to_thread(prepare_photo, bytes(buf))
        if len(data) > limit:
            raise HTTPException(413, "После обработки файл слишком большой. Уменьшите размер фото.")

        rel_path = f"{work_id}/{uuid4().hex}.{ext}"
        abs_path = base_dir / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            await asyncio.to_thread(abs_path.write_bytes, data)
            photo = await postgres.add_gallery_photo(
                pool, work_id, rel_path, sort_order=next_order + i,
                width=width, height=height, size_bytes=len(data),
            )
        except Exception:
            abs_path.unlink(missing_ok=True)
            raise
        photo["url"] = f"/gallery/{photo['file_path']}"
        added_photos.append(photo)
        
    return {"items": added_photos}

@router.get("/photos/{photo_id}")
async def read_photo(photo_id: str, pool=Depends(get_pool), preview: bool = False):
    photo = await postgres.get_gallery_photo(pool, photo_id)
    if not photo:
        raise HTTPException(404)
    original = media(settings.gallery_dir, Path(settings.gallery_dir) / photo["file_path"])
    if not preview:
        return original
    async with _image_slots:
        try:
            data = await asyncio.to_thread(thumbnail, Path(original.path))
        except FileNotFoundError as exc:
            raise HTTPException(404, "Фото удалено.") from exc
    return Response(data, media_type="image/jpeg", headers=PRIVATE)


@router.delete("/photos/{photo_id}")
async def delete_photo(photo_id: str, pool=Depends(get_pool)):
    # Fetch before touching DB — need file path to unlink first
    photo = await postgres.get_gallery_photo(pool, photo_id)
    if not photo:
        raise HTTPException(status_code=404, detail="Photo not found")

    async with pool.acquire() as conn, conn.transaction():
        work_id = photo["work_id"]
        await conn.fetchval("SELECT id FROM gallery_works WHERE id=$1 FOR UPDATE", work_id)
        abs_path = Path(settings.gallery_dir) / photo["file_path"]
        try:
            abs_path.unlink(missing_ok=True)
        except OSError as exc:
            raise HTTPException(500, "Не удалось удалить файл") from exc
        if not await postgres.delete_gallery_photo(conn, photo_id):
            raise HTTPException(404, "Фото не найдено.")
        await conn.execute("""
            UPDATE gallery_works SET updated_at=now(),
                is_published=is_published AND EXISTS(SELECT 1 FROM gallery_photos WHERE work_id=$1)
            WHERE id=$1
        """, work_id)
    return {"ok": True}
