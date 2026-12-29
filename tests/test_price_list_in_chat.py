"""What the owner changes in the price list reaches the talk with a client at once. Real database, no renderer and no model."""
import json
import re

import pytest

from src.db import postgres
from src.engine.pricing_cache import pricing_cache
from src.llm import live_catalog
from tests.price_list import reset, save_type, step, switch
from tests.test_natural_chat import CHAT, _workday, chat  # noqa: F401
from tests.test_one_order import DESIGN, shop  # noqa: F401

pytestmark = pytest.mark.integration
CATALOG = live_catalog._catalog_text  # The other tests of the talk put a short text in its place.


@pytest.fixture
async def price_list(shop, monkeypatch):  # noqa: F811
    async def clean():
        await reset(shop.pool)
        await pricing_cache.reload(shop.pool)

    await clean()
    monkeypatch.setattr(live_catalog, "_catalog_text", CATALOG)
    yield shop
    await clean()


async def add_kind(pool, key, name, look, amount):
    """A type of the owner. The standard one with the same look gives way to it, as in the cabinet."""
    await pool.execute("UPDATE partition_types SET is_active=false WHERE place=$1 AND opening=$2 AND form=$3",
                       look["group"], look["opening"], look.get("form", "any"))
    await save_type(pool, key, name, look, *[step(amount)] * bool(amount))


async def state(shop):  # noqa: F811
    return (await postgres.get_conversation_state(shop.pool, CHAT))["collected_params"]


async def test_kind_of_the_owner_is_counted_under_its_own_name(price_list):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_loft", "Лофт с распашной дверью", {"group": "framed", "opening": "swing"}, 175)
    # The client names the kind only. Its opening comes with it, although the model has kept the old one.
    await shop.ask("давайте лофт с распашной дверью, ручка слева", change={
        "kind": "product_loft", "ceiling_gap_mm": 0, "rows": 1, "cols": 3, "swing_handle": "Лево"})
    order = (await shop.orders())[0]
    details, price = order["details_json"], order["price"]
    assert (details["partition_type"], details["kind_name"], (await state(shop))["kind"]) == (
        "swing", "Лофт с распашной дверью", "product_loft")
    assert price["details"]["base_rate_per_sqm"] == 175 and price["total_price"] == round(8.1 * 175 * .94, 2)
    assert any("Лофт с распашной дверью" in text for text in shop.sent)
    assert "Лофт с распашной дверью" in (await shop.staff())[-1]

    known = {key: value for key, value in DESIGN.items()}
    await shop.ask("нет, лучше раздвижную в 3 створки", change={**known, "kind": "product_loft"})
    order = (await shop.orders())[0]
    assert "kind_name" not in order["details_json"] and order["price"]["details"]["base_rate_per_sqm"] == 160
    assert "kind" not in await state(shop)


async def test_kind_without_a_code_gets_its_price_by_its_look(price_list):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_corner", "Угловой лофт", {"group": "framed", "opening": "sliding_3", "form": "straight"}, 190)
    await shop.ask("да, посчитайте", change={})
    order = (await shop.orders())[0]
    assert order["details_json"]["kind_name"] == "Угловой лофт" and order["price"]["details"]["base_rate_per_sqm"] == 190
    sent = len(shop.sent)
    await shop.ask("спасибо", reply="Пожалуйста", change={"kind": "product_corner"})
    assert shop.sent[sent:] == ["Пожалуйста"], "the same product under its code is no new calculation"


async def test_name_instead_of_a_code_is_understood(price_list):
    await price_list.ask("серое стекло и белый профиль", change={"glass_type": "Серое", "frame_color": "белый глянцевый"})
    details = (await price_list.orders())[0]["details_json"]
    assert (details["glass_type"], details["frame_color"]) == ("2", "2")


async def test_glass_taken_off_sale_does_not_stop_a_booked_visit(price_list):
    shop = price_list  # noqa: F811
    await shop.ask("посчитайте", change={"glass_type": "2"})
    params = {**await state(shop), "_measurement_id": 1}
    await postgres.upsert_conversation_state(shop.pool, CHAT, "idle", None, params)
    await postgres.set_material_active(shop.pool, "glass_2", False)
    await shop.ask("а во сколько приедет мастер?", reply="В 10 утра.", state_patch={"collected_params": {**DESIGN, "glass_type": "2"}})
    assert shop.sent[-1] == "В 10 утра."


async def test_new_price_during_the_answer_makes_the_bot_think_again(price_list):
    shop = price_list  # noqa: F811
    answers = []

    async def model(prompt, *_args, **_kwargs):
        answers.append(prompt)
        if len(answers) == 1:
            await shop.pool.execute("UPDATE type_prices SET per_sqm=165 WHERE type_id='base_sliding3_standard'")
        rate = "165" if "— 165 USD за м²" in prompt else "160"
        return json.dumps({"reply_text": f"От {rate} долларов за метр.", "actions": {"state_patch": {"collected_params": {}}}})

    shop.chat.model.side_effect = model
    await shop.chat.handle(await shop.chat.arrive("сколько стоит раздвижная в 3 створки?"))
    assert shop.sent[-1] == "От 165 долларов за метр." and len(answers) == 2


async def test_service_that_is_gone_leaves_the_sum_and_the_client_hears_it(price_list):
    shop = price_list  # noqa: F811
    await shop.pool.execute("""INSERT INTO prices(id,name,category,amount,currency,metadata)
                               VALUES('service_lift','Подъём на этаж','service',30,'USD','{"unit":"order","mode":"ask"}')""")
    await shop.ask("посчитайте с подъёмом", change={"services": {"service_lift": 1}})
    assert "подъём на этаж 30 $" in " ".join(shop.sent)
    await shop.pool.execute("UPDATE prices SET is_active=false WHERE id='service_lift'")
    await shop.ask("а подъём входит?", reply="Нет.", state_patch={"collected_params": {}})
    prompt = shop.chat.model.await_args.args[0]
    assert "«Подъём на этаж» больше нет в прайсе" in prompt
    assert "service_lift" not in str(await state(shop))


async def test_visit_for_an_agreed_order_survives_new_prices(price_list):
    shop = price_list  # noqa: F811
    await shop.ask("посчитайте", change={})
    before = (await shop.orders())[0]["price"]["total_price"]
    await shop.pool.execute("UPDATE orders SET status='confirmed'")
    await shop.pool.execute("UPDATE type_prices SET per_sqm=199 WHERE type_id='base_sliding3_standard'")
    await postgres.insert_outbound_event(shop.pool, CHAT, "Записать вас на замер?", channel="whatsapp", external_chat_id=str(CHAT))
    day = f"{_workday(2):%Y-%m-%d}"
    params = {"measurement_date": day, "measurement_time": "17:00", "measurement_name": "Айбек",
              "measurement_phone": f"+{CHAT}", "measurement_address": "Манаса 1"}
    await shop.ask("да, в 17", schedule_measurement={"date": day, "time": "17:00", "client_name": "Айбек", "phone": f"+{CHAT}",
                                                     "address": "Манаса 1"},
                   state_patch={"mode": "scheduling", "step": "measurement", "collected_params": params})
    assert shop.sent[-1].startswith("Записал вас на"), shop.sent[-1]
    assert (await shop.orders())[0]["price"]["total_price"] == before


async def switch_off(shop, key):  # noqa: F811
    await shop.pool.execute("UPDATE prices SET is_active=false WHERE id=$1", key)
    await switch(shop.pool, key)


async def test_kind_taken_off_sale_is_told_and_not_replaced(price_list):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_loft", "Лофт премиум", {"group": "framed", "opening": "sliding"}, 300)
    await shop.ask("давайте лофт премиум", change={"kind": "product_loft"})
    before = (await shop.orders())[0]["price"]["total_price"]
    await switch_off(shop, "product_loft")
    await shop.ask("сделайте стекло серым", change={"kind": "product_loft", "glass_type": "2"})
    assert "«Лофт премиум» мы сейчас не делаем" in shop.sent[-1], shop.sent[-1]
    assert "Сняты с продажи: изделие «Лофт премиум»" in shop.chat.model.await_args.args[0]
    assert "kind" not in await state(shop) and (await shop.orders())[0]["price"]["total_price"] == before
    await shop.ask("тогда обычную на 3 створки", change={"glass_type": "2"})
    assert (await shop.orders())[0]["price"]["details"]["product"]["id"] == "base_sliding3_standard"


async def visit(shop, text="да, в 17", **collected):  # noqa: F811
    await postgres.insert_outbound_event(shop.pool, CHAT, "Записать вас на замер?", channel="whatsapp", external_chat_id=str(CHAT))
    day = f"{_workday(2):%Y-%m-%d}"
    who = {"client_name": "Айбек", "phone": f"+{CHAT}", "address": "Манаса 1"}
    params = {"measurement_date": day, "measurement_time": "17:00", "measurement_name": who["client_name"],
              "measurement_phone": who["phone"], "measurement_address": who["address"], **collected}
    await shop.ask(text, schedule_measurement={"date": day, "time": "17:00", **who},
                   state_patch={"mode": "scheduling", "step": "measurement", "collected_params": params})
    return (await shop.staff())[-1]


@pytest.mark.parametrize("amount", [210, 0])
async def test_new_kind_of_the_owner_leaves_issued_sums_alone(price_list, amount):
    shop = price_list  # noqa: F811
    await shop.ask("посчитайте", change={})
    before = (await shop.orders())[0]["price"]["total_price"]
    await add_kind(shop.pool, "product_new", "Лофт премиум", {"group": "framed", "opening": "sliding_3", "form": "straight"}, amount)
    await visit(shop)
    assert shop.sent[-1].startswith("Записал вас на"), shop.sent[-1]
    assert "расчёт устарел" not in shop.chat.model.await_args.args[0]
    assert [row["price"]["total_price"] for row in await shop.orders()] == [before]


async def test_master_hears_the_kind_that_was_named_with_the_visit(price_list):
    shop = price_list  # noqa: F811
    await shop.ask("посчитайте", change={"matting": "matting_solid"})
    await add_kind(shop.pool, "product_soft", "Лофт с доводчиком", {"group": "framed", "opening": "sliding"}, 300)
    text = await visit(shop, "хочу лофт с доводчиком, запишите на завтра в 17", kind="Лофт с доводчиком")
    assert "клиент выбрал другое: «Лофт с доводчиком»." in text


async def test_matte_glass_with_matting_is_no_new_wish(price_list):
    shop = price_list  # noqa: F811
    await shop.pool.execute("""UPDATE materials SET name='Сатин', metadata=metadata || '{"look": "matte"}' WHERE id='glass_2'""")
    await shop.ask("матовое", change={"glass_type": "2", "matting": "matting_solid"})
    assert "выбрал другое" not in await visit(shop)


async def test_shower_named_by_its_kind_does_not_overwrite_the_room(price_list):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_sh", "Душ люкс", {"group": "shower", "opening": "sliding"}, 220)
    await shop.ask("посчитайте", change={})
    room = (await shop.orders())[0]
    shower = {"kind": "product_sh", "shape": "Прямая", "partition_type": "sliding_2", "width_a": 1.5, "height": 2}
    await shop.ask("а ещё нужен душ люкс 1,5 на 2", reply="Посчитать?", state_patch={"mode": "collecting", "collected_params": shower})
    await shop.ask("да", change={**shower, "place": "bathroom", "system": "frameless", "rows": 1, "cols": 2, "handle_sections": None})
    orders = await shop.orders()
    assert len(orders) == 2 and orders[0]["price"] == room["price"] and not orders[0]["versions"]
    assert orders[1]["details_json"]["kind_name"] == "Душ люкс" and "Клиент изменил" not in (await shop.staff())[-1]


async def test_renamed_kind_is_no_new_calculation(price_list):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_loft", "Лофт премиум", {"group": "framed", "opening": "sliding"}, 300)
    await shop.ask("лофт премиум", change={"kind": "product_loft"})
    await shop.pool.execute("UPDATE partition_types SET name='Лофт премиум плюс' WHERE id='product_loft'")
    sent = len(shop.sent)
    await shop.ask("спасибо", reply="Пожалуйста", change={"kind": "product_loft"})
    assert shop.sent[sent:] == ["Пожалуйста"]
    await shop.ask("нет, давайте обычную", change={"kind": "base_sliding3_standard"})
    order = (await shop.orders())[0]
    assert order["price"]["details"]["base_rate_per_sqm"] == 160 and "kind_name" not in order["details_json"]


async def test_door_of_the_named_kind_replaces_what_was_said_about_the_old_door(price_list):
    shop = price_list  # noqa: F811
    await shop.ask("распашная 90 см", change={"partition_type": "swing", "door_width": 0.9, "door_section": 2, "ceiling_gap_mm": 0,
                                               "handle_sections": None})
    await add_kind(shop.pool, "product_slide", "Слайд премиум", {"group": "framed", "opening": "sliding_2"}, 230)
    await shop.ask("нет, давайте слайд премиум", render_partition={"kind": "product_slide"},
                   state_patch={"mode": "rendering", "collected_params": {"kind": "Слайд премиум"}})
    known = await state(shop)
    assert shop.sent[-1] == "На какой створке поставить ручку?", "sliding leaves have a handle of their own"
    assert (known["kind"], known["partition_type"]) == ("product_slide", "sliding_2")
    assert not known.get("door_width") and not known.get("door_section")


SHOWER = {"place": "bathroom", "system": "frameless", "shape": "Прямая", "partition_type": "sliding_2", "width_a": 1.5, "height": 2,
          "rows": 1, "cols": 2, "handle_sections": None, "add_handle": False}


async def add_service(shop, key="service_dem", name="Демонтаж старой"):  # noqa: F811
    await shop.pool.execute("""INSERT INTO prices(id,name,category,amount,currency,metadata)
                               VALUES($1,$2,'service',40,'USD','{"unit":"piece","mode":"ask"}')""", key, name)


@pytest.mark.parametrize("written, count", [({"service_dem": "2"}, 2), ({"service_dem": True}, 1), (["service_dem"], 1), ("Демонтаж старой", 1),
                                            ([{"id": "service_dem", "count": 2}], 2), ({"service_dem": 0}, None)])
async def test_services_are_the_same_in_the_talk_and_in_the_order(price_list, written, count):
    shop = price_list  # noqa: F811
    await add_service(shop)
    await shop.ask("посчитайте с демонтажом", change={"services": written})
    order = (await shop.orders())[0]
    assert (order["details_json"].get("services") or {}).get("service_dem") == count
    assert "выбрал другое" not in await visit(shop) and shop.sent[-1].startswith("Записал вас на"), shop.sent[-1]


async def test_service_refused_after_the_drawing_is_told_to_the_master(price_list):
    shop = price_list  # noqa: F811
    await add_service(shop)
    await shop.ask("посчитайте с демонтажом", change={"services": {"service_dem": 1}})
    assert "клиент выбрал другое: без услуги «Демонтаж старой»" in await visit(shop, services={"service_dem": 0})


@pytest.mark.parametrize("agreed", ["visit", "confirmed"])
async def test_another_opening_after_an_agreed_kind_is_gone(price_list, agreed):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_loft", "Лофт премиум", {"group": "framed", "opening": "sliding"}, 300)
    await shop.ask("давайте лофт премиум", change={"kind": "product_loft"})
    if agreed == "visit":
        await visit(shop)
    else:
        await shop.pool.execute("UPDATE orders SET status='confirmed'")
    await switch_off(shop, "product_loft")
    await shop.ask("давайте тогда на 2 створки", change={"partition_type": "sliding_2", "handle_sections": [2]})
    assert "Изделие «Лофт премиум» снято с продажи" in shop.chat.model.await_args.args[0]
    assert "не делаем" not in shop.sent[-1], shop.sent[-1]
    assert (await shop.orders())[-1]["price"]["details"]["product"]["id"] == "base_sliding2_standard"


@pytest.mark.parametrize("words", ["Лофт доводчик", "лофт с доводчиком, 3 створки", "product_soft: Лофт с доводчиком", "kind=product_soft"])
async def test_unknown_words_do_not_forget_the_chosen_kind(price_list, words):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_soft", "Лофт с доводчиком", {"group": "framed", "opening": "sliding"}, 300)
    await shop.ask("лофт с доводчиком, 3 створки", reply="Стекло?", state_patch={
        "mode": "collecting", "step": "materials", "collected_params": {**DESIGN, "kind": "product_soft"}})
    await shop.ask("прозрачное", change={"kind": words})
    assert (await shop.orders())[0]["price"]["details"]["product"]["id"] == "product_soft"


@pytest.mark.parametrize("told, kind", [({"partition_type": "sliding_3", "place": "room", "object_type": "Спальня"}, "product_soft"),
                                        ({"partition_type": "swing"}, None), ({"place": "bathroom"}, None)])
async def test_one_more_of_the_same_kind(price_list, told, kind):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_soft", "Лофт с доводчиком", {"group": "framed", "opening": "sliding"}, 300)
    await shop.ask("лофт с доводчиком", change={"kind": "product_soft"})
    await shop.ask("нужна ещё одна", reply="Какие размеры?", another_partition=True, state_patch={
        "mode": "collecting", "step": "dims", "collected_params": {"kind": "product_soft", **told}})
    now = await state(shop)
    assert now.get("kind") == kind and now["_another"] and now.get("place", "room") == told.get("place", "room")


async def test_shower_kind_with_the_old_place_repeated_is_a_second_order(price_list):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_sh", "Душ люкс", {"group": "shower", "opening": "sliding"}, 220)
    await shop.ask("посчитайте", change={})
    before = (await shop.orders())[0]["price"]
    await shop.ask("а ещё нужен душ люкс 1,5 на 2", reply="Посчитать?", state_patch={
        "mode": "collecting", "collected_params": {"kind": "product_sh", "place": "room", "width_a": 1.5, "height": 2}})
    await shop.ask("да", change={**SHOWER, "kind": "product_sh"})
    orders = await shop.orders()
    assert [row["price"]["total_price"] for row in orders] == [before["total_price"], 660] and not orders[0]["versions"]


async def test_shower_drawn_without_a_place_in_the_talk_stays_one_order(price_list):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_sh", "Душ люкс", {"group": "shower", "opening": "sliding"}, 220)
    await shop.ask("душ", render_partition={**DESIGN, **SHOWER}, state_patch={"mode": "rendering"})
    await shop.ask("давайте душ люкс", render_partition={**DESIGN, **SHOWER, "kind": "product_sh"},
                   state_patch={"mode": "rendering", "collected_params": {"kind": "product_sh"}})
    assert len(await shop.orders()) == 1


@pytest.mark.parametrize("words, opening", [("Раздвижная, 3 створки", "sliding_3"), ("Распашная дверь", "swing")])
async def test_name_of_a_partition_does_not_move_a_shower_into_a_room(price_list, words, opening):
    shop = price_list  # noqa: F811
    await shop.ask("душ в нишу", change=SHOWER)
    await shop.ask(words, change={**SHOWER, "partition_type": opening, "kind": words})
    orders = await shop.orders()
    assert len(orders) == 1 and orders[0]["details_json"]["place"] == "bathroom" and orders[0]["details_json"]["partition_type"] == opening


@pytest.mark.parametrize("gone", ["service", "kind", "glass", "matting"])
async def test_agreed_order_is_left_alone_when_a_part_of_it_is_off_sale(price_list, gone):
    shop = price_list  # noqa: F811
    await add_service(shop)
    await add_kind(shop.pool, "product_loft", "Лофт премиум", {"group": "framed", "opening": "sliding"}, 300)
    choice = {"service": {"services": {"service_dem": 1}, "kind": "base_sliding3_standard"}, "kind": {"kind": "product_loft"},
              "glass": {"glass_type": "2", "kind": "product_loft"}, "matting": {"matting": "matting_solid", "kind": "product_loft"}}[gone]
    await shop.ask("посчитайте", change=choice)
    await shop.pool.execute("UPDATE orders SET status='confirmed'")
    before, sent = (await shop.orders())[0], len(shop.sent)
    if gone == "glass":
        await postgres.set_material_active(shop.pool, "glass_2", False)
    else:
        await switch_off(shop, {"service": "service_dem", "kind": "product_loft", "matting": "addon_matting_solid"}[gone])
    await shop.ask("спасибо", reply="Пожалуйста", change=choice)
    assert shop.sent[sent:] == ["Пожалуйста"] and "в сумму она не входит" not in shop.chat.model.await_args.args[0]
    after = (await shop.orders())[0]
    assert (after["status"], after["price"], after["versions"]) == ("confirmed", before["price"], before["versions"])


async def test_service_off_sale_is_no_refusal_of_the_client(price_list):
    shop = price_list  # noqa: F811
    await add_service(shop)
    await shop.ask("душ с демонтажом", change={**SHOWER, "services": {"service_dem": 1}})
    await switch_off(shop, "service_dem")
    assert "выбрал другое" not in await visit(shop)


async def test_new_general_kind_changes_nothing_in_a_finished_order(price_list):
    shop = price_list  # noqa: F811
    await shop.ask("посчитайте", change={})
    await add_kind(shop.pool, "product_new", "Лофт премиум", {"group": "framed", "opening": "sliding"}, 210)
    sent = len(shop.sent)
    await shop.ask("спасибо", reply="Пожалуйста", change={})
    assert shop.sent[sent:] == ["Пожалуйста"]
    await shop.ask("сделайте серое", change={"glass_type": "2"})
    order = (await shop.orders())[0]
    assert order["price"]["details"]["base_rate_per_sqm"] == 160 and order["details_json"]["glass_type"] == "2"


async def test_kind_that_only_the_master_counts_gives_way_to_a_drawing(price_list):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_fold", "Гармошка", {"group": "framed", "opening": "other"}, 400)
    await shop.ask("раздвижную", change={})
    await shop.ask("а гармошку делаете?", reply="Делаем. Передать мастеру?", state_patch={
        "mode": "collecting", "collected_params": {"kind": "product_fold"}})
    await shop.ask("посчитайте гармошку", change={"kind": "product_fold"})
    assert "считает сам мастер" in shop.sent[-1]
    await shop.ask("нет, оставим раздвижную, стекло серое", change={"glass_type": "2"})
    assert (await shop.orders())[0]["details_json"]["glass_type"] == "2" and "kind" not in await state(shop)


async def test_closer_kind_counts_in_the_talk_as_in_the_cabinet(price_list):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_loft", "Лофт премиум", {"group": "framed", "opening": "sliding"}, 300)
    await add_kind(shop.pool, "product_corner", "Угловой на 3", {"group": "framed", "opening": "sliding_3", "form": "corner"}, 200)
    await shop.ask("обычную, 3 створки", change={"kind": "base_sliding3_standard"})
    corner = {"shape": "Г-образная", "width_b": 1, "shape_side": "left", "rows_front": 1, "cols_front": 3, "rows_side": 1, "cols_side": 1,
              "handle_wall": "front", "handle_sections": [3], "rows": None, "cols": None}
    await shop.ask("а если угловая, сбоку 1 м?", change={"kind": "base_sliding3_standard", **corner})
    assert (await shop.orders())[-1]["price"]["details"]["product"]["id"] == "product_corner", shop.sent[-1]


async def test_client_never_reads_the_words_of_a_library(price_list):
    shop = price_list  # noqa: F811
    await shop.ask("посчитайте", change={"complex_pattern": None, "handle_style": None})
    assert len(await shop.orders()) == 1, "null means: not told"
    await shop.ask("а потолок 2,7", change={"glass_type": "2", "handle_sections": "слева", "ceiling_gap_mm": 0, "door_section": "вторая"})
    assert not re.search("validation|error|input", shop.sent[-1], re.I), shop.sent[-1]


async def test_size_chooses_the_step_in_the_talk(price_list):
    shop = price_list  # noqa: F811
    await save_type(shop.pool, "type_niche", "Душ в нишу", {"group": "shower", "opening": "sliding", "form": "straight"},
                    step(per_item=250, up_to=1.2), step(per_item=265, up_to=1.6), measure="width")
    await shop.ask("душ в нишу, 1,5 на 2", reply="Какое стекло?", state_patch={"mode": "collecting", "step": "materials", "collected_params": SHOWER})
    await shop.ask("а сколько стоит?", reply="265 долларов.", state_patch={"collected_params": {}})
    prompt = shop.chat.model.await_args.args[0]
    assert "ширина до 1,2 м: 250 USD за изделие; до 1,6 м: 265 USD за изделие; шире: цену называет мастер" in prompt
    assert "По уже названным размерам это «Душ в нишу»: 265 USD за изделие" in prompt
    await shop.ask("посчитайте", change=SHOWER)
    assert (await shop.orders())[0]["price"]["total_price"] == 265 and "Душ в нишу" in " ".join(shop.sent)
    await shop.ask("нет, ширина 1,7", change={**SHOWER, "width_a": 1.7})
    order = (await shop.orders())[0]
    assert order["price"]["on_request"] and order["price"]["total_price"] is None, "wider than the last step"
