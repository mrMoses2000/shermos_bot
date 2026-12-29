"""Pricing and material API routes (incl. master-CMS lifecycle)."""

from datetime import datetime
from decimal import Decimal
from time import time_ns
from typing import Annotated, Any, Literal
from uuid import uuid4

import asyncpg

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, StringConstraints

from src.api.auth import require_auth
from src.api.deps import get_pool
from src.db import postgres
from src.config import settings
from src.engine import kinds, steps
from src.engine.business import convert_price, price_lines
from src.engine.pricing_cache import general_id, pricing_cache
from src.engine.pricing_engine import calculate_price
from src.llm.live_catalog import price_args
from src.render.photo.layout import look_of
from src.utils.json_tools import ensure_json_object
from src.utils.query_parser import normalize_render_params

router = APIRouter(prefix="/api/pricing", tags=["pricing"], dependencies=[Depends(require_auth)])


Amount = Annotated[float, Field(ge=0, le=99999999, allow_inf_nan=False)]
Color = Annotated[list[Annotated[float, Field(ge=0, le=1)]], Field(min_length=3, max_length=4)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Look = Literal["clear", "fluted", "matte", "gloss", "metal"]


class PricePatch(BaseModel):
    expected_version: datetime | None = None
    name: str | None = None
    category: str | None = None
    amount: float | None = Field(default=None, ge=0, le=99999999, allow_inf_nan=False)
    currency: str | None = None
    metadata: dict | None = None
    unset: Literal[True] | None = None  # The master names the price after the visit.
    threshold_sqm: float | None = Field(default=None, gt=0, le=10000, allow_inf_nan=False)  # Where the discount begins.


class MaterialPatch(BaseModel):
    kind: str | None = None
    name: Name | None = None
    color: Color | None = None
    look: Look | None = None
    roughness: float | None = None
    price_modifier: float | None = None
    metadata: dict | None = None


class MaterialActiveBody(BaseModel):
    is_active: bool


class MaterialCreate(BaseModel):
    kind: str = Field(min_length=1)
    name: Name
    color: Color | None = None
    look: Look | None = None
    roughness: float | None = None
    price_modifier: float | None = None
    metadata: dict | None = None
    # Prices of the new material. An empty price of glass means that the master names it after the visit.
    framed: Amount | None = None
    frameless: Amount | None = None
    percent: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)


class CodegenResolveBody(BaseModel):
    status: str = "merged"  # merged | cancelled
    commit_sha: str | None = None


def _actor_phone(request: Request) -> str | None:
    """JWT auth puts the manager phone into request.state.user (see api/auth.py)."""
    user = getattr(request.state, "user", None)
    if not user:
        return None
    if isinstance(user, dict):
        return user.get("phone")
    return getattr(user, "phone", None)


def _can_switch(row) -> bool:
    """What the owner may take off sale. The handle and the discount are switched off with a zero."""
    return row["category"] == "service" or row["category"] == "addon" and row["id"] != "addon_handle"


@router.get("/prices")
async def get_prices(pool=Depends(get_pool)):
    """Surcharges and services. What the owner can switch on again comes too, rows of old lists do not."""
    return {"items": [row for row in await postgres.get_prices(pool)
                      if not row["type_id"] and (row["is_active"] or _can_switch(row))]}


@router.get("/kinds")
async def get_kinds():
    """What a type of partition may look like."""
    return kinds.lists()


class Active(BaseModel):
    is_active: bool


@router.post("/prices/{price_id}/active")
async def switch_price(price_id: str, body: Active, pool=Depends(get_pool)):
    row = await pool.fetchrow("SELECT * FROM prices WHERE id=$1", price_id)
    if not row or not _can_switch(row):
        raise HTTPException(404, "Эту строку нельзя убрать из прайса.")
    return dict(await pool.fetchrow("UPDATE prices SET is_active=$2 WHERE id=$1 RETURNING *", price_id, body.is_active))


class Service(BaseModel):
    name: Name
    amount: Amount
    unit: Literal["sqm", "piece", "order"]
    # "always": in every calculation. "ask": only when the client asks for it.
    mode: Literal["always", "ask"] = "ask"


@router.post("/prices")
async def add_service(item: Service, request: Request, pool=Depends(get_pool)):
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('prices:service'))")
        # After a lost answer the page asks to repeat. Two equal rows would both be counted.
        if any(row["name"].casefold() == item.name.casefold() for row in await conn.fetch("SELECT name FROM prices WHERE category='service'")):
            raise HTTPException(409, f"«{item.name}» уже есть в списке услуг.")
        price = await conn.fetchrow(
            """INSERT INTO prices(id,name,category,amount,currency,metadata)
               VALUES($1,$2,'service',$3,'USD',$4) RETURNING *""",
            "service_" + uuid4().hex[:8], item.name, Decimal(str(item.amount)),
            {"unit": item.unit, "mode": item.mode},
        )
        await _record(conn, price, None, request)
    return dict(price)


class ServicePatch(BaseModel):
    name: Name | None = None
    unit: Literal["sqm", "piece", "order"] | None = None
    mode: Literal["always", "ask"] | None = None
    is_active: bool | None = None


@router.patch("/services/{price_id}")
async def change_service(price_id: str, patch: ServicePatch, pool=Depends(get_pool)):
    rules = patch.model_dump(exclude_none=True, exclude={"name", "is_active"})
    row = await pool.fetchrow("""
        UPDATE prices SET metadata = metadata || $2::jsonb, is_active = coalesce($3, is_active), name = coalesce($4, name),
            -- A sum typed for the old unit is refused: the page that still shows it has the old version.
            updated_at = CASE WHEN metadata @> ($2::jsonb - 'mode') THEN updated_at ELSE clock_timestamp() END
        WHERE id=$1 AND category='service' RETURNING *
    """, price_id, rules, patch.is_active, patch.name)
    if not row:
        raise HTTPException(404, "Услуга не найдена.")
    return dict(row)


Sum = Annotated[Decimal, Field(ge=0, le=9999999, allow_inf_nan=False, decimal_places=2)]
Size = Annotated[Decimal, Field(ge=0, allow_inf_nan=False, decimal_places=3)]


class Step(BaseModel):
    """The price up to a size. Without a limit: for any larger size. Without sums: the master names the price."""
    up_to: Size | None = None
    per_item: Sum | None = None
    per_sqm: Sum | None = None
    sqm_included: Size = Field(default=Decimal(0), le=100)  # Square metres that the price per item already covers.


class TypeFields(BaseModel):
    """A type of partition: what it is, what its price depends on and how much it costs."""
    name: Name
    opening: str
    form: str | None = None
    measure: Literal["none", "width", "side", "area"]
    note: str = Field(default="", max_length=300)
    steps: list[Step] = Field(max_length=20)
    # Surcharges of this type only, by the id of the general row that they replace.
    own: dict[str, Sum] = Field(default={}, max_length=60)


class NewType(TypeFields):
    group: str


class TypeChange(TypeFields):
    expected_version: datetime


def _checked(group: str, opening: str, form: str | None) -> dict:
    look = {"group": group, "opening": opening, **({"form": form} if form else {})}
    if wrong := kinds.check(look):
        raise HTTPException(422, wrong)
    return look


def _checked_steps(item: TypeFields) -> list[dict]:
    """The steps as they are saved: by size, without empty ends. What the database would refuse is said in words here."""
    if item.measure not in kinds.measures(item.form):
        raise HTTPException(422, "Выберите, от чего зависит цена: у этой формы такого размера нет.")
    limits = [step.up_to for step in item.steps]
    if len(set(limits)) < len(limits):
        raise HTTPException(422, "Две ступени с одинаковым размером. Оставьте одну." if limits.count(None) < 2
                            else "Размер можно не указывать только в последней ступени.")
    if item.measure == "none" and any(limit is not None for limit in limits):
        raise HTTPException(422, "Выберите, от чего зависит цена, иначе размер ступени не с чем сравнить.")
    for limit in (limit for limit in limits if limit is not None):
        if not 0 < limit <= (100 if item.measure == "area" else 20):
            raise HTTPException(422, f"Размер {limit} не подходит. " + (
                "Введите площадь в м², например 3." if item.measure == "area" else "Введите его в метрах: 1,2, а не 120."))
    kept = [step for step in item.steps if step.up_to is not None or step.per_item or step.per_sqm]
    return steps.ordered([{"up_to": step.up_to, "per_item": step.per_item or None, "per_sqm": step.per_sqm or None,
                           # Without a price per item nothing is covered yet.
                           "sqm_included": step.sqm_included if step.per_item and step.per_sqm else Decimal(0)} for step in kept])


async def _check_free(conn, name: str, look: dict, own_id: str = "") -> str:
    """The client hears the name, and by the look the bot finds the price. So neither may belong to another type of the group."""
    name = " ".join(name.split())
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('partition_types'))")  # Two equal ones at the same moment.
    others = [row for row in await postgres.get_types(conn) if row["id"] != own_id and row["look"]["group"] == look["group"]]
    if same := next((row for row in others if row["name"].casefold() == name.casefold()), None):
        raise HTTPException(409, f"«{same['name']}» уже есть в списке." + ("" if same["is_active"] else " Это изделие убрано, его можно вернуть."))
    _check_look(others, look)
    return name


def _check_look(others: list[dict], look: dict) -> None:
    if look["opening"] != "other" and (same := next((row for row in others if row["is_active"] and row["look"] == look), None)):
        raise HTTPException(409, f"Такое изделие уже есть: «{same['name']}». Если цена зависит от размера, добавьте в него ступень.")


async def _with_own(conn, types: list[dict]) -> list[dict]:
    """Types with the surcharges that count for them alone."""
    rows = await conn.fetch("SELECT id, type_id, amount FROM prices WHERE type_id IS NOT NULL AND is_active")
    return [{**item, "own": {general_id(row): float(row["amount"]) for row in rows if row["type_id"] == item["id"]}} for item in types]


@router.get("/types")
async def get_types(pool=Depends(get_pool)):
    return {"items": await _with_own(pool, await postgres.get_types(pool))}


@router.post("/types")
async def add_type(item: NewType, request: Request, pool=Depends(get_pool)):
    look = _checked(item.group, item.opening, item.form)
    async with pool.acquire() as conn, conn.transaction():
        # Types are read in the order of ids, so the list keeps the order in which it was written.
        return await _save_type(conn, f"type_{time_ns() // 1000:014x}{uuid4().hex[:4]}", look, item, None, request)


@router.put("/types/{type_id}")
async def change_type(type_id: str, item: TypeChange, request: Request, pool=Depends(get_pool)):
    async with pool.acquire() as conn, conn.transaction():
        old = await _type_to_change(conn, type_id, item.expected_version)
        return await _save_type(conn, type_id, _checked(old["look"]["group"], item.opening, item.form), item, old, request)


@router.post("/types/{type_id}/active")
async def switch_type(type_id: str, body: Active, pool=Depends(get_pool)):
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('partition_types'))")
        item = await _type_to_change(conn, type_id)
        if body.is_active:
            _check_look([row for row in await postgres.get_types(conn) if row["id"] != type_id], item["look"])
        await conn.execute("UPDATE partition_types SET is_active=$2, updated_at=clock_timestamp() WHERE id=$1", type_id, body.is_active)
        return (await _with_own(conn, await postgres.get_types(conn, type_id)))[0]


async def _type_to_change(conn, type_id: str, version: datetime | None = None) -> dict:
    if not await conn.fetchval("SELECT 1 FROM partition_types WHERE id=$1 FOR UPDATE", type_id):
        raise HTTPException(404, "Такого изделия нет в списке.")
    item = (await postgres.get_types(conn, type_id))[0]
    if version is not None and item["updated_at"] != version:
        raise HTTPException(409, "Изделие уже изменили на другом устройстве. Проверьте новые цены и повторите.")
    return item


async def _save_type(conn, type_id: str, look: dict, item: TypeFields, old: dict | None, request: Request) -> dict:
    ladder = _checked_steps(item)
    name = await _check_free(conn, item.name, look, type_id)
    saved = await postgres.save_type(conn, {"id": type_id, "name": name, "look": look, "measure": item.measure,
                                            "note": item.note.strip(), "steps": ladder})
    await _record_steps(conn, saved, old, request)
    await _save_own(conn, saved, item.own, request)
    return (await _with_own(conn, [saved]))[0]


async def _record_steps(conn, saved: dict, old: dict | None, request: Request) -> None:
    before, now = ({key: row[key] for key in ("measure", "steps")} if row else None for row in (old, saved))
    if before != now:
        await conn.execute("""
            INSERT INTO price_history(type_id,name,old_steps,new_steps,currency,actor,price_version) VALUES ($1,$2,$3,$4,'USD',$5,$6)
        """, saved["id"], saved["name"], before, now, _actor_phone(request), saved["updated_at"])


async def _save_own(conn, item: dict, own: dict[str, Decimal], request: Request) -> None:
    """Surcharges for this type alone. One that is not named any more gives way to the general one."""
    for gone in await conn.fetch("""
        UPDATE prices SET is_active=false WHERE type_id=$1 AND is_active AND split_part(id, '@', 1) <> ALL ($2::text[]) RETURNING *
    """, item["id"], list(own)):
        await _record(conn, {**gone, "amount": None}, gone["amount"], request)
    for key, amount in own.items():
        row = await conn.fetchrow("SELECT * FROM prices WHERE id=$1 AND type_id IS NULL AND category IN ('glass', 'frame', 'addon')", key)
        if not row or key == "addon_handle":
            raise HTTPException(422, "Такой доплаты в прайсе нет. Обновите страницу.")
        if row["currency"] == "%" and amount > 100:
            raise HTTPException(422, "Укажите значение от 0 до 100%.")
        before = await conn.fetchrow("SELECT * FROM prices WHERE id=$1", f"{key}@{item['id']}")
        if before and before["is_active"] and before["amount"] == amount:
            continue
        price = await conn.fetchrow("""
            INSERT INTO prices(id,name,category,amount,currency,metadata,material_id,type_id) VALUES($1,$2,$3,$4,$5,$6::jsonb - 'unset',$7,$8)
            ON CONFLICT (id) DO UPDATE SET amount=EXCLUDED.amount, name=EXCLUDED.name, is_active=true, updated_at=clock_timestamp() RETURNING *
        """, f"{key}@{item['id']}", row["name"], row["category"], amount, row["currency"], row["metadata"], row["material_id"], item["id"])
        await _record(conn, price, before["amount"] if before and before["is_active"] else None, request)


Metres = Annotated[float, Field(gt=0, le=30, allow_inf_nan=False)]


class Preview(BaseModel):
    kind: str
    form: str | None = None
    height: Metres
    width_a: Metres
    width_b: Metres | None = None
    width_c: Metres | None = None
    glass_type: str = "1"
    frame_color: str = "1"
    matting: str = "none"
    add_handle: bool = False
    complex_pattern: bool = False
    services: dict[str, Annotated[int, Field(ge=1, le=100)]] = {}


@router.post("/preview")
async def preview(asked: Preview, pool=Depends(get_pool)):
    """The same calculation that the client gets. Nothing is saved."""
    await pricing_cache.reload(pool)
    row = pricing_cache.types.get(asked.kind)
    if not row or not row["is_active"]:
        raise HTTPException(422, "Этого изделия нет в прайсе или оно выключено.")
    look = row["look"]
    if look["opening"] == "other":
        return {"total_price": None, "currency": "USD", "on_request": True, "product": row["name"], "lines": [], "details": {},
                "reason": "Такое изделие считает мастер. Бот называет клиенту только цену из этой строки."}
    look = _checked(look["group"], look["opening"], asked.form or look.get("form"))
    params = {**asked.model_dump(exclude_none=True, exclude={"form"}), **kinds.params_of(look), "shape_side": "left"}
    params = pricing_cache.settle(normalize_render_params(params))
    # The client names an own type of the owner, and then it counts. A general one he does not name: a closer one for this form counts.
    if row["id"] in kinds.STANDARD:
        params["kind"] = None
    try:
        pricing_cache.require_quotable(params)
        price = calculate_price(**price_args(params))
    except KeyError as exc:
        raise HTTPException(422, "Для такого набора не хватает цены.") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await convert_price(pool, price)
    # Another type may count than the one that was asked about: the page says which one and by which step.
    counted, _ = pricing_cache.price_step(params)
    return {**price, "product": (counted or row)["name"], "ladder": steps.words(counted or row), "reason": pricing_cache.missing_price(params),
            "lines": [{"name": name, "amount": amount} for name, amount in price_lines(price)]}


async def _record(conn, price, previous, request):
    await conn.execute("""
        INSERT INTO price_history(price_id,name,old_amount,new_amount,currency,actor,price_version)
        VALUES ($1,$2,$3,$4,$5,$6,$7)
    """, price["id"], price["name"], previous, price["amount"], price["currency"],
        _actor_phone(request), price["updated_at"])


async def _change_price(conn, price_id, fields, request, version=None):
    current = await conn.fetchrow("SELECT * FROM prices WHERE id=$1 FOR UPDATE", price_id)
    if not current:
        raise HTTPException(404, "Позиция не найдена.")
    if current["category"] in ("replaced", "product"):  # A page opened before the types. The bot does not read this row any more.
        raise HTTPException(422, "Прайс обновился. Обновите страницу.")
    if version is not None and current["updated_at"] != version:
        raise HTTPException(409, "Цена уже изменилась. Обновите прайс.")
    if fields.get("currency", current["currency"]) != current["currency"]:
        raise HTTPException(422, "Нельзя менять единицу измерения ставки.")
    if current["currency"] == "%" and fields.get("amount", 0) > 100:
        raise HTTPException(422, "Укажите значение от 0 до 100%.")
    unset, threshold = fields.pop("unset", False), fields.pop("threshold_sqm", None)
    meta = ensure_json_object(current["metadata"])
    if unset:
        if current["category"] != "glass":
            raise HTTPException(422, "У этой строки цена нужна всегда. Если доплаты нет, поставьте 0.")
        # No history entry: it keeps sums, and "not named" is none.
        return await postgres.update_price(conn, price_id, amount=Decimal(0), metadata={**meta, "unset": True})
    if threshold is not None:
        if "threshold_sqm" not in meta:
            raise HTTPException(422, "Площадь задаётся только у скидки за объём.")
        meta.pop("description", None)
        return await postgres.update_price(conn, price_id, metadata={**meta, "threshold_sqm": threshold})
    if "amount" in fields:
        fields["amount"] = Decimal(str(fields["amount"]))
        if fields["amount"] != fields["amount"].quantize(Decimal("0.01")):
            raise HTTPException(422, "Укажите не более двух знаков после запятой.")
    was_unset = bool(meta.pop("unset", False)) and "amount" in fields
    if was_unset:
        fields["metadata"] = meta
    elif all(current[key] == value for key, value in fields.items()):
        return dict(current)
    price = await postgres.update_price(conn, price_id, **fields)
    if was_unset or current["amount"] != price["amount"]:
        # "Not set" is not a price, so the history offers no way back to it.
        await _record(conn, price, None if was_unset else current["amount"], request)
    return price


@router.patch("/prices/{price_id}")
async def update_price(price_id: str, patch: PricePatch, request: Request, pool=Depends(get_pool)):
    fields = patch.model_dump(exclude_none=True, exclude={"expected_version"})
    if not settings.waha_url:
        result = await postgres.update_price(pool, price_id, **fields)
        return result
    async with pool.acquire() as conn, conn.transaction():
        result = await _change_price(conn, price_id, fields, request, patch.expected_version)
    return result


@router.get("/history")
async def price_history(pool=Depends(get_pool)):
    """Changes of sums, and of the steps of a type as one entry in words."""
    rows = await pool.fetch("""
        SELECT h.id,h.price_id,h.type_id,coalesce(p.name || coalesce(' («' || own.name || '»)', ''),t.name) AS name,
            h.old_amount,h.new_amount,h.old_steps,h.new_steps,h.currency,h.created_at,
            CASE WHEN h.actor IS NOT NULL THEN '••• ' || right(h.actor,4) END AS actor,
            -- Every change of steps is written here, so the last entry of a type always has the steps of today.
            CASE WHEN h.type_id IS NOT NULL THEN h.old_steps IS NOT NULL
                      AND h.id=(SELECT max(l.id) FROM price_history l WHERE l.type_id=h.type_id)
                 ELSE h.old_amount IS NOT NULL AND p.is_active AND h.price_version=p.updated_at AND p.category<>'replaced'
                      AND p.amount=h.new_amount AND h.currency=p.currency END AS can_restore
        FROM price_history h LEFT JOIN prices p ON p.id=h.price_id LEFT JOIN partition_types own ON own.id=p.type_id
            LEFT JOIN partition_types t ON t.id=h.type_id
        ORDER BY h.id DESC LIMIT 100
    """)
    return {"items": [{**row, **{key: row[key] and steps.words(ensure_json_object(row[key])) for key in ("old_steps", "new_steps")}}
                      for row in map(dict, rows)]}


@router.post("/history/{entry_id}/restore")
async def restore_price(entry_id: int, request: Request, pool=Depends(get_pool)):
    async with pool.acquire() as conn, conn.transaction():
        item = await conn.fetchrow("SELECT * FROM price_history WHERE id=$1", entry_id)
        if not item or item["old_amount"] is None and item["old_steps"] is None:
            raise HTTPException(409, "Нет предыдущего значения.")
        if item["type_id"]:
            old, before = await _type_to_change(conn, item["type_id"]), ensure_json_object(item["old_steps"])
            if entry_id != await conn.fetchval("SELECT max(id) FROM price_history WHERE type_id=$1", item["type_id"]):
                raise HTTPException(409, "Цену уже изменили ещё раз. Обновите историю.")
            if before["measure"] not in kinds.measures(old["look"].get("form")):
                raise HTTPException(409, "У изделия теперь другая форма, прежняя цена к ней не подходит.")
            saved = await postgres.save_type(conn, {**old, **before})
            await _record_steps(conn, saved, old, request)
            return (await _with_own(conn, [saved]))[0]
        type_id = await conn.fetchval("SELECT type_id FROM prices WHERE id=$1", item["price_id"])
        if type_id:
            await _type_to_change(conn, type_id)
        price = await _change_price(conn, item["price_id"], {"amount": item["old_amount"]}, request, item["price_version"])
        if not type_id:
            return price
        # A surcharge of one type is shown in its form, so a form that is open somewhere has to notice it.
        await conn.execute("UPDATE partition_types SET updated_at=clock_timestamp() WHERE id=$1", type_id)
        return (await _with_own(conn, await postgres.get_types(conn, type_id)))[0]


@router.get("/materials")
async def get_materials(
    pool=Depends(get_pool),
    include_inactive: bool = Query(False, alias="include_inactive"),
    kind: str | None = Query(None),
):
    return {"items": [_with_look(item) for item in await postgres.get_materials(pool, include_inactive=include_inactive, kind=kind)]}


def _with_look(item: dict[str, Any]) -> dict[str, Any]:
    kind = item["kind"]
    return {**item, "look": item["metadata"].get("look") or look_of({}, kind, item["id"].removeprefix(f"{kind}_"))}


@router.get("/materials/search")
async def search_materials(
    q: str = Query(..., min_length=1),
    limit: int = Query(5, ge=1, le=20),
    pool=Depends(get_pool),
):
    return {"items": await postgres.search_materials(pool, q, limit=limit)}


@router.post("/materials")
async def create_material(body: MaterialCreate, request: Request, pool=Depends(get_pool)):
    """Create a new material from the CMS.

    A material of this name that is off sale comes back with the new colour, look and prices
    (`{"_restored": true}` in the response). One that is on sale stays as it is: 409.
    """
    try:
        result = await postgres.create_material_with_codegen(
            pool,
            kind=body.kind,
            name=body.name,
            color=body.color,
            roughness=body.roughness,
            price_modifier=body.price_modifier,
            metadata={**(body.metadata or {}), **({"look": body.look} if body.look else {})},
            actor_phone=_actor_phone(request),
            prices={"percent": body.percent} if body.kind == "frame" else
                   {"framed": body.framed, "frameless": body.frameless},
        )
    except postgres.OnSale as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _with_look(result)


@router.patch("/materials/{material_id}")
async def update_material(material_id: str, patch: MaterialPatch, request: Request, pool=Depends(get_pool)):
    fields = patch.model_dump(exclude_none=True, exclude={"look"})
    try:
        async with pool.acquire() as conn, conn.transaction():
            result = await postgres.update_material(conn, material_id, look=patch.look, actor_phone=_actor_phone(request), **fields)
    except asyncpg.UniqueViolationError as exc:
        raise HTTPException(409, "Материал с таким названием уже есть.") from exc
    return _with_look(result)


@router.post("/materials/{material_id}/active")
async def set_material_active(
    material_id: str,
    body: MaterialActiveBody,
    request: Request,
    pool=Depends(get_pool),
):
    try:
        result = await postgres.set_material_active(
            pool,
            material_id,
            body.is_active,
            actor_phone=_actor_phone(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return _with_look(result)


@router.get("/codegen/tasks")
async def list_codegen_tasks(
    status: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    pool=Depends(get_pool),
):
    return {"items": await postgres.list_codegen_tasks(pool, status=status, limit=limit)}


@router.post("/codegen/tasks/{task_id}/dispatch")
async def dispatch_codegen_task(task_id: int, pool=Depends(get_pool)):
    """Generate the prompt text for this task and mark it as `prompt_issued`.

    Master-bot calls this from /codegen_dispatch; CMS UI exposes a button
    that hits the same endpoint and shows the prompt in a modal.
    """
    from src.utils.codegen_prompt import build_codegen_prompt

    tasks = await postgres.list_codegen_tasks(pool, limit=200)
    target = next((t for t in tasks if t["id"] == task_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Codegen task not found")
    prompt = build_codegen_prompt(target)
    updated = await postgres.mark_codegen_task(
        pool, task_id, status="prompt_issued", prompt_text=prompt
    )
    return {"task": updated, "prompt": prompt}


@router.post("/codegen/tasks/{task_id}/resolve")
async def resolve_codegen_task(
    task_id: int,
    body: CodegenResolveBody,
    pool=Depends(get_pool),
):
    """Master closes a task: status='merged' once the codegen PR is merged."""
    if body.status not in {"merged", "cancelled"}:
        raise HTTPException(status_code=400, detail="status must be merged|cancelled")
    updated = await postgres.mark_codegen_task(
        pool, task_id, status=body.status, commit_sha=body.commit_sha
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Codegen task not found")
    return updated


class PolicyChange(BaseModel):
    usd_kgs: float | None = Field(default=None, ge=0.0001, le=100000, allow_inf_nan=False)
    followup_hours: int | None = Field(default=None, ge=0, le=720)


@router.get("/policy")
async def read_policy(pool=Depends(get_pool)):
    from src.engine.business import get_policy
    return await get_policy(pool)


@router.patch("/policy")
async def change_policy(body: PolicyChange, pool=Depends(get_pool)):
    return dict(await pool.fetchrow("""
        UPDATE business_policy
        SET usd_kgs=COALESCE($1::float,usd_kgs), followup_hours=COALESCE($2,followup_hours)
        WHERE singleton RETURNING usd_kgs::float, followup_hours
    """, body.usd_kgs, body.followup_hours))
