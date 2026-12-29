"""Design projects follow the price list: own glasses and colours, their names, looks and today's prices. No database, all examples are invented."""
import hashlib
import json
import re
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from src.config import settings
from src.db import postgres
from src.engine.pricing_cache import DEFAULT_MATERIALS, DEFAULT_PRICES, PricingCache, material_prices, pricing_cache
from src.projects import ask, drawing, materials, reader, sheets, store, talk, worker
from src.projects.estimate import OffSale, price_item, price_project
from src.projects.pdf import build, facts
from src.projects.spec import Item

GRAPHITE, MOSS = "ab12cd34", "0f0f0f0f"
DOOR = {"kind": "door", "name": "Лофт-дверь", "walls": [{"side": "front", "tiers": [
    {"height": 2000, "leaves": [{"width": 1000, "opens": "swing_left", "cols": [40, 440, 40, 440, 40], "rows": [40, 1920, 40]}]}]}]}


def door(panes=None, **extra) -> dict:
    raw = {**deepcopy(DOOR), **extra}
    raw["walls"][0]["tiers"][0]["leaves"][0]["panes"] = panes or {}
    return raw


@pytest.fixture
async def shop(monkeypatch):
    """The price list of the owner with a colour and a glass of his own. ``read()`` is what the program does before it answers."""
    goods, prices = deepcopy(DEFAULT_MATERIALS), deepcopy(DEFAULT_PRICES)

    def add(kind, code, name, color, look, **price):
        goods[f"{kind}_{code}"] = {"id": f"{kind}_{code}", "kind": kind, "name": name, "color": color, "roughness": None, "metadata": {"look": look}}
        prices.update({row["id"]: row for row in material_prices(goods[f"{kind}_{code}"], **price)})

    add("frame", GRAPHITE, "Графит", [0.2, 0.22, 0.25, 1.0], "matte", percent=10)
    add("glass", MOSS, "Мох", [0.4, 0.6, 0.4, 0.3], "fluted", framed=30, frameless=30)
    monkeypatch.setattr(postgres, "get_prices", AsyncMock(side_effect=lambda _pool: list(deepcopy(prices).values())))

    async def rows(_pool, include_inactive=False):
        return [row for row in deepcopy(goods).values() if include_inactive or row.get("is_active", True)]

    monkeypatch.setattr(postgres, "get_materials", rows)
    monkeypatch.setattr(postgres, "get_types", AsyncMock(side_effect=lambda _pool: list(PricingCache().types.values())))
    for name in ("_prices", "_published", "_own", "_types", "_materials"):  # Put back after the test.
        monkeypatch.setattr(pricing_cache, name, getattr(pricing_cache, name))
    monkeypatch.setattr(materials._every, "_materials", deepcopy(DEFAULT_MATERIALS))
    await materials.reload(None)
    return SimpleNamespace(goods=goods, prices=prices, read=lambda: materials.reload(None))


async def test_own_colour_and_glass_are_priced_named_and_drawn(shop, tmp_path):
    (item,), wrong = ask.checked([door({"1-2": MOSS}, frame=GRAPHITE)])
    assert not wrong
    line = price_item(item, pricing_cache)
    assert line["rates"][1] == ("Стекло «Мох», 50 % стекла", Decimal("15.00")) and line["one"] == Decimal("363.00")  # 2 м² × (150 + 15) + 10 %
    assert dict(facts(item))["Стекло"] == "Мох, прозрачное" and dict(facts(item))["Профиль"] == "Графит"
    build(str(tmp_path / "a.pdf"), "Дом", "", "", [item], price_project([item], pricing_cache), {}, [])
    words = " ".join(text for page in sheets.texts(tmp_path / "a.pdf") for _, _, text in page)
    assert "«Графит», +10" in words and "«Мох»" in words


async def test_names_that_the_model_writes_become_codes_and_strange_words_stop(shop):
    (item,), _ = ask.checked([door({"1-1": "matte", "1-2": "мох"}, glass="Рифлёное", frame="графит")])
    assert (item.glass, item.frame, item.leaves[0].panes) == ("4", GRAPHITE, {"1-1": "matte", "1-2": MOSS})
    good, wrong = ask.checked([door({"1-1": "как у Анны"}, frame="9")])
    assert not good and "стекла «как у Анны» нет в прайсе" in wrong[0] and "цвета профиля «9» нет в прайсе" in wrong[0]


async def test_old_projects_open_and_a_new_name_reaches_them(shop):
    for glass in ("1", "2", "3", "4", "matte", "panel"):
        for frame in "12345":
            assert price_item(Item.model_validate(door(glass=glass, frame=frame)), pricing_cache)["total"] > 0
    shop.goods["frame_5"]["name"] = "Латунь"
    await shop.read()
    assert dict(facts(Item.model_validate(door(frame="5"))))["Профиль"] == "Латунь"


async def test_what_went_off_sale_is_said_and_not_counted(shop):
    saved = Item.model_validate(door({"1-1": "3"}, frame=GRAPHITE))
    before = store.picture_key(store.picture_job(saved))
    shop.goods[f"frame_{GRAPHITE}"]["is_active"] = shop.goods["glass_3"]["is_active"] = False
    await shop.read()
    with pytest.raises(OffSale, match="стекла «Бронза» и профиля «Графит» сейчас нет в продаже"):
        price_item(saved, pricing_cache)
    assert talk.price(saved, pricing_cache) == "без цены: стекла «Бронза» и профиля «Графит» сейчас нет в продаже"
    assert store.picture_key(store.picture_job(saved)) == before, "the picture that is there stays right"
    project = {"items": [{"number": 1, "item": saved.model_dump()}], "doubts": [], "next_number": 2}
    # The width of the saved one can be corrected. A new one, or another colour that is gone, cannot be written down.
    done = talk.apply(project, {"items": [{"number": 1, "item": door({"1-1": "3"}, frame=GRAPHITE, count=2)}, {"number": None, "item": door(frame=GRAPHITE)}]}, pricing_cache)
    assert [entry["item"]["count"] for entry in done["items"]] == [2] and "цвета профиля «ab12cd34» нет в прайсе" in done["wrong"][0]
    done = talk.apply(project, {"items": [{"number": 1, "item": door(frame="4")}]}, pricing_cache)
    assert "профиль Графит → Бронза" in done["lines"][0] and done["lines"][0].endswith("цена теперь 312,00 $")
    prompt = talk._prompt(project, [], [], {"text": "что с ценой?"}, "", False, "", 0, pricing_cache)
    assert "У №1 нет цены: стекла «Бронза» и профиля «Графит»" in prompt and f'"{GRAPHITE}" «' not in prompt


async def test_finish_that_the_owner_switched_off_does_not_become_free(shop):
    shop.prices["addon_matting_solid"]["is_active"] = shop.prices["addon_complex_pattern"]["is_active"] = False
    await shop.read()
    with pytest.raises(OffSale, match="сплошной матировки и сложного рисунка вставок"):
        price_item(Item.model_validate(door(glass="matte", pattern=True)), pricing_cache)


async def test_model_chooses_from_the_list_of_today(shop):
    group = {"place": "зал", "look_for": "дверь", "sheets": ["a001"], "pictures": []}
    shop.goods["frame_5"]["is_active"] = False
    await shop.read()
    for prompt in (reader._read_prompt(group, []), reader._check_prompt(group, []), ask.form()):
        assert f'"{GRAPHITE}" «Графит»' in prompt and f'"{MOSS}" «Мох» (рифлёное)' in prompt and '"4" «Рифлёное»,' in prompt
        assert "Золото" not in prompt and '"matte" матовое' in prompt and "возьми самое похожее" in prompt and not re.search(r"<[A-Z]+>", prompt)


def _old_key(item: Item) -> str:
    """How the key was made until 28.12.2026."""
    job = {"details": {"place": "room", "plan": item.plan()}, "materials": {}}
    return hashlib.sha256(json.dumps([store.DRAWING, job], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:40]


async def test_picture_carries_the_materials_and_old_pictures_stay(shop):
    item = Item.model_validate(door({"1-1": "matte", "1-2": "3"}, glass="matte", frame="4"))
    job = store.picture_job(item)
    assert set(job["materials"]) == {"glass_1", "glass_3", "frame_4"} and job["materials"] == pricing_cache.snapshot(job["materials"])
    assert job["details"]["looks"] == {"glass_1": "clear", "glass_3": "clear", "frame_4": "metal"}
    assert store.picture_key(job) == _old_key(item)
    bronze = shop.goods["frame_4"]
    bronze.update(name="Тёмная бронза", color=[128 / 255, 82 / 255, 46 / 255, 1.0])  # Another name, and the same colour out of a colour picker.
    await shop.read()
    assert store.picture_key(store.picture_job(item)) == _old_key(item)
    keys = {_old_key(item)}
    for change in ({"color": [0.3, 0.2, 0.1, 1.0]}, {"metadata": {"look": "matte"}}):
        bronze.update(change)
        await shop.read()
        keys.add(store.picture_key(store.picture_job(item)))
    assert len(keys) == 3, "a changed colour or surface gives a new picture"


async def test_drawing_has_the_colours_and_ribs_of_the_price_list(shop, monkeypatch, tmp_path):
    assert drawing.paper("frame", GRAPHITE).rgb() == pytest.approx((0.28, 0.298, 0.325))
    before = drawing.paper("glass", "2").rgb()
    shop.goods["glass_2"]["color"] = [0.1, 0.1, 0.4, 0.35]
    await shop.read()
    assert drawing.paper("glass", "2").rgb() != before
    ribs = []
    monkeypatch.setattr(drawing, "_hatch", lambda *args: ribs.append(args))
    item = Item.model_validate(door({"1-2": MOSS}))
    build(str(tmp_path / "a.pdf"), "Дом", "", "", [item], price_project([item], pricing_cache), {}, [])
    assert len(ribs) == 1


# The worker

@pytest.fixture
def desk(shop, monkeypatch, tmp_path):
    """The worker without a database: one project, its pictures are ready."""
    monkeypatch.setattr(settings, "projects_dir", str(tmp_path))
    Image.new("RGB", (90, 70), "grey").save(tmp_path / "a.jpg")
    project = {"id": 1, "chat_id": 5, "title": "", "items": [], "doubts": [], "next_number": 9}
    sender = SimpleNamespace(send_document=AsyncMock(), send_photo=AsyncMock(), send_chat_action=AsyncMock())
    said, notes = [], []
    monkeypatch.setattr(worker, "say", AsyncMock(side_effect=lambda _pool, _sender, _project, text, _key: said.append(text)))
    monkeypatch.setattr(worker, "build", lambda *args: notes.append(args[7]))
    monkeypatch.setattr(worker, "get_policy", AsyncMock(return_value={"usd_kgs": 87}))
    for name in ("keep_state", "say", "order_picture", "add_task", "save_items"):
        monkeypatch.setattr(store, name, AsyncMock())
    monkeypatch.setattr(store, "pictures", AsyncMock(side_effect=lambda _pool, keys: {key: {"status": "ready", "path": str(tmp_path / "a.jpg")} for key in keys}))
    for name in ("files", "rules", "talk"):
        monkeypatch.setattr(store, name, AsyncMock(return_value=[]))
    monkeypatch.setattr(store, "locked", AsyncMock(return_value=project))
    monkeypatch.setattr(worker, "_status", AsyncMock(return_value=""))

    @asynccontextmanager
    async def opened():
        yield SimpleNamespace(transaction=opened)

    pool = SimpleNamespace(fetchval=AsyncMock(return_value=None), acquire=opened)

    async def run(kind, *items, **payload):
        project["items"] = [{"number": number, "item": Item.model_validate(raw).model_dump()} for number, raw in enumerate(items, 1)]
        task = {"id": 7, "payload": payload, "state": {"added": [1], "same": []}, "created_at": datetime.now(UTC) - timedelta(hours=9)}
        if kind == "report":
            return await worker.report(pool, sender, task, project, {"items": [1], "doubts": []}, None)
        return await worker.KINDS[kind](pool, sender, task, project)

    return SimpleNamespace(run=run, sender=sender, said=said, notes=notes, shop=shop)


async def test_price_changed_a_second_ago_is_in_every_answer(desk, monkeypatch):
    """The cabinet is another process: nobody tells the worker that its prices are old."""
    monkeypatch.setattr(ask, "ask", AsyncMock(return_value={"reply": "Да.", "items": [{"number": None, "item": door()}]}))
    rate = desk.shop.prices["project_swing"]
    for number, (kind, payload, words) in enumerate((
            ("report", {}, lambda: desk.said[0]), ("talk", {"text": "добавь дверь"}, lambda: desk.said[-1]),
            ("show", {"numbers": [1]}, lambda: desk.sender.send_photo.await_args.kwargs["caption"]),
            ("document", {}, lambda: desk.sender.send_document.await_args.args[3]))):
        rate["amount"] = 200 + number
        await desk.run(kind, door(), **payload)
        assert f"{2 * (200 + number)},00 $" in words(), kind


async def test_document_says_what_the_sum_does_not_hold(desk):
    await desk.run("document", door())
    assert desk.notes[-1][1] == "Ручка входит в цену. Доставка и установка в смету не входят."
    service = {"category": "service", "currency": "USD", "amount": 20}
    desk.shop.prices.update({
        "service_a": {**service, "id": "service_a", "name": "Упаковка", "metadata": {"unit": "order", "mode": "always"}},
        "service_b": {**service, "id": "service_b", "name": "Доставка", "metadata": {"unit": "order", "mode": "always"}},
        "service_c": {**service, "id": "service_c", "name": "Вывоз мусора", "metadata": {"unit": "order", "mode": "asked"}},
        "service_d": {**service, "id": "service_d", "name": "Подъём", "is_active": False, "metadata": {"unit": "order", "mode": "always"}}})
    desk.shop.prices["addon_handle"]["amount"] = 15
    await desk.run("document", door())
    assert desk.notes[-1][1] == "Доставка, установка, ручка и упаковка в смету не входят."
    assert "300,00 $" in desk.sender.send_document.await_args.args[3], "the sum is the same"


async def test_position_with_a_material_off_sale_is_named_in_the_estimate(desk):
    desk.shop.goods["frame_5"]["is_active"] = False
    await desk.run("document", door(), door(frame="5", mark="П-2"))
    reason = "№2 Лофт-дверь, П-2, профиля «Золото» сейчас нет в продаже"
    assert f"Без цены, в сумму не вошли: {reason}." in desk.notes[-1]
    caption = desk.sender.send_document.await_args.args[3]
    assert "1 изделие, всего 300,00 $" in caption and reason in caption
    await desk.run("document", door(frame="5", mark="П-2"))
    assert desk.said[-1].startswith("Смету собрать не из чего") and "профиля «Золото» сейчас нет в продаже" in desk.said[-1]
