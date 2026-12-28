"""Execute validated LLM actions."""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from uuid import uuid4

from src.bot.keyboards import manager_measurement_keyboard
from src.db import postgres
from src.engine.business import changed_wishes, convert_price, describe, difference, price_label
from src.engine.fsm import is_valid_transition
from src.engine.measurement_service import (
    get_active_measurement_for_chat,
    schedule_measurement,
    update_measurement,
)
from src.engine.plain_words import says_yes
from src.engine.pricing_cache import pricing_cache
from src.engine.pricing_engine import calculate_price
from src.engine.render_requirements import merge_render_params, missing_render_params
from src.engine import example, photo_jobs
from src.engine.render_engine import render_partition
from src.engine.visit_decisions import last_said
from src.engine import kinds
from src.llm.live_catalog import current_quote, price_args, same_materials
from src.render.photo.layout import is_another_wall, one_hinged_leaf, product
from src.models import (
    ActionsJson,
    RenderPartitionAction,
    ScheduleMeasurementAction,
    StatePatch,
    UpdateClientProfileAction,
    UpdateMeasurementAction,
    counted,
)
from src.utils.json_tools import ensure_json_object
from src.utils.query_parser import DOOR_AT, normalize_render_params
from src.utils.logger import setup_logger

logger = setup_logger(__name__)

_MEASUREMENT_FIELD_MAP = {
    "measurement_date": "дату",
    "measurement_time": "время",
    "measurement_name": "имя",
    "measurement_phone": "телефон",
    "measurement_address": "адрес",
}
# What stays known about the drawn order while the client describes one more partition.
_FIRST = (*_MEASUREMENT_FIELD_MAP, "_measurement_id", "_rendered_order_id", "_last_order_id", "_visit_consent")


# «покажите открытой», «с раздвинутыми дверями», «ачык», «ашық», "open".
_ASKS_VIEW = re.compile(r"откр|закр|раскр|раздвин|раздвиг|сдвин|задвин|распах|ачы[кл]|ашы[қкл]|жабы[қкл]|\bopen|\bclos", re.I)
_SIZES = ("height", "width_a", "width_b", "width_c", "door_width", "pane_width")


def _is_another_place(collected: dict, patch: dict) -> bool:
    """The client has a finished calculation and now asks about another room.

    Before the calculation is ready, a new place only corrects the answer, so the sizes stay.
    """
    if not (collected.get("_rendered_order_id") or collected.get("_last_order_id")) or not patch.get("place"):
        return False
    # Orders made before the question about the room existed have no place. All of them were for rooms.
    return patch["place"] != (collected.get("place") or "room")


@asynccontextmanager
async def _together(pool, live: bool):
    """An order, the task for its picture and its name in the conversation: all or nothing."""
    if not live:
        yield pool
        return
    async with pool.acquire() as conn, conn.transaction():
        yield conn


def gives_up_second(collected: dict, actions: dict | None) -> bool:
    """He describes one more partition and gives up only that one. "all" means the drawn one too."""
    return bool(collected.get("_another")) and (actions or {}).get("cancel_order") not in (None, False, "all")


def _names_size(said: str, value) -> bool:
    """The message holds this size in metres, centimetres or millimetres."""
    try:
        size = float(value)
    except (TypeError, ValueError):
        return False
    numbers = [float(number.replace(",", ".")) for number in re.findall(r"\d+(?:[.,]\d+)?", said)]
    return any(abs(number / unit - size) < 0.001 for number in numbers for unit in (1, 100, 1000))


def _start_over(collected: dict, patch: dict, keep: tuple[str, ...] = (), said: str = "") -> tuple[dict, dict]:
    """Forget the previous partition. The model often repeats the old values in its patch, so those go too.

    The room and the sizes from the very message of the client stay.
    """
    fresh = {key: value for key, value in patch.items()
             if key not in collected or str(value) != str(collected[key]) or key == "place"
             or (key in _SIZES and _names_size(said, value))
             or (key in ("partition_type", "no_door") and (says_no_door(said) or _SAME.search(said)))
             or (key == "handle_position" and (_HANDLE_SIDE.search(said) or _SAME.search(said)))}
    return {key: value for key, value in collected.items() if key in keep}, fresh


def _forget_end_of_another_wall(collected: dict, patch: dict, action: dict) -> None:
    """«Дверь слева» was said about one wall. On another wall the same word would put the narrow pane at the glass corner.

    "corner" and "wall" mean the same everywhere, so they stay.
    """
    said, told = collected.get("door_at"), {**patch, **action}
    if DOOR_AT.get(str(said or "").strip().lower()) not in ("left", "right") or not collected.get("shape") \
            or str(told.get("door_at") or said) != str(said):
        return
    if is_another_wall(normalize_render_params(collected), normalize_render_params({**collected, **told})):
        for known in (collected, patch, action):
            known.pop("door_at", None)


def _doors_drawn_outside(details: dict, order: dict) -> bool:
    """Until 25 December 2026 the doors of a sliding shower were drawn outside. Such a picture is drawn again when asked."""
    return (str(details.get("partition_type")).startswith("sliding") and product(details)[0] == "bathroom"
            and not order["details_json"].get("doors_inside"))


def _measurement_state_payload(collected_params: dict) -> dict[str, str]:
    collected = ensure_json_object(collected_params)
    return {
        "date": str(collected.get("measurement_date") or "").strip(),
        "time": str(collected.get("measurement_time") or "").strip(),
        "client_name": str(collected.get("measurement_name") or "").strip(),
        "phone": str(collected.get("measurement_phone") or "").strip(),
        "address": str(collected.get("measurement_address") or "").strip(),
    }


def _missing_measurement_fields(collected_params: dict) -> list[str]:
    collected = ensure_json_object(collected_params)
    missing: list[str] = []
    for key, label in _MEASUREMENT_FIELD_MAP.items():
        if not str(collected.get(key) or "").strip():
            missing.append(label)
    return missing


def _order_from_rendered_draft(draft: dict | None) -> dict | None:
    if not draft:
        return None
    request_id = draft.get("rendered_order_id") or draft.get("request_id")
    if not request_id:
        return None
    return {
        "request_id": request_id,
        "chat_id": draft.get("chat_id"),
        "status": draft.get("order_status"),
        "details_json": ensure_json_object(draft.get("details_json")),
        "render_paths": ensure_json_object(draft.get("render_paths")),
        "price": ensure_json_object(draft.get("price")),
        "collected_params": ensure_json_object(draft.get("collected_params")),
    }


_OF_HINGED = ("door_section", "door_sections", "door_leaves", "door_width", "door_full_height", "more_doors", "handle_position")
_OF_SLIDING = ("slide_on_wall", "handle_position")
# On which side the handle or the hinges are: «ручку слева», «с левой стороны ручка», «открывается вправо», and our own question.
# «Дверь справа с ручкой» is about the place of the door. Other languages have no such sorting, the word alone counts.
_LEFT_RIGHT = r"\b(с|на|в)?(лев|прав)(а|о|ой|ую|ая|ый|ом|ого|ым)?\b"
_ABOUT_HANDLE = re.compile(r"\bруч(к\w*|ек\b)|\bпетл\w*|\bтутк\w*|\bтұтқа\w*|\bhandle|\bhinge|\bknob", re.I)
_HANDLE_SIDE = re.compile(
    rf"\b(ручк|петл)\w*[^.,;!?\n]{{0,30}}({_LEFT_RIGHT}|\bсторон)|\b(где|сторон\w*)\b[^.,;!?\n]{{0,30}}\b(ручк|петл)"
    rf"|{_LEFT_RIGHT}\s+(стороны?\s+)?(\w{{3,}}\s+)?(ручк|петл)|\bоткры\w*\s+(с\s+|в\s+)?{_LEFT_RIGHT}"
    r"|\bтутк\w*|\bтұтқа\w*|\bhandle|\bhinge|\bknob", re.I)
# «На ваше усмотрение», «просто цену скажите»: the client leaves the choice to us.
_YOUR_CHOICE = re.compile(r"усмотрени|как\s+(вам\s+|вы\s+)?(обычно|лучше|удобн|правильн|хотите|считаете)|не\s+знаю|сам\w*\s+(реш|выб)|без\s+разниц|вс[её]\s+равно|\bлюб(ая|ую|ой)\b"
                          r"|не\s+(важно|принципиальн)|просто\s+(\w+\s+)?цен", re.I)


def _forget_other_doors(collected: dict, patch: dict, action: dict, said: str) -> None:
    """Hinged doors became sliding ones, or the other way round. What was said about the old doors says nothing about the new ones.

    The model repeats old values in its patch, so an equal value goes too, unless the client names the size right now.
    """
    before, after = (str(known.get("partition_type") or "").split("_")[0] for known in (collected, {**collected, **patch, **action}))
    if not before or before == after:
        return
    for key in _OF_HINGED if before == "swing" else _OF_SLIDING:
        old = collected.pop(key, None)
        for known in (patch, action):
            if old is not None and str(known.get(key)) == str(old) and not (
                    _HANDLE_SIDE.search(said) if key == "handle_position" else _names_size(said, old)):
                known.pop(key)


def _settle_handle(collected: dict, patch: dict, action: dict, said: str, asked: str) -> None:
    """On which side of a hinged door the handle is, only the client knows. A guess of the model is dropped, so he gets the question.

    ``asked`` is our last message: when it was about the handle, any answer counts.
    """
    if not one_hinged_leaf(normalize_render_params({**collected, **patch, **action})):
        return
    # Our words about a picture count when they say at which edge the handle is.
    words = re.sub(r"\[Картинка клиента[^\]]*\]", lambda seen: seen[0] if "handle_position=" in seen[0] else "", said)
    if _HANDLE_SIDE.search(words) or _HANDLE_SIDE.search(asked) or _YOUR_CHOICE.search(words) or _SAME.search(words) or (
            _ABOUT_HANDLE.search(asked) and re.search(_LEFT_RIGHT, words, re.I)):
        return
    for known in (patch, action):
        if known.get("handle_position") and str(known["handle_position"]) != str(collected.get("handle_position")):
            known.pop("handle_position")


# The client's own words that there is no door.
_NOT = r"не\s+(нуж|над[оа]|нада|треба|буд|хо[чт]|став|дела)\w*"
_NO_DOOR = re.compile(
    rf"без\s+(\w+\s+)?двер|глух|стационар|неподвижн|сплошн\w*\s+стекл|просто\s+стекл\w*\b(?!\s*,?\s*(сер|бронз|риф|мат|тем|тём|проз|\w+(ое|ее|ым|им)\b))"
    rf"|двер\w*\s+(\w+\s+)?{_NOT}|{_NOT}\s+(\w+\s+)?двер|(убер|убра|убир)\w*\s+(\w+\s+)?двер|двер\w*\s+(\w+\s+)?(убер|убра|убир)"
    r"|проход\w*\s+(есть|рядом|сбоку|останет)|есть\s+проход"
    r"|эшиксиз|есіксіз|(эши[кг]|есі[кг])\w*\s+(\w+\s+)?(жок|жоқ|кере\w+\s+(жок|жоқ|эмес|емес))"
    r"|without\s+(a\s+|any\s+)?door|no\s+door", re.I)
# These are about one wall of the partition or about the walls of the house, not about the way in.
_OTHER_WALL = re.compile(r"бок\w*\s+(\w+\s+)?глух\w*|глух\w*\s+(\w+\s+)?бок\w*|глух\w*\s+стен\w*(?!\s+из\s+стекл)", re.I)
_DOOR_QUESTION = re.compile(r"(двер|глух|проходить внутрь|эши[кг]|есі[кг]|door)[^.!?\n]*\?", re.I)
_NO = r"(нет|не\s+(нуж\w*|надо|нада|треба)|жок|жоқ|керек\s+(эмес|емес)|кереги\s+жок|no|nope)"
_REFUSAL = re.compile(rf"{_NO}([\s,.!]+({_NO}|спасибо|рахмат))*[\s.!]*", re.I)
_AGREES = re.compile(r"(да|ага|ок|окей|хорошо|давай\w*|ооба|макул|иә|жарайды|(по|рас)?счита\w+|(на)?рису\w+|покаж\w+)\b", re.I)
_PLAIN_GLASS = re.compile(r"просто\s+стекл", re.I)  # As an answer to the question about the door, whatever the glass is.
_WAY_IN = re.compile(r"открыт[оаы]\b|обход|обойт|проход", re.I)
_SAME = re.compile(r"(так|тако|таку|таки)\w*\s+же|ушундай|дәл\s+сондай", re.I)


def says_no_door(said: str) -> bool:
    # Our own words about a picture are no words of the client.
    return bool(_NO_DOOR.search(_OTHER_WALL.sub("", re.sub(r"\[Картинка клиента[^\]]*\]", "", said))))


def _agrees_to_no_door(said: str, asked: str) -> bool:
    """«Да» to «Тогда без двери. Посчитать?», but not to a choice between doors."""
    return bool(says_no_door(asked) and not re.search(r"раздвиж|распаш|жылма|жылдырма|ачылма|сырғыма", asked, re.I)
                and (says_yes(said) or _AGREES.match(said)))


def _settle_no_door(collected: dict, patch: dict, action: dict, said: str, asked: str, another: bool, known_shapes: set[str]) -> bool:
    """«Без двери» of the model counts only with the client's own words behind it. In all other cases the client gets one question:
    a glass box that nobody can enter is worse.

    An earlier word is about one shape of one partition: a corner closes off a place that a straight screen leaves open.
    ``asked`` is our last message, ``another`` means that a new partition begins, ``known_shapes`` had no door before with his consent.
    """
    told = {**collected, **patch, **action}
    before, after = normalize_render_params(collected), normalize_render_params(told)
    kind = after["partition_type"] if told.get("partition_type") else None
    claimed = bool(patch.get("no_door") or action.get("no_door"))
    turned = another or bool(collected.get("shape")) and before["shape"] != after["shape"]
    kept = collected.get("no_door") and not turned
    answers = _DOOR_QUESTION.search(asked)
    word = says_no_door(said) or answers and _REFUSAL.fullmatch(said.strip()) or claimed and (
        answers and (_WAY_IN.search(said) or _PLAIN_GLASS.search(said)) or not turned and _agrees_to_no_door(said, asked)
        or (turned or collected.get("partition_type") not in (None, "fixed")) and after["shape"] in known_shapes)
    if kind in (None, "fixed") and (word or kept):
        if kind is None and not claimed:
            return False
        for known in (patch, action):
            if known:
                known |= {"no_door": True, "partition_type": "fixed"}
        return True
    for known in (collected, patch, action):
        known.pop("no_door", None)
    return False


def _own_name(params: dict) -> str | None:
    """Name of the kind when the owner has added it himself."""
    row = pricing_cache.product_row(params)
    return row["name"] if row and row["category"] == "product" else None


def _name_choices(known: dict, told: dict) -> None:
    """The model may write a name instead of a code. The names of the live price list count."""
    if known.get("kind"):
        known["kind"] = pricing_cache.named_row(known["kind"], told)
        if not known["kind"]:  # Unknown words are no reason to forget what the client has chosen.
            known.pop("kind")
    if known.get("services"):
        asked = {pricing_cache.named_row(key, told) or key: count for key, count in counted(known["services"]).items()}
        known["services"] = {key: count for key, count in asked.items() if key.startswith("service_")}
    for field, kind in (("glass_type", "glass"), ("frame_color", "frame")):
        if known.get(field) not in (None, "") and (code := pricing_cache.resolve(kind, known[field])):
            known[field] = code


def _place_of_kind(collected: dict, patch: dict, action: dict) -> None:
    """A shower from the price list named in a talk about a room is another place, even when the model repeats the old one."""
    kind, before = patch.get("kind") or action.get("kind"), collected.get("place") or "room"
    look = pricing_cache.kind_look(kind)
    if look and kind != collected.get("kind") and patch.get("place") in (None, "", before) and (
            (look["group"] == "shower") != (before == "bathroom")):
        patch["place"] = "bathroom" if look["group"] == "shower" else "room"


def _same_kind_again(before: dict, patch: dict, fresh: dict, action: dict) -> None:
    """«Ещё один такой же лофт»: the kind stays, unless what is said about the new partition speaks against it."""
    kind, told = patch.get("kind"), {**fresh, **action}
    if kind and kind == before.get("kind") and not told.get("kind") and (look := pricing_cache.kind_look(kind)):
        plain = normalize_render_params(told)
        if all(plain.get(key) == value for key, value in kinds.adapt(plain, look).items() if told.get(key)):
            fresh["kind"] = kind


def _settle_kind(collected: dict, patch: dict, action: dict) -> None:
    """A kind from the price list that the client names brings its opening and form along. When he changes those later, it is forgotten."""
    told = {**collected, **patch, **action}
    if not (kind := told.get("kind")):
        return
    look, plain, before = pricing_cache.kind_look(kind), normalize_render_params(told), normalize_render_params(collected)
    if pricing_cache.is_gone(kind) and (kind in (patch.get("kind"), action.get("kind"))
                                        or plain.get("partition_type") == before.get("partition_type")):
        return  # The client hears it, see `not_on_sale`. Another product at another price is no answer.
    if look and kind != collected.get("kind"):
        brought = {key: value for key, value in kinds.adapt(plain, look).items() if plain.get(key) != value}
        for known in (patch, action):
            if known:
                known.update(brought, kind=kind)
        return
    if look and look["opening"] == "other":  # Only the master counts it, until the client chooses something that can be drawn.
        fits = all(before.get(key) == plain.get(key) for key in ("partition_type", "place", "system")) and not (
            action.get("partition_type") and not action.get("kind") and not patch.get("kind"))
    elif kind in kinds.STANDARD:  # A closer kind of the owner wins over a general row, as in the cabinet.
        fits = kind in {row["id"] for row in pricing_cache.product_rows({**plain, "kind": None})}
    else:
        fits = look and kinds.closeness(look, plain) is not None
    if not fits:
        for known in (collected, patch, action):
            known.pop("kind", None)


def _changes(order: dict, wanted: dict) -> list[str] | None:
    """Fields in which the wish differs from the drawn order. None: it is not a complete partition."""
    try:
        now = normalize_render_params(RenderPartitionAction(**wanted).model_dump(exclude_none=True))
    except Exception:
        return None
    old, changed = order.get("details_json", {}), []
    for key, field in RenderPartitionAction.model_fields.items():
        # Fields added later are absent from older orders.
        new_value, old_value = (field.default if value is None else value for value in (now.get(key), old.get(key)))
        if key == "kind" and (new_value or old_value):  # The same row, whether the client has named it or the form has told it.
            new_value = new_value or (pricing_cache.product_row(now) or {}).get("id")
            old_value = pricing_cache.sold_row(old, order.get("price") or {})
        if new_value != old_value and str(new_value) != str(old_value):
            changed.append(key)
    return changed


def _keep_the_row(order: dict | None, wanted: dict) -> None:
    """A kind that the owner has added after the calculation is no reason to ask the client which one he takes."""
    if not order or wanted.get("kind"):
        return
    sold = pricing_cache.sold_row(order["details_json"], order.get("price") or {})
    rows = {row["id"] for row in pricing_cache.product_rows(normalize_render_params(wanted))}
    if len(rows) > 1 and sold in rows:
        wanted["kind"] = sold


async def _shapes_without_door(pg_pool, order_id: str | None) -> set[str]:
    """The shapes that this order has had without a door, so the client may have such a variant back."""
    order = await postgres.get_order(pg_pool, order_id) if order_id else None
    variants = [order["details_json"], *(version["details"] for version in order.get("versions") or [])] if order else []
    return {details.get("shape") for details in variants if details.get("partition_type") == "fixed"}


async def apply_actions(
    actions: ActionsJson,
    chat_id: int,
    client_profile: dict | None,
    conversation_state: dict | None,
    pg_pool,
    redis_client,
    settings,
    before_render=None,
    said: str = "",
) -> dict:
    result = {"render_paths": None, "price": None, "measurement": None, "order": None}
    if not actions.actions:
        return result
    render_created_order = False
    system_collected_patch: dict = {}
    current_mode = (conversation_state or {}).get("mode") or "idle"
    pending_state_patch = ensure_json_object(actions.actions.get("state_patch"))
    current_collected = ensure_json_object((conversation_state or {}).get("collected_params", {}))
    patch_collected = ensure_json_object(pending_state_patch.get("collected_params"))
    for key in ("_measurement_id", "_rendered_order_id", "_last_order_id", "_visit_consent", "_example", "_another"):
        patch_collected.pop(key, None)
    live = bool(getattr(settings, "waha_url", ""))
    if design := ensure_json_object(actions.actions.get("render_partition")):
        actions.actions["render_partition"] = design
    if live:
        for known in (patch_collected, design):
            _name_choices(known, {**current_collected, **patch_collected, **design})
        rid = current_collected.get("_rendered_order_id") or current_collected.get("_last_order_id")
        if rid and not current_collected.get("place") and (order := await postgres.get_order(pg_pool, rid)):
            if (place := product(order["details_json"])[0]) != "room":  # The model has named it only for the drawing.
                current_collected["place"] = place
        _place_of_kind(current_collected, patch_collected, design)
    said_before = dict(patch_collected)
    another, previous = bool(actions.actions.get("cancel_order")), current_collected
    only_second = gives_up_second(current_collected, actions.actions)
    if another:
        # A picture from this very message belongs to the new order.
        current_collected, patch_collected = _start_over(current_collected, patch_collected, keep=(
            *(_FIRST if only_second else ()), *(("_example",) if (conversation_state or {}).get("new_example") else ())), said=said)
        if only_second:  # The talk is about the first one again.
            first = current_collected.get("_rendered_order_id") or current_collected.get("_last_order_id")
            details = (await postgres.get_order(pg_pool, first) or {}).get("details_json") or {}
            current_collected |= {key: details[key] for key in (*RenderPartitionAction.model_fields, "object_type")
                                  if details.get(key) is not None}
    elif (_is_another_place(current_collected, patch_collected)
          or actions.actions.get("another_partition") is True
          and (current_collected.get("_rendered_order_id") or current_collected.get("_last_order_id"))
          and not current_collected.get("_another")):
        another = True
        current_collected, patch_collected = _start_over(current_collected, patch_collected, keep=(*_FIRST, "_example"), said=said)
        # The mark stays until the next calculation, which must not touch the first order.
        if current_collected.get("_rendered_order_id") or current_collected.get("_last_order_id"):
            current_collected["_another"] = True
    if live and another:
        _same_kind_again(previous, said_before, patch_collected, design)
    _forget_end_of_another_wall(current_collected, patch_collected, design)
    _forget_other_doors(current_collected, patch_collected, design, said)
    if said and any(known.get("no_door") or known.get("partition_type") == "fixed"
                    for known in (current_collected, patch_collected, design)):
        if another:
            shapes = {previous.get("shape")} if previous.get("no_door") and _SAME.search(said) else set()
        else:
            shapes = await _shapes_without_door(pg_pool, current_collected.get("_rendered_order_id"))
        if _settle_no_door(current_collected, patch_collected, design, said, await last_said(pg_pool, chat_id), another, shapes):
            system_collected_patch["no_door"] = True
    if live:
        _settle_kind(current_collected, patch_collected, design)
        _forget_other_doors(current_collected, patch_collected, design, said)  # The kind may have brought another door.
    if said and (patch_collected.get("handle_position") or design.get("handle_position")):
        _settle_handle(current_collected, patch_collected, design, said, await last_said(pg_pool, chat_id))
    kind, place = current_collected.get("object_type"), current_collected.get("place")
    if kind and place and patch_collected.get("place", place) != place and patch_collected.get("object_type", kind) == kind:
        for known in (current_collected, patch_collected):  # «Кухня» says nothing about the bathroom.
            known.pop("object_type", None)
    merged_collected = {**current_collected, **patch_collected}
    if live and not (actions.actions.get("update_measurement") or actions.actions.get("cancel_order")):
        # The model repeats the whole choice. What was chosen while it was on sale must not stop a talk about the visit.
        chosen = {key: value for key, value in patch_collected.items() if str(value) != str(current_collected.get(key))}
        if gone := pricing_cache.unavailable_fields(chosen):
            raise ValueError(pricing_cache.not_on_sale(gone, chosen))
    if another and current_collected.get("_another"):
        # Before the calculation, which may stop with a question. Without the mark the answer would go into the first order.
        await postgres.upsert_conversation_state(
            pg_pool, chat_id, current_mode, (conversation_state or {}).get("step"), merged_collected)
    requested_mode = pending_state_patch.get("mode")
    has_schedule_measurement = bool(actions.actions.get("schedule_measurement"))
    current_step = (conversation_state or {}).get("step")
    if has_schedule_measurement:
        # Block scheduling if it's clearly out of context
        is_scheduling_intent = (requested_mode == "scheduling")
        # He agreed to a visit for this very calculation, and talked about something else in between.
        is_safe_scheduling_mode = current_mode == "scheduling" or live and current_collected.get("_visit_consent") and (
            current_collected["_visit_consent"] == current_collected.get("_rendered_order_id"))
        
        if not (is_scheduling_intent or is_safe_scheduling_mode):
            logger.warning("schedule_measurement_blocked_wrong_mode", extra={"chat_id": chat_id, "requested_mode": requested_mode, "current_mode": current_mode})
            has_schedule_measurement = False
            actions.actions.pop("schedule_measurement", None)
        elif not is_scheduling_intent and current_step in {"materials", "dims", "shape"}:
            # Even if in scheduling mode, if we are currently at materials/dims step and LLM didn't EXPLICITLY set mode=scheduling this turn,
            # it's likely a hallucination or stale fields trigger.
            logger.warning("schedule_measurement_blocked_wrong_step", extra={"chat_id": chat_id, "step": current_step})
            has_schedule_measurement = False
            actions.actions.pop("schedule_measurement", None)

    suppress_render_for_measurement = has_schedule_measurement and (
        current_mode in {"rendering", "scheduling"} or requested_mode == "scheduling"
    )
    rendered_draft = None
    if actions.actions.get("render_partition") or actions.actions.get("schedule_measurement"):
        rendered_draft = await postgres.get_rendered_order_draft(pg_pool, chat_id)
        if rendered_draft:
            rendered_order_id = rendered_draft.get("rendered_order_id") or rendered_draft.get("request_id")
            if rendered_order_id:
                system_collected_patch["_rendered_order_id"] = str(rendered_order_id)

    if actions.actions.get("cancel_order"):
        await postgres.abandon_current_order_draft(
            pg_pool, chat_id, cancel_order=True, **({"keep_drawn": True} if only_second else {}))
        if not only_second:
            rendered_draft = None
            system_collected_patch.clear()
            for key in _MEASUREMENT_FIELD_MAP:
                patch_collected.pop(key, None)
                merged_collected.pop(key, None)
        result["order_cancelled"] = True

    if actions.actions.get("update_client_profile"):
        params = UpdateClientProfileAction(**actions.actions["update_client_profile"])
        await postgres.update_client(
            pg_pool,
            chat_id,
            name=params.name,
            phone=params.phone,
            address=params.address,
        )

    if actions.actions.get("render_partition"):
        if suppress_render_for_measurement:
            logger.info(
                "render_suppressed_during_measurement_flow",
                extra={"chat_id": chat_id, "current_mode": current_mode, "requested_mode": requested_mode},
            )
            result["render_suppressed"] = True
        else:
            existing_order = _order_from_rendered_draft(rendered_draft)
            normalized = merge_render_params(merged_collected, actions.actions["render_partition"])
            drawn = existing_order["details_json"] if existing_order and not current_collected.get("_another") else {}
            if one_hinged_leaf(normalized) and not normalized.get("handle_position") and one_hinged_leaf(drawn):
                normalized["handle_position"] = drawn.get("handle_position") or "Право"  # It stays where it was drawn.
            missing = missing_render_params(normalized)
            if one_hinged_leaf(normalized) and not normalized.get("handle_position") and "handle_position" not in missing:
                missing.append("handle_position")  # The order had another door, so nobody has asked yet.
            if live:
                # normalize_render_params sets defaults for legacy callers. Do not select
                # a replacement silently when a material has disappeared.
                raw = {**merged_collected, **actions.actions["render_partition"]}
                if not raw.get("glass_type") or not raw.get("frame_color"):
                    raise ValueError("Какое взять стекло и какого цвета профиль?")
                await pricing_cache.reload(pg_pool)
                second = bool(current_collected.get("_another"))
                _keep_the_row(None if second else existing_order, normalized)
                normalized = pricing_cache.settle(normalized)
                # What the master has agreed on stays, also when a part of it is off sale by now.
                agreed = (existing_order and not second and existing_order["status"] == "confirmed"
                          and missing in ([], ["no_door"]) and _changes(existing_order, normalized) == [])
                if not agreed:
                    if lost := pricing_cache.lost_services(normalized):
                        normalized["services"] = {key: count for key, count in normalized["services"].items() if key not in lost}
                        result["services_left_out"] = True
                    pricing_cache.require_quotable(normalized)
                    materials = pricing_cache.material_snapshot(normalized)

            changed_keys = None
            if existing_order and missing in ([], ["no_door"]):  # A drawn order that stays as it is needs no question.
                changed_keys = _changes(existing_order, normalized)
            is_reusable = changed_keys == []

            # Telemetry: when Gemini drives a re-render, log which geometry
            # fields actually changed vs the previous order. Lets us spot
            # cases where the LLM mutated a param the client didn't ask
            # about (e.g. 2026-05-12 chat 996550924327: glass_type went
            # 1→2 on a bare "Ок" — the previous render got duplicated
            # silently). Diff-only payload is small enough for journals.
            if existing_order and changed_keys:
                logger.info(
                    "render_geometry_diff",
                    extra={
                        "chat_id": chat_id,
                        "request_id": existing_order["request_id"],
                        "changed_keys": changed_keys,
                    },
                )

            if live and is_reusable and (not current_quote(existing_order) or current_collected.get("_another")):
                is_reusable = False
            if is_reusable:
                logger.info(
                    "render_reused_existing_order",
                    extra={"chat_id": chat_id, "request_id": existing_order["request_id"]},
                )
                result["order"] = existing_order
                # Deliberately NOT setting render_paths here. The user already
                # received this render in the original turn; re-sending the
                # same images on every "ничего не меняли" turn just spams the
                # chat (witnessed 2026-05-10 — Gemini hallucinated a
                # render_partition call after the client confirmed measurement
                # scheduling). Worker._send_render_result skips when paths is
                # absent, so the client gets only the reply_text.
                result["price"] = existing_order.get("price")
                if live and getattr(settings, "photo_worker_token", "") and _doors_drawn_outside(normalized, existing_order):
                    # The order, its price and its status stay as they are. Only the picture is drawn again.
                    async with pg_pool.acquire() as conn, conn.transaction():
                        await conn.execute("""UPDATE orders SET details_json = details_json || '{"doors_inside": true}'::jsonb
                                              WHERE request_id=$1""", existing_order["request_id"])
                        await photo_jobs.add(conn, existing_order["request_id"])
                else:
                    result["render_reused"] = True
                    if live and getattr(settings, "photo_worker_token", "") and _ASKS_VIEW.search(said):
                        # An order from before the two views has one picture. The client wants to see the other view. The model also
                        # repeats this action by itself, after «спасибо» for example: then no picture may come.
                        result["pictures"] = await photo_jobs.add_open_view(pg_pool, existing_order)
            else:
                if existing_order:
                    # Clean up the stale rendered draft reference so we force a new one
                    system_collected_patch.pop("_rendered_order_id", None)
                if missing:
                    logger.warning(
                        "render_blocked_missing_params",
                        extra={"chat_id": chat_id, "missing": missing},
                    )
                    result["render_missing_params"] = missing
                else:
                    params = RenderPartitionAction(**normalized)
                    normalized = normalize_render_params(params.model_dump(exclude_none=True))
                    # The same partition with another glass or size is still the same order.
                    revised = existing_order if live and existing_order and not current_collected.get("_another") and (
                        existing_order["status"] in ("new", "scheduled", "confirmed")) else None
                    draft = None if revised else await postgres.get_active_order_draft(pg_pool, chat_id)
                    if revised:
                        request_id = revised["request_id"]
                    elif draft:
                        request_id = draft["request_id"]
                        await postgres.upsert_order_draft(
                            pg_pool,
                            chat_id,
                            normalized,
                            status="rendering",
                            request_id=request_id,
                        )
                    else:
                        request_id = str(uuid4())
                        await postgres.upsert_order_draft(
                            pg_pool,
                            chat_id,
                            normalized,
                            status="rendering",
                            request_id=request_id,
                        )
                    if not live:
                        await pricing_cache.reload(pg_pool)
                    if before_render:
                        await before_render()
                    # Pictures of the previous variant stay in place until the new ones are ready.
                    folder = f"{request_id}/{uuid4().hex[:8]}" if revised else request_id
                    render_result = await render_partition(params, folder, settings)
                    if live:
                        # The owner may change availability or rates while the renderer is busy.
                        await pricing_cache.reload(pg_pool)
                        pricing_cache.require_quotable(normalized)
                        if not same_materials(materials, pricing_cache.material_snapshot(normalized)):
                            raise ValueError("Пока я рисовал, у нас изменился выбранный оттенок. Посчитать с новым?")
                    price = calculate_price(**price_args(normalized))
                    if live:
                        price["materials"] = materials
                        await convert_price(pg_pool, price)
                    if normalized["partition_type"].startswith("sliding") and product(normalized)[0] == "bathroom":
                        normalized["doors_inside"] = True
                    if live and (own_name := _own_name(normalized)):
                        normalized["kind_name"] = own_name
                    if merged_collected.get("object_type"):
                        normalized["object_type"] = str(merged_collected["object_type"])[:80]
                    # The picture belongs to this order only. Another partition later does not look like it.
                    if live and await asyncio.to_thread(example.attach, current_collected.pop("_example", None), request_id):
                        normalized["client_example"] = True
                    order, change = None, ""
                    if revised:
                        if revised["details_json"].get("client_example"):
                            normalized["client_example"] = True
                        change = difference(revised["details_json"], revised["price"], normalized, price)
                        async with pg_pool.acquire() as conn, conn.transaction():
                            order = await postgres.revise_order(
                                conn, request_id, normalized, render_result["render_paths"], price, change)
                            if order and getattr(settings, "photo_worker_token", ""):
                                await photo_jobs.add(conn, request_id)
                        if not order:
                            # The master has taken the first variant into work meanwhile.
                            request_id = str(uuid4())
                    if not order:
                        change = ""
                        async with _together(pg_pool, live) as conn:
                            order = await postgres.create_order(
                                conn,
                                request_id=request_id,
                                chat_id=chat_id,
                                details_json=normalized,
                                render_paths=render_result["render_paths"],
                                price=price,
                            )
                            if live and getattr(settings, "photo_worker_token", ""):
                                await photo_jobs.add(conn, request_id)
                            if revised:
                                await postgres.upsert_order_draft(
                                    conn, chat_id, normalized, status="rendering", request_id=request_id)
                            await postgres.mark_active_order_draft_rendered(conn, chat_id, request_id)
                    result.update({"render_paths": render_result["render_paths"], "price": price, "order": order})
                    render_created_order = True
                    system_collected_patch["_rendered_order_id"] = request_id
                    for known in ("_another", "_last_order_id"):
                        current_collected.pop(known, None)
                    # In the form of the order, see _forget_end_of_another_wall.
                    for known in (current_collected, patch_collected):
                        known.pop("door_at", None)
                    if normalized.get("door_at"):
                        system_collected_patch["door_at"] = normalized["door_at"]
                    if one_hinged_leaf(normalized):  # Also when the model has named it only for the drawing.
                        system_collected_patch["handle_position"] = normalized["handle_position"]

                    _new_order_text = (
                        f"<b>Клиент изменил заказ {request_id.split('-')[0]}.</b>\n"
                        f"Что поменялось: {change}.\n"
                        f"Сейчас: {describe(order)}.\n"
                        f"Цена: {price_label(price)}\n"
                        f"Клиент: +{chat_id}"
                        + ("\nВы его уже согласовали, поэтому он снова ждёт решения." if revised["status"] == "confirmed" else "")
                    ) if change else (
                        f"<b>Новый расчёт.</b> {describe({'details_json': normalized, 'price': price})}.\n"
                        f"Цена: {price_label(price)}\n"
                        f"Клиент: +{chat_id}\n"
                        f"Номер заказа: {request_id.split('-')[0]}"
                        + ("\nКлиент прислал фото, как он хочет. Оно в заказе." if normalized.get("client_example") else "")
                    )
                    for manager_phone in getattr(settings, "manager_whatsapp_numbers_list", []):
                        await postgres.insert_outbound_event(
                            pg_pool,
                            chat_id=int(manager_phone),
                            channel="whatsapp",
                            external_chat_id=f"{manager_phone}@s.whatsapp.net",
                            reply_text=_new_order_text,
                            reply_markup=None,
                            bot_type="manager",
                            idempotency_key=(f"order_changed:{request_id}:{len(order['versions'])}:{manager_phone}" if change
                                             else f"new_order:{request_id}:{manager_phone}"),
                        )

    if actions.actions.get("schedule_measurement"):
        missing_measurement_fields = _missing_measurement_fields(merged_collected)
        if missing_measurement_fields:
            *others, last = missing_measurement_fields
            missing_text = f"{', '.join(others)} и {last}" if others else last
            raise ValueError(f"Чтобы записать вас, осталось узнать {missing_text}. Напишете?")

        params = ScheduleMeasurementAction(**_measurement_state_payload(merged_collected))
        product_line = wishes = ""

        if getattr(settings, "waha_url", ""):
            rid = system_collected_patch.get("_rendered_order_id") or current_collected.get("_rendered_order_id")
            if not rid or current_collected.get("_visit_consent") != rid:
                raise ValueError("Записать вас на замер по этому расчёту?")
            order = await postgres.get_order(pg_pool, rid)
            if not order or order["chat_id"] != chat_id or order["status"] not in ("new", "confirmed"):
                raise ValueError("Этот заказ уже закрыт или в работе у мастера. Хотите сделать новый расчёт?")
            await pricing_cache.reload(pg_pool)
            if not current_quote(order):
                raise ValueError("С прошлого раза изменилась цена или наличие. Пересчитать, а потом выбрать время?")
            product_line = f"Что: {describe(order)}\n"
            # What he says about one more partition is no wish for this one.
            # A glass that is matte itself is not frosted once more, so the order does not say what the state says.
            settled = pricing_cache.settle({**order["details_json"], **merged_collected})
            wanted = {**merged_collected, **{key: settled[key] for key in ("matting", "complex_pattern") if merged_collected.get(key)}}
            wishes = "" if merged_collected.get("_another") else changed_wishes(
                order, wanted, pricing_cache.materials, pricing_cache.prices)
            if wishes:
                wishes = f"После расчёта клиент выбрал другое: {wishes}. На картинке и в расчёте ещё прежний вариант."
            from src.engine.visit_decisions import wish
            wishes = " ".join(filter(None, (wishes, wish(actions.actions.get("tell_master")))))
        # Update client profile with provided contact info
        await postgres.update_client(
            pg_pool,
            chat_id,
            name=params.client_name,
            phone=params.phone,
            address=params.address,
        )

        # Schedule with conflict detection (raises ValueError on conflict)
        measurement = await schedule_measurement(
            pool=pg_pool,
            chat_id=chat_id,
            date=params.date,
            time=params.time,
            client_name=params.client_name,
            phone=params.phone,
            address=params.address,
            timezone=settings.timezone,
            order_request_id=(
                system_collected_patch.get("_rendered_order_id")
                or str(merged_collected.get("_rendered_order_id") or "").strip()
                or None
            ),
            **({"notes": wishes} if wishes else {}),
        )
        result["measurement"] = measurement
        # Remember measurement id in state so subsequent edits go through
        # update_measurement instead of re-running schedule_measurement.
        system_collected_patch["_measurement_id"] = int(measurement["id"])

        # Notify ALL managers about new measurement
        m_id = measurement["id"]
        from src.utils.datetime_format import fmt_local
        m_time = fmt_local(measurement["scheduled_time"], "%d.%m.%Y %H:%M")
        order_request_id = measurement.get("order_request_id")
        order_line = f"Номер заказа: {str(order_request_id).split('-')[0]}\n" if order_request_id else ""
        _new_measurement_text = (
            f"<b>Новая запись на замер №{m_id}</b>\n\n"
            f"Время: <b>{m_time}</b>\n"
            f"Адрес: {params.address or '—'}\n"
            f"Клиент: {params.client_name}, {params.phone}\n"
            f"{product_line}{order_line}"
            + (f"\n<b>{wishes}</b>\n" if wishes else "") + "\n"
            + ("Сможете? Ответьте здесь «подтверждаю» или назовите другое время, например «давай в 15:00». "
               f"Всё это есть и в кабинете: {settings.mini_app_url}/#measurements"
               if getattr(settings, "manual_confirmation", False)
               else "Если не подтвердить и не отклонить за 15 минут, замер подтвердится автоматически.")
        )
        for manager_phone in getattr(settings, "manager_whatsapp_numbers_list", []):
            await postgres.insert_outbound_event(
                pg_pool,
                chat_id=int(manager_phone),
                channel="whatsapp",
                external_chat_id=f"{manager_phone}@s.whatsapp.net",
                reply_text=_new_measurement_text,
                reply_markup=manager_measurement_keyboard(m_id),
                bot_type="manager",
                idempotency_key=f"new_measurement:{m_id}:{manager_phone}",
            )

    if actions.actions.get("update_measurement"):
        params = UpdateMeasurementAction(**actions.actions["update_measurement"])

        # Resolve measurement_id: prefer explicit, then state, then active row in DB.
        m_id = params.measurement_id
        if m_id is None:
            stored = current_collected.get("_measurement_id")
            try:
                m_id = int(stored) if stored is not None else None
            except (TypeError, ValueError):
                m_id = None
        if m_id is None:
            active = await get_active_measurement_for_chat(pg_pool, chat_id)
            if active:
                m_id = int(active["id"])
        if m_id is None:
            raise ValueError("Не вижу у вас записи на замер. Записать?")

        if getattr(settings, "waha_url", ""):
            if params.address is not None:
                raise ValueError("Напишите новый адрес отдельным сообщением, я передам его мастеру.")
            own = await pg_pool.fetchrow(
                "SELECT scheduled_time, pending_reschedule_at FROM measurements WHERE id=$1 AND client_chat_id=$2 "
                "AND status IN ('scheduled','confirmed')", m_id, chat_id,
            )
            if not own:
                raise ValueError("Не вижу у вас записи на замер. Записать?")
            if params.time or params.date:
                from src.engine.measurement_service import validate_time, check_conflict
                from src.engine.visit_decisions import move_question
                from src.utils.datetime_format import fmt_day, fmt_local
                if not (params.date and params.time):
                    raise ValueError("На какой день и время перенести?")
                start = validate_time(params.date, params.time, settings.timezone)
                if own["pending_reschedule_at"] == start:
                    # The master has already offered this very time, so only the client's «да» is needed.
                    raise ValueError(move_question(own))
                if await check_conflict(pg_pool, start, exclude_id=m_id):
                    raise ValueError("Это время уже занято. Какое другое подойдёт?")
                for phone in settings.manager_whatsapp_numbers_list:
                    await postgres.insert_outbound_event(
                        pg_pool, int(phone),
                        f"Клиент просит перенести замер №{m_id} с {fmt_day(own['scheduled_time'])} на {fmt_day(start)}. "
                        "Сможете? Ответьте «да, смогу» или назовите другое время. "
                        f"Кабинет: {settings.mini_app_url}/#measurements",
                        channel="whatsapp", bot_type="manager", external_chat_id=phone,
                        idempotency_key=f"request-change:{m_id}:{int(start.timestamp())}:{phone}",
                    )
                actions.reply_text = (f"Спрошу мастера, сможет ли он {fmt_day(start)}, и напишу вам. "
                                      "Пока остаётся прежнее время.")
                return result
        # Update client profile if name/phone/address provided (mirror schedule_measurement).
        if any(x is not None for x in (params.client_name, params.phone, params.address)):
            await postgres.update_client(
                pg_pool, chat_id,
                name=params.client_name, phone=params.phone, address=params.address,
            )

        measurement = await update_measurement(
            pool=pg_pool,
            measurement_id=m_id,
            date=params.date,
            time=params.time,
            timezone=settings.timezone,
            client_name=params.client_name,
            client_phone=params.phone,
            address=params.address,
        )
        result["measurement"] = measurement
        system_collected_patch["_measurement_id"] = int(measurement["id"])
        # Mirror provided fields back into collected_params so state stays consistent.
        if params.date:
            system_collected_patch["measurement_date"] = params.date
        if params.time:
            system_collected_patch["measurement_time"] = params.time
        if params.client_name is not None:
            system_collected_patch["measurement_name"] = params.client_name
        if params.phone is not None:
            system_collected_patch["measurement_phone"] = params.phone
        if params.address is not None:
            system_collected_patch["measurement_address"] = params.address

        # Notify managers about the change (best-effort via outbox).
        from src.utils.datetime_format import fmt_local
        m_time = fmt_local(measurement["scheduled_time"], "%d.%m.%Y %H:%M")
        changed_lines = []
        if params.date or params.time:
            changed_lines.append(f"⏰ Новое время: <b>{m_time}</b>")
        if params.address:
            changed_lines.append(f"📍 Новый адрес: {params.address}")
        if params.client_name:
            changed_lines.append(f"👤 Имя: {params.client_name}")
        if params.phone:
            changed_lines.append(f"📞 Телефон: {params.phone}")
        notify_text = (
            f"<b>Замер #{m_id} обновлён клиентом</b>\n\n"
            + "\n".join(changed_lines)
        ) if changed_lines else None

        if notify_text:
            for manager_phone in getattr(settings, "manager_whatsapp_numbers_list", []):
                await postgres.insert_outbound_event(
                    pg_pool,
                    chat_id=int(manager_phone),
                    channel="whatsapp",
                    external_chat_id=f"{manager_phone}@s.whatsapp.net",
                    reply_text=notify_text,
                    reply_markup=None,
                    bot_type="manager",
                    idempotency_key=f"meas_updated:{m_id}:{int(measurement.get('updated_at', measurement['scheduled_time']).timestamp())}:{manager_phone}",
                )

    if actions.actions.get("state_patch"):
        patch = StatePatch(**actions.actions["state_patch"])
        current_mode = (conversation_state or {}).get("mode", "idle")
        next_mode = patch.mode or current_mode
        if not is_valid_transition(current_mode, next_mode):
            next_mode = current_mode
        next_collected = (
            {**current_collected, **patch_collected, **system_collected_patch}
            if patch.collected_params is not None
            else {**current_collected, **system_collected_patch}
        )
        if result.get("measurement"):
            for key in _MEASUREMENT_FIELD_MAP:
                next_collected.pop(key, None)
            if next_mode == "scheduling":
                patch.step = "measurement_scheduled"
        await postgres.upsert_conversation_state(
            pg_pool,
            chat_id,
            next_mode,
            patch.step,
            next_collected,
        )
        if (
            next_collected
            and not render_created_order
            and next_mode in {"collecting", "confirming"}
            and not next_collected.get("_rendered_order_id")
        ):
            draft_status = "confirming" if next_mode == "confirming" else "collecting"
            await postgres.upsert_order_draft(pg_pool, chat_id, next_collected, status=draft_status)
    elif result.get("order_cancelled"):
        await postgres.upsert_conversation_state(pg_pool, chat_id, "idle", None, current_collected)
    elif system_collected_patch:
        await postgres.upsert_conversation_state(
            pg_pool,
            chat_id,
            current_mode,
            (conversation_state or {}).get("step"),
            {**current_collected, **system_collected_patch},
        )

    return result
