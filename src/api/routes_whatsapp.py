"""Internal WhatsApp ingress route used by whatsapp-bridge."""

from __future__ import annotations

import aiohttp
from fastapi import APIRouter, HTTPException, Request

from src.bot.whatsapp_ingress import enqueue_whatsapp_inbound, is_bridge_secret_valid
from src.config import settings
from src.db.redis_client import RedisClient
from src.utils.logger import setup_logger

router = APIRouter()
logger = setup_logger(__name__)
MESSAGES_PER_HOUR = 90


async def _get_redis_client(request: Request) -> RedisClient:
    redis_client = getattr(request.app.state, "redis_client", None)
    if redis_client is None:
        redis_client = RedisClient(settings.redis_url)
        await redis_client.connect()
        request.app.state.redis_client = redis_client
    return redis_client


@router.post("/internal/whatsapp/inbound")
async def whatsapp_inbound(request: Request) -> dict:
    if not is_bridge_secret_valid(request.headers.get("x-bridge-secret")):
        logger.warning("whatsapp_ingress_secret_mismatch")
        raise HTTPException(status_code=401, detail="unauthorized")

    try:
        payload = await request.json()
        redis_client = await _get_redis_client(request)
        result = await enqueue_whatsapp_inbound(
            request.app.state.pg_pool,
            redis_client,
            payload,
        )
        return {"ok": True, **result}
    except HTTPException:
        raise
    except PermissionError as exc:
        logger.warning("whatsapp_ingress_forbidden", extra={"error": str(exc)})
        raise HTTPException(status_code=403, detail="forbidden") from exc
    except Exception as exc:
        logger.exception("whatsapp_ingress_error", extra={"error": str(exc)})
        raise HTTPException(status_code=500, detail="ingress_failed") from exc


@router.post("/internal/waha", include_in_schema=False)
async def waha_inbound(request: Request):
    from src.bot import waha

    if not waha.valid_signature(await request.body(), request.headers.get("x-webhook-hmac", "")):
        raise HTTPException(401, "unauthorized")
    try:
        payload = await waha.normalize(await request.json())
    except (ValueError, TimeoutError, aiohttp.ClientError) as exc:
        logger.error("waha_inbound_not_accepted", extra={"error": type(exc).__name__})
        raise HTTPException(503, "retry later") from exc
    if not payload:
        return {"queued": False}
    redis = await _get_redis_client(request)
    if payload["bridge_role"] == "client":
        # The chat is open to everybody, and every message costs the model some seconds.
        allowed, count = await redis.rate_limit_check(f"inbound:{payload['phone_e164']}", MESSAGES_PER_HOUR, 3600)
        if not allowed:
            logger.warning("client_writes_too_much", extra={"phone_end": payload["phone_e164"][-4:], "count": count})
            return {"queued": False}
    async with request.app.state.pg_pool.acquire() as conn, conn.transaction():
        # A failed Redis write must roll back dedup so WAHA can retry.
        return await enqueue_whatsapp_inbound(conn, redis, payload)
