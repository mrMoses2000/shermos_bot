"""Private inference endpoint. Only the worker shares this container network."""
import asyncio
import base64
import os
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from src.config import settings
from src.llm import codex, engine
from src.llm.executor import call_llm, look_at_files, usage
from src.llm.hear import hear
from src.llm.look import look
from src.llm.quota import OutOfQuota


@asynccontextmanager
async def _watching(_app):
    task = asyncio.create_task(engine.watch())
    yield
    task.cancel()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=_watching)


@app.exception_handler(OutOfQuota)
async def _out_of_quota(_request, exc: OutOfQuota):
    return JSONResponse({"seconds": exc.seconds, "only_voices": exc.only_voices}, 429)


@app.post("/usage")
async def left():
    return await usage()


class Inference(BaseModel):
    prompt: str = Field(min_length=1, max_length=100_000)


@app.post("/infer")
async def infer(body: Inference):
    return {"text": await call_llm(body.prompt)}


class Picture(BaseModel):
    image: str = Field(min_length=100, max_length=6_000_000)


class Voice(BaseModel):
    audio: str = Field(min_length=100, max_length=14_000_000)
    kind: str = Field(pattern=r"^(ogg|mp3|m4a|aac|wav)$")


@app.post("/hear")
async def hear_to(body: Voice):
    try:
        return await hear(base64.b64decode(body.audio, validate=True), body.kind)
    except (TimeoutError, RuntimeError, ValueError) as exc:
        raise HTTPException(502, "No answer") from exc


class Sheets(BaseModel):
    """Work on a design project. It takes minutes, so it has a container of its own and never a client's turn."""
    prompt: str = Field(min_length=1, max_length=60_000)
    files: dict[str, str] = Field(max_length=60)
    level: str = Field(pattern=r"^(medium|high|xhigh)$")
    seconds: int = Field(ge=30, le=900)
    engine: str = Field(default="agy", pattern=r"^(agy|codex)$")

    @field_validator("files")
    @classmethod
    def _names(cls, value):
        if any(not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}\.(jpg|txt|json)", name) for name in value):
            raise ValueError("file name")
        return value


@app.post("/read")
async def read(body: Sheets):
    if os.environ.get("PROJECT_WORK") != "1":
        raise HTTPException(404)
    try:
        files = {name: base64.b64decode(data, validate=True) for name, data in body.files.items()}
        if body.engine == "codex":
            return {"text": await codex.ask(body.prompt, files, body.level, body.seconds, settings.codex_project_model)}
        return {"text": await look_at_files(body.prompt, files, body.seconds, f"gemini-helium-{body.level}")}
    except (TimeoutError, RuntimeError, ValueError) as exc:
        # The words of the program show a spent quota. They hold nothing of the project.
        raise HTTPException(504 if isinstance(exc, TimeoutError) else 502, str(exc)[-300:]) from exc


@app.post("/look")
async def look_at(body: Picture):
    try:
        return await look(base64.b64decode(body.image, validate=True))
    except (TimeoutError, RuntimeError, ValueError) as exc:
        raise HTTPException(502, "No answer") from exc
