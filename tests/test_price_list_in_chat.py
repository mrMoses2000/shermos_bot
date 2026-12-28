"""What the owner changes in the price list reaches the talk with a client at once. Real database, no renderer and no model."""
import json

import pytest

from src.db import postgres
from src.engine.pricing_cache import pricing_cache
from src.llm import live_catalog
from tests.test_natural_chat import CHAT, _workday, chat  # noqa: F401
from tests.test_one_order import DESIGN, shop  # noqa: F401

pytestmark = pytest.mark.integration
CATALOG = live_catalog._catalog_text  # The other tests of the talk put a short text in its place.


@pytest.fixture
async def price_list(shop, monkeypatch):  # noqa: F811
    async def clean():
        await shop.pool.execute("DELETE FROM price_history")
        await shop.pool.execute("DELETE FROM prices")
        await shop.pool.execute("DELETE FROM materials")
        await postgres.seed_default_prices(shop.pool)
        await postgres.seed_default_materials(shop.pool)
        await pricing_cache.reload(shop.pool)

    await clean()
    monkeypatch.setattr(live_catalog, "_catalog_text", CATALOG)
    yield shop
    await clean()


async def add_kind(pool, key, name, look, amount):
    await pool.execute("INSERT INTO prices(id,name,category,amount,currency,metadata) VALUES($1,$2,'product',$3,'USD',$4)",
                       key, name, amount, {"unit": "sqm", "look": look})


async def state(shop):  # noqa: F811
    return (await postgres.get_conversation_state(shop.pool, CHAT))["collected_params"]


async def test_kind_of_the_owner_is_counted_under_its_own_name(price_list):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_loft", "Лофт с распашной дверью", {"group": "framed", "opening": "swing"}, 175)
    # The client names the kind only. Its opening comes with it, although the model has kept the old one.
    await shop.ask("давайте лофт с распашной дверью", change={"kind": "product_loft", "ceiling_gap_mm": 0, "rows": 1, "cols": 3})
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
            await shop.pool.execute("UPDATE prices SET amount=165, updated_at=now() WHERE id='base_sliding3_standard'")
        rate = "165" if "— 165 USD/м²" in prompt else "160"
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
    await shop.pool.execute("UPDATE prices SET amount=199, updated_at=now() WHERE id='base_sliding3_standard'")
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


async def test_kind_taken_off_sale_is_told_and_not_replaced(price_list):
    shop = price_list  # noqa: F811
    await add_kind(shop.pool, "product_loft", "Лофт премиум", {"group": "framed", "opening": "sliding_3"}, 300)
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
    await add_kind(shop.pool, "product_new", "Лофт премиум", {"group": "framed", "opening": "sliding_3"}, amount)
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
    await add_kind(shop.pool, "product_loft", "Лофт премиум", {"group": "framed", "opening": "sliding_3"}, 300)
    await shop.ask("лофт премиум", change={"kind": "product_loft"})
    await shop.pool.execute("UPDATE prices SET name='Лофт премиум плюс' WHERE id='product_loft'")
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
