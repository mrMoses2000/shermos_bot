"""Unit tests for pure Pillow gallery image sanitization helpers."""

import io

import pytest
from fastapi import HTTPException
from PIL import ExifTags, Image, PngImagePlugin

import src.api.gallery_images as gallery_images
from src.api.gallery_images import MAX_EDGE, THUMB_SIZE, prepare_photo, thumbnail


def _encode(img: Image.Image, fmt: str, **kwargs) -> bytes:
    with io.BytesIO() as buf:
        img.save(buf, format=fmt, **kwargs)
        return buf.getvalue()


def _make_exif(orientation: int | None = None, artist: str | None = None, with_gps: bool = False) -> Image.Exif:
    exif = Image.Exif()
    if orientation is not None:
        exif[ExifTags.Base.Orientation] = orientation
    if artist is not None:
        exif[ExifTags.Base.Artist] = artist
    if with_gps:
        gps_ifd = {
            1: "N",
            2: (42.0, 52.0, 28.0),
            3: "E",
            4: (74.0, 34.0, 11.0),
        }
        exif[ExifTags.Base.GPSInfo] = gps_ifd
    return exif


def _two_tone_image(size: tuple[int, int] = (200, 100)) -> Image.Image:
    img = Image.new("RGB", size, (0, 0, 255))
    top_half = Image.new("RGB", (size[0], size[1] // 2), (255, 0, 0))
    img.paste(top_half, (0, 0))
    return img


@pytest.mark.parametrize(
    ("fmt", "expected_ext", "mode"),
    [
        ("JPEG", "jpg", "RGB"),
        ("PNG", "png", "RGBA"),
        ("WEBP", "webp", "RGBA"),
    ],
)
def test_prepare_photo_preserves_format_and_small_size(fmt: str, expected_ext: str, mode: str):
    raw = _encode(Image.new(mode, (320, 240), (10, 120, 200)), fmt)
    data, ext, w, h = prepare_photo(raw)

    assert ext == expected_ext
    assert (w, h) == (320, 240)
    with Image.open(io.BytesIO(data)) as out:
        assert out.format == fmt
        assert out.size == (320, 240)


def test_prepare_photo_downscales_only_above_max_edge():
    landscape = _encode(Image.new("RGB", (3200, 1600), (40, 80, 120)), "JPEG")
    data, ext, w, h = prepare_photo(landscape)
    assert ext == "jpg"
    assert (w, h) == (MAX_EDGE, 1280)
    with Image.open(io.BytesIO(data)) as out:
        assert out.size == (MAX_EDGE, 1280)

    portrait = _encode(Image.new("RGB", (1500, 3000), (40, 80, 120)), "PNG")
    _, ext, w, h = prepare_photo(portrait)
    assert ext == "png"
    assert (w, h) == (1280, MAX_EDGE)

    exact = _encode(Image.new("RGB", (MAX_EDGE, 1000), (40, 80, 120)), "JPEG")
    _, _, w, h = prepare_photo(exact)
    assert (w, h) == (MAX_EDGE, 1000)


def test_prepare_photo_applies_exif_orientation_and_strips_metadata_jpeg():
    img = _two_tone_image((200, 100))
    exif = _make_exif(orientation=6, artist="SECRET-ARTIST", with_gps=True)
    raw = _encode(img, "JPEG", exif=exif.tobytes(), comment=b"SECRET-COMMENT")

    data, ext, w, h = prepare_photo(raw)
    assert ext == "jpg"
    assert (w, h) == (100, 200)
    assert b"SECRET-ARTIST" not in data
    assert b"SECRET-COMMENT" not in data

    with Image.open(io.BytesIO(data)) as out:
        assert len(out.getexif()) == 0
        # Orientation 6 rotates top (red) to right side
        right_pixel = out.getpixel((80, 100))
        left_pixel = out.getpixel((20, 100))
        assert right_pixel[0] > 200 and right_pixel[2] < 60
        assert left_pixel[2] > 200 and left_pixel[0] < 60


def test_prepare_photo_strips_png_text_and_exif_keeps_alpha():
    img = Image.new("RGBA", (64, 64), (10, 20, 30, 128))
    pnginfo = PngImagePlugin.PngInfo()
    pnginfo.add_text("Author", "SECRET-PNG-AUTHOR")
    pnginfo.add_text("GPS", "42.8746,74.5698")
    exif = _make_exif(artist="SECRET-PNG-EXIF", with_gps=True)
    raw = _encode(img, "PNG", pnginfo=pnginfo, exif=exif.tobytes())

    data, ext, w, h = prepare_photo(raw)
    assert ext == "png"
    assert (w, h) == (64, 64)
    assert b"SECRET-PNG-AUTHOR" not in data
    assert b"42.8746,74.5698" not in data
    assert b"SECRET-PNG-EXIF" not in data

    with Image.open(io.BytesIO(data)) as out:
        assert out.mode == "RGBA"
        assert out.getpixel((0, 0))[3] == 128
        assert len(out.getexif()) == 0
        assert "Author" not in out.info
        assert "GPS" not in out.info


def test_prepare_photo_strips_webp_exif_and_xmp():
    img = _two_tone_image((120, 60))
    exif = _make_exif(orientation=6, artist="SECRET-WEBP-ARTIST", with_gps=True)
    xmp = b"<x:xmpmeta>SECRET-XMP</x:xmpmeta>"
    raw = _encode(img, "WEBP", exif=exif.tobytes(), xmp=xmp)

    data, ext, w, h = prepare_photo(raw)
    assert ext == "webp"
    assert (w, h) == (60, 120)
    assert b"SECRET-WEBP-ARTIST" not in data
    assert b"SECRET-XMP" not in data

    with Image.open(io.BytesIO(data)) as out:
        assert len(out.getexif()) == 0


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"not an image",
        _encode(Image.new("RGB", (10, 10)), "GIF"),
    ],
)
def test_prepare_photo_rejects_invalid_and_unsupported_formats(payload: bytes):
    with pytest.raises(HTTPException) as exc:
        prepare_photo(payload)
    assert exc.value.status_code == 400
    assert exc.value.detail == "Неподдерживаемый формат"


def test_prepare_photo_rejects_decompression_bomb_exception(monkeypatch):
    def fake_open(*args, **kwargs):
        raise Image.DecompressionBombError("too big")

    monkeypatch.setattr(gallery_images.Image, "open", fake_open)
    with pytest.raises(HTTPException) as exc:
        prepare_photo(b"dummy")
    assert exc.value.status_code == 400
    assert "decompression bomb" in exc.value.detail


def test_prepare_photo_rejects_above_max_pixels(monkeypatch):
    monkeypatch.setattr(gallery_images, "MAX_PIXELS", 100)
    raw = _encode(Image.new("RGB", (20, 20)), "PNG")
    with pytest.raises(HTTPException) as exc:
        prepare_photo(raw)
    assert exc.value.status_code == 400
    assert "decompression bomb" in exc.value.detail


@pytest.mark.parametrize("fmt", ["PNG", "WEBP"])
def test_prepare_photo_rejects_animated_images(fmt: str):
    f1 = Image.new("RGBA", (32, 32), (255, 0, 0, 255))
    f2 = Image.new("RGBA", (32, 32), (0, 255, 0, 255))
    with io.BytesIO() as buf:
        f1.save(buf, format=fmt, save_all=True, append_images=[f2], duration=100, loop=0)
        raw = buf.getvalue()

    with pytest.raises(HTTPException) as exc:
        prepare_photo(raw)
    assert exc.value.status_code == 400
    assert "Анимированные" in exc.value.detail


def test_thumbnail_generates_small_jpeg_within_bounds(tmp_path):
    exif = _make_exif(orientation=6, artist="SECRET-THUMB", with_gps=True)
    src = tmp_path / "source.jpg"
    src.write_bytes(_encode(_two_tone_image((1600, 800)), "JPEG", exif=exif.tobytes()))

    thumb_bytes = thumbnail(src)
    assert b"SECRET-THUMB" not in thumb_bytes

    with Image.open(io.BytesIO(thumb_bytes)) as out:
        assert out.format == "JPEG"
        assert out.size[0] <= THUMB_SIZE[0]
        assert out.size[1] <= THUMB_SIZE[1]
        assert out.size == (240, 480)
        assert len(out.getexif()) == 0


def test_thumbnail_composites_alpha_and_does_not_upscale(tmp_path):
    src = tmp_path / "small.png"
    src.write_bytes(_encode(Image.new("RGBA", (120, 80), (0, 0, 0, 0)), "PNG"))

    thumb_bytes = thumbnail(src)
    with Image.open(io.BytesIO(thumb_bytes)) as out:
        assert out.format == "JPEG"
        assert out.size == (120, 80)
        r, g, b = out.getpixel((60, 40))
        assert r > 245 and g > 245 and b > 245


def test_thumbnail_rejects_invalid_file(tmp_path):
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"corrupt data")

    with pytest.raises(HTTPException) as exc:
        thumbnail(bad)
    assert exc.value.status_code == 400
    assert exc.value.detail == "Неподдерживаемый формат"
