"""The price list as the owner keeps it in the database. Whoever counts or talks calls `reload` first: nobody works with an older one."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from typing import Any

from src.db import postgres
from src.engine import kinds, steps
from src.render.photo.layout import look_of, product
from src.utils.logger import setup_logger
from src.utils.query_parser import GLASS_ALIASES, split_matting

logger = setup_logger(__name__)

SERVICE_UNITS = {"piece": "/шт.", "sqm": "/м²", "order": " за заказ"}

DEFAULT_PRICES: dict[str, dict[str, Any]] = {
    "addon_matting_solid": {
        "id": "addon_matting_solid",
        "name": "Сплошная матировка",
        "category": "addon",
        "amount": 7,
        "currency": "USD",
        "metadata": {"unit": "sqm", "addon_type": "matting_solid"},
    },
    "addon_matting_stripes": {
        "id": "addon_matting_stripes",
        "name": "Матовая полоса с переходом",
        "category": "addon",
        "amount": 12,
        "currency": "USD",
        "metadata": {"unit": "sqm", "addon_type": "matting_stripes"},
    },
    "addon_matting_band": {
        "id": "addon_matting_band",
        "name": "Широкая матовая полоса",
        "category": "addon",
        "amount": 12,
        "currency": "USD",
        "metadata": {"unit": "sqm", "addon_type": "matting_band"},
    },
    "addon_matting_lines": {
        "id": "addon_matting_lines",
        "name": "Матовое с прозрачными полосами",
        "category": "addon",
        "amount": 12,
        "currency": "USD",
        "metadata": {"unit": "sqm", "addon_type": "matting_lines"},
    },
    "addon_matting_logo": {
        "id": "addon_matting_logo",
        "name": "Матовый рисунок",
        "category": "addon",
        "amount": 19,
        "currency": "USD",
        "metadata": {"unit": "sqm", "addon_type": "matting_logo"},
    },
    "addon_complex_pattern": {
        "id": "addon_complex_pattern",
        "name": "Сложный рисунок вставок",
        "category": "addon",
        "amount": 3,
        "currency": "USD",
        "metadata": {"unit": "sqm", "addon_type": "complex_pattern"},
    },
    "addon_handle": {
        "id": "addon_handle",
        "name": "Дверная ручка",
        "category": "addon",
        "amount": 0,
        "currency": "USD",
        "metadata": {"unit": "piece", "addon_type": "handle"},
    },
    "mod_volume_discount": {
        "id": "mod_volume_discount",
        "name": "Скидка за объём",
        "category": "discount",
        "amount": 6,
        "currency": "%",
        "metadata": {"threshold_sqm": 8, "description": "% скидка при площади > 8 м²"},
    },
}

# Named by the owner for estimates of design projects. The client chat does not offer them.
DEFAULT_PRICES.update({
    key: {"id": key, "name": name, "category": "project", "amount": amount, "currency": "USD", "metadata": {"unit": "sqm"}}
    for key, name, amount in (("project_swing", "Проекты: распашная дверь", 150), ("project_sliding_6", "Проекты: раздвижная, 5–6 створок", 160))
})


def _default_types() -> dict[str, dict[str, Any]]:
    """The standard types of migration 042."""
    return {key: {"id": key, "name": name, "look": {"group": group, "opening": opening}, "measure": "none", "note": "", "is_active": True,
                  "steps": [{"up_to": None, "per_item": None, "per_sqm": rate, "sqm_included": 0.0}] if rate else []}
            for key, (name, group, opening, rate) in kinds.STANDARD.items()}


def general_id(row: dict[str, Any]) -> str:
    """«glass_gray@type_1» replaces the surcharge «glass_gray» for the type «type_1»."""
    return row["id"].partition("@")[0]


MATTINGS = ("matting_solid", "matting_stripes", "matting_band", "matting_lines", "matting_logo")
_PROFILE_ALIASES = {"алюминий": "3", "хром": "3", "серебро": "3", "серебристый": "3", "блестящий": "3", "черный": "1", "белый": "2",
                    "бронза": "4", "бронзовый": "4", "золото": "5", "золотой": "5"}


def matting_addon(matting: str, style: str | None = None) -> str:
    """Price key of the matte finish. Each kind of stripes has its own rate."""
    return f"matting_{style}" if matting == "matting_stripes" and style in ("band", "lines") else matting


DEFAULT_MATERIALS: dict[str, dict[str, Any]] = {
    "glass_1": {
        "id": "glass_1",
        "kind": "glass",
        "name": "Прозрачное",
        "color": [0.85, 0.95, 1.0, 0.28],
        "roughness": 0.02,
        "metadata": {"source_id": "1"},
        "price_modifier": 1.0,
    },
    "glass_2": {
        "id": "glass_2",
        "kind": "glass",
        "name": "Серое",
        "color": [0.45, 0.5, 0.55, 0.35],
        "roughness": 0.04,
        "metadata": {"source_id": "2"},
        "price_modifier": 1.0,
    },
    "glass_3": {
        "id": "glass_3",
        "kind": "glass",
        "name": "Бронза",
        "color": [0.65, 0.45, 0.28, 0.35],
        "roughness": 0.04,
        "metadata": {"source_id": "3"},
        "price_modifier": 1.0,
    },
    "glass_4": {
        "id": "glass_4",
        "kind": "glass",
        "name": "Рифлёное",
        "color": [0.8, 0.9, 0.95, 0.42],
        "roughness": 0.22,
        "metadata": {"source_id": "4"},
        "price_modifier": 1.0,
    },
    "frame_1": {
        "id": "frame_1",
        "kind": "frame",
        "name": "Чёрный матовый",
        "color": [0.05, 0.05, 0.05, 1.0],
        "roughness": None,
        "metadata": {"source_id": "1"},
        "price_modifier": 1.0,
    },
    "frame_2": {
        "id": "frame_2",
        "kind": "frame",
        "name": "Белый глянцевый",
        "color": [0.95, 0.95, 0.92, 1.0],
        "roughness": None,
        "metadata": {"source_id": "2"},
        "price_modifier": 1.04,
    },
    "frame_3": {
        "id": "frame_3",
        "kind": "frame",
        "name": "Алюминий",
        "color": [0.65, 0.65, 0.62, 1.0],
        "roughness": None,
        "metadata": {"source_id": "3"},
        "price_modifier": 1.0,
    },
    "frame_4": {
        "id": "frame_4",
        "kind": "frame",
        "name": "Бронза",
        "color": [0.5, 0.32, 0.18, 1.0],
        "roughness": None,
        "metadata": {"source_id": "4"},
        "price_modifier": 1.04,
    },
    "frame_5": {
        "id": "frame_5",
        "kind": "frame",
        "name": "Золото",
        "color": [0.95, 0.72, 0.25, 1.0],
        "roughness": None,
        "metadata": {"source_id": "5"},
        "price_modifier": 1.04,
    },
}


def material_prices(material: dict[str, Any], framed: float | None = None, frameless: float | None = None,
                    percent: float | None = None) -> list[dict[str, Any]]:
    """Price rows that belong to one glass or profile colour.

    Glass: a surcharge per square metre over clear glass, separately for framed partitions and for showers and frameless
    glass. "unset" is not zero: until the owner names a price, the client hears it after the visit.
    """
    code, name = material["id"].split("_", 1)[1], material["name"]
    if material["kind"] == "frame":
        return [{"id": f"frame_price_{code}", "name": f"{name}, профиль", "category": "frame", "amount": percent or 0,
                 "currency": "%", "material_id": material["id"], "metadata": {}}]
    if material["kind"] != "glass" or code == "1":
        return []
    old_ids = {"2": "glass_gray", "3": "glass_bronze", "4": "glass_fluted"}
    return [
        {"id": key, "name": f"{name}, {label}", "category": "glass", "amount": amount or 0, "currency": "USD", "material_id": material["id"],
         "metadata": {"scope": scope, "unit": "sqm", **({"unset": True} if amount is None else {})}}
        for key, label, scope, amount in (
            (f"glass_framed_{code}", "в профиле", "framed", framed),
            (old_ids.get(code, f"glass_frameless_{code}"), "душевые и цельное стекло", "frameless", frameless))]


# The printed list: gray and bronze cost as clear glass, fluted is 20 USD/m² more, white, bronze and gold profiles +4%.
for _material in DEFAULT_MATERIALS.values():
    DEFAULT_PRICES.update({row["id"]: row for row in material_prices(
        _material, framed=20 if _material["id"] == "glass_4" else 0,
        percent=0 if _material["price_modifier"] == 1.0 else 4)})


def _default_prices() -> dict[str, dict[str, Any]]:
    return deepcopy(DEFAULT_PRICES)


def _default_materials() -> dict[str, dict[str, Any]]:
    return deepcopy(DEFAULT_MATERIALS)


class PricingCache:
    def __init__(self):
        self._prices: dict[str, dict[str, Any]] = _default_prices()  # Surcharges, services and the discount.
        self._published = set(self._prices)
        self._own: dict[tuple[str, str], dict[str, Any]] = {}  # (general surcharge, type): the surcharge that replaces it there.
        self._types: dict[str, dict[str, Any]] = _default_types()
        self._materials: dict[str, dict[str, Any]] = _default_materials()

    async def reload(self, pool) -> None:
        prices_rows = await postgres.get_prices(pool)
        types = await postgres.get_types(pool)
        materials_rows = await postgres.get_materials(pool)
        self._types = {row["id"]: row for row in types}
        self._own = {(general_id(row), row["type_id"]): row for row in prices_rows if row.get("type_id") and row["is_active"]}
        general = [row for row in prices_rows if not row.get("type_id")]
        self._prices = _default_prices()
        self._prices.update({row["id"]: row for row in general})
        self._published = {row["id"] for row in general if row.get("is_active", True)}
        # A missing default may have been deliberately archived in the CMS.
        self._materials = {
            row["id"]: row for row in materials_rows
            if row.get("is_active", True) and not row.get("pending_codegen")
            and row["id"].startswith(f"{row['kind']}_")
        }
        logger.info(
            "pricing_cache_reloaded",
            extra={"types": len(self._types), "prices": len(self._prices), "materials": len(self._materials)},
        )

    def require_available(self, glass, frame):
        for key in (f"glass_{glass}", f"frame_{frame}"):
            if key not in self._materials:
                raise ValueError("Этого стекла или цвета сейчас нет в наличии. Подобрать похожее?")

    def unavailable_fields(self, params: dict) -> list[str]:
        return [
            field for field, kind in (("glass_type", "glass"), ("frame_color", "frame"))
            if params.get(field) not in (None, "") and f"{kind}_{params[field]}" not in self._materials
        ] + ["kind"] * self.is_gone(params.get("kind"))

    def is_gone(self, kind) -> bool:
        """The owner has taken this type off sale."""
        return kind in self._types and not self._types[kind]["is_active"]

    def not_on_sale(self, fields: list[str], params: dict) -> str:
        """The question to a client who has chosen something that is gone."""
        if "kind" in fields:
            return f"{self.price_name(params['kind'])} мы сейчас не делаем. Подобрать похожее?"
        return "Этого стекла или цвета сейчас нет в наличии. Подобрать похожее?"

    def price_name(self, key: str) -> str:
        row = self._types.get(key) or self._prices.get(key)
        return f"«{row['name']}»" if row else key

    def lost_services(self, params: dict) -> list[str]:
        """Services that the client asked for and that are no longer offered."""
        asked = params.get("services")
        return [key for key in asked if key not in {row["id"] for row in self.services()}] if isinstance(asked, dict) else []

    def named_row(self, value, params: dict) -> str | None:
        """Id of a type or a service by its id or its name. The model also repeats our own notes: «id («name»)»."""
        rows = self._types | {key: row for key, row in self._prices.items() if row["category"] == "service"}
        value = str(value).strip().removeprefix("kind=")
        if (key := re.split(r"[\s:(«]", value, maxsplit=1)[0]) in rows:
            return key
        for text in (value, value.partition(" (")[0].strip()):
            name = text.strip("«»\"").casefold().replace("ё", "е")
            same = [key for key, row in rows.items() if row["name"].casefold().replace("ё", "е") == name]
            # «Без двери» may be both a partition and a shower, and «Раздвижная, 3 створки» in a talk about a shower is no partition.
            if len(same) > 1 or same and same[0] in kinds.STANDARD:
                same = [key for key in same if rows[key].get("look", {}).get("group") == kinds.group_of(params)]
            if len(same) == 1:
                return same[0]
        return None

    def resolve(self, kind: str, value) -> str | None:
        """Code of a material on sale by its code, id or name. The model also repeats our own notes: «2 (Серое)»."""
        return self._resolve(kind, value) or self._resolve(kind, str(value or "").partition(" (")[0])

    def _resolve(self, kind: str, value) -> str | None:
        """The names of the owner come before the words of the first catalogue."""
        text = " ".join(str(value or "").casefold().replace("ё", "е").replace("стекло", "").replace("профиль", "").split())
        code = text.removeprefix(f"{kind}_")
        if f"{kind}_{code}" in self._materials:
            return code
        codes = [key.split("_", 1)[1] for key, row in self._materials.items() if row["kind"] == kind]
        names = {known: self._name(kind, known) for known in codes}
        exact = [known for known, name in names.items() if name == text]
        alike = [known for known, name in names.items() if len(text) > 3 and text in name]
        if exact or len(alike) == 1:
            return (exact or alike)[0]
        # A word of the first catalogue counts while its material is still the same by name: grey renamed to blue is no «графит».
        words = GLASS_ALIASES if kind == "glass" else _PROFILE_ALIASES
        old = words.get(text)
        return old if any(word in names.get(old, "") for word, known in words.items() if known == old) else None

    def client_words(self) -> str:
        """What clients call the materials on sale when the names of the owner do not say it."""
        hints = []
        for kind, field, words in (("glass", "glass_type", ("графит", "тонированное", "чёрное", "тёмное", "коричневое")),
                                   ("frame", "frame_color", ("хром", "серебристый", "блестящий"))):
            found: dict[str, list[str]] = {}
            for word in words:
                if (code := self.resolve(kind, word)) and word.replace("ё", "е") not in self._name(kind, code):
                    found.setdefault(code, []).append(f"«{word}»")
            hints += [f"{', '.join(said)} — это {field}={code} {json.dumps(self._materials[f'{kind}_{code}']['name'], ensure_ascii=False)}"
                      for code, said in found.items()]
        return "Клиент может сказать иначе: " + "; ".join(hints) if hints else ""

    def _name(self, kind: str, code: str) -> str:
        return self._materials[f"{kind}_{code}"]["name"].casefold().replace("ё", "е")

    @property
    def types(self) -> dict[str, dict[str, Any]]:
        return self._types

    def _on_sale(self, on_sale: bool = True) -> list[dict[str, Any]]:
        return [row for row in self._types.values() if row["is_active"] == on_sale]

    def _closest(self, params: dict, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        fitting = [(close, row) for row in rows if (close := kinds.closeness(row["look"], params)) is not None]
        return max(fitting, key=lambda one: one[0])[1] if fitting else None

    def product_row(self, params: dict) -> dict[str, Any] | None:
        """The type of this partition: the one that the client has named, otherwise the closest description. No two types have one look."""
        own = self._types.get(params.get("kind"))
        if own and own["is_active"] and kinds.closeness(own["look"], params) is not None:
            return own
        return self._closest(params, self._on_sale())

    def price_step(self, params: dict) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The type of this partition and the step of its price for these sizes."""
        row = self.product_row(params)
        return row, steps.step_for(row, params) if row else None

    def sold_row(self, details: dict, price: dict) -> str | None:
        """Id of the type that has counted this order. What the owner adds later is no reason to count it again."""
        known = ((price.get("details") or {}).get("product") or {}).get("id") or details.get("kind")
        if known:
            return known
        # An order from before the types has no mark. The standard ones counted all of them.
        row = self._closest(details, [row for key, row in self._types.items() if key in kinds.STANDARD])
        return row["id"] if row else None

    def kind_look(self, kind) -> dict[str, str] | None:
        """Look of a type that the client has named. None: there is no such type on sale."""
        return self._types[kind]["look"] if kind in self._types and self._types[kind]["is_active"] else None

    def settle(self, params: dict) -> dict:
        """The named kind brings its opening and form along, and a glass that is matte itself is not frosted once more."""
        look = self.kind_look(params.get("kind"))
        params = kinds.adapt(params, look) if look else params
        if params.get("matting") == "matting_solid" and self.look("glass", params.get("glass_type") or "1") == "matte":
            params = {**params, "matting": "none"}
        if params.get("complex_pattern") and not self.framed(params):
            params = {**params, "complex_pattern": False}  # Bars are only in a metal profile.
        return params

    def require_quotable(self, params: dict) -> None:
        """Do not use compatibility defaults for a missing row in a live quote."""
        if gone := self.unavailable_fields(params):
            raise ValueError(self.not_on_sale(gone, params))
        self.require_available(params.get("glass_type"), params.get("frame_color"))
        if (self.kind_look(params.get("kind")) or {}).get("opening") == "other":
            raise ValueError(f"{self.price_name(params['kind'])} считает сам мастер. Передать ему ваши размеры?")
        matting = params.get("matting")
        if params.get("partition_type") not in kinds.DRAWN:
            raise ValueError("Давайте уточним, как открывается дверь: раздвижная, распашная или без двери?")
        if matting not in ("none", "matting_solid", "matting_stripes", "matting_logo"):
            raise ValueError("Давайте уточним стекло: прозрачное или матовое?")
        if not self.product_row(params) and self._closest(params, self._on_sale(False)):
            raise ValueError("Такой вариант мы сейчас не делаем. Подобрать похожий?")
        if matting != "none" and f"addon_{matting_addon(matting, params.get('matting_style'))}" not in self._published:
            raise ValueError("Такую матировку мы сейчас не делаем. Подобрать другую?")
        if params.get("complex_pattern") and "addon_complex_pattern" not in self._published:
            raise ValueError("Сложный рисунок мы сейчас не делаем. Посчитать с ровной сеткой?")
        if self.is_on_request(params):
            return
        required = {"mod_volume_discount"} | ({"addon_handle"} if self.pays_handle(params) else set())
        if self.frame_percent(params["frame_color"]) is None or any(
                key not in self._published or self._prices[key]["currency"] != DEFAULT_PRICES[key]["currency"]
                for key in required):
            raise ValueError("На этот вариант у меня сейчас нет цены, её нужно уточнить у мастера. Посчитать пока похожий?")

    @property
    def prices(self) -> dict[str, dict[str, Any]]:
        return self._prices

    @property
    def materials(self) -> dict[str, dict[str, Any]]:
        return self._materials

    def look(self, kind: str, code) -> str:
        """Surface that the owner has chosen for a glass or a profile colour."""
        row = self._materials.get(f"{kind}_{code}") or {}
        return (row.get("metadata") or {}).get("look") or look_of({}, kind, code)

    def snapshot(self, ids) -> dict[str, dict[str, Any]]:
        """What a picture needs to know about these materials."""
        result = {}
        for key in ids:
            if key not in self._materials:
                continue
            kind, code = key.split("_", 1)
            result[key] = {"name": self._materials[key]["name"], "look": self.look(kind, code),
                           **({"color": self.get_glass_color(code), "roughness": self.get_glass_roughness(code)}
                              if kind == "glass" else {"color": self.get_frame_color(code)})}
        return result

    def material_snapshot(self, params: dict) -> dict:
        return self.snapshot((f"glass_{params['glass_type']}", f"frame_{params['frame_color']}"))

    def catalog_text(self) -> str:
        """Only public, available options. Do not expose notes or arbitrary CMS metadata."""
        lines = []
        surface = {"fluted": "рифлёное", "matte": "матовое целиком"}
        for kind, label in (("glass", "Типы стекла (glass_type)"), ("frame", "Цвета профиля и фурнитуры (frame_color)")):
            choices = []
            for key, item in self._materials.items():
                if item["kind"] != kind:
                    continue
                code = key.split("_", 1)[1]
                if kind == "frame":
                    percent = self.frame_percent(code)
                    note = "цену мастер называет после замера" if percent is None else f"+{percent:g}% к цене" if percent else "без наценки"
                elif code == "1":
                    note = "входит в цену"
                else:
                    note = "; ".join(filter(None, (surface.get(self.look("glass", code)), *(f"{where}: " + (
                        "цену мастер называет после замера" if extra is None else
                        f"доплата {extra:g} USD/м²" if extra else "без доплаты") for where, extra in (
                            ("в профиле", self.glass_surcharge(code, framed=True)),
                            ("душевые и цельное стекло", self.glass_surcharge(code, framed=False)))))))
                choices.append(f"{code} — {json.dumps(item['name'], ensure_ascii=False)} ({note})")
            lines.append(f"{label}: " + (", ".join(choices) or "нет в наличии"))
        lines += filter(None, [self.client_words()])
        lines.append("Изделия и ставки с фурнитурой. Если размер решает, какая цена, она записана ступенями. Из подходящих строк верна "
                     "самая точная, форма важнее числа створок:")
        for group, title in kinds.GROUPS.items():
            for row in self._on_sale():
                look = row["look"]
                if look["group"] != group:
                    continue
                code = "" if row["id"] in kinds.STANDARD else f"kind={row['id']} "
                by_master = ". Не считай и не рисуй сам, передай мастеру через ask_master" if look["opening"] == "other" else (
                    "" if row["name"].casefold() == kinds.words(look) else f" ({kinds.words(look)})")
                lines.append(f"{title}: {code}{json.dumps(row['name'], ensure_ascii=False)}{by_master} — {steps.words(row, 'USD')}"
                             + self._own_words(row["id"]))
        # What another type counts now is still made, only under another name.
        gone = [f"{kinds.GROUPS[row['look']['group']].lower()}: {row['name']}" for row in self._on_sale(False)
                if row["look"]["opening"] == "other" or not self.product_row(kinds.params_of(row["look"]))]
        if gone:
            lines.append("Сейчас не делаем, не предлагай: " + "; ".join(gone))
        lines.append("Доплаты:")
        for key, row in self._prices.items():
            if key not in self._published or row["category"] not in ("addon", "discount"):
                continue
            meta = row.get("metadata") or {}
            name, amount = json.dumps(row["name"], ensure_ascii=False), float(row["amount"])
            if key == "mod_volume_discount":
                lines.append(f"{name} — {amount:g}% при площади больше {self.get_volume_discount()[1]:g} м²")
            elif key == "addon_handle":
                lines.append(f"{name} — " + (f"{amount:g} USD/шт. у раздвижных в профиле, у остальных входит в цену" if amount else "входит в цену"))
            else:
                addon = meta.get("addon_type")
                field = ", ".join(f"{k}={v}" for k, v in split_matting(addon).items()) if addon in MATTINGS else f"{addon}=true"
                lines.append(f"{field} {name} — " + (f"{amount:g} USD/м²" if amount else "без доплаты"))
        services = self.services()
        if services:
            lines.append("Услуги:")
            for row in services:
                meta = row.get("metadata") or {}
                lines.append(f"{row['id']} {json.dumps(row['name'], ensure_ascii=False)} — {float(row['amount']):g} USD"
                             f"{SERVICE_UNITS.get(meta.get('unit'), '')}, "
                             + ("входит в каждый расчёт" if meta.get("mode") == "always" else "только если клиент попросит"))
        return "\n".join(lines)

    def services(self) -> list[dict[str, Any]]:
        """What the owner added to the price list and has not switched off."""
        return [row for key, row in self._prices.items() if row["category"] == "service" and key in self._published]

    @staticmethod
    def framed(params: dict) -> bool:
        return product(params)[1] == "framed"

    def pays_handle(self, params: dict) -> bool:
        """The printed list prices the handle of sliding partitions apart. All other rates include it."""
        return (bool(params.get("add_handle")) and self.framed(params) and str(params.get("partition_type")).startswith("sliding"))

    def _own_words(self, type_id: str) -> str:
        """Surcharges that differ for this type from the general ones."""
        found = [f"{row['name']} {'+' * (row['currency'] == '%')}{float(row['amount']):g}{'%' if row['currency'] == '%' else ' USD/м²'}"
                 for (key, kind), row in self._own.items() if kind == type_id and key in self._published
                 and (not row.get("material_id") or row["material_id"] in self._materials)]
        return ". Свои доплаты вместо общих: " + ", ".join(found) if found else ""

    def missing_price(self, params: dict) -> str | None:
        """Which price the owner has not named yet. None: there is a sum."""
        row, step = self.price_step(params)
        if not row:
            return "В прайсе нет такого изделия."
        if not steps.named(step):
            return f"Для этого размера не указана цена: «{row['name']}»." if row["steps"] else f"Не указана цена: «{row['name']}»."
        framed = self.framed(params)
        if self.glass_surcharge(params.get("glass_type"), framed, row["id"]) is None:
            glass = (self._materials.get(f"glass_{params.get('glass_type')}") or {}).get("name", "")
            return f"Не указана доплата за стекло «{glass}» {'в перегородках с профилем' if framed else 'в душевых и цельном стекле'}."
        return None

    def is_on_request(self, params: dict) -> bool:
        """The owner has not set the rate of the product or of its glass yet."""
        return self.missing_price(params) is not None

    def _surcharge(self, rows, type_id: str | None) -> dict[str, Any] | None:
        """The first of these general rows, or what replaces it for this type."""
        row = next((row for row in rows if row["id"] in self._published), None)
        return row and self._own.get((row["id"], type_id), row)

    def _of_material(self, material_id: str, type_id: str | None, scope: str | None = None) -> dict[str, Any] | None:
        return self._surcharge((row for row in self._prices.values() if row.get("material_id") == material_id
                                and row["metadata"].get("scope") == scope), type_id)

    def glass_surcharge(self, glass_type, framed: bool = False, type_id: str | None = None) -> float | None:
        """USD per square metre over clear glass. None: the owner has not named it."""
        code = str(glass_type or "1")
        if code == "1":
            return 0.0
        row = self._of_material(f"glass_{code}", type_id, "framed" if framed else "frameless")
        if not row or row["currency"] != "USD" or row["metadata"].get("unset"):
            return None
        return float(row["amount"])

    def frame_percent(self, frame_color, type_id: str | None = None) -> float | None:
        """Surcharge of a profile colour in percent of the sum. None: no price row."""
        row = self._of_material(f"frame_{frame_color or '1'}", type_id)
        return float(row["amount"]) if row and row["currency"] == "%" else None

    def project_rate(self, opening: str, area: float, walls: list[float]) -> tuple[float, str | None]:
        """USD per square metre in an estimate of a design project, and the type that has given it.

        There the owner prices showers like loft partitions. Zero: nobody has named the rate.
        """
        if own := {"swing": "project_swing", "sliding_5": "project_sliding_6", "sliding_6": "project_sliding_6"}.get(opening):
            return (float(self._prices[own]["amount"]) if own in self._published else 0.0), None
        size = {"shape": ("Прямая", "Г-образная", "П-образная")[len(walls) - 1], "height": area / sum(walls),
                **dict(zip(("width_a", "width_b", "width_c"), walls))}
        row, step = self.price_step({"place": "room", "system": "framed", "partition_type": opening, **size})
        if not steps.named(step):
            return 0.0, None
        # A price per item is not rounded here: ten equal ones cost ten times the price of the list.
        return (steps.base_price(step, area) / area if step["per_item"] else step["per_sqm"]), row["id"]

    def get_addon_price(self, addon_type: str, type_id: str | None = None) -> float:
        """Get addon price by addon_type metadata."""
        row = self._surcharge((row for row in self._prices.values() if row["metadata"].get("addon_type") == addon_type), type_id)
        return float(row["amount"]) if row else 0.0

    def get_volume_discount(self) -> tuple[float, float]:
        """Returns (rate_decimal, threshold_sqm)."""
        row = self._prices.get("mod_volume_discount")
        if row:
            rate = float(row["amount"]) / 100.0
            threshold = float((row.get("metadata") or {}).get("threshold_sqm", 8))
            return rate, threshold
        return 0.06, 8.0

    def get_glass_color(self, glass_type: str) -> list[float]:
        row = self._materials.get(f"glass_{glass_type}")
        return row["color"] if row and row.get("color") else [0.85, 0.85, 0.85, 0.3]

    def get_glass_roughness(self, glass_type: str) -> float:
        row = self._materials.get(f"glass_{glass_type}")
        return float(row["roughness"]) if row and row.get("roughness") is not None else 0.05

    def get_frame_color(self, frame_color: str) -> list[float]:
        row = self._materials.get(f"frame_{frame_color}")
        return row["color"] if row and row.get("color") else [0.05, 0.05, 0.05, 1.0]


pricing_cache = PricingCache()
