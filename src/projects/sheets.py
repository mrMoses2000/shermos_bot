"""Pages of a project file: text with positions and pictures. A PDF comes from outside, so it is opened in a child process."""
from __future__ import annotations

import json
import re
import resource
import subprocess
import sys
from collections import Counter
from pathlib import Path

MAX_PAGES = 400
SECONDS = 240
_MEMORY = 1_500_000_000


def _limit() -> None:
    try:
        resource.setrlimit(resource.RLIMIT_AS, (_MEMORY, _MEMORY))
    except (ValueError, OSError):  # macOS does not allow it.
        pass


def _child(*args, seconds: float = SECONDS) -> str:
    done = subprocess.run([sys.executable, "-m", "src.projects.sheets", *map(str, args)], capture_output=True, text=True,
                          timeout=seconds, preexec_fn=_limit, cwd=Path(__file__).resolve().parents[2],
                          env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"})  # No passwords.
    if done.returncode:
        raise ValueError((done.stderr or "").strip().splitlines()[-1][:200] if done.stderr else "PDF")
    return done.stdout


def texts(path: Path) -> list[list]:
    """Per page: rows [x, y, text], thousandths of the page from the upper left corner."""
    return json.loads(_child("text", path))


def pictures(path: Path, folder: Path, pages: list[int], width: int, tiles: bool = False) -> None:
    """Save NNN.jpg, with ``tiles`` also four overlapping parts NNN-1.jpg … NNN-4.jpg of twice the scale."""
    folder.mkdir(parents=True, exist_ok=True)
    _child("draw", path, folder, width, int(tiles), ",".join(map(str, pages)))


def _text(path: str) -> None:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(path)
    if len(pdf) > MAX_PAGES:
        raise ValueError(f"too many pages: {len(pdf)}")
    out = []
    for number in range(len(pdf)):
        page = pdf[number]
        width, height = page.get_size()
        layer, rows = page.get_textpage(), []
        for index in range(min(layer.count_rects(), 6000)):
            left, bottom, right, top = layer.get_rect(index)
            text = layer.get_text_bounded(left, bottom, right, top).strip()
            if text:
                rows.append([round((left + right) / 2 / width * 1000), round((height - (top + bottom) / 2) / height * 1000), text[:120]])
        out.append(rows)
        layer.close()
        page.close()
    json.dump(out, sys.stdout, ensure_ascii=False)


def _draw(path: str, folder: str, width: str, tiles: str, pages: str) -> None:
    import pypdfium2 as pdfium

    pdf, width = pdfium.PdfDocument(path), int(width)
    for number in map(int, pages.split(",")):
        page = pdf[number - 1]
        wide, high = page.get_size()
        scale = min(width / wide * (2 if tiles == "1" else 1), 8, (40_000_000 / (wide * high)) ** 0.5)  # Some pages are very long.
        image = page.render(scale=scale).to_pil().convert("RGB")
        if tiles == "1":
            w, h = image.size
            for index, (x, y) in enumerate(((0, 0), (.45, 0), (0, .45), (.45, .45)), 1):
                part = image.crop((round(w * x), round(h * y), round(w * (x + .55)), round(h * (y + .55))))
                part.save(Path(folder, f"{number:03d}-{index}.jpg"), "JPEG", quality=85)
            image = image.resize((w // 2, h // 2))
        image.save(Path(folder, f"{number:03d}.jpg"), "JPEG", quality=85)
        page.close()


def lines(rows: list[list]) -> list[list]:
    """Words of one line together: most drawing programs write every word on its own."""
    out: list[list] = []
    for x, y, text in rows:
        last = out[-1] if out else None
        joined = last and abs(last[1] - y) <= 9 and -4 <= x - last[3] <= 34 and re.search(r"[^\W\d]", last[2] + text)
        if joined:
            last[2], last[3] = f"{last[2]} {text}", x
        else:
            out.append([x, y, text, x])
    return [[x, y, re.sub(r"\s+([.,:;])", r"\1", text)] for x, y, text, _ in out]


def titles(pages: list[list]) -> list[str]:
    """What a page says in words, without the stamp that is on most pages."""
    words = [[text for _, _, text in lines(rows) if re.search(r"[^\W\d]{3}", text)] for rows in pages]
    common = Counter(text for page in words for text in set(page))
    often = max(4, len(pages) * 0.3)
    return ["; ".join(dict.fromkeys(text for text in page if common[text] < often))[:900] for page in words]


def numbers(rows: list[list]) -> list[list]:
    """Sizes on the sheet with their places. «3 900» and «3900» are the same size."""
    out = []
    for x, y, text in rows:
        for found in re.findall(r"(?<![\d.,])\d{1,2} \d{3}(?!\d)|\d+(?:[.,]\d+)?", text):
            value = found.replace(" ", "").replace(",", ".")
            if 15 <= float(value) <= 20000:
                out.append([x, y, round(float(value))])
    return out


if __name__ == "__main__":
    {"text": _text, "draw": _draw}[sys.argv[1]](*sys.argv[2:])
