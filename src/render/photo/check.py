"""Is the partition on a repainted picture still the one from our own frame?

agy or Codex turns the finished frame into a photograph. A partition is made to measure, so the photograph is only used
when every profile and glass edge stands where it stood. This file finds the edges from the exact parts of the order,
measures how far each of them moved, puts a slightly shifted picture back and refuses a picture with a lost, moved or
invented part.

Runs inside Blender, which brings numpy and reads pictures. Nothing else has to be installed:
    blender -b --factory-startup -P check.py -- prepare job.json frame.png wide.png [closed.png closed_wide.png] edges.json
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
PICTURE_MOVED = 32.0  # Codex likes to come a few percent closer. That alone is no fault, the picture goes back to its place.
BENT = 8.0            # But its sides stay parallel and as long as they were. Good: up to 4.1.
AGAIN = 4             # So often the place of the picture is measured. The first time finds a large move only roughly.
FOUND = 0.88
BAR = 0.13            # So close to the colour of the metal a line across a whole pane is a bar.
INVENTED = 0.30       # So much further from it the same place is on our own frame.
HANDLE = 0.62         # So much of a handle has to be there. Good pictures had 0.70 and more, erased and lost handles up to 0.54.
KNOB = 0.022, 0.030   # Only the disc of a knob is so thick, in metres: the rollers of a rail are thinner or thicker.
STEP, STEPS = 0.35, 0.30  # So much of its step of colour an edge of metal keeps, and all edges of a part together. Good: from 0.47.
FILL, OTHER = 0.08, 0.20  # So far the middle of a part may be from its metal without a step, and in any case. Good: up to 0.15.
RIBS = 0.0018         # Fluted glass is above it, clear glass below: 0.0028 and more against 0.0009 and less.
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
            for s in np.linspace(0, 1, max(3 if metal else 1, int(length / step)) + 2)[1:-1]:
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
                half = min(30.0, max(1.5, part["s"][0 if line < 4 else 2] * 500 * abs(step_mm)))  # From the edge to the middle of the part.
                found.append({**spot, "edge": (number, line), "metal": metal, "mm": 1 / max(abs(step_mm), 1e-6), "inside": np.sign(step_mm),
                              "half": half})
    return found


def likeness(ours, theirs):
    """For every shift: 1 is the same step of colour. One much weaker than ours is not it, noise has any shape one looks for."""
    a, b = (ours - ours.mean()).ravel(), theirs.reshape(len(theirs), -1)
    b = b - b.mean(1, keepdims=True)
    strength = (a * a).sum()
    return b @ a / (np.sqrt(strength * np.maximum((b * b).sum(1), 0.1 * strength)) + 1e-9)


def curve(frame, picture, spot):
    """How well the picture fits at every shift: colour steps with their sign, and their bare strength."""
    raw, base = across(picture, spot, HALF + SEARCH), across(frame, spot, HALF)
    size = len(base)
    soft = np.exp(-np.linspace(-1, 1, size) ** 2 * 2)
    strength, wide = np.abs(base).sum(1) * soft, np.abs(raw).sum(1)
    at = np.arange(len(SHIFTS))[:, None] + np.arange(size)
    plain = likeness(strength, wide[at] * soft)
    return 0.5 * likeness(base * soft[:, None], raw[at] * soft[:, None]) + 0.5 * plain, plain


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


def together(first, then, half):
    """One move instead of two: ``then`` was measured on the picture that ``first`` had put back."""
    a, b = (np.array(one, float).reshape(2, 3) for one in (first, then))
    sides = a[:, 1:] @ b / half
    return (a + b + sides).ravel()


def settle(places, frame, soft, scene):
    """The move that puts the picture back, and how far every place was off before it."""
    width, height, move, raw = scene["w"], scene["h"], np.zeros(6), None
    for _ in range(AGAIN):
        shifts, sure = measure(places, frame, place(soft, width, height, move))
        step = whole(places, shifts, sure, scene)
        if raw is None:
            if step is None:
                return None, None
            raw = np.abs(shifts[sure > SURE])
        if step is None or np.abs(step).sum() < 0.3:
            break
        move = together(move, step, width / 2)
    return move, raw


# ---------------------------------------------------------------- colour of the metal, bars that should not be there

def paint(places, image):
    """Colour of the metal: just inside the edges of the metal parts. A profile of a shower is three points wide: there it is the
    middle, further in is its other edge and then the glass.
    """
    p = np.array([spot["p"] + spot["n"] * spot["inside"] * min(3, spot["half"]) for spot in places if spot["metal"]])
    return np.median(sample(image, p[:, 0], p[:, 1]), axis=0) if len(p) else None


def gone(places, frame, picture, ours, theirs):
    """How many edges and parts have no metal there. An erased profile often has a wall or a rail close by that looks like its edge."""
    edges, parts, count = {}, {}, 0
    for spot in places:
        if spot["metal"]:
            edges.setdefault(spot["edge"], []).append(spot)
    for (part, _), some in edges.items():
        p, t, into = (np.array(one) for one in zip(*((spot["p"], spot["t"], spot["n"] * spot["inside"]) for spot in some)))
        half = np.array([[spot["half"]] for spot in some])

        def pair(image, shift):
            """Colour in the middle of the part and just beside it."""
            lines = [p + into * (away + shift) + t * np.arange(-6, 7, 3)[:, None, None] for away in (half, -5)]
            return [sample(image, line[..., 0], line[..., 1]).mean(0) for line in lines]

        inside, beside = pair(frame, 0)
        step, far, kept = inside - beside, [], []
        for shift in range(-3, 4):  # A profile a little off its place is not a lost one.
            middle, by = pair(picture, shift)
            far.append(np.abs((middle - theirs) - (inside - ours)).max(-1))
            kept.append(((middle - by) * step).sum(-1) / ((step * step).sum(-1) + 1e-6))
        other, still = np.median(np.min(far, axis=0)), np.median(np.max(kept, axis=0))
        parts.setdefault(part, []).extend([np.clip(still, -1, 1.5)] * len(some))
        count += bool(len(some) > 1 and (other > OTHER or (other > FILL and still < STEP)))
    return count + sum(len(some) > 1 and float(np.mean(some)) < STEPS for some in parts.values())


def ribs(scene, part, image):
    """How strong the upright ribs of a fluted pane are. A few joints of furniture behind clear glass do not count."""
    project, (u, _, z) = projector(scene), axes(part)
    middle, (x, _, h) = np.array(part["c"]), (side / 2 for side in part["s"])
    ends = project([middle - u * x, middle + u * x, middle - z * h, middle + z * h])[0]
    wide, high = np.hypot(*(ends[1] - ends[0])), np.hypot(*(ends[3] - ends[2]))
    if min(wide, high) < 60:
        return 0.0
    a, b = np.meshgrid(np.linspace(-1, 1, int(wide * 2)) * (1 - 24 / wide), np.linspace(-0.94, 0.94, int(high / 15) * 10), indexing="ij")
    points = project(middle + (a * x)[..., None] * u + (b * h)[..., None] * z)[0]
    lines = sample(image, points[..., 0], points[..., 1]).mean(-1).reshape(len(a), -1, 10).mean(-1)
    padded = np.pad(lines, ((8, 8), (0, 0)), "edge")
    return float(np.median(np.abs(lines - np.mean([padded[k:k + len(lines)] for k in range(17)], axis=0))))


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

def _window(picture, start, along, aside, lengths, widths, shift=(0, 0)):
    points = start + lengths[:, None, None] * along + widths[None, :, None] * aside + np.array(shift, float)
    return sample(picture, points[..., 0], points[..., 1])


def _added(seen, ends=(0, 1)):
    """What a handle adds to the lines that run on above and below it: the post it is mounted on takes no part."""
    share = np.linspace(*ends, len(seen))[:, None, None]
    return (seen - seen[:5].mean(0) * (1 - share) - seen[-5:].mean(0) * share)[5:-5]


def handles(scene, frame, picture, metal=None):
    """How much of every handle, knob and towel bar is still in its place: about 1 is all of it, below a half it is gone.

    Each one with its contrast on our frame.
    """
    groups = []
    for a, b, radius in scene.get("rods", ()):
        a, b = np.array(a), np.array(b)
        near = [some for some in groups if any(np.abs(one - other).sum() < 0.15 for one in (a, b) for rod in some for other in rod[:2])]
        groups = [some for some in groups if not any(some is one for one in near)] + [sum(near, []) + [(a, b, radius)]]
    project, found = projector(scene), []
    for some in groups:
        knob = any(KNOB[0] < rod[2] < KNOB[1] for rod in some)
        if knob:  # Its rods point at the viewer: what is seen of it is a disc, as high as it is wide.
            middle = np.mean([end for rod in some for end in rod[:2]], axis=0)
            up = np.array([0, 0, max(rod[2] for rod in some)])
            some = [(middle - up, middle + up, 0.0)] + some
        ends, depth = project(np.array(some[0][:2] if knob else max(some, key=lambda rod: np.linalg.norm(rod[0] - rod[1]))[:2]))
        all_ends, depths = project(np.array([rod[:2] for rod in some]).reshape(-1, 3))
        size = np.hypot(*(ends[1] - ends[0]))
        if min(depth.min(), depths.min()) < 0.1 or size < (6 if knob else 12):
            continue
        along = (ends[1] - ends[0]) / size
        aside = np.array([-along[1], along[0]])
        if knob:
            all_ends = np.concatenate([all_ends - aside * size / 2, all_ends + aside * size / 2])
        far, side = (all_ends - ends[0]) @ along, (all_ends - ends[0]) @ aside
        lengths, widths = np.arange(far.min() - 9, far.max() + 10), np.arange(side.min() - 6, side.max() + 7)
        corners = np.array([ends[0] + x * along + y * aside for x in (lengths[0], lengths[-1]) for y in (widths[0], widths[-1])])
        if corners.min() < 6 or (corners > np.array([scene["w"], scene["h"]]) - 7).any():
            continue
        seen, clean = _window(frame, ends[0], along, aside, lengths, widths), (0, 1)
        if metal is not None:
            # A towel bar ends close to the edge of its door. When the door is closed, the profile there may cross one end of the window
            # and would colour all of it, with or without the bar. Then the other end alone says what is behind.
            first, last = ((np.abs(end - metal).max(-1) < BAR).mean(1).max() > 0.5 for end in (seen[:5], seen[-5:]))
            clean = (int(first), int(not last)) if first != last else clean
        ours, best = _added(seen, clean), (-1.0, 0.0)
        whole = (ours * ours).sum() + 1e-9
        for down in range(-5, 6):
            for right in range(-5, 6):
                theirs = _added(_window(picture, ends[0], along, aside, lengths, widths, (right, down)), clean)
                both = (ours * theirs).sum()
                best = max(best, (float(both / np.sqrt(whole * max((theirs * theirs).sum(), 0.15 * whole))), float(both / whole)))
        found.append((round(best[1], 2), round(float(np.abs(ours).mean()), 3)))
    return found


# ---------------------------------------------------------------- verdict

def judge(scene, frame, answer):
    """The verdict and, for a good picture, how to put it back in place."""
    width, height = scene["w"], scene["h"]
    sharp, frame = frame, blur(frame, 0.8)
    soft = blur(answer, max(0.8, 0.5 * answer.shape[0] / height))
    places = spots(scene, frame)
    if len(places) < 20:
        return {"ok": False, "why": "too few edges to judge", "places": len(places)}, None
    move, raw = settle(places, frame, soft, scene)
    if move is None:
        return {"ok": False, "why": "the partition is not found", "places": len(places)}, None
    straight = place(soft, width, height, move)
    shifts, sure = measure(places, frame, straight)
    good, mm = sure > SURE, np.array([spot["mm"] for spot in places])
    if not good.any():  # A few chance likenesses had sent the picture far away.
        return {"ok": False, "why": "the partition is not found", "places": len(places)}, None
    left = np.abs(shifts)
    edges = {}
    for i, spot in enumerate(places):
        edges.setdefault(spot["edge"], []).append(i)
    # The short edge of a frosted stripe is easily taken for its neighbour, metal is not.
    long = [np.array(some) for some in edges.values() if len(some) >= (3 if places[some[0]]["metal"] else 5)]
    flat = good & (mm < 15)  # A wall seen from its end says nothing about millimetres.
    ours, theirs = paint(places, frame), paint(places, straight)
    fluted = [part for part in scene["parts"] if part["m"] == "glass:fluted" and ribs(scene, part, sharp) > RIBS]
    fine = place(answer, width, height, move) if fluted else None
    verdict = {
        "places": len(places), "found": round(float(good.mean()), 3),
        "before": round(float(np.percentile(raw, 95)), 2), "after": round(float(np.percentile(left[good], 95)), 2),
        "after_mm": round(float(np.percentile((left * mm)[flat], 95)), 1) if flat.any() else None,
        "edge": round(max((float(np.median(left[some])) for some in long), default=0.0), 2),
        "lost": sum(float(np.median(sure[some])) < 0.3 for some in long if places[some[0]]["metal"]),
        "gone": gone(places, frame, straight, ours, theirs) if ours is not None else 0,
        "picture": round(float(max(abs(move[0]) + abs(move[1]) + abs(move[2]), abs(move[3]) + abs(move[4]) + abs(move[5]))), 1),
        "bent": round(float(np.hypot(move[1] - move[5], move[2] + move[4]) / 2), 1),
        "invented": round(invented(scene, frame, straight, ours, theirs), 3) if ours is not None else 0.0,
        "colour": round(float(np.abs(theirs - ours).max()), 3) if ours is not None else 0.0,
        "handles": handles(scene, frame, straight, ours),
        "ribs": min((round(ribs(scene, part, fine), 4) for part in fluted), default=None),
    }
    why = [name for name, bad in (
        ("the picture is shifted", verdict["picture"] > PICTURE_MOVED or verdict["bent"] > BENT), ("edges are not found", verdict["found"] < FOUND),
        ("edges have moved", verdict["after"] > MOVED), ("a part has moved", verdict["edge"] > EDGE_MOVED),
        ("a part is lost", verdict["lost"] > 0),
        ("no metal where a part stands", verdict["gone"] > 0), ("a new bar", verdict["invented"] > INVENTED),
        ("a handle is lost", any(there < HANDLE for there, contrast in verdict["handles"] if contrast > 0.03)),
        ("fluted glass became clear", verdict["ribs"] is not None and verdict["ribs"] < RIBS),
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


def prepare(job, frame, wide, *more):
    """The camera and the parts exactly as scene.py builds them, taken from the scene itself. ``more``: the photograph of the closed
    door and its wide copy, if there is one, and the file for the edges.
    """
    import runpy

    picture, (*closed, edges) = _read(frame), more
    _write(wide, widen(picture))
    if closed:
        _write(closed[1], widen(_read(closed[0])))
    sys.argv = [sys.argv[0], "--", job, str(Path(edges).with_suffix(".tiny.png")), "40", "1"]
    made = runpy.run_path(str(Path(__file__).resolve().parent / "scene.py"))
    eye, details = made["SCENE"].camera, made["JOB"]["details"]

    def surface(name):
        kind, _, code = name.partition(":")
        return "glass:" + made["look_of"](details, "glass", code or made["P"]["glass"]) if kind == "glass" else name

    made["bpy"].context.view_layer.update()
    Path(edges).write_text(json.dumps({
        "w": picture.shape[1], "h": picture.shape[0], "camera": [list(row) for row in eye.matrix_world], "lens": eye.data.lens,
        "sensor": eye.data.sensor_width, "shift_y": eye.data.shift_y,
        "rods": [[list(p["a"]), list(p["b"]), p["r"]] for p in made["P"]["parts"] if p["k"] == "rod" and p["m"] == "metal"],
        "parts": [{"m": surface(p["m"]), "c": list(p["c"]), "s": list(p["s"]), "yaw": p["yaw"]}
                  for p in made["P"]["parts"] if p["k"] == "box"],
    }), encoding="utf-8")


def compare(edges, frame, answer, out, verdict):
    scene, picture = json.loads(Path(edges).read_text(encoding="utf-8")), _read(answer)
    try:
        result, move = judge(scene, _read(frame), picture)
    except Exception as exc:  # Whatever the picture did to the numbers, it is not one to send, and the next painter may try.
        result, move = {"ok": False, "why": f"{type(exc).__name__}: {exc}"}, None
    if result["ok"]:
        scale = min(1.5, max(1.0, picture.shape[0] / scene["h"]))
        _write(out, place(picture, scene["w"], scene["h"], move, scale, nearer(scene["w"], scene["h"], move)))
    Path(verdict).write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__" and "--" in sys.argv:
    what, *names = sys.argv[sys.argv.index("--") + 1:]
    {"prepare": prepare, "judge": compare}[what](*names)
