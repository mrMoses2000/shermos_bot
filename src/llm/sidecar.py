"""Private inference endpoint. Only the worker shares this container network."""
import base64

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from src.llm.executor import call_llm
from src.llm.hear import hear
from src.llm.look import look

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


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


@app.post("/look")
async def look_at(body: Picture):
    try:
        return await look(base64.b64decode(body.image, validate=True))
    except (TimeoutError, RuntimeError, ValueError) as exc:
        raise HTTPException(502, "No answer") from exc
