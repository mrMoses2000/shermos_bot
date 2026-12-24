"""Codex answers while the limit of agy is spent, and agy answers again as soon as it can."""
import asyncio
import base64
import importlib.machinery
import importlib.util
import json
import stat
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from fastapi.testclient import TestClient

from src.config import settings
from src.engine import voice
from src.llm import codex, engine, executor, hear, quota, sidecar, transcript
from src.llm.quota import OutOfQuota
from src.models import Job
from src.projects import ask
from src.queue import worker

FREE = [{"name": "Weekly", "left": 60, "resets": "2027-01-03T12:00:00Z"}, {"name": "Five Hour", "left": 90, "resets": "2026-12-30T12:00:00Z"}]


def rows(five_hour, weekly=60, hours=2.0):
    back = (datetime.now(UTC) + timedelta(hours=hours)).isoformat()
    return [{"name": "Weekly", "left": weekly, "resets": "2027-01-03T12:00:00Z"}, {"name": "Five Hour", "left": five_hour, "resets": back}]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    engine.switch_to_agy()
    monkeypatch.setattr(engine, "_silent_since", 0.0)
    monkeypatch.setattr(ask, "_codex_rests_until", 0.0)
    monkeypatch.setattr(settings, "inference_url", "")
    yield
    engine.switch_to_agy()


# A program that behaves like Codex. It writes down how it was called.
CODEX = '''#!{python}
import json, os, sys
from pathlib import Path
seen = Path({seen!r})
if "app-server" in sys.argv:
    for line in sys.stdin:
        message = json.loads(line)
        if message.get("id") == 1:
            print(json.dumps({{"method": "remoteControl/status/changed"}}), flush=True)
            print(json.dumps({{"id": 1, "result": {{}}}}), flush=True)
        if 2 <= message.get("id", 0) < 2 + {breaks}:
            print(json.dumps({{"id": message["id"], "error": {{"message": "error sending request"}}}}), flush=True)
        elif message.get("id", 0) >= 2:
            print(json.dumps({{"id": message["id"], "result": {{"rateLimits": {{
                "primary": {{"usedPercent": {used}, "windowDurationMins": 300, "resetsAt": {back}}},
                "secondary": {{"usedPercent": 31, "windowDurationMins": 10080, "resetsAt": {back} + 9999}}}}}}}}), flush=True)
else:
    home = Path(os.environ["CODEX_HOME"])
    seen.write_text(json.dumps({{"args": sys.argv[1:], "stdin": sys.stdin.read(), "home": str(home), "cwd": sorted(os.listdir(".")),
                                "sign_in": (home / "auth.json").read_text()}}))
    if {spent}:
        print(json.dumps({{"type": "error", "message": "Reconnecting... 1/5"}}))
        print(json.dumps({{"type": "turn.failed", "error": {{"message": "You've hit your usage limit. Upgrade to Pro or try again at 5:03 PM."}}}}))
        sys.exit(1)
    if {broken}:
        print(json.dumps({{"type": "turn.failed", "error": {{"message": "plan type is required"}}}}))
        sys.exit(1)
    print(json.dumps({{"type": "item.completed", "item": {{"type": "error", "message": "Code Mode is unavailable"}}}}))
    Path(sys.argv[sys.argv.index("--output-last-message") + 1]).write_text("  ответ Codex\\n")
'''


@pytest.fixture
def program(monkeypatch, tmp_path):
    import sys

    def make(spent=False, broken=False, used=20, back=None, breaks=0):
        path, seen = tmp_path / "codex", tmp_path / "seen.json"
        path.write_text(CODEX.format(python=sys.executable, seen=str(seen), spent=spent, broken=broken, used=used, breaks=breaks,
                                     back=back or int(time.time()) + 3600))
        path.chmod(0o755)
        (tmp_path / "auth.json").write_text('{"tokens": {}}')
        monkeypatch.setattr(settings, "codex_command", str(path))
        monkeypatch.setattr(settings, "codex_sign_in", str(tmp_path / "auth.json"))
        return seen
    return make


async def test_codex_gets_the_question_and_nothing_to_act_with(program):
    seen = program()
    answer = await codex.ask("Открой файл example.jpg и опиши", {"example.jpg": b"JPG", "words.txt": "ширина 3000".encode()}, "low", 30)
    assert answer == "ответ Codex"
    call = json.loads(seen.read_text())
    args = call["args"]
    assert args[0] == "exec" and args[-1] == "-" and args[args.index("--sandbox") + 1] == "read-only"
    assert {"--ephemeral", "--ignore-user-config", "--ignore-rules"} <= set(args)
    for feature in ("shell_tool", "unified_exec", "view_image", "apps", "plugins", "computer_use", "code_mode_host", "multi_agent"):
        assert f"features.{feature}=false" in args
    assert "web_search=disabled" in args and "agents.enabled=false" in args and "model_reasoning_effort=low" in args
    assert not any("dangerously" in one or "danger-full-access" in one for one in args)
    assert args[args.index("--image") + 1].endswith("/work/example.jpg") and call["cwd"] == ["example.jpg"]
    assert "1) example.jpg" in call["stdin"] and "=== words.txt ===\nширина 3000" in call["stdin"]
    assert not Path(call["home"]).exists(), "nothing of the client stays"


async def test_spent_codex_says_when_it_returns(program):
    program(spent=True, used=100)
    with pytest.raises(OutOfQuota) as limit:
        await codex.ask("?", {}, "low", 30)
    assert 3500 < limit.value.seconds <= 3600
    program(broken=True)
    with pytest.raises(RuntimeError, match="plan type is required"):
        await codex.ask("?", {}, "low", 30)


async def test_codex_tells_its_limits(program):
    program(used=20)
    left = await codex.limits()
    assert [(row["name"], row["left"]) for row in left] == [("Five Hour", 80), ("Weekly", 69)]
    assert datetime.fromisoformat(left[0]["resets"]) > datetime.now(UTC)


async def test_a_broken_connection_is_not_a_signed_out_codex(program, monkeypatch):
    waits = AsyncMock()
    monkeypatch.setattr(codex.asyncio, "sleep", waits)
    program(breaks=3)
    assert len(await codex.limits()) == 2 and waits.await_count == 3
    program(breaks=99)
    with pytest.raises(RuntimeError, match="error sending request"):
        await codex.limits()


def models(agy, other):
    """Both models as mocks. An exception or a text is what they answer."""
    def one(what):
        return AsyncMock(side_effect=what) if isinstance(what, Exception | list) else AsyncMock(return_value=what)
    return one(agy), one(other)


@pytest.fixture
def two(monkeypatch):
    monkeypatch.setattr(codex, "ready", lambda: True)


async def test_the_client_notices_nothing_when_the_limit_ends(two):
    agy, other = models(OutOfQuota(4000), "ответ")
    assert await engine.answer(agy, other) == "ответ" and engine.current() == "codex"
    assert await engine.answer(agy, other) == "ответ"
    assert (agy.await_count, other.await_count) == (1, 2), "agy is not asked again while it cannot answer"


async def test_both_spent_means_the_sooner_of_both(two):
    agy, other = models(OutOfQuota(4000), OutOfQuota(900))
    for _ in range(2):
        with pytest.raises(OutOfQuota) as limit:
            await engine.answer(agy, other)
        assert 899 <= limit.value.seconds <= 900
    assert (agy.await_count, other.await_count) == (1, 2)


@pytest.mark.parametrize("known", [False, True])
@pytest.mark.parametrize("stumble, asked", [(RuntimeError("429 Too Many Requests"), 2), (TimeoutError(), 1)])
async def test_a_stumble_of_codex_does_not_cost_the_client_days(two, known, stumble, asked):
    if known:
        engine.switch_to_codex(432_000)
    agy, other = models(OutOfQuota(432_000), stumble)
    with pytest.raises(OutOfQuota) as limit:
        await engine.answer(agy, other)
    assert limit.value.seconds == 900 and other.await_count == asked and agy.await_count == (0 if known else 1)


async def test_second_try_of_codex_helps(two):
    agy, other = models(OutOfQuota(432_000), [RuntimeError("stream closed"), "ответ"])
    assert await engine.answer(agy, other) == "ответ"


@pytest.mark.parametrize("other_says", [OutOfQuota(9000), RuntimeError("signed out"), TimeoutError()])
async def test_a_failure_of_agy_makes_nobody_wait_for_hours(two, other_says):
    with pytest.raises(RuntimeError, match="broken"):
        await engine.answer(*models(RuntimeError("broken"), other_says))


async def test_one_failure_of_agy_is_no_switch(two):
    agy, other = models(RuntimeError("broken"), "ответ")
    assert await engine.answer(agy, other) == "ответ" and engine.current() == "agy"


async def test_after_the_minute_of_return_agy_is_asked_although_nobody_looked(two):
    engine.switch_to_codex(-1)
    agy, other = models("снова тут", "ответ")
    assert await engine.answer(agy, other) == "снова тут" and engine.current() == "agy" and other.await_count == 0


async def test_without_codex_everything_is_as_before(monkeypatch):
    monkeypatch.setattr(settings, "codex_command", "")
    agy, other = models(OutOfQuota(600), "ответ")
    with pytest.raises(OutOfQuota):
        await engine.answer(agy, other)
    assert other.await_count == 0 and engine.current() == "agy"
    monkeypatch.setattr(executor, "agy_limits", AsyncMock(return_value=rows(0)))
    state = await engine.check()
    assert (state["engine"], state["codex"], state["codex_out"]) == ("agy", [], False)


async def test_check_switches_there_and_back(two, monkeypatch):
    left = AsyncMock(return_value=rows(0, hours=2))
    monkeypatch.setattr(executor, "agy_limits", left)
    monkeypatch.setattr(codex, "limits", AsyncMock(return_value=FREE))
    assert (await engine.check())["engine"] == "codex", "before a client has to find out"
    assert engine.pause() == engine.CHECK_SECONDS == 900
    left.side_effect = RuntimeError("no answer")
    assert (await engine.check())["engine"] == "codex", "unknown is not free"
    left.side_effect = None
    left.return_value = rows(0, hours=0.05)
    await engine.check()
    assert 60 < engine.pause() < 215, "look at the minute when the limit is due back"
    left.return_value = rows(100)
    assert (await engine.check()) == {"engine": "agy", "limits": left.return_value, "codex": FREE, "codex_out": False}
    assert engine.pause() == 900


async def test_spent_week_keeps_codex_although_five_hours_are_free(two, monkeypatch):
    monkeypatch.setattr(executor, "agy_limits", AsyncMock(return_value=rows(100, weekly=0)))
    monkeypatch.setattr(codex, "limits", AsyncMock(return_value=FREE))
    assert (await engine.check())["engine"] == "codex"


async def test_owners_learn_that_codex_is_signed_out(two, monkeypatch):
    told = AsyncMock()
    monkeypatch.setattr(quota.postgres, "insert_outbound_event", told)
    monkeypatch.setattr(settings, "manager_whatsapp_numbers", "996700000004")
    monkeypatch.setattr(executor, "agy_limits", AsyncMock(return_value=rows(90)))
    silent = AsyncMock(side_effect=RuntimeError("signed out"))
    monkeypatch.setattr(codex, "limits", silent)
    for _ in range(5):  # Many looks within a minute may be one break of the network.
        await quota.warn_owners(object(), await engine.check())
    told.assert_not_awaited()
    engine._silent_since -= engine.SILENT_SECONDS
    await quota.warn_owners(object(), await engine.check())
    told.assert_awaited_once()
    assert "codex login" in told.await_args.args[2]
    silent.side_effect, silent.return_value = None, []  # It answers, but tells of windows that we do not know.
    for _ in range(4):
        assert not (await engine.check())["codex_out"]


async def test_watch_survives_a_failure_and_goes_on(two, monkeypatch):
    checks = AsyncMock(side_effect=[ValueError("odd"), {"engine": "agy", "limits": [], "codex": []}])

    async def sleep(seconds):
        assert seconds == 900
        if checks.await_count == 2:
            raise StopAsyncIteration
    monkeypatch.setattr(engine, "check", checks)
    monkeypatch.setattr(engine.asyncio, "sleep", sleep)
    with pytest.raises((StopAsyncIteration, RuntimeError)):
        await engine.watch()
    assert checks.await_count == 2


async def test_words_and_pictures_go_to_codex_and_voices_do_not(two, monkeypatch):
    monkeypatch.setattr(executor, "_run_cli", AsyncMock(side_effect=OutOfQuota(600)))
    monkeypatch.setattr(settings, "llm_cli_flags", "--no-server -p")
    asked = AsyncMock(return_value='{"subject": "other"}')
    monkeypatch.setattr(codex, "ask", asked)
    assert await executor.call_llm("Привет") == '{"subject": "other"}'
    assert await executor.look_at_file("Опиши", "example.jpg", b"JPG", 45)
    assert [call.args[:2] for call in asked.await_args_list] == [("Привет", {}), ("Опиши", {"example.jpg": b"JPG"})]
    assert 44 < asked.await_args.args[3] <= 45
    engine.switch_to_agy()
    with pytest.raises(OutOfQuota) as limit:
        await hear.hear(b"OggS", "ogg")
    assert asked.await_count == 2 and limit.value.only_voices and engine.current() == "codex"


async def test_both_models_share_the_time_of_one(two, monkeypatch):
    clock, given = [1000.0], []
    monkeypatch.setattr(executor.time, "monotonic", lambda: clock[0])

    async def run(command, stdin, cwd, seconds):
        given.append(seconds)
        clock[0] += 170
        raise OutOfQuota(600)

    async def asked(prompt, files, level, seconds, model=""):
        given.append(seconds)
        return "ответ"
    monkeypatch.setattr(executor, "_run_cli", run)
    monkeypatch.setattr(codex, "ask", asked)
    assert await executor.call_llm("?") == "ответ"
    assert given == [settings.llm_timeout_seconds, 20.0]


def test_container_reads_sheets_with_the_model_that_was_chosen(monkeypatch):
    monkeypatch.setenv("PROJECT_WORK", "1")
    monkeypatch.setattr(codex, "ask", AsyncMock(return_value="{}"))
    monkeypatch.setattr(sidecar, "look_at_files", AsyncMock(return_value="[]"))
    client, body = TestClient(sidecar.app), {"prompt": "?", "files": {"a001.jpg": base64.b64encode(b"JPG").decode()}, "level": "high", "seconds": 60}
    assert client.post("/read", json=body).json() == {"text": "[]"}
    assert client.post("/read", json={**body, "engine": "codex"}).json() == {"text": "{}"}
    assert codex.ask.await_args.args == ("?", {"a001.jpg": b"JPG"}, "high", 60, settings.codex_project_model)
    assert client.post("/read", json={**body, "engine": "other"}).status_code == 422


def test_container_says_that_only_voices_have_to_wait(monkeypatch):
    monkeypatch.setattr(sidecar, "hear", AsyncMock(side_effect=OutOfQuota(600, only_voices=True)))
    answer = TestClient(sidecar.app).post("/hear", json={"audio": "QUJD" * 40, "kind": "ogg"})
    assert answer.status_code == 429 and answer.json() == {"seconds": 600.0, "only_voices": True}


@pytest.mark.parametrize("ours, others, anyway, engine_name", [
    (rows(90), FREE, False, "agy"), (rows(30), FREE, False, "codex"), (rows(90, weekly=12), FREE, False, "codex"),
    (rows(30), rows(35), True, "agy"), (rows(0), rows(20), True, "codex"), (rows(30), [], True, "agy"), ([], FREE, False, "codex"),
    (rows(30), FREE, True, "codex")])  # The permission does not matter while somebody has enough.
async def test_project_takes_the_model_that_has_enough_for_the_clients(monkeypatch, ours, others, anyway, engine_name):
    monkeypatch.setattr(ask.inference, "ask", AsyncMock(return_value={"engine": "agy", "limits": ours, "codex": others}))
    assert await ask.allowance(anyway) == engine_name


async def test_a_correction_of_the_master_does_not_wait_for_hours(monkeypatch):
    usage = AsyncMock(return_value={"engine": "agy", "limits": rows(20, weekly=8), "codex": rows(10)})
    monkeypatch.setattr(ask.inference, "ask", usage)
    assert await ask.allowance(talking=True) == "agy"
    with pytest.raises(ask.Reserved):
        await ask.allowance()
    usage.return_value = {"engine": "agy", "limits": rows(15), "codex": rows(14)}
    with pytest.raises(ask.Reserved) as kept:
        await ask.allowance(talking=True)
    assert kept.value.anyway and await ask.allowance(True, True) == "agy"


async def test_project_waits_for_the_model_that_returns_first(monkeypatch):
    state = {"engine": "agy", "limits": rows(10, weekly=5, hours=1), "codex": rows(20, hours=3)}
    monkeypatch.setattr(ask.inference, "ask", AsyncMock(return_value=state))
    with pytest.raises(ask.Reserved) as kept:
        await ask.allowance()
    assert (kept.value.name, kept.value.left) == ("Five Hour", 20) and 10_000 < kept.value.seconds <= 10_800, "the week of agy ends later"
    monkeypatch.setattr(ask.inference, "ask", AsyncMock(return_value={"engine": "agy", "limits": [], "codex": []}))
    with pytest.raises(ask.Unreachable):
        await ask.allowance()


@pytest.mark.parametrize("ours, others, offered", [(rows(30), rows(3), True), (rows(5), rows(3), False), (rows(5), [], False)])
async def test_going_on_is_offered_only_when_it_helps(monkeypatch, ours, others, offered):
    monkeypatch.setattr(ask.inference, "ask", AsyncMock(return_value={"engine": "agy", "limits": ours, "codex": others}))
    with pytest.raises(ask.Reserved) as kept:
        await ask.allowance()
    assert kept.value.anyway is offered


@pytest.mark.parametrize("ours, after", [(rows(20), ask.Reserved), (rows(90), aiohttp.ClientResponseError)])
async def test_failing_codex_leaves_the_project_to_agy(monkeypatch, ours, after):
    state = {"engine": "agy", "limits": rows(20), "codex": FREE}
    asked = []

    async def model(name, body, seconds, base=""):
        if name == "usage":
            return state
        asked.append(body["engine"])
        state["limits"] = ours
        raise aiohttp.ClientResponseError(None, (), status=504)
    monkeypatch.setattr(ask.inference, "ask", model)
    monkeypatch.setattr(ask, "_codex_rests_until", 0.0)
    with pytest.raises(after):
        await ask.ask("?", {}, "xhigh")
    with pytest.raises((ask.Reserved, aiohttp.ClientResponseError)):
        await ask.ask("?", {}, "xhigh")
    assert asked[0] == "codex" and "codex" not in asked[1:]


async def test_lost_container_is_no_failure_of_the_project(monkeypatch):
    monkeypatch.setattr(ask.inference, "ask", AsyncMock(side_effect=aiohttp.ClientConnectionError))
    with pytest.raises(ask.Unreachable):
        await ask.ask("?", {})


@pytest.mark.parametrize("state, words", [
    ({"engine": "agy", "limits": rows(5), "codex": FREE}, None),
    ({"engine": "codex", "limits": rows(0), "codex": FREE}, "Пока отвечает запасная, Codex: у неё осталось 60 % недельного и 90 % пятичасового лимита"),
    ({"engine": "codex", "limits": rows(0), "codex": rows(3)}, "У запасной модели, Codex, тоже мало"),
    ({"engine": "codex", "limits": rows(0), "codex": []}, None),  # It answers and did not say how long.
    ({"engine": "agy", "limits": rows(12), "codex": []}, "Осталось 12 % пятичасового лимита помощника")])
async def test_owners_hear_what_matters(monkeypatch, state, words):
    told = AsyncMock()
    monkeypatch.setattr(quota.postgres, "insert_outbound_event", told)
    monkeypatch.setattr(settings, "manager_whatsapp_numbers", "996700000004")
    await quota.warn_owners(object(), state)
    assert told.await_count == (1 if words else 0) and (not words or words in told.await_args.args[2])


# ---- Voices


@pytest.fixture
async def assembly(monkeypatch):
    """A server that answers like AssemblyAI."""
    state = {"result": {"status": "completed", "language_code": "ru", "language_confidence": 0.91, "confidence": 0.94, "text": " Нужна душевая "}, "calls": []}

    async def answer(request):
        state["calls"].append((request.method, request.path))
        if request.method == "DELETE" and state.get("stuck"):
            state["stuck"] -= 1
            await asyncio.sleep(0.5)
        assert request.headers["Authorization"] == "key"
        if state.get("broken"):
            return web.json_response({"error": "no"}, status=state["broken"])
        if request.path == "/v2/upload":
            assert await request.read() == b"OggS"
            return web.json_response({"upload_url": "https://x/1"})
        if request.method == "POST":
            state["asked"] = await request.json()
            return web.json_response({"id": "7", "status": "queued"})
        looks = sum(call == ("GET", "/v2/transcript/7") for call in state["calls"])
        return web.json_response({"id": "7", "status": "processing"} if looks < 2 else {"id": "7", **state["result"]})

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", answer)
    async with TestServer(app) as server:
        monkeypatch.setattr(transcript, "URL", str(server.make_url("")).rstrip("/"))
        monkeypatch.setattr(transcript, "PAUSE_SECONDS", 0.01)
        monkeypatch.setattr(transcript, "FORGET_SECONDS", 0.1)
        monkeypatch.setattr(transcript, "FORGET_PAUSES", (0, 0, 0))
        monkeypatch.setattr(settings, "assemblyai_api_key", "key")
        yield state


async def _forgotten():
    while transcript._forgetting:
        await asyncio.sleep(0.01)


async def test_russian_voice_is_written_down_and_removed_there(assembly):
    assert await transcript.hear(b"OggS") == "Нужна душевая"
    await _forgotten()
    assert assembly["asked"]["speech_models"][0] == "assemblyai-stt-3-7" and assembly["calls"][-1] == ("DELETE", "/v2/transcript/7")


async def test_slow_removal_costs_the_client_nothing(assembly):
    assembly["stuck"] = 2
    started = time.monotonic()
    assert await transcript.hear(b"OggS") == "Нужна душевая" and time.monotonic() - started < 0.4
    await _forgotten()
    assert [call[0] for call in assembly["calls"]].count("DELETE") == 3


@pytest.mark.parametrize("result", [
    {"status": "completed", "language_code": "kk", "language_confidence": 0.73, "text": "салам"},
    {"status": "completed", "language_code": "en", "language_confidence": 0.02, "text": "Salam"},
    {"status": "completed", "language_code": "ru", "language_confidence": 0.96, "confidence": 0.99, "text": ""},
    {"status": "completed", "language_code": "ru", "language_confidence": 0.89, "confidence": 0.9, "text": "Ханша трада, нужна душевая"},
    {"status": "error", "error": "no spoken audio"}])
async def test_words_that_cannot_be_trusted_are_left_to_agy(assembly, monkeypatch, tmp_path, result):
    assembly["result"] = result
    monkeypatch.setattr(settings, "renders_dir", str(tmp_path))
    listened = AsyncMock(return_value=hear.Heard(language="ky", text=" Саламатсызбы "))
    monkeypatch.setattr(hear, "hear", listened)
    assert await voice.words(await voice.store(b"OggS", "ogg")) == "Саламатсызбы"
    listened.assert_awaited_once_with(b"OggS", "ogg")
    await _forgotten()
    assert assembly["calls"][-1][0] == "DELETE"


async def test_who_speaks_kyrgyz_is_heard_by_agy_first(assembly, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "renders_dir", str(tmp_path))
    listened = AsyncMock(return_value=hear.Heard(language="ky", text="Саламатсызбы"))
    monkeypatch.setattr(hear, "hear", listened)
    name = await voice.store(b"OggS", "ogg")
    assert await voice.words(name, "ky") == "Саламатсызбы" and not assembly["calls"]
    listened.side_effect = OutOfQuota(600, only_voices=True)
    assert await voice.words(name, "ky") == "Нужна душевая", "he may speak Russian this time"
    assembly["result"] = {"status": "completed", "language_code": "en", "language_confidence": 0.02, "text": "Salam"}
    with pytest.raises(OutOfQuota):
        await voice.words(name, "ky")
    await _forgotten()


async def test_client_is_asked_for_words_when_only_words_get_an_answer(monkeypatch):
    monkeypatch.setattr(voice, "words", AsyncMock(side_effect=OutOfQuota(7200, only_voices=True)))
    job = Job(update_id=1, chat_id=5, user_id=5, channel="whatsapp", msg_type="voice", media_path="x.ogg")
    sorry = await worker._write_down(job, "ky")
    assert "Напишите, пожалуйста, словами, тогда отвечу сразу" in sorry and job.text == voice.UNCLEAR
    monkeypatch.setattr(voice, "words", AsyncMock(side_effect=OutOfQuota(7200)))
    with pytest.raises(OutOfQuota):  # Nobody answers anything: the message waits.
        await worker._write_down(job.model_copy(update={"msg_type": "voice"}))


async def test_a_voice_that_nobody_can_hear_does_not_hold_the_words_back(monkeypatch):
    monkeypatch.setattr(voice, "words", AsyncMock(side_effect=OutOfQuota(259_200, only_voices=True)))
    monkeypatch.setattr(settings, "message_pause_seconds", 1)
    monkeypatch.setattr(worker.postgres, "get_client_by_chat_id", AsyncMock(return_value={"language": "ky"}))
    monkeypatch.setattr(worker.postgres, "take_following_messages", AsyncMock(return_value=[
        {"update_id": 2, "external_message_id": "a", "text": "", "media_path": "x.ogg", "msg_type": "voice", "reply_to": None}]))
    job = Job(update_id=1, chat_id=5, user_id=5, channel="whatsapp", text="Сколько стоит душевая?")
    assert await worker._join_following(job, object(), AsyncMock(), 1) == [2]
    assert job.text == f"Сколько стоит душевая?\n{voice.UNCLEAR}"


@pytest.mark.parametrize("broken", [401, 500])
async def test_broken_service_is_no_reason_to_be_deaf(assembly, broken):
    assembly["broken"] = broken
    assert await transcript.hear(b"OggS") is None


async def test_without_a_key_nobody_is_asked(monkeypatch):
    monkeypatch.setattr(settings, "assemblyai_api_key", "")
    monkeypatch.setattr(transcript, "_transcribe", AsyncMock(side_effect=AssertionError))
    assert await transcript.hear(b"OggS") is None


# ---- The sign-in


def _key_script():
    path = Path(__file__).resolve().parents[1] / "deploy" / "codex-key"
    loader = importlib.machinery.SourceFileLoader("codex_key", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("codex_key", loader))
    loader.exec_module(module)
    return module


def _sign_in(days):
    body = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + days * 86400}).encode()).decode().rstrip("=")
    return json.dumps({"auth_mode": "chatgpt", "tokens": {"access_token": f"a.{body}.c", "refresh_token": "SECRET", "id_token": "i"}})


@pytest.mark.parametrize("days, renewed", [(9, 0), (1, 1)])
def test_the_bot_cannot_sign_the_owner_out(monkeypatch, tmp_path, days, renewed):
    script, calls = _key_script(), []
    monkeypatch.setattr(script, "SOURCE", tmp_path / "auth.json")
    monkeypatch.setattr(script, "TARGET", tmp_path / "data" / "auth.json")
    program = tmp_path / "release" / "codex"
    program.parent.mkdir()
    program.write_text("first")
    (tmp_path / "codex").symlink_to(program)
    monkeypatch.setattr(script, "CODEX", str(tmp_path / "codex"))
    script.SOURCE.write_text(_sign_in(days))

    def renew():
        calls.append(1)
        script.SOURCE.write_text(_sign_in(10))
    monkeypatch.setattr(script, "renew", renew)
    script.main()
    copy = json.loads(script.TARGET.read_text())
    assert len(calls) == renewed and "SECRET" not in script.TARGET.read_text() and copy["tokens"]["refresh_token"] == ""
    assert copy["tokens"]["id_token"] == "i" and script.days_left(copy) > 8
    assert stat.S_IMODE(script.TARGET.stat().st_mode) == 0o600 and "SECRET" in script.SOURCE.read_text()
    copied = script.TARGET.with_name("codex")
    assert copied.read_text() == "first" and not copied.is_symlink() and copied.stat().st_mode & 0o111
    program.write_text("second release")
    script.main()
    assert copied.read_text() == "second release", "an update of Codex reaches the bot"
    program.unlink()
    script.SOURCE.write_text(_sign_in(5))
    with pytest.raises(SystemExit, match="program of Codex is not there"):
        script.main()
    assert copied.read_text() == "second release" and 4 < script.days_left(json.loads(script.TARGET.read_text())) < 6
