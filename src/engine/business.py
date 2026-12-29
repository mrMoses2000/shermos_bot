"""Owner settings and a rate snapshot for each new estimate."""
from decimal import Decimal, ROUND_HALF_UP

from src.config import settings
from src.engine.kinds import OPENINGS, STANDARD
from src.render.photo.layout import door_leaves, is_another_wall, on_wall, one_hinged_leaf, pane_beside_door, product
from src.utils.query_parser import normalize_render_params


async def get_policy(pool):
    return dict(await pool.fetchrow("""
        SELECT usd_kgs::float, followup_hours FROM business_policy WHERE singleton
    """))


async def convert_price(pool, price):
    rate = (await get_policy(pool))["usd_kgs"]
    if rate and price["currency"] == "USD" and price.get("total_price") is not None:
        total = Decimal(str(rate)) * Decimal(str(price["total_price"]))
        price.update(usd_kgs=rate, total_kgs=float(total.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)))


_NAMES = {"fixed": "Перегородка без двери", "swing": "Перегородка с распашной дверью",
          **{key: name for key, name in OPENINGS.items() if key.startswith("sliding_")}}


def product_name(details: dict) -> str:
    """What the client and the master call this product. The owner's own name of a kind comes first.

    It does not say how many leaves there are or where the entrance is, so the usual name follows it.
    """
    name, own = _name(details), str(details.get("kind_name") or "")
    if door_leaves(details) == 2:
        name = name.replace("распашной", "двустворчатой распашной")
    if own and details.get("partition_type") and own.casefold() != name.casefold():
        return f"{own} ({name[:1].lower()}{name[1:]})"
    return own or name


def service_name(line: dict) -> str:
    """«Демонтаж старой (3 шт.)»"""
    return f"{line['name']} ({line['count']} шт.)" if (line.get("count") or 1) > 1 else str(line["name"])


def _name(details: dict) -> str:
    place, system = product(details)
    kind = str(details.get("partition_type") or "")
    name = _NAMES.get(kind, "Перегородка")
    if place != "bathroom":
        if system != "frameless":
            return name
        return {"fixed": "Цельное стекло без двери", "swing": "Цельное стекло с распашной дверью"}.get(
            kind, f"Цельное стекло, {name[:1].lower()}{name[1:]}")
    if details.get("on_bath"):
        return {"fixed": "Стекло на ванну", "swing": "Шторка на ванну с распашной дверью"}.get(
            kind, "Раздвижная шторка на ванну")
    return {"fixed": "Неподвижное стекло для душа", "swing": "Душевая с распашной дверью"}.get(
        kind, "Душевая раздвижная, вход с угла" if details.get("corner_entry") else "Душевая раздвижная")


MATTING = {"none": "Без матировки", "matting_solid": "Сплошная матировка",
           "matting_stripes": "Матовые полосы", "matting_logo": "Рисунок"}
MATTING_STYLES = {"band": "Широкая матовая полоса", "lines": "Матовое с прозрачными полосами",
                  "fade": "Матовая полоса с переходом"}


def matting_name(details: dict) -> str:
    kind = details.get("matting") or "none"
    style = MATTING_STYLES.get(details.get("matting_style")) if kind == "matting_stripes" else None
    return style or MATTING.get(kind, "Матировка")


def _matting(details: dict) -> str:
    return matting_name(details).lower()


_WALLS = {"front": "на передней стене", "main": "на передней стене", "side": "на боковой стене",
          "left": "на левой стене", "right": "на правой стене"}

# Where a shower door is when a fixed pane stands beside it, and from which end it opens when it takes the whole wall.
_DOOR_AT = {"corner": ("у стеклянного угла, неподвижное стекло у стены комнаты", "открывается от стеклянного угла"),
            "wall": ("у стены комнаты, неподвижное стекло у стеклянного угла", "открывается от стены комнаты"),
            "left": ("слева, неподвижное стекло справа", "открывается с левого края"),
            "right": ("справа, неподвижное стекло слева", "открывается с правого края")}


def door_place(details: dict) -> str:
    """«на левой стене, 2-я створка слева, ширина 1 м». Only what the client has named."""
    if details.get("partition_type") == "fixed":
        return ""
    wall = _WALLS.get(details.get("door_wall")) if details.get("shape") in ("Г-образная", "П-образная") else None
    parts = [wall] if wall else []
    if end := _DOOR_AT.get(details.get("door_at")):
        parts.append(end[0] if pane_beside_door(details) else end[1])
    if (number := details.get("door_section")) and details.get("partition_type") == "swing":
        both = door_leaves(details) == 2
        parts.append(f"{number}-я и {int(number) + 1}-я створки слева, если смотреть снаружи" if both
                     else f"{number}-я створка слева, если смотреть снаружи")
    if details.get("door_width"):
        parts.append(f"ширина {_number(details['door_width'])} м")
    if details.get("door_full_height") is False:
        parts.append("над ней неподвижное стекло")
    return ", ".join(parts)


def door_extras(details: dict) -> str:
    """«ещё двери: на левой стене и на правой стене» or «створки едут вдоль стены перед проёмом»."""
    if on_wall(details):
        return "створки едут вдоль стены перед проёмом"
    more = [_WALLS[name] for name in details.get("more_doors") or [] if name in _WALLS]
    return f"ещё {'двери' if len(more) > 1 else 'дверь'} {' и '.join(more)}" if more else ""


def handle_place(details: dict) -> str:
    """«ручка слева, петли справа». Empty where the client has no choice, and for a door that was drawn without a handle."""
    if not one_hinged_leaf(details) or details.get("add_handle") is False:
        return ""
    # Until 29 December nobody was asked, and every hinged door was drawn with the handle on the right.
    return ("ручка слева, петли справа" if details.get("swing_handle") == "Лево" else "ручка справа, петли слева") + " (вид снаружи)"


def ceiling_gap(details: dict) -> str:
    """«до потолка» or «до потолка остаётся 30 см». Empty when nobody has said it."""
    gap = details.get("ceiling_gap_mm")
    if gap in (None, "") or product(details)[0] == "bathroom":
        return "до потолка" if details.get("door_full_height") is True else ""
    return f"до потолка остаётся {_number(float(gap) / 10)} см" if float(gap) else "до потолка"


def describe(order: dict) -> str:
    """«Душевая раздвижная, стены 1,1 и 0,9 м, высота 2 м, прозрачное, чёрный матовый, матовые полосы»."""
    details, price = order["details_json"], order["price"]
    widths = [_number(details[key]) for key in ("width_a", "width_b", "width_c") if details.get(key)]
    parts = [product_name(details)]
    if widths and details.get("height"):
        parts.append(f"{widths[0]} на {_number(details['height'])} м" if len(widths) == 1 else
                     f"стены {', '.join(widths[:-1])} и {widths[-1]} м, высота {_number(details['height'])} м")
    if gap := ceiling_gap(details):
        parts.append(gap)
    if place := door_place(details):
        parts.append(f"дверь {place}")
    if handle := handle_place(details):
        parts.append(handle)
    if extras := door_extras(details):
        parts.append(extras)
    if details.get("pane_width"):
        parts.append(f"створки по {_number(details['pane_width'])} м")
    return ", ".join(parts + _finish(details, price))


def _finish(details: dict, price: dict) -> list[str]:
    parts = [str(item["name"]).lower() for item in (price.get("materials") or {}).values() if item.get("name")]
    if details.get("matting") not in (None, "", "none"):
        parts.append(_matting(details))
    if details.get("complex_pattern"):
        parts.append("сложный рисунок перемычек")
    return parts + [service_name(line).lower() for line in (price.get("details") or {}).get("services") or []]


def about(order: dict) -> str:
    """«Дверь на передней стене · прозрачное · чёрный матовый · с ручкой»: all but the name and the size, for the card of an order.

    A hinged door always has a handle, so the card says only on which side.
    """
    details, price = order.get("details_json") or {}, order.get("price") or {}
    place = door_place(details)
    parts = [f"дверь {place}" if place else "", *_finish(details, price),
             handle_place(details) or ("с ручкой" if details.get("add_handle") and product(details)[1] == "framed" else "")]
    text = " · ".join(filter(None, parts))
    return text[:1].upper() + text[1:]


def changed_wishes(order: dict, wanted: dict, materials: dict, prices: dict | None = None, types: dict | None = None) -> str:
    """What the client chose after the drawing. The order still shows the old choice, so the master has to be told."""
    details, found, prices = order["details_json"], [], prices or {}
    sold = (((order.get("price") or {}).get("details") or {}).get("product") or {}).get("id") or details.get("kind")
    named = (types or {}).get(wanted.get("kind"))
    if named and wanted["kind"] != sold and (sold or wanted["kind"] not in STANDARD):
        found.append(f"«{named['name']}»")
    for key, prefix, label in (("glass_type", "glass", "стекло"), ("frame_color", "frame", "профиль")):
        name = (materials.get(f"{prefix}_{wanted.get(key)}") or {}).get("name")
        if name and str(wanted[key]) != str(details.get(key)):
            found.append(f"{label} {name.lower()}")
    if wanted.get("matting") and _matting(wanted) != _matting(details) and (
            wanted["matting"] != details.get("matting") or wanted.get("matting_style")):
        found.append(_matting(wanted))
    door = {**details, **{key: wanted[key] for key in ("partition_type", "door_leaves") if wanted.get(key)}}
    if (door.get("partition_type"), door_leaves(door)) != (details.get("partition_type"), door_leaves(details)):
        door.pop("kind_name", None)
        found.append(product_name(door).lower())
    if wanted.get("complex_pattern") is not None and bool(wanted["complex_pattern"]) != bool(details.get("complex_pattern")):
        found.append("сложный рисунок перемычек" if wanted["complex_pattern"] else "без сложного рисунка")
    if isinstance(wanted.get("services"), dict):
        had = details.get("services") or {}
        found += [f"услуга «{service_name({'name': prices[key]['name'], 'count': count})}»"
                  for key, count in wanted["services"].items() if key in prices and count != had.get(key)]
        found += [f"без услуги «{prices[key]['name']}»" for key in had
                  if key in prices and prices[key].get("is_active", True) and key not in wanted["services"]]
    for key, label in (("width_a", "ширина"), ("width_b", "боковая стена"), ("width_c", "вторая боковая стена"),
                       ("height", "высота")):
        try:
            if wanted.get(key) and abs(float(wanted[key]) - float(details.get(key) or 0)) > 0.001:
                found.append(f"{label} {_number(wanted[key])} м")
        except (TypeError, ValueError):
            continue
    if wanted.get("ceiling_gap_mm") not in (None, "") and ceiling_gap({**details, **wanted}) != ceiling_gap(details):
        found.append(ceiling_gap({**details, **wanted}))
    named = {key: wanted[key] for key in ("door_wall", "door_at", "door_section", "door_full_height")
             if wanted.get(key) or wanted.get(key) is False}
    if named.get("door_at"):  # The words of the dialogue. The order keeps them in its own form, or not at all.
        named["door_at"] = normalize_render_params({**details, **named}).get("door_at")
    elif details.get("door_at") in ("left", "right") and is_another_wall(details, {**details, **named}):
        named["door_at"] = None  # It was said about the previous wall.
    place = door_place({**door, **named})
    if named and place and place != door_place(details):
        found.append(f"дверь {place}")
    if wanted.get("swing_handle") and (side := handle_place(normalize_render_params(
            {**door, "swing_handle": wanted["swing_handle"]}))) and side != handle_place({**details, "add_handle": True}):
        found.append(side)
    doors = {key: wanted[key] for key in ("door_wall", "more_doors", "slide_on_wall") if wanted.get(key) is not None}
    if (extras := door_extras(normalize_render_params({**door, **doors}))) and extras != door_extras(details):
        found.append(extras)
    return ", ".join(found)


_BARS = ("rows", "cols", *(f"{kind}_{side}" for side in ("front", "side", "left", "right") for kind in ("rows", "cols")))
_HANDLE = ("handle_sections", "handle_wall", "handle_position", "handle_side")


def difference(old: dict, old_price: dict, new: dict, new_price: dict) -> str:
    """What changed inside one order, for the master: «стекло прозрачное → серое, добавили ручку»."""
    found = []
    before, after = product_name(old), product_name(new)
    if before != after:
        found.append(f"{before.lower()} → {after.lower()}")
    if old.get("shape") != new.get("shape"):
        found.append(f"форма {str(old.get('shape') or '—').lower()} → {str(new.get('shape') or '—').lower()}")
    for key, label in (("width_a", "ширина"), ("width_b", "боковая стена"), ("width_c", "вторая боковая стена"), ("height", "высота")):
        a, b = float(old.get(key) or 0), float(new.get(key) or 0)
        if abs(a - b) > 0.001:
            found.append(f"{label} {_number(a)} → {_number(b)} м" if a and b else f"{label} {_number(b)} м" if b else f"без {label}")
    gaps = [ceiling_gap(details) for details in (old, new)]
    if gaps[0] != gaps[1] and gaps[1]:
        found.append(gaps[1])
    places = [door_place(details) for details in (old, new)]
    same_kind = len({str(details.get("partition_type")).split("_")[0] for details in (old, new)}) == 1
    if places[0] != places[1] and (places[1] or same_kind):  # Another way of opening has said it already.
        found.append(f"дверь {places[1]}" + (f" (было {places[0]})" if places[0] else "") if places[1]
                     else "место двери не указано")
    extras = [door_extras(details) for details in (old, new)]
    if extras[0] != extras[1] and (extras[1] or same_kind):  # Without sliding leaves nobody asks where they go.
        found.append(extras[1] or ("створки едут внутри проёма" if on_wall(old) else "других дверей нет"))
    if (old.get("pane_width") or 0) != (new.get("pane_width") or 0):
        found.append(f"створки по {_number(new['pane_width'])} м" if new.get("pane_width") else "ширина створок не указана")
    for key, kind, label in (("glass_type", "glass", "стекло"), ("frame_color", "frame", "профиль")):
        names = [str(((price.get("materials") or {}).get(f"{kind}_{details.get(key)}") or {}).get("name") or details.get(key)).lower()
                 for details, price in ((old, old_price), (new, new_price))]
        if str(old.get(key)) != str(new.get(key)):
            found.append(f"{label} {names[0]} → {names[1]}")
    if _matting(old) != _matting(new):
        found.append(f"{_matting(old)} → {_matting(new)}")
    if (side := handle_place(new)) and (not same_kind or side != handle_place(old)):
        found.append(f"добавили ручку: {side.removeprefix('ручка ')}" if same_kind and old.get("add_handle") is False else side)
    elif bool(old.get("add_handle")) != bool(new.get("add_handle")) and (same_kind or old.get("partition_type") != "swing"):
        # The handle of a hinged door goes away together with the door.
        found.append("добавили ручку" if new.get("add_handle") else "убрали ручку")
    elif same_kind and new.get("add_handle") and new.get("partition_type") != "swing" and any(old.get(key) != new.get(key) for key in _HANDLE):
        found.append("ручка в другом месте")
    if before == after and any((old.get(key) or None) != (new.get(key) or None) for key in _BARS):
        found.append("другие перемычки")
    if bool(old.get("complex_pattern")) != bool(new.get("complex_pattern")):
        found.append("добавили сложный рисунок" if new.get("complex_pattern") else "убрали сложный рисунок")
    services = [{line["name"]: line for line in (price.get("details") or {}).get("services") or []}
                for price in (old_price, new_price)]
    found += [f"добавили «{service_name(line)}»" for name, line in services[1].items() if name not in services[0]]
    found += [f"«{service_name(services[0][name])}» → «{service_name(line)}»" for name, line in services[1].items()
              if name in services[0] and "count" in services[0][name] and services[0][name]["count"] != line.get("count")]
    found += [f"убрали «{name}»" for name in services[0] if name not in services[1]]
    return ", ".join(found) or "пересчитали по нынешним ценам"


def price_label(price):
    if price.get("on_request"):
        return "мастер назовёт после замера"
    result = f"{price.get('total_price', '—')} {price.get('currency', 'USD')}"
    if price.get("total_kgs") is not None and price.get("usd_kgs"):
        result += f" · {som(price)} сом (1 USD = {_number(price['usd_kgs'])} сом)"
    return result


def som(price: dict) -> str:
    """The sum in som, rounded in the same way everywhere."""
    return _number(int(Decimal(str(price["total_kgs"])).quantize(Decimal(1), rounding=ROUND_HALF_UP)))


def price_lines(price: dict) -> list[tuple[str, float]]:
    """What the sum consists of: the same lines in the chat, on the page of the client and in the cabinet. They add up to the total."""
    details = price.get("details") or {}
    rate, item = details.get("base_rate_per_sqm"), details.get("item_price")
    if rate and item:
        more, area = details["extra_sqm"], details["area_sq_m"]
        over = f" сверх {_number(area - more)} м²" if area > more else ""
        base = [("изделие", item), (f"{_number(more)} м²{over} по {_number(rate)} $", details["base_price"] - item)]
    else:
        base = [(f"{_number(details['area_sq_m'])} м² по {_number(rate)} $" if rate and details.get("area_sq_m") else "изделие",
                 details.get("base_price"))]
    lines = [*base, ("цвет и фактура стекла", details.get("glass_price")),
             ({"matting_stripes": "матовые полосы", "matting_logo": "матовый рисунок"}.get(details.get("matting"), "матовое стекло"),
              details.get("matting_price")),
             ("сложный рисунок", details.get("complex_pattern_price")), ("цвет профиля", details.get("frame_surcharge")),
             ("ручка", details.get("handle_price")), ("скидка за объём", -(details.get("volume_discount") or 0)),
             *((f"{line['name'][:1].lower()}{service_name(line)[1:]}", line.get("amount")) for line in details.get("services") or [])]
    return [(name, round(float(amount), 2)) for name, amount in lines if amount]


def _number(value) -> str:
    value = round(float(value), 2)
    text = f"{value:,.0f}" if value == int(value) else f"{value:,.2f}".rstrip("0")
    return text.replace(",", " ").replace(".", ",")


VISIT_OFFER = "Если нравится, пришлём мастера на замер. Когда вам удобно?"


PICTURE_SOON = "Как это будет смотреться в интерьере, пришлю сюда картинкой через несколько минут."


def quote_text(name: str, price: dict, link: str, question: str = VISIT_OFFER, picture_soon: bool = False,
               changed: bool = False, works: bool = True) -> str:
    """The message with a finished calculation: link, sum, what it consists of and one question."""
    details = price.get("details") or {}
    size = f"{name}, {_number(details['area_sq_m'])} м²." if details.get("area_sq_m") else f"{name}."
    if price.get("on_request") or price.get("total_price") is None:
        total = "Точную цену мастер назовёт после замера."
        if extra := price_lines(price):  # Only services have a sum here.
            total += f" К ней прибавятся: {', '.join(f'{name} {_number(amount)} $' for name, amount in extra)}."
    else:
        total = f"Предварительно выходит {_number(price['total_price'])} $"
        if price.get("total_kgs") is not None:
            total += f", это {som(price)} сом"
        parts = [f"{name} {_number(amount)} $" for name, amount in price_lines(price) if amount > 0]
        if details.get("base_rate_per_sqm") and not details.get("item_price") and parts:  # «7,5 м² по 150 $» says enough.
            parts[0] = price_lines(price)[0][0]
        total += "."
        if len(parts) > 1:
            total += f" Сюда входит: {', '.join(parts)}."
        if details.get("volume_discount"):
            total += f" Скидка за объём {_number(details['volume_discount'])} $ уже учтена."
    soon = f"{PICTURE_SOON}\n\n" if picture_soon else ""
    opening = "Готово, поменял. Новый расчёт по той же ссылке" if changed else (
        "Готово! Расчёт и похожие работы здесь" if works else "Готово! Расчёт здесь")
    return f"{opening}: {link}\n\n{size} {total}\n\n{soon}{question}"


async def due_followups(pool, limit: int = 100):
    """Read the last turn on demand. No automatic sales messages. Colleagues who try the bot are not clients."""
    rows = await pool.fetch("""
        SELECT c.chat_id, coalesce(nullif(c.name,''),c.first_name,'') AS name,
               msg.created_at AS last_at, msg.id AS last_id
        FROM clients c JOIN conversation_state s USING(chat_id)
        CROSS JOIN business_policy p
        CROSS JOIN LATERAL (
            SELECT id, role, created_at, followup_closed_at FROM chat_messages
            WHERE chat_id=c.chat_id ORDER BY created_at DESC, id DESC LIMIT 1
        ) msg
        WHERE p.followup_hours > 0 AND msg.role='assistant' AND msg.followup_closed_at IS NULL
          AND msg.created_at <= now() - p.followup_hours * interval '1 hour'
          AND (s.mode IN ('collecting','confirming','scheduling') OR s.collected_params ? '_rendered_order_id')
          AND NOT EXISTS (SELECT FROM measurements m WHERE m.client_chat_id=c.chat_id
              AND (m.status IN ('scheduled','confirmed') OR m.updated_at >= msg.created_at))
          AND NOT EXISTS (SELECT FROM inbound_events i WHERE i.chat_id=c.chat_id AND i.created_at > msg.created_at)
          -- The order he was asked about is settled. While he chooses one more, the state still names the old one.
          AND NOT EXISTS (SELECT FROM orders o WHERE o.request_id=s.collected_params->>'_rendered_order_id'
              AND s.collected_params->>'_another' IS DISTINCT FROM 'true'
              AND (o.status IN ('completed','cancelled')
                   OR o.status IN ('confirmed','in_progress') AND s.mode NOT IN ('collecting','confirming','scheduling')))
          AND c.chat_id <> ALL ($2::bigint[])
        ORDER BY msg.created_at LIMIT $1
    """, limit, [int(phone) for phone in settings.manager_whatsapp_numbers_list])
    return [dict(row) for row in rows]
