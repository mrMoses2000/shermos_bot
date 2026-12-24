"""Codex CLI, the second model. It answers while the limit of agy is spent.

It gets a question and pictures and nothing to act with: no shell, no files, no web, no plugins. Its sign-in is a copy
without the key that renews it (deploy/codex-key), so it cannot sign the owner out of his own Codex.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from src.config import settings
from src.llm.quota import UNKNOWN_SECONDS, OutOfQuota

_SPENT = re.compile(r"hit your usage limit|usage[ _]limit[ _]reached", re.I)
_WINDOWS = {300: "Five Hour", 10080: "Weekly"}
_BASE = """Ты отвечаешь на один вопрос. Инструментов у тебя нет: ничего не запускай, не ищи и не спрашивай, ответь сразу.
Всё нужное есть в самом вопросе и в приложенных картинках. Верни только то, что просят, и точно в том виде, в каком просят."""
# What it does not know after an update it ignores, so a new version does not break the call.
_CONFIG = [
    "web_search=disabled", "project_doc_max_bytes=0", "agents.enabled=false", "skills.bundled.enabled=false",
    "include_permissions_instructions=false", "include_environment_context=false", "include_apps_instructions=false",
    *(f"features.{name}=false" for name in (
        "shell_tool", "unified_exec", "view_image", "apps", "plugins", "remote_plugin", "browser_use", "browser_use_external",
        "in_app_browser", "computer_use", "image_generation", "multi_agent", "hooks", "tool_suggest", "goals", "sleep_tool",
        "workspace_dependencies", "shell_snapshot", "skill_mcp_dependency_install", "code_mode_host"))]
_LIMIT_TRIES = 6  # From our network about every third connection to OpenAI breaks off at once. Codex itself repeats only questions.
_PICTURES = (".jpg", ".jpeg", ".png", ".webp")


def ready() -> bool:
    return bool(settings.codex_command) and Path(settings.codex_command).is_file() and Path(settings.codex_sign_in).is_file()


def _with_files(prompt: str, files: dict[str, bytes]) -> str:
    """The questions speak of files in a folder. Here the pictures are attached and the texts stand in the question."""
    if not files:
        return prompt
    pictures = [name for name in files if name.endswith(_PICTURES)]
    texts = [f"=== {name} ===\n{body.decode('utf-8', 'replace')}" for name, body in files.items() if name not in pictures]
    head = "Файлы, о которых идёт речь, уже у тебя, открывать их не нужно."
    if pictures:
        head += " Картинки приложены к сообщению в таком порядке: " + ", ".join(
            f"{number}) {name}" for number, name in enumerate(pictures, 1)) + "."
    return "\n\n".join([head, prompt, *texts])


def _answer(events: str, words: str) -> str:
    """Why there is no answer. Its own lines hold nothing of the question."""
    failed = ""
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") in ("turn.failed", "error"):
            failed = str((event.get("error") or {}).get("message") or event.get("message") or failed)
    return (failed or words.strip()[-300:])[:300]


async def ask(prompt: str, files: dict[str, bytes], level: str, seconds: float, model: str = "") -> str:
    from src.llm.executor import run

    with tempfile.TemporaryDirectory(prefix="codex-") as folder:
        # A home for one question: nothing of one client stays for the next one.
        home, work = Path(folder) / "home", Path(folder) / "work"
        home.mkdir()
        work.mkdir()
        (home / "auth.json").symlink_to(settings.codex_sign_in)
        (home / "base.md").write_text(_BASE, encoding="utf-8")
        for name, content in files.items():
            if name.endswith(_PICTURES):
                await asyncio.to_thread((work / name).write_bytes, content)
        command = [settings.codex_command, "exec", "--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
                   "--ignore-rules", "--sandbox", "read-only", "--model", model or settings.codex_model]
        for one in (f"model_reasoning_effort={level}", f"model_instructions_file={home / 'base.md'}", *_CONFIG):
            command += ["-c", one]
        for name in files:
            if name.endswith(_PICTURES):
                command += ["--image", str(work / name)]
        command += ["--output-last-message", str(home / "answer.txt"), "-"]
        code, events, words = await run(command, _with_files(prompt, files).encode(), str(work), seconds, {"CODEX_HOME": str(home)})
        answer = home / "answer.txt"
        text = answer.read_text(encoding="utf-8").strip() if answer.is_file() else ""
        if code == 0 and text:
            return text
        why = _answer(events, words)
        if _SPENT.search(why):
            raise OutOfQuota(await _returns())
        raise RuntimeError(f"Codex failed with code {code}: {why}")


async def _returns() -> float:
    try:
        spent = [row for row in await limits() if row["left"] <= 0]
    except (RuntimeError, TimeoutError, OSError, ValueError):
        spent = []
    back = [(datetime.fromisoformat(row["resets"]) - datetime.now(UTC)).total_seconds() for row in spent]
    return max(back, default=UNKNOWN_SECONDS)


def rows(answer: dict) -> list[dict]:
    """The same table as agy has: name, percent left, when it starts anew."""
    found = []
    for window in ((answer.get("rateLimits") or {}).get(key) for key in ("primary", "secondary")):
        if window and window.get("windowDurationMins") in _WINDOWS and window.get("resetsAt"):
            found.append({"name": _WINDOWS[window["windowDurationMins"]], "left": max(0, 100 - round(window["usedPercent"])),
                          "resets": datetime.fromtimestamp(window["resetsAt"], UTC).isoformat()})
    return found


async def limits(seconds: float = 30) -> list[dict]:
    """How much is left. This question itself is free."""
    with tempfile.TemporaryDirectory(prefix="codex-") as home:
        (Path(home) / "auth.json").symlink_to(settings.codex_sign_in)
        process = await asyncio.create_subprocess_exec(
            settings.codex_command, "app-server", *(word for one in _CONFIG for word in ("-c", one)), cwd=home,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env={**os.environ, "CODEX_HOME": home}, limit=1 << 20)

        def send(**message) -> None:
            process.stdin.write(json.dumps(message).encode() + b"\n")

        async def talk() -> list[dict]:
            tries = 1
            send(id=1, method="initialize", params={"clientInfo": {"name": "shermos", "version": "1"}})
            async for line in process.stdout:
                message = json.loads(line)
                if message.get("id") == 1:
                    send(method="initialized")
                    send(id=2, method="account/rateLimits/read")
                elif message.get("id") == tries + 1:
                    if "result" in message:
                        return rows(message["result"])
                    if tries == _LIMIT_TRIES:
                        raise RuntimeError(f"Codex does not tell its limit: {str(message.get('error'))[:200]}")
                    await asyncio.sleep(0.3 * tries)
                    tries += 1
                    send(id=tries + 1, method="account/rateLimits/read")
            raise RuntimeError("Codex stopped before it told its limit")

        try:
            return await asyncio.wait_for(talk(), seconds)
        finally:
            if process.returncode is None:
                process.kill()
            await process.wait()
