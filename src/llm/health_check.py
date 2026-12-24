"""Can the bot think? The worker asks how much both models have left and tells the owners what they should know."""

from __future__ import annotations

import asyncio

from src.config import settings
from src.llm.executor import call_llm, usage
from src.llm.quota import warn_owners
from src.utils.logger import setup_logger

logger = setup_logger(__name__)

_HEALTH_PROMPT = 'Respond with exactly: {"reply_text":"ok","actions":null}'
_gemini_healthy = True


def is_gemini_healthy() -> bool:
    return _gemini_healthy


async def _one_tick(pool=None) -> None:
    """Run a single health-check iteration (extracted for testability)."""
    global _gemini_healthy
    try:
        if settings.inference_url and pool is not None:
            # Asking how much is left also shows that the program works, and it costs nothing of the limit.
            state = await usage()
            answers = state["codex" if state["engine"] == "codex" else "limits"]
            _gemini_healthy = bool(answers) and all(row["left"] > 0 for row in answers)
            logger.info("model_limits", extra={
                "engine": state["engine"], **{name: {row["name"]: row["left"] for row in state[name]} for name in ("limits", "codex")}})
            await warn_owners(pool, state)
            return
        result = await call_llm(_HEALTH_PROMPT)
        if "ok" in result.lower():
            if not _gemini_healthy:
                logger.info("gemini_health_recovered")
            _gemini_healthy = True
        else:
            logger.warning("gemini_health_unexpected_output", extra={"output": result[:200]})
            _gemini_healthy = False
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        _gemini_healthy = False
        logger.critical("gemini_health_check_failed", extra={"error": str(exc)})


async def run_gemini_health_check(interval: int | None = None, pool=None) -> None:
    if interval is None:
        interval = 600 if settings.inference_url and pool is not None else settings.gemini_health_check_seconds
    await asyncio.sleep(30)
    while True:
        await _one_tick(pool)
        await asyncio.sleep(interval)
