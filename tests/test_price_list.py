"""The price list of the cabinet against a real database: what the owner changes there is what the bot offers, counts and draws."""
import httpx
import pytest

from src.api.app import create_app
from src.api.auth import require_auth
from src.api.deps import get_pool
from src.config import settings
from src.db import postgres
from src.engine.pricing_cache import pricing_cache

pytestmark = pytest.mark.integration
URL = "/api/pricing"
SLIDING = {"kind": "base_sliding2_standard", "height": 2, "width_a": 3}


@pytest.fixture
async def cabinet(pg_pool_integration, monkeypatch):
    pool = pg_pool_integration

    async def clean():
        await pool.execute("DELETE FROM price_history")
        await pool.execute("DELETE FROM prices")
        await pool.execute("DELETE FROM material_history")
        await pool.execute("DELETE FROM materials")
        await postgres.seed_default_prices(pool)
        await postgres.seed_default_materials(pool)
        await pool.execute("UPDATE business_policy SET usd_kgs=NULL")
        await pricing_cache.reload(pool)

    monkeypatch.setattr(settings, "waha_url", "http://waha")
    app = create_app()
    app.dependency_overrides[require_auth] = lambda: {"role": "master"}
    app.dependency_overrides[get_pool] = lambda: pool
    await clean()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        client.pool = pool
        yield client
    await clean()


async def ask(cabinet, method, path, status=200, **body):
    answer = await cabinet.request(method, f"{URL}{path}", json=body or None)
    assert answer.status_code == status, answer.text
    return answer.json()


async def listed(cabinet):
    return {row["id"]: row for row in (await ask(cabinet, "GET", "/prices"))["items"]}


async def catalog(cabinet):
    await pricing_cache.reload(cabinet.pool)
    return pricing_cache.catalog_text()


async def test_hinged_partition_gets_a_rate_and_is_counted(cabinet):
    row = (await listed(cabinet))["rate_framed_swing"]
    assert row["look"] == {"group": "framed", "opening": "swing"}
    order = {"kind": row["id"], "height": 2.5, "width_a": 2}
    waiting = await ask(cabinet, "POST", "/preview", **order)
    assert waiting["total_price"] is None and "Распашная дверь" in waiting["reason"]
    await ask(cabinet, "PATCH", f"/prices/{row['id']}", amount=170, expected_version=row["updated_at"])
    ready = await ask(cabinet, "POST", "/preview", **order)
    assert ready["total_price"] == 850 and ready["product"] == "Распашная дверь" and ready["reason"] is None
    assert ready["lines"] == [{"name": "5 м² по 170 $", "amount": 850}]
    assert '"Распашная дверь" — 170 USD/м²' in await catalog(cabinet)


async def test_own_kind_from_the_first_word_to_the_sum(cabinet):
    made = await ask(cabinet, "POST", "/products", name="  Угловая   с двумя дверями ", group="shower", opening="sliding",
                     form="corner_entry", amount=210.5, unit="sqm", note=" стекло 8 мм ")
    assert (made["name"], float(made["amount"]), made["metadata"]["note"]) == ("Угловая с двумя дверями", 210.5, "стекло 8 мм")
    assert made["look"] == {"group": "shower", "opening": "sliding", "form": "corner_entry"}
    text = await catalog(cabinet)
    assert f"kind={made['id']}" in text and "210.5 USD/м²" in text and "8 мм" not in text, "a note is for the owner only"
    price = await ask(cabinet, "POST", "/preview", kind=made["id"], height=2, width_a=1, width_b=1)
    assert price["total_price"] == 842 and price["product"] == "Угловая с двумя дверями"

    row = await ask(cabinet, "PATCH", f"/products/{made['id']}", name="Угловая, две двери", form=None, unit="piece")
    assert row["look"] == {"group": "shower", "opening": "sliding"} and row["metadata"]["note"] == "стекло 8 мм"
    assert (await ask(cabinet, "POST", "/preview", kind=made["id"], height=2, width_a=1))["total_price"] == 210.5
    history = (await ask(cabinet, "GET", "/history"))["items"]
    assert [(one["name"], one["old_amount"], one["new_amount"]) for one in history] == [("Угловая, две двери", None, 210.5)]


async def test_list_of_kinds_and_wrong_looks(cabinet):
    lists = await ask(cabinet, "GET", "/kinds")
    assert {"framed", "glass", "shower"} == lists.keys()
    assert "swing" in {one["id"] for one in lists["framed"]["openings"]}
    for wrong in ({"group": "x", "opening": "swing"}, {"group": "framed", "opening": "x"},
                  {"group": "shower", "opening": "swing", "form": "corner_entry"}, {"group": "framed", "opening": "swing", "form": "on_bath"}):
        assert "Выберите" in (await ask(cabinet, "POST", "/products", 422, name="Нет", **wrong))["detail"]
    await ask(cabinet, "POST", "/products", 422, name="   ", group="framed", opening="swing")
    await ask(cabinet, "PATCH", "/products/base_fixed_standard", 404, name="Другое")
    assert not [row for row in (await listed(cabinet)).values() if row["category"] == "product"]


async def test_order_of_the_list_equal_names_and_return(cabinet):
    names = ["Ниша", "Угловая", "Без двери, матовая", "Шторка на ванну"]
    rows = [await ask(cabinet, "POST", "/products", name=name, group="shower", opening="fixed") for name in names]
    assert [row["name"] for row in (await listed(cabinet)).values() if row["category"] == "product"] == names
    assert "уже есть" in (await ask(cabinet, "POST", "/products", 409, name="УГЛОВАЯ", group="shower", opening="swing"))["detail"]
    assert "уже есть" in (await ask(cabinet, "POST", "/products", 409, name="без двери", group="framed", opening="fixed"))["detail"]
    await ask(cabinet, "POST", "/products", name="Угловая", group="glass", opening="swing")
    await ask(cabinet, "POST", f"/prices/{rows[1]['id']}/active", is_active=False)
    assert "можно вернуть" in (await ask(cabinet, "POST", "/products", 409, name="Угловая", group="shower", opening="swing"))["detail"]
    assert (await listed(cabinet))[rows[1]["id"]]["is_active"] is False
    assert (await ask(cabinet, "POST", f"/prices/{rows[1]['id']}/active", is_active=True))["is_active"] is True


async def test_standard_rows_matting_and_services_can_be_switched_off(cabinet):
    service = await ask(cabinet, "POST", "/prices", name=" Доставка ", amount=20, unit="order")
    assert service["name"] == "Доставка"
    for key in ("base_sliding2_standard", "addon_matting_solid", service["id"]):
        await ask(cabinet, "POST", f"/prices/{key}/active", is_active=False)
        assert (await listed(cabinet))[key]["is_active"] is False
    text = await catalog(cabinet)
    assert "matting_solid" not in text and "Доставка" not in text and "Сейчас не делаем" in text
    assert "выключено" in (await ask(cabinet, "POST", "/preview", 422, **SLIDING))["detail"]
    for key in ("addon_handle", "mod_volume_discount", "glass_framed_2", "nothing"):
        await ask(cabinet, "POST", f"/prices/{key}/active", 404, is_active=False)
    renamed = await ask(cabinet, "PATCH", f"/services/{service['id']}", name="Доставка по городу", is_active=True)
    assert renamed["name"] == "Доставка по городу" and "Доставка по городу" in await catalog(cabinet)


async def test_price_goes_back_to_the_master(cabinet):
    row = (await listed(cabinet))["glass_framed_4"]
    fluted = {**SLIDING, "glass_type": "4"}
    assert (await ask(cabinet, "POST", "/preview", **fluted))["total_price"] == 1020
    row = await ask(cabinet, "PATCH", "/prices/glass_framed_4", unset=True, expected_version=row["updated_at"])
    assert row["metadata"]["unset"] is True
    asked = await ask(cabinet, "POST", "/preview", **fluted)
    assert asked["on_request"] and "Не указана доплата за стекло" in asked["reason"]
    zero = await ask(cabinet, "PATCH", "/prices/glass_framed_4", amount=0, expected_version=row["updated_at"])
    assert "unset" not in zero["metadata"]
    assert (await ask(cabinet, "POST", "/preview", **fluted))["total_price"] == 900
    await ask(cabinet, "PATCH", "/prices/addon_matting_solid", 422, unset=True)


async def test_threshold_of_the_discount(cabinet):
    big = {**SLIDING, "height": 3, "width_a": 4}
    assert (await ask(cabinet, "POST", "/preview", **big))["total_price"] == 1692
    row = await ask(cabinet, "PATCH", "/prices/mod_volume_discount", threshold_sqm=15)
    assert row["metadata"]["threshold_sqm"] == 15 and "больше 15 м²" in await catalog(cabinet)
    assert (await ask(cabinet, "POST", "/preview", **big))["total_price"] == 1800
    await ask(cabinet, "PATCH", "/prices/base_fixed_standard", 422, threshold_sqm=5)
    await ask(cabinet, "PATCH", "/prices/mod_volume_discount", 422, threshold_sqm=0)


async def test_two_owners_at_once(cabinet):
    row = (await listed(cabinet))["base_fixed_standard"]
    await ask(cabinet, "PATCH", f"/prices/{row['id']}", amount=140, expected_version=row["updated_at"])
    await ask(cabinet, "PATCH", f"/prices/{row['id']}", 409, amount=135, expected_version=row["updated_at"])


async def test_sum_typed_for_the_old_unit_is_refused(cabinet):
    kind = await ask(cabinet, "POST", "/products", name="Под ключ", group="framed", opening="swing", amount=200)
    lift = await ask(cabinet, "POST", "/prices", name="Подъём", amount=30, unit="sqm", mode="ask")
    await ask(cabinet, "PATCH", f"/products/{kind['id']}", unit="piece")
    await ask(cabinet, "PATCH", f"/services/{lift['id']}", unit="order")
    for row in (kind, lift):
        await ask(cabinet, "PATCH", f"/prices/{row['id']}", 409, amount=210, expected_version=row["updated_at"])
    row = (await listed(cabinet))[kind["id"]]
    await ask(cabinet, "PATCH", f"/products/{kind['id']}", note="петли")  # A note is no reason to refuse.
    await ask(cabinet, "PATCH", f"/prices/{kind['id']}", amount=900, expected_version=row["updated_at"])


async def test_service_repeated_after_a_lost_answer_is_not_counted_twice(cabinet):
    await ask(cabinet, "POST", "/prices", name="Монтаж", amount=100, unit="order", mode="always")
    await ask(cabinet, "POST", "/prices", 409, name="монтаж", amount=100, unit="order", mode="always")
    assert (await ask(cabinet, "POST", "/preview", kind="base_sliding2_standard", height=2, width_a=1))["total_price"] == 400


async def test_preview_counts_by_the_row_that_the_client_gets(cabinet):
    await ask(cabinet, "POST", "/products", name="Вдоль стены", group="framed", opening="sliding", form="on_wall", amount=200)
    asked = {"kind": "base_sliding2_standard", "height": 2, "width_a": 2}
    wall = await ask(cabinet, "POST", "/preview", **asked, form="on_wall")
    assert (wall["product"], wall["total_price"]) == ("Вдоль стены", 800)
    inside = await ask(cabinet, "POST", "/preview", **asked)
    assert (inside["product"], inside["total_price"]) == ("Раздвижная, 2 створки", 600)
    # An own kind is chosen by its name, although the standard row says more exactly how it opens.
    loft = await ask(cabinet, "POST", "/products", name="Лофт с доводчиком", group="framed", opening="sliding", amount=300)
    for form in ("straight", "on_wall"):
        named = await ask(cabinet, "POST", "/preview", **{**asked, "kind": loft["id"]}, form=form)
        assert (named["product"], named["total_price"]) == ("Лофт с доводчиком", 1200)
    unpriced = await ask(cabinet, "POST", "/products", name="Лофт на заказ", group="framed", opening="sliding")
    named = await ask(cabinet, "POST", "/preview", **{**asked, "kind": unpriced["id"]})
    assert (named["product"], named["total_price"]) == ("Лофт на заказ", None)
    # Two equal looks: the client chooses by name, so the chosen row counts.
    await ask(cabinet, "POST", "/products", name="Лофт премиум", group="framed", opening="sliding_2", amount=210)
    assert (await ask(cabinet, "POST", "/preview", **asked))["total_price"] == 600


async def test_new_matte_glass_is_offered_counted_and_drawn(cabinet):
    colour = [0.93, 0.94, 0.95, 0.9]
    made = await ask(cabinet, "POST", "/materials", kind="glass", name="Сатин белый", color=colour, look="matte", framed=18)
    assert made["look"] == "matte" and made["_restored"] is False
    code = made["id"].removeprefix("glass_")
    text = await catalog(cabinet)
    assert f'{code} — "Сатин белый" (матовое целиком; в профиле: доплата 18 USD/м²; душевые и цельное стекло: цену мастер' in text
    price = await ask(cabinet, "POST", "/preview", **SLIDING, glass_type=code, matting="matting_solid")
    assert price["total_price"] == 6 * 168, "matte glass is not frosted once more"
    drawn = pricing_cache.snapshot([made["id"]])[made["id"]]
    assert drawn["look"] == "matte" and drawn["color"] == colour

    assert "уже есть" in (await ask(cabinet, "POST", "/materials", 409, kind="glass", name="сатин БЕЛЫЙ", color=colour))["detail"]
    await ask(cabinet, "POST", f"/materials/{made['id']}/active", is_active=False)
    assert "Сатин" not in await catalog(cabinet)
    back = await ask(cabinet, "POST", "/materials", kind="glass", name="Сатин белый", color=[.1, .2, .3, .9], look="clear", framed=25)
    assert (back["_restored"], back["id"], back["look"], back["color"]) == (True, made["id"], "clear", [.1, .2, .3, .9])
    assert (await ask(cabinet, "POST", "/preview", **SLIDING, glass_type=code))["total_price"] == 6 * 175
    history = [(one["old_amount"], one["new_amount"]) for one in (await ask(cabinet, "GET", "/history"))["items"]]
    assert history == [(18, 25), (None, 18)]


async def test_renamed_colour_reaches_the_price_rows_the_gallery_and_the_history(cabinet):
    await cabinet.pool.execute("""INSERT INTO gallery_works(id,title,partition_type,shape,glass_type)
                                  VALUES('name-check','Проверка названия','fixed','Прямая','Серое')""")
    try:
        row = await ask(cabinet, "PATCH", "/materials/glass_2", name="Графит дымчатый")
        assert row["look"] == "clear"
        prices = await listed(cabinet)
        assert prices["glass_framed_2"]["name"] == "Графит дымчатый, в профиле"
        assert await cabinet.pool.fetchval("SELECT glass_type FROM gallery_works WHERE title='Проверка названия'") == "Графит дымчатый"
        change = await cabinet.pool.fetchrow("SELECT action, payload FROM material_history WHERE material_id='glass_2'")
        assert change["action"] == "edited" and "Графит дымчатый" in str(change["payload"]) and "Серое" in str(change["payload"])
        assert "«тёмное»" in await catalog(cabinet), "the usual words still lead to this glass"
        await ask(cabinet, "PATCH", "/materials/glass_2", 409, name="Бронза")
    finally:
        await cabinet.pool.execute("DELETE FROM gallery_works WHERE title='Проверка названия'")


async def test_preview_takes_every_matting_and_says_what_is_wrong(cabinet):
    rates = {key: float(row["amount"]) for key, row in (await listed(cabinet)).items()}
    for name in ("matting_solid", "matting_stripes", "matting_band", "matting_lines", "matting_logo"):
        price = await ask(cabinet, "POST", "/preview", **SLIDING, matting=name)
        assert price["total_price"] == 6 * (150 + rates[f"addon_{name}"]), name
    assert "нет в наличии" in (await ask(cabinet, "POST", "/preview", 422, **SLIDING, glass_type="нет"))["detail"]
    await ask(cabinet, "POST", "/preview", 422, kind="glass_framed_2", height=2, width_a=2)
    await ask(cabinet, "POST", "/preview", 422, **{**SLIDING, "height": 0})


async def test_kind_without_a_drawing_goes_to_the_master(cabinet):
    row = await ask(cabinet, "POST", "/products", name="Зеркало в раме", group="glass", opening="other", amount=90)
    price = await ask(cabinet, "POST", "/preview", kind=row["id"], height=2, width_a=1)
    assert price["total_price"] is None and "считает мастер" in price["reason"]
