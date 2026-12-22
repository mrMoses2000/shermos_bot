"""Private inference endpoint. Only the worker shares this container network."""
from fastapi import FastAPI
from pydantic import BaseModel, Field

from src.llm.executor import call_llm

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


class Inference(BaseModel):
    prompt: str = Field(min_length=1, max_length=100_000)


@app.post("/infer")
async def infer(body: Inference):
    return {"text": await call_llm(body.prompt)}
