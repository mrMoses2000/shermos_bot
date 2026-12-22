"""Gallery API routes."""

import io
from pathlib import Path
from typing import Literal
from uuid import uuid4

from PIL import Image
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from src.api.auth import require_auth
from src.api.portal import media
from src.api.deps import get_pool
from src.config import settings
from src.db import postgres
from src.utils.logger import setup_logger

# Pixel-bomb guard: PIL raises DecompressionBombError if image exceeds this many pixels.
Image.MAX_IMAGE_PIXELS = 50_000_000

logger = setup_logger(__name__)

router = APIRouter(
    prefix="/api/gallery",
    tags=["gallery"],
    dependencies=[Depends(require_auth)],
)

PartitionType = Literal["fixed", "sliding_2", "sliding_3", "sliding_4"]
ShapeType = Literal["Прямая", "Г-образная", "П-образная"]

class WorkCreate(BaseModel):
    object_type: str = Field(default="", max_length=80)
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
    partition_type: PartitionType | None = None
    shape: ShapeType | None = None
    glass_type: str | None = None
    matting: str | None = None
    is_published: bool | None = None

FORMAT_EXT = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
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
    work = await postgres.create_gallery_work(
        pool,
        partition_type=data.partition_type,
        shape=data.shape,
        glass_type=data.glass_type,
        matting=data.matting,
        title=data.title,
        object_type=data.object_type,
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
    try:
        work = await postgres.update_gallery_work(
            pool, work_id, **data.model_dump(exclude_none=True)
        )
        return work
    except ValueError:
        raise HTTPException(status_code=404, detail="Work not found")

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
        data = bytes(buf)

        # 2.6.d — single open: pixel-bomb guard + format/size extraction
        try:
            with Image.open(io.BytesIO(data)) as img:
                img_format = img.format
                width, height = img.size
                # Trigger full decode — catches corrupt files and pixel bombs
                img.load()
        except Image.DecompressionBombError:
            raise HTTPException(status_code=400, detail="Изображение слишком большое (decompression bomb)")
        except Exception:
            raise HTTPException(status_code=400, detail="Неподдерживаемый формат")

        if img_format not in FORMAT_EXT:
            raise HTTPException(status_code=400, detail="Неподдерживаемый формат")

        photo_id = uuid4().hex
        ext = FORMAT_EXT[img_format]
        rel_path = f"{work_id}/{photo_id}.{ext}"
        abs_path = base_dir / rel_path

        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_bytes(data)

        photo = await postgres.add_gallery_photo(
            pool,
            work_id,
            rel_path,
            sort_order=next_order + i,
            width=width,
            height=height,
            size_bytes=len(data),
        )
        photo["url"] = f"/gallery/{photo['file_path']}"
        added_photos.append(photo)
        
    return {"items": added_photos}

@router.get("/photos/{photo_id}")
async def read_photo(photo_id: str, pool=Depends(get_pool)):
    photo = await postgres.get_gallery_photo(pool, photo_id)
    if not photo:
        raise HTTPException(404)
    return media(settings.gallery_dir, Path(settings.gallery_dir) / photo["file_path"])


@router.delete("/photos/{photo_id}")
async def delete_photo(photo_id: str, pool=Depends(get_pool)):
    # Fetch before touching DB — need file path to unlink first
    photo = await postgres.get_gallery_photo(pool, photo_id)
    if not photo:
        raise HTTPException(status_code=404, detail="Photo not found")

    abs_path = Path(settings.gallery_dir) / photo["file_path"]
    try:
        abs_path.unlink(missing_ok=True)
    except OSError as exc:
        logger.error(
            "gallery_photo_unlink_failed",
            extra={"photo_id": photo_id, "error": str(exc)},
        )
        raise HTTPException(status_code=500, detail="Не удалось удалить файл")

    # File unlinked successfully — now delete the DB row
    deleted = await postgres.delete_gallery_photo(pool, photo_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Photo not found")

    return {"ok": True}
