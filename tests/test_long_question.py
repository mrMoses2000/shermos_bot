"""29 December: the owner added kinds to the price list, the question to the model outgrew 128 KiB, and the client with the
longest dialogue heard «something broke» to every message."""
import sys

import pytest

from src.config import settings
from src.llm import codex, executor
from src.llm.quota import OutOfQuota

LONG = "Перегородка из стекла. " * 6000  # About 250 KB, twice as much as Linux takes as one argument.

# Stands for agy: says how the question has come and how long it is.
PROGRAM = """
import json, sys
if "-p" in sys.argv:
    print("argument", len(sys.argv[-1]))
else:
    text = json.loads(sys.stdin.readline())["message"]["content"]
    print(json.dumps({"event": "init"}))
    print(json.dumps({"event": "result", "result": %s}))
"""


@pytest.fixture
def agy(monkeypatch, tmp_path):
    monkeypatch.setattr(codex, "ready", lambda: False)
    monkeypatch.setattr(settings, "inference_url", "")

    def program(result):
        path = tmp_path / "agy.py"
        path.write_text(PROGRAM % result)
        monkeypatch.setattr(settings, "llm_cli_command", sys.executable)
        monkeypatch.setattr(settings, "llm_cli_flags", f"{path} -p")
    return program


async def test_a_long_question_reaches_the_model(agy):
    agy('{"status": "SUCCESS", "response": "stream " + str(len(text))}')
    assert await executor.call_llm("Привет") == "argument 6"
    assert await executor.call_llm(LONG) == f"stream {len(LONG)}"


async def test_a_failed_long_question_is_a_failure(agy):
    agy('{"status": "ERROR", "response": "", "error": "quota reached, resets in 2h"}')
    with pytest.raises(OutOfQuota):
        await executor.call_llm(LONG)
    agy('{"status": "ERROR", "response": "", "error": "no connection"}')
    with pytest.raises(RuntimeError, match="no connection"):
        await executor.call_llm(LONG)


def test_the_service_takes_a_long_question():
    from src.llm.sidecar import Inference
    assert Inference(prompt=LONG).prompt == LONG
