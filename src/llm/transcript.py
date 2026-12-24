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
FORGET_SECONDS, FORGET_PAUSES = 10, (0, 5, 30)
# Measured with voices of clients and with mixed ones. Kyrgyz comes back as English with 0.02 or as Kazakh with 0.7. A few
# Kyrgyz words in Russian speech are written as Russian nonsense: the language is still 0.89, the words fall below 0.92.
SURE_LANGUAGE, SURE_WORDS = 0.85, 0.93
_TRUSTED = {"ru", "en"}
_forgetting: set[asyncio.Task] = set()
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
    words = float(result.get("confidence") or 0)
    trusted = result["status"] == "completed" and bool(text) and language in _TRUSTED and sure >= SURE_LANGUAGE and words >= SURE_WORDS
    logger.info("assemblyai_heard", extra={
        "status": result["status"], "language": language, "sure": round(sure, 2), "words": round(words, 2),
        "seconds": result.get("audio_duration"), "trusted": trusted})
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
            task = asyncio.create_task(_forget(path))
            _forgetting.add(task)
            task.add_done_callback(_forgetting.discard)
        return result


async def _forget(path: str) -> None:
    """The words of a client do not stay at another company. He does not wait for that."""
    for pause in FORGET_PAUSES:
        await asyncio.sleep(pause)
        try:
            async with aiohttp.ClientSession(URL, headers={"Authorization": settings.assemblyai_api_key}, raise_for_status=True,
                                             timeout=aiohttp.ClientTimeout(total=FORGET_SECONDS)) as session:
                async with session.delete(path):
                    return
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.warning("assemblyai_not_deleted", extra={"path": path, "error_type": type(exc).__name__})
