"""Prices of project partitions by the live price list. Every surcharge stays visible as its own line."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from src.engine.pricing_cache import PricingCache
from src.projects.materials import card, off_sale
from src.projects.spec import SPECIAL, Item

OPENINGS = {"fixed": "Глухая", "swing": "Распашная", "sliding_2": "Раздвижная, 2 створки", "sliding_3": "Раздвижная, 3 створки",
            "sliding_4": "Раздвижная, 4 створки", "sliding_5": "Раздвижная, 5 створок", "sliding_6": "Раздвижная, 6 створок"}


class OffSale(ValueError):
    """The owner does not sell this material any more."""


def money(value) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"), ROUND_HALF_UP)


def _exact(value) -> Decimal:
    return Decimal(str(value))


def opening_name(item: Item) -> str:
    return OPENINGS.get(item.opening) or f"Раздвижная, {item.opening.split('_')[-1]} створок"


def _part(name: str, rate, share: float) -> tuple[str, Decimal]:
    """A surcharge for the whole area, or for the part of the glass that has it."""
    if share > 0.995:
        return name, _exact(rate)
    return f"{name}, {round(share * 100)} % стекла", money(_exact(rate) * _exact(share))


def price_item(item: Item, pc: PricingCache) -> dict:
    """One position. Raises ValueError when the owner has not named a needed rate or does not sell the material. The text is for the master."""
    if gone := off_sale(item, pc):
        raise OffSale(gone)
    shares = item.shares()
    base, type_id = pc.project_rate(item.opening, item.area, [wall.width / 1000 for wall in item.walls])
    extra = {kind: pc.glass_surcharge("1" if kind in SPECIAL else kind, framed=True, type_id=type_id) for kind in shares}
    percent = pc.frame_percent(item.frame, type_id)
    if None in extra.values() or percent is None or not base:
        raise ValueError("в прайсе нет ставки")
    rates = [(opening_name(item), _exact(base))]
    rates += [_part(f"Стекло «{card('glass', kind, pc)['name']}»", rate, shares[kind]) for kind, rate in extra.items() if rate]
    if "matte" in shares:
        rates.append(_part("Сплошная матировка", pc.get_addon_price("matting_solid", type_id), shares["matte"]))
    if item.pattern:
        rates.append(("Сложный рисунок вставок", _exact(pc.get_addon_price("complex_pattern", type_id))))
    area = _exact(item.area)
    rate = sum(value for _, value in rates)
    glass_sum = area * rate
    frame_sum = glass_sum * _exact(percent) / 100
    share, threshold = pc.get_volume_discount()
    discount = (glass_sum + frame_sum) * _exact(share) if item.area > threshold else Decimal(0)
    one = money(glass_sum + frame_sum - discount)
    return {"area": area, "rates": [(name, money(value)) for name, value in rates], "rate": money(rate), "frame_percent": _exact(percent), "frame_sum": money(frame_sum),
            "discount_percent": _exact(share) * 100 if discount else Decimal(0), "discount": money(discount),
            "one": one, "count": item.count, "total": one * item.count}


def price_project(items: list[Item], pc: PricingCache) -> dict:
    lines = [price_item(item, pc) for item in items]
    return {"lines": lines, "total": sum((line["total"] for line in lines), Decimal(0)),
            "area": sum((line["area"] * line["count"] for line in lines), Decimal(0)),
            "pieces": sum(line["count"] for line in lines)}
