"""In-memory cache for pricing config from database."""

from __future__ import annotations

import json
import time
from copy import deepcopy
from typing import Any

from src.db import postgres
from src.render.photo.layout import product
from src.utils.logger import setup_logger

logger = setup_logger(__name__)

_CACHE_TTL = 300
SERVICE_UNITS = {"piece": "/шт.", "sqm": "/м²", "order": " за заказ"}

DEFAULT_PRICES: dict[str, dict[str, Any]] = {
    "base_fixed_standard": {
        "id": "base_fixed_standard",
        "name": "Стационарная",
        "category": "base",
        "amount": 130,
        "currency": "USD",
        "metadata": {"partition_type": "fixed", "unit": "sqm"},
    },
    "base_sliding2_standard": {
        "id": "base_sliding2_standard",
        "name": "Раздвижная 2 створки",
        "category": "base",
        "amount": 150,
        "currency": "USD",
        "metadata": {"partition_type": "sliding_2", "unit": "sqm"},
    },
    "base_sliding3_standard": {
        "id": "base_sliding3_standard",
        "name": "Раздвижная 3 створки",
        "category": "base",
        "amount": 160,
        "currency": "USD",
        "metadata": {"partition_type": "sliding_3", "unit": "sqm"},
    },
    "base_sliding4_standard": {
        "id": "base_sliding4_standard",
        "name": "Раздвижная 4 створки",
        "category": "base",
        "amount": 160,
        "currency": "USD",
        "metadata": {"partition_type": "sliding_4", "unit": "sqm"},
    },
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

# Products that the printed price list does not cover. Zero means that the owner has not set a rate:
# the client then hears that the master names the price after the visit.
_EXTRA_RATES = {
    "shower_sliding": "Душевая раздвижная", "shower_swing": "Душевая с распашной дверью",
    "shower_fixed": "Неподвижное стекло для душа или ванны",
    "glass_sliding": "Цельное стекло, раздвижное", "glass_swing": "Цельное стекло с распашной дверью",
    "glass_fixed": "Цельное стекло без двери", "framed_swing": "В профиле с распашной дверью",
}
DEFAULT_PRICES.update({
    f"rate_{family}": {"id": f"rate_{family}", "name": name, "category": "base", "amount": 0, "currency": "USD",
                       "metadata": {"family": family, "unit": "sqm"}}
    for family, name in _EXTRA_RATES.items()
})

# Named by the owner for estimates of design projects. The client chat does not offer them.
DEFAULT_PRICES.update({
    key: {"id": key, "name": name, "category": "project", "amount": amount, "currency": "USD", "metadata": {"unit": "sqm"}}
    for key, name, amount in (("project_swing", "Проекты: распашная дверь", 150), ("project_sliding_6", "Проекты: раздвижная, 5–6 створок", 160))
})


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
                 "currency": "%", "metadata": {"material": material["id"]}}]
    if material["kind"] != "glass" or code == "1":
        return []
    old_ids = {"2": "glass_gray", "3": "glass_bronze", "4": "glass_fluted"}
    return [
        {"id": key, "name": f"{name}, {label}", "category": "glass", "amount": amount or 0, "currency": "USD",
         "metadata": {"material": material["id"], "scope": scope, "unit": "sqm", **({"unset": True} if amount is None else {})}}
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
    def __init__(self, ttl: int = _CACHE_TTL):
        self._ttl = ttl
        self._prices: dict[str, dict[str, Any]] = _default_prices()
        self._published = set(self._prices)
        self._materials: dict[str, dict[str, Any]] = _default_materials()
        self._loaded_at: float = 0.0

    def is_stale(self) -> bool:
        return time.monotonic() - self._loaded_at > self._ttl

    async def ensure_loaded(self, pool) -> None:
        if self._prices and self._materials and not self.is_stale():
            return
        await self.reload(pool)

    async def reload(self, pool) -> None:
        prices_rows = await postgres.get_prices(pool)
        materials_rows = await postgres.get_materials(pool)
        self._prices = _default_prices()
        self._prices.update({row["id"]: row for row in prices_rows})
        self._published = {row["id"] for row in prices_rows if row.get("is_active", True)}
        # A missing default may have been deliberately archived in the CMS.
        self._materials = {
            row["id"]: row for row in materials_rows
            if row.get("is_active", True) and not row.get("pending_codegen")
            and row["id"].startswith(f"{row['kind']}_")
        }
        self._loaded_at = time.monotonic()
        logger.info(
            "pricing_cache_reloaded",
            extra={"prices": len(self._prices), "materials": len(self._materials)},
        )

    def require_available(self, glass, frame):
        for key in (f"glass_{glass}", f"frame_{frame}"):
            if key not in self._materials:
                raise ValueError("Этого стекла или цвета сейчас нет в наличии. Подобрать похожее?")

    def unavailable_fields(self, params: dict) -> list[str]:
        return [
            field for field, kind in (("glass_type", "glass"), ("frame_color", "frame"))
            if params.get(field) not in (None, "") and f"{kind}_{params[field]}" not in self._materials
        ]

    def require_quotable(self, params: dict) -> None:
        """Do not use compatibility defaults for a missing row in a live quote."""
        self.require_available(params.get("glass_type"), params.get("frame_color"))
        construction = params.get("partition_type")
        matting = params.get("matting")
        if (construction not in ("fixed", "swing", "sliding_2", "sliding_3", "sliding_4")
                or matting not in ("none", "matting_solid", "matting_stripes", "matting_logo")):
            raise ValueError("Давайте уточним: как открывается и стекло прозрачное или матовое?")
        if self.is_on_request(params):
            return
        required = {self.rate_id(params), "mod_volume_discount"}
        if matting != "none":
            required.add(f"addon_{matting_addon(matting, params.get('matting_style'))}")
        if params.get("add_handle") and not self.family(params):
            required.add("addon_handle")
        if params.get("complex_pattern"):
            required.add("addon_complex_pattern")
        if self.frame_percent(params["frame_color"]) is None or any(
                key not in self._published or self._prices[key]["currency"] != DEFAULT_PRICES[key]["currency"]
                for key in required):
            raise ValueError("На этот вариант у меня сейчас нет цены, её нужно уточнить у мастера. Посчитать пока похожий?")

    @property
    def materials(self) -> dict[str, dict[str, Any]]:
        return self._materials

    def material_snapshot(self, params: dict) -> dict:
        glass, frame = params["glass_type"], params["frame_color"]
        return {
            f"glass_{glass}": {
                "name": self._materials[f"glass_{glass}"]["name"],
                "color": self.get_glass_color(glass),
                "roughness": self.get_glass_roughness(glass),
            },
            f"frame_{frame}": {
                "name": self._materials[f"frame_{frame}"]["name"],
                "color": self.get_frame_color(frame),
            },
        }

    def catalog_text(self) -> str:
        """Only public, available options. Do not expose notes or arbitrary CMS metadata."""
        lines = []
        for kind, label in (("glass", "Типы стекла"), ("frame", "Цвета профиля")):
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
                    note = "; ".join(f"{where}: " + (
                        "цену мастер называет после замера" if extra is None else
                        f"доплата {extra:g} USD/м²" if extra else "без доплаты") for where, extra in (
                            ("в профиле", self.glass_surcharge(code, framed=True)),
                            ("душевые, цельное стекло и распашные двери", self.glass_surcharge(code, framed=False))))
                choices.append(f"{code} — {json.dumps(item['name'], ensure_ascii=False)} ({note})")
            lines.append(f"{label}: " + (", ".join(choices) or "нет в наличии"))
        lines.append("Действующие ставки:")
        for key, row in self._prices.items():
            if key not in self._published or row["category"] in ("glass", "frame", "service", "project", "shower"):
                continue
            meta = row.get("metadata") or {}
            if meta.get("family"):
                price = f"{row['amount']} {row['currency']}/м² с фурнитурой" if float(row["amount"]) else (
                    "цену мастер называет после замера")
                lines.append(f"{row['name']} — {price}")
                continue
            unit = {"piece": "/шт.", "sqm": "/м²"}.get(meta.get("unit"), "")
            note = f" (только при площади > {self.get_volume_discount()[1]:g} м²)" if key == "mod_volume_discount" else ""
            name = json.dumps(row["name"], ensure_ascii=False)
            lines.append(f"{key} {name} — " + ("входит в цену" if key == "addon_handle" and not float(row["amount"]) else
                                               f"{row['amount']} {row['currency']}{unit}{note}"))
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
    def family(params: dict) -> str | None:
        """Rate family outside the printed price list. None: a framed partition from the list."""
        place, system = product(params)
        kind = str(params.get("partition_type") or "sliding_2")
        if system == "framed" and kind != "swing":
            return None
        opening = "sliding" if kind.startswith("sliding") else kind
        return ("shower_" if place == "bathroom" else "framed_" if system == "framed" else "glass_") + opening

    def rate_id(self, params: dict) -> str:
        family = self.family(params)
        return f"rate_{family}" if family else self._base_id(params.get("partition_type"))

    def is_on_request(self, params: dict) -> bool:
        """The owner has not set the rate of the product or of its glass yet."""
        family = self.family(params)
        if self.glass_surcharge(params.get("glass_type"), framed=not family) is None:
            return True
        if not family:
            return False
        row = self._prices.get(self.rate_id(params)) or {}
        return (self.rate_id(params) not in self._published or row.get("currency") != "USD"
                or not float(row.get("amount") or 0))

    def _of_material(self, material_id: str, scope: str | None = None) -> dict[str, Any] | None:
        return next((row for key, row in self._prices.items() if key in self._published
                     and (row.get("metadata") or {}).get("material") == material_id
                     and (row["metadata"].get("scope") == scope)), None)

    def glass_surcharge(self, glass_type, framed: bool = False) -> float | None:
        """USD per square metre over clear glass. None: the owner has not named it."""
        code = str(glass_type or "1")
        if code == "1":
            return 0.0
        row = self._of_material(f"glass_{code}", "framed" if framed else "frameless")
        if not row or row["currency"] != "USD" or row["metadata"].get("unset"):
            return None
        return float(row["amount"])

    def frame_percent(self, frame_color) -> float | None:
        """Surcharge of a profile colour in percent of the sum. None: no price row."""
        row = self._of_material(f"frame_{frame_color or '1'}")
        return float(row["amount"]) if row and row["currency"] == "%" else None

    @staticmethod
    def _base_id(partition_type: str) -> str:
        return f"base_{(partition_type or 'sliding_2').replace('_', '')}_standard"

    def get_base_rate(self, partition_type: str) -> float:
        """USD per square metre of a framed partition with clear glass."""
        return float((self._prices.get(self._base_id(partition_type)) or self._prices["base_sliding2_standard"])["amount"])

    def project_rate(self, opening: str) -> float:
        """USD per square metre in an estimate of a design project: there the owner prices showers like loft partitions."""
        own = {"swing": "project_swing", "sliding_5": "project_sliding_6", "sliding_6": "project_sliding_6"}.get(opening)
        if own:
            return float(self._prices[own]["amount"])
        return self.get_base_rate(opening) if opening in ("fixed", "sliding_2", "sliding_3", "sliding_4") else 0.0  # Nobody named it.

    def get_family_rate(self, family: str) -> float:
        return float(self._prices[f"rate_{family}"]["amount"])

    def get_addon_price(self, addon_type: str) -> float:
        """Get addon price by addon_type metadata."""
        for row in self._prices.values():
            meta = row.get("metadata") or {}
            if meta.get("addon_type") == addon_type:
                return float(row["amount"])
        return 0.0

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
