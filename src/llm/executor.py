"""Runs the programs with the models: agy, and Codex while the limit of agy is spent."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import signal
import tempfile
import time
from pathlib import Path

from src.config import settings
from src.llm import codex, engine
from src.llm.inference import ask
from src.llm.quota import limits, spent
from src.utils.logger import setup_logger
from src.utils.metrics import llm_call_duration_seconds

logger = setup_logger(__name__)
_semaphore: asyncio.Semaphore | None = None
_dotenv_cache: dict[str, str] | None = None
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# Keys that Gemini CLI reads from environment / .env
# (GEMINI_API_KEY not needed — using OAuth; tokens in ~/.gemini/)
_GEMINI_ENV_KEYS = ("GEMINI_MODEL",)


def _read_dotenv_gemini_vars() -> dict[str, str]:
    """Read Gemini-relevant vars from project .env file.

    Gemini CLI auto-discovers .env when cwd is the project root,
    but in some deployments (systemd) the cwd may differ. Belt-and-suspenders.
    """
    global _dotenv_cache
    if _dotenv_cache is not None:
        return _dotenv_cache
    result: dict[str, str] = {}
    dotenv_path = Path(__file__).resolve().parents[2] / ".env"
    if dotenv_path.is_file():
        for line in dotenv_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            if key in _GEMINI_ENV_KEYS:
                result[key] = value.strip()
    _dotenv_cache = result
    return result


def _get_semaphore() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(max(1, min(10, settings.max_llm_concurrency)))
    return _semaphore


def _clean_output(output: str) -> str:
    output = ANSI_RE.sub("", output)
    noise_prefixes = (
        "Loaded cached credentials",
        "Gemini CLI",
        "Using model",
        "Data collection",
    )
    lines = [line for line in output.splitlines() if not line.strip().startswith(noise_prefixes)]
    return "\n".join(lines).strip()


async def _terminate_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        process.terminate()
        await asyncio.wait_for(process.wait(), timeout=5)
    except (ProcessLookupError, asyncio.TimeoutError):
        if process.returncode is None:
            process.kill()
            await process.wait()


async def call_llm(prompt: str) -> str:
    if settings.inference_url:
        return (await ask("infer", {"prompt": prompt}, settings.llm_timeout_seconds + 40))["text"]
    started = time.monotonic()
    return await engine.answer(
        lambda: _call_agy(prompt, _rest(settings.llm_timeout_seconds, started)),
        lambda: codex.ask(prompt, {}, settings.codex_level, _rest(settings.llm_timeout_seconds, started)))


def _rest(seconds: float, started: float) -> float:
    """Both models together get the time of one, the last one at least a chance."""
    return max(20.0, round(seconds - (time.monotonic() - started), 1))


async def _call_agy(prompt: str, seconds: float) -> str:
    flags = shlex.split(settings.llm_cli_flags) if settings.llm_cli_flags.strip() else []
    # Two modes: if flags contain -p, append prompt as CLI arg.
    # Otherwise, pipe prompt via stdin (no size limit, safer).
    use_stdin = "-p" not in flags and "--prompt" not in flags
    if flags[-1:] == ["-p"] and len(prompt.encode("utf-8")) > _LONGEST_ARGUMENT:
        return await _call_agy_by_stream(flags[:-1], prompt, seconds)
    command = [settings.llm_cli_command, *flags] if use_stdin else [settings.llm_cli_command, *flags, prompt]
    return await _run_cli(command, prompt.encode("utf-8") if use_stdin else None,
                          str(Path(__file__).resolve().parents[2]), seconds)


# Linux gives one argument of a program 128 KiB. A long dialogue together with a long price list is more than that.
_LONGEST_ARGUMENT = 120_000


async def _call_agy_by_stream(flags: list[str], prompt: str, seconds: float) -> str:
    """The same question through stdin: agy reads it from there only as a message of a stream."""
    command = [settings.llm_cli_command, *flags, "--input-format", "stream-json", "--output-format", "stream-json"]
    message = {"event": "user", "message": {"role": "user", "content": prompt}}
    events = await _run_cli(command, json.dumps(message).encode("utf-8") + b"\n",
                            str(Path(__file__).resolve().parents[2]), seconds)
    result: dict = {}
    for line in events.splitlines():
        if line.startswith("{") and (event := json.loads(line)).get("event") == "result":
            result = event["result"]
    if result.get("status") == "SUCCESS" and result.get("response"):
        return _clean_output(result["response"])
    why = str(result.get("error") or "no answer")[:300]
    raise spent(why) or RuntimeError(f"Gemini CLI failed: {why}")


# The model may only read the picture that lies in its own empty folder.
_LOOK_SETTINGS = json.dumps({"permissions": {"deny": [
    "command(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)"]}})


async def look_at_file(prompt: str, name: str, content: bytes, timeout_s: float) -> str:
    """Ask the model about one picture."""
    started = time.monotonic()
    return await engine.answer(
        lambda: look_at_files(prompt, {name: content}, _rest(timeout_s, started)),
        lambda: codex.ask(prompt, {name: content}, settings.codex_level, _rest(timeout_s, started)))


async def look_at_files(prompt: str, files: dict[str, bytes], timeout_s: float, model: str = "") -> str:
    """Only agy. It runs in a temporary folder that holds nothing else. ``model`` replaces the usual one, for work that
    needs more thinking."""
    flags = shlex.split(settings.llm_cli_flags)
    if flags[-1:] != ["-p"]:
        raise RuntimeError("Looking at files needs CLI flags that end with -p")
    if model:
        flags[flags.index("--model") + 1] = model
    with tempfile.TemporaryDirectory(prefix="look-") as folder:
        for name, content in files.items():
            await asyncio.to_thread((Path(folder) / name).write_bytes, content)
        command = [settings.llm_cli_command, *flags[:-1], "--settings", _LOOK_SETTINGS, "-p", prompt]
        return await _run_cli(command, None, folder, timeout_s)


async def usage() -> dict:
    """Who answers now, and how much both subscriptions have left. This question itself is free."""
    if settings.inference_url:
        return await ask("usage", {}, 90)
    return await engine.check()


async def agy_limits() -> list[dict]:
    return limits(await _run_cli([settings.llm_cli_command, "usage"], None, tempfile.gettempdir(), 45))


async def _run_cli(command: list[str], stdin_bytes: bytes | None, cwd: str, timeout_s: float) -> str:
    code, output, words = await run(command, stdin_bytes, cwd, timeout_s, _read_dotenv_gemini_vars())
    if code != 0:
        if limit := spent(words):
            raise limit
        raise RuntimeError(f"Gemini CLI failed with code {code}: {words}")
    return _clean_output(output)


async def run(command: list[str], stdin_bytes: bytes | None, cwd: str, timeout_s: float, more_env: dict[str, str]) -> tuple[int, str, str]:
    """Start a program, wait for its end and stop it with everything it started when the time is over."""
    semaphore = _get_semaphore()
    wait_start = time.perf_counter()
    async with semaphore:
        waited = time.perf_counter() - wait_start
        exec_start = time.perf_counter()
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            # pydantic-settings loads .env into Python objects but NOT into os.environ, so propagate manually.
            env={**os.environ, **more_env},
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(input=stdin_bytes),
                timeout=timeout_s,
            )
        except asyncio.TimeoutError as exc:
            if process.returncode is None:
                try:
                    os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
            await _terminate_process(process)
            duration = time.perf_counter() - exec_start
            llm_call_duration_seconds.labels(status="timeout").observe(duration)
            raise TimeoutError("The model timed out") from exc

        duration = time.perf_counter() - exec_start
        # Surface near-timeouts as a WARNING so we see degradation trends
        # before clients hit the actual ceiling. Threshold = 70% of the
        # configured timeout — chosen to give us roughly a 30% headroom
        # alarm window.
        log_level = logger.warning if duration >= timeout_s * 0.7 else logger.info
        log_level(
            "llm_call_finished",
            extra={
                "t_wait_llm": round(waited, 3),
                "t_exec_llm": round(duration, 3),
                "timeout_s": timeout_s,
            },
        )
        llm_call_duration_seconds.labels(status="error" if process.returncode else "success").observe(duration)
        return process.returncode, stdout.decode("utf-8", errors="ignore"), stderr.decode("utf-8", errors="ignore")
