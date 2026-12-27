"""The picture queue against a real database: one owner per job, safe files, one message to the client."""
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image

from src.api import portal, routes_photo
from src.api.deps import get_pool
from src.db import postgres
from src.engine import photo_jobs

pytestmark = pytest.mark.integration
TOKEN = "t" * 40
CHAT = 996700000101


def picture(size=(1280, 1024), kind="PNG"):
    out = BytesIO()
    Image.new("RGB", size, "grey").save(out, kind)
    return out.getvalue()


@pytest.fixture
async def shop(reset_integration_db, pg_pool_integration, monkeypatch, tmp_path):
    pool = pg_pool_integration
    monkeypatch.setattr(routes_photo, "settings", SimpleNamespace(
        photo_worker_token=TOKEN, renders_dir=str(tmp_path), project_inference_url=""))
    monkeypatch.setattr(photo_jobs, "settings", SimpleNamespace(waha_send_images=True))
    await postgres.create_client(pool, CHAT, "Айгерим", "")
    app = FastAPI()
    app.include_router(routes_photo.router)
    app.dependency_overrides[get_pool] = lambda: pool

    async def order(name):
        await postgres.create_order(pool, name, CHAT, {
            "place": "bathroom", "shape": "Прямая", "partition_type": "sliding_2", "height": 2, "width_a": 1.2,
            "glass_type": "1", "frame_color": "1", "matting": "none", "object_type": "Ванная, Айгерим"},
            {"0deg": "/a.png", "30deg": "/b.png"}, {"on_request": True, "total_price": None, "currency": "USD"})
        await photo_jobs.add(pool, name)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                 headers={"Authorization": f"Bearer {TOKEN}"}) as http:
        yield SimpleNamespace(pool=pool, http=http, order=order, folder=tmp_path)


async def test_picture_reaches_the_order_and_the_client_once(shop):
    assert (await shop.http.post("/api/photo-jobs/claim")).status_code == 204
    await shop.order("one")
    task = (await shop.http.post("/api/photo-jobs/claim")).json()
    assert task["id"] == "one" and task["job"]["details"]["place"] == "bathroom" and 0 <= task["waited"] < 60
    assert "Айгерим" not in str(task) and str(CHAT) not in str(task)
    assert (await shop.http.post("/api/photo-jobs/claim")).status_code == 204

    assert (await shop.http.put("/api/photo-jobs/one/1", content=b"<html>")).status_code == 422
    assert (await shop.http.put("/api/photo-jobs/one/1", content=picture((50, 50)))).status_code == 422
    assert (await shop.http.put("/api/photo-jobs/one/1", content=picture())).status_code == 200
    assert (await shop.http.put("/api/photo-jobs/one/1", content=picture())).status_code == 409

    order = await postgres.get_order(shop.pool, "one")
    assert portal.views(order) == ["photo"]
    with Image.open(order["render_paths"]["photo"]) as saved:
        assert saved.format == "JPEG"

    sender = SimpleNamespace(send_photo=AsyncMock())
    assert await photo_jobs.send_next(shop.pool, sender)
    assert not await photo_jobs.send_next(shop.pool, sender)
    sender.send_photo.assert_awaited_once()
    assert sender.send_photo.await_args.args[1] == CHAT
    # The client may write «а на этой картинке…», so the bot has to know about it.
    assert "[Картинка: вид в интерьере]" in (await postgres.get_dialogue(shop.pool, CHAT))[-1]["text"]


async def drawn(shop, name="one", attempt=1, views=("open", "")):
    """The computer that draws takes the job and brings its pictures, the open door first."""
    await shop.http.post("/api/photo-jobs/claim")
    for view in views:
        answer = await shop.http.put(f"/api/photo-jobs/{name}/{attempt}" + (f"?view={view}" if view else ""), content=picture())
        assert answer.status_code == 200


async def said(shop):
    return [row["text"] for row in await postgres.get_dialogue(shop.pool, CHAT)]


async def test_a_door_is_shown_closed_and_open(shop):
    await shop.order("one")
    task = (await shop.http.post("/api/photo-jobs/claim")).json()
    assert task["views"] == ["closed", "open"] and "view" not in task["job"]["details"]
    assert (await shop.http.put("/api/photo-jobs/one/1?view=half", content=picture())).status_code == 422
    assert (await shop.http.put("/api/photo-jobs/one/2?view=open", content=picture())).status_code == 409
    assert (await shop.http.put("/api/photo-jobs/one/1?view=open", content=picture())).status_code == 200
    assert portal.views(await postgres.get_order(shop.pool, "one")) == [], "the closed one finishes the job"
    sender = SimpleNamespace(send_photo=AsyncMock())
    assert not await photo_jobs.send_next(shop.pool, sender)
    assert (await shop.http.put("/api/photo-jobs/one/1", content=picture())).status_code == 200
    assert (await shop.http.put("/api/photo-jobs/one/1?view=open", content=picture())).status_code == 409
    paths = (await postgres.get_order(shop.pool, "one"))["render_paths"]
    assert paths["photo"].endswith("photo_1.jpg") and paths["photo_open"].endswith("photo_1_open.jpg") and "0deg" in paths

    assert await photo_jobs.send_next(shop.pool, sender) and not await photo_jobs.send_next(shop.pool, sender)
    assert [(call.args[2], call.kwargs["caption"]) for call in sender.send_photo.await_args_list] == [
        (paths["photo"], photo_jobs.CLOSED), (paths["photo_open"], photo_jobs.OPEN)]
    closed, opened = (await said(shop))[-2:]
    assert closed.startswith("[Картинка: вид в интерьере, закрыто]") and opened.startswith("[Картинка: вид в интерьере, открыто]")


async def test_a_partition_without_a_door_has_no_views(shop):
    await shop.order("one")
    await shop.pool.execute("""UPDATE orders SET details_json = details_json || '{"partition_type": "fixed"}'""")
    assert "views" not in (await shop.http.post("/api/photo-jobs/claim")).json()
    assert await photo_jobs.add_open_view(shop.pool, await postgres.get_order(shop.pool, "one")) == ""


async def test_the_second_picture_is_not_lost_when_the_bot_restarts_or_whatsapp_fails(shop):
    await shop.order("one")
    await drawn(shop)
    names, broken = [], [RuntimeError("WAHA")] * 3

    async def send_photo(_, chat, path, caption):
        if path.endswith("_open.jpg") and broken:
            raise broken.pop()
        names.append(path.rsplit("/", 1)[1])

    async def status():
        return await shop.pool.fetchval("SELECT status FROM photo_jobs")

    async def ask():
        return await photo_jobs.add_open_view(shop.pool, await postgres.get_order(shop.pool, "one"))

    sender = SimpleNamespace(send_photo=send_photo)
    for _ in range(3):
        await photo_jobs.send_next(shop.pool, sender)
    assert names == ["photo_1.jpg"] and await status() == "sent"
    assert await ask() == "soon" and await photo_jobs.send_next(shop.pool, sender)  # «А открытой?» sends what is already drawn.
    assert names == ["photo_1.jpg", "photo_1_open.jpg"] and await ask() == "" and await status() == "sent"
    # The bot was updated between the two pictures.
    await shop.pool.execute("UPDATE photo_jobs SET status='sending', sent_pictures=1")
    await photo_jobs.resume(shop.pool)
    assert await status() == "ready" and await photo_jobs.send_next(shop.pool, sender) and names[2:] == ["photo_1_open.jpg"]
    await shop.pool.execute("UPDATE photo_jobs SET status='sending', updated_at = now() - interval '2 hours'")
    await photo_jobs.resume(shop.pool)
    assert await status() == "sending", "nobody wants a picture from yesterday"


async def test_the_first_picture_is_not_sent_again_when_the_second_fails(shop):
    await shop.order("one")
    await drawn(shop)
    names, broken = [], [RuntimeError("WAHA"), RuntimeError("WAHA"), None]

    async def send_photo(_, chat, path, caption):
        if path.endswith("_open.jpg") and (error := broken.pop(0)):
            raise error
        names.append(path.rsplit("/", 1)[1])

    sender = SimpleNamespace(send_photo=send_photo)
    assert not await photo_jobs.send_next(shop.pool, sender) and names == ["photo_1.jpg"]
    assert await shop.pool.fetchval("SELECT sent_pictures FROM photo_jobs") == 1
    assert not await photo_jobs.send_next(shop.pool, sender) and await photo_jobs.send_next(shop.pool, sender)
    assert names == ["photo_1.jpg", "photo_1_open.jpg"] and len(await said(shop)) == 2
    assert dict(await shop.pool.fetchrow("SELECT status, sent_pictures FROM photo_jobs")) == {"status": "sent", "sent_pictures": 2}
    # A new design is sent from the start.
    await photo_jobs.add(shop.pool, "one")
    assert await shop.pool.fetchval("SELECT sent_pictures FROM photo_jobs") == 0
    broken.append(None)
    await drawn(shop, attempt=2)
    assert await photo_jobs.send_next(shop.pool, sender) and names[2:] == ["photo_2.jpg", "photo_2_open.jpg"]


async def test_a_client_who_has_one_of_two_pictures_does_not_hear_that_there_is_none(shop):
    await shop.order("one")
    await drawn(shop)
    sender = SimpleNamespace(send_photo=AsyncMock(side_effect=[None] + [RuntimeError("WAHA")] * 3))
    for _ in range(4):
        await photo_jobs.send_next(shop.pool, sender)
    assert sender.send_photo.await_count == 4 and await shop.pool.fetchval("SELECT status FROM photo_jobs") == "sent"


async def test_a_design_changed_between_the_two_pictures_stops_the_second(shop):
    await shop.order("one")
    await drawn(shop)
    names = []

    async def send_photo(_, chat, path, caption):
        names.append(path.rsplit("/", 1)[1])
        await photo_jobs.add(shop.pool, "one")

    await photo_jobs.send_next(shop.pool, SimpleNamespace(send_photo=send_photo))
    assert names == ["photo_1.jpg"]
    assert dict(await shop.pool.fetchrow("SELECT status, sent_pictures FROM photo_jobs")) == {"status": "pending", "sent_pictures": 0}


async def test_an_open_picture_of_the_previous_design_goes_away(shop):
    await shop.order("one")
    await drawn(shop)
    await photo_jobs.add(shop.pool, "one")
    await drawn(shop, attempt=2, views=("",))
    order = await postgres.get_order(shop.pool, "one")
    assert portal.views(order) == ["photo"] and order["render_paths"]["photo"].endswith("photo_2.jpg")
    sender = SimpleNamespace(send_photo=AsyncMock())
    assert await photo_jobs.send_next(shop.pool, sender)
    assert sender.send_photo.await_args.kwargs["caption"] == photo_jobs.CAPTION, "nobody knows how this door stands"


async def test_the_client_asks_for_the_open_door(shop):
    async def ask():
        return await photo_jobs.add_open_view(shop.pool, await postgres.get_order(shop.pool, "one"))

    await shop.order("one")
    sender = SimpleNamespace(send_photo=AsyncMock())
    assert await ask() == "soon"
    await shop.http.post("/api/photo-jobs/claim")
    assert await ask() == "soon" and await shop.pool.fetchval("SELECT status FROM photo_jobs") == "rendering", "it is not started anew"
    assert (await shop.http.put("/api/photo-jobs/one/1", content=picture())).status_code == 200
    assert await ask() == "soon" and await photo_jobs.send_next(shop.pool, sender)
    assert await ask() == "added" and await ask() == "soon"
    await drawn(shop, attempt=2)
    assert await photo_jobs.send_next(shop.pool, sender) and sender.send_photo.await_count == 3
    assert await ask() == ""
    # Nobody draws a job that is older than a day, so it is not on its way.
    await shop.order("two")
    await shop.pool.execute("UPDATE photo_jobs SET created_at = now() - interval '2 days' WHERE request_id='two'")
    assert await photo_jobs.add_open_view(shop.pool, await postgres.get_order(shop.pool, "two")) == "added"


async def test_late_answer_of_a_replaced_worker_is_refused(shop):
    await shop.order("one")
    assert (await shop.http.post("/api/photo-jobs/claim")).json()["attempt"] == 1
    await shop.pool.execute("UPDATE photo_jobs SET updated_at = now() - interval '20 minutes'")
    assert (await shop.http.post("/api/photo-jobs/claim")).json()["attempt"] == 2
    assert (await shop.http.put("/api/photo-jobs/one/1", content=picture())).status_code == 409
    assert (await shop.http.put("/api/photo-jobs/one/2", content=picture())).status_code == 200


async def test_three_failures_stop_the_job(shop):
    await shop.order("one")
    for attempt in (1, 2, 3):
        assert (await shop.http.post("/api/photo-jobs/claim")).json()["attempt"] == attempt
        await shop.http.post(f"/api/photo-jobs/one/{attempt}/fail", json={"error": "нет памяти"})
    assert (await shop.http.post("/api/photo-jobs/claim")).status_code == 204
    assert await shop.pool.fetchval("SELECT status FROM photo_jobs") == "failed"
    assert "photo" not in (await postgres.get_order(shop.pool, "one"))["render_paths"]


async def test_closed_order_gets_its_picture_without_a_message(shop):
    await shop.order("old")
    await shop.http.post("/api/photo-jobs/claim")
    await shop.http.put("/api/photo-jobs/old/1", content=picture())
    await shop.pool.execute("UPDATE orders SET status='cancelled'")
    sender = SimpleNamespace(send_photo=AsyncMock())
    assert await photo_jobs.send_next(shop.pool, sender)
    sender.send_photo.assert_not_awaited()
    assert await shop.pool.fetchval("SELECT status FROM photo_jobs WHERE request_id='old'") == "skipped"


async def test_failed_message_is_tried_three_times(shop):
    await shop.order("one")
    await shop.http.post("/api/photo-jobs/claim")
    await shop.http.put("/api/photo-jobs/one/1", content=picture())
    sender = SimpleNamespace(send_photo=AsyncMock(side_effect=RuntimeError("WAHA")))
    for _ in range(4):
        await photo_jobs.send_next(shop.pool, sender)
    assert sender.send_photo.await_count == 3
    assert await shop.pool.fetchval("SELECT status FROM photo_jobs") == "failed"


async def test_bathroom_orders_see_bathroom_works_only(shop):
    async def work(place, kind, title):
        row = await postgres.create_gallery_work(shop.pool, kind, None, None, title, "", None, place=place)
        await shop.pool.execute("INSERT INTO gallery_photos(id, work_id, file_path, sort_order) VALUES($1,$2,$1,0)", title, row["id"])

    await work("bathroom", "swing", "душ распашной")
    await work("bathroom", "sliding_2", "душ раздвижной")
    await work("room", "sliding_2", "кухня")
    await work(None, "sliding_2", "старая")
    bath = await portal.examples(shop.pool, {"place": "bathroom", "partition_type": "sliding_2"})
    assert [row["title"] for row in bath] == ["душ раздвижной", "душ распашной"]
    room = await portal.examples(shop.pool, {"place": "room", "partition_type": "sliding_2"})
    assert {row["title"] for row in room} == {"кухня", "старая"}
    for bathroom, expected in ((True, {"душ раздвижной"}), (False, {"кухня", "старая"})):
        works = await postgres.pick_random_gallery_works(shop.pool, "sliding_2", bathroom=bathroom)
        assert {work["title"] for work in works} == expected


async def test_owners_hear_once_that_the_other_painter_took_over(shop, monkeypatch):
    monkeypatch.setattr(photo_jobs, "settings", SimpleNamespace(
        waha_send_images=True, timezone="Asia/Bishkek", manager_whatsapp_numbers_list=["996700000001", "996700000002"]))

    async def deliver(name, out):
        await shop.order(name)
        await shop.http.post("/api/photo-jobs/claim")
        answer = await shop.http.put(f"/api/photo-jobs/{name}/1", content=picture(), headers={"X-Painter-Out": out} if out else {})
        assert answer.status_code == 200
        return [row["reply_text"] for row in await shop.pool.fetch(
            "SELECT reply_text FROM outbound_events WHERE idempotency_key LIKE 'quota_painter:%' ORDER BY id")]

    assert await deliver("one", "") == []
    assert await deliver("two", "agy; DROP TABLE orders;2026-12-26T11:17Z;codex") == [], "only what our own program says"
    told = await deliver("three", "agy;2026-12-26T21:05Z;2026-12-26T11:17Z;codex")
    assert len(told) == 2 and "основной программы, agy, закончился" in told[0] and "03:05" in told[0] and "Codex" in told[0]
    assert await deliver("four", "agy;2026-12-26T21:05Z;2026-12-26T11:17Z;codex") == told
    told = await deliver("five", "agy;2026-12-26T21:05Z;2026-12-26T11:17Z;")
    assert len(told) == 4 and "обычные картинки" in told[-1]
    unknown = await deliver("eight", "codex;;2026-12-26T11:17Z;agy")
    assert len(unknown) == 6 and "обновится" not in unknown[-1]
    assert await deliver("nine", "codex;;2026-12-26T11:17Z;agy") == unknown
    told = unknown
    assert await deliver("six", "agy;2026-12-26T21:05Z;2026-12-26T11:17Z;codex") == told
    # Trouble with the message is no trouble for the picture.
    monkeypatch.setattr(photo_jobs, "tell_owners_who_paints", AsyncMock(side_effect=RuntimeError("any")))
    assert await deliver("seven", "agy;;2026-12-26T11:17Z;codex") == told
    assert await shop.pool.fetchval("SELECT count(*) FROM photo_jobs WHERE status='ready'") == 9
