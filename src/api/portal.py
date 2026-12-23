"""Read-only client view. A scoped, expiring link never grants CMS access."""
import asyncio
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Literal

import jwt
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response
from PIL import Image

from src.api.deps import get_pool
from src.api.portal_page import render_page
from src.config import settings
from src.db import postgres

router = APIRouter()
PRIVATE = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
           "X-Robots-Tag": "noindex, nofollow", "X-Content-Type-Options": "nosniff"}


def order_link(order_id: str) -> str:
    if len(settings.jwt_secret) < 32:
        raise ValueError("Не настроена подпись ссылок")
    token = jwt.encode({"sub": order_id, "aud": "order", "exp": datetime.now(UTC) + timedelta(days=30)},
                       settings.jwt_secret, algorithm="HS256")
    return f"{settings.mini_app_url.rstrip('/')}/o/{token}"


async def _order(token: str, pool):
    try:
        claims = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"], audience="order",
                            options={"require": ["exp", "sub", "aud"]})
    except jwt.InvalidTokenError:
        raise HTTPException(404)
    order = await postgres.get_order(pool, claims["sub"]) if len(settings.jwt_secret) >= 32 else None
    if not order:
        raise HTTPException(404)
    return order


def views(order):
    paths = dict(order["render_paths"])
    if "photo" in paths:
        return ["photo", *views({**order, "render_paths": {k: v for k, v in paths.items() if k != "photo"}})]
    if order["details_json"].get("shape") == "Прямая":
        return [v for v in ("0deg", "30deg") if v in paths] or list(paths)[:1]
    # Orders made before 23 December 2026 also have pictures taken through a wall of the room.
    broken = {"180deg", "270deg"} | (set() if order["details_json"].get("shape") == "П-образная" else {"90deg"})
    keys = sorted(paths, key=lambda k: int(k[:-3]) if k[:-3].isdigit() else 0)
    return [key for key in keys if key not in broken] or keys[:1]


def _inside(root, name) -> Path:
    path = Path(name).resolve()
    if not path.is_relative_to(Path(root).resolve()) or not path.is_file():
        raise HTTPException(404)
    return path


def media(root, name):
    return FileResponse(_inside(root, name), headers=PRIVATE)


@lru_cache(maxsize=128)
def _smaller(path: str, _version: int, width: int) -> bytes:
    """A 1800 px render weighs about 1 MB. Phones and lists get a light copy."""
    with Image.open(path) as image:
        copy = image.convert("RGB")
        copy.thumbnail((width, width))
    out = BytesIO()
    copy.save(out, "WEBP", quality=82)
    return out.getvalue()


@router.get("/o/{token}/render/{view}")
async def render(token: str, view: str, w: Literal["320", "960"] | None = None, pool=Depends(get_pool)):
    order = await _order(token, pool)
    if view not in views(order):
        raise HTTPException(404)
    return await _picture(_inside(settings.renders_dir, order["render_paths"][view]), w)


async def _picture(path: Path, w: str | None):
    if w is None:
        return FileResponse(path, headers=PRIVATE)
    body = await asyncio.to_thread(_smaller, str(path), path.stat().st_mtime_ns, int(w))
    return Response(body, media_type="image/webp", headers=PRIVATE)


@router.get("/o/{token}/photo/{photo_id}")
async def photo(token: str, photo_id: str, w: Literal["320", "960"] | None = None, pool=Depends(get_pool)):
    order = await _order(token, pool)
    works = await examples(pool, order["details_json"])
    path = next((w["file_path"] for w in works if w["photo_id"] == photo_id), None)
    if not path:
        raise HTTPException(404)
    return await _picture(_inside(settings.gallery_dir, Path(settings.gallery_dir) / path), w)


async def examples(pool, params):
    return await pool.fetch("""
        SELECT w.title, w.object_type, w.shape, w.glass_type,
            CASE w.matting WHEN 'none' THEN 'Без матировки'
              WHEN 'matting_solid' THEN 'Сплошная матировка'
              WHEN 'matting_stripes' THEN 'Матовые полосы'
              WHEN 'matting_fade' THEN 'Матовая полоса с переходом'
              WHEN 'matting_band' THEN 'Широкая матовая полоса'
              WHEN 'matting_lines' THEN 'Матовое с прозрачными полосами'
              WHEN 'matting_logo' THEN 'Рисунок' ELSE w.matting END AS matting,
            p.id AS photo_id, p.file_path
        FROM gallery_works w JOIN LATERAL (
            SELECT id, file_path FROM gallery_photos WHERE work_id=w.id ORDER BY sort_order,id LIMIT 1
        ) p ON true
        WHERE w.is_published AND CASE WHEN $6 THEN w.place='bathroom'
            ELSE w.partition_type=$1 AND w.place IS DISTINCT FROM 'bathroom' END
        ORDER BY (w.partition_type=$1) DESC, (w.shape=$2) DESC NULLS LAST,
                 (lower(w.object_type)=lower(nullif($5,''))) DESC NULLS LAST,
                 (lower(NULLIF(w.glass_type,'')) IN (lower($3),(SELECT lower(name) FROM materials WHERE id='glass_'||$3))) DESC NULLS LAST,
                 (w.matting=$7) DESC NULLS LAST, (w.matting=$4) DESC NULLS LAST, w.updated_at DESC, w.id LIMIT 3
    """, params.get("partition_type"), params.get("shape"), str(params.get("glass_type") or ""),
        params.get("matting"), params.get("object_type") or "", params.get("place") == "bathroom",
        f"matting_{params.get('matting_style') or 'fade'}" if params.get("matting") == "matting_stripes" else params.get("matting"))


@router.get("/o/{token}", response_class=HTMLResponse)
async def page(token: str, pool=Depends(get_pool)):
    order = await _order(token, pool)
    visit = await pool.fetchrow("""
        SELECT id, scheduled_time, status, pending_reschedule_at, pending_address FROM measurements
        WHERE order_request_id=$1 AND client_chat_id=$2 ORDER BY id DESC LIMIT 1
    """, order["request_id"], order["chat_id"])
    works = await examples(pool, order["details_json"])
    return HTMLResponse(render_page(token, order, visit, works, views(order)), headers=PRIVATE)
