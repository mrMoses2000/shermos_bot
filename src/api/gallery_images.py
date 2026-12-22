"""Pure Pillow image sanitization and thumbnail helpers for gallery uploads."""

import io
from pathlib import Path

from fastapi import HTTPException
from PIL import ExifTags, Image, ImageOps, UnidentifiedImageError

MAX_PIXELS = 50_000_000
MAX_EDGE = 2560
THUMB_SIZE = (640, 480)
FORMAT_EXT = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
ALPHA_MODES = ("RGBA", "LA", "PA", "RGBa", "La")

Image.MAX_IMAGE_PIXELS = MAX_PIXELS

ERR_INVALID = "Неподдерживаемый формат"
ERR_BOMB = "Изображение слишком большое (decompression bomb)"
ERR_ANIMATED = "Анимированные изображения не поддерживаются"


def _close_if_new(old: Image.Image, new: Image.Image) -> Image.Image:
    if new is not old:
        old.close()
    return new


def _has_alpha(img: Image.Image) -> bool:
    return img.mode in ALPHA_MODES or "transparency" in img.info


def _to_rgb(img: Image.Image) -> Image.Image:
    if img.mode == "RGB":
        return img
    if _has_alpha(img):
        rgba = img.convert("RGBA")
        try:
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.getchannel("A"))
            return bg
        finally:
            rgba.close()
    return img.convert("RGB")


def _apply_exif_orientation(img: Image.Image) -> Image.Image:
    try:
        orientation = img.getexif().get(ExifTags.Base.Orientation, 1)
    except (AttributeError, OSError, SyntaxError, TypeError, ValueError):
        return img
    if orientation not in (2, 3, 4, 5, 6, 7, 8):
        return img
    try:
        transposed = ImageOps.exif_transpose(img)
    except (OSError, SyntaxError, TypeError, ValueError):
        return img
    return _close_if_new(img, transposed)


def _open_clean(source: io.BytesIO | Path, max_edge: int) -> tuple[Image.Image, str]:
    img: Image.Image | None = None
    try:
        img = Image.open(source)
        img_format = img.format
        if img_format not in FORMAT_EXT:
            raise HTTPException(status_code=400, detail=ERR_INVALID)

        width, height = img.size
        if width <= 0 or height <= 0:
            raise HTTPException(status_code=400, detail=ERR_INVALID)
        if width * height > MAX_PIXELS:
            raise HTTPException(status_code=400, detail=ERR_BOMB)

        if getattr(img, "is_animated", False) or getattr(img, "n_frames", 1) > 1:
            raise HTTPException(status_code=400, detail=ERR_ANIMATED)

        if img_format == "JPEG" and max(width, height) > max_edge:
            img.draft(None, (max_edge, max_edge))

        img.load()
        img = _apply_exif_orientation(img)
        return img, img_format
    except HTTPException:
        if img is not None:
            img.close()
        raise
    except FileNotFoundError:
        if img is not None:
            img.close()
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        if img is not None:
            img.close()
        raise HTTPException(status_code=400, detail=ERR_BOMB)
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        if img is not None:
            img.close()
        raise HTTPException(status_code=400, detail=ERR_INVALID)


def _normalize_for_format(img: Image.Image, img_format: str, will_resize: bool) -> Image.Image:
    if img_format == "JPEG":
        if img.mode not in ("RGB", "L"):
            return _close_if_new(img, _to_rgb(img))
        return img
    if img_format == "WEBP":
        target = "RGBA" if _has_alpha(img) else "RGB"
        if img.mode != target:
            return _close_if_new(img, img.convert(target))
        return img
    # PNG
    if "transparency" in img.info and img.mode in ("P", "L", "RGB"):
        target = "LA" if img.mode == "L" else "RGBA"
        return _close_if_new(img, img.convert(target))
    if will_resize and img.mode not in ("RGB", "RGBA", "L", "LA"):
        target = "RGBA" if _has_alpha(img) else "RGB"
        return _close_if_new(img, img.convert(target))
    return img


def prepare_photo(data: bytes) -> tuple[bytes, str, int, int]:
    """Validate, orient, resize (max edge 2560), strip metadata, and re-encode."""
    if not data:
        raise HTTPException(status_code=400, detail=ERR_INVALID)

    img: Image.Image | None = None
    try:
        with io.BytesIO(data) as src:
            img, img_format = _open_clean(src, MAX_EDGE)

        will_resize = max(img.size) > MAX_EDGE
        img = _normalize_for_format(img, img_format, will_resize)
        img.info.clear()

        if will_resize:
            img.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)

        width, height = img.size
        with io.BytesIO() as out:
            if img_format == "JPEG":
                img.save(out, format="JPEG", quality=92, optimize=True, progressive=True)
            elif img_format == "PNG":
                img.save(out, format="PNG", compress_level=6)
            else:
                img.save(out, format="WEBP", quality=90, method=4)
            return out.getvalue(), FORMAT_EXT[img_format], width, height
    finally:
        if img is not None:
            img.close()


def thumbnail(path: Path) -> bytes:
    """Return a sanitized JPEG preview fitting within 640x480."""
    img: Image.Image | None = None
    try:
        img, _ = _open_clean(path, max(THUMB_SIZE))
        img = _close_if_new(img, _to_rgb(img))
        img.info.clear()

        if img.size[0] > THUMB_SIZE[0] or img.size[1] > THUMB_SIZE[1]:
            img.thumbnail(THUMB_SIZE, Image.Resampling.LANCZOS)

        with io.BytesIO() as out:
            img.save(out, format="JPEG", quality=82, optimize=True, progressive=True)
            return out.getvalue()
    finally:
        if img is not None:
            img.close()
