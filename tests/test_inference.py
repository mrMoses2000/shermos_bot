import asyncio

import aiohttp
import pytest
from aiohttp import web

from src.config import settings
from src.llm import inference
from src.llm.executor import call_llm
from src.llm.hear import hear
from src.llm.look import look


async def _start(port):
    async def infer(request):
        return web.json_response({"text": "ответ на " + (await request.json())["prompt"]})

    async def seen(request):
        return web.json_response({"subject": "other"})

    async def heard(request):
        return web.json_response({"language": "ru", "text": "привет"})

    async def broken(request):
        raise web.HTTPBadGateway

    app = web.Application()
    app.add_routes([web.post("/infer", infer), web.post("/look", seen), web.post("/hear", heard), web.post("/broken", broken)])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner


async def test_questions_wait_for_the_model_during_an_update(monkeypatch, unused_tcp_port):
    """24 December: a client sent a photo in the seconds of an update and heard that it could not be read."""
    monkeypatch.setattr(settings, "inference_url", f"http://127.0.0.1:{unused_tcp_port}/infer")
    monkeypatch.setattr(inference, "PAUSE_SECONDS", 0.05)
    waiting = [asyncio.create_task(task) for task in (call_llm("вопрос"), look(b"jpg"), hear(b"ogg", "ogg"))]
    await asyncio.sleep(0.2)
    assert not any(task.done() for task in waiting)
    runner = await _start(unused_tcp_port)
    try:
        text, picture, voice = await asyncio.wait_for(asyncio.gather(*waiting), 5)
        assert text == "ответ на вопрос" and picture.subject == "other" and voice.text == "привет"
        with pytest.raises(aiohttp.ClientResponseError):  # A real refusal is not repeated
            await inference.ask("broken", {}, 5)
    finally:
        await runner.cleanup()
    monkeypatch.setattr(inference, "AWAY_SECONDS", 0.1)
    with pytest.raises(aiohttp.ClientConnectionError):
        await asyncio.wait_for(call_llm("вопрос"), 5)
