"""Kinds of products in the price list.

A price row says by its look for which partitions it counts: the group, the way it opens and, if the owner wants a price of
its own, the form. The owner adds rows with words from the lists below, because only these can be drawn. The closest
description wins: the form counts more than the number of leaves.
"""
from __future__ import annotations

from src.render.photo.layout import PENTAGON, door_leaves, on_wall, product

GROUPS = {"framed": "В профиле", "glass": "Цельное стекло", "shower": "Душевая"}
_SLIDING = {f"sliding_{n}": f"Раздвижная, {n} {'створок' if n > 4 else 'створки'}" for n in range(2, 7)}
OPENINGS = {"fixed": "Без двери", "sliding": "Раздвижная, любое число створок", **_SLIDING,
            "swing": "Распашная дверь", "swing_2": "Распашная дверь из двух створок",
            "other": "Другое: бот не рисует и не считает, только называет цену"}
FORMS = {"straight": "Прямая", "corner": "Угловая, две стены", "niche": "П-образная, три стены", "on_wall": "Створки едут вдоль стены",
         "corner_entry": "Угловая, двери сходятся в углу", "pentagon": "Пятиугольная, со скошенным углом", "on_bath": "На борту ванны"}
DRAWN = ("fixed", "swing", *_SLIDING)  # Values of `partition_type`.
_SHAPES = {"straight": "Прямая", "corner": "Г-образная", "niche": "П-образная", "pentagon": PENTAGON}
_FORMS_OF = {"framed": ("straight", "corner", "niche", "on_wall"), "glass": ("straight", "corner", "niche", "on_wall"),
             "shower": ("straight", "corner", "corner_entry", "niche", "pentagon", "on_bath")}
_SHOWER = ("fixed", "sliding", "sliding_2", "sliding_3", "sliding_4", "swing", "swing_2", "other")

# The rows of the printed list and the general rates. They cover every partition that has no row of its own.
STANDARD = {
    "base_fixed_standard": ("framed", "fixed"), "base_sliding2_standard": ("framed", "sliding_2"),
    "base_sliding3_standard": ("framed", "sliding_3"), "base_sliding4_standard": ("framed", "sliding_4"),
    "rate_framed_swing": ("framed", "swing"),
    **{f"rate_{group}_{opening}": (group, opening) for group in ("glass", "shower") for opening in ("fixed", "sliding", "swing")},
}


def fits(opening: str, form: str) -> bool:
    """Whether such a product can be drawn."""
    sliding = opening.startswith("sliding")
    return {"corner_entry": opening in ("sliding", "sliding_4"), "on_wall": sliding, "pentagon": opening == "swing",
            "on_bath": opening != "swing_2"}.get(form, True) or opening == "other"


def lists() -> dict:
    """What the owner chooses from."""
    return {group: {"name": name,
                    "openings": [{"id": key, "name": label} for key, label in OPENINGS.items() if group != "shower" or key in _SHOWER],
                    "forms": [{"id": form, "name": FORMS[form], "openings": [key for key in OPENINGS if fits(key, form)]}
                              for form in _FORMS_OF[group]]}
            for group, name in GROUPS.items()}


def check(look: dict) -> str:
    """What is wrong with a look, in words for the owner. Empty: it is fine."""
    group, opening, form = look.get("group"), look.get("opening"), look.get("form")
    if group not in GROUPS or opening not in OPENINGS or (group == "shower" and opening not in _SHOWER):
        return "Выберите, как открывается изделие."
    if form and (form not in _FORMS_OF[group] or not fits(opening, form)):
        return f"«{FORMS.get(form, form)}» не бывает с таким открыванием. Выберите другую форму или «Любая»."
    return ""


def look_of(row: dict) -> dict | None:
    """Look of a price row. None: the row is no product."""
    if row["id"] in STANDARD:
        group, opening = STANDARD[row["id"]]
        return {"group": group, "opening": opening}
    return (row.get("metadata") or {}).get("look") if row.get("category") == "product" else None


def group_of(params: dict) -> str:
    place, system = product(params)
    return "shower" if place == "bathroom" else "framed" if system == "framed" else "glass"


def _forms(params: dict) -> list[str]:
    """Names of this form, the exact one first."""
    if product(params)[0] == "bathroom" and params.get("on_bath"):
        return ["on_bath"]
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
    """The client named a kind from the list: what contradicts its look gives way, the rest of his words stays."""
    if look.get("opening") in (None, "other") or closeness(look, params) is not None:
        return params
    params, opening, form = dict(params), look["opening"], look.get("form")
    if group_of(params) != look["group"]:
        params["system"] = "framed" if look["group"] == "framed" else "frameless"
        if (look["group"] == "shower") != (params.get("place") == "bathroom"):
            params["place"] = "bathroom" if look["group"] == "shower" else "room"
    kind = str(params.get("partition_type") or "")
    if opening == "swing_2":
        params.update(partition_type="swing", door_leaves=2)
    elif kind.split("_")[0] != opening:
        params["partition_type"] = "sliding_2" if opening == "sliding" else opening
    if form in _SHAPES:
        params.update(shape=_SHAPES[form], corner_entry=False, on_bath=False)
    elif form == "corner_entry":
        params.update(shape=_SHAPES["corner"], corner_entry=True, on_bath=False)
    elif form:
        params.update({"on_bath": True, "corner_entry": False} if form == "on_bath" else {"shape": _SHAPES["straight"], "slide_on_wall": True})
    else:  # The kind goes with any form, but the form of the previous choice may not go with it.
        params.update({key: False for key in ("on_bath", "corner_entry") if params.get(key) and not fits(opening, key)})
        if params.get("shape") == PENTAGON and not fits(opening, "pentagon"):
            params["shape"] = _SHAPES["corner"]
    return params


def params_of(look: dict) -> dict:
    """An order of this look, the simplest one when the look leaves something open."""
    shower, framed = look["group"] == "shower", look["group"] == "framed"
    return adapt({"place": "bathroom" if shower else "room", "system": "framed" if framed else "frameless",
                  "shape": _SHAPES["straight"], "partition_type": "fixed"}, look)


def words(look: dict) -> str:
    """«раздвижная, 2 створки; на борту ванны» for the catalogue of the bot."""
    parts = [OPENINGS[look["opening"]].lower()] + ([FORMS[look["form"]].lower()] if look.get("form") else [])
    return "; ".join(parts)
