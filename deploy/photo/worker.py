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
AT_ONCE = 2  # So many orders are painted beside each other.
PAINTING = ThreadPoolExecutor(AT_ONCE * 2)  # Stands idle unless PAINTERS is set. The second half: painters of outdated orders.
WAITING = {}  # Finished frames of an order whose photographs are being painted. None: they are on their way to the site.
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


def of_view(job, view):
    """What the site asks to draw, with the door closed or open. Without a view everything stays as it is."""
    return {**job, "details": {**job["details"], "view": view}} if view else job


def frames(task, folder):
    """Every view of the partition, the main one first: {"closed": …, "open": …}, or {"": …} for a task without views. They share one
    time limit. The order does not lose its picture because of the second view.
    """
    end, pictures = time.monotonic() + task.get("seconds", 600), {}
    for view in task.get("views") or [""]:
        own = Path(folder, view)
        own.mkdir(exist_ok=True)
        try:
            pictures[view] = render(of_view(task["job"], view), str(own), end - time.monotonic())
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            if not pictures:
                raise
            print("not drawn", task["id"], view, str(exc)[-400:], flush=True)
    return pictures


def photographed(task):
    """Does this frame become a photograph? Partitions of a design project stay as they are: nobody waits for them, there are
    dozens in one project and they would spend the limit of the pictures for clients.
    """
    return bool(os.environ.get("PAINTERS", "").strip()) and not str(task["id"]).startswith("plan-")


def finish(job, folder, seconds, closed):
    """The same picture as a photograph, and news about the painters: the site tells the owners. Whatever goes wrong, the
    picture of Blender goes out, and on time. ``closed``: the photograph of the same partition with its door closed.
    """
    try:
        import finish as last_step

        return last_step.paint(job, folder, BLENDER, seconds, closed)
    except Exception as exc:  # noqa: BLE001 - a finished picture must not get lost because of an extra.
        print("not painted", type(exc).__name__, str(exc)[-300:], flush=True)
        return None, ""


def put(place, pictures, more=None, end=None):
    """The main picture ends the job on the site, so it goes last. It also goes out when the open view does not arrive.
    ``end``: the service stops then, so there are no two minutes for the site to come back.
    """
    for view in reversed(pictures):
        patience = {"tries": max(1, round((end - time.monotonic()) / 5)), "pause": 5} if end else {}
        try:
            deliver("PUT", place + ("?view=open" if view == "open" else ""), pictures[view], "image/png", more, **patience)
        except OSError as exc:
            if view != "open":
                raise
            print("lost", place, "open:", type(exc).__name__, getattr(exc, "code", ""), flush=True)


def send(task, pictures, started, more=None):
    place = f"{task['id']}/{task['attempt']}"
    try:
        put(place, pictures, more)
        print("done", place, *filter(None, pictures), round(time.monotonic() - started), "s", flush=True)
    except OSError as exc:
        failed(task, exc)


def failed(task, exc):
    place = f"{task['id']}/{task['attempt']}"
    print("failed", place, str(exc)[-400:], flush=True)
    deliver("POST", place + "/fail", json.dumps({"error": str(exc)[-1500:]}).encode())


def taken(place):
    """The frames, for the one who sends the pictures: either the thread below or the end of the service, never both."""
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


def photograph(place, task, folder, pictures, started):
    """Runs beside the next frame: a painter works far away and must not keep Blender and the next client waiting."""
    try:
        news = closed = None
        for turn, view in enumerate(pictures):
            if not WAITING.get(place):  # Outdated, or the service stops: nobody needs the next photograph.
                break
            # The time that is left is shared, so that a slow first photograph does not cost the second one its turn.
            left = (IN_ALL - (time.monotonic() - started)) / (len(pictures) - turn)
            photo, said = finish(of_view(task["job"], view), str(Path(folder, view)), left, closed)
            news = said or news
            if photo:
                pictures[view] = closed = photo
        if taken(place):
            send(task, pictures, started, {"X-Painter-Out": news} if news else None)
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
            pictures, folder = frame
            try:
                put(place, pictures, end=end)
                print("done", place, "as far as it is painted, the service stops", flush=True)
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
        pictures = frames(task, folder)
        later = photographed(task) and len(WAITING) < AT_ONCE and len(BUSY) < AT_ONCE * 2  # Nobody stands in line for a painter.
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        failed(task, exc)
        return True
    finally:
        if folder and not later:
            shutil.rmtree(folder, ignore_errors=True)
    if later:
        place = f"{task['id']}/{task['attempt']}"
        WAITING[place] = pictures, folder
        BUSY.add(place)
        PAINTING.submit(photograph, place, task, folder, pictures, started)
    else:
        send(task, pictures, started)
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
