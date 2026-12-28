"""Order API routes."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from src.api.auth import require_auth
from src.api.deps import get_pool
from src.db import postgres
from src.config import settings
from src.api.portal import order_link
from src.engine import example
from src.engine.business import about, product_name
from src.engine.order_stages import progress

router = APIRouter(prefix="/api/orders", tags=["orders"], dependencies=[Depends(require_auth)])


class OrderStatusPatch(BaseModel):
    status: Literal["new", "confirmed", "in_progress", "completed", "cancelled"]
    note: str = ""


@router.get("")
async def list_orders(
    status: str | None = None,
    search: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    pool=Depends(get_pool),
):
    items = await postgres.list_orders(pool, status=status, search=search, limit=limit, offset=offset)
    for order in items:
        order["title"] = product_name(order.get("details_json") or {})
        order["about"] = about(order)
        order["progress"] = progress(order.get("status"), order.get("visit_status"))
    if settings.waha_url and len(settings.jwt_secret) >= 32:
        for order in items:
            if order.get("render_paths"):
                order["preview"] = order_link(order["request_id"])
    return {"items": items}


@router.get("/{request_id}")
async def get_order(request_id: str, pool=Depends(get_pool)):
    order = await postgres.get_order(pool, request_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@router.get("/{request_id}/example")
async def client_example(request_id: str):
    """The picture that the client sent as an example. Only staff can open it."""
    path = example.order_path(request_id)
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail="Фото не найдено.")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@router.patch("/{request_id}/status")
async def update_status(request_id: str, patch: OrderStatusPatch, pool=Depends(get_pool)):
    try:
        return await postgres.update_order_status(pool, request_id, patch.status, patch.note)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Заказ не найден.") from exc
