"""Which model answers. agy does; while its limit is spent, Codex does.

This lives in the container that has both programs, so nobody who asks has to know. ``watch`` looks every quarter of an
hour, and at the minute when the limit is due back, whether agy can work again.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from src.llm import codex
from src.llm.quota import OutOfQuota
from src.utils.logger import setup_logger

logger = setup_logger(__name__)
CHECK_SECONDS = 15 * 60
SPENT_PERCENT = 1  # One percent is less than one answer.

_codex_answers = False
_back_at = 0.0  # When the limit of agy is due back, in seconds of the clock.


def current() -> str:
    return "codex" if _codex_answers else "agy"


def switch_to_codex(seconds: float) -> None:
    global _codex_answers, _back_at
    _back_at = time.time() + seconds
    if not _codex_answers:
        _codex_answers = True
        logger.warning("model_switched", extra={"to": "codex", "agy_back_in_seconds": round(seconds)})


def switch_to_agy() -> None:
    global _codex_answers, _back_at
    if _codex_answers:
        logger.info("model_switched", extra={"to": "agy"})
    _codex_answers, _back_at = False, 0.0


async def answer(agy: Callable[[], Awaitable[str]], other: Callable[[], Awaitable[str]]) -> str:
    """Ask the model whose turn it is, and the other one when it cannot answer. A timeout is not asked twice."""
    if not codex.ready():
        return await agy()
    outcome: dict[str, Exception] = {}
    for name in ("codex", "agy") if _codex_answers else ("agy", "codex"):
        try:
            text = await (agy if name == "agy" else other)()
        except (OutOfQuota, RuntimeError) as exc:
            outcome[name] = exc
            if name == "agy" and isinstance(exc, OutOfQuota):
                switch_to_codex(exc.seconds)
            logger.warning("model_cannot_answer", extra={"model": name, "reason": type(exc).__name__, "error": str(exc)[:200]})
        else:
            if name == "agy":
                switch_to_agy()
            return text
    # agy decides what the client hears: with a limit he waits for it, with a failure he may write again.
    if isinstance(outcome["agy"], OutOfQuota) and isinstance(outcome["codex"], OutOfQuota):
        raise min(outcome.values(), key=lambda limit: limit.seconds)
    raise outcome["agy"]


async def check() -> dict:
    """Look at the limits, which is free, and let agy answer again as soon as it can."""
    from src.llm.executor import agy_limits

    async def left(ask) -> list[dict]:
        try:
            return await ask()
        except (OutOfQuota, RuntimeError, TimeoutError, OSError, ValueError) as exc:
            logger.warning("limits_unknown", extra={"error": f"{type(exc).__name__}: {str(exc)[:200]}"})
            return []

    async def nothing() -> list[dict]:
        return []

    ours, others = await asyncio.gather(left(agy_limits), left(codex.limits if codex.ready() else nothing))
    if spent := [row for row in ours if row["left"] <= SPENT_PERCENT]:
        back = max(datetime.fromisoformat(row["resets"].replace("Z", "+00:00")) for row in spent)
        if codex.ready():
            switch_to_codex(max(60.0, (back - datetime.now(UTC)).total_seconds()))
    elif ours:
        switch_to_agy()
    return {"engine": current(), "limits": ours, "codex": others}


def pause() -> float:
    """Seconds until the next look: a quarter of an hour, or less when the limit is due back before that."""
    due = _back_at - time.time() + 30
    return min(CHECK_SECONDS, due) if _codex_answers and due > 30 else CHECK_SECONDS


async def watch() -> None:
    while True:
        try:
            state = await check()
            logger.info("models_checked", extra={
                "engine": state["engine"], **{name: {row["name"]: row["left"] for row in state[name]} for name in ("limits", "codex")}})
        except Exception as exc:
            logger.exception("models_check_failed", extra={"error": str(exc)[:200]})
        await asyncio.sleep(pause())
