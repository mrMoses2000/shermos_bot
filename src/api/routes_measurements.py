"""Measurement API routes for Mini App CMS."""

from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from src.api.auth import require_auth
from src.api.deps import get_pool
from src.api.portal import order_link
from src.config import settings
from src.engine.visit_decisions import decide
from src.db import postgres
from src.engine.measurement_service import (
    get_available_slots,
    get_measurements_for_date,
    update_measurement_status,
)

router = APIRouter(
    prefix="/api/measurements",
    tags=["measurements"],
    dependencies=[Depends(require_auth)],
)


@router.get("")
async def list_measurements(
    upcoming_only: bool = True,
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    pool=Depends(get_pool),
):
    """List measurements with optional filters."""
    items = await postgres.list_measurements(pool, upcoming_only=upcoming_only, limit=limit)
    if status:
        items = [m for m in items if m.get("status") == status]
    if settings.waha_url and len(settings.jwt_secret) >= 32:
        for visit in items:
            if visit.get("order_request_id"):
                visit["preview"] = order_link(visit["order_request_id"])
    return {"items": items, "timezone": settings.timezone}


@router.get("/date/{date}")
async def measurements_by_date(date: str, pool=Depends(get_pool)):
    """Get all measurements for a specific date (calendar day view)."""
    return {"items": await get_measurements_for_date(pool, date, settings.timezone)}


@router.get("/slots/{date}")
async def available_slots(date: str, pool=Depends(get_pool)):
    """Get available time slots for a specific date."""
    slots = await get_available_slots(pool, date, settings.timezone)
    return {"date": date, "slots": slots}


@router.get("/client/{chat_id}")
async def client_measurements(chat_id: int, pool=Depends(get_pool)):
    """Get all measurements for a specific client."""
    return {"items": await postgres.get_measurements_for_client(pool, chat_id)}


class StatusUpdate(BaseModel):
    status: str
    reason: str = ""


@router.patch("/{measurement_id}/status")
async def change_measurement_status(
    measurement_id: int,
    body: StatusUpdate,
    request: Request,
    pool=Depends(get_pool),
):
    """Change measurement status (confirm, reject, cancel, complete)."""
    try:
        result = await _change(
            pool, measurement_id, body.status, reason=body.reason, by=_phone(request)
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{measurement_id}/confirm")
async def confirm_measurement(measurement_id: int, request: Request, pool=Depends(get_pool)):
    """Shortcut to confirm a measurement."""
    try:
        return await _change(pool, measurement_id, "confirmed", by=_phone(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{measurement_id}/complete")
async def complete_measurement(measurement_id: int, request: Request, pool=Depends(get_pool)):
    """Mark measurement as completed (after the visit)."""
    try:
        return await _change(pool, measurement_id, "completed", by=_phone(request))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _phone(request: Request) -> str:
    """Who works in the cabinet, see require_auth. Empty for the emergency admin token."""
    return (getattr(request.state, "user", None) or {}).get("phone", "")


async def _change(pool, mid, status, reason="", by=""):
    if settings.waha_url:
        return await decide(pool, mid, status, reason=reason, by=by)
    return await update_measurement_status(pool, mid, status, reason=reason)


class Proposal(BaseModel):
    date: str
    time: str


@router.post("/{measurement_id}/proposal")
async def proposal(measurement_id: int, body: Proposal, request: Request, pool=Depends(get_pool)):
    try:
        return await decide(pool, measurement_id, "proposal", date=body.date, time=body.time, by=_phone(request))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/followups")
async def followups(pool=Depends(get_pool)):
    from src.engine.business import due_followups
    return {"items": await due_followups(pool)}


@router.post("/followups/{last_id}/dismiss")
async def dismiss(last_id: int, pool=Depends(get_pool)):
    await pool.execute("""
        UPDATE chat_messages SET followup_closed_at=now()
        WHERE id=$1 AND role='assistant' AND followup_closed_at IS NULL
    """, last_id)
    return {"ok": True}


class AddressDecision(BaseModel):
    accept: bool
    address: str


@router.post("/{measurement_id}/address")
async def address_decision(measurement_id: int, body: AddressDecision, pool=Depends(get_pool)):
    from src.engine.visit_decisions import decide_address
    try:
        return await decide_address(pool, measurement_id, body.address, body.accept)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/alerts")
async def list_alerts(pool=Depends(get_pool)):
    from src.engine.visit_alerts import outstanding
    return {"items": await outstanding(pool)}


@router.post("/alerts/{alert_id}/ack")
async def acknowledge_alert(alert_id: int, actor=Depends(require_auth), pool=Depends(get_pool)):
    from src.engine.visit_alerts import acknowledge
    try:
        return await acknowledge(pool, alert_id, actor["sub"])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
