"""Draw a realistic room with the partition. Runs inside Blender, not in the bot:

    blender -b --factory-startup -P scene.py -- job.json out.png [width] [samples]

`layout.build` gives exact parts, this file adds materials, the room, light and a camera.
"""
import json
import sys
import time
from math import cos, pi, radians, sin
from pathlib import Path

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
from layout import build, look_of, shade, tuned  # noqa: E402

args = sys.argv[sys.argv.index("--") + 1:]
JOB, OUT = json.loads(Path(args[0]).read_text(encoding="utf-8")), args[1]
WIDTH, SAMPLES = int(args[2]) if len(args) > 2 else 1200, int(args[3]) if len(args) > 3 else 48
P = build(JOB["details"])
# The closed and the open picture have one room and one camera, so both are planned for the doors in both places.
BOTH = [build({**JOB["details"], "view": view})["parts"] for view in ("closed", "open") if JOB["details"].get("view")]
MOVING = [part for pair in zip(*BOTH) if pair[0] != pair[1] for part in pair]
bpy.ops.wm.read_factory_settings(use_empty=True)
SCENE = bpy.context.scene


# ---------------------------------------------------------------- materials

def material(name, color, rough=0.5, metal=0.0, **extra):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    p = next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    p.inputs["Base Color"].default_value = (*color[:3], 1)
    p.inputs["Roughness"].default_value = rough
    p.inputs["Metallic"].default_value = metal
    for key, value in extra.items():
        p.inputs[key.replace("_", " ")].default_value = value
    return m


def nodes(m):
    t = m.node_tree
    p = next(n for n in t.nodes if n.type == "BSDF_PRINCIPLED")
    o = next(n for n in t.nodes if n.type == "OUTPUT_MATERIAL")
    return t.nodes, t.links, p, o


def glow(name, color, strength):
    m = material(name, (0, 0, 0), 1)
    _, _, p, _ = nodes(m)
    p.inputs["Emission Color"].default_value = (*color, 1)
    p.inputs["Emission Strength"].default_value = strength
    return m


def pass_light(m, tint):
    """Shadow and diffuse rays go straight through. It keeps rooms bright and removes noise."""
    n, l, p, o = nodes(m)
    path, clear, mix, either = (n.new(x) for x in (
        "ShaderNodeLightPath", "ShaderNodeBsdfTransparent", "ShaderNodeMixShader", "ShaderNodeMath"))
    either.operation = "MAXIMUM"
    clear.inputs[0].default_value = (*tint, 1)
    source = o.inputs["Surface"].links[0].from_socket
    l.new(path.outputs["Is Shadow Ray"], either.inputs[0])
    l.new(path.outputs["Is Diffuse Ray"], either.inputs[1])
    l.new(either.outputs[0], mix.inputs[0])
    l.new(source, mix.inputs[1])
    l.new(clear.outputs[0], mix.inputs[2])
    l.new(mix.outputs[0], o.inputs["Surface"])
    return m


def listed(kind, code):
    """Colour by the price list of the day of the order. None: the job does not name it."""
    return ((JOB.get("materials") or {}).get(f"{kind}_{code}") or {}).get("color")


def seen(kind, code):
    return shade(kind, code, listed(kind, code))


def glass(code):
    tint, look = seen("glass", code), look_of(JOB["details"], "glass", code)
    if look == "matte":  # Light goes through the pane to the frost behind it and back, so a full tint would be nearly black.
        tint = tuple(clear * (part / clear) ** 0.5 for part, clear in zip(tint, shade("glass", "1", None)))
    m = material("glass", tint, 0.0, Transmission_Weight=1.0, IOR=1.45)
    if look == "fluted":  # Vertical flutes, about 18 mm each.
        n, l, p, _ = nodes(m)
        co, sep, mul, wave, bump = (n.new(x) for x in (
            "ShaderNodeTexCoord", "ShaderNodeSeparateXYZ", "ShaderNodeMath", "ShaderNodeMath", "ShaderNodeBump"))
        mul.operation, wave.operation = "MULTIPLY", "SINE"
        mul.inputs[1].default_value = 2 * pi / 0.018
        bump.inputs["Strength"].default_value, bump.inputs["Distance"].default_value = 1.0, 0.0022
        l.new(co.outputs["Object"], sep.inputs[0])
        l.new(sep.outputs[0], mul.inputs[0])
        l.new(mul.outputs[0], wave.inputs[0])
        l.new(wave.outputs[0], bump.inputs["Height"])
        l.new(bump.outputs[0], p.inputs["Normal"])
        p.inputs["Roughness"].default_value = 0.04
    return pass_light(m, tint)


def matte():
    m = material("matte", (0.875, 0.905, 0.895), 0.62, Transmission_Weight=0.62, IOR=1.2)
    return pass_light(m, (0.66, 0.68, 0.675))


def metal(code=None):
    if (code or P["metal"]) == "4" and P["kind"] == "plan" and look_of(JOB["details"], "frame", "4") == "metal":
        share = tuned("frame", "4", listed("frame", "4"))  # Brushed dark bronze, as designers draw it, while it is still a bronze.
        return material("metal", tuple(share * dark + (1 - share) * now for dark, now in zip((0.20, 0.145, 0.10), seen("frame", "4"))), 0.34, 1.0)
    if code:
        return material("metal", shade("frame", code, None), 0.28, 1.0)
    code, look = P["metal"], look_of(JOB["details"], "frame", P["metal"])
    finish = {"matte": (0.42, 0.0), "gloss": (0.16, 0.0), "metal": (0.26, 1.0)}[look]
    if look == look_of({}, "frame", code):  # The first colours are tuned by eye.
        first = {"1": (0.36, 0.2), "2": (0.22, 0.0), "3": (0.10 if P["place"] == "bathroom" else 0.32, 1.0), "4": (0.30, 1.0), "5": (0.20, 1.0)}
        finish = first.get(code, finish)
    return material("metal", seen("frame", code), *finish)


def tiles(name, base, vein, size, axis, rough=0.16, grout=(0.55, 0.54, 0.52), veins=0.6, plank=False):
    """Large porcelain slabs with soft veins. `axis` is the direction the surface looks at."""
    m = material(name, base, rough)
    n, l, p, _ = nodes(m)
    co, sep, plane, brick, warp, noise, edge, ramp, mix, cloud, tone, bump = (n.new(x) for x in (
        "ShaderNodeTexCoord", "ShaderNodeSeparateXYZ", "ShaderNodeCombineXYZ", "ShaderNodeTexBrick",
        "ShaderNodeMapping", "ShaderNodeTexNoise", "ShaderNodeMath", "ShaderNodeValToRGB", "ShaderNodeMix",
        "ShaderNodeTexNoise", "ShaderNodeMix", "ShaderNodeBump"))
    first, second = {"x": (1, 2), "y": (0, 2), "z": (0, 1)}[axis]
    l.new(co.outputs["Object"], sep.inputs[0])
    l.new(sep.outputs[first], plane.inputs[0])
    l.new(sep.outputs[second], plane.inputs[1])
    brick.offset, brick.offset_frequency = (0.5, 2) if plank else (0.0, 1)
    for key, value in {"Scale": 1, "Mortar Size": 0.0014, "Mortar Smooth": 0.1, "Brick Width": size[0],
                       "Row Height": size[1], "Bias": 0}.items():
        brick.inputs[key].default_value = value
    brick.inputs["Color1"].default_value = (1, 1, 1, 1)
    brick.inputs["Color2"].default_value = (0.90, 0.90, 0.90, 1) if not plank else (0.72, 0.70, 0.68, 1)
    brick.inputs["Mortar"].default_value = (*grout, 1)
    l.new(plane.outputs[0], brick.inputs["Vector"])
    warp.inputs["Rotation"].default_value = (0, 0, 0.6 if not plank else 0)
    warp.inputs["Scale"].default_value = (1.0, 2.1, 1) if not plank else (1.0, 24, 1)
    l.new(plane.outputs[0], warp.inputs["Vector"])
    l.new(warp.outputs[0], noise.inputs["Vector"])
    noise.inputs["Scale"].default_value, noise.inputs["Detail"].default_value = (0.8, 12) if not plank else (2.6, 8)
    noise.inputs["Distortion"].default_value = 0.7 if not plank else 0.4
    # Veins follow the middle value of the noise, so they come out as thin winding lines.
    edge.operation = "PINGPONG"
    edge.inputs[1].default_value = 0.5
    l.new(noise.outputs[0], edge.inputs[0])
    e = ramp.color_ramp.elements
    e[0].position, e[1].position = (0.482, 0.5) if not plank else (0.2, 0.5)
    e[0].color, e[1].color = (0, 0, 0, 1), (veins, veins, veins, 1)
    l.new(edge.outputs[0], ramp.inputs[0])
    mix.data_type, tone.data_type, tone.blend_type = "RGBA", "RGBA", "MULTIPLY"
    mix.inputs[6].default_value, mix.inputs[7].default_value = (*base, 1), (*vein, 1)
    l.new(ramp.outputs[0], mix.inputs[0])
    tone.inputs[0].default_value = 1
    l.new(mix.outputs[2], tone.inputs[6])
    l.new(brick.outputs["Color"], tone.inputs[7])
    l.new(tone.outputs[2], p.inputs["Base Color"])
    bump.invert = True
    bump.inputs["Strength"].default_value, bump.inputs["Distance"].default_value = 0.5, 0.0012
    l.new(brick.outputs["Fac"], bump.inputs["Height"])
    l.new(bump.outputs[0], p.inputs["Normal"])
    n.remove(cloud)
    return m


class Tile:
    """One tile design for surfaces that look along x, y and z."""

    def __init__(self, *spec, **extra):
        self.spec, self.extra, self.made = spec, extra, {}

    def __getitem__(self, axis):
        if axis not in self.made:
            self.made[axis] = tiles(f"tile-{axis}", *self.spec, axis, **self.extra)
        return self.made[axis]


# ---------------------------------------------------------------- shapes

def add(obj, mat):
    SCENE.collection.objects.link(obj)
    obj.data.materials.append(mat)
    return obj


def solid(name, verts, faces, mat, smooth=False):
    m = bpy.data.meshes.new(name)
    m.from_pydata(verts, [], faces)
    m.validate()
    if smooth:
        m.shade_smooth()
    return add(bpy.data.objects.new(name, m), mat)


def box(size, center, mat, bevel=0.0, yaw=0.0, name="box"):
    x, y, z = (s / 2 for s in size)
    v = [(a * x, b * y, c * z) for a in (-1, 1) for b in (-1, 1) for c in (-1, 1)]
    f = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    o = solid(name, v, f, mat)
    o.location, o.rotation_euler[2] = center, radians(yaw)
    if bevel:
        b = o.modifiers.new("b", "BEVEL")
        b.width, b.segments = bevel, 3
        o.data.shade_smooth()
        b.harden_normals = True
    return o


def span(x0, x1, y0, y1, z0, z1, mat, bevel=0.0):
    return box((x1 - x0, y1 - y0, z1 - z0), ((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2), mat, bevel)


def rod(a, b, radius, mat, sides=28):
    a, b = Vector(a), Vector(b)
    axis = (b - a).normalized()
    side = axis.orthogonal().normalized()
    other = axis.cross(side)
    ring = [side * cos(2 * pi * k / sides) * radius + other * sin(2 * pi * k / sides) * radius for k in range(sides)]
    v = [tuple(p + r) for p in (a, b) for r in ring]
    f = [(k, (k + 1) % sides, sides + (k + 1) % sides, sides + k) for k in range(sides)]
    o = solid("rod", v, f + [tuple(range(sides))[::-1], tuple(range(sides, 2 * sides))], mat, True)
    split = o.modifiers.new("e", "EDGE_SPLIT")
    split.split_angle = radians(50)
    return o


def pipe(points, radius, mat):
    c = bpy.data.curves.new("pipe", "CURVE")
    c.dimensions, c.bevel_depth, c.bevel_resolution, c.resolution_u = "3D", radius, 5, 16
    s = c.splines.new("BEZIER")
    s.bezier_points.add(len(points) - 1)
    for p, xyz in zip(s.bezier_points, points):
        p.co, p.handle_left_type, p.handle_right_type = xyz, "AUTO", "AUTO"
    return add(bpy.data.objects.new("pipe", c), mat)


def ring(x, y, z, hx, hy, power, count=96):
    out = []
    for k in range(count):
        a = 2 * pi * k / count
        c, s = cos(a), sin(a)
        out.append((x + hx * abs(c) ** (2 / power) * (1 if c > 0 else -1),
                    y + hy * abs(s) ** (2 / power) * (1 if s > 0 else -1), z))
    return out


def loft(rings, mat, bottom=False, top=False):
    count, v = len(rings[0]), [p for r in rings for p in r]
    f = [(i * count + k, i * count + (k + 1) % count, (i + 1) * count + (k + 1) % count, (i + 1) * count + k)
         for i in range(len(rings) - 1) for k in range(count)]
    if bottom:
        f.append(tuple(range(count))[::-1])
    if top:
        f.append(tuple(range(len(v) - count, len(v))))
    o = solid("loft", v, f, mat, True)
    o.modifiers.new("e", "EDGE_SPLIT").split_angle = radians(38)
    return o


def prism(outline, z0, z1, mat_side, mat_top):
    count = len(outline)
    v = [(*p, z) for z in (z0, z1) for p in outline]
    solid("side", v, [(k, (k + 1) % count, count + (k + 1) % count, count + k) for k in range(count)], mat_side)
    solid("top", [(*p, z1) for p in outline], [tuple(range(count))], mat_top)


def lamp(kind, place, energy, color=(1, 1, 1), size=None, aim=None, seen=False, **extra):
    data = bpy.data.lights.new("lamp", kind)
    data.energy, data.color = energy, color
    if size:
        data.shape = "RECTANGLE"
        data.size, data.size_y = size
    for key, value in extra.items():
        setattr(data, key, value)
    o = bpy.data.objects.new("lamp", data)
    SCENE.collection.objects.link(o)
    o.location = place
    if aim:
        o.rotation_euler = Vector(aim).to_track_quat("-Z", "Y").to_euler()
    o.visible_camera = o.visible_glossy = o.visible_transmission = seen
    return o


# ---------------------------------------------------------------- shared materials

GLASS, MATTE, METAL = glass(P["glass"]), matte(), metal()
WHITE = material("ceiling", (0.83, 0.83, 0.82), 0.7)
PAINT = material("paint", (0.76, 0.74, 0.70), 0.88)
CERAMIC = material("ceramic", (0.88, 0.88, 0.87), 0.07)
BLACK = material("black", (0.013, 0.013, 0.014), 0.4)
CHROME = material("chrome", (0.82, 0.83, 0.84), 0.09, 1.0)
WOOD = material("wood", (0.33, 0.20, 0.11), 0.42)
FABRIC = material("fabric", (0.55, 0.52, 0.47), 0.95)
OAK = Tile((0.52, 0.35, 0.21), (0.30, 0.18, 0.10), (1.9, 0.19), rough=0.36, grout=(0.25, 0.22, 0.2), veins=0.75, plank=True)
STONE = Tile((0.44, 0.43, 0.41), (0.30, 0.29, 0.28), (0.6, 0.6), rough=0.34, veins=0.45)
MARBLE = Tile((0.79, 0.775, 0.75), (0.50, 0.475, 0.45), (0.6, 1.2), veins=0.55)
SLATE = Tile((0.30, 0.285, 0.27), (0.17, 0.16, 0.155), (0.6, 1.2), rough=0.28, grout=(0.2, 0.19, 0.18), veins=0.55)
SPOT = glow("spot", (1.0, 0.95, 0.86), 22)
SKY = glow("sky", (0.86, 0.93, 1.0), 5.5)

W, D, TOP, BASE = P["width"], P["depth"], P["top"], P["base"]
CORNER = P["shape"] in ("Г-образная", "Пятиугольная")
LEFT = P["side"] == "left"
# The viewer stands on the side where the door is.
SIDE_DOOR = P["place"] != "bathroom" and P["side_door"]
FLIP = -1 if (CORNER and LEFT) or SIDE_DOOR == "left" or (MOVING and P.get("hinge") == "right") else 1


def mx(x):
    """Mirror a room that has the free glass wall on the left."""
    return W - x if FLIP < 0 else x


def mspan(x0, x1, *rest, **extra):
    a, b = sorted((mx(x0), mx(x1)))
    return span(a, b, *rest, **extra)


def ends(part):
    """Both ends of a part, seen from above."""
    if part["k"] == "rod":
        return [tuple(part["a"][:2]), tuple(part["b"][:2])]
    half, turn = part["s"][0] / 2, radians(part["yaw"])
    return [(part["c"][0] + s * half * cos(turn), part["c"][1] + s * half * sin(turn)) for s in (-1, 1)]


SWEPT = [(mx(x), y) for part in MOVING for x, y in ends(part)]  # A door moves between these points.


def aside(x, half, front):
    """The place for furniture behind y=`front`, `half` as wide: at `x` or further from the partition, where no door comes."""
    return max([x] + [u + half + 0.05 for u, y in SWEPT if y > front - 0.05])


def ribbed():
    """A solid dark insert with diagonal grooves."""
    m = material("panel", (0.022, 0.021, 0.021), 0.42)
    n, l, p, _ = nodes(m)
    co, sep, add, mul, wave, bump = (n.new(x) for x in (
        "ShaderNodeTexCoord", "ShaderNodeSeparateXYZ", "ShaderNodeMath", "ShaderNodeMath", "ShaderNodeMath", "ShaderNodeBump"))
    add.operation, mul.operation, wave.operation = "ADD", "MULTIPLY", "SINE"
    mul.inputs[1].default_value = 2 * pi / 0.020
    bump.inputs["Strength"].default_value, bump.inputs["Distance"].default_value = 1.0, 0.004
    l.new(co.outputs["Object"], sep.inputs[0])
    l.new(sep.outputs[0], add.inputs[0])
    l.new(sep.outputs[2], add.inputs[1])
    l.new(add.outputs[0], mul.inputs[0])
    l.new(mul.outputs[0], wave.inputs[0])
    l.new(wave.outputs[0], bump.inputs["Height"])
    l.new(bump.outputs[0], p.inputs["Normal"])
    return m


MADE = {}


def of_part(name):
    """«glass:3» is a pane of another catalogue glass, «metal:5» another metal."""
    kind, _, code = name.partition(":")
    if not code and kind != "panel":
        return {"glass": GLASS, "matte": MATTE}.get(kind, METAL)
    if name not in MADE:
        MADE[name] = glass(code) if kind == "glass" else ribbed() if kind == "panel" else metal(code)
    return MADE[name]


def partition():
    for part in P["parts"]:
        mat = of_part(part["m"])
        if part["k"] == "rod":
            rod(part["a"], part["b"], part["r"], mat)
        else:
            small = min(part["s"])
            # Panes stay flat: a smoothed edge would bend everything seen through the glass.
            box(part["s"], part["c"], mat, 0 if part["m"].startswith(("glass", "matte")) else min(0.0012, small * 0.2), part["yaw"], part["m"])


def downlights(places, z, energy, mat=SPOT):
    for x, y in places:
        rod((x, y, z - 0.004), (x, y, z + 0.004), 0.043, mat)
        rod((x, y, z - 0.003), (x, y, z + 0.006), 0.055, CHROME)
        lamp("SPOT", (x, y, z - 0.02), energy, (1.0, 0.93, 0.83), aim=(0, 0, -1), spot_size=radians(125),
             spot_blend=0.9, shadow_soft_size=0.05)


# ---------------------------------------------------------------- bathroom

def shower_set(wall_x, inward, y, floor, mat):
    """Rain shower with a hand shower on a side wall."""
    def at(d, t, z):
        return wall_x + inward * d, y + t, floor + z
    rod(at(0.045, 0, 0.98), at(0.045, 0, 2.02), 0.011, mat)
    pipe([at(0.045, 0, 2.0), at(0.06, 0, 2.05), at(0.10, 0, 2.065), at(0.36, 0, 2.065), at(0.385, 0, 2.05), at(0.39, 0, 2.0)], 0.010, mat)
    rod(at(0.39, 0, 1.975), at(0.39, 0, 1.987), 0.115, mat, 64)
    rod(at(0, 0, 1.72), at(0.05, 0, 1.72), 0.012, mat)
    box((0.055, 0.27, 0.05), at(0.05, 0, 0.98), mat, 0.008)
    for t in (-0.075, 0.075):
        rod(at(0, t, 0.98), at(0.03, t, 0.98), 0.024, mat)
    rod(at(0.07, 0, 1.40), at(0.12, 0, 1.52), 0.011, mat)
    rod(at(0.115, 0, 1.51), at(0.135, 0, 1.52), 0.044, mat, 48)
    pipe([at(0.05, 0.02, 0.96), at(0.08, 0.04, 0.62), at(0.10, 0.09, 0.45), at(0.11, 0.12, 0.62), at(0.085, 0.05, 1.1), at(0.07, 0, 1.40)], 0.006, mat)


def toilet(x, wall_y):
    """Wall-hung toilet that looks at the viewer."""
    y = wall_y - 0.27
    loft([ring(x, y + 0.05, 0.14, 0.10, 0.17, 3), ring(x, y + 0.02, 0.24, 0.155, 0.235, 3),
          ring(x, y, 0.37, 0.18, 0.265, 2.8), ring(x, y, 0.40, 0.18, 0.265, 2.8)], CERAMIC, True, True)
    loft([ring(x, y - 0.002, 0.405, 0.184, 0.268, 2.8), ring(x, y - 0.002, 0.428, 0.182, 0.266, 2.8),
          ring(x, y - 0.002, 0.436, 0.165, 0.248, 2.8)], CERAMIC, True, True)
    box((0.24, 0.012, 0.16), (x, wall_y - 0.006, 0.98), METAL, 0.004)


def vanity(x, wall_y, width=0.75):
    span(x - width / 2, x + width / 2, wall_y - 0.46, wall_y, 0.42, 0.80, WOOD, 0.004)
    span(x - width / 2 - 0.004, x + width / 2 + 0.004, wall_y - 0.465, wall_y, 0.80, 0.822, MARBLE["z"], 0.003)
    y = wall_y - 0.24
    loft([ring(x, y, 0.822, 0.17, 0.125, 3.2), ring(x, y, 0.945, 0.215, 0.16, 3.2), ring(x, y, 0.95, 0.208, 0.153, 3.2),
          ring(x, y, 0.94, 0.198, 0.143, 3.2), ring(x, y, 0.86, 0.13, 0.09, 3)], CERAMIC, True, True)
    rod((x, wall_y - 0.05, 0.82), (x, wall_y - 0.05, 1.10), 0.013, METAL)
    rod((x, wall_y - 0.05, 1.09), (x, wall_y - 0.19, 1.09), 0.011, METAL)
    halo = glow("halo", (1.0, 0.84, 0.62), 5)
    box((0.60, 0.008, 0.80), (x, wall_y - 0.012, 1.60), halo)
    mirror = material("mirror", (0.9, 0.9, 0.9), 0.0, 1.0)
    box((0.58, 0.012, 0.78), (x, wall_y - 0.034, 1.60), mirror, 0.002)


def bath(x0, x1, depth):
    front = -0.045
    x, y, hx, hy = (x0 + x1) / 2, (front + depth) / 2, (x1 - x0) / 2, (depth - front) / 2
    # Both panels stand back from the rim by the same 12 mm and meet at the corner.
    side = mx(W) + FLIP * 0.033 if CORNER else None
    left, right = (x0, side) if CORNER and FLIP > 0 else (side, x1) if CORNER else (x0, x1)
    span(left, right, front + 0.012, front + 0.03, 0, BASE - 0.025, STONE["y"])
    if CORNER:
        span(min(side, side - FLIP * 0.018), max(side, side - FLIP * 0.018), front + 0.03, depth, 0, BASE - 0.025, STONE["x"])
    rim = 0.055 + 0.07 * P["kind"].startswith("sliding")  # Sliding doors stand on the rim behind the fixed glass.
    loft([ring(x, y, BASE - 0.03, hx, hy, 60), ring(x, y, BASE - 0.004, hx, hy, 60), ring(x, y, BASE - 0.0005, hx - 0.004, hy - 0.004, 40),
          ring(x, y, BASE - 0.0005, hx - rim, hy - rim, 7), ring(x, y, BASE - 0.012, hx - rim - 0.02, hy - rim - 0.017, 6),
          ring(x, y, 0.24, hx - rim - 0.115, hy - rim - 0.075, 5), ring(x, y, 0.17, hx - rim - 0.175, hy - rim - 0.125, 4)],
         CERAMIC, False, True)


def outline(margin):
    """Glass path moved outwards, closed along the room walls."""
    points, normals = P["points"], []
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        length = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
        normals.append(((y1 - y0) / length, -(x1 - x0) / length))
    out = []
    for index, (x, y) in enumerate(points):
        around = [normals[i] for i in (index - 1, index) if 0 <= i < len(normals)]
        nx, ny = (sum(c) / len(around) for c in zip(*around))
        scale = margin / (nx * nx + ny * ny)
        out.append((x + nx * scale, y + ny * scale))
    if CORNER:
        out.append((mx(0), D))
    elif len(points) == 2:
        out += [(points[1][0], D), (points[0][0], D)]
    return out


SIDE_WALLS = []  # Of a bathroom, with the x of the side that looks into the room.


def bathroom():
    closed = P["shape"] == "Прямая" and not P["free_end"]
    three = P["shape"] == "П-образная"
    x0, x1, front = (-0.95 if three else 0.0), W + (1.75 if CORNER else 1.3), -3.2
    if P["kind"] == "plan":  # Up to three metres high: the camera stands further away.
        x1, front = W + (3.4 if CORNER else 1.7), -4.6
    door = P.get("side_door")  # The viewer goes round to the wall with the door, from the front he would see its edge only.
    if door == "left" and three:
        x0 = -2.2
    elif door:
        x1 = max(x1, W + 2.2)
    screen = P["free_end"] and P["on_bath"]
    tub_end = max(1.7, W) if screen else W
    niche = closed or (screen and mx(EYE.x) + 0.35 > tub_end)  # The room goes on beside the bath, the viewer stands there.
    if screen and not niche:
        x1 = tub_end
    else:
        x0, x1 = min(x0, mx(EYE.x) - 0.35) if three else 0.0, max(x1, tub_end + 1.3, mx(EYE.x) + 0.35)
    front = min(front, EYE.y - 0.35)
    ceiling = max(2.62, TOP + 0.30) if P["gap"] is None else TOP + max(0.015, P["gap"])
    mspan(x0 - 0.3, x1 + 0.3, front, D + 0.1, -0.1, 0, STONE["z"])
    mspan(x0, x1, front, D, ceiling, ceiling + 0.1, WHITE)
    mspan(x0, x1, D, D + 0.1, 0, ceiling, SLATE["y"] if closed or P["free_end"] else MARBLE["y"])
    if CORNER:  # Darker tile inside the cabin, as on most of the real jobs.
        mspan(x0, W + 0.055, D - 0.004, D, 0, ceiling, SLATE["y"])
    SIDE_WALLS.append((mspan(x0 - 0.1, x0, front, D, 0, ceiling, MARBLE["x"]), mx(x0)))
    SIDE_WALLS.append((mspan(x1, x1 + 0.1, front, D, 0, ceiling, MARBLE["x"]), mx(x1)))
    mspan(x0, x1, front - 0.1, front, 0, ceiling, PAINT).visible_camera = False
    if niche:  # A solid block stands next to the opening.
        mspan(tub_end, x1, 0.0, D, 0, ceiling, MARBLE["y"])
        mspan(tub_end - 0.002, tub_end, 0.0, D, 0, ceiling, MARBLE["x"])
    if P["on_bath"]:
        bath(*sorted((mx(0), mx(tub_end + (0.045 if CORNER else 0)))), D)
    elif BASE:
        prism(outline(0.055), 0, BASE, STONE["y"], STONE["z"])
    tap = BASE if not P["on_bath"] else 0.35
    if three:
        shower_set(0.0, 1, D * 0.5, tap, METAL) if D < 0.6 else back_shower(W / 2, tap)
    else:
        shower_set(mx(0), FLIP, D * 0.52, tap, METAL)
    if not P["on_bath"]:
        mspan(0.14, min(W - 0.14, 0.84), D - 0.16, D - 0.09, BASE - 0.002, BASE + 0.002, CHROME)
    if CORNER:
        toilet(mx(aside(W + 0.66, 0.19, D - 0.55)), D)
    elif niche:
        vanity(mx(aside(tub_end + 0.62, 0.38, -0.47)), 0.0)
    elif three:
        toilet(aside(W + (0.9 if door == "right" else 0.5), 0.19, D - 0.55), D)  # Not in the way of a door in this wall.
    elif x1 > W + 0.7 and not P["on_bath"]:
        toilet(W + 0.52, D)
    spots = [(mx(W * 0.5), D * 0.5), (mx(W * 0.5), -0.75), (mx(W + 0.8), min(D * 0.4, 0.5) if not niche else -0.75),
             (mx(W * 0.5), -2.0), (mx(W + 0.8), -2.0)]
    downlights(spots, ceiling, 38)
    lamp("AREA", (mx((x0 + x1) / 2), -1.3, ceiling - 0.05), 20, (1, 0.96, 0.91), (1.6, 1.8), (0, 0, -1))


def back_shower(x, floor):
    rod((x, D - 0.045, floor + 0.98), (x, D - 0.045, floor + 2.02), 0.011, METAL)
    pipe([(x, D - 0.045, floor + 2.0), (x, D - 0.10, floor + 2.065), (x, D - 0.36, floor + 2.065), (x, D - 0.39, floor + 2.0)], 0.010, METAL)
    rod((x, D - 0.39, floor + 1.975), (x, D - 0.39, floor + 1.987), 0.115, METAL, 64)
    box((0.27, 0.055, 0.05), (x, D - 0.05, floor + 0.98), METAL, 0.008)


# ---------------------------------------------------------------- rooms and offices

def window(x0, x1, y, z0, z1, power=60):
    """Bright window in a wall that looks along y."""
    span(x0, x1, y - 0.004, y, z0, z1, SKY)
    for x in (x0, (x0 + x1) / 2, x1):
        span(x - 0.03, x + 0.03, y - 0.05, y, z0, z1, WHITE, 0.004)
    for z in (z0, z1):
        span(x0 - 0.03, x1 + 0.03, y - 0.05, y, z - 0.03, z + 0.03, WHITE, 0.004)
    lamp("AREA", ((x0 + x1) / 2, y - 0.08, (z0 + z1) / 2), power * (x1 - x0), (0.90, 0.95, 1.0), (x1 - x0, z1 - z0), (0, -1, -0.08))


def sofa(x, back, table=True):
    box((2.0, 0.86, 0.24), (x, back - 0.50, 0.30), FABRIC, 0.05)
    for s in (-0.47, 0.47):
        box((0.92, 0.72, 0.16), (x + s, back - 0.55, 0.49), FABRIC, 0.06)
        box((0.92, 0.20, 0.46), (x + s, back - 0.18, 0.70), FABRIC, 0.08)
    for s in (-1.06, 1.06):
        box((0.18, 0.86, 0.50), (x + s, back - 0.50, 0.35), FABRIC, 0.06)
    if not table:
        return
    rod((x, back - 1.55, 0.36), (x, back - 1.55, 0.39), 0.36, WOOD, 72)
    rod((x, back - 1.55, 0.0), (x, back - 1.55, 0.36), 0.03, BLACK)


def bed(x, back, wide):
    """The glass stands at 0, the wall at `back`. A double bed is 2.1 m long, in a small room it went through the glass."""
    linen = material("linen", (0.80, 0.78, 0.74), 0.95)
    if back < 2.5 or wide < 2.0:
        if back < 1.4 or wide < 2.2:
            return chair(x, back - 0.45, 180)
        # A single bed along the wall.
        box((2.06, 0.94, 0.26), (x, back - 0.49, 0.20), FABRIC, 0.03)
        box((2.00, 0.90, 0.20), (x, back - 0.49, 0.42), linen, 0.07)
        box((1.30, 0.96, 0.08), (x + 0.32, back - 0.49, 0.50), material("plaid", (0.24, 0.29, 0.29), 0.95), 0.038)
        box((0.40, 0.62, 0.15), (x - 0.76, back - 0.47, 0.58), linen, 0.07)
        for s in (-0.22, 0.30, 0.78):
            box((0.44, 0.15, 0.40), (x + s, back - 0.12, 0.72), FABRIC, 0.06)
        return
    box((1.75, 0.10, 1.05), (x, back - 0.06, 0.55), FABRIC, 0.04)
    box((1.68, 2.0, 0.26), (x, back - 1.1, 0.20), FABRIC, 0.03)
    box((1.62, 1.95, 0.22), (x, back - 1.1, 0.43), linen, 0.08)
    box((1.72, 1.25, 0.10), (x, back - 1.45, 0.52), material("plaid", (0.24, 0.29, 0.29), 0.95), 0.045)
    for s in (-0.41, 0.41):
        box((0.66, 0.42, 0.17), (x + s, back - 0.38, 0.61), linen, 0.08)
    for s in (-1.15, 1.15) if wide > 2.9 else ():
        box((0.42, 0.38, 0.42), (x + s, back - 0.22, 0.25), WOOD, 0.008)
        rod((x + s, back - 0.22, 0.46), (x + s, back - 0.22, 0.62), 0.012, BLACK)
        rod((x + s, back - 0.22, 0.62), (x + s, back - 0.22, 0.80), 0.10, glow("lampshade", (1.0, 0.78, 0.5), 2.4), 40)


def kitchen(x0, x1, back):
    front = material("facade", (0.17, 0.21, 0.19), 0.45)
    count = max(3, round((x1 - x0) / 0.6))
    step = (x1 - x0) / count
    for k in range(count):
        a = x0 + k * step
        span(a + 0.002, a + step - 0.002, back - 0.60, back, 0.10, 0.88, front, 0.003)
        span(a + 0.002, a + step - 0.002, back - 0.34, back, 1.50, 2.25, front, 0.003)
        span(a + step * 0.3, a + step * 0.7, back - 0.615, back - 0.60, 0.80, 0.812, METAL)
    span(x0, x1, back - 0.62, back, 0.88, 0.918, MARBLE["z"], 0.003)
    span(x0, x1, back - 0.012, back, 0.918, 1.50, MARBLE["y"])
    lamp("AREA", ((x0 + x1) / 2, back - 0.20, 1.48), 14, (1, 0.84, 0.62), (x1 - x0, 0.05), (0, 0, -1))
    if back < 2.5 or x1 - x0 < 2.0:  # No room for a table in front of the glass.
        return
    x = (x0 + x1) / 2
    rod((x, back - 1.75, 0.72), (x, back - 1.75, 0.75), 0.50, WOOD, 72)
    rod((x, back - 1.75, 0), (x, back - 1.75, 0.72), 0.04, BLACK)
    for s in (-1, 1):
        chair(x + s * 0.68, back - 1.75, 90 * s)


def chair(x, y, yaw=0):
    """Yaw 0 looks along +y, the back stands behind the sitter."""
    a = radians(yaw)

    def at(u, v, z):
        return x + u * cos(a) - v * sin(a), y + u * sin(a) + v * cos(a), z
    box((0.44, 0.44, 0.05), at(0, 0, 0.46), FABRIC, 0.02, yaw)
    box((0.42, 0.04, 0.40), at(0, -0.21, 0.72), FABRIC, 0.018, yaw)
    for u in (-0.18, 0.18):
        for v in (-0.18, 0.18):
            rod(at(u, v, 0), at(u, v, 0.45), 0.011, BLACK)


def meeting(x, y, length, both=True):
    span(x - length / 2, x + length / 2, y - 0.45, y + 0.45, 0.72, 0.75, WOOD, 0.006)
    for s in (-1, 1):
        span(x + s * (length / 2 - 0.35) - 0.03, x + s * (length / 2 - 0.35) + 0.03, y - 0.32, y + 0.32, 0, 0.72, BLACK, 0.004)
    count = max(2, int(length / 0.7))
    for k in range(count):
        u = x - length / 2 + length * (k + 0.5) / count
        chair(u, y - 0.72, 0)
        if both:
            chair(u, y + 0.72, 180)
    for s in (-0.3, 0.45):
        box((0.33, 0.23, 0.012), (x + s, y, 0.757), CHROME, 0.004)
        box((0.33, 0.008, 0.22), (x + s, y + 0.13, 0.86), BLACK, 0.003)


def bath_end():
    """A fixed screen between the end of a bath and a washstand, both along the left wall."""
    # A large screen moves the viewer back, so the room grows with it. Otherwise he looks at the other side of a wall.
    x1, back, front = max(2.6, EYE.x + 0.35), 2.05, min(-3.4, EYE.y - 0.35)
    ceiling = max(2.62, TOP + 0.30) if P["gap"] is None else TOP + max(0.015, P["gap"])
    span(-0.3, x1 + 0.3, front, back + 0.1, -0.1, 0, STONE["z"])
    span(0, x1, front, back, ceiling, ceiling + 0.1, WHITE)
    span(0, x1, back, back + 0.1, 0, ceiling, MARBLE["y"])
    span(-0.1, 0, front, back, 0, ceiling, MARBLE["x"])
    span(x1, x1 + 0.1, front, back, 0, ceiling, PAINT)
    span(0, x1, front - 0.1, front, 0, ceiling, PAINT).visible_camera = False
    x, y, hx, hy = 0.40, (0.0 + back) / 2, 0.42, (back + 0.02) / 2
    if BASE < 0.3:  # No bath, the screen stands on the floor or on a low podium.
        span(0, x1, 0.0, back, 0, max(0.004, BASE), STONE["z"])
    else:
        span(0, 0.80, 0.02, back, 0, BASE - 0.03, STONE["x"])
        loft([ring(x, y, BASE - 0.03, hx, hy, 60), ring(x, y, BASE - 0.001, hx, hy, 60), ring(x, y, BASE - 0.001, hx - 0.055, hy - 0.06, 7),
              ring(x, y, BASE - 0.02, hx - 0.075, hy - 0.08, 6), ring(x, y, BASE - 0.36, hx - 0.17, hy - 0.16, 5),
              ring(x, y, BASE - 0.43, hx - 0.22, hy - 0.22, 4)], CERAMIC, False, True)
    shower_set(0.0, 1, 1.0, max(BASE - 0.55, 0.0), METAL)
    span(0, 0.55, -1.76, -0.02, 0.34, 0.86, WOOD, 0.004)
    span(0, 0.56, -1.77, -0.02, 0.86, 0.90, MARBLE["z"], 0.003)
    loft([ring(0.28, -0.9, 0.90, 0.13, 0.20, 3.2), ring(0.28, -0.9, 1.01, 0.17, 0.25, 3.2), ring(0.28, -0.9, 1.0, 0.155, 0.235, 3.2),
          ring(0.28, -0.9, 0.93, 0.09, 0.14, 3)], CERAMIC, True, True)
    span(0, 0.012, -1.45, -0.35, 1.15, 2.6, material("mirror", (0.9, 0.9, 0.9), 0.0, 1.0), 0.002)
    downlights([(1.2, -1.6), (0.4, 1.0), (1.4, 0.6)], ceiling, 45)
    lamp("AREA", (1.3, -1.0, ceiling - 0.05), 45, (1, 0.96, 0.91), (1.6, 2.4), (0, 0, -1))


def corridor():
    """Pairs of fluted panes along a passage."""
    length, ceiling = 8.0, max(2.62, TOP + 0.30) if P["gap"] is None else TOP + max(0.015, P["gap"])
    span(-0.1, W + 0.1, -1.6, length, -0.1, 0, OAK["z"])
    span(-0.1, W + 0.1, -1.6, length, ceiling, ceiling + 0.1, WHITE)
    for x0, x1 in ((-0.1, 0), (W, W + 0.1)):
        span(x0, x1, -1.6, length, 0, ceiling, PAINT)
    span(-0.1, W + 0.1, length - 0.1, length, 0, ceiling, PAINT)
    window(W * 0.2, W * 0.8, length - 0.1, 0.9, min(2.4, ceiling - 0.2))
    glass = [part for part in P["parts"] if part["m"].startswith("glass")]
    panes = sorted({(part["c"][1], part["c"][0] < W / 2) for part in glass})
    deep = max((part["s"][0] for part in glass), default=0.36) + 0.04
    for first in range(0, len(panes), 2):
        (y, left), (other, _) = panes[first], panes[min(first + 1, len(panes) - 1)]
        if BASE > 0.004:  # The panes stand on a low podium.
            span(0 if left else W - deep, deep if left else W, y - 0.03, other + 0.03, 0, BASE, MARBLE["y"], 0.003)
    downlights([(W / 2, y) for y in (0.2, 2.2, 4.4, 6.4)], ceiling, 30)
    lamp("AREA", (W / 2, -1.2, 2.2), 40, (1, 0.96, 0.91), (1.4, 1.2), (0, 1, -0.2))


def closet(back):
    """A lit wardrobe behind glass fronts: clothes, shelves and drawers."""
    wood, light = WOOD, glow("led", (1.0, 0.68, 0.40), 16 if min(seen("glass", P["glass"])) > 0.8 else 34)
    cloth = [material(f"cloth{i}", color, 0.95) for i, color in enumerate((
        (0.62, 0.58, 0.51), (0.30, 0.23, 0.17), (0.74, 0.72, 0.68), (0.10, 0.10, 0.12), (0.45, 0.36, 0.27), (0.17, 0.20, 0.25)))]
    if BASE > 0.004:
        mspan(-1.35, W + 1.35, -0.03, 0.0, 0, BASE, wood)
    span(0, W, back - 0.02, back, BASE, TOP, wood)
    for z in (BASE + 0.002, TOP - 0.02):
        span(0, W, 0.03, back, z, z + 0.018, wood)
    for number, (a, b) in enumerate(zip(P["sections"], P["sections"][1:])):
        a, b = sorted((mx(a), mx(b)))
        for x in (a, b - 0.018):
            span(x, x + 0.018, 0.03, back, BASE, TOP, wood)
        low, high = BASE + (0.62 if number % 2 == 0 else 0.10), TOP - 0.42
        for z in (high, high - 0.36, low):
            span(a + 0.018, b - 0.018, 0.05, back, z, z + 0.020, wood)
            span(a + 0.03, b - 0.03, back - 0.05, back - 0.035, z - 0.012, z - 0.004, light)
        span(a + 0.03, b - 0.03, back - 0.05, back - 0.035, TOP - 0.036, TOP - 0.028, light)
        for step in range(3 if number % 2 == 0 else 0):  # Drawers.
            z = BASE + 0.03 + step * 0.195
            span(a + 0.022, b - 0.022, 0.06, 0.08, z, z + 0.187, wood, 0.003)
        for k in range(int((b - a - 0.2) / 0.30) + 1):  # Boxes and folded things on the upper shelves.
            x = a + 0.08 + k * 0.30
            span(x, x + 0.22, 0.14, 0.42, high + 0.020, high + 0.14 + 0.05 * (k % 2), cloth[(k + number) % 6], 0.012)
            for fold in range(3):
                span(x + 0.02, x + 0.21, 0.16, 0.42, high - 0.34 + fold * 0.045, high - 0.30 + fold * 0.045, cloth[(k + fold + 2) % 6], 0.014)
        rail, middle = high - 0.43, back * 0.54
        rod((a + 0.018, middle, rail), (b - 0.018, middle, rail), 0.011, METAL)
        count, long = max(3, int((b - a - 0.24) / 0.085)), min(1.02, rail - low - 0.16)
        for k in range(count):
            if k % 6 == 4:
                continue
            x, drop = a + 0.13 + k * (b - a - 0.26) / (count - 1), long * (0.94 - 0.13 * ((k * 5 + number) % 3))
            loft([ring(x, middle, rail - 0.05 - drop, 0.030, 0.225, 2.6), ring(x, middle, rail - 0.05 - drop * 0.5, 0.026, 0.215, 2.6),
                  ring(x, middle, rail - 0.13, 0.022, 0.205, 2.4), ring(x, middle, rail - 0.05, 0.012, 0.060, 2)],
                 cloth[(k * 2 + number) % 6], True, True)


def room():
    if P["room"] == "screen":
        return bath_end()
    office = P["place"] == "office"
    straight = P["shape"] == "Прямая"
    beyond = 0.62 if P["room"] == "closet" else 3.6 if straight else D          # depth of the space behind the glass
    # Glass in an office goes from wall to wall, unless its leaves run along the wall or the viewer has no room between the walls.
    eye, across = mx(EYE.x), [x for x, _ in SWEPT]
    margin = 0.0 if office and straight and "reach" not in P and 0.3 < eye < W - 0.3 else 1.35
    x0 = min([-margin, eye - 0.35] + [x - 0.35 for x in across]) if margin and (straight or P["shape"] == "П-образная") else 0.0
    x1 = max([W + (margin if straight else 1.9), eye + 0.35] + [x + 0.35 for x in across]) if margin else W
    # The client says how far the ceiling is. Nobody said it: a finished opening in a room, up to the ceiling in an office.
    gap = P["gap"]
    front = min(-5.4, EYE.y - 0.35)
    ceiling = TOP + (max(0.015, gap) if gap is not None else 0.015 if office and "reach" not in P else 0.30)
    carpet = material("carpet", (0.10, 0.108, 0.118), 1.0)
    floor = STONE["z"] if office else OAK["z"]
    mspan(x0 - 0.4, x1 + 0.4, front, beyond + 0.1, -0.1, 0, floor)
    if office:
        mspan(x0 if straight else 0.0, x1 if straight else W, 0.02, beyond, 0, 0.004, carpet)
    mspan(x0, x1, front, beyond, ceiling, ceiling + 0.1, WHITE)
    accent = PAINT if office else material("accent", (0.21, 0.25, 0.235), 0.9)
    mspan(x0, x1, beyond, beyond + 0.1, 0, ceiling, accent)
    mspan(x0 - 0.1, x0, front, beyond, 0, ceiling, PAINT)
    mspan(x1, x1 + 0.1, front, beyond, 0, ceiling, PAINT)
    mspan(x0, x1, front - 0.1, front, 0, ceiling, PAINT).visible_camera = False
    if straight and (gap or margin):  # Finished opening between two rooms.
        for a, b in ((x0, 0.0), (W, x1)):
            span(a, b, -0.09, 0.09, 0, ceiling, PAINT)
            span(a, b, -0.104, -0.09, 0, 0.08, WHITE, 0.003)
        span(0, W, -0.09, 0.09, TOP, ceiling, PAINT)
    elif not office and gap is None:
        # The partition reaches a dropped soffit.
        prism(outline(0.09), TOP, ceiling, PAINT, PAINT)
        solid("soffit", [(*p, TOP) for p in outline(0.09)], [tuple(range(len(outline(0.09))))], WHITE)
    if P["kind"] == "plan" and BASE > 0 and P["room"] != "closet":  # A threshold under the partition.
        for (ax, ay), (bx, by) in zip(P["points"], P["points"][1:]):
            mspan(min(ax, bx) - 0.05 * (ax == bx), max(ax, bx) + 0.05 * (ax == bx), min(ay, by) - 0.05 * (ay == by), max(ay, by) + 0.05 * (ay == by),
                  0, BASE, STONE["z"])
    middle, wide = mx(W / 2), W + 2 * margin if straight else W
    if P["room"] == "closet":
        closet(beyond)
    elif P["room"] == "kitchen":
        kitchen(*(sorted((mx(0.02), mx(W - 0.06))) if not straight else (x0, x1)), beyond)
    elif P["room"] == "bedroom":
        window(middle - 0.75, middle + 0.75, beyond, 1.15, min(2.35, ceiling - 0.2))
        bed(middle, beyond, wide)
    elif office:
        if wide > 1.8:
            window(middle - wide * 0.36, middle + wide * 0.36, beyond, 0.9, ceiling - 0.28, 22)
        length = max(1.2, min(2.6, wide - 1.5))
        if beyond >= 2.1:
            meeting(middle, beyond * 0.52, length)
        elif beyond >= 1.6 and wide > 1.4:  # A table at the wall, chairs on one side.
            meeting(middle, beyond - 0.47, length, False)
    else:
        window(middle - 0.95, middle + 0.95, beyond, 0.95, min(2.4, ceiling - 0.2))
        # In a small corner room its arms and the table went through the glass.
        sofa(middle, beyond, beyond > 2.2) if beyond > 1.4 and wide > 2.5 else None
    if office:
        panel = glow("panel", (1, 0.98, 0.95), 5)
        for x in (middle - wide * 0.25, middle + wide * 0.25):
            for y in (beyond * 0.5, -1.2, -3.2):
                span(x - 0.04, x + 0.04, y - 0.6, y + 0.6, ceiling - 0.012, ceiling, panel)
                lamp("AREA", (x, y, ceiling - 0.03), 11, (1, 0.97, 0.93), (0.1, 1.2), (0, 0, -1))
    else:
        downlights([(middle + s * W * 0.28, y) for s in (-1, 1) for y in (min(1.1, beyond * 0.5), -1.0, -2.6)], ceiling, 30)
        if P["room"] == "kitchen" and straight:
            lamp("AREA", (middle, beyond * 0.5, ceiling - 0.05), 45, (1, 0.93, 0.84), (1.4, 1.2), (0, 0, -1))
        # Daylight from the near room.
        lamp("AREA", (x0 + 0.05 if FLIP > 0 else mx(x0) - 0.05, -2.6, 1.5), 130, (0.92, 0.96, 1.0), (1.9, 2.0), (FLIP, 0.1, -0.05))


# ---------------------------------------------------------------- camera and render

def viewpoint():
    """Direction from the partition to the viewer and the height of his eyes."""
    straight, three, swing = P["shape"] == "Прямая", P["shape"] == "П-образная", MOVING and P["kind"] == "swing"
    if P["room"] == "screen":  # This room is never mirrored, and camera() turns the direction by FLIP.
        return (0.72 * FLIP, -0.72), 1.55
    if P["place"] == "bathroom":
        if P["side_door"]:  # He goes round to the wall with the door, from the front he would see its edge only.
            return (-0.82 if three and P["side_door"] == "left" else 0.82, -0.57), 1.50
        if P["free_end"] and P["on_bath"] and W >= 1.3:  # As long as the bath: from the side he would stand in the wall.
            return (0.15, -0.99), 1.50
        return ((0.60, -0.80) if CORNER else (0.40, -0.92) if three else (0.42, -0.90) if P["free_end"] or swing else (0.20, -0.98)), 1.50
    if straight and swing:  # Further aside: a wide open leaf points at a viewer who stands in front of it.
        return (0.50, -0.87), 1.45
    if straight:
        turn = -1 if P.get("hinge") == "right" else 1  # An open leaf is seen from the side of its free edge.
        return (0.34 * turn, -0.94) if W > 1.1 else (0.2 * turn, -0.98), 1.45
    return ((0.80, -0.60) if SIDE_DOOR and "more" not in P else (0.60, -0.80) if CORNER or SIDE_DOOR else (0.40, -0.92)), 1.55


def camera(direction, eye):
    """Goes back until the whole partition is in the picture. Returns the place of the viewer: the room grows around him."""
    data = bpy.data.cameras.new("cam")
    o = bpy.data.objects.new("cam", data)
    SCENE.collection.objects.link(o)
    SCENE.camera = o
    data.sensor_width, data.lens = 36, 27
    xs, ys = zip(*P["points"])
    corners = [Vector((x, y, z)) for x in (min(xs), max(xs)) for y in {min(ys), max(ys)} for z in (max(0.0, BASE - 0.15), TOP)]
    middle = sum(corners, Vector()) / len(corners)
    # An open door reaches out of the walls and has to be in the picture too.
    for part in (P["parts"] if SIDE_DOOR or "reach" in P else []) + MOVING:
        if part["m"].startswith("glass"):
            corners += [Vector((x, y, z)) for x, y in ends(part) for z in (0.0, part["c"][2] + part["s"][2] / 2 + P.get("reach", 0))]
    side = Vector((direction[0] * FLIP, direction[1], 0)).normalized()
    ratio = data.lens / data.sensor_width * 2     # Focal length in half-widths of the picture.
    distance = 0.8
    while distance < 12:
        place = Vector((middle.x, middle.y, 0)) + side * distance
        place.z = eye
        look = (Vector((middle.x, middle.y, middle.z * 0.6 + eye * 0.4)) - place).normalized()
        right = look.cross(Vector((0, 0, 1))).normalized()
        up = right.cross(look)
        views = [(v.dot(look), v.dot(right) * ratio, v.dot(up) * ratio * 1.25) for v in (c - place for c in corners)]
        if min(deep for deep, _, _ in views) > 0.2:
            heights = [y / deep for deep, _, y in views]
            # The lens moves up or down instead of tilting, so the product fills the frame and stays upright.
            data.shift_y = (max(heights) + min(heights)) / 2 * 0.4
            if max(abs(x) / deep for deep, x, _ in views) <= 0.86 and max(heights) - min(heights) <= 1.68:
                break
        distance += 0.05
    o.location = place
    o.rotation_euler = look.to_track_quat("-Z", "Y").to_euler()
    return place


partition()
if P["room"] == "fins":
    corridor()
    data = bpy.data.cameras.new("cam")
    SCENE.camera = bpy.data.objects.new("cam", data)
    SCENE.collection.objects.link(SCENE.camera)
    data.sensor_width, data.lens, data.shift_y = 36, 25, -0.02
    SCENE.camera.location, SCENE.camera.rotation_euler = (W * 0.56, -1.45, 1.5), (radians(90), 0, radians(3))
else:
    EYE = camera(*viewpoint())
    bathroom() if P["place"] == "bathroom" and P["room"] != "screen" else room()
    for wall, x in SIDE_WALLS:  # A viewer behind a wall, or right beside it, looks through it.
        wall.visible_camera = (SCENE.camera.location.x - x) * (W / 2 - x) > 0 and abs(SCENE.camera.location.x - x) > 0.05
world = bpy.data.worlds.new("w")
SCENE.world = world
world.use_nodes = True
back = next(n for n in world.node_tree.nodes if n.type == "BACKGROUND")
back.inputs[0].default_value, back.inputs[1].default_value = (0.9, 0.94, 1.0, 1), 0.35

r = SCENE.render
r.engine = "CYCLES"
c = SCENE.cycles
c.device, c.samples = "CPU", SAMPLES
c.use_adaptive_sampling, c.adaptive_threshold = True, 0.03
c.use_denoising, c.denoiser = True, "OPENIMAGEDENOISE"
c.max_bounces, c.diffuse_bounces, c.glossy_bounces, c.transmission_bounces, c.transparent_max_bounces = 12, 4, 4, 12, 16
c.caustics_reflective = c.caustics_refractive = False
c.sample_clamp_indirect = 4
r.resolution_x, r.resolution_y, r.resolution_percentage = WIDTH, WIDTH * 4 // 5, 100
r.image_settings.file_format = "PNG"
SCENE.view_settings.view_transform, SCENE.view_settings.look = "AgX", "AgX - Medium High Contrast"
SCENE.view_settings.exposure = float(JOB.get("exposure", 0.25))
r.filepath = OUT
started = time.time()
bpy.ops.render.render(write_still=True)
print(f"RENDER_SECONDS {time.time() - started:.1f}")
