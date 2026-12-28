"""The last step of a picture: agy or Codex turns our finished frame into a photograph of the same place.

Everything before it stays as it is. The frame of Blender is always there first, and whatever goes wrong here (no limit
left, no answer in time, a part of the partition moved) the client simply gets that frame.

Who paints changes by itself, as it does with the answers in src/llm/engine.py: the first one of PAINTERS does, while its
limit is spent the same frame goes to the next one at once, and from the minute the limit is back the first one paints again.

Environment, all optional:
    PAINTERS       who paints, in this order: "agy,codex", "agy", "codex". Empty: this step is off.
    AGY, CODEX     paths to the programs, both signed in under the user of this service.
    AGY_MODEL, CODEX_MODEL
Standard library only. It needs scene.py, layout.py and check.py beside it.
"""
import colorsys
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path

from layout import POWER, door_leaves, free_screen, look_of, more_doors, on_wall, product, shade, tuned

PAINTERS = [name for name in map(str.strip, os.environ.get("PAINTERS", "").split(",")) if name in ("agy", "codex")]
AGY, AGY_MODEL = os.environ.get("AGY", "agy"), os.environ.get("AGY_MODEL", "gemini-helium-low")
CODEX, CODEX_MODEL = os.environ.get("CODEX", "codex"), os.environ.get("CODEX_MODEL", "gpt-6.2-sol")
HERE = Path(__file__).resolve().parent
ONE, ALL = 150, 260          # Seconds for one painter and for one picture: a client is waiting, and a door makes two pictures.
CHECK = 90                   # The check takes about ten seconds, more while Blender draws the next frame beside it.
LEAST = 60                   # With less time left the next painter is not even asked.
REST = 900                   # After a failure a painter is left alone for a while, so that not every order waits for nothing.
LOST = 3                     # So many such rests in a row are no stumble any more: it may have lost its sign-in.
_SPENT = re.compile(r"RESOURCE_EXHAUSTED|ResourceExhausted|quota (?:reached|exceeded)|exhausted your (?:capacity|quota)"
                    r"|hit your usage limit|usage[ _]limit[ _]reached", re.I)
_RESETS = re.compile(r"resets? (?:in|after) ((?:\d+[dhms]\s*)+)", re.I)
_AT = re.compile(r"try again at (?:([A-Z][a-z]{2} \d+)[a-z]{2}, (\d{4}) )?(\d+:\d\d [AP]M)", re.I)  # Codex, by the clock of this computer.
_rests = {}                  # Painter -> time.monotonic() until which it is not asked.
_spent = {}                  # Painter whose limit is over -> mark of this outage, and when it ends ("" if it did not say). Both UTC.
_stumbles = {}               # Painter that fails for another reason -> how many rests in a row.
_LOCK = threading.Lock()     # Two pictures are painted beside each other.

GLASS = {"1": "clear colourless transparent glass",
         "2": "grey tinted transparent glass, everything seen through it has the grey tint of Image 1",
         "3": "bronze tinted transparent glass, everything seen through it is as brown as in Image 1, unlike what is seen past it",
         "4": "fluted reeded glass with dense narrow straight vertical ribs in every pane, as strong and as private as in Image 1: "
              "behind it only soft blurred bands of colour, no recognisable furniture. A pane whose ribs are hard to see in Image 1"
              "{beside} is the same fluted glass with the same ribs, never clear glass"}
FLUTED = GLASS["4"]
METAL = {"1": "matte black", "2": "white", "3": "pale silver aluminium", "4": "warm orange-brown bronze", "5": "warm yellow gold"}
FROST = {"matting_solid": "All of it is frosted: even, milky and pale, nothing can be made out behind it. ",
         "matting_stripes": "It has even, milky, pale frosted areas, behind which nothing can be made out, and clear stripes between them: every "
                            "stripe is equally clear in every pane and keeps its height, thickness and place. ",
         "band": "Across every pane runs one broad frosted band: even, milky and pale from its lower to its upper edge, nothing can be made out behind it. "
                 "Below it and above it the glass is clear, there are no stripes in it; both edges of the band keep their height. "
                 "Every thin upright joint between two panes stays visible in its place, also right across the band. "}
# A glass that is frosted by itself.
SATIN = ("frosted satin glass{tint}: every pane is even and milky from edge to edge, as light or as dark as in Image 1, and nothing can be made "
         "out behind it, only soft light. No part of a pane is clear")
PAINT = {"matte": "matte {colour}, a painted surface without shine", "gloss": "glossy {colour}, a smooth painted surface",
         "metal": "{colour} bare metal with a real metallic sheen, not paint"}
# What layout.py draws, so that nobody has to guess it from a few dark points.
GRIP = {
    "knob": " On the glass of {door} sits a small round knob, a flat metal disc as wide as three fingers, on both sides of the glass at half height: "
            "it is a disc in Image 1 and stays a disc of the same size in the same place, never a bar, a pull or a towel rail.",
    "side": " On the glass of {door} sits a small round knob, as wide as three fingers, on both sides of the glass at half height. The open "
            "door shows it from the side, as a short spool that sticks out of the glass: it keeps this shape, size and place, never a bar, a "
            "pull or a towel rail.",
    "towel": " Its vertical grip and its towel bar keep their exact shape, length, thickness and place.",
    "bar": " At half height on the upright of a leaf stands its grip, a slim vertical bar as long as a hand, of the same metal, seen in "
           "Image 1 as a slightly darker strip. It is easy to miss: it must be there, clearly visible, in the same place.",
    "posts": " {handle} a slim straight bar on two thin posts, one on either side of the door, both as visible as in Image 1: exact shape, "
             "length, thickness and place.",
    "offset": " {handle} a slim straight vertical bar, as long as a forearm, on two short posts, one on either side of the door. It stands in front "
              "of the glass close beside the upright of the door, with a narrow strip of glass between them: it must be there, clearly visible, "
              "with exactly the length, thickness and place of Image 1.",
    "": " It has no handle, knob or grip in Image 1 and gets none."}


class Failed(Exception):
    pass


class Silent(Failed):
    """No answer in the given time."""


_HUES = ((12, "red"), (36, "orange"), (68, "yellow"), (165, "green"), (195, "turquoise"), (255, "blue"), (290, "violet"), (345, "pink"), (361, "red"))
_GREYS = ((0.17, "black"), (0.40, "dark grey"), (0.68, "grey"), (0.88, "light grey"), (2, "white"))


def colour(kind, shown):
    """English words for a colour of the frame. Never the name that the owner has given it."""
    rgb = [part ** (1 / POWER[kind]) for part in shown]
    high, low = max(rgb), min(rgb)
    if high - low < 0.06 + 0.09 * high:
        return next(word for limit, word in _GREYS if high < limit)
    turn, vivid = colorsys.rgb_to_hsv(*rgb)[0] * 360, (high - low) / high
    name = next(word for limit, word in _HUES if turn < limit)
    if name == "red" and low > 0.5:
        name = "pink"
    elif turn < 50 and vivid < 0.75:
        name = "brown" if high < 0.75 else "beige" if vivid < 0.42 else "golden" if turn > 32 else "light brown"
    elif name == "yellow" and high < 0.6:
        name = "olive green"
    return ("dark " if high < 0.45 else "pale " if low > 0.62 and name not in ("beige", "pink") else "") + name


def _known(kind, code, details, materials):
    """What the order says about a material: its colour, its look, and whether both are still those of the first catalogue."""
    own, look = (materials.get(f"{kind}_{code}") or {}).get("color"), look_of(details, kind, code)
    first = GLASS if kind == "glass" else METAL
    return own, look, code in first and look == look_of({}, kind, code) and tuned(kind, code, own) > 0.98  # A save in the cabinet rounds the colour.


def _glass(details, materials, beside):
    code = str(details.get("glass_type") or "1")
    own, look, first = _known("glass", code, details, materials)
    if first:
        return GLASS[code].format(beside=beside)
    if not own and code not in GLASS:
        return SATIN.format(tint="") if look == "matte" else FLUTED.format(beside=beside) if look == "fluted" else "the same glass"
    tint = shade("glass", code, own)
    name = "" if min(tint) > 0.7 else colour("glass", tint)  # Paler than this it only looks colourless.
    if look == "matte":
        return SATIN.format(tint=name and f" with a {name} tint")
    if look == "fluted":
        return FLUTED.format(beside=beside) + (name and f". All of it has the {name} tint of Image 1")
    return f"{name} tinted transparent glass, everything seen through it has the {name} tint of Image 1" if name else GLASS["1"]


def _metal(details, materials):
    code = str(details.get("frame_color") or "1")
    own, look, first = _known("frame", code, details, materials)
    if first:
        return METAL[code]
    return PAINT[look].format(colour=colour("frame", shade("frame", code, own))) if own or code in METAL else "the same colour"


def grip(details):
    """Which handle layout.py draws on the door: a name from GRIP. None: there is no door."""
    kind, (place, system) = str(details.get("partition_type") or "fixed"), product(details)
    if kind == "fixed":
        return "bar" if system == "framed" and details.get("add_handle", True) and (details.get("handle_sections") or details.get("door_sections")) else None
    if kind != "swing" and not details.get("add_handle", True) or free_screen(details):
        return ""
    if system == "framed":
        return "bar" if kind.startswith("sliding") else "offset"
    if kind.startswith("sliding") or place == "bathroom" and door_leaves(details) == 2:
        return "knob"
    return "towel" if place == "bathroom" else "posts"


def _hinged(details):
    """How the hinged doors stand. Without a view they are half open."""
    view, two, doors = details.get("view"), door_leaves(details) == 2, 1 + len(more_doors(details))
    who, many = {1: "the hinged door", 2: "both hinged doors", 3: "all three hinged doors"}[doors], two or doors > 1
    who = f" Both leaves of {who}" if two else f" {who[0].upper()}{who[1:]}"
    if view == "closed":
        return (f"{who} {'are' if many else 'is'} closed, flush in the plane of the glass, with the same thin joints as in Image 1: "
                "no gap is opened, no leaf is left ajar.")
    door = who + (f" stand open at the same angles, each {'in its own wall' if doors > 1 else 'on its own side'}." if many else
                  " stands open at the same angle and on the same side.")
    if view == "open":
        door += " Exactly as wide as in Image 1, neither more nor less. The way through is free: no glass is added there."
    if look_of(details, "glass", details.get("glass_type")) == "fluted":  # Without these words the opening is painted as if it had glass, too.
        edges = "edges of the two leaves" if two else f"edge of {'each' if doors > 1 else 'the'} door and the upright or the wall next to it"
        way = "the open doorway: only there" if view == "open" else "a strip of open air: only in this strip"
        door += (f" Between the free {edges} is {way} the room is in sharp focus, as in Image 1. Every pane of glass beside it, "
                 "also the one right behind that upright, is ribbed again.")
    return door


def _sliding(details):
    door = (" The sliding leaves are slid aside and stay exactly where they are in Image 1. The way through is free: no glass is added there "
            "and no leaf is moved back." if details.get("view") == "open" else
            " The sliding leaves stay exactly where they are, none is opened or closed.")
    return door + (" They hang on a visible rail in front of the wall, not inside the opening: rail and leaves keep that place."
                   if on_wall(details) else "")


def request(details, closed=False, materials=None):
    """The words for the painter. Only our own words: nothing that a client or the owner wrote gets in here. ``closed``: the painter
    also gets the photograph of the same partition with its door closed. ``materials``: glass and metal as the order has them.
    """
    kind, home, handle = str(details.get("partition_type") or "fixed"), details.get("place"), grip(details)
    room = {"bathroom": "bathroom with a glass shower", "office": "office with a glass partition"}.get(home, "room with a glass partition")
    door = _hinged(details) if kind == "swing" else _sliding(details) if kind.startswith("sliding") else ""
    several = door_leaves(details) == 2 or more_doors(details)
    # Of an even number of leaves, more than two, the two in the middle meet and have the handles.
    which = ("each of the two door leaves that meet when they are closed" if kind in ("sliding_4", "sliding_6") or on_wall(details) else
             "each door leaf" if several or details.get("corner_entry") else "the door leaf")
    if handle is not None:
        seen = "side" if handle == "knob" and kind == "swing" and details.get("view") == "open" else handle
        door += GRIP[seen].format(door=which, handle="The handle of each leaf is" if several else "Its handle is")
    frost = FROST.get("band" if details.get("matting") == "matting_stripes" and details.get("matting_style") == "band" else details.get("matting"), "")
    if look_of(details, "glass", details.get("glass_type")) == "matte":
        frost = ""  # The words about the glass say it.
    beside = "" if details.get("view") == "closed" else ", such as the one beside an open door,"
    return "\n".join([
        "Use case: sketch-to-render, precise edit of Image 1",
        "Input images: Image 1: edit target, a plain 3D render that fixes all geometry, materials and light" + (
            "; Image 2: the same room photographed a minute earlier, when the door was still closed. Take materials, colours, light and small "
            "details of the furniture from it, so that both look like photographs of one room. Geometry and doors come only from Image 1"
            if closed else ""),
        f"Primary request: turn Image 1, a {room}, into a photorealistic interior photograph of exactly the same scene from the same spot",
        "Style/medium: photorealistic, real interior photography, natural material grain, fabric weave, soft contact shadows",
        "Lighting/mood: the light of Image 1: even, soft, overcast daylight and the lamps that are already lit; no direct sun, "
        "no sun patches, no shadows of leaves or window frames on walls and floor",
        "Materials/textures: every wall, floor, ceiling and piece of furniture keeps its own material, colour and pattern from Image 1, "
        "only with real texture; the same floor boards or tiles, the same marble veins",
        f"Subject: the made-to-measure glass partition. Glass: {_glass(details, materials or {}, beside)}. "
        f"{frost}Metal: {_metal(details, materials or {})}, "
        f"the very shade and saturation of Image 1, not greyer, not darker, flat plain profiles.{door} "
        "No hinge, lock, keyhole, clamp or screw is added where Image 1 has none. Reflections in the glass are faint and show only what stands in this room. "
        "Seen through the glass is only what Image 1 shows there: what is blurred or unclear stays unclear, never guess a window, a wall, "
        "furniture or appliances behind it",
        "Constraints: change only how real the picture looks; keep layout, proportions, perspective, camera, framing and picture format "
        "of Image 1; every metal profile, glass edge, joint, hinge, handle and rail keeps its exact position, length, thickness and "
        "colour; the same number of glass panes and bars; walls, floor, ceiling and furniture stay in place",
        "Avoid: added or removed profiles, bars, handles, doors, windows, trees, lamps, furniture, skirting boards or decoration; cropping, zoom, shift; "
        "people; text; watermark"])


def run(command, folder, seconds, words=None):
    """Start a program and stop it with everything it started when the time is over. It never sees the key of the site."""
    env = {name: value for name, value in os.environ.items() if name not in ("PHOTO_WORKER_TOKEN", "SITE")}
    # The answer goes to a file: a child that outlives the program could hold a pipe open for ever.
    with open(folder / "said.txt", "w+b") as said:
        process = subprocess.Popen(command, cwd=folder, env=env, start_new_session=True, stdout=said, stderr=subprocess.STDOUT,
                                   stdin=subprocess.PIPE if words else subprocess.DEVNULL)
        try:
            process.communicate(words and words.encode(), timeout=seconds)
        except subprocess.TimeoutExpired:
            raise Silent(f"no answer in {round(seconds)} s") from None
        finally:
            with contextlib.suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        said.seek(0)
        return said.read().decode("utf-8", "replace")


# It may only read the picture in its own folder and draw, as in src/llm/executor.py.
_AGY = json.dumps({"permissions": {"deny": ["command(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)"]}})


def agy(folder, words, seconds):
    """agy keeps its pictures in its own folder, so the picture gets a name nobody else has. It knows no 5:4, only 4:3."""
    name, home = "shermos_" + uuid.uuid4().hex, Path.home() / ".gemini/antigravity-cli"
    try:
        return _agy(folder, words, seconds, name, home)
    finally:
        _tidy(home, name)


def _tidy(home, name):
    """Two talks of about a megabyte stay behind every picture. Only those go away that speak of our own unique name."""
    for talk in (home / "brain").glob("*"):
        with contextlib.suppress(OSError):  # Another painter may be tidying up beside us.
            if time.time() - talk.stat().st_mtime < 3600 and any(
                    name.encode() in one.read_bytes() for one in talk.rglob("*") if one.is_file() and one.stat().st_size < 5_000_000):
                shutil.rmtree(talk, ignore_errors=True)
                for one in (home / "conversations").glob(talk.name + ".db*"):
                    one.unlink()


def _agy(folder, words, seconds, name, home):
    started, images = time.monotonic(), _given(folder, "agy")
    said = run([AGY, "--model", AGY_MODEL, "--mode", "accept-edits", "--settings", _AGY, "--print-timeout", f"{round(seconds)}s", "-p",
                f'Call the generate_image tool exactly once (through the image-generator subagent if you do not have it yourself) '
                f'with ImageName "{name}" and AspectRatio "4:3". Pass '
                f'{"these files, in this order, as the reference images" if len(images) > 1 else "this file as the reference image"} of the tool: '
                f'{", ".join(map(str, images))}. '
                "Pass the prompt below word for word, do not shorten or improve it. Run no commands, open no files, make no other pictures. "
                "Then answer with the path of the saved file only, or with the exact error text if the tool failed.\n\nPROMPT:\n" + words],
               folder, seconds + 5)
    made = [path for path in (home / "brain").glob(f"*/{name}*")
            if path.suffix in (".png", ".jpg", ".jpeg")]
    if not made:
        # It stops by itself when its time is over, five seconds before we would do it.
        raise (Silent if time.monotonic() - started >= seconds - 1 and not _SPENT.search(said) else Failed)(said.strip()[-600:] or "no picture")
    return shutil.move(made[0], folder / ("agy" + made[0].suffix))


# It gets the frame and nothing to act with, see src/llm/codex.py. Only drawing stays on.
_QUIET = ["web_search=disabled", "project_doc_max_bytes=0", "agents.enabled=false", "skills.bundled.enabled=false",
          "model_reasoning_effort=low", *(f"features.{name}=false" for name in (
              "shell_tool", "unified_exec", "view_image", "apps", "plugins", "remote_plugin", "browser_use", "browser_use_external",
              "in_app_browser", "computer_use", "multi_agent", "hooks", "tool_suggest", "goals", "sleep_tool",
              "workspace_dependencies", "shell_snapshot", "skill_mcp_dependency_install"))]


def codex(folder, words, seconds):
    """Codex draws with gpt-image-2, there is no other model and no setting. It takes our 5:4 frame as it is."""
    try:
        return _codex(folder, words, seconds)
    finally:  # Also when it was stopped: the picture may have been drawn by then.
        with contextlib.suppress(OSError):
            home = _drawn((folder / "said.txt").read_text(encoding="utf-8", errors="replace"))
            if home:
                shutil.rmtree(home, ignore_errors=True)


def _codex(folder, words, seconds):
    said = run([CODEX, "exec", "--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules",
                "--sandbox", "read-only", "--model", CODEX_MODEL, *(word for one in _QUIET for word in ("-c", one)), "-"],
               folder, seconds,
               f"Call the image_gen tool exactly once with referenced_image_paths {json.dumps([*map(str, _given(folder, 'codex'))])} and with the "
               "prompt below word for word: do not shorten, extend or improve it. Do nothing else: no other tools, no second picture, no "
               "check of the result. Then answer with one word: done, or with the exact error text of the tool.\n\nPROMPT:\n" + words)
    home = _drawn(said)
    made = sorted(home.glob("*.png")) if home else []
    if not made:
        raise Failed(said.strip()[-600:] or "no picture")
    return shutil.move(made[-1], folder / "codex.png")


def _drawn(said):
    """Codex keeps the pictures of every talk in a folder with the number of the talk."""
    talk = re.search(r'"thread_id":\s*"([0-9a-f-]{20,})"', said)
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "generated_images" / talk[1] if talk else None


_BY_NAME = {"agy": agy, "codex": codex}
_TAKES = {"agy": ("wide.png", "closed_wide.png"), "codex": ("photo.png", "closed.png")}  # The frame, then the photograph of the closed door.


def _given(folder, name):
    frame, closed = (folder / one for one in _TAKES[name])
    return [frame, closed] if closed.is_file() else [frame]


def _returns(said):
    """In how many seconds the limit is back, by the words of the program. None: it did not say."""
    if found := _RESETS.search(said):
        units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
        return sum(int(n) * units[unit] for n, unit in re.findall(r"(\d+)([dhms])", found[1].lower()))
    if found := _AT.search(said):
        day, year, clock = found.groups()
        with contextlib.suppress(ValueError, OverflowError):
            at = time.strptime(f"{day} {year} {clock}" if day else f"{time.strftime('%b %d %Y')} {clock}", "%b %d %Y %I:%M %p")
            left = time.mktime(at[:8] + (-1,)) - time.time()
            return left if left > 0 else None
    return None


def _utc(seconds=0.0):
    return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(time.time() + seconds))


def _failed(name, said, again):
    """How long to leave a painter alone: until its limit returns, for a while, or not at all when it gets a second try."""
    now, limit, left = time.monotonic(), _SPENT.search(said), _returns(said)
    with _LOCK:
        mark, back = _spent.get(name, ("", ""))
        rest = _rests.get(name, 0) - now
        if rest > 0 and (not limit or mark and left is None):
            pause = rest  # The picture beside this one was faster and has learnt as much or more.
        elif limit:
            pause = REST if left is None else left + 30
            ended = back and rest <= 0  # It has passed the end that was named, so this is a new outage.
            back = "" if left is None else _utc(pause)
            _spent[name] = (mark if mark and not ended else back or _utc()), back
            _stumbles.pop(name, None)
        else:
            pause = 0 if again else REST
            _stumbles[name] = _stumbles.get(name, 0) + bool(pause)
            if back or name != PAINTERS[0]:
                _spent.pop(name, None)  # The limit is back, this is another trouble. Without a named end nobody knows.
        _rests[name] = now + pause
    print("not painted", name, "rests", round(pause), "s:", said[-300:].replace("\n", " "), flush=True)


def _works(name):
    with _LOCK:
        _stumbles.pop(name, None)
        if _rests.get(name, 0) <= time.monotonic():  # Otherwise the picture beside this one has just met a limit.
            _spent.pop(name, None)


def _is_out(name):
    """It rests, and not because of a stumble."""
    return _rests.get(name, 0) > time.monotonic() and (name in _spent or _stumbles.get(name, 0) >= LOST)


def news(painted_by=None):
    """What the owners should know after this picture, or "". "agy;back;mark;codex": the limit of agy, the first painter, is
    spent, and Codex has painted this very picture. Without a last name nobody can. The mark stays the same for the whole
    outage. A spare that only stumbled is no news.
    """
    first = PAINTERS[0] if PAINTERS else ""
    with _LOCK:
        if first not in _spent or painted_by == first or not _is_out(first):
            return ""
        if not painted_by and not all(map(_is_out, PAINTERS[1:])):
            return ""
        mark, back = _spent[first]
    return f"{first};{back};{mark};{painted_by or ''}"


def _blender(blender, folder, seconds, what, *names):
    """The check runs inside Blender. The last name is the file it writes at the very end."""
    done = subprocess.run([blender, "-b", "--factory-startup", "-P", str(HERE / "check.py"), "--", what, *(str(folder / name) for name in names)],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=seconds, cwd=folder,
                          env={"PATH": "/usr/bin:/bin", "HOME": str(folder)})
    if not (folder / names[-1]).is_file():
        raise Failed(done.stdout.decode("utf-8", "replace")[-600:])


def paint(job, folder, blender, seconds, closed=None):
    """The photograph as bytes and news for the owners. None instead of the photograph: then the frame of Blender goes out.
    ``folder`` holds job.json and photo.png. ``closed``: the finished photograph of the same partition with its door closed. A painter
    who sees it paints the same room around the open door, and not another vase.
    """
    folder, end = Path(folder), time.monotonic() + min(ALL, seconds)
    ready = [name for name in PAINTERS if _rests.get(name, 0) <= time.monotonic()]
    if not ready or end - time.monotonic() < LEAST:
        return None, news()
    if closed:
        (folder / "closed.png").write_bytes(closed)
    beside = ("closed.png", "closed_wide.png") if closed else ()
    _blender(blender, folder, CHECK, "prepare", "job.json", "photo.png", "wide.png", *beside, "edges.json")
    words = request(job["details"], bool(closed), job.get("materials"))
    # The last one gets a second try: one connection breaks off and one picture loses a small handle, the next one is fine.
    turns = [*ready, ready[-1]]
    for turn, name in enumerate(turns):
        left, started = end - time.monotonic(), time.monotonic()
        if left < LEAST:
            break
        if _rests.get(name, 0) > started:
            continue
        mine = f"{name}{turn}"
        # The painter sees the pictures only, not the order and not what the check compares with.
        given, own = min(ONE, left - 15), folder / mine
        try:
            own.mkdir()
            for one in _given(folder, name):
                shutil.copy(one, own)
            answer = _BY_NAME[name](own, words, given)
        except (Failed, OSError) as exc:
            # Silent for its whole time: no second try. With less than that it is not to blame, the one before it took the time.
            _failed(name, str(exc), given < ONE if isinstance(exc, Silent) else name in turns[turn + 1:] and end - time.monotonic() >= LEAST)
            continue
        _works(name)
        took = round(time.monotonic() - started)
        _blender(blender, folder, CHECK, "judge", "edges.json", "photo.png", f"{mine}/{Path(answer).name}", f"{mine}_out.png", f"{mine}.json")
        verdict = json.loads((folder / f"{mine}.json").read_text(encoding="utf-8"))
        print("painted" if verdict["ok"] else "refused", name, took, "s", json.dumps(verdict), flush=True)
        if verdict["ok"]:
            return (folder / f"{mine}_out.png").read_bytes(), news(name)
    return None, news()
