from pathlib import Path

import numpy as np
import pytest

from src.engine import render_engine
from src.models import RenderPartitionAction


def test_render_params_maps_materials_and_mullions():
    params = render_engine._render_params(
        RenderPartitionAction(
            shape="Прямая",
            height=2.5,
            width_a=3,
            glass_type="4",
            frame_color="5",
            door_section=2,
            mullion_positions={"vertical_mullions": [1.0]},
        )
    )

    assert params["frame_color_id"] == "5"
    assert params["glass_type_id"] == "4"
    assert params["door_sections"] == [2]
    assert params["vertical_mullions"] == [1.0]
    assert isinstance(params["frame_color"], list)


def test_collect_render_paths_copies_straight_render(tmp_path):
    straight = tmp_path / "partition_render_hq.png"
    straight.write_bytes(b"png")

    paths = render_engine._collect_render_paths(tmp_path)

    assert set(paths) == {"0deg", "90deg", "180deg", "270deg"}
    assert Path(paths["180deg"]).exists()


@pytest.mark.parametrize("shape, side, expected", [
    ("Г-образная", "right", {0: 45, 25: 70, 335: 380}), ("Пятиугольная", "left", {0: -45, 25: -20, 335: 290}),
    ("П-образная", None, {0: -45, 60: 15, 90: 45}),
])
def test_catalogue_camera_stays_inside_the_room(monkeypatch, tmp_path, shape, side, expected):
    """Seen through a wall of the room, the background falls apart."""
    from src.render import create_partition

    monkeypatch.setenv("RENDER_PROFILE", "catalog")
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    turns = []
    monkeypatch.setattr(create_partition, "render_scene",
                        lambda *_a, y_rotation_deg, **_k: turns.append(y_rotation_deg) or np.zeros((2, 2, 3), "uint8"))
    monkeypatch.setattr(create_partition, "create_partition_mesh", lambda _params: (None, None, None))
    create_partition.generate_from_params({"shape": shape, "shape_side": side})
    assert turns == list(expected.values())
    assert set(render_engine._collect_render_paths(tmp_path)) == {f"{angle}deg" for angle in expected}


def test_collect_render_paths_keeps_existing_angle_files(tmp_path):
    angle = tmp_path / "partition_render_hq_90deg.png"
    angle.write_bytes(b"png")

    paths = render_engine._collect_render_paths(tmp_path)

    assert paths == {"90deg": str(angle.resolve())}


@pytest.mark.asyncio
async def test_render_partition_uses_request_directory(monkeypatch, tmp_path):
    seen = {}

    class Process:
        pid = 123
        returncode = 0

        async def communicate(self):
            output_dir = tmp_path / "abc"
            seen["dir"] = output_dir
            (output_dir / "partition_render_hq_0deg.png").write_bytes(b"png")
            return b"", b""

    async def fake_create_subprocess_exec(*_args, **_kwargs):
        return Process()

    monkeypatch.setattr(render_engine.asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    settings = type("Settings", (), {"renders_dir": str(tmp_path)})

    result = await render_engine.render_partition(
        RenderPartitionAction(shape="Прямая", height=2.5, width_a=3),
        "abc",
        settings,
    )

    assert seen["dir"] == tmp_path / "abc"
    assert result["render_paths"]["0deg"].endswith("partition_render_hq_0deg.png")


@pytest.mark.asyncio
async def test_render_partition_rejects_l_shape_without_side(tmp_path):
    settings = type("Settings", (), {"renders_dir": str(tmp_path)})

    with pytest.raises(ValueError, match="сторону боковой стены"):
        await render_engine.render_partition(
            RenderPartitionAction(shape="Г-образная", height=2.5, width_a=3, width_b=1),
            "abc",
            settings,
        )
