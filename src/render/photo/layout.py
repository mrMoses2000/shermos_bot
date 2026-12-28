"""Turn order parameters into parts with exact sizes. Standard library only.

Metres, Z up. The front wall runs along X at y=0, the viewer stands at y<0. Glass walls follow
each other counter-clockwise when seen from above, so every wall's normal looks outwards.
The same parts feed the quick picture and the Blender scene.
"""
from __future__ import annotations

from itertools import groupby
from math import atan2, ceil, cos, degrees, hypot, radians, sin

GLASS, SEAL = 0.008, 0.012
LEAVES = {f"sliding_{n}": n for n in range(2, 7)}
PENTAGON = "Пятиугольная"
# How the surface looks. The owner chooses it for every glass and colour, see `look_of`.
GLASS_LOOKS, FRAME_LOOKS = ("clear", "fluted", "matte"), ("matte", "gloss", "metal")
_LOOKS = {"glass_4": "fluted", "frame_2": "gloss", "frame_3": "metal", "frame_4": "metal", "frame_5": "metal"}


def look_of(details: dict, kind: str, code) -> str:
    """Surface of a glass or a profile colour. Orders from before the choice have none and keep the look of the first catalogue."""
    key = f"{kind}_{code}"
    return (details.get("looks") or {}).get(key) or _LOOKS.get(key) or ("clear" if kind == "glass" else "matte")


def product(details: dict) -> tuple[str, str]:
    """(place, system) of an order. Old orders have neither and stay framed room partitions."""
    place = details.get("place") or "room"
    system = details.get("system") or ("framed" if place == "room" else "frameless")
    return place, "frameless" if place == "bathroom" or details.get("shape") == PENTAGON else system


def door_leaves(details: dict) -> int:
    """How many hinged leaves the door has. A cut corner and a bath screen have room for one."""
    double = (str(details.get("door_leaves") or 1) == "2" and details.get("partition_type") == "swing"
              and details.get("shape") != PENTAGON and not details.get("on_bath"))
    return 2 if double else 1


def one_hinged_leaf(details: dict) -> bool:
    """A hinged door whose handle may be at its left or its right edge, with the hinges at the other one. The client says where.

    Two leaves meet at their handles, and in a shower the place of the door decides, see `door_at`.
    """
    return details.get("partition_type") == "swing" and door_leaves(details) == 1 and product(details)[0] != "bathroom" and (
        details.get("shape") != PENTAGON)


def door_walls(details: dict) -> tuple[int, int, int]:
    """Numbers of the wall with the door, the front wall and the last wall, counted along the glass from the left."""
    shape = details.get("shape")
    last = {"Г-образная": 1, "П-образная": 2, PENTAGON: 2}.get(shape, 0)
    main = front = 1 if last == 2 or (last and details.get("shape_side") == "left") else 0
    named = details.get("door_wall") or details.get("handle_wall")
    if shape != PENTAGON and last and named in ("side", "left", "right"):
        main = min({"side": 1 - main, "left": 0, "right": 2}[named], last)
    return main, front, last


def more_doors(details: dict) -> list[int]:
    """Numbers of the other walls that have a hinged door too, besides the one of `door_walls`."""
    main, front, last = door_walls(details)
    if details.get("partition_type") != "swing" or not last or details.get("shape") == PENTAGON or product(details)[0] == "bathroom":
        return []
    numbers = {"front": front, "side": min(1 - front, last), "left": 0, "right": last}
    return sorted({numbers[name] for name in details.get("more_doors") or [] if name in numbers} - {main})


def on_wall(details: dict) -> bool:
    """Sliding leaves that run in front of the wall on both sides of the opening, not inside it."""
    return (details.get("slide_on_wall") is True and str(details.get("partition_type")).startswith("sliding")
            and (details.get("shape") or "Прямая") == "Прямая" and product(details)[0] != "bathroom")


def opens(details: dict) -> bool:
    """Whether the partition has a door. Then it is drawn twice: closed and open, see `view` in `build`."""
    return str(details.get("partition_type") or "fixed") != "fixed" and not details.get("plan")


def is_another_wall(before: dict, after: dict) -> bool:
    """Whether the door has moved to another wall, or the shape has other walls."""
    return before.get("shape") != after.get("shape") or door_walls(before)[0] != door_walls(after)[0]


def usual_end(index: int, last: int) -> str:
    """The end of a wall, seen from outside, where the door is: at the glass corner. The fixed pane stands at the room wall."""
    return "left" if index and index == last else "right"


def door_on_left(details: dict, index: int, last: int) -> bool:
    """`door_at` of the order: "corner" is the usual end, "wall" the other one, "left" and "right" are said as they are."""
    asked, end = details.get("door_at"), usual_end(index, last)
    if asked in ("left", "right"):
        end = asked
    elif asked == "wall" and index in (0, last) and last:
        end = "left" if end == "right" else "right"
    return end == "left"


def free_screen(details: dict) -> bool:
    """One glass with a free end in a bathroom: a walk-in screen or a short leaf on a bath. There is no wall behind that end."""
    kind = details.get("partition_type") or "fixed"
    return (details.get("shape") or "Прямая") == "Прямая" and product(details)[0] == "bathroom" and (
        kind == "fixed" or (bool(details.get("on_bath")) and kind == "swing" and _number(details, "width_a") < 1.3))


def shower_door(length: float, width: float | None = None, beside: bool = False) -> float:
    """Width of a single hinged door in a wall. Without room for a fixed pane it takes the whole wall.

    `beside`: the client has named the place of the pane, so a short wall gets one too.
    """
    door = width or (length if length <= 0.85 and not beside else min(0.70, max(0.60, length * 0.55)))
    return length if length - door <= 0.08 else door


def pane_beside_door(details: dict) -> bool:
    """Whether the picture of a shower shows a fixed pane in the wall with the door."""
    if details.get("partition_type") != "swing":
        return True
    main, front, _ = door_walls(details)
    a, b, c = (_number(details, key) for key in ("width_a", "width_b", "width_c"))
    b = b or a
    length = a if main == front else (c or b) if main == 2 else b
    return shower_door(length, _number(details, "door_width"), bool(details.get("door_at"))) < length


def draws_from_layout(details: dict) -> bool:
    """The older catalogue renderer knows framed walls and up to four straight sliding leaves. The rest is drawn from here."""
    kind, shape = details.get("partition_type") or "", details.get("shape")
    return (product(details)[1] == "frameless" or kind == "swing" or on_wall(details) or LEAVES.get(kind, 0) > 4
            or (kind.startswith("sliding") and shape not in (None, "Прямая")))


def has_custom_grid(details: dict) -> bool:
    return any(details.get(k) for k in ("mullion_positions", "vertical_mullions", "horizontal_mullions"))


class Wall:
    """Local frame: u along the wall, z up, n towards the outside."""

    def __init__(self, parts, x, y, yaw, length=0.0):
        self.parts, self.x, self.y, self.yaw, self.length = parts, x, y, yaw, length
        self.cos, self.sin = cos(radians(yaw)), sin(radians(yaw))

    def at(self, u, n, z):
        return [round(self.x + u * self.cos + n * self.sin, 5),
                round(self.y + u * self.sin - n * self.cos, 5), round(z, 5)]

    def box(self, material, u0, u1, z0, z1, n=0.0, depth=0.02, **extra):
        self.parts.append({"k": "box", "m": material, "c": self.at((u0 + u1) / 2, n, (z0 + z1) / 2),
                           "s": [round(abs(u1 - u0), 5), depth, round(abs(z1 - z0), 5)],
                           "yaw": round(self.yaw, 3), **extra})

    def rod(self, material, start, end, radius):
        self.parts.append({"k": "rod", "m": material, "a": self.at(*start), "b": self.at(*end), "r": radius})

    def turned(self, u, angle):
        x, y, _ = self.at(u, 0, 0)
        return Wall(self.parts, x, y, self.yaw + angle, self.length)

    def glass(self, u0, u1, z0, z1, zones, n=0.0):
        self.box("glass", u0, u1, z0, z1, n, GLASS)
        for low, high in zones:
            a, b = max(low, z0), min(high, z1)
            if b - a > 0.004:
                self.box("matte", u0, u1, a, b, n - GLASS / 2 - 0.0006, 0.0008)


def matting_of(details: dict) -> tuple[str | None, str | None]:
    """Matting and its style as they are drawn. A glass that is matte itself is frosted all over, whatever was ordered besides."""
    if look_of(details, "glass", details.get("glass_type") or "1") == "matte":
        return "matting_solid", None
    return details.get("matting"), details.get("matting_style")


def matte_zones(matting: str | None, style: str | None, z0: float, z1: float) -> list[tuple[float, float]]:
    """Frosted areas as real jobs have them: whole pane, band, band that fades in lines, three clear stripes."""
    height = z1 - z0
    if matting == "matting_solid":
        return [(z0, z1)]
    if matting != "matting_stripes":
        return []
    if style == "band":
        return [(z0 + height * 0.22, z0 + height * 0.80)]
    if style == "lines":
        gap, edges = height * 0.028, [z0 + height * k for k in (0.30, 0.54, 0.78)]
        return list(zip([z0, *(e + gap for e in edges)], [*edges, z1]))
    low, high = z0 + height * 0.27, z0 + height * 0.73
    zones, below, above, unit = [(low, high)], low, high, height / 1.95
    for thick, gap in ((0.052, 0.018), (0.038, 0.028), (0.025, 0.036), (0.014, 0.042)):
        thick, gap = thick * unit, gap * unit
        zones += [(below - gap - thick, below - gap), (above + gap, above + gap + thick)]
        below, above = below - gap - thick, above + gap + thick
    return zones


def _knob(wall, u, z, n):
    for sign in (-1, 1):
        wall.rod("metal", (u, n + sign * 0.004, z), (u, n + sign * 0.028, z), 0.012)
        wall.rod("metal", (u, n + sign * 0.026, z), (u, n + sign * 0.036, z), 0.024)


def _pull(wall, u, z0, z1, n, radius=0.009, stand=0.045):
    for sign in (-1, 1):
        wall.rod("metal", (u, n + sign * stand, z0), (u, n + sign * stand, z1), radius)
        for z in (z0 + 0.03, z1 - 0.03):
            wall.rod("metal", (u, n, z), (u, n + sign * stand, z), radius * 0.8)


def _offset_pull(leaf, way, width, top):
    """The bar of a hinged door in a profile. Its posts stand on the profile and carry it over the glass: a black bar in front of
    a black profile is not seen on a closed door, and the client says that there is no handle.
    """
    post, bar, high = way * (width - 0.034), way * (width - 0.068), min(1.22, top - 0.12)
    for sign in (-1, 1):
        leaf.rod("metal", (bar, sign * 0.05, high - 0.36), (bar, sign * 0.05, high), 0.009)
        for z in (high - 0.30, high - 0.06):
            leaf.rod("metal", (post, 0, z), (bar, sign * 0.05, z), 0.007)


def _towel_handle(wall, u, side, z, n):
    """The usual shower handle: a vertical grip inside, a towel bar outside. The lower bolt holds both."""
    inside, outside, across, upper = n - 0.05, n + 0.05, u + side * 0.38, z + 0.22
    wall.rod("metal", (u, inside, z - 0.009), (u, inside, upper + 0.009), 0.009)
    wall.rod("metal", (u - side * 0.009, outside, z), (across + side * 0.009, outside, z), 0.009)
    wall.rod("metal", (u, inside, z), (u, outside, z), 0.008)
    wall.rod("metal", (u, inside, upper), (u, n, upper), 0.008)
    wall.rod("metal", (across, n, z), (across, outside, z), 0.008)
    # A bolt that carries a bar on one side ends in a small cap on the other side of the glass.
    wall.rod("metal", (u, n, upper), (u, n + 0.010, upper), 0.013)
    wall.rod("metal", (across, n - 0.010, z), (across, n, z), 0.013)


def _clamps(wall, u, z0, z1, side):
    for z in (z0 + 0.28, z1 - 0.28):
        wall.box("metal", u, u + side * 0.045, z - 0.024, z + 0.024, 0, 0.026)


def _fixed_pane(wall, u0, u1, z0, z1, zones, at_wall=(False, False), n=0.0):
    wall.glass(u0, u1, z0, z1, zones, n)
    wall.box("metal", u0, u1, z0 - 0.002, z0 + 0.012, n, 0.016)
    for u, side, touching in ((u0, 1, at_wall[0]), (u1, -1, at_wall[1])):
        wall.box("metal", u, u + side * 0.009, z0, z1, n, 0.014)
        if touching:
            _clamps(wall, u, z0, z1, side)


def _sliding(wall, z0, z1, zones, count, at_wall, handle, door_left=False, meets=False, inside=False, opened=False):
    """Fixed panes in the plane of the wall, doors hang on a straight rail beside them.

    `inside`: the rail and the doors are behind the fixed panes, as in every real shower, so water runs off into the tray.
    `door_left`: of two panes the left one is the door. `meets`: it meets the door of the next wall at the glass corner.
    `opened`: the doors stand over the fixed panes, only the strip with the knob stays free.
    """
    length, lap, rail, way = wall.length, 0.045, z1 - 0.10, -1 if inside else 1
    hang, bottom, top = way * 0.046, z0 + 0.012, z1 - (0.002 if inside else 0.035)
    if count == 2:
        middle = length / 2
        panes = [(0, middle + lap / 2, "fixed"), (middle - lap / 2, length, "door")]
        if door_left:
            panes = [(0, middle + lap / 2, "door"), (middle - lap / 2, length, "fixed")]
    else:
        # The door is in the middle, of an even number of leaves two doors meet there. The panes beside it stand still.
        side, each = length * {3: 0.31, 4: 0.26, 5: 0.19, 6: 0.16}[count], (count - 1) // 2
        edge = side * each
        doors = [(edge - lap, length - edge + lap)] if count % 2 else [(edge - lap, length / 2 - 0.003), (length / 2 + 0.003, length - edge + lap)]
        panes = [*((side * i + 0.003 * (i > 0), side * (i + 1), "fixed") for i in range(each)), *((*door, "door") for door in doors),
                 *((length - side * (i + 1), length - side * i - 0.003 * (i > 0), "fixed") for i in reversed(range(each)))]
    # Behind the glass everything ends before the pane of the next wall. Outside there is nothing to run into.
    corners = [inside and not touching for touching in at_wall]
    low, high = (0.024 if meets else 0.008) * corners[0], length - (0.024 if meets else 0.008) * corners[1]
    wall.box("metal", low, high, rail - 0.015, rail + 0.015, way * 0.024, 0.010)
    if not inside:
        wall.box("metal", 0, length, z0 - 0.012, z0, 0.022, 0.060)
    for u, side, touching, corner in ((low, 1, at_wall[0], corners[0]), (high, -1, at_wall[1], corners[1])):
        if touching or (corner and not meets):
            wall.box("metal", u, u + side * 0.045, rail - 0.026, rail + 0.026, way * 0.020, 0.034)
    if meets and corners[1]:  # One joint holds the rails of both walls.
        wall.box("metal", high - 0.022, high + 0.022, rail - 0.024, rail + 0.024, way * 0.024, 0.044)
    for index, (u0, u1, kind) in enumerate(panes):
        if kind == "fixed":
            touching = (u0 == 0 and at_wall[0], u1 == length and at_wall[1])
            _fixed_pane(wall, u0, u1, z0, z1, zones, touching)
            for u in (u0 + 0.10, u1 - 0.10):
                wall.rod("metal", (u, way * -0.012, rail), (u, way * 0.030, rail), 0.013)
            continue
        gripped_left = (count == 2 and door_left) or (count > 2 and u0 > length / 2)
        edge = u1 if gripped_left else u0  # Here the door goes behind the fixed pane.
        # Two doors meet beside the glass corner: a little outside of it, or a little inside.
        if meets and door_left:
            u0 -= hang - 0.006
        elif meets:
            u1 += hang - 0.006
        elif corners[0] and u0 == 0:
            u0 += 0.012
        elif corners[1] and u1 == length:
            u1 -= 0.012
        if opened:
            rest = 0.10 if handle else 0.02
            # A door wider than the fixed pane stops at the end of the wall.
            by = min(panes[index + 1][0] - rest - u0, high - 0.015 - u1) if gripped_left else max(panes[index - 1][1] + rest - u1, low + 0.015 - u0)
            u0, u1 = u0 + by, u1 + by
        wall.glass(u0, u1, bottom, top, zones, hang)
        for u, side in ((u0, 1), (u1, -1)):
            wall.box("metal", u, u + side * 0.012, bottom, top, hang, 0.014)
        if inside:
            wall.box("metal", u0, u1, z0 - 0.002, z0 + 0.006, hang, 0.018)
            wall.box("metal", edge - 0.018, edge + 0.018, z0, z0 + 0.030, hang, 0.030)
        for u in (u0 + 0.10, u1 - 0.10):
            wall.rod("metal", (u, way * 0.016, rail + 0.036), (u, way * 0.060, rail + 0.036), 0.021)
            wall.rod("metal", (u, way * 0.030, rail - 0.030), (u, way * 0.060, rail - 0.030), 0.012)
        if handle:
            _knob(wall, u0 + 0.065 if gripped_left else u1 - 0.065, z0 + min(1.02, (z1 - z0) * 0.5), hang)


def _hung(wall, u, door, leaves, angle, hinge_right=False):
    """Every hinged leaf as (its own frame, direction from the hinge, width). Two leaves hang on the outer edges.

    At the end of the wall a leaf cannot open square: its handle would hit the wall of the room.
    """
    first, last = min(angle, 76.0 if u < 0.05 else 90.0), min(angle, 76.0 if u + door > wall.length - 0.05 else 90.0)
    if hinge_right and leaves == 1:
        return [(wall.turned(u + door, last), -1, door)]
    hung = [(wall.turned(u, -first), 1, door / leaves)]
    if leaves == 2:
        hung.append((wall.turned(u + door, last), -1, door / leaves))
    return hung


def _swing(wall, z0, z1, zones, at_wall, handle, door=None, angle=24.0, tie=True, leaves=1,
           door_left=False, beside=False):
    """Hinged door beside a fixed pane, a door of two leaves between two panes. It hangs on the wall without them.

    The pane carries the hinges. `door_left`: the pane is on the right, and the door opens from the left end of the wall.
    `beside`: see `shower_door`.
    """
    length = wall.length
    if leaves == 2:
        door = door or (length if length <= 1.70 else 1.40)
        start = after = (length - door) / 2
    else:
        door = shower_door(length, door, beside)
        start, after = (0.0, length - door) if door_left else (length - door, 0.0)
    if leaves == 2 and start <= 0.15:
        start, after, door = 0.0, 0.0, length
    if start:
        _fixed_pane(wall, 0, start, z0, z1, zones, (at_wall[0], False))
    if after:
        _fixed_pane(wall, length - after, length, z0, z1, zones, (False, at_wall[1]))
    # Hinges sit on the fixed glass (or on the wall), the grip is at the far edge.
    for leaf, way, width in _hung(wall, start, door, leaves, angle, door_left):
        near, far = way * 0.004, way * (width - 0.006)
        leaf.glass(near, far, z0 + 0.010, z1 - 0.004, zones)
        for u, side in ((near, way), (far, -way)):
            leaf.box("metal", u, u + side * 0.011, z0 + 0.010, z1 - 0.004, 0, 0.014)
        leaf.box("metal", near, far, z0 + 0.004, z0 + 0.016, 0, 0.012)
        for z in (z0 + 0.26, z1 - 0.26):
            leaf.box("metal", way * -0.012, way * 0.055, z - 0.045, z + 0.045, 0, 0.030)
            if start or after:
                u = start if way > 0 else start + door
                wall.box("metal", u - way * 0.055, u, z - 0.045, z + 0.045, 0, 0.030)
        if handle and leaves == 2:
            _knob(leaf, way * (width - 0.065), z0 + min(1.02, (z1 - z0) * 0.5), 0)
        elif handle:
            _towel_handle(leaf, way * (width - 0.075), -way, z0 + min(0.90, (z1 - z0) * 0.45), 0)
    wall.box("metal", start, start + door, z0 - 0.012, z0 + 0.002, 0, 0.020)
    if tie:
        wall.box("metal", 0, length, z1, z1 + 0.018, 0, 0.018)


def _framed_leaf(wall, u0, u1, z0, z1, rows, cols, zones, n=0.0, stile=0.032, depth=0.026, bar=0.018):
    wall.glass(u0 + stile / 2, u1 - stile / 2, z0 + stile / 2, z1 - stile / 2, zones, n)
    for a, b in ((u0, u0 + stile), (u1 - stile, u1)):
        wall.box("metal", a, b, z0, z1, n, depth)
    for a, b in ((z0, z0 + stile), (z1 - stile, z1)):
        wall.box("metal", u0 + stile, u1 - stile, a, b, n, depth)
    for k in range(1, max(1, rows)):
        z = z0 + (z1 - z0) * k / rows
        wall.box("metal", u0 + stile, u1 - stile, z - bar / 2, z + bar / 2, n, depth * 0.8)
    for k in range(1, max(1, cols)):
        u = u0 + (u1 - u0) * k / cols
        wall.box("metal", u - bar / 2, u + bar / 2, z0 + stile, z1 - stile, n, depth * 0.8)


def _door_width(length, asked, alone, leaves=1):
    """The ordered width, or 0.9 m, 1.6 m for two leaves. A door takes the whole opening when no useful pane is left."""
    usual, alone, rest = (1.60, 2.05, 0.40) if leaves == 2 else (0.90, alone, 0.25)
    door = asked or (length if length < alone else usual)
    return door if length - door >= rest else length


def _line_up(length, door, section, pane, usual=1.25, leaves=1, centred=False):
    """Fixed panes before the door, after the door, and the width of one. `section` is the door's number from the left."""
    glazed = length - door
    if glazed < 0.01:
        return 0, 0, 0.0
    count = max(1, round(glazed / pane)) if pane else ceil(glazed / usual - 1e-9)
    if (leaves == 2 and section != 1 and not pane) or (centred and (count == 1 or not pane)):
        count += count % 2  # A double door usually stands in the middle, with a pane on each side.
    if door and section:
        if not pane:
            count = max(count, min(section - 1, int(glazed / 0.4)))
        before = min(section - 1, count)
    elif leaves == 2 or centred:
        before = (count + 1) // 2
    else:
        # The door stands after the first panes, not in the corner, when the wall is long enough.
        before = count if count < 3 else count - 1
    return before, count - before, glazed / count


def _framed(wall, z1, zones, kind, rows, cols, handle, corner=None, sections=(), position=None, door=0, section=0,
            angle=28, doors=1, full=True, centred=False, opened=False, hinge_right=False):
    length = wall.length
    if kind == "fixed":
        _framed_leaf(wall, 0, length, 0, z1, rows, cols, zones)
        for number in sections:
            if not 1 <= number <= cols:
                continue
            u0, u1 = length * (number - 1) / cols, length * number / cols
            for u in (u0, u1):  # The door shows as a second, thicker profile inside the wall.
                wall.box("metal", u - 0.022, u + 0.022, 0.004, z1 - 0.034, 0.006, 0.036)
            if handle:
                grip = {"Лево": u0 + 0.024, "Центр": (u0 + u1) / 2}.get(position, u1 - 0.024)
                _pull(wall, grip, 0.96, 1.18, 0.006, 0.007, 0.050)
        return
    if kind == "swing":
        door = _door_width(length, door, 1.25, doors)
        top = z1 if full or z1 <= 2.45 else 2.10
        side, after = length - door, 0
        # Bars are counted across the whole wall, so without panes beside the door all of them are in its leaves.
        bars = 1 if side else max(1, round(cols / doors))
        if side and (section or doors == 2 or centred):
            before, after, step = _line_up(length, door, section, (length - door) / (cols - doors) if cols > doors else 0,
                                           0.95, doors, centred)
            side = before * step
        for start, end, panes in ((0, side, before if after else round(side / 0.95)), (side + door, length, after)):
            if end - start > 0.01:
                _framed_leaf(wall, start, end, 0, z1, rows, max(1, panes), zones)
        if top < z1:
            _framed_leaf(wall, side, side + door, top, z1, 1, 1, zones)
        # Where no pane is beside or above the door, its own frame holds it.
        jambs = [0.022 if edge < 0.01 else 0.0 for edge in (side, length - side - door)]
        head = 0.022 if top == z1 else 0.0
        for start, end in ((side, side + jambs[0]), (side + door - jambs[1], side + door)):
            if end > start:
                wall.box("metal", start, end, 0, top, 0, 0.05)
        if head:
            wall.box("metal", side, side + door, top - head, top, 0, 0.05)
        for leaf, way, width in _hung(wall, side + jambs[0], door - sum(jambs), doors, angle, hinge_right):
            near, far = sorted((way * 0.004, way * (width - 0.004)))
            _framed_leaf(leaf, near, far, 0.008, top - head - 0.004, rows, bars, zones, stile=0.045)
            if handle:
                _offset_pull(leaf, way, width, top)
        return
    leaves = LEAVES[kind] if corner is None else 2
    overlap, head = 0.032, 0.075
    wall.box("metal", 0, length, z1 - head, z1, 0.020, 0.095)
    # Doors run on the outer track, next to a leaf they can slide behind: the middle leaf, or the two middle ones, which meet.
    front = (0,) if corner == "start" else (leaves // 2 - 1, leaves // 2) if leaves in (4, 6) else (leaves // 2,)
    named = [number - 1 for number in sections if 1 <= number <= leaves]
    if leaves > 4 and named:
        front = tuple(named)  # There are fixed leaves enough to slide behind, so the named ones are the doors.
    gripped = named or front
    # The door with the handle opens. Two doors that meet, in the middle or at a corner, open both.
    meet = len(front) == 2 and front[1] - front[0] == 1
    moving = () if not opened else front if meet or corner else gripped[:1]
    laps = [overlap if (index in front) != (index + 1 in front) else 0.0 for index in range(leaves - 1)] + [0.0]
    width = (length + overlap * sum(map(bool, laps))) / leaves
    start = 0.0
    for index in range(leaves):
        n = 0.040 if index in front else 0.0
        end = start + width
        left, by = index == 0 or (index in front and index - 1 in front) or position == "Лево", 0.0
        if index in moving:  # It goes over its neighbour, away from the handle. The strip with the handle stays free.
            by = (width - overlap - 0.045 * handle) * (1 if left and index < leaves - 1 else -1)
        _framed_leaf(wall, start + by, end + by, 0.006, z1 - head, rows, max(1, round(cols / leaves)), zones, n)
        if handle and index in gripped:
            _pull(wall, (start + 0.016 if left else end - 0.016) + by, 0.96, 1.18, n, 0.006, 0.040)
        start = end - laps[index]


def _frameless_office(wall, z1, zones, kind, handle, at_wall, door=0, section=0, pane=0, angle=32, doors=1, full=True, centred=False,
                      hinge_right=False):
    length = wall.length
    if kind == "swing":
        # «Каждая створка метровая»: the door is one of these panes, or two of them.
        door = _door_width(length, door or (pane * doors if 0.6 <= pane <= 1.2 else 0), 1.3, doors)
    else:
        door, doors = 0, 1
    full = full or z1 <= 2.4
    top = z1 - 0.034 if full else 2.25  # A door up to the ceiling ends under the upper profile.
    before, after, step = _line_up(length, door, section, pane, leaves=doors, centred=centred and bool(door))
    u = 0.0
    for index in range(before + after + (1 if door else 0)):
        if door and index == before:
            if not full:
                wall.glass(u + 0.002, u + door - 0.002, top + 0.004, z1 - 0.01, zones)
            for leaf, way, width in _hung(wall, u, door, doors, angle, hinge_right):
                leaf.glass(way * 0.004, way * (width - 0.006), 0.012, top, zones)
                for z0, z in ((0.012, 0.075), (top - 0.063, top)):
                    leaf.box("metal", 0.0, way * 0.165, z0, z, 0, 0.030)
                leaf.box("metal", way * (width - 0.17), way * (width - 0.006), 0.012, 0.075, 0, 0.030)
                if not full:
                    hinge = u if way > 0 else u + door
                    wall.box("metal", hinge, hinge + way * 0.165, top + 0.004, top + 0.060, 0, 0.030)
                if handle:
                    _pull(leaf, way * (width - 0.085), 0.60, 1.55, 0, 0.0125, 0.055)
            # The floor profile stops at the opening: a glass door has no threshold.
            for start, end in ((0, u), (u + door, length)):
                if end > start:
                    wall.box("metal", start, end, 0, 0.030, 0, 0.026)
            u += door
            continue
        wall.glass(u + 0.0015, u + step - 0.0015, 0.012, z1 - 0.01, zones)
        u += step
    if not door:
        wall.box("metal", 0, length, 0, 0.030, 0, 0.026)
    wall.box("metal", 0, length, z1 - 0.030, z1, 0, 0.026)
    for u, side, touching in ((0, 1, at_wall[0]), (length, -1, at_wall[1])):
        if touching:
            wall.box("metal", u, u + side * 0.022, 0, z1, 0, 0.026)


def _in_front(wall, z1, zones, count, handle, opened, bars, gap):
    """Leaves in front of the wall on a rail above the opening: they cover its edges, meet in the middle and go to both sides.

    `bars`: rows and columns of the whole framed wall, None for plain glass. `gap`: from the opening to the ceiling.
    """
    length, lap, hold = wall.length, 0.05, (0.045 if bars else 0.10) * handle
    width, boxed, half, places = length / count + lap, gap < 0.17, count // 2, []
    for index in range(count):
        right = index >= half
        # Of two leaves on one side the first stays next to the wall, the second one leads and goes over it.
        order, leads = (count - 1 - index, index == half) if right else (index, index == half - 1)
        start = (hold * leads - width) if opened else order * (width - lap) - lap
        end, n = start + width - 0.002 * leads, RAIL + order * 0.05
        u0, u1 = (length - end, length - start) if right else (start, end)
        low, high = 0.008, z1 if boxed else z1 + 0.03
        if bars:
            _framed_leaf(wall, u0, u1, low, high, bars[0], max(1, round(bars[1] / count)), zones, n)
        else:
            wall.glass(u0, u1, low, high, zones, n)
            for u, side in ((u0, 1), (u1, -1)):
                wall.box("metal", u, u + side * 0.012, low, high, n, 0.014)
        if handle and leads and bars:
            _pull(wall, u0 + 0.016 if right else u1 - 0.016, 0.96, 1.18, n, 0.006, 0.040)
        elif handle and leads:
            _knob(wall, u0 + 0.065 if right else u1 - 0.065, min(1.02, z1 * 0.5), n)
        places += [(u0 + 0.12, n), (u1 - 0.12, n)]
    deep, ends = (count - half - 1) * 0.05, (-width - 0.04, length + width + 0.04)
    if boxed:  # No place above the leaves: a closed box under the ceiling.
        wall.box("metal", *ends, z1 - 0.055, z1 + min(gap, 0.012), RAIL + deep / 2, 0.056 + deep)
        return
    for n in sorted({n for _, n in places}):
        wall.box("metal", *ends, z1 + 0.045, z1 + 0.085, n - 0.012, 0.008)
    for u, n in places:
        _hanger(wall, u, z1, n)
        if not bars:
            wall.rod("metal", (u, n - 0.012, z1 - 0.05), (u, n + 0.026, z1 - 0.05), 0.014)


def _path(shape, side, a, b, c, door):
    """Corner points of the glass, counter-clockwise, and which ends stand at a room wall."""
    if shape == "Г-образная":
        return [(0, 0), (a, 0), (a, b)] if side != "left" else [(0, b), (0, 0), (a, 0)]
    if shape == "П-образная":
        return [(0, b), (0, 0), (a, 0), (a, c)]
    if shape == PENTAGON:
        cut = min((door or 0.66) / 2 ** 0.5, a - 0.15, b - 0.15)
        return ([(0, 0), (a - cut, 0), (a, cut), (a, b)] if side != "left"
                else [(0, b), (0, cut), (cut, 0), (a, 0)])
    return [(0, 0), (a, 0)]


def glass_width(details: dict) -> float:
    """Total width of all glass walls."""
    a, b, c = (_number(details, k) for k in ("width_a", "width_b", "width_c"))
    points = _path(details.get("shape"), details.get("shape_side"), a, b, c, _number(details, "door_width"))
    return round(sum(hypot(x1 - x0, y1 - y0) for (x0, y0), (x1, y1) in zip(points, points[1:])), 3)


# The look of the first catalogue colours was tuned by eye: (catalogue colour, colour in the room picture).
_TUNED = {
    "glass": {"1": ((0.85, 0.95, 1.0), (0.93, 0.975, 0.955)), "2": ((0.45, 0.5, 0.55), (0.36, 0.385, 0.40)),
              "3": ((0.65, 0.45, 0.28), (0.56, 0.41, 0.28)), "4": ((0.8, 0.9, 0.95), (0.94, 0.975, 0.96))},
    "frame": {"1": ((0.05, 0.05, 0.05), (0.012, 0.012, 0.013)), "2": ((0.95, 0.95, 0.92), (0.86, 0.86, 0.84)),
              "3": ((0.65, 0.65, 0.62), (0.80, 0.81, 0.82)), "4": ((0.5, 0.32, 0.18), (0.34, 0.20, 0.105)),
              "5": ((0.95, 0.72, 0.25), (0.83, 0.58, 0.24))},
}
POWER = {"glass": 1.28, "frame": 2.2}


def tuned(kind: str, code: str, color=None) -> float:
    """How much of the look tuned by eye still holds: 1 for the colour of the first catalogue, 0 for quite another or a new one."""
    first, _ = _TUNED[kind].get(str(code), (None, None))
    return max(0.0, 1 - max(abs(float(c) - f) for c, f in zip(color or first, first)) / 0.25) if first else 0.0


def shade(kind: str, code: str, color) -> tuple[float, float, float]:
    """Colour of glass or metal in the room picture. The tuned look fades out while the owner moves away from the first colour."""
    first, look = _TUNED[kind].get(str(code), ((0.8, 0.8, 0.8),) * 2)
    share, power = tuned(kind, code, color), POWER[kind]
    return tuple(round(min(0.98, max(0.005, float(c) ** power + share * (base - f ** power))), 4)
                 for c, f, base in zip(color or first, first, look))


def _number(details, *keys, default=0.0):
    for key in keys:
        if details.get(key) not in (None, ""):
            return float(details[key])
    return default


CORRIDOR = 1.91  # Width of a passage with glass fins, in metres.


def _chain_leaf(wall, u0, u1, z0, z1, leaf, n=0.0, glass="", frosted=("matte",)):
    """A leaf by its size chains in millimetres: profile, glass, profile …, from the left and from the top. ``frosted``: codes of matte glass."""
    depth, solid = 0.030, leaf.get("panes") or {}
    across, down = [], []
    for chain, start, step, out in ((leaf["cols"], u0, 1, across), (leaf["rows"], z1, -1, down)):
        at = start
        for size in chain:
            out.append(sorted((at, at + step * size / 1000)))
            at += step * size / 1000
    for a, b in across[::2]:
        wall.box("metal", a, b, z0, z1, n, depth)
    for a, b in down[::2]:
        for left, right in across[1::2]:
            wall.box("metal", left, right, a, b, n, depth)
    if not solid and glass != "panel":
        ends = sorted(edge for piece in across for edge in piece)
        low, high = down[-1][0] + 0.004, down[0][1] - 0.004
        wall.glass(ends[0] + 0.004, ends[-1] - 0.004, low, high, [(low, high)] if glass in frosted else [], n)
        return
    for row, (low, high) in enumerate(down[1::2], 1):
        for column, (left, right) in enumerate(across[1::2], 1):
            kind = str(solid.get(f"{row}-{column}") or glass)
            if kind == "panel":
                wall.box("panel", left, right, low, high, n, depth * 0.55)
                continue
            wall.box("glass" if kind in (glass, "matte") else f"glass:{kind}", left - 0.004, right + 0.004, low - 0.004, high + 0.004, n, GLASS)
            if kind in frosted:
                wall.box("matte", left, right, low, high, n - GLASS / 2 - 0.0006, 0.0008)


def _tracks(leaves) -> list[int]:
    """Fixed leaves stand on track 0, a leaf that slides behind or in front of its neighbour needs the next one."""
    opens, tracks = [leaf["opens"] for leaf in leaves], [0] * len(leaves)
    for i in reversed(range(len(leaves) - 1)):
        if opens[i] == "slide_right":
            tracks[i] = tracks[i + 1] + 1
    for i in range(1, len(leaves)):
        if opens[i] == "slide_left" and opens[i - 1] != "slide_right":
            tracks[i] = tracks[i - 1] + 1
    return tracks


STEPS = {1: 0.55, 2: 0.5}  # How far each leaf of a chain goes over the next one, as a part of its width. Longer chains: 0.4.
RAIL = 0.135          # A leaf without a neighbour runs along the wall, on a rail in front of it.
BESIDE = 1.25         # That much wall is seen beside the opening.


def _runs(opens) -> list[tuple[str, int, int]]:
    """Neighbouring leaves that slide the same way: the way, the first and the one after the last."""
    out, start = [], 0
    for way, group in groupby(opens):
        end = start + len(list(group))
        if way.startswith("slide"):
            out.append((way, start, end))
        start = end
    return out


def _outer(leaves) -> set[int]:
    """Leaves that can only run in front of the wall: nothing stands beside them on the side to which they slide."""
    return {start for way, start, end in _runs([leaf["opens"] for leaf in leaves])
            if end - start == 1 and (end == len(leaves) if way == "slide_right" else start == 0)}


def _slid(leaves, outside: bool) -> dict[int, float]:
    """Millimetres by which leaves are slid aside, so that the picture shows how the partition opens."""
    opens, tracks, outer, ends = [leaf["opens"] for leaf in leaves], _tracks(leaves), _outer(leaves), [0]
    for leaf in leaves:
        ends.append(ends[-1] + leaf["width"])
    wanted = {}
    for way, start, end in _runs(opens):
        right = way == "slide_right"
        if start in outer:
            if outside:
                wanted[start] = min(STEPS[1] * leaves[start]["width"], BESIDE * 1000) * (1 if right else -1)
            continue
        if not right and start and opens[start - 1] == "slide_right":
            continue  # They pass each other: one side stays.
        beside = end < len(leaves) if right else start > 0  # Otherwise the last leaf of the chain has no place to go.
        step = STEPS.get(end - start - (not beside), 0.4)
        for i in range(start, end):
            count = (end - i if right else i - start + 1) - (not beside)
            room = ends[-1] - ends[i + 1] if right else ends[i]
            if by := min(step * count * leaves[i]["width"], room):
                wanted[i] = by if right else -by
    out: dict[int, float] = {}
    for i, by in wanted.items():
        low, high = ends[i] + by, ends[i + 1] + by
        free = all(high <= ends[k] + out.get(k, 0) + 1 or low >= ends[k + 1] + out.get(k, 0) - 1
                   for k in range(len(leaves)) if k != i and (tracks[k] == tracks[i] or opens[k].startswith("swing")))
        if i in outer or free:  # Two doors cannot stand in the same place of one track.
            out[i] = by
    return out


def _rails(wall, leaves, z0, z1, outer, slid, behind, free):
    """The channel above the leaves and the guide on the floor. They are seen where a leaf is slid aside. ``free``: from the leaves to the ceiling.
    ``behind``: the leaves run behind the fixed ones."""
    tracks, u = _tracks(leaves), 0.0
    inside = [i for i, leaf in enumerate(leaves) if leaf["opens"].startswith("slide") and i not in outer]
    if inside:
        near, far = -0.020, max(tracks[i] for i in inside) * 0.042 + 0.020
        near, far = (-far, -near) if behind else (near, far)
        for low, high in ((z1 - 0.012, z1), (z0, z0 + 0.007)):
            wall.box("metal", 0.0, sum(leaf["width"] for leaf in leaves) / 1000, low, high, (near + far) / 2, far - near)
    for i, leaf in enumerate(leaves):
        u0, u = u, u + leaf["width"] / 1000
        if i not in outer:
            continue
        # A flat bar on the wall and two wheels that run on it.
        way, by = 1 if leaf["opens"] == "slide_right" else -1, slid.get(i, 0) / 1000
        reach = min(u - u0, BESIDE)
        a, b = (u0, u + reach) if way > 0 else (u0 - reach, u)
        if free < 0.17:  # No place above the leaf: a closed box under the ceiling.
            wall.box("metal", a - 0.04, b + 0.04, z1 - 0.055, z1 + min(free, 0.012), RAIL, 0.056)
            continue
        wall.box("metal", a - 0.04, b + 0.04, z1 + 0.045, z1 + 0.085, RAIL - 0.012, 0.008)
        for at in (u0 + by + 0.12, u + by - 0.12):
            _hanger(wall, at, z1, RAIL)


def _hanger(wall, u, z1, n):
    """A strap with a wheel that runs on the bar of the rail."""
    wall.box("metal", u - 0.018, u + 0.018, z1 - 0.10, z1 + 0.12, n + 0.021, 0.006)
    wall.rod("metal", (u, n - 0.014, z1 + 0.12), (u, n + 0.016, z1 + 0.12), 0.036)


def _doors(leaves, wide: float = 98) -> dict[int, float]:
    """Degrees by which the hinged leaves of a wardrobe stand open: its first pair, the rest is closed."""
    first = next((i for i, leaf in enumerate(leaves) if leaf["opens"].startswith("swing")), None)
    if first is None:
        return {}
    pair = [first] + ([first + 1] if [leaf["opens"] for leaf in leaves[first:first + 2]] == ["swing_left", "swing_right"] else [])
    return dict(zip(pair, (wide, 62)))


def _plan_grip(wall, kind, u, z0, z1, way=1, n=0.0):
    middle = z0 + min(1.02, (z1 - z0) * 0.5)
    if kind == "plate":
        for side in (-1, 1):
            wall.box("metal:5", u - 0.024, u + 0.024, middle - 0.12, middle + 0.12, n + side * 0.019, 0.010)
    elif kind == "bar":
        _pull(wall, u, z0 + 0.55, z0 + 1.65, n, 0.009, 0.045)
    elif kind == "pull":
        _pull(wall, u, middle - 0.11, middle + 0.11, n, 0.007, 0.045)
    elif kind == "knob":
        _knob(wall, u, middle, n)
    elif kind == "towel":  # A short level bar that starts at the free edge. A door that runs behind a fixed pane has it only inside.
        for side in (-1, 1) if n >= 0 else (-1,):
            wall.rod("metal", (u, n + side * 0.05, middle), (u - way * 0.24, n + side * 0.05, middle), 0.009)
            for at in (u - way * 0.02, u - way * 0.22):
                wall.rod("metal", (at, n, middle), (at, n + side * 0.05, middle), 0.007)


def _corner_cuts(plan: dict, side: str, index: int) -> tuple[float, float]:
    """How much a sliding shower door is shorter at its ends: it stops before the glass or the door of the other wall."""
    leaves = {wall["side"]: wall["tiers"][-1]["leaves"] for wall in plan["walls"]}
    beside = {("front", 0): ("left", -1), ("front", 1): ("right", 0), ("left", 1): ("front", 0), ("right", 0): ("front", -1)}
    cuts = [0.0, 0.0]
    for end, at in ((0, 0), (1, len(leaves[side]) - 1)):
        other, near = beside.get((side, end), ("", 0))
        if index == at and other in leaves:
            cuts[end] = 0.016 + _tracks(leaves[other])[near] * 0.042
    return cuts[0], cuts[1]


def build_plan(plan: dict, place: str = "room", looks: dict | None = None) -> dict:
    """The same result as `build`, for a partition dimensioned on a sheet of a design project."""
    parts: list[dict] = []
    satin = {key.removeprefix("glass_") for key, look in (looks or {}).items() if key.startswith("glass_") and look == "matte"}
    glass = plan["glass"], satin | {"matte"}
    width = {wall["side"]: sum(leaf["width"] for leaf in wall["tiers"][-1]["leaves"]) / 1000 for wall in plan["walls"]}
    height = sum(tier["height"] for tier in plan["walls"][0]["tiers"]) / 1000
    a, base, above = width["front"], plan["base"] / 1000, plan["above"]
    top = base + height
    left, right = width.get("left", 0.0), width.get("right", 0.0)
    fins, front = plan["kind"] == "fins", plan["kind"] == "front"
    if fins:  # Pairs of panes stand across a corridor, in turn on its left and right side.
        walls = [((0.0 if pair % 2 == 0 else CORRIDOR - a, 1.0 + pair * 0.9 + second * 0.366, 0.0), plan["walls"][0])
                 for pair in range(min(6, (plan["count"] + 1) // 2)) for second in range(min(2, plan["count"] - pair * 2))]
        points = [(0.0, 1.0), (CORRIDOR, 1.0)]
    else:
        frames = {"front": (0.0, 0.0, 0.0), "left": (0.0, left, -90.0), "right": (a, 0.0, 90.0)}
        walls = [(frames[wall["side"]], wall) for wall in plan["walls"]]
        points = ([(0.0, left)] if left else []) + [(0.0, 0.0), (a, 0.0)] + ([(a, right)] if right else [])
    # Only a straight partition in a room has a flat wall beside it. A shower stands between tiles or ends at a corner.
    outside, opened, reach = place != "bathroom" and not (left or right or fins), plan.get("view") != "closed", 0.0
    for (x, y, yaw), item in walls:
        wall = Wall(parts, x, y, yaw, sum(leaf["width"] for leaf in item["tiers"][-1]["leaves"]) / 1000)
        z1 = top
        for tier in item["tiers"]:
            z0, u = z1 - tier["height"] / 1000, 0.0
            outer = _outer(tier["leaves"]) if outside else set()
            slid, doors = (_slid(tier["leaves"], outside), _doors(tier["leaves"], 75 if left or right else 98)) if opened else ({}, {})
            _rails(wall, tier["leaves"], z0, z1, outer, slid, place == "bathroom", top - z1 + (0.30 if above is None else max(0.015, above / 1000)))
            reach = 0.17 if outer else reach
            for index, (leaf, track) in enumerate(zip(tier["leaves"], _tracks(tier["leaves"]))):
                u0, u, opens = u, u + leaf["width"] / 1000, leaf["opens"]
                if opens.startswith("swing"):
                    way = 1 if opens == "swing_left" else -1
                    turned = wall.turned(u0 if way > 0 else u, -way * (doors.get(index, 0) if front else 22 if opened else 0))
                    near, far = sorted((way * 0.003, way * (u - u0 - 0.003)))
                    _chain_leaf(turned, near, far, z0 + 0.006, z1 - 0.003, _fit(leaf, far - near, z1 - z0 - 0.009), 0, *glass)
                    _plan_grip(turned, leaf["handle"], way * (u - u0 - 0.024), z0, z1, way)
                else:
                    # In a shower the sliding leaves run inside, behind the fixed ones.
                    by, n = slid.get(index, 0) / 1000, RAIL if index in outer else track * (-0.042 if place == "bathroom" else 0.042)
                    a0, a1 = _corner_cuts(plan, item["side"], index) if n < 0 else (0.0, 0.0)
                    _chain_leaf(wall, u0 + by + a0, u + by - a1, z0, z1, _fit(leaf, u - u0 - a0 - a1, z1 - z0) if a0 or a1 else leaf, n, *glass)
                    if leaf["handle"] != "none":
                        grip = (u - 0.02 - a1 if opens == "slide_left" else u0 + 0.02 + a0) + by
                        _plan_grip(wall, leaf["handle"], grip, z0, z1, 1 if opens == "slide_left" else -1, n)
            z1 = z0
    screen = plan["kind"] == "screen"
    return {
        "parts": parts, "place": place, "system": "framed", "shape": "П-образная" if left and right else "Г-образная" if left or right else "Прямая",
        "side": "left" if left and not right else "right", "kind": "plan", "side_door": False,
        "points": [[round(x, 4), round(y, 4)] for x, y in points], "width": CORRIDOR if fins else a,
        "depth": max(left, right) or (0.95 if place == "bathroom" else 0.0), "base": base, "top": top,
        "on_bath": False, "free_end": screen, "gap": None if above is None else above / 1000,
        "room": "fins" if fins else "screen" if screen else "closet" if front else plan.get("room") or place,
        **({"sections": _sections(plan["walls"][0]["tiers"][-1]["leaves"])} if front else {}),
        **({"reach": reach} if front or reach else {}),  # Leaves stand out of the opening, and a rail above it.
        "hinge": "right" if [leaf["opens"] for leaf in plan["walls"][0]["tiers"][-1]["leaves"]] == ["swing_right"] else "",
        "glass": "1" if plan["glass"] in ("matte", "panel") else plan["glass"], "metal": plan["frame"],
    }


def _sections(leaves: list[dict]) -> list[float]:
    """Where the sides of a wardrobe stand: one compartment for each pair of leaves."""
    edges = [0.0]
    for index, leaf in enumerate(leaves):
        if index % 2 and index > 0:
            edges[-1] = round(edges[-1] + leaf["width"] / 1000, 4)
        else:
            edges.append(round(edges[-1] + leaf["width"] / 1000, 4))
    return edges


def _fit(leaf: dict, width: float, height: float) -> dict:
    """The clearance of a hinged leaf comes out of its largest pane."""
    fitted = dict(leaf)
    for key, size in (("cols", width), ("rows", height)):
        chain = list(leaf[key])
        largest = max(range(1, len(chain), 2), key=lambda i: chain[i])
        chain[largest] -= sum(chain) - size * 1000
        fitted[key] = chain
    return fitted


def build(details: dict) -> dict:
    """Parts, room description and overall size for one order.

    `view`: "closed" and "open" are the two pictures of one partition. Without it hinged doors stand half open, sliding ones are closed.
    """
    if details.get("plan"):
        return build_plan(details["plan"], details.get("place") or "room", details.get("looks"))
    place, system = product(details)
    shape, side = details.get("shape") or "Прямая", details.get("shape_side") or "right"
    kind = details.get("partition_type") or "fixed"
    a, b, c = (_number(details, k) for k in ("width_a", "width_b", "width_c"))
    height = _number(details, "height", default=2.0)
    b = b or (a if shape != "Прямая" else 0.0)
    c = c or b
    on_bath = place == "bathroom" and bool(details.get("on_bath"))
    # Podium and bath rim are the usual ones, the master measures the real base on site.
    base = 0.58 if on_bath else (0.12 if place == "bathroom" and shape != "Прямая" else 0.0)
    top = base + height
    zones = matte_zones(*matting_of(details), base, top)
    handle = kind == "swing" or bool(details.get("add_handle", True))  # Nobody opens a hinged door without one.
    parts: list[dict] = []
    points = _path(shape, side, a, b, c, _number(details, "door_width"))
    walls = []
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        walls.append(Wall(parts, x0, y0, degrees(atan2(y1 - y0, x1 - x0)), hypot(x1 - x0, y1 - y0)))
    main, front, last = door_walls(details)
    named, pane = int(_number(details, "door_section")), _number(details, "pane_width")
    view, more, doors = details.get("view"), more_doors(details), door_leaves(details)
    angle = {"closed": {"angle": 0.0}, "open": {"angle": 90.0}}.get(view, {})
    # A hinged door is as high as the partition. Glass above it is drawn only for a client who asked for a low door.
    right_hung = one_hinged_leaf(details) and details.get("handle_position") == "Лево"
    look = {"doors": doors, "full": details.get("door_full_height") is not False, "hinge_right": right_hung}
    gap = details.get("ceiling_gap_mm")
    free_end = free_screen(details)
    corner_entry = bool(details.get("corner_entry")) and shape == "Г-образная" and kind.startswith("sliding")

    for index, wall in enumerate(walls):
        at_wall = (index == 0, index == last and not free_end)
        opens = index == main or corner_entry or index in more
        section = named if index == main else 0
        corner = ("end" if index == 0 else "start") if corner_entry else None
        if place == "bathroom" and not corner_entry:
            door_left = not free_end and door_on_left(details, index, last)
        else:
            door_left = index == 1 and shape == "Г-образная"
        # A half-open door in the left wall would show the viewer its edge only.
        turned = angle or ({"angle": 60} if index < front else {})
        if on_wall(details):
            _in_front(wall, top, zones, LEAVES[kind], handle, view == "open", _grid(details, shape, index) if system == "framed" else None,
                      0.30 if gap in (None, "") else float(gap) / 1000)
        elif system == "framed":
            rows, cols = _grid(details, shape, index)
            asked = details.get("handle_sections") or details.get("door_sections") or []
            if doors == 1 and index == main and asked and 1 < cols >= int(asked[0]):
                section = section or int(asked[0])  # The handle is on the door.
            _framed(wall, top, zones, kind if opens else "fixed", rows, cols, handle, corner,
                    [int(k) for k in asked] if opens else (), details.get("handle_position"), _number(details, "door_width"),
                    section, centred=bool(more) and not section, opened=view == "open", **turned, **look)
        elif place != "bathroom" and not (opens and kind.startswith("sliding")):
            _frameless_office(wall, top, zones, kind if opens else "fixed", handle, at_wall, _number(details, "door_width"),
                              section, pane, centred=bool(more) and not section, **turned, **look)
        elif not opens or kind == "fixed":
            _fixed_pane(wall, 0, wall.length, base, top, zones, at_wall)
            if shape != "Прямая" and not kind.startswith("sliding"):
                wall.box("metal", 0, wall.length, top, top + 0.018, 0, 0.018)
        elif kind == "swing":
            door = wall.length if shape == PENTAGON else _number(details, "door_width") or None
            _swing(wall, base, top, zones, at_wall, handle and not (on_bath and free_end), door,
                   tie=not (on_bath and free_end), leaves=doors, door_left=door_left,
                   beside=bool(details.get("door_at")) and not free_end, **angle)
        else:
            _sliding(wall, base, top, zones, 2 if corner_entry else LEAVES[kind], at_wall, handle, door_left, corner_entry,
                     inside=place == "bathroom", opened=view == "open")
    if free_end and kind == "fixed":
        # A walk-in screen needs a tie bar to the back wall.
        parts.append({"k": "rod", "m": "metal", "a": [a - 0.06, 0, top - 0.02], "b": [a - 0.06, 0.95 if not on_bath else 0.75, top - 0.02], "r": 0.009})

    sides = {index for index in (main, *more) if index != front}
    # The viewer of a niche stands on the side of the free edge, from there an open leaf is seen best.
    hinge_right = view and shape == "Прямая" and (right_hung or place == "bathroom" and kind == "swing" and doors == 1
                                                  and not free_end and door_on_left(details, 0, 0))
    depth = max(y for _, y in points) or (0.75 if on_bath else 0.95 if place == "bathroom" else 0.0)
    return {
        "parts": parts, "place": place, "system": system, "shape": shape, "side": side, "kind": kind,
        "side_door": kind != "fixed" and not corner_entry and len(sides) == 1 and ("left" if min(sides) < front else "right"),
        "points": [[round(x, 4), round(y, 4)] for x, y in points], "width": a, "depth": depth,
        "base": base, "top": top, "on_bath": on_bath, "free_end": free_end,
        "gap": None if gap in (None, "") or place == "bathroom" else float(gap) / 1000,
        "room": _room(details, place),
        "glass": str(details.get("glass_type") or "1"), "metal": str(details.get("frame_color") or "1"),
        **({"more": more} if more else {}), **({"hinge": "right"} if hinge_right else {}),
        **({"reach": 0.17} if on_wall(details) else {}),  # The rail is above the opening.
    }


def _grid(details, shape, index):
    front = 1 if details.get("shape_side") == "left" else 0
    suffix = {"Г-образная": "front" if index == front else "side",
              "П-образная": ("left", "front", "right")[min(index, 2)]}.get(shape)
    keys = (f"_{suffix}", "") if suffix else ("",)
    rows, cols = (int(_number(details, *(name + k for k in keys), default=d)) for name, d in (("rows", 1), ("cols", 1)))
    return max(1, rows), max(1, cols)


def _room(details, place) -> str:
    if place != "room":
        return place
    text = str(details.get("object_type") or "").lower()
    return "kitchen" if "кух" in text else "bedroom" if "спал" in text else "living"
