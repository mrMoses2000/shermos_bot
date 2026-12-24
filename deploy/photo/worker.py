"""Runs on the computer with Blender. Takes orders from the site over HTTPS and returns pictures.

Environment: SITE (https://…), PHOTO_WORKER_TOKEN, BLENDER (path to the program). Standard library only.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

SITE = os.environ["SITE"].rstrip("/")
TOKEN = os.environ["PHOTO_WORKER_TOKEN"]
BLENDER = os.environ["BLENDER"]
SCENE = Path(__file__).resolve().parent / "scene.py"
WIDTH, SAMPLES = os.environ.get("WIDTH", "1080"), os.environ.get("SAMPLES", "32")


def call(method, path, body=None, content="application/json"):
    request = urllib.request.Request(SITE + "/api/photo-jobs/" + path, data=body, method=method, headers={
        "Authorization": "Bearer " + TOKEN, "Content-Type": content, "User-Agent": "photo-worker"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def deliver(*args, tries=12, pause=10):
    """Send a result. The site is away for half a minute during an update, a drawn picture must not get lost then."""
    for left in reversed(range(tries)):
        try:
            return call(*args)
        except (urllib.error.URLError, OSError) as exc:
            if not left or getattr(exc, "code", 500) < 500:
                raise
            print("wait", type(exc).__name__, getattr(exc, "code", ""), flush=True)
            time.sleep(pause)


def render(job, folder, seconds):
    source, target = Path(folder, "job.json"), Path(folder, "photo.png")
    source.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run([BLENDER, "-b", "--factory-startup", "-P", str(SCENE), "--",
                           str(source), str(target), WIDTH, SAMPLES],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=seconds, cwd=folder,
                          env={"PATH": "/usr/bin:/bin", "HOME": folder})
    if not target.is_file():
        raise RuntimeError(done.stdout.decode("utf-8", "replace")[-1500:])
    return target.read_bytes()


def once():
    answer = call("POST", "claim", b"")
    if not answer:
        return False
    task = json.loads(answer)
    place, started = f"{task['id']}/{task['attempt']}", time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="photo-") as folder:
            picture = render(task["job"], folder, task.get("seconds", 600))
        deliver("PUT", place, picture, "image/png")
        print("done", place, round(time.monotonic() - started), "s", flush=True)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        print("failed", place, str(exc)[-400:], flush=True)
        deliver("POST", place + "/fail", json.dumps({"error": str(exc)[-1500:]}).encode())
    return True


def main():
    pause = 10
    while True:
        try:
            pause = 0 if once() else 10
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print("site", type(exc).__name__, getattr(exc, "code", ""), flush=True)
            pause = min(300, max(10, pause * 2))
        time.sleep(pause)


if __name__ == "__main__":
    sys.exit(once() and 0 if "--once" in sys.argv else main())
