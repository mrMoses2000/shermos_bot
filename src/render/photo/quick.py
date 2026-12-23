"""Meshes for the quick catalogue picture, made from the same parts as the Blender scene."""
import numpy as np
import trimesh

from src.render.photo.layout import build, matte_zones

# The layout has Z up, the catalogue renderer has Y up.
_UPRIGHT = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]], dtype=float)


def meshes(params):
    """Frame and glass. `params` also gets the exact frosted zones for the glass texture."""
    details = {**params, "glass_type": params.get("glass_type_id"), "frame_color": params.get("frame_color_id")}
    plan = build(details)
    frame, glass = [], []
    for part in plan["parts"]:
        if part["m"] == "matte":
            continue
        if part["k"] == "rod":
            mesh = trimesh.creation.cylinder(radius=part["r"], segment=[part["a"], part["b"]], sections=20)
        else:
            mesh = trimesh.creation.box(extents=part["s"])
            mesh.apply_transform(trimesh.transformations.rotation_matrix(np.radians(part["yaw"]), [0, 0, 1]))
            mesh.apply_translation(part["c"])
        mesh.apply_transform(_UPRIGHT)
        (glass if part["m"] == "glass" else frame).append(mesh)
    params["room_plan"] = plan
    params["frost_zones"] = matte_zones(details.get("matting"), details.get("matting_style"), 0.0, 1.0)
    metal, panes = trimesh.util.concatenate(frame), trimesh.util.concatenate(glass)
    centre = -trimesh.util.concatenate([metal, panes]).bounds.mean(axis=0)
    metal.apply_translation(centre)
    panes.apply_translation(centre)
    plan["path"] = [(x + centre[0], centre[2] - y) for x, y in plan["points"]]
    plan["floor"] = float(centre[1])
    return metal, panes, None
