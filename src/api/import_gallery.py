"""Add a prepared set of real works to the gallery. Safe to run again: known works are skipped.

    python -m src.api.import_gallery FOLDER

FOLDER holds works.json and the photos it names.
"""
import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

from src.api.gallery_images import prepare_photo
from src.api.routes_gallery import WorkCreate
from src.config import settings
from src.db import postgres


async def add_works(pool, folder: Path) -> tuple[int, int]:
    works = json.loads((folder / "works.json").read_text("utf-8"))
    # Read and check everything first. A broken file then stops the import before the first record.
    ready = []
    for work in works:
        photos = [prepare_photo((folder / name).read_bytes()) for name in work["photos"]]
        if not photos:
            raise ValueError(f"No photos: {work['key']}")
        ready.append((f"import-{work['key']}", WorkCreate(**work["about"]), photos))
    added = 0
    for work_id, about, photos in ready:
        written = []
        try:
            async with pool.acquire() as conn, conn.transaction():
                new = await conn.fetchval("""
                    INSERT INTO gallery_works(id,place,partition_type,shape,glass_type,matting,title,object_type,
                                              is_published)
                    VALUES($1,$2,$3,$4,$5,$6,$7,$8,true) ON CONFLICT DO NOTHING RETURNING true
                """, work_id, about.place, about.partition_type, about.shape, about.glass_type, about.matting,
                    about.title, about.object_type)
                if not new:
                    continue
                for order, (data, ext, width, height) in enumerate(photos):
                    name = f"{work_id}/{uuid4().hex}.{ext}"
                    path = Path(settings.gallery_dir) / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    written.append(path)
                    path.write_bytes(data)
                    await postgres.add_gallery_photo(conn, work_id, name, sort_order=order, width=width,
                                                     height=height, size_bytes=len(data))
        except BaseException:
            for path in written:
                path.unlink(missing_ok=True)
            raise
        added += 1
    return added, len(ready) - added


async def main() -> None:
    pool = await postgres.create_pool(settings)
    try:
        added, known = await add_works(pool, Path(sys.argv[1]))
        print(f"added {added}, already there {known}")
    finally:
        await postgres.close_pool(pool)


if __name__ == "__main__":
    asyncio.run(main())
