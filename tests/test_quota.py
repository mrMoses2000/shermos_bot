"""The limit of the model is spent: nobody is forgotten, nobody hears that something is broken."""
import time
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

import src.llm.executor as executor
import src.llm.sidecar as sidecar
import src.queue.worker as worker
from src.config import settings
from src.llm import health_check, inference, look, quota
from src.llm.quota import OutOfQuota
from src.models import Job

WORDS = ("error: Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 1h19m59s.\n"
         'AGY_ERROR: {"status":"RESOURCE_EXHAUSTED","error_code":429}')
TABLE = "Gemini Models\tWeekly Limit Remaining\t32%\t2026-12-27T12:53:40Z\nGemini Models\tFive Hour Limit Remaining\t0%\t2026-12-24T14:49:10Z\n"


def test_words_of_the_program_become_seconds():
    assert quota.spent(WORDS).seconds == 4799
    assert quota.spent("RESOURCE_EXHAUSTED").seconds == quota.UNKNOWN_SECONDS
    assert quota.spent("quota reached. Resets in 2d3h.").seconds == 2 * 86400 + 3 * 3600
    assert quota.spent("model not found") is None


def test_table_of_limits():
    assert [(row["name"], row["left"]) for row in quota.limits(TABLE)] == [("Weekly", 32), ("Five Hour", 0)]


def test_promised_time_is_later_than_the_limit_and_round():
    now = datetime.now().astimezone()
    at = quota.until(600)
    assert at - now >= timedelta(minutes=12) and at.minute % 5 == 0 and at - now < timedelta(minutes=18)


@pytest.mark.parametrize("language, word", [("ru", "отвечу"), ("ky", "жооп берем"), ("kk", "жауап беремін"), ("en", "will answer"), ("tg", "отвечу")])
def test_client_hears_it_in_his_language(monkeypatch, language, word):
    monkeypatch.setattr(settings, "manager_whatsapp_numbers", "996700000004")
    text = quota.later(quota.until(600), language)
    assert word in text and "+996 700 000 004" in text and quota.clock(quota.until(600)) in text


async def test_program_that_stops_with_the_limit_raises_it(monkeypatch, tmp_path):
    program = tmp_path / "agy"
    program.write_text(f"#!/bin/sh\ncat >&2 <<'END'\n{WORDS}\nEND\nexit 3\n")
    program.chmod(0o755)
    monkeypatch.setattr(settings, "llm_cli_command", str(program))
    monkeypatch.setattr(settings, "inference_url", "")
    with pytest.raises(OutOfQuota):
        await executor.call_llm("Привет")


async def test_a_picture_is_not_tried_twice(monkeypatch):
    calls = AsyncMock(side_effect=OutOfQuota(600))
    monkeypatch.setattr(look, "look_at_file", calls)
    monkeypatch.setattr(settings, "inference_url", "")
    with pytest.raises(OutOfQuota):
        await look.look(b"jpg")
    assert calls.await_count == 1


def test_container_of_the_model_passes_the_seconds(monkeypatch):
    monkeypatch.setattr(sidecar, "call_llm", AsyncMock(side_effect=OutOfQuota(600)))
    answer = TestClient(sidecar.app).post("/infer", json={"prompt": "x"})
    assert (answer.status_code, answer.json()) == (429, {"seconds": 600, "only_voices": False})


async def test_bot_understands_the_container(monkeypatch):
    class Response:
        status = 429

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def json(self):
            return {"seconds": 900}

    monkeypatch.setattr(inference.aiohttp.ClientSession, "post", lambda *_a, **_k: Response())
    monkeypatch.setattr(settings, "inference_url", "http://agy:8001/infer")
    with pytest.raises(OutOfQuota) as caught:
        await inference.ask("infer", {}, 5)
    assert caught.value.seconds == 900


class Redis:
    def __init__(self):
        self.kept, self.values = [], {}
        self.acquire_user_lock = AsyncMock(return_value=True)
        self.release_user_lock = AsyncMock()

    async def schedule_job(self, _name, job, delay):
        self.kept.append((job, delay))

    async def get_cached(self, key):
        return self.values.get(key)

    async def set_cached(self, key, value, ttl):
        self.values[key] = value


async def test_message_is_kept_and_the_client_is_told_once(monkeypatch):
    sent, status, owners = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(worker, "send_and_record", sent)
    monkeypatch.setattr(worker, "_think", AsyncMock(side_effect=OutOfQuota(1200)))
    monkeypatch.setattr(worker, "tell_owners_of_client", owners)
    monkeypatch.setattr(settings, "waha_url", "")
    monkeypatch.setattr(settings, "send_typing_indicator", False)
    for name, value in {"get_update_status": None, "get_client_by_chat_id": {"chat_id": 5, "language": "ru"}, "insert_chat_message": None}.items():
        monkeypatch.setattr(worker.postgres, name, AsyncMock(return_value=value))
    monkeypatch.setattr(worker.postgres, "mark_update_status", status)
    redis, job = Redis(), Job(update_id=1, chat_id=5, user_id=5, text="Сколько стоит душевая?", channel="whatsapp")
    await worker.process_client_job(job, object(), redis)
    await worker.process_client_job(job.model_copy(update={"update_id": 2}), object(), redis)
    assert [(kept.text, kept.held, delay) for kept, delay in redis.kept] == [("Сколько стоит душевая?", True, 1260)] * 2
    assert sent.await_count == 1 and "отвечу около" in sent.await_args.args[4] and owners.await_count == 1
    # Neither done nor failed: the kept message is answered when it comes back.
    assert {call.args[2] for call in status.await_args_list} == {"processing"}
    assert redis.release_user_lock.await_count == 2
    # The spare model stumbles again and again: he does not hear the same words every quarter of an hour.
    for hours, expected in ((1, 1), (2, 1), (4, 2)):
        monkeypatch.setattr(worker.time, "time", lambda now=time.time() + hours * 3600: now)
        await worker.process_client_job(job.model_copy(update={"update_id": 2 + hours}), object(), redis)
        assert sent.await_count == owners.await_count == expected


async def test_owners_are_warned_before_the_end(monkeypatch):
    told = AsyncMock()
    monkeypatch.setattr(quota.postgres, "insert_outbound_event", told)
    monkeypatch.setattr(settings, "manager_whatsapp_numbers", "996700000004")
    week = {"name": "Weekly", "left": 60, "resets": "2026-12-27T12:53:40Z"}
    await quota.warn_owners(object(), {"engine": "agy", "limits": [week], "codex": []})
    assert told.await_count == 0
    hours = {"name": "Five Hour", "left": 12, "resets": "2026-12-24T14:49:10Z"}
    await quota.warn_owners(object(), {"engine": "agy", "limits": [hours, week], "codex": []})
    await quota.warn_owners(object(), {"engine": "agy", "limits": [hours, {**week, "left": 0}], "codex": []})
    first, second = (call.args[2] for call in told.await_args_list)
    assert first.startswith("Осталось 12 % пятичасового лимита") and second.startswith("Недельный лимит помощника закончился")


async def test_health_is_read_from_the_limits(monkeypatch):
    monkeypatch.setattr(settings, "inference_url", "http://agy:8001/infer")
    monkeypatch.setattr(health_check, "usage", AsyncMock(return_value={"engine": "agy", "limits": quota.limits(TABLE), "codex": []}))
    monkeypatch.setattr(health_check, "warn_owners", AsyncMock())
    monkeypatch.setattr(health_check, "call_llm", AsyncMock(side_effect=AssertionError("must not spend the limit")))
    await health_check._one_tick(object())
    assert not health_check.is_gemini_healthy()
    monkeypatch.setattr(health_check, "_gemini_healthy", True)
