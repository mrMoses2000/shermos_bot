"""Is the partition on a repainted picture still the one from our own frame?

agy or Codex turns the finished frame into a photograph. A partition is made to measure, so the photograph is only used
when every profile and glass edge stands where it stood. This file finds the edges from the exact parts of the order,
measures how far each of them moved, puts a slightly shifted picture back and refuses a picture with a lost, moved or
invented part.

Runs inside Blender, which brings numpy and reads pictures. Nothing else has to be installed:
    blender -b --factory-startup -P check.py -- prepare job.json frame.png wide.png edges.json
    blender -b --factory-startup -P check.py -- judge edges.json frame.png answer.png out.png verdict.json
"""
import json
import sys
from pathlib import Path

import numpy as np

HALF, SEARCH, ALONG = 22, 14, 9   # Window across an edge, largest shift looked for, averaging along the edge. All in points.
SHIFTS = np.arange(-SEARCH, SEARCH + 0.01, 0.5)
SURE = 0.45           # From this likeness on an edge counts as found.
WIDE = 4 / 3          # agy knows no 5:4 picture, so it gets the frame with mirrored strips at the sides.
MOVED = 4.0           # Limits after the picture is put back: 95 % of the places, a whole edge, the shift of the picture itself.
EDGE_MOVED = 7.0
PICTURE_MOVED = 16.0
FOUND = 0.88
BAR = 0.13            # So close to the colour of the metal a line across a whole pane is a bar.
INVENTED = 0.30       # So much further from it the same place is on our own frame.
HANDLE = 0.5          # From this likeness on a handle is there. One that hardly stands out needs half of it.
COLOUR = 0.10         # Colour of the metal, parts of one: a warm bronze that turned grey is another product.


# ---------------------------------------------------------------- pictures

def sample(image, x, y):
    height, width = image.shape[:2]
    x, y = np.clip(x, 0, width - 1.001), np.clip(y, 0, height - 1.001)
    i, j = x.astype(int), y.astype(int)
    a, b = (x - i)[..., None], (y - j)[..., None]
    return (image[j, i] * (1 - a) + image[j, i + 1] * a) * (1 - b) + (image[j + 1, i] * (1 - a) + image[j + 1, i + 1] * a) * b


def blur(image, sigma):
    reach = int(np.ceil(sigma * 3))
    kernel = np.exp(-0.5 * (np.arange(-reach, reach + 1) / sigma) ** 2)
    kernel /= kernel.sum()
    for axis in (0, 1):
        edges = [(0, 0)] * 3
        edges[axis] = (reach, reach)
        padded = np.pad(image, edges, "edge")
        length = image.shape[axis]
        image = sum(k * np.take(padded, np.arange(n, n + length), axis) for n, k in enumerate(kernel))
    return image


def widen(frame):
    height, width = frame.shape[:2]
    side = (round(height * WIDE) - width) // 2
    return np.concatenate([frame[:, side:0:-1], frame, frame[:, -2:-side - 2:-1]], axis=1)


def nearer(width, height, move):
    """How much closer to look so that a moved picture has no empty edge. Proportions stay."""
    half, table = np.array([width, height]) / 2, np.array(move).reshape(2, 3)
    corners = [(a, b) for a in (-1, 1) for b in (-1, 1)]
    turned = np.array([half * (a, b) + table[:, 1] * a + table[:, 2] * b * height / width for a, b in corners])
    return min(1.0, float(((half - 1 - np.sign(turned) * table[:, 0]) / np.abs(turned)).min()))


def place(answer, width, height, move=None, scale=1.0, near=1.0):
    """The answer as a picture of our own size. The strips at the sides are cut off, ``move`` puts it back in place."""
    rows, cols = answer.shape[:2]
    ratio, ours = cols / rows, width / height
    if abs(ratio / ours - 1) < 0.02:
        full = width
    elif abs(ratio / WIDE - 1) < 0.02:
        full = height * WIDE
    else:
        raise ValueError(f"shape of the picture {cols}x{rows}")
    y, x = np.mgrid[0:round(height * scale), 0:round(width * scale)].astype(float)
    x, y = (((x + 0.5) / scale - width / 2) * near + width / 2 - 0.5, ((y + 0.5) / scale - height / 2) * near + height / 2 - 0.5)
    if move is not None:
        right, down = (x - width / 2) / (width / 2), (y - height / 2) / (width / 2)
        x, y = (x + move[0] + move[1] * right + move[2] * down, y + move[3] + move[4] * right + move[5] * down)
    return sample(answer, (x + (full - width) / 2 + 0.5) * cols / full - 0.5, (y + 0.5) * rows / height - 0.5)


# ---------------------------------------------------------------- edges of the parts

def projector(scene):
    back = np.linalg.inv(np.array(scene["camera"]))
    zoom = scene["lens"] / scene["sensor"] * scene["w"]

    def project(points):
        points = np.asarray(points, float)
        seen = points @ back[:3, :3].T + back[:3, 3]
        deep = -seen[..., 2]
        return np.stack([scene["w"] / 2 + zoom * seen[..., 0] / deep,
                         scene["h"] / 2 - zoom * seen[..., 1] / deep + scene["shift_y"] * scene["w"]], -1), deep
    return project


def axes(part):
    turn = np.radians(part["yaw"])
    return np.array([np.cos(turn), np.sin(turn), 0]), np.array([-np.sin(turn), np.cos(turn), 0]), np.array([0, 0, 1.0])


def across(image, spot, half):
    """Colour steps on a line across an edge, averaged along the edge."""
    c, k = np.arange(-half - 1, half + 1.01, 0.5)[:, None], np.arange(-ALONG, ALONG + 1, 1.5)
    x = spot["p"][0] + spot["n"][0] * c + spot["t"][0] * k
    y = spot["p"][1] + spot["n"][1] * c + spot["t"][1] * k
    return np.gradient(sample(image, x, y).mean(1), axis=0)


def spots(scene, frame, step=30):
    """Places on the edges of parts where our own frame really has a step of colour."""
    project, found, taken = projector(scene), [], []
    margin = HALF + 4
    for number, part in sorted(enumerate(scene["parts"]), key=lambda one: not one[1]["m"].startswith("metal")):
        metal = part["m"].startswith("metal")
        u, v, z = axes(part)
        middle, (x, y, h) = np.array(part["c"]), (side / 2 for side in part["s"])
        # Both ends of an edge and the way from it into the part.
        lines = [(middle + u * x * a + v * y * b - z * h, middle + u * x * a + v * y * b + z * h, u * -a) for a in (-1, 1) for b in (-1, 1)]
        lines += [(middle - u * x + v * y * b + z * h * c, middle + u * x + v * y * b + z * h * c, z * -c) for b in (-1, 1) for c in (-1, 1)]
        for line, (start, end, inward) in enumerate(lines):
            (a, b), (near, far) = project([start, end])
            if min(near, far) < 0.1:
                continue
            length = np.hypot(*(b - a))
            if length < 26:
                continue
            t = (b - a) / length
            n = np.array([-t[1], t[0]])
            for s in np.linspace(0, 1, max(1, int(length / step)) + 2)[1:-1]:
                there = start + (end - start) * (s * near / (s * near + (1 - s) * far))  # Even steps on the picture, not in space.
                p = project(there)[0]
                if not (margin < p[0] < scene["w"] - margin and margin < p[1] < scene["h"] - margin):
                    continue
                if any(np.hypot(*(p - q)) < 6 and abs(n @ r) > 0.97 for q, r in taken):
                    continue
                spot = {"p": p, "n": n, "t": t}
                steps = np.abs(across(frame, spot, 6)).sum(1)
                peak = steps[5:-5].max()
                if peak < (0.035 if metal else 0.045) or peak < (0.5 if metal else 0.9) * steps.max():
                    continue
                taken.append((p, n))
                step_mm = (project(there + inward * 0.001)[0] - p) @ n
                found.append({**spot, "edge": (number, line), "metal": metal, "mm": 1 / max(abs(step_mm), 1e-6), "inside": np.sign(step_mm)})
    return found


def likeness(a, b):
    a, b = a - a.mean(), b - b.mean()
    return float((a * b).sum() / (np.sqrt((a * a).sum() * (b * b).sum()) + 1e-9))


def curve(frame, picture, spot):
    """How well the picture fits at every shift: colour steps with their sign, and their bare strength."""
    raw, base = across(picture, spot, HALF + SEARCH), across(frame, spot, HALF)
    size = len(base)
    soft = np.exp(-np.linspace(-1, 1, size) ** 2 * 2)
    strength, wide = np.abs(base).sum(1) * soft, np.abs(raw).sum(1)
    signed = [likeness(base * soft[:, None], raw[i:i + size] * soft[:, None]) for i in range(len(SHIFTS))]
    plain = np.array([likeness(strength, wide[i:i + size] * soft) for i in range(len(SHIFTS))])
    return 0.5 * np.array(signed) + 0.5 * plain, plain


def measure(places, frame, picture):
    """Shift of every place across its edge, in points, and how sure it is."""
    curves = [curve(frame, picture, spot) for spot in places]
    shifts, sure = np.zeros(len(places)), np.zeros(len(places))
    for i, spot in enumerate(places):
        near = [j for j in range(max(0, i - 3), min(len(places), i + 4)) if places[j]["edge"] == spot["edge"]]
        weights = [(4 - abs(i - j)) / 4 for j in near]  # A profile is straight, neighbours on one edge move together.
        score = sum(k * curves[j][0] for j, k in zip(near, weights)) / sum(weights) - 0.006 * np.abs(SHIFTS)
        best = int(score.argmax())
        sure[i], own = score[best], np.full(len(SHIFTS), -9.0)
        own[max(0, best - 2):best + 3] = curves[i][1][max(0, best - 2):best + 3]
        if own.max() > 0.5:
            best = int(own.argmax())
        fine = 0.0
        if 0 < best < len(SHIFTS) - 1:
            a, b, c = curves[i][1][best - 1:best + 2]
            fine = float(np.clip(0.5 * (a - c) / (a - 2 * b + c - 1e-9), -1, 1))
        shifts[i] = SHIFTS[best] + fine * 0.5
    return shifts, sure


def whole(places, shifts, sure, scene):
    """The move of the whole picture (shift, zoom, slant) that explains the shifts. Outliers do not count."""
    use = np.flatnonzero(sure > SURE)
    if len(use) < 12:
        return None
    half = scene["w"] / 2
    p, n = np.array([places[i]["p"] for i in use]), np.array([places[i]["n"] for i in use])
    right, down = (p[:, 0] - half) / half, (p[:, 1] - scene["h"] / 2) / half
    table = np.stack([n[:, 0], n[:, 0] * right, n[:, 0] * down, n[:, 1], n[:, 1] * right, n[:, 1] * down], 1)
    keep, move = np.ones(len(use), bool), None
    for _ in range(4):
        move = np.linalg.lstsq(table[keep], shifts[use][keep], rcond=None)[0]
        rest = np.abs(table @ move - shifts[use])
        keep = rest < max(1.0, 2.5 * np.median(rest[keep]))
    return move


# ---------------------------------------------------------------- colour of the metal, bars that should not be there

def paint(places, image):
    """Colour of the metal: just inside the edges of the metal parts."""
    p = np.array([spot["p"] + spot["n"] * spot["inside"] * 3 for spot in places if spot["metal"]])
    return np.median(sample(image, p[:, 0], p[:, 1]), axis=0) if len(p) else None


def _unlike(image, colour, project, part, upright):
    """For each line across a pane: how far its colour is from the metal at the place where it differs most."""
    u, _, z = axes(part)
    middle, (x, _, h) = np.array(part["c"]), (side / 2 for side in part["s"])
    ends = project([middle - u * x, middle + u * x, middle - z * h, middle + z * h])[0]
    wide, high = np.hypot(*(ends[1] - ends[0])), np.hypot(*(ends[3] - ends[2]))
    if min(wide, high) < 40:
        return None
    fine, rough = (wide, high) if upright else (high, wide)
    end = 1 - 28 / fine  # Its own frame stands at the ends of a pane.
    a, b = np.meshgrid(np.linspace(-end, end, int(fine)), np.linspace(-0.93, 0.93, max(8, int(rough / 6))), indexing="ij")
    points = project(middle + ((a if upright else b) * x)[..., None] * u + ((b if upright else a) * h)[..., None] * z)[0]
    if not ((points > 2) & (points < np.array([image.shape[1], image.shape[0]]) - 3)).all(-1).mean() > 0.8:
        return None
    colours = sample(image, points[..., 0], points[..., 1])
    # A real bar goes from side to side, the edge of a table does not.
    return np.max([np.abs(np.median(some, axis=1) - colour).max(-1) for some in np.array_split(colours, 5, axis=1)], axis=0)


def invented(scene, frame, picture, ours, theirs):
    """Is there a line of metal across a pane that only the picture has? The larger, the surer."""
    project, worst = projector(scene), 0.0
    for part in scene["parts"]:
        for upright in (False, True) if part["m"].startswith("glass") else ():
            old, new = _unlike(frame, ours, project, part, upright), _unlike(picture, theirs, project, part, upright)
            if old is not None and new is not None:
                near = np.min([np.pad(old, 12, "edge")[k:k + len(old)] for k in range(25)], axis=0)
                worst = max(worst, float((near - new)[new < BAR].max(initial=0)))
    return worst


# ---------------------------------------------------------------- handles

def _wider(mask, times=1):
    for _ in range(times):
        mask = mask | np.roll(mask, 1, 0) | np.roll(mask, -1, 0) | np.roll(mask, 1, 1) | np.roll(mask, -1, 1)
    return mask


def _without(picture, mask):
    """The patch as if nothing stood at the mask: the colours around it flow in."""
    picture = picture.copy()
    picture[mask] = picture[_wider(mask, 2) & ~mask].mean(0)
    for _ in range(200):
        picture[mask] = ((np.roll(picture, 1, 0) + np.roll(picture, -1, 0) + np.roll(picture, 1, 1) + np.roll(picture, -1, 1)) / 4)[mask]
    return picture


def handles(scene, frame, picture):
    """How surely every handle, knob and towel bar stands where it should: 1 is just like ours, 0 is not there.

    Each one with its contrast on our frame. What a handle adds to its background is compared, not the background.
    """
    groups = []
    for a, b, radius in scene.get("rods", ()):
        a, b = np.array(a), np.array(b)
        near = [some for some in groups if any(np.hypot(*(one - other)[:2]) + abs((one - other)[2]) < 0.15
                                               for one in (a, b) for rod in some for other in rod[:2])]
        groups = [some for some in groups if not any(some is one for one in near)] + [sum(near, []) + [(a, b, radius)]]
    project, found, margin = projector(scene), [], 14
    y, x = np.mgrid[0:scene["h"], 0:scene["w"]]
    for some in groups:
        mask = np.zeros(frame.shape[:2], bool)
        for a, b, radius in some:
            (p, q), depth = project([a, b])
            if depth.min() < 0.1:
                continue
            half, way = max(1.0, radius * scene["lens"] / scene["sensor"] * scene["w"] / depth.min()), q - p
            t = np.clip(((x - p[0]) * way[0] + (y - p[1]) * way[1]) / max(way @ way, 1e-9), 0, 1)
            mask |= np.hypot(x - p[0] - t * way[0], y - p[1] - t * way[1]) < half + 1.2
        rows, cols = np.nonzero(mask)
        if not len(rows) or min(rows.min(), cols.min()) < margin + 5 or rows.max() > scene["h"] - margin - 6 or cols.max() > scene["w"] - margin - 6:
            continue
        top, end, left, right = rows.min() - margin, rows.max() + margin, cols.min() - margin, cols.max() + margin
        mask = mask[top:end, left:right]
        ours, around, best = frame[top:end, left:right], _wider(mask), 0.0
        ours = ours - _without(ours, mask)
        whole = (ours * ours)[around].sum()
        for down in range(-4, 5, 2):
            for aside in range(-4, 5, 2):
                theirs = picture[top + down:end + down, left + aside:right + aside]
                theirs = theirs - _without(theirs, mask)
                same = (ours * theirs)[around].sum() / np.sqrt(whole * max((theirs * theirs)[around].sum(), 0.15 * whole) + 1e-12)
                best = max(best, float(same))
        found.append((round(best, 2), round(float(np.abs(ours[mask]).mean()), 3)))
    return found


# ---------------------------------------------------------------- verdict

def judge(scene, frame, answer):
    """The verdict and, for a good picture, how to put it back in place."""
    width, height = scene["w"], scene["h"]
    frame = blur(frame, 0.8)
    soft = blur(answer, max(0.8, 0.5 * answer.shape[0] / height))
    places = spots(scene, frame)
    if len(places) < 20:
        return {"ok": False, "why": "too few edges to judge", "places": len(places)}, None
    shifts, sure = measure(places, frame, place(soft, width, height))
    move = whole(places, shifts, sure, scene)
    if move is None:
        return {"ok": False, "why": "the partition is not found", "places": len(places)}, None
    raw = np.abs(shifts[sure > SURE])
    straight = place(soft, width, height, move)
    shifts, sure = measure(places, frame, straight)
    good, mm = sure > SURE, np.array([spot["mm"] for spot in places])
    left = np.abs(shifts)
    edges = {}
    for i, spot in enumerate(places):
        edges.setdefault(spot["edge"], []).append(i)
    # The short edge of a frosted stripe is easily taken for its neighbour, metal is not.
    long = [np.array(some) for some in edges.values() if len(some) >= (3 if places[some[0]]["metal"] else 5)]
    flat = good & (mm < 15)  # A wall seen from its end says nothing about millimetres.
    ours, theirs = paint(places, frame), paint(places, straight)
    verdict = {
        "places": len(places), "found": round(float(good.mean()), 3),
        "before": round(float(np.percentile(raw, 95)), 2), "after": round(float(np.percentile(left[good], 95)), 2),
        "after_mm": round(float(np.percentile((left * mm)[flat], 95)), 1) if flat.any() else None,
        "edge": round(max((float(np.median(left[some])) for some in long), default=0.0), 2),
        "lost": sum(float(np.median(sure[some])) < 0.3 for some in long if places[some[0]]["metal"]),
        "picture": round(float(max(abs(move[0]) + abs(move[1]) + abs(move[2]), abs(move[3]) + abs(move[4]) + abs(move[5]))), 1),
        "invented": round(invented(scene, frame, straight, ours, theirs), 3) if ours is not None else 0.0,
        "colour": round(float(np.abs(theirs - ours).max()), 3) if ours is not None else 0.0,
        "handles": handles(scene, frame, straight),
    }
    why = [name for name, bad in (
        ("the picture is shifted", verdict["picture"] > PICTURE_MOVED), ("edges are not found", verdict["found"] < FOUND),
        ("edges have moved", verdict["after"] > MOVED), ("a part has moved", verdict["edge"] > EDGE_MOVED),
        ("a part is lost", verdict["lost"] > 0), ("a new bar", verdict["invented"] > INVENTED),
        ("a handle is lost", any(sure < (HANDLE if contrast > 0.06 else HANDLE / 2) for sure, contrast in verdict["handles"] if contrast > 0.03)),
        ("another colour of the metal", verdict["colour"] > COLOUR)) if bad]
    return {"ok": not why, "why": ", ".join(why), **verdict}, move


# ---------------------------------------------------------------- inside Blender

def _read(path):
    import bpy

    image = bpy.data.images.load(str(path))
    width, height = image.size
    values = np.empty(width * height * image.channels, np.float32)
    image.pixels.foreach_get(values)
    return values.reshape(height, width, image.channels)[::-1, :, :3].astype(float)


def _write(path, picture):
    import bpy

    height, width = picture.shape[:2]
    image = bpy.data.images.new("out", width, height, alpha=False)
    values = np.ones((height, width, 4), np.float32)
    values[..., :3] = np.clip(picture, 0, 1)
    image.pixels.foreach_set(values[::-1].ravel())
    image.filepath_raw, image.file_format = str(path), "PNG"
    image.save()


def prepare(job, frame, wide, edges):
    """The camera and the parts exactly as scene.py builds them, taken from the scene itself."""
    import runpy

    picture = _read(frame)
    _write(wide, widen(picture))
    sys.argv = [sys.argv[0], "--", job, str(Path(edges).with_suffix(".tiny.png")), "40", "1"]
    made = runpy.run_path(str(Path(__file__).resolve().parent / "scene.py"))
    eye = made["SCENE"].camera
    made["bpy"].context.view_layer.update()
    Path(edges).write_text(json.dumps({
        "w": picture.shape[1], "h": picture.shape[0], "camera": [list(row) for row in eye.matrix_world], "lens": eye.data.lens,
        "sensor": eye.data.sensor_width, "shift_y": eye.data.shift_y,
        "rods": [[list(p["a"]), list(p["b"]), p["r"]] for p in made["P"]["parts"] if p["k"] == "rod" and p["m"] == "metal"],
        "parts": [{"m": p["m"], "c": list(p["c"]), "s": list(p["s"]), "yaw": p["yaw"]} for p in made["P"]["parts"] if p["k"] == "box"],
    }), encoding="utf-8")


def compare(edges, frame, answer, out, verdict):
    scene, picture = json.loads(Path(edges).read_text(encoding="utf-8")), _read(answer)
    try:
        result, move = judge(scene, _read(frame), picture)
    except ValueError as exc:
        result, move = {"ok": False, "why": str(exc)}, None
    if result["ok"]:
        scale = min(1.5, max(1.0, picture.shape[0] / scene["h"]))
        _write(out, place(picture, scene["w"], scene["h"], move, scale, nearer(scene["w"], scene["h"], move)))
    Path(verdict).write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__" and "--" in sys.argv:
    what, *names = sys.argv[sys.argv.index("--") + 1:]
    {"prepare": prepare, "judge": compare}[what](*names)
