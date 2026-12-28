"""Procedural materials for the orthographic catalogue. Dimensions in metres."""

import numpy as np
import OpenGL
import pyrender
import trimesh
from PIL import Image, ImageDraw, ImageFilter

from src.render.photo.layout import look_of, matting_of


# PyOpenGL 3.1.0 expects builtins.CArgObject. Python 3.12 moved that
# type, so register the actual ctypes.byref type before glGenTextures.
if OpenGL.__version__ == "3.1.0":
    from OpenGL.arrays.ctypesparameters import CtypesParameterHandler, ParamaterType

    CtypesParameterHandler().register(ParamaterType)


def bevel_profile(box):
    """Chamfer the four longitudinal edges without changing the section bounds."""
    size = box.extents
    length_axis = int(np.argmax(size))
    # Cyclic permutation keeps counter-clockwise faces pointing outwards.
    axes = [(length_axis + i) % 3 for i in (1, 2, 0)]
    w, h, length = size[axes]
    r = min(0.002, min(w, h) * 0.12)
    loop = [(r, 0), (w - r, 0), (w, r), (w, h - r), (w - r, h), (r, h), (0, h - r), (0, r)]
    vertices = np.empty((16, 3))
    vertices[:, axes] = [(x, y, z) for z in (0, length) for x, y in loop]
    faces = []
    for i in range(8):
        j = (i + 1) % 8
        faces.extend([(i, j, j + 8), (i, j + 8, i + 8)])
    for i in range(1, 7):
        faces.extend([(0, i + 1, i), (8, i + 8, i + 9)])
    return trimesh.Trimesh(vertices=vertices + box.bounds[0], faces=faces, process=False)


def _textured_mesh(mesh, uv, pixels, **properties):
    mesh.visual = trimesh.visual.texture.TextureVisuals(uv=uv)
    material = pyrender.MetallicRoughnessMaterial(
        baseColorTexture=Image.fromarray(pixels), metallicFactor=0.0, **properties
    )
    return pyrender.Mesh.from_trimesh(mesh, material=material, smooth=False)


def _grid(width, height):
    # PIL starts at the top, UV coordinates start at the bottom.
    return ((np.arange(width, dtype=np.float32)[None, :] + 0.5) / width,
            1 - (np.arange(height, dtype=np.float32)[:, None] + 0.5) / height)


def _band(x, start, width, feather):
    return np.clip(np.minimum(x - start, start + width - x) / feather, 0, 1)


def glass_texture(params, width, height, angle):
    """Shared light and frost pattern across the panes, independent of the grid."""
    u, v = _grid(1536, 1024)
    # Broad studio window reflections. Offset them as the viewing angle changes.
    x = u + v * 0.28 + np.sin(angle) * 0.22
    light = (_band(x, 0.20, 0.22, 0.035) + _band(x, 0.44, 0.06, 0.012)
             + 0.65 * _band(x, 0.88, 0.23, 0.08)) * (0.2 + 0.8 * v)
    rgba = np.array(params.get("glass_color", [0.85, 0.95, 1, 0.28]), dtype=np.float32)
    tone = 0.58 + 0.20 * v + 0.43 * light
    alpha = rgba[3] + 0.15 * light
    code = str(params.get("glass_type_id", params.get("glass_type"))).removeprefix("glass_")
    if look_of(params, "glass", code) == "fluted":
        # Approximate the highlights on vertical flutes. The pitch is illustrative.
        wave = np.sin(u * 2 * np.pi * min(440, width / 0.022))
        tone += 0.14 * wave
        alpha += 0.11 * wave

    matting, _ = matting_of({**params, "glass_type": code})
    if "frost_zones" in params:
        # Exact zones of the ordered product, as shares of the glass height.
        frost = np.zeros_like(tone, dtype=bool)
        for low, high in params["frost_zones"]:
            frost |= (v >= low) & (v <= high)
    elif matting == "matting_stripes":
        # Centre a sample privacy band at eye level, scaled down for short panels.
        y = (v * height - min(1.35, height * 0.55)) / min(height / 2, 1)
        frost = (abs(y) < 0.4) & (np.mod(y + 0.4, 0.1) < 0.071)
    else:
        frost = matting == "matting_solid"
    tone = np.where(frost, 0.98 + 0.04 * light - 0.06 * (1 - v), tone)
    alpha = np.where(frost, np.maximum(alpha, 0.91), alpha)
    texture = np.empty((*tone.shape, 4), dtype=np.uint8)
    for channel in range(3):
        texture[:, :, channel] = np.clip(255 * tone * np.sqrt(rgba[channel]), 0, 255)
    texture[:, :, 3] = np.clip(255 * alpha, 0, 255)
    return texture


def add_glass(scene, mesh, params, angle):
    panes = mesh.copy()
    x, y, z = panes.vertices.T
    # Carry horizontal texture coordinates around corners. Every wall is
    # parallel to X or Z.
    across = x - z if params.get("shape") == "Пятиугольная" and params.get("shape_side") != "left" else x + z
    width, height = max(np.ptp(across), 1e-6), max(np.ptp(y), 1e-6)
    uv = np.column_stack(((across - across.min()) / width, (y - y.min()) / height))
    texture = glass_texture(params, width, height, angle)
    # Draw far panes first so translucent return walls remain visible.
    direction = np.array([np.sin(angle), 0.0, np.cos(angle)])
    panes.faces = panes.faces[np.argsort(panes.triangles_center @ direction)]
    scene.add(_textured_mesh(
        # Pyrender 0.1.45 ignores texture alpha when sorting transparent
        # objects. Explicit alpha below one forces glass into the final pass.
        panes, 0.998 * uv + 0.001, texture, alphaMode="BLEND", baseColorFactor=[1., 1., 1., 0.999],
        roughnessFactor=max(0.28, params.get("glass_roughness", 0.05))
    ))


def _shadow_mask(frame, width, depth):
    """Project metal profiles, preserving light through the glass openings."""
    mask = Image.new("L", (1536, 1024))
    draw = ImageDraw.Draw(mask)
    x, y, z = frame.vertices.T
    # Soft light: the shadow stays next to the base. A long one would be cut by the walls and leave dark spots on the floor.
    low = (y - y.min())[frame.faces].min(axis=1) < 0.4
    elevation = np.minimum(y - y.min(), 0.4)
    points = np.column_stack(((0.5 + (x - 0.58 * elevation) / width) * mask.width,
                              (0.5 - (z - 0.34 * elevation) / depth) * mask.height))
    for triangle in points[frame.faces[low]]:
        draw.polygon(triangle.ravel().tolist(), fill=255)
    radius = max(1, 0.018 * mask.width / width)
    return (np.asarray(mask.filter(ImageFilter.GaussianBlur(radius)), dtype=np.float32) * 0.14
            + np.asarray(mask.filter(ImageFilter.GaussianBlur(4 * radius)), dtype=np.float32) * 0.21)


def _tint(brightness, rgb):
    # Avoid two full-size floating-point RGB buffers in the worker.
    result = np.empty((*brightness.shape, 3), dtype=np.uint8)
    for channel, offset in enumerate(rgb):
        result[:, :, channel] = np.clip(brightness + offset, 0, 255)
    return result


def _floor_texture(frame, width, depth, tiled=False):
    u, v = _grid(1536, 1024)
    x, z = (u - 0.5) * float(width), (v - 0.5) * float(depth)
    shade = 19 * u - 10 * v - _shadow_mask(frame, width, depth)
    if tiled:
        return _tint(shade - 20 * _seams(x, z, 0.6, 0.6, width / 1536), (190, 187, 181))
    # Staggered oak boards.
    boards = (x + 0.38 * z) / 0.21
    grain = np.sin(boards * 49 + np.sin(z * 3 + boards) * 2)
    seam = (np.mod(boards, 1) < 0.023) | (np.mod(z + np.floor(boards) * 0.81, 1.9) < 0.008)
    return _tint(9 * np.sin(np.floor(boards) * 23.4) + 3 * grain - seam * 16 + shade, (178, 158, 135))


def _seams(x, y, tile_x, tile_y, pixel):
    """Grout lines, at least one pixel wide."""
    line = max(0.004, 1.3 * pixel)
    return ((np.mod(x, tile_x) < line) | (np.mod(y, tile_y) < line)).astype(np.float32)


def _wall_texture():
    u, v = _grid(1024, 768)
    # A grazing wash of light on plaster and a soft skirting shadow.
    x = u - 0.19 * v
    sun = _band(x, 0.02, 0.27, 0.026) + _band(x, 0.31, 0.24, 0.027)
    tone = 32 * sun * (1 - v) + 21 * u - 25 * np.exp(-v * 35) - 10 * v
    return _tint(tone, (184, 178, 169))


def _tile_wall(width, height, dark=False):
    """Large porcelain tiles, 0.6 by 1.2 m."""
    u, v = _grid(1536, 1024)
    x, y = u * float(width), v * float(height)
    number = np.floor(x / 0.6) * 7.3 + np.floor(y / 1.2) * 3.1
    tone = 3 * np.sin(number) + 9 * u - 5 * v - (16 if dark else 22) * _seams(x, y, 0.6, 1.2, width / 1536)
    return _tint(tone, (118, 113, 107) if dark else (204, 200, 193))


def _plain(rgb):
    return np.full((8, 8, 3), rgb, dtype=np.uint8)


def framed_plan(bounds, params, thickness):
    """Room description for the older framed walls, whose glass runs along the edges of the model."""
    (x0, low, z0), (x1, _, z1) = bounds
    half, shape, left = thickness / 2, params.get("shape", "Прямая"), params.get("shape_side") == "left"
    x0, x1, z0, z1 = x0 + half, x1 - half, z0 + half, z1 - half
    if shape == "П-образная":
        path = [(x0, z0), (x0, z1), (x1, z1), (x1, z0)]
    elif shape == "Г-образная":
        path = [(x0, z0), (x0, z1), (x1, z1)] if left else [(x0, z1), (x1, z1), (x1, z0)]
    else:
        path = [(x0 - half, (z0 + z1) / 2), (x1 + half, (z0 + z1) / 2)]
    return {"place": params.get("place") or "room", "shape": shape, "side": "left" if left else "right",
            "path": path, "floor": float(low), "base": 0.0, "on_bath": False, "free_end": False,
            "top": float(bounds[1][1] - low), "depth": float(z1 - z0)}


def _room_walls(plan, reach):
    """(centre, size, axes, inward normal, dark) of the walls that hold the glass. X right, Y up, Z to the viewer."""
    path, floor, bath = plan["path"], plan["floor"], plan["place"] == "bathroom"
    (x0, z0), (x1, z1) = path[0], path[-1]
    height, thick = plan["top"] + reach, 0.14
    middle = floor + height / 2
    walls = []

    def across(a, b, z, dark=False, low=floor, toward=1):
        """Wall along X whose visible face is at z."""
        walls.append((((a + b) / 2, (low + floor + height) / 2, z - toward * thick / 2),
                      (abs(b - a), floor + height - low, thick), (0, 1), (0, 0, toward), dark))

    def along(x, a, b, inward, dark=False):
        """Wall along Z whose visible face is at x."""
        walls.append(((x - inward * thick / 2, middle, (a + b) / 2), (thick, height, abs(b - a)), (2, 1),
                      (inward, 0, 0), dark))

    if plan["shape"] == "Прямая":
        inside = z0 - (plan["depth"] or 0.95) if bath else z0 - 2.6
        # The glass fills an opening. Its reveal ends just in front of the glass, so the profile stays visible.
        face = z0 + 0.024
        if plan["free_end"]:
            across(x0 - reach, x0, face)
            along(x0, inside, face - thick, 1)
            across(x0, x0 + reach * 2, inside, True)
            return walls
        across(x0 - reach, x0, face)
        across(x1, x1 + reach, face)
        if bath:
            along(x0, inside, face - thick, 1)
            along(x1, inside, face - thick, -1)
        else:
            across(x0, x1, face, low=floor + plan["top"])
        across(x0 - (0 if bath else reach), x1 + (0 if bath else reach), inside, bath)
        return walls
    if plan["shape"] == "П-образная":
        across(x0 - reach, x1 + reach, z0)
        return walls
    left = plan["side"] == "left"
    side_x, back, front = (x1, z0, z1) if left else (x0, z1, z0)
    toward = -1 if left else 1
    along(side_x, back, front + reach, toward)
    across(side_x, side_x + toward * reach * 2, back)
    return walls


def _bases(plan):
    """Shower tray or bath under the glass, as (centre, size, colour)."""
    floor, base = plan["floor"], plan["base"]
    if not base:
        return []
    xs, zs = zip(*plan["path"])
    x0, x1, front, back = min(xs), max(xs), max(zs), max(zs) - plan["depth"]
    if plan["free_end"]:
        x1 = max(x1, x0 + 1.7)
    edge = 0.04
    x0, x1, front = x0 - edge, x1 + edge, front + edge
    white, stone = (206, 206, 203), (160, 156, 149)
    if not plan["on_bath"]:
        return [(((x0 + x1) / 2, floor + base / 2, (front + back) / 2), (x1 - x0, base, front - back), stone)]
    rim, low = 0.09, base - 0.30
    pieces = [((x0, x1), (floor, floor + low), (back, front))]
    pieces += [((x0, x1), (floor + low, floor + base), z) for z in ((front - rim, front), (back, back + rim))]
    pieces += [(x, (floor + low, floor + base), (back + rim, front - rim)) for x in ((x0, x0 + rim), (x1 - rim, x1))]
    return [(tuple((a + b) / 2 for a, b in piece), tuple(b - a for a, b in piece), white) for piece in pieces]


def add_room(scene, frame, yaw, half_width, half_height, tilt, plan=None):
    """Build the room around the product. Walls between the camera and the glass are left out."""
    model = frame.copy()
    model.apply_transform(yaw.T)
    tiled = bool(plan) and plan["place"] == "bathroom"
    base = plan["floor"] if plan else model.bounds[0, 1]
    width = 2.6 * half_width
    height = 3 * half_height

    def surface(size, center, axes, pixels, turn=None):
        mesh = trimesh.creation.box(extents=size)
        uv = mesh.vertices[:, axes] / np.array(size)[list(axes)] + 0.5
        mesh.apply_translation(center)
        if turn is not None:
            mesh.apply_transform(turn)
        # Half of the light is built in, so walls that face away from the lamps do not turn dark.
        scene.add(_textured_mesh(mesh, 0.998 * uv + 0.001, pixels, roughnessFactor=0.96, baseColorFactor=[0.5] * 3 + [1.0],
                                 emissiveTexture=Image.fromarray(pixels), emissiveFactor=[0.56] * 3))

    hidden = not plan
    if plan:
        reach = 1.6 * max(half_width, half_height) + 0.6
        camera = yaw[:3, :3] @ np.array([0.0, 0.0, 1.0])
        for center, size, axes, normal, dark in _room_walls(plan, reach):
            if np.dot(normal, camera) < 0.05:
                hidden = True
                continue
            wide, high = size[axes[0]], size[1]
            surface(size, center, axes, _tile_wall(wide, high, dark) if tiled else _wall_texture())
            if not tiled and center[1] - high / 2 <= base + 0.01:
                skirting = [wide, 0.085, wide]
                skirting[0 if axes[0] == 2 else 2] = size[0 if axes[0] == 2 else 2] + 0.03
                surface(skirting, (center[0], base + 0.0425, center[2]), axes, _plain((150, 142, 131)))
        for center, size, colour in _bases(plan):
            surface(size, center, (0, 1), _plain(colour))
        hidden = hidden and plan["shape"] != "Прямая"
    depth = model.extents[2] + 3.2 * half_height / np.sin(abs(tilt))
    surface((width, 0.04, depth), [0, base - 0.02, 0], (0, 2), _floor_texture(model, width, depth, tiled), yaw)
    if hidden:
        # The view from inside: the far side of the room closes the picture.
        wall_z = model.bounds[0, 2] - half_height * 0.86
        surface((width, height, 0.04), [0, base + height / 2, wall_z], (0, 1),
                _tile_wall(width, height) if tiled else _wall_texture(), yaw)
        if not tiled:
            surface((width, 0.085, 0.025), [0, base + 0.0425, wall_z + 0.0325], (0, 1), _plain((150, 142, 131)), yaw)
