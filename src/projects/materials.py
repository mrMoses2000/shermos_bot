"""Glass and profile colours of design projects. A project keeps codes, everything else comes from the price list."""
from __future__ import annotations

from src.db import postgres
from src.engine.pricing_cache import PricingCache, pricing_cache
from src.projects.spec import SPECIAL, Item
from src.render.photo.layout import look_of

_CARDS = {"matte": {"name": "Матовое", "color": [0.6, 0.68, 0.68], "look": "matte"},
          "panel": {"name": "Глухая вставка", "color": [0.16, 0.18, 0.2], "look": "panel"}}
_every = PricingCache()  # Also what is off sale now: a saved project keeps its names and colours.


async def reload(pool) -> None:
    """The price list as it is now. The cabinet is another process and cannot tell us about a change."""
    await pricing_cache.reload(pool)
    _every.materials.update({row["id"]: row for row in await postgres.get_materials(pool, include_inactive=True)})


def card(kind: str, code: str, prices: PricingCache = pricing_cache) -> dict:
    """Name, colour and look of a glass or a profile colour, also when it is not sold any more."""
    if kind == "glass" and code in _CARDS:
        return _CARDS[code]
    key = f"{kind}_{code}"
    return prices.snapshot([key]).get(key) or _every.snapshot([key]).get(key) or {
        "name": "Не из прайса", "color": [0.8, 0.8, 0.8, 1.0], "look": look_of({}, kind, code)}


def small(name: str) -> str:
    """A name in the middle of a sentence. «RAL 7016» stays as it is."""
    return name[:1].lower() + name[1:] if name[1:2].islower() else name


def listed(kind: str, prices: PricingCache) -> str:
    """What the model may choose from."""
    out = []
    for key, row in prices.materials.items():
        if row["kind"] == kind:
            code = key.split("_", 1)[1]
            look = {"fluted": "рифлёное", "matte": "матовое"}.get(prices.look(kind, code), "") if kind == "glass" else ""
            out.append(f'"{code}" «{row["name"]}»' + (f" ({look})" if look and look not in row["name"].lower() else ""))
    return ", ".join(out) or "сейчас ничего нет"


def settle(item: Item, prices: PricingCache, kept: Item | None = None) -> list[str]:
    """Names become codes. Returns what is not on sale. ``kept`` is the item as it is saved: what it already has may stay."""
    allowed = {("glass", code) for code in SPECIAL}
    if kept:
        allowed |= {("frame", kept.frame), ("glass", kept.glass), *(("glass", pane) for leaf in kept.leaves for pane in leaf.panes.values())}
    wrong = []

    def code(kind: str, value: str) -> str:
        found = value if (kind, value) in allowed else prices.resolve(kind, value)
        if not found:
            wrong.append(f"{'стекла' if kind == 'glass' else 'цвета профиля'} «{value}» нет в прайсе")
        return found or value

    item.glass, item.frame = code("glass", item.glass), code("frame", item.frame)
    for leaf in item.leaves:
        leaf.panes = {place: code("glass", pane) for place, pane in leaf.panes.items()}
    return list(dict.fromkeys(wrong))


def off_sale(item: Item, prices: PricingCache) -> str:
    """Why a saved partition has no price any more, for the master. Empty: everything in it is on sale."""
    glasses = set(item.cells())
    gone = [f"стекла «{card('glass', code, prices)['name']}»" for code in sorted(glasses - SPECIAL) if f"glass_{code}" not in prices.materials]
    gone += [f"профиля «{card('frame', item.frame, prices)['name']}»"] if f"frame_{item.frame}" not in prices.materials else []
    # Without this check a finish that the owner has switched off would cost nothing.
    gone += [words for used, key, words in (("matte" in glasses, "addon_matting_solid", "сплошной матировки"),
                                            (item.pattern, "addon_complex_pattern", "сложного рисунка вставок")) if used and key not in prices._published]
    return f"{' и '.join(gone)} сейчас нет в продаже" if gone else ""
