"""Runs on the computer with Blender. Takes orders from the site over HTTPS and returns pictures.

Environment: SITE (https://…), PHOTO_WORKER_TOKEN, BLENDER (path to the program). Standard library only.
PAINTERS turns on the last step, a photograph made from the finished frame, see finish.py. Without it nothing changes.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SITE = os.environ["SITE"].rstrip("/")
TOKEN = os.environ["PHOTO_WORKER_TOKEN"]
BLENDER = os.environ["BLENDER"]
SCENE = Path(__file__).resolve().parent / "scene.py"
IN_ALL = 780  # Seconds from the order to its photograph: after 15 minutes the client is told that the picture is late.
AT_ONCE = 2  # So many pictures are painted beside each other.
PAINTING = ThreadPoolExecutor(AT_ONCE * 2)  # Stands idle unless PAINTERS is set. The second half: painters of outdated orders.
WAITING = {}  # Finished frames whose photograph is being painted. None: the picture is on its way to the site.
BUSY = set()  # Places whose painter still works, also when nobody waits for its picture any more.
TAKING = threading.RLock()  # The end of the service may interrupt the very thread that holds it.
WIDTH, SAMPLES = os.environ.get("WIDTH", "1080"), os.environ.get("SAMPLES", "32")


def call(method, path, body=None, content="application/json", more=None):
    request = urllib.request.Request(SITE + "/api/photo-jobs/" + path, data=body, method=method, headers={
        "Authorization": "Bearer " + TOKEN, "Content-Type": content, "User-Agent": "photo-worker", **(more or {})})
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


def photographed(task):
    """Does this frame become a photograph? Partitions of a design project stay as they are: nobody waits for them, there are
    dozens in one project and they would spend the limit of the pictures for clients.
    """
    return bool(os.environ.get("PAINTERS", "").strip()) and not str(task["id"]).startswith("plan-")


def finish(task, folder, picture, started):
    """The same picture as a photograph, and news about the painters: the site tells the owners. Whatever goes wrong, the
    picture of Blender goes out, and on time.
    """
    try:
        import finish as last_step

        photo, news = last_step.paint(task["job"], folder, BLENDER, IN_ALL - (time.monotonic() - started))
        return photo or picture, {"X-Painter-Out": news} if news else None
    except Exception as exc:  # noqa: BLE001 - a finished picture must not get lost because of an extra.
        print("not painted", type(exc).__name__, str(exc)[-300:], flush=True)
        return picture, None


def send(task, picture, started, more=None):
    place = f"{task['id']}/{task['attempt']}"
    try:
        deliver("PUT", place, picture, "image/png", more)
        print("done", place, round(time.monotonic() - started), "s", flush=True)
    except OSError as exc:
        failed(task, exc)


def failed(task, exc):
    place = f"{task['id']}/{task['attempt']}"
    print("failed", place, str(exc)[-400:], flush=True)
    deliver("POST", place + "/fail", json.dumps({"error": str(exc)[-1500:]}).encode())


def taken(place):
    """The frame, for the one who sends the picture: either the thread below or the end of the service, never both."""
    with TAKING:
        frame = WAITING.get(place)
        if frame:
            WAITING[place] = None
    return frame


def forget(order):
    """The client has changed this order: the painter of the old picture must not keep the place of the new one."""
    with TAKING:
        for place in [one for one in WAITING if one.rsplit("/", 1)[0] == order and WAITING[one]]:
            del WAITING[place]
            print("outdated", place, flush=True)


def photograph(place, task, folder, picture, started):
    """Runs beside the next frame: a painter works far away and must not keep Blender and the next client waiting."""
    try:
        picture, more = finish(task, folder, picture, started)
        if taken(place):
            send(task, picture, started, more)
    except Exception as exc:  # noqa: BLE001 - nobody else would see it. An outdated picture ends here too, with 409.
        print("site", type(exc).__name__, getattr(exc, "code", ""), flush=True)
    finally:
        WAITING.pop(place, None)
        BUSY.discard(place)
        shutil.rmtree(folder, ignore_errors=True)


def leave(*_):
    """The service is stopped: frames that still wait for their photograph go out as they are, or their clients would wait
    until the site gives the order out again. The site may be away for half a minute at this very moment, and systemd
    waits for a minute and a half.
    """
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    end = time.monotonic() + 60
    for place in list(WAITING):
        frame = taken(place)
        if frame:
            picture, folder = frame
            try:
                deliver("PUT", place, picture, "image/png", tries=max(1, round((end - time.monotonic()) / 5)), pause=5)
                print("done", place, "without its photograph, the service stops", flush=True)
            except OSError as exc:
                print("lost", place, "the service stops:", type(exc).__name__, getattr(exc, "code", ""), flush=True)
            shutil.rmtree(folder, ignore_errors=True)
            WAITING.pop(place, None)
    end = time.monotonic() + 20
    while WAITING and time.monotonic() < end:
        time.sleep(0.1)
    os._exit(0)


def once():
    answer = call("POST", "claim", b"")
    if not answer:
        return False
    task, folder, later = json.loads(answer), None, False
    forget(task["id"])
    started = time.monotonic() - task.get("waited", 0)
    try:
        folder = tempfile.mkdtemp(prefix="photo-")
        picture = render(task["job"], folder, task.get("seconds", 600))
        later = photographed(task) and len(WAITING) < AT_ONCE and len(BUSY) < AT_ONCE * 2  # Nobody stands in line for a painter.
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        failed(task, exc)
        return True
    finally:
        if folder and not later:
            shutil.rmtree(folder, ignore_errors=True)
    if later:
        place = f"{task['id']}/{task['attempt']}"
        WAITING[place] = picture, folder
        BUSY.add(place)
        PAINTING.submit(photograph, place, task, folder, picture, started)
    else:
        send(task, picture, started)
    return True


def main():
    pause = 10
    if os.environ.get("PAINTERS", "").strip():
        signal.signal(signal.SIGTERM, leave)
    while True:
        try:
            pause = 0 if once() else 10
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print("site", type(exc).__name__, getattr(exc, "code", ""), flush=True)
            pause = min(300, max(10, pause * 2))
        time.sleep(pause)


if __name__ == "__main__":
    if "--once" not in sys.argv:
        main()
    once()
    PAINTING.shutdown()
