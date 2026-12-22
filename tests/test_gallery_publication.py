"""Integration tests for owner gallery publication flow. No external sends or network."""
from uuid import uuid4

import httpx
import pytest

from src.api import portal
from src.api.app import create_app
from src.api.auth import create_access_token
from src.config import settings
from src.db import postgres
from tests.test_gallery_api import PNG_1x1

OWNER, MASTER = "70000000001", "70000000002"
WORKS = "/api/gallery/works"
PARAMS = {"partition_type": "sliding_2", "shape": "Прямая"}
PNG_FILES = [("files", ("first.png", PNG_1x1, "image/png")), ("files", ("second.png", PNG_1x1, "image/png"))]


def auth(phone: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + create_access_token({"sub": phone})}


@pytest.fixture
async def gallery_client(reset_integration_db, pg_pool_integration, tmp_path, monkeypatch):
    pool = pg_pool_integration
    cfg = {"waha_url": "http://invalid.test", "owner_numbers": OWNER, "timezone": "Asia/Bishkek",
           "manager_whatsapp_numbers": f"{OWNER},{MASTER}", "jwt_secret": "t" * 40,
           "gallery_dir": str(tmp_path), "mini_app_url": ""}
    for key, value in cfg.items():
        monkeypatch.setattr(settings, key, value)
    for phone in (OWNER, MASTER):
        await postgres.upsert_manager(pool, phone)
    app = create_app()
    app.state.pg_pool = pool
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client, pool, tmp_path


@pytest.mark.integration
async def test_gallery_draft_cover_publish_and_unpublish(gallery_client):
    client, pool, tmp_path = gallery_client
    owner, master = auth(OWNER), auth(MASTER)
    assert (await client.get(WORKS, headers=master)).status_code == 403
    assert (await client.post(WORKS, headers=master, json=PARAMS)).status_code == 403
    assert (await client.post(WORKS, headers=owner, json={**PARAMS, "is_published": True})).status_code == 409

    note = "PRIVATE_NOTE_99"
    created = await client.post(WORKS, headers=owner, json={**PARAMS, "object_type": "Офис", "matting": "matting_stripes", "title": "MainWork", "notes": note})
    assert created.status_code == 200, created.text
    work_url = f"{WORKS}/{created.json()['id']}"

    assert (await client.get(WORKS, params={"published_only": True}, headers=owner)).json()["items"] == []
    assert await portal.examples(pool, PARAMS) == []
    assert (await client.patch(work_url, headers=owner, json={"is_published": True})).status_code == 409

    uploaded = await client.post(f"{work_url}/photos", headers=owner, files=PNG_FILES)
    assert uploaded.status_code == 200, uploaded.text
    p1, p2 = uploaded.json()["items"]
    assert (tmp_path / p1["file_path"]).is_file() and (tmp_path / p2["file_path"]).is_file()

    preview_url = f"/api/gallery/photos/{p1['id']}?preview=true"
    assert (await client.get(preview_url)).status_code == 401
    assert (await client.get(preview_url, headers=master)).status_code == 403
    preview = await client.get(preview_url, headers=owner)
    assert preview.status_code == 200 and preview.headers["content-type"] == "image/jpeg"
    assert "no-store" in preview.headers["cache-control"] and preview.content.startswith(b"\xff\xd8")

    cover = await client.post(f"{work_url}/cover", headers=owner, json={"photo_id": p2["id"]})
    assert cover.status_code == 200 and cover.json()["cover_id"] == p2["id"]
    assert (await client.patch(work_url, headers=owner, json={"is_published": True})).status_code == 200

    req_id = uuid4().hex
    try:
        await postgres.create_client(pool, 88, "Тест", "")
        await postgres.create_order(pool, req_id, 88, PARAMS, {}, {"total_price": 1000, "currency": "USD"})
        link = portal.order_link(req_id)
        assert [r["photo_id"] for r in await portal.examples(pool, PARAMS)] == [p2["id"]]

        page = await client.get(link)
        assert page.status_code == 200
        assert f"{link}/photo/{p2['id']}" in page.text
        assert f"{link}/photo/{p1['id']}" not in page.text and note not in page.text

        assert "Матовые полосы" in page.text and "matting_stripes" not in page.text
        cover_resp = await client.get(f"{link}/photo/{p2['id']}")
        assert cover_resp.status_code == 200 and cover_resp.content.startswith(b"\x89PNG")
        assert (await client.get(f"{link}/photo/{p1['id']}")).status_code == 404

        assert (await client.post(f"{work_url}/cover", headers=owner, json={"photo_id": p1["id"]})).status_code == 200
        assert (await client.get(f"{link}/photo/{p2['id']}")).status_code == 404
        assert (await client.get(f"{link}/photo/{p1['id']}")).status_code == 200
        assert (await client.patch(work_url, headers=owner, json={"is_published": False})).status_code == 200
        assert (await client.get(f"{link}/photo/{p1['id']}")).status_code == 404
        assert await portal.examples(pool, PARAMS) == []
    finally:
        await pool.execute("DELETE FROM orders WHERE request_id=$1", req_id)


@pytest.mark.integration
async def test_gallery_cross_work_cover_wrong_type_and_last_photo_draft(gallery_client):
    client, pool, tmp_path = gallery_client
    owner, master = auth(OWNER), auth(MASTER)
    w1 = (await client.post(WORKS, headers=owner, json={**PARAMS, "title": "MatchWork"})).json()["id"]
    w2 = (await client.post(WORKS, headers=owner, json={"partition_type": "fixed", "title": "WRONG_TYPE_MARK"})).json()["id"]
    p1 = (await client.post(f"{WORKS}/{w1}/photos", headers=owner, files=PNG_FILES[:1])).json()["items"][0]
    p2 = (await client.post(f"{WORKS}/{w2}/photos", headers=owner, files=PNG_FILES[1:])).json()["items"][0]

    assert (await client.post(f"{WORKS}/{w1}/cover", headers=master, json={"photo_id": p1["id"]})).status_code == 403
    assert (await client.post(f"{WORKS}/{w1}/cover", headers=owner, json={"photo_id": p2["id"]})).status_code == 404
    assert (await client.patch(f"{WORKS}/{w1}", headers=owner, json={"is_published": True})).status_code == 200
    assert (await client.patch(f"{WORKS}/{w2}", headers=owner, json={"is_published": True})).status_code == 200

    req_id = uuid4().hex
    try:
        await postgres.create_client(pool, 89, "Тест", "")
        await postgres.create_order(pool, req_id, 89, PARAMS, {}, {"total_price": 1000, "currency": "USD"})
        link = portal.order_link(req_id)
        assert [r["photo_id"] for r in await portal.examples(pool, PARAMS)] == [p1["id"]]
        page = await client.get(link)
        assert page.status_code == 200 and f"{link}/photo/{p1['id']}" in page.text
        assert f"{link}/photo/{p2['id']}" not in page.text and "WRONG_TYPE_MARK" not in page.text
        assert (await client.get(f"{link}/photo/{p2['id']}")).status_code == 404

        assert (await client.delete(f"/api/gallery/photos/{p1['id']}", headers=owner)).status_code == 200
        assert not (tmp_path / p1["file_path"]).exists()
        after = (await client.get(f"{WORKS}/{w1}", headers=owner)).json()
        assert after["is_published"] is False and after["photos"] == []
        assert (await client.get(f"{link}/photo/{p1['id']}")).status_code == 404
        assert await portal.examples(pool, PARAMS) == []
    finally:
        await pool.execute("DELETE FROM orders WHERE request_id=$1", req_id)
