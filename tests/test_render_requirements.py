import pytest

from src.engine.render_requirements import merge_render_params, missing_render_params


def test_missing_render_params_does_not_accept_model_defaults_as_collected_data():
    missing = missing_render_params({"place": "room", "shape": "Прямая", "height": 2, "width_a": 3})

    assert "partition_type" in missing
    assert "glass_type" in missing
    assert "frame_color" in missing
    assert "matting" in missing
    assert "add_handle" in missing


def test_missing_render_params_requires_l_shape_side():
    missing = missing_render_params(
        {
            "place": "room", "shape": "Г-образная",
            "height": 2,
            "width_a": 3,
            "width_b": 1,
            "partition_type": "sliding_2",
            "glass_type": "1",
            "frame_color": "1",
            "matting": "none",
            "add_handle": False,
            # Per-wall grids: top-level rows/cols are only required for Прямая form.
            "rows_front": 1, "cols_front": 2,
            "rows_side": 1, "cols_side": 1,
        }
    )

    assert missing == ["shape_side"]


def test_missing_render_params_requires_handle_location_when_handle_enabled():
    missing = missing_render_params(
        {
            "place": "room", "shape": "Г-образная",
            "shape_side": "right",
            "height": 2,
            "width_a": 3,
            "width_b": 1,
            "partition_type": "fixed",
            "glass_type": "1",
            "frame_color": "1",
            "matting": "none",
            "add_handle": True,
            "rows": 1,
            "cols": 2,
        }
    )

    assert "handle_sections" in missing
    assert "handle_wall" in missing
    # handle_side is optional (defaults to "inside" in render); should NOT block render
    assert "handle_side" not in missing


def test_merge_render_params_preserves_current_order_draft_values():
    merged = merge_render_params(
        {"shape": "Г-образная", "shape_side": "left", "height": 2},
        {"width_a": 3, "width_b": 1},
    )

    assert merged == {"shape": "Г-образная", "shape_side": "left", "height": 2, "width_a": 3, "width_b": 1, "glass_type": "1", "frame_color": "1", "matting": "none", "partition_type": "sliding_2", "handle_position": "Право"}

def test_handle_side_is_optional_when_handle_enabled():
    """handle_side is optional — render falls back to "inside" if absent.
    The LLM is encouraged to ask the client (especially showers, where "outside"
    is more comfortable), but missing handle_side must NOT block the render."""
    missing = missing_render_params(
        {
            "place": "room", "shape": "Прямая",
            "height": 2,
            "width_a": 3,
            "partition_type": "sliding_2",
            "glass_type": "1",
            "frame_color": "1",
            "matting": "none",
            "add_handle": True,
            "rows": 1,
            "cols": 2,
            "handle_sections": [2],
        }
    )
    assert "handle_side" not in missing
    assert missing == [], f"All required fields satisfied; got missing={missing}"


def test_handle_side_not_required_when_no_handle():
    """handle_side must NOT be required when add_handle is False."""
    missing = missing_render_params(
        {
            "place": "room", "shape": "Прямая",
            "height": 2,
            "width_a": 3,
            "partition_type": "sliding_2",
            "glass_type": "1",
            "frame_color": "1",
            "matting": "none",
            "add_handle": False,
            "rows": 1,
            "cols": 2,
        }
    )
    assert "handle_side" not in missing


def test_shape_switch_contamination_is_cleaned_up():
    merged = merge_render_params(
        {
            "place": "room", "shape": "Г-образная",
            "shape_side": "left",
            "width_a": 3,
            "width_b": 1,
            "width_c": 2,
            "cols_left": 2,
            "cols_right": 2,
            "rows_front": 2,
            "cols_front": 1,
            "door_wall": "side",
            "handle_wall": "left"
        },
        {"shape": "Прямая", "rows": 1, "cols": 3, "door_section": 2}
    )

    assert merged["shape"] == "Прямая"
    assert "width_b" not in merged
    assert "width_c" not in merged
    assert "shape_side" not in merged
    assert "cols_left" not in merged
    assert "cols_right" not in merged
    assert "rows_front" not in merged
    assert "cols_front" not in merged
    assert merged.get("door_wall") == "front"
    assert merged.get("handle_wall") == "front"
    assert merged.get("door_sections") == [2]


@pytest.mark.parametrize("partition_type,cols,extra,expected", [
    ("sliding_2", 1, {}, 2), ("sliding_3", 2, {}, 3), ("sliding_4", 1, {}, 4),
    ("sliding_2", 4, {}, 4), ("fixed", 1, {}, 1), ("sliding_2", None, {}, None),
    ("sliding_2", 1, {"mullion_positions": {"vertical_mullions": [0.5]}}, 1),
    ("sliding_2", 1, {"vertical_mullions": [0.5]}, 1),
])
def test_render_shows_every_ordered_leaf(partition_type, cols, extra, expected):
    from src.utils.query_parser import normalize_render_params

    params = {"shape": "Прямая", "partition_type": partition_type, "cols": cols, "rows": 1, **extra}
    assert normalize_render_params(params)["cols"] == expected
