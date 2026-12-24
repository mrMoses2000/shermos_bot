"""Write down a voice message with AssemblyAI. It hears Russian and English well and does not know Kyrgyz at all.

``hear`` returns None when the words cannot be trusted; then agy has to listen (src/llm/hear.py).
"""
from __future__ import annotations

import asyncio
import json

import aiohttp

from src.config import settings
from src.utils.logger import setup_logger

logger = setup_logger(__name__)
URL = "https://api.assemblyai.com"
PAUSE_SECONDS = 1.0
SURE = 0.8  # Of the language. Kyrgyz speech comes back as English with 0.02 or as Kazakh with 0.7.
_TRUSTED = {"ru", "en"}
_WORDS = ["перегородка", "раздвижная", "распашная дверь", "рифлёное стекло", "матировка", "тонированное стекло", "лофт", "фрамуга",
          "створка", "глухая створка", "поддон", "перемычки", "душевая", "замер", "Мир Стекла", "Бишкек"]
_ASK = {
    # The first one is for Russian and English. The second one is there because the first does not know Kazakh.
    "speech_models": ["assemblyai-stt-3-7", "universal-2"],
    "language_detection": True,
    "language_detection_options": {"expected_languages": ["ru", "kk", "en"]},
    "punctuate": True, "format_text": True, "keyterms_prompt": _WORDS}


async def hear(audio: bytes) -> str | None:
    """The words, or None: no key, no speech, another language or no answer."""
    if not settings.assemblyai_api_key:
        return None
    try:
        async with asyncio.timeout(settings.transcription_timeout_seconds):
            result = await _transcribe(audio)
    except (aiohttp.ClientError, TimeoutError, json.JSONDecodeError, KeyError) as exc:
        logger.warning("assemblyai_failed", extra={"error_type": type(exc).__name__, "status": getattr(exc, "status", None)})
        return None
    language, sure = str(result.get("language_code") or "")[:2], float(result.get("language_confidence") or 0)
    text = str(result.get("text") or "").strip()
    trusted = result["status"] == "completed" and bool(text) and language in _TRUSTED and sure >= SURE
    logger.info("assemblyai_heard", extra={
        "status": result["status"], "language": language, "sure": round(sure, 2), "seconds": result.get("audio_duration"), "trusted": trusted})
    return text if trusted else None


async def _transcribe(audio: bytes) -> dict:
    async with aiohttp.ClientSession(URL, headers={"Authorization": settings.assemblyai_api_key}, raise_for_status=True) as session:
        async with session.post("/v2/upload", data=audio, headers={"Content-Type": "application/octet-stream"}) as response:
            url = (await response.json())["upload_url"]
        async with session.post("/v2/transcript", json={"audio_url": url, **_ASK}) as response:
            result = await response.json()
        path = f"/v2/transcript/{result['id']}"
        try:
            while result["status"] in ("queued", "processing"):
                await asyncio.sleep(PAUSE_SECONDS)
                async with session.get(path) as response:
                    result = await response.json()
        finally:
            await _forget(session, path)
        return result


async def _forget(session: aiohttp.ClientSession, path: str) -> None:
    """The words of a client do not stay at another company."""
    try:
        async with session.delete(path):
            pass
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.warning("assemblyai_not_deleted", extra={"error_type": type(exc).__name__})
