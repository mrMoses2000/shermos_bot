"""Pricing and material API routes (incl. master-CMS lifecycle)."""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from src.api.auth import require_auth
from src.api.deps import get_pool
from src.db import postgres
from src.config import settings
from src.engine.pricing_cache import pricing_cache
from src.utils.json_tools import ensure_json_object

router = APIRouter(prefix="/api/pricing", tags=["pricing"], dependencies=[Depends(require_auth)])


class PricePatch(BaseModel):
    expected_version: datetime | None = None
    name: str | None = None
    category: str | None = None
    amount: float | None = Field(default=None, ge=0, le=99999999, allow_inf_nan=False)
    currency: str | None = None
    metadata: dict | None = None


class MaterialPatch(BaseModel):
    kind: str | None = None
    name: str | None = None
    color: list[float] | None = None
    roughness: float | None = None
    price_modifier: float | None = None
    metadata: dict | None = None


class MaterialActiveBody(BaseModel):
    is_active: bool


class MaterialCreate(BaseModel):
    kind: str = Field(min_length=1)
    name: str = Field(min_length=1)
    color: list[float] | None = None
    roughness: float | None = None
    price_modifier: float | None = None
    metadata: dict | None = None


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


@router.get("/prices")
async def get_prices(pool=Depends(get_pool)):
    return {"items": await postgres.get_prices(pool)}


class AddOn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    amount: float = Field(ge=0, le=99999999, allow_inf_nan=False)
    unit: Literal["sqm", "piece"]


@router.post("/prices")
async def add_price(item: AddOn, request: Request, pool=Depends(get_pool)):
    if not item.name.strip():
        raise HTTPException(422, "Введите название услуги")
    async with pool.acquire() as conn, conn.transaction():
        price = await conn.fetchrow(
            """INSERT INTO prices(id,name,category,amount,currency,metadata)
               VALUES($1,$2,'addon',$3,'USD',$4) RETURNING *""",
            "service_" + uuid4().hex, item.name.strip(), Decimal(str(item.amount)),
            {"unit": item.unit, "manual": True},
        )
        await _record(conn, price, None, request)
    pricing_cache._loaded_at = 0
    return dict(price)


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
    if version is not None and current["updated_at"] != version:
        raise HTTPException(409, "Цена уже изменилась. Обновите прайс.")
    if fields.get("currency", current["currency"]) != current["currency"]:
        raise HTTPException(422, "Нельзя менять единицу измерения ставки.")
    if current["currency"] == "%" and fields.get("amount", 0) > 100:
        raise HTTPException(422, "Укажите значение от 0 до 100%.")
    if "amount" in fields:
        fields["amount"] = Decimal(str(fields["amount"]))
        if fields["amount"] != fields["amount"].quantize(Decimal("0.01")):
            raise HTTPException(422, "Укажите не более двух знаков после запятой.")
    meta = ensure_json_object(current["metadata"])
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
        pricing_cache._loaded_at = 0
        return result
    async with pool.acquire() as conn, conn.transaction():
        result = await _change_price(conn, price_id, fields, request, patch.expected_version)
    pricing_cache._loaded_at = 0
    return result


@router.get("/history")
async def price_history(pool=Depends(get_pool)):
    rows = await pool.fetch("""
        SELECT h.id,h.price_id,h.name,h.old_amount,h.new_amount,h.currency,h.created_at,
            CASE WHEN h.actor IS NOT NULL THEN '••• ' || right(h.actor,4) END AS actor,
            (h.old_amount IS NOT NULL AND h.price_version=p.updated_at
             AND p.amount=h.new_amount AND h.currency=p.currency) AS can_restore
        FROM price_history h JOIN prices p ON p.id=h.price_id ORDER BY h.id DESC LIMIT 100
    """)
    return {"items": [dict(row) for row in rows]}


@router.post("/history/{entry_id}/restore")
async def restore_price(entry_id: int, request: Request, pool=Depends(get_pool)):
    async with pool.acquire() as conn, conn.transaction():
        item = await conn.fetchrow("SELECT * FROM price_history WHERE id=$1", entry_id)
        if not item or item["old_amount"] is None:
            raise HTTPException(409, "Нет предыдущего значения.")
        result = await _change_price(conn, item["price_id"], {"amount": item["old_amount"]},
                                     request, item["price_version"])
    pricing_cache._loaded_at = 0
    return result


@router.get("/materials")
async def get_materials(
    pool=Depends(get_pool),
    include_inactive: bool = Query(False, alias="include_inactive"),
    kind: str | None = Query(None),
):
    return {
        "items": await postgres.get_materials(
            pool, include_inactive=include_inactive, kind=kind
        )
    }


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

    If a row with the same canonical_key already exists, it is restored
    (`{"_restored": true}` in the response) instead of being duplicated.
    Otherwise the row is created with `pending_codegen=true` and a
    codegen_task is queued.
    """
    try:
        result = await postgres.create_material_with_codegen(
            pool,
            kind=body.kind,
            name=body.name,
            color=body.color,
            roughness=body.roughness,
            price_modifier=body.price_modifier,
            metadata=body.metadata,
            actor_phone=_actor_phone(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    pricing_cache._loaded_at = 0
    return result


@router.patch("/materials/{material_id}")
async def update_material(material_id: str, patch: MaterialPatch, pool=Depends(get_pool)):
    result = await postgres.update_material(pool, material_id, **patch.model_dump(exclude_none=True))
    pricing_cache._loaded_at = 0
    return result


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
    pricing_cache._loaded_at = 0
    return result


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
