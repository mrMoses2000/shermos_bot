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
from src.llm.quota import UNKNOWN_SECONDS, OutOfQuota
from src.utils.logger import setup_logger

logger = setup_logger(__name__)
CHECK_SECONDS = 15 * 60
SPENT_PERCENT = 1  # One percent is less than one answer.
SILENT_SECONDS = 40 * 60  # Several people look at the limits, so a short break of the network is several silent looks.

_codex_answers = False
_back_at = 0.0  # When the limit of agy is due back, in seconds of the clock.
_silent_since = 0.0  # Since when Codex does not tell its limits, in seconds of the clock.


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
    """Ask the model whose turn it is, and the other one when it cannot answer.

    With a spent agy the client waits for whoever returns first. A Codex that only stumbled is asked again soon, because
    the limit of agy may last for days.
    """
    if not codex.ready():
        return await agy()
    limit = failure = None
    if not (_codex_answers and time.time() < _back_at):  # After that minute agy is asked, whatever the watcher knows.
        try:
            text = await agy()
        except OutOfQuota as exc:
            limit = exc
            switch_to_codex(exc.seconds)
        except RuntimeError as exc:
            failure = exc
            _cannot("agy", exc)
        else:
            switch_to_agy()
            return text
    for last in (False, True):
        try:
            return await other()
        except OutOfQuota as exc:
            _cannot("codex", exc)
            if failure:
                raise failure from exc
            raise OutOfQuota(min(exc.seconds, limit.seconds if limit else _back_at - time.time())) from exc
        except (RuntimeError, TimeoutError, OSError) as exc:
            _cannot("codex", exc)
            if failure:
                raise failure from exc  # The client may write again.
            if last or isinstance(exc, TimeoutError):
                raise OutOfQuota(min(UNKNOWN_SECONDS, limit.seconds if limit else _back_at - time.time())) from exc
    raise AssertionError


def _cannot(name: str, exc: Exception) -> None:
    logger.warning("model_cannot_answer", extra={"model": name, "reason": type(exc).__name__, "error": str(exc)[:200]})


async def check() -> dict:
    """Look at the limits, which is free, and let agy answer again as soon as it can."""
    global _silent_since
    from src.llm.executor import agy_limits

    async def left(ask) -> list[dict] | None:
        try:
            return await ask()
        except (OutOfQuota, RuntimeError, TimeoutError, OSError, ValueError) as exc:
            logger.warning("limits_unknown", extra={"error": f"{type(exc).__name__}: {str(exc)[:200]}"})
            return None

    async def nothing() -> list[dict]:
        return []

    ours, others = await asyncio.gather(left(agy_limits), left(codex.limits if codex.ready() else nothing))
    if spent := [row for row in ours or [] if row["left"] <= SPENT_PERCENT]:
        back = max(datetime.fromisoformat(row["resets"].replace("Z", "+00:00")) for row in spent)
        if codex.ready():
            switch_to_codex(max(60.0, (back - datetime.now(UTC)).total_seconds()))
    elif ours:
        switch_to_agy()
    _silent_since = (_silent_since or time.time()) if others is None else 0.0
    return {"engine": current(), "limits": ours or [], "codex": others or [],
            "codex_out": bool(_silent_since) and time.time() - _silent_since >= SILENT_SECONDS}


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
