from datetime import UTC, datetime, timedelta
from html import unescape
import re
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlparse

import pytest

from src.api import portal
from src.config import settings
from src.engine import visit_decisions


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", "k" * 40)
    monkeypatch.setattr(settings, "waha_phone", "70000000001")
    monkeypatch.setattr(settings, "timezone", "Asia/Bishkek")


def _order(**overrides):
    base = {
        "request_id": "abcd1234-5678-90ef",
        "chat_id": 42,
        "status": "new",
        "details_json": {
            "partition_type": "sliding_2",
            "shape": "Прямая",
            "width_a": 2.4,
            "height": 2.6,
            "matting": "matting_stripes",
            "rows": 1,
            "cols": 2,
            "add_handle": True,
            "handle_style": "Лофт",
            "handle_position": "Право",
        },
        "render_paths": {"0deg": "/secret/0.png", "30deg": "/secret/30.png", "photo": "/secret/photo.jpg"},
        "price": {
            "total_price": 450,
            "currency": "USD",
            "total_kgs": 39352.5,
            "usd_kgs": 87.45,
            "materials": {
                "glass_1": {"name": "Прозрачное 8 мм"},
                "frame_1": {"name": "Чёрный мат"},
            },
        },
    }
    base.update(overrides)
    return base


def _wa_links(html: str) -> list[tuple[str, str]]:
    pattern = r'<a[^>]*href="(https://wa\.me/[^"]+)"[^>]*>([^<]+)</a>'
    return [(unescape(href), unescape(label)) for href, label in re.findall(pattern, html)]


async def test_page_shows_stage_views_price_without_scripts_or_outside_files(env, monkeypatch):
    order = _order()
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    pool = AsyncMock()
    pool.fetchrow.return_value = None
    pool.fetch.return_value = []
    token = portal.order_link(order["request_id"]).split("/")[-1]

    resp = await portal.page(token, pool)
    html = resp.body.decode()
    assert resp.headers["cache-control"] == "private, no-store"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert resp.headers["x-robots-tag"] == "noindex, nofollow"
    assert resp.headers["x-content-type-options"] == "nosniff"

    assert "<script" not in html.lower()
    assert "address" not in html.lower()
    assert "secret" not in html
    assert "abcd1234-5678-90ef" not in html
    assert "Заказ abcd1234" in html

    # Only wa.me external URLs allowed
    external = re.findall(r'https?://[^\s"\')<>]+', html)
    assert external and all(url.startswith("https://wa.me/") for url in external)

    # The stage comes first, then the price, then the parameters
    assert html.index("Расчёт готов") < html.index("450 USD") < html.index("Ваша перегородка<")
    assert "aria-current=step>Расчёт<" in html
    # Only the picture in the interior. The 3D drafts are for our own checks.
    assert re.findall(r"/o/[^/]+/render/([^?\"]+)", html) == ["photo"]
    assert html.count("<img") == 1 and "Вид в интерьере" in html and "Рисуем" not in html
    assert "Закрыта" not in html and "Открыта" not in html, "one picture needs no word about its door"

    # Real specs rendered, no fake gallery when empty
    for text in ("Ширина 2.4 м · Высота 2.6 м", "Прозрачное 8 мм", "Чёрный мат", "Матовые полосы", "1 × 2", "Лофт · Право", "39 352.50 KGS"):
        assert text in html
    assert "Пример работы" not in html


async def test_inquiry_link_asks_only_and_protects_token(env, monkeypatch):
    order = _order()
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    pool = AsyncMock()
    pool.fetchrow.return_value = None
    pool.fetch.return_value = []
    token = portal.order_link(order["request_id"]).split("/")[-1]

    html = (await portal.page(token, pool)).body.decode()
    links = _wa_links(html)
    assert len(links) == 1
    href, label = links[0]
    assert label == "Спросить про замер"
    text = parse_qs(urlparse(href).query)["text"][0]
    assert "abcd1234" in text
    assert token not in href
    assert "/o/" not in href
    assert not any(word in text.lower() for word in ("подтверждаю", "согласен", "отмена"))


async def test_no_whatsapp_link_when_phone_unconfigured(env, monkeypatch):
    monkeypatch.setattr(settings, "waha_phone", "")
    order = _order()
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    pool = AsyncMock()
    pool.fetchrow.return_value = None
    pool.fetch.return_value = []
    token = portal.order_link(order["request_id"]).split("/")[-1]

    html = (await portal.page(token, pool)).body.decode()
    assert "wa.me/" not in html
    assert "WhatsApp" in html


async def test_active_visit_retains_all_controls_and_pending_address_hides_reschedule_accept(env, monkeypatch):
    now = datetime.now(UTC)
    order = _order(status="confirmed")
    visit = {
        "id": 15,
        "scheduled_time": now + timedelta(days=2),
        "status": "confirmed",
        "pending_reschedule_at": now + timedelta(days=3),
        "pending_address": None,
    }
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    pool = AsyncMock()
    pool.fetchrow.return_value = visit
    pool.fetch.return_value = []
    token = portal.order_link(order["request_id"]).split("/")[-1]

    html = (await portal.page(token, pool)).body.decode()
    links = dict((label, href) for href, label in _wa_links(html))
    assert set(links) == {
        "Принять перенос",
        "Оставить прежнее время",
        "Изменить адрес",
        "Отменить замер",
        "Задать вопрос",
    }
    assert parse_qs(urlparse(links["Принять перенос"]).query)["text"][0] == visit_decisions.acceptance(visit)
    assert parse_qs(urlparse(links["Оставить прежнее время"]).query)["text"][0] == visit_decisions.rejection(visit)
    assert parse_qs(urlparse(links["Изменить адрес"]).query)["text"][0] == "Адрес 15 "
    assert parse_qs(urlparse(links["Отменить замер"]).query)["text"][0] == visit_decisions.cancellation(visit)
    assert token not in links["Задать вопрос"]

    # When pending address exists, reschedule buttons are suppressed
    visit["pending_address"] = "Бишкек, секретная улица 99"
    html2 = (await portal.page(token, pool)).body.decode()
    assert "секретная улица 99" not in html2
    assert "Мастер проверяет новый адрес" in html2
    assert "Принять перенос" not in html2
    assert "Оставить прежнее время" not in html2
    assert "Изменить адрес" in html2
    assert "Отменить замер" in html2


async def test_escapes_dynamic_fields_and_gallery(env, monkeypatch):
    payload = '<img src=x onerror="alert(1)">'
    order = _order(
        request_id='"><script>alert(1)</script>',
        details_json={
            "partition_type": payload,
            "shape": payload,
            "width_a": 2,
            "height": 2.4,
            "matting": "matting_logo",
        },
        render_paths={"photo": "/s/0.png", payload: "/s/1.png"},
        price={
            "total_price": 100,
            "currency": payload,
            "materials": {"glass_1": {"name": payload}},
        },
    )
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    pool = AsyncMock()
    pool.fetchrow.return_value = None
    pool.fetch.return_value = [
        {
            "title": payload,
            "object_type": "Офис",
            "shape": "Прямая",
            "glass_type": "Тонированное",
            "matting": "Без матировки",
            "photo_id": 'p1" onclick="alert(2)',
            "file_path": "/internal/gallery/file.jpg",
        }
    ]
    token = portal.order_link(order["request_id"]).split("/")[-1]

    html = (await portal.page(token, pool)).body.decode()
    assert "<script>" not in html
    assert 'onerror="alert(1)"' not in html
    assert 'onclick="alert(2)"' not in html
    assert "/internal/gallery/file.jpg" not in html
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in html
    assert "&quot;&gt;&lt;scrip" in html
    assert html.count('class="mark">Пример работы') == 1
    assert "рисунок" in html.lower()
    assert html.count("<img") == 4
    assert "p1%22%20onclick%3D%22alert%282%29" in html
    with pytest.raises(portal.HTTPException):
        await portal.page("invalid-" + token, pool)


async def test_completed_visit_whatsapp_link_and_single_view(env, monkeypatch):
    now = datetime.now(UTC)
    order = _order(
        status="completed",
        render_paths={"photo": "/secret/only.jpg"},
        details_json={"partition_type": "fixed", "shape": "Прямая", "height": 2.2},
    )
    visit = {
        "id": 22,
        "scheduled_time": now - timedelta(days=1),
        "status": "completed",
        "pending_reschedule_at": None,
        "pending_address": None,
    }
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    pool = AsyncMock()
    pool.fetchrow.return_value = visit
    pool.fetch.return_value = []
    token = portal.order_link(order["request_id"]).split("/")[-1]

    html = (await portal.page(token, pool)).body.decode()
    assert html.count("<img") == 1
    assert 'type="radio"' not in html
    assert "Высота 2.2 м" in html
    assert "Заказ готов" in html and "aria-current=step>Готово<" in html
    links = _wa_links(html)
    assert len(links) == 1
    href, label = links[0]
    assert label == "Задать вопрос"
    text = parse_qs(urlparse(href).query)["text"][0]
    assert "abcd1234" in text
    assert token not in href


def _visit(status, hours, **extra):
    return {"id": 7, "status": status, "scheduled_time": datetime.now(UTC) + timedelta(hours=hours),
            "pending_reschedule_at": None, "pending_address": None, **extra}


@pytest.mark.parametrize("status, visit, title, stage", [
    ("new", None, "Расчёт готов", "Расчёт"),
    ("scheduled", _visit("scheduled", 48), "Мастер проверяет время", "Замер"),
    ("scheduled", _visit("confirmed", 48), "Мастер приедет", "Замер"),
    ("scheduled", _visit("confirmed", 48, pending_reschedule_at=datetime.now(UTC) + timedelta(hours=72)),
     "Мастер предлагает другое время", "Замер"),
    ("scheduled", _visit("confirmed", -3), "Время замера прошло", "Замер"),
    ("scheduled", _visit("completed", -30), "Замер выполнен", "Замер"),
    ("new", _visit("cancelled", 30), "Замер отменён", "Расчёт"),
    ("confirmed", _visit("completed", -30), "Заказ согласован", "Согласован"),
    ("in_progress", _visit("completed", -30), "Заказ в работе", "В работе"),
    ("completed", _visit("completed", -30), "Заказ готов", "Готово"),
    ("cancelled", None, "Заказ отменён", None),
])
async def test_client_sees_the_real_stage(env, monkeypatch, status, visit, title, stage):
    order = _order(status=status)
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    pool = AsyncMock()
    pool.fetchrow.return_value = visit
    pool.fetch.return_value = []
    token = portal.order_link(order["request_id"]).split("/")[-1]
    html = (await portal.page(token, pool)).body.decode()
    assert re.search(r"<h1[^>]*>([^<]+)", html)[1].startswith(title)
    assert re.findall(r"aria-current=step>([^<]+)<", html) == ([stage] if stage else [])


async def test_small_render_is_reduced_and_only_two_widths_are_allowed(env, monkeypatch, tmp_path):
    from io import BytesIO

    from fastapi.testclient import TestClient
    from PIL import Image

    from src.api.app import create_app
    from src.api.deps import get_pool

    source = tmp_path / "0.png"
    Image.new("RGB", (1600, 1280), "white").save(source)
    monkeypatch.setattr(settings, "renders_dir", str(tmp_path))
    order = _order(render_paths={"0deg": str(source), "photo": str(source)})
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    app = create_app()
    app.dependency_overrides[get_pool] = lambda: AsyncMock()
    client = TestClient(app)
    base = f"/o/{portal.order_link(order['request_id']).split('/')[-1]}/render"
    full, small = client.get(f"{base}/photo"), client.get(f"{base}/photo?w=320")
    assert full.content == source.read_bytes()
    assert small.headers["content-type"] == "image/webp"
    assert small.headers["cache-control"] == full.headers["cache-control"]
    assert Image.open(BytesIO(small.content)).size == (320, 256)
    assert client.get(f"{base}/photo?w=5000").status_code == 422
    assert client.get(f"{base}/0deg?w=320").status_code == 404, "a 3D draft must not open even by its address"
    assert client.get(f"{base}/photo_open?w=320").status_code == 404
    order["render_paths"]["photo_open"] = str(source)
    assert client.get(f"{base}/photo_open?w=320").status_code == 200
    order["render_paths"] |= {"photo": "/etc/hosts", "photo_open": "/etc/hosts"}
    assert client.get(f"{base}/photo?w=320").status_code == client.get(f"{base}/photo_open").status_code == 404


async def test_a_door_is_shown_closed_and_open(env, monkeypatch):
    order = _order(render_paths={"0deg": "/s/0.png", "photo_open": "/s/open.jpg", "photo": "/s/photo.jpg"})
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    pool = AsyncMock()
    pool.fetchrow.return_value, pool.fetch.return_value = None, []
    html = (await portal.page(portal.order_link(order["request_id"]).split("/")[-1], pool)).body.decode()
    assert re.findall(r"<img [^>]*/render/([a-z_]+)\?w=960", html) == ["photo", "photo_open"], "the closed one comes first"
    assert re.findall(r"<figcaption>([^<]+)</figcaption>", html) == re.findall(r"<small>([^<]+)</small>", html) == ["Закрыта", "Открыта"]
    assert 'alt="Ваша перегородка открыта. Вид в интерьере"' in html and "Пример" not in html


async def test_page_says_that_the_picture_is_being_drawn(env, monkeypatch):
    order = _order(render_paths={"0deg": "/secret/0.png"})
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    pool = AsyncMock()
    pool.fetchrow.return_value, pool.fetch.return_value = None, []
    token = portal.order_link(order["request_id"]).split("/")[-1]
    for in_queue in (True, None):
        pool.fetchval.return_value = in_queue
        html = (await portal.page(token, pool)).body.decode()
        assert ("Рисуем, как ваша перегородка будет смотреться" in html) is bool(in_queue)
        assert "<img" not in html and "/render/" not in html


async def test_page_names_the_place_of_the_door(env, monkeypatch):
    order = _order(details_json={"place": "office", "shape": "П-образная", "partition_type": "swing", "width_a": 5, "width_b": 3,
                                 "width_c": 3, "height": 2.7, "door_wall": "left", "door_section": 2, "door_width": 1.0,
                                 "pane_width": 1.0})
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    pool = AsyncMock()
    pool.fetchrow.return_value, pool.fetch.return_value = None, []
    html = (await portal.page(portal.order_link(order["request_id"]).split("/")[-1], pool)).body.decode()
    assert "<dt>Дверь</dt><dd>На левой стене, 2-я створка слева, если смотреть снаружи, ширина 1 м</dd>" in html
    assert "<dt>Створки</dt><dd>По 1 м</dd>" in html and "Открывание" not in html
    order["details_json"]["more_doors"] = ["front", "right"]
    html = (await portal.page(portal.order_link(order["request_id"]).split("/")[-1], pool)).body.decode()
    assert "ширина 1 м, ещё двери на передней стене и на правой стене</dd>" in html
    order["details_json"] = {"place": "room", "system": "framed", "shape": "Прямая", "partition_type": "sliding_2", "width_a": 2.4,
                             "height": 2.5, "slide_on_wall": True}
    html = (await portal.page(portal.order_link(order["request_id"]).split("/")[-1], pool)).body.decode()
    assert "<dt>Открывание</dt><dd>Створки едут вдоль стены перед проёмом</dd>" in html


async def test_works_follow_the_interior_picture_in_the_same_strip(env, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from PIL import Image

    from src.api.app import create_app
    from src.api.deps import get_pool

    (tmp_path / "w1").mkdir()
    Image.new("RGB", (900, 1200), "white").save(tmp_path / "w1" / "a.jpg")
    monkeypatch.setattr(settings, "gallery_dir", str(tmp_path))
    order = _order()
    monkeypatch.setattr(portal.postgres, "get_order", AsyncMock(return_value=order))
    pool = AsyncMock()
    pool.fetchrow.return_value = None
    pool.fetchval.return_value = "w1/a.jpg"
    pool.fetch.return_value = [{"title": "Офис на Чуй", "object_type": "Офис", "shape": "Прямая", "glass_type": "",
                                "matting": "", "photo_id": "p1", "file_path": "w1/a.jpg"}]
    token = portal.order_link(order["request_id"]).split("/")[-1]
    html = (await portal.page(token, pool)).body.decode()
    strip = html[html.index('class="views"'):html.index("</section>", html.index('class="views"'))]
    # The order and then the real work: one set of switches, one viewer.
    assert strip.count('type="radio"') == strip.count('class="shot') == strip.count('class="thumb"') == 2
    assert strip.index("render/photo?w=960") < strip.index("photo/p1?w=960")
    assert strip.index("render/photo?w=320") < strip.index("photo/p1?w=320")
    assert strip.count('class="mark">Пример работы') == 1 and "<figcaption>Офис на Чуй</figcaption>" in strip
    # Arrows never point outside the strip.
    assert 'for="v2"' not in strip and 'for="v-1"' not in strip
    assert "похожие работы" not in html.lower()

    app = create_app()
    app.dependency_overrides[get_pool] = lambda: pool
    client = TestClient(app)
    assert client.get(f"/o/{token}/photo/p1?w=320").headers["content-type"] == "image/webp"
    assert client.get(f"/o/{token}/photo/p1").headers["content-type"] == "image/jpeg"
