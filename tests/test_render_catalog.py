"""Geometry and material regressions that run without a display server."""

import numpy as np
import pytest
import trimesh

from src.render.catalog import add_glass, bevel_profile, glass_texture
from src.render.create_partition import create_partition_mesh, generate_from_params


@pytest.fixture(autouse=True)
def catalog_mode(monkeypatch):
    monkeypatch.setenv("RENDER_PROFILE", "catalog")


@pytest.mark.parametrize("shape,side,depth", [
    ("Г-образная", "left", 1.5),
    ("Г-образная", "right", 1.5),
    ("П-образная", None, 2.3),
])
def test_corner_preserves_outside_dimensions(shape, side, depth):
    frame, _, _ = create_partition_mesh(dict(
        shape=shape, shape_side=side, width_a=3.6, height=2.4, width_b=1.5, width_c=2.3
    ))
    np.testing.assert_allclose(frame.extents, [3.6, 2.4, depth])


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_profile_chamfer_keeps_envelope_and_normals(axis):
    size = np.full(3, 0.04)
    size[axis] = 1.5
    box = trimesh.creation.box(extents=size)
    profile = bevel_profile(box)
    np.testing.assert_allclose(profile.bounds, box.bounds)
    assert profile.is_volume
    assert 0.99 * box.volume < profile.volume < box.volume


@pytest.mark.parametrize("count", [2, 3, 4])
def test_track_and_leaves_preserve_opening(count):
    frame, panes, handle = create_partition_mesh(dict(
        shape="Прямая", width_a=3.6, height=2.4, partition_type=f"sliding_{count}",
        cols=count, add_handle=True, handle_sections=[2], handle_side="both"
    ))
    np.testing.assert_allclose(frame.extents[:2], [3.6, 2.4])
    assert frame.extents[2] > panes.extents[2] > 0.04
    assert len(np.unique(panes.vertices[:, 2])) == 4  # two faces of glass per track
    assert handle.bounds[:, 2].mean() == pytest.approx(0.023)
    assert handle.bounds[:, 1].mean() + 1.2 == pytest.approx(1.05)


def test_custom_sections_disable_track_inference():
    frame, glass, _ = create_partition_mesh(dict(
        shape="Прямая", width_a=3.6, height=2.4, partition_type="sliding_2",
        cols=2, vertical_mullions=[1.0]
    ))
    assert frame.extents[2] == pytest.approx(0.04)
    assert glass.extents[2] == pytest.approx(0.01)


def test_stripes_and_fluting_have_separate_patterns():
    def alpha(**params):
        return glass_texture(params, 3, 2.4, 0)[:, :, 3]

    clear = alpha()
    striped = alpha(matting="matting_stripes")
    solid = alpha(matting="matting_solid")
    fluted = alpha(glass_type_id="4")
    np.testing.assert_array_equal(striped[:128], clear[:128])
    assert (solid > 220).all()
    assert np.count_nonzero(np.diff((striped[:, 768] > 220).astype(int))) == 16
    assert np.ptp(fluted[500, :100]) > np.ptp(clear[500, :100]) + 35


def test_glass_drawn_after_opaque_background():
    class Scene:
        def add(self, mesh):
            assert mesh.is_transparent
            assert mesh.primitives[0].texcoord_0 is not None

    _, panes, _ = create_partition_mesh(dict(shape="Прямая", width_a=2.8, height=2.5))
    add_glass(Scene(), panes, {}, 0)


@pytest.mark.parametrize("side,angle", [("left", -45), ("right", 45)])
def test_first_view_shows_both_sides_and_the_others_stay_in_the_room(monkeypatch, tmp_path, side, angle):
    def render(*args, y_rotation_deg, **kwargs):
        angles.append(y_rotation_deg)
        return np.zeros((8, 8, 3), dtype=np.uint8)

    angles = []
    monkeypatch.delenv("SERVER_MODE", raising=False)
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr("src.render.create_partition.render_scene", render)
    generate_from_params(dict(shape="Г-образная", shape_side=side, width_a=3, width_b=1, height=2))
    assert angles == [angle + offset for offset in (0, 25, 335)]


@pytest.mark.parametrize("shape,side", [("Прямая", None), ("Г-образная", "left"), ("Г-образная", "right"), ("П-образная", None)])
@pytest.mark.parametrize("place", ["room", "bathroom"])
def test_room_walls_hold_the_glass_and_never_cover_it(shape, side, place):
    """The partition stands inside the room: its ends touch walls and no wall is between it and the viewer."""
    from src.render.catalog import _room_walls, framed_plan

    frame, _, _ = create_partition_mesh(dict(
        shape=shape, shape_side=side, width_a=3.0, height=2.4, width_b=1.5, width_c=1.5))
    plan = framed_plan(frame.bounds, {"shape": shape, "shape_side": side, "place": place}, 0.04)
    walls = [(np.array(c) - np.array(s) / 2, np.array(c) + np.array(s) / 2) for c, s, *_ in _room_walls(plan, 1.5)]
    floor = plan["floor"]
    for x, z in (plan["path"][0], plan["path"][-1]):
        near = [low for low, high in walls if low[0] - 0.05 <= x <= high[0] + 0.05 and low[2] - 0.05 <= z <= high[2] + 0.05
                and low[1] <= floor + 0.01]
        assert near, f"free end at {x:.2f}, {z:.2f}"
    middle = np.mean([np.array(p) for p in plan["path"]], axis=0)
    for low, high in walls:
        in_front = low[2] > max(z for _, z in plan["path"]) + 0.05 and low[0] < middle[0] < high[0]
        assert not (in_front and low[1] < floor + 1), "a wall hides the partition"
