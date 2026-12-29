"""The price list of the cabinet against a real database: what the owner changes there is what the bot offers, counts and draws."""
import asyncio

import httpx
import pytest

from src.api.app import create_app
from src.api.auth import require_auth
from src.api.deps import get_pool
from src.config import settings
from src.engine.pricing_cache import pricing_cache
from tests.price_list import reset

pytestmark = pytest.mark.integration
URL = "/api/pricing"
SLIDING = {"kind": "base_sliding2_standard", "height": 2, "width_a": 3}


@pytest.fixture
async def cabinet(pg_pool_integration, monkeypatch):
    pool = pg_pool_integration

    async def clean():
        await reset(pool)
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


async def types(cabinet):
    return {row["id"]: row for row in (await ask(cabinet, "GET", "/types"))["items"]}


async def add(cabinet, name, group, opening, *steps, status=200, **more):
    return await ask(cabinet, "POST", "/types", status, name=name, group=group, opening=opening, steps=list(steps),
                     **{"measure": "none", **more})


async def change(cabinet, item, status=200, **more):
    """What the form sends: the whole type with the version that the owner has seen."""
    body = {**{key: item[key] for key in ("name", "measure", "note", "steps", "own")}, **item["look"], "expected_version": item["updated_at"]}
    body.pop("group")
    return await ask(cabinet, "PUT", f"/types/{item['id']}", status, **{**body, **more})


async def catalog(cabinet):
    await pricing_cache.reload(cabinet.pool)
    return pricing_cache.catalog_text()


async def test_hinged_partition_gets_a_rate_and_is_counted(cabinet):
    row = (await types(cabinet))["rate_framed_swing"]
    assert row["look"] == {"group": "framed", "opening": "swing"} and row["steps"] == []
    order = {"kind": row["id"], "height": 2.5, "width_a": 2}
    waiting = await ask(cabinet, "POST", "/preview", **order)
    assert waiting["total_price"] is None and "Распашная дверь" in waiting["reason"]
    row = await change(cabinet, row, steps=[{"per_sqm": 170}])
    ready = await ask(cabinet, "POST", "/preview", **order)
    assert ready["total_price"] == 850 and ready["product"] == "Распашная дверь" and ready["reason"] is None
    assert ready["lines"] == [{"name": "5 м² по 170 $", "amount": 850}] and ready["ladder"] == "170 $ за м²"
    assert '"Распашная дверь" — 170 USD за м²' in await catalog(cabinet)

    # One price up to 3 m², above it the same price and a sum for every metre more.
    await change(cabinet, row, measure="area", steps=[{"per_item": 400, "per_sqm": 130, "sqm_included": 3}, {"up_to": 3, "per_item": 400}])
    big = await ask(cabinet, "POST", "/preview", **order)
    assert big["lines"] == [{"name": "изделие", "amount": 400}, {"name": "2 м² сверх 3 м² по 130 $", "amount": 260}] and big["total_price"] == 660
    assert (await ask(cabinet, "POST", "/preview", **{**order, "width_a": 1.2}))["total_price"] == 400
    assert big["ladder"] == "площадь до 3 м²: 400 $ за изделие; больше: 400 $ за изделие и 130 $ за каждый м² сверх 3 м²"


async def test_own_type_from_the_first_word_to_the_sum(cabinet):
    made = await add(cabinet, "  Угловая   с двумя дверями ", "shower", "sliding", {"up_to": 1.2, "per_item": 350}, {"up_to": 1, "per_item": 310.5},
                     form="corner_entry", measure="side", note=" стекло 8 мм ")
    assert (made["name"], made["note"], made["look"]) == ("Угловая с двумя дверями", "стекло 8 мм",
                                                          {"group": "shower", "opening": "sliding", "form": "corner_entry"})
    assert [(one["up_to"], one["per_item"]) for one in made["steps"]] == [(1, 310.5), (1.2, 350)], "in the order of sizes"
    text = await catalog(cabinet)
    assert f"kind={made['id']}" in text and "большая сторона до 1 м: 310,5 USD за изделие; до 1,2 м: 350 USD" in text
    assert "8 мм" not in text, "a note is for the owner only"
    order = {"kind": made["id"], "height": 2, "width_a": 1, "width_b": 1}
    assert [(await ask(cabinet, "POST", "/preview", **{**order, "width_b": side}))["total_price"] for side in (1, 1.1, 1.3)] == [310.5, 350, None]

    await ask(cabinet, "POST", "/types/rate_shower_sliding/active", is_active=False)  # It is the general one for any form.
    row = await change(cabinet, made, name="Угловая, две двери", form=None, measure="none", steps=[{"per_item": 210.5}])
    assert row["look"] == {"group": "shower", "opening": "sliding"} and row["note"] == "стекло 8 мм"
    assert (await ask(cabinet, "POST", "/preview", kind=made["id"], height=2, width_a=1))["total_price"] == 210.5
    history = (await ask(cabinet, "GET", "/history"))["items"]
    assert [(one["name"], one["old_steps"], one["new_steps"], one["can_restore"]) for one in history] == [
        ("Угловая, две двери", "большая сторона до 1 м: 310,5 $ за изделие; до 1,2 м: 350 $ за изделие; больше: цену называет мастер",
         "210,5 $ за изделие", True),
        ("Угловая, две двери", None, "большая сторона до 1 м: 310,5 $ за изделие; до 1,2 м: 350 $ за изделие; больше: цену называет мастер", False)]
    # The form has no longer side any more, so the old steps have nothing to be compared with.
    assert "другая форма" in (await ask(cabinet, "POST", f"/history/{history[0]['id']}/restore", 409))["detail"]


async def test_steps_go_back_as_a_whole(cabinet):
    row = (await types(cabinet))["base_fixed_standard"]
    changed = await change(cabinet, row, measure="area", steps=[{"up_to": 2, "per_item": 300}, {"per_sqm": 140}])
    entry = (await ask(cabinet, "GET", "/history"))["items"][0]
    back = await ask(cabinet, "POST", f"/history/{entry['id']}/restore")
    assert (back["measure"], back["steps"]) == (row["measure"], row["steps"])
    await ask(cabinet, "POST", f"/history/{entry['id']}/restore", 409)
    await change(cabinet, changed, 409, name="Поздно")
    unchanged = await change(cabinet, back, note="петли")
    assert unchanged["note"] == "петли" and len((await ask(cabinet, "GET", "/history"))["items"]) == 2, "a note is no change of a price"


async def test_what_the_owner_may_not_save_is_said_in_words(cabinet):
    niche = {"name": "Проба", "group": "shower", "opening": "swing", "form": "straight", "measure": "width"}
    for steps, more, words in (
            ([{"up_to": 120, "per_item": 250}], {}, "в метрах: 1,2, а не 120"),
            ([{"up_to": 1.2, "per_item": 250}, {"up_to": 1.2, "per_item": 260}], {}, "с одинаковым размером"),
            ([{"per_item": 250}, {"per_item": 260}], {}, "только в последней"),
            ([{"up_to": 1.2, "per_item": 250}], {"measure": "none"}, "от чего зависит цена"),
            ([{"per_item": 250}], {"form": "corner"}, "у этой формы такого размера нет"),
            ([{"per_item": 250}], {"own": {"addon_handle": 5}}, "Такой доплаты"),
            ([{"per_item": 250}], {"own": {"frame_price_2": 101}}, "от 0 до 100%")):
        answer = await ask(cabinet, "POST", "/types", 422, **{**niche, "steps": steps, **more})
        assert words in answer["detail"], answer
    for wrong in ([{"up_to": -1}], [{"per_item": -5}], [{"per_item": 1.005}], [{"up_to": 1.23456}], [{"sqm_included": -1}]):
        await ask(cabinet, "POST", "/types", 422, **niche, steps=wrong)
    assert not [row for row in (await types(cabinet)).values() if row["name"] == "Проба"], "nothing is half saved"


async def test_surcharges_of_one_type_replace_the_general_ones(cabinet):
    row = (await types(cabinet))["base_sliding2_standard"]
    fluted = {**SLIDING, "glass_type": "4", "frame_color": "2", "matting": "matting_solid"}
    before = (await ask(cabinet, "POST", "/preview", **fluted))["total_price"]
    row = await change(cabinet, row, own={"glass_framed_4": 35, "frame_price_2": 0, "addon_matting_solid": 10})
    assert row["own"] == {"glass_framed_4": 35, "frame_price_2": 0, "addon_matting_solid": 10}
    assert (await ask(cabinet, "POST", "/preview", **fluted))["total_price"] == 6 * (150 + 35 + 10) != before
    other = await ask(cabinet, "POST", "/preview", **{**fluted, "kind": "base_fixed_standard"})
    assert other["total_price"] == round(6 * (130 + 20 + 7) * 1.04, 2), "all other types keep the general ones"
    assert "Свои доплаты вместо общих: " in await catalog(cabinet)
    assert not [key for key in await listed(cabinet) if "@" in key]
    names = [one["name"] for one in (await ask(cabinet, "GET", "/history"))["items"]]
    assert "Рифлёное, в профиле («Раздвижная, 2 створки»)" in names
    row = await change(cabinet, row, own={})
    gone = (await ask(cabinet, "GET", "/history"))["items"][:3]
    assert {(one["name"], one["new_amount"], one["can_restore"]) for one in gone} >= {("Рифлёное, в профиле («Раздвижная, 2 створки»)", None, False)}
    assert row["own"] == {} and (await ask(cabinet, "POST", "/preview", **fluted))["total_price"] == before
    row = await change(cabinet, row, own={"glass_framed_4": 35})
    assert row["own"] == {"glass_framed_4": 35}


async def test_own_surcharge_goes_back_into_its_type(cabinet):
    row = (await types(cabinet))["base_sliding2_standard"]
    row = await change(cabinet, await change(cabinet, row, own={"glass_framed_4": 40}), own={"glass_framed_4": 45})
    entry = (await ask(cabinet, "GET", "/history"))["items"][0]
    back = await ask(cabinet, "POST", f"/history/{entry['id']}/restore")
    assert (back["id"], back["own"]) == (row["id"], {"glass_framed_4": 40})
    await change(cabinet, row, 409, note="форма была открыта раньше")
    assert (await types(cabinet))[row["id"]]["own"] == {"glass_framed_4": 40}


async def test_way_back_stays_until_the_next_price(cabinet):
    row = (await types(cabinet))["base_fixed_standard"]
    start = row["steps"]
    row = await change(cabinet, row, steps=[{"per_sqm": 13}])
    row = await change(cabinet, row, note="петли", own={"glass_framed_4": 35})
    for on in (False, True):
        await ask(cabinet, "POST", f"/types/{row['id']}/active", is_active=on)
    entry = next(one for one in (await ask(cabinet, "GET", "/history"))["items"] if one["type_id"])
    assert entry["can_restore"] is True
    back = await ask(cabinet, "POST", f"/history/{entry['id']}/restore")
    assert (back["steps"], back["note"], back["own"]) == (start, "петли", {"glass_framed_4": 35})
    assert "ещё раз" in (await ask(cabinet, "POST", f"/history/{entry['id']}/restore", 409))["detail"]


async def test_page_from_before_the_types_changes_nothing(cabinet):
    await cabinet.pool.execute("INSERT INTO prices(id,name,category,amount,currency) VALUES ('old_row','Старая строка','replaced',150,'USD')")
    row = await cabinet.pool.fetchrow("SELECT * FROM prices WHERE id='old_row'")
    answer = await ask(cabinet, "PATCH", "/prices/old_row", 422, amount=175, expected_version=row["updated_at"].isoformat())
    assert "Обновите страницу" in answer["detail"] and not (await ask(cabinet, "GET", "/history"))["items"]
    assert await cabinet.pool.fetchval("SELECT amount FROM prices WHERE id='old_row'") == 150


async def test_list_of_looks_and_wrong_ones(cabinet):
    lists = await ask(cabinet, "GET", "/kinds")
    assert ["framed", "glass", "shower", "bath"] == list(lists)
    assert "swing" in {one["id"] for one in lists["framed"]["openings"]}
    assert {one["id"]: one["measures"] for one in lists["bath"]["forms"]}["corner"] == ["none", "side", "area"]
    known = await types(cabinet)
    for wrong in ({"group": "x", "opening": "swing"}, {"group": "framed", "opening": "x"}, {"group": "bath", "opening": "swing_2"},
                  {"group": "shower", "opening": "swing", "form": "corner_entry"}, {"group": "bath", "opening": "swing", "form": "pentagon"}):
        assert "Выберите" in (await add(cabinet, "Нет", status=422, **wrong))["detail"]
    await add(cabinet, "   ", "framed", "swing_2", status=422)
    await change(cabinet, {**known["base_fixed_standard"], "id": "nothing"}, 404)
    assert await types(cabinet) == known


async def test_order_of_the_list_equal_looks_and_return(cabinet):
    forms = {"Ниша": "niche", "Угловая": "corner", "Без двери, матовая": "straight"}
    rows = [await add(cabinet, name, "shower", "fixed", form=form) for name, form in forms.items()]
    assert [row["name"] for key, row in (await types(cabinet)).items() if key.startswith("type_")] == list(forms)
    assert "уже есть" in (await add(cabinet, "УГЛОВАЯ", "shower", "swing", status=409))["detail"]
    same = await add(cabinet, "Угол", "shower", "fixed", {"per_item": 5}, status=409, form="corner")
    assert "Такое изделие уже есть: «Угловая»" in same["detail"] and "добавьте в него ступень" in same["detail"]
    assert "«Угловая»" in (await change(cabinet, rows[0], 409, form="corner"))["detail"]
    await add(cabinet, "Угловая", "glass", "swing", form="corner")

    await ask(cabinet, "POST", f"/types/{rows[1]['id']}/active", is_active=False)
    assert "можно вернуть" in (await add(cabinet, "Угловая", "shower", "swing", status=409))["detail"]
    assert (await types(cabinet))[rows[1]["id"]]["is_active"] is False
    twin = await add(cabinet, "Угол", "shower", "fixed", form="corner")
    assert "«Угол»" in (await ask(cabinet, "POST", f"/types/{rows[1]['id']}/active", 409, is_active=True))["detail"]
    await ask(cabinet, "POST", f"/types/{twin['id']}/active", is_active=False)
    assert (await ask(cabinet, "POST", f"/types/{rows[1]['id']}/active", is_active=True))["is_active"] is True
    await ask(cabinet, "POST", "/types/nothing/active", 404, is_active=True)


async def test_two_equal_types_at_the_same_moment(cabinet):
    body = {"group": "shower", "opening": "fixed", "form": "niche", "measure": "none", "steps": [{"per_item": 100}]}
    answers = await asyncio.gather(*(cabinet.post(f"{URL}/types", json={**body, "name": name}) for name in ("Первая", "Вторая")))
    assert sorted(answer.status_code for answer in answers) == [200, 409]


async def test_standard_rows_matting_and_services_can_be_switched_off(cabinet):
    service = await ask(cabinet, "POST", "/prices", name=" Доставка ", amount=20, unit="order")
    assert service["name"] == "Доставка"
    for key in ("addon_matting_solid", service["id"]):
        await ask(cabinet, "POST", f"/prices/{key}/active", is_active=False)
        assert (await listed(cabinet))[key]["is_active"] is False
    await ask(cabinet, "POST", "/types/base_sliding2_standard/active", is_active=False)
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
    await ask(cabinet, "PATCH", "/prices/addon_matting_solid", 422, threshold_sqm=5)
    await ask(cabinet, "PATCH", "/prices/mod_volume_discount", 422, threshold_sqm=0)


async def test_two_owners_at_once(cabinet):
    row = (await listed(cabinet))["addon_matting_solid"]
    await ask(cabinet, "PATCH", f"/prices/{row['id']}", amount=9, expected_version=row["updated_at"])
    await ask(cabinet, "PATCH", f"/prices/{row['id']}", 409, amount=8, expected_version=row["updated_at"])
    row = (await types(cabinet))["base_fixed_standard"]
    await change(cabinet, row, steps=[{"per_sqm": 140}])
    assert "на другом устройстве" in (await change(cabinet, row, 409, steps=[{"per_sqm": 135}]))["detail"]


async def test_sum_typed_for_the_old_unit_is_refused(cabinet):
    lift = await ask(cabinet, "POST", "/prices", name="Подъём", amount=30, unit="sqm", mode="ask")
    await ask(cabinet, "PATCH", f"/services/{lift['id']}", unit="order")
    await ask(cabinet, "PATCH", f"/prices/{lift['id']}", 409, amount=210, expected_version=lift["updated_at"])


async def test_service_repeated_after_a_lost_answer_is_not_counted_twice(cabinet):
    await ask(cabinet, "POST", "/prices", name="Монтаж", amount=100, unit="order", mode="always")
    await ask(cabinet, "POST", "/prices", 409, name="монтаж", amount=100, unit="order", mode="always")
    assert (await ask(cabinet, "POST", "/preview", kind="base_sliding2_standard", height=2, width_a=1))["total_price"] == 400


async def test_preview_counts_by_the_type_that_the_client_gets(cabinet):
    await add(cabinet, "Вдоль стены", "framed", "sliding", {"per_sqm": 200}, form="on_wall")
    asked = {"kind": "base_sliding2_standard", "height": 2, "width_a": 2}
    wall = await ask(cabinet, "POST", "/preview", **asked, form="on_wall")
    assert (wall["product"], wall["total_price"]) == ("Вдоль стены", 800)
    inside = await ask(cabinet, "POST", "/preview", **asked)
    assert (inside["product"], inside["total_price"]) == ("Раздвижная, 2 створки", 600)
    # An own type is chosen by its name, although the standard one says more exactly how it opens.
    loft = await add(cabinet, "Лофт с доводчиком", "framed", "sliding", {"per_sqm": 300})
    for form in ("straight", "on_wall"):
        named = await ask(cabinet, "POST", "/preview", **{**asked, "kind": loft["id"]}, form=form)
        assert (named["product"], named["total_price"]) == ("Лофт с доводчиком", 1200)
    await change(cabinet, loft, steps=[])
    named = await ask(cabinet, "POST", "/preview", **{**asked, "kind": loft["id"]})
    assert (named["product"], named["total_price"], named["ladder"]) == ("Лофт с доводчиком", None, "цену называет мастер")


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
    row = await add(cabinet, "Зеркало в раме", "glass", "other", {"per_sqm": 90})
    price = await ask(cabinet, "POST", "/preview", kind=row["id"], height=2, width_a=1)
    assert price["total_price"] is None and "считает мастер" in price["reason"]
