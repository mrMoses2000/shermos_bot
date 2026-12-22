"""Procedural materials for the orthographic catalogue. Dimensions in metres."""

import numpy as np
import OpenGL
import pyrender
import trimesh
from PIL import Image, ImageDraw, ImageFilter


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
    if str(params.get("glass_type_id", params.get("glass_type"))) in ("4", "glass_4"):
        # Approximate the highlights on vertical flutes. The pitch is illustrative.
        wave = np.sin(u * 2 * np.pi * min(440, width / 0.022))
        tone += 0.14 * wave
        alpha += 0.11 * wave

    matting = params.get("matting")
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
    elevation = y - y.min()
    points = np.column_stack(((0.5 + (x - 0.58 * elevation) / width) * mask.width,
                              (0.5 - (z - 0.34 * elevation) / depth) * mask.height))
    for triangle in points[frame.faces]:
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


def _floor_texture(frame, width, depth):
    u, v = _grid(1536, 1024)
    x, z = (u - 0.5) * float(width), (v - 0.5) * float(depth)
    # Staggered oak boards.
    boards = (x + 0.38 * z) / 0.21
    grain = np.sin(boards * 49 + np.sin(z * 3 + boards) * 2)
    seam = (np.mod(boards, 1) < 0.023) | (np.mod(z + np.floor(boards) * 0.81, 1.9) < 0.008)
    values = (9 * np.sin(np.floor(boards) * 23.4) + 3 * grain - seam * 16
              + 19 * u - 10 * v - _shadow_mask(frame, width, depth))
    return _tint(values, (178, 158, 135))


def _wall_texture():
    u, v = _grid(1024, 768)
    # A grazing wash of light on plaster and a soft skirting shadow.
    x = u - 0.19 * v
    sun = _band(x, 0.02, 0.27, 0.026) + _band(x, 0.31, 0.24, 0.027)
    tone = 32 * sun * (1 - v) + 21 * u - 25 * np.exp(-v * 35) - 10 * v
    return _tint(tone, (184, 178, 169))


def add_room(scene, frame, yaw, half_width, half_height, tilt):
    """Build a camera-facing set around the model without affecting its bounds."""
    model = frame.copy()
    model.apply_transform(yaw.T)
    base = model.bounds[0, 1]
    width = 2.2 * half_width
    depth = model.extents[2] + 2.1 * half_height / np.sin(abs(tilt))
    wall_z = model.bounds[0, 2] - half_height * 0.86
    height = 2.5 * half_height

    def surface(size, center, axes, pixels):
        mesh = trimesh.creation.box(extents=size)
        uv = mesh.vertices[:, axes] / np.array(size)[list(axes)] + 0.5
        mesh.apply_translation(center)
        mesh.apply_transform(yaw)
        scene.add(_textured_mesh(mesh, 0.998 * uv + 0.001, pixels, roughnessFactor=0.96))

    surface((width, 0.04, depth), [0, base - 0.02, 0], (0, 2), _floor_texture(model, width, depth))
    surface((width, height, 0.04), [0, base + height / 2, wall_z], (0, 1), _wall_texture())
    trim = trimesh.creation.box(extents=(width, 0.085, 0.025))
    trim.apply_translation([0, base + 0.0425, wall_z + 0.0325])
    trim.apply_transform(yaw)
    material = pyrender.MetallicRoughnessMaterial(
        baseColorFactor=[0.53, 0.50, 0.46, 1.0], metallicFactor=0, roughnessFactor=0.94
    )
    scene.add(pyrender.Mesh.from_trimesh(trim, material=material, smooth=False))
