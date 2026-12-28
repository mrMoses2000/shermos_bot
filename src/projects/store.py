"""Projects in the database."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from src.config import settings
from src.engine.pricing_cache import PricingCache
from src.projects.materials import card
from src.projects.spec import SPECIAL, Item

ACTIVE_HOURS = 12  # After that the chat of the master is an ordinary one again. The project stays.
DRAWING = 4  # Raise it when layout.py or scene.py draws the same partition differently. Then old pictures are drawn anew.
MAX_ATTEMPTS = 3


def folder(project_id: int) -> Path:
    path = Path(settings.projects_dir).resolve() / str(int(project_id))
    path.mkdir(parents=True, exist_ok=True)
    return path


def pictures_folder() -> Path:
    return Path(settings.projects_dir).resolve() / "pictures"


def is_staff(chat_id: int) -> bool:
    """Projects are for the masters. A client never gets a word of them, whatever is in the database."""
    return str(chat_id) in settings.manager_whatsapp_numbers_list


async def open_project(pool, chat_id: int, active: bool = True) -> dict | None:
    row = await pool.fetchrow(
        "SELECT * FROM projects WHERE chat_id=$1 AND status='open'"
        + (f" AND in_mode AND updated_at > now() - interval '{ACTIVE_HOURS} hours'" if active else ""), chat_id)
    return dict(row) if row else None


async def get(pool, project_id: int) -> dict:
    return dict(await pool.fetchrow("SELECT * FROM projects WHERE id=$1", project_id))


async def locked(conn, project_id: int) -> dict:
    """The newest state, inside a transaction: reading and talking change the same list."""
    return dict(await conn.fetchrow("SELECT * FROM projects WHERE id=$1 FOR UPDATE", project_id))


async def start(pool, chat_id: int) -> dict:
    return dict(await pool.fetchrow("""
        INSERT INTO projects (chat_id) VALUES ($1)
        ON CONFLICT (chat_id) WHERE status='open' DO UPDATE SET in_mode=true, updated_at=now() RETURNING *""", chat_id))


async def close(pool, project_id: int) -> None:
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("UPDATE projects SET status='closed', updated_at=now() WHERE id=$1", project_id)
        await conn.execute("""UPDATE project_tasks SET status='done', error='closed', payload=payload - 'document', updated_at=now()
                              WHERE project_id=$1 AND status='pending'""", project_id)


async def leave(pool, project_id: int) -> None:
    await pool.execute("UPDATE projects SET in_mode=false, updated_at=now() WHERE id=$1", project_id)


async def go_on_anyway(pool, project_id: int) -> bool:
    """The master decided to spend the reserve that is kept for clients."""
    return bool(await pool.fetchval("""
        WITH freed AS (UPDATE project_tasks SET payload = payload || '{"anyway": true}', state = state - 'told_limit', run_after=now(), updated_at=now()
                       WHERE project_id=$1 AND status='pending' AND state ? 'told_limit' RETURNING id)
        SELECT count(*) > 0 FROM freed""", project_id))


async def touch(pool, project_id: int) -> None:
    await pool.execute("UPDATE projects SET updated_at=now() WHERE id=$1", project_id)


async def say(pool, project_id: int, role: str, text: str) -> None:
    await pool.execute("INSERT INTO project_messages (project_id, role, text) VALUES ($1, $2, $3)", project_id, role, text[:4000])


async def talk(pool, project_id: int, limit: int = 14) -> list[dict]:
    rows = await pool.fetch(
        "SELECT role, text FROM project_messages WHERE project_id=$1 ORDER BY id DESC LIMIT $2", project_id, limit)
    return [dict(row) for row in reversed(rows)]


async def add_file(pool, project_id: int, kind: str, name: str, title: str = "", pages: int | None = None) -> None:
    await pool.execute("""INSERT INTO project_files (project_id, kind, name, title, pages)
                          VALUES ($1, $2, $3, $4, $5) ON CONFLICT DO NOTHING""", project_id, kind, name, title[:200], pages)


async def files(pool, project_id: int, kind: str = "pdf") -> list[dict]:
    return [dict(row) for row in await pool.fetch(
        "SELECT * FROM project_files WHERE project_id=$1 AND kind=$2 ORDER BY id", project_id, kind)]


async def add_task(pool, project_id: int, kind: str, payload: dict | None = None, delay: float = 0) -> int | None:
    """None: the same ``key`` has been here already."""
    return await pool.fetchval("""
        INSERT INTO project_tasks (project_id, kind, payload, run_after)
        VALUES ($1, $2, $3, now() + $4 * interval '1 second') ON CONFLICT DO NOTHING RETURNING id""", project_id, kind, payload or {}, float(delay))


async def has_task(pool, project_id: int, *kinds: str) -> bool:
    return bool(await pool.fetchval("""SELECT true FROM project_tasks WHERE project_id=$1 AND kind = ANY($2::text[])
                                       AND status IN ('pending', 'running') LIMIT 1""", project_id, list(kinds)))


async def take_task(pool, long: bool) -> dict | None:
    """One task at a time per project and lane: a talk must not wait for an hour of reading."""
    row = await pool.fetchrow("""
        UPDATE project_tasks SET status='running', attempts=attempts+1, updated_at=now()
        WHERE id = (SELECT t.id FROM project_tasks t WHERE t.run_after <= now() AND t.status='pending'
                      AND (t.kind = 'read') = $1
                      AND NOT EXISTS (SELECT FROM project_tasks o WHERE o.project_id=t.project_id AND o.status='running'
                                      AND (o.kind = 'read') = $1)
                      -- Corrections are applied in the order in which they were written.
                      AND NOT (t.kind='talk' AND EXISTS (SELECT FROM project_tasks o WHERE o.project_id=t.project_id AND o.kind='talk'
                                                         AND o.id < t.id AND o.status IN ('pending', 'running')))
                    ORDER BY t.kind IN ('show', 'document'), t.run_after, t.id LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING *""", long)
    return dict(row) if row else None


async def read_again(pool, project_id: int, name: str) -> bool:
    """Wake the reading of this file that has failed. It goes on where it stopped."""
    return bool(await pool.fetchval("""
        UPDATE project_tasks SET status='pending', attempts=0, error=NULL, run_after=now(), updated_at=now(),
               state = state - 'told_away' - 'told_limit'
        WHERE id = (SELECT id FROM project_tasks WHERE project_id=$1 AND kind='read' AND status='failed' AND state->'files' ? $2
                    ORDER BY id DESC LIMIT 1) RETURNING true""", project_id, name))


async def keep_state(pool, task_id: int, state: dict) -> None:
    await pool.execute("UPDATE project_tasks SET state=$2, updated_at=now() WHERE id=$1", task_id, state)


async def went_on(pool, task_id: int, state: dict) -> bool:
    """A long task got further, so earlier failures do not count any more. False: the project was closed."""
    return bool(await pool.fetchval("""
        WITH task AS (UPDATE project_tasks SET state=$2, attempts=1, updated_at=now() WHERE id=$1 RETURNING project_id)
        UPDATE projects SET updated_at=now() FROM task WHERE projects.id=task.project_id RETURNING projects.status='open'""", task_id, state))


async def finish(pool, task_id: int, error: str | None = None) -> None:
    # The address and the key of a file open it for anybody, so they do not stay, whatever became of the file.
    await pool.execute("UPDATE project_tasks SET status=$2, error=$3, payload=payload - 'document', updated_at=now() WHERE id=$1",
                       task_id, "failed" if error else "done", (error or "")[:500] or None)


async def later(pool, task_id: int, seconds: float, counted: bool = False) -> None:
    await pool.execute("""UPDATE project_tasks SET status='pending', run_after=now() + $2 * interval '1 second',
                          attempts=attempts - $3, updated_at=now() WHERE id=$1""", task_id, float(seconds), 0 if counted else 1)


async def recover(pool, long: bool) -> None:
    """A lane runs one task at a time. At its start and after a failure of the lane itself nothing in it is running."""
    await pool.execute("""UPDATE project_tasks SET status='pending', updated_at=now()
                          WHERE status='running' AND (kind = 'read') = $1""", long)


async def save_items(pool, project_id: int, items: list[dict], next_number: int, doubts: list | None = None) -> None:
    await pool.execute("""UPDATE projects SET items=$2, next_number=$3, doubts=coalesce($4, doubts), updated_at=now()
                          WHERE id=$1""", project_id, items, next_number, doubts)


def positions(project: dict) -> list[tuple[int, Item]]:
    return [(entry["number"], Item.model_validate(entry["item"])) for entry in project["items"]]


async def rules(pool) -> list[dict]:
    return [dict(row) for row in await pool.fetch("SELECT id, text FROM project_rules WHERE is_active ORDER BY id LIMIT 40")]


async def add_rule(pool, text: str, chat_id: int) -> int:
    return await pool.fetchval("INSERT INTO project_rules (text, created_by) VALUES ($1, $2) RETURNING id", text, chat_id)


async def forget_rule(pool, rule_id: int) -> str | None:
    return await pool.fetchval("UPDATE project_rules SET is_active=false WHERE id=$1 AND is_active RETURNING text", rule_id)


# Pictures

def picture_job(item: Item) -> dict:
    """Only geometry and materials go to the drawing computer: no names, places or marks of the project."""
    glasses = {"1" if kind in SPECIAL else kind for kind in (item.glass, *item.cells())}  # Frosted glass is clear glass with a layer.
    used = {f"glass_{code}": card("glass", code) for code in sorted(glasses)} | {f"frame_{item.frame}": card("frame", item.frame)}
    return {"details": {"place": "bathroom" if item.kind in ("shower", "screen") else "room", "plan": item.plan(),
                        "looks": {key: row["look"] for key, row in used.items()}},
            "materials": used}


def _seen(row: dict) -> list:
    """What a picture shows of a material: not its name, and no colour that is finer than a colour picker."""
    return [[round(part, 2) for part in row["color"][:3]], row["look"]]


_FIRST = {key: _seen(row) for key, row in PricingCache().snapshot(PricingCache().materials).items()}


def picture_key(job: dict) -> str:
    """Materials of the first catalogue are left out: pictures from before 28.12.2026 were drawn with them and stay."""
    own = {key: seen for key, row in job["materials"].items() if (seen := _seen(row)) != _FIRST.get(key)}
    shape = {key: value for key, value in job["details"].items() if key != "looks"}
    return hashlib.sha256(json.dumps([DRAWING, {"details": shape, "materials": own}], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:40]


async def order_picture(pool, item: Item) -> str:
    """Ask for the picture unless it exists. A failed one is tried anew."""
    job = picture_job(item)
    key = picture_key(job)
    await pool.execute("""
        INSERT INTO project_pictures (key, job) VALUES ($1, $2)
        ON CONFLICT (key) DO UPDATE SET status='pending', attempts=0, error=NULL, created_at=now(), updated_at=now()
        WHERE project_pictures.status='failed'""", key, job)
    return key


async def pictures(pool, keys: list[str]) -> dict[str, dict]:
    return {row["key"]: dict(row) for row in await pool.fetch(
        "SELECT key, status, path FROM project_pictures WHERE key = ANY($1::text[])", keys)}


async def claim_picture(pool) -> dict | None:
    # The drawing computer went away during the last attempt. Whoever waits for the picture has to know.
    await pool.execute("""UPDATE project_pictures SET status='failed', error='no answer', updated_at=now()
        WHERE status='rendering' AND attempts >= $1 AND updated_at < now() - interval '15 minutes'""", MAX_ATTEMPTS)
    row = await pool.fetchrow("""
        UPDATE project_pictures SET status='rendering', attempts=attempts+1, updated_at=now()
        WHERE key = (SELECT key FROM project_pictures WHERE attempts < $1
                       AND (status='pending' OR (status='rendering' AND updated_at < now() - interval '15 minutes'))
                     ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING key, attempts, job""", MAX_ATTEMPTS)
    return {"id": f"plan-{row['key']}", "attempt": row["attempts"], "job": row["job"]} if row else None


async def picture_is_current(pool, key: str, attempt: int) -> bool:
    return bool(await pool.fetchval(
        "SELECT true FROM project_pictures WHERE key=$1 AND attempts=$2 AND status='rendering'", key, attempt))


async def picture_done(pool, key: str, attempt: int, path: str) -> bool:
    return bool(await pool.fetchval("""UPDATE project_pictures SET status='ready', path=$3, error=NULL, updated_at=now()
        WHERE key=$1 AND attempts=$2 AND status='rendering' RETURNING true""", key, attempt, path))


async def picture_failed(pool, key: str, attempt: int, error: str) -> None:
    await pool.execute("""UPDATE project_pictures SET status=CASE WHEN attempts >= $4 THEN 'failed' ELSE 'pending' END,
        error=$3, updated_at=now() WHERE key=$1 AND attempts=$2 AND status='rendering'""", key, attempt, error[:500], MAX_ATTEMPTS)
