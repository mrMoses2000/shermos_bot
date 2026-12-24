"""Questions of the worker to the container with the model."""
import asyncio
import time

import aiohttp

from src.config import settings
from src.llm.quota import OutOfQuota
from src.utils.logger import setup_logger

logger = setup_logger(__name__)
# An update replaces that container. Until it is back, wait instead of telling the client that something is broken.
AWAY_SECONDS, PAUSE_SECONDS = 60, 2


async def ask(name: str, body: dict, seconds: float, base: str = "") -> dict:
    """``name`` is infer, look, hear, usage or read. ``seconds`` is the time for one answer. ``base`` is another container."""
    url = (base or settings.inference_url).rsplit("/", 1)[0] + "/" + name
    gone = None
    while True:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=seconds)) as session:
                async with session.post(url, json=body) as response:
                    if response.status == 429:
                        limit = await response.json()
                        raise OutOfQuota(limit["seconds"], limit.get("only_voices", False))
                    response.raise_for_status()
                    return await response.json()
        except aiohttp.ClientConnectionError as exc:
            gone = gone or time.monotonic()
            if time.monotonic() - gone >= AWAY_SECONDS:
                raise
            logger.info("inference_away", extra={"question": name, "error_type": type(exc).__name__})
            await asyncio.sleep(PAUSE_SECONDS)
