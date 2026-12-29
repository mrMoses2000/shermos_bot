"""Types of partitions in the price list.

A type says by its look which partitions it is for: the group, the way it opens and, if the owner wants a price of its own,
the form. The owner adds types with words from the lists below, because only these can be drawn. The closest description
wins: the form counts more than the number of leaves. What a type costs is in `steps.py`.
"""
from __future__ import annotations

from src.render.photo.layout import PENTAGON, door_leaves, on_wall, product

GROUPS = {"framed": "В профиле", "glass": "Цельное стекло", "shower": "Душевая", "bath": "На ванну"}
_SLIDING = {f"sliding_{n}": f"Раздвижная, {n} {'створок' if n > 4 else 'створки'}" for n in range(2, 7)}
OPENINGS = {"fixed": "Без двери", "sliding": "Раздвижная, любое число створок", **_SLIDING,
            "swing": "Распашная дверь", "swing_2": "Распашная дверь из двух створок",
            "other": "Другое: бот не рисует и не считает, только называет цену"}
FORMS = {"straight": "Прямая", "corner": "Угловая, две стены", "niche": "П-образная, три стены", "on_wall": "Створки едут вдоль стены",
         "corner_entry": "Угловая, двери сходятся в углу", "pentagon": "Пятиугольная, со скошенным углом"}
DRAWN = ("fixed", "swing", *_SLIDING)  # Values of `partition_type`.
_SHAPES = {"straight": "Прямая", "corner": "Г-образная", "niche": "П-образная", "pentagon": PENTAGON}
_FORMS_OF = {"framed": ("straight", "corner", "niche", "on_wall"), "glass": ("straight", "corner", "niche", "on_wall"),
             "shower": ("straight", "corner", "corner_entry", "niche", "pentagon"), "bath": ("straight", "corner", "corner_entry")}
# In a bathroom a leaf slides behind a fixed glass, so people count doors there and not leaves.
_DOORS = {**OPENINGS, "sliding": "Раздвижная, любое число дверей", "sliding_2": "Раздвижная, одна дверь", "sliding_4": "Раздвижная, две двери"}
_OPENINGS_OF = {"framed": OPENINGS, "glass": OPENINGS,
                "shower": {key: name for key, name in _DOORS.items() if key not in ("sliding_5", "sliding_6")},
                "bath": {key: name for key, name in _DOORS.items() if key not in ("sliding_3", "sliding_5", "sliding_6", "swing_2")}}
# The size that may choose the step of a price. "side" is the longer side of a corner.
_MEASURES = {"straight": ("none", "width", "area"), "on_wall": ("none", "width", "area"), "corner": ("none", "side", "area"),
             "corner_entry": ("none", "side", "area"), "pentagon": ("none", "side", "area")}

# The printed list and the general types: id, name, group, opening, USD per square metre. No sum: the master names the price.
STANDARD = {key: about for key, *about in (
    ("base_fixed_standard", "Без двери", "framed", "fixed", 130),
    ("base_sliding2_standard", "Раздвижная, 2 створки", "framed", "sliding_2", 150),
    ("base_sliding3_standard", "Раздвижная, 3 створки", "framed", "sliding_3", 160),
    ("base_sliding4_standard", "Раздвижная, 4 створки", "framed", "sliding_4", 160),
    ("rate_framed_swing", "Распашная дверь", "framed", "swing", None),
    ("rate_glass_fixed", "Цельное стекло без двери", "glass", "fixed", None),
    ("rate_glass_sliding", "Цельное стекло, раздвижное", "glass", "sliding", None),
    ("rate_glass_swing", "Цельное стекло с распашной дверью", "glass", "swing", None),
    ("rate_shower_fixed", "Неподвижное стекло для душа", "shower", "fixed", None),
    ("rate_shower_sliding", "Душевая раздвижная", "shower", "sliding", None),
    ("rate_shower_swing", "Душевая с распашной дверью", "shower", "swing", None),
    ("rate_bath_fixed", "Шторка на ванну", "bath", "fixed", None),
    ("rate_bath_sliding", "Раздвижная шторка на ванну", "bath", "sliding", None),
    ("rate_bath_swing", "Шторка на ванну с распашной дверью", "bath", "swing", None))}


def fits(opening: str, form: str) -> bool:
    """Whether such a product can be drawn."""
    sliding = opening.startswith("sliding")
    return {"corner_entry": opening in ("sliding", "sliding_4"), "on_wall": sliding,
            "pentagon": opening == "swing"}.get(form, True) or opening == "other"


def measures(form: str | None) -> tuple[str, ...]:
    return _MEASURES.get(form or "", ("none", "area"))


def lists() -> dict:
    """What the owner chooses from."""
    return {group: {"name": name,
                    "openings": [{"id": key, "name": label} for key, label in _OPENINGS_OF[group].items()],
                    "forms": [{"id": form, "name": FORMS[form], "openings": [key for key in _OPENINGS_OF[group] if fits(key, form)],
                               "measures": measures(form)} for form in _FORMS_OF[group]]}
            for group, name in GROUPS.items()}


def check(look: dict) -> str:
    """What is wrong with a look, in words for the owner. Empty: it is fine."""
    group, opening, form = look.get("group"), look.get("opening"), look.get("form")
    if opening not in _OPENINGS_OF.get(group, ()):
        return "Выберите, как открывается изделие."
    if form and (form not in _FORMS_OF[group] or not fits(opening, form)):
        return f"«{FORMS.get(form, form)}» не бывает с таким открыванием. Выберите другую форму или «Любая»."
    return ""


def group_of(params: dict) -> str:
    place, system = product(params)
    if place == "bathroom":
        return "bath" if params.get("on_bath") else "shower"
    return "framed" if system == "framed" else "glass"


def in_bathroom(look: dict) -> bool:
    return look["group"] in ("shower", "bath")


def _forms(params: dict) -> list[str]:
    """Names of this form, the exact one first."""
    form = next((key for key, shape in _SHAPES.items() if shape == params.get("shape")), "straight")
    return ["corner_entry"] * bool(params.get("corner_entry")) + ["on_wall"] * on_wall(params) + [form]


def closeness(look: dict, params: dict) -> tuple[int, int] | None:
    """How closely a look describes this partition: by the form, then by the number of leaves. None: it is another product."""
    if look.get("group") != group_of(params):
        return None
    kind = str(params.get("partition_type") or "sliding_2")
    exact, general = "swing_2" if door_leaves(params) == 2 else kind, kind.split("_")[0]
    if look.get("opening") not in (exact, general):
        return None
    forms, form = _forms(params), look.get("form")
    if form and form not in forms:
        return None
    return (len(forms) - forms.index(form) if form else 0), int(look["opening"] == exact)


def adapt(params: dict, look: dict) -> dict:
    """The client named a type from the list: what contradicts its look gives way, the rest of his words stays."""
    if look.get("opening") in (None, "other") or closeness(look, params) is not None:
        return params
    params, opening, form = dict(params), look["opening"], look.get("form")
    if group_of(params) != look["group"]:
        params["system"] = "framed" if look["group"] == "framed" else "frameless"
        if in_bathroom(look) != (params.get("place") == "bathroom"):
            params["place"] = "bathroom" if in_bathroom(look) else "room"
    params["on_bath"] = look["group"] == "bath"  # Also for a room: a door on a bath has one leaf only.
    kind = str(params.get("partition_type") or "")
    if opening == "swing_2":
        params.update(partition_type="swing", door_leaves=2)
    elif kind.split("_")[0] != opening:
        params["partition_type"] = "sliding_2" if opening == "sliding" else opening
    if form in _SHAPES:
        params.update(shape=_SHAPES[form], corner_entry=False)
    elif form == "corner_entry":
        params.update(shape=_SHAPES["corner"], corner_entry=True)
    elif form:
        params.update(shape=_SHAPES["straight"], slide_on_wall=True)
    else:  # The type goes with any form, but the form of the previous choice may not go with it.
        if params.get("corner_entry") and not fits(opening, "corner_entry"):
            params["corner_entry"] = False
        if params.get("shape") == PENTAGON and not (fits(opening, "pentagon") and look["group"] == "shower"):
            params["shape"] = _SHAPES["corner"]
    return params


def params_of(look: dict) -> dict:
    """An order of this look, the simplest one when the look leaves something open."""
    return adapt({"place": "bathroom" if in_bathroom(look) else "room", "system": "framed" if look["group"] == "framed" else "frameless",
                  "on_bath": look["group"] == "bath",
                  "shape": _SHAPES["straight"], "partition_type": "fixed"}, look)


def words(look: dict) -> str:
    """«раздвижная, одна дверь; угловая, две стены» for the catalogue of the bot."""
    parts = [_OPENINGS_OF[look["group"]][look["opening"]].lower()] + ([FORMS[look["form"]].lower()] if look.get("form") else [])
    return "; ".join(parts)
