from src.engine.fsm import format_summary, get_missing_params, is_valid_transition


def test_fsm_transitions_and_missing_params():
    assert is_valid_transition("idle", "collecting")
    assert not is_valid_transition("idle", "rendering")
    assert is_valid_transition("rendering", "scheduling")
    assert is_valid_transition("rendering", "collecting")

    missing = get_missing_params({"place": "room", "shape": "П-образная", "height": 2.5, "width_a": 2})
    assert "width_b" in missing
    assert "width_c" in missing

    l_missing = get_missing_params({"place": "room", "shape": "Г-образная", "height": 2.5, "width_a": 2, "width_b": 1})
    assert "shape_side" in l_missing

    handle_missing = get_missing_params(
        {
            "place": "room", "shape": "П-образная",
            "height": 2.5,
            "width_a": 3,
            "width_b": 1,
            "width_c": 1,
            "partition_type": "fixed",
            "glass_type": "1",
            "frame_color": "1",
            "matting": "none",
            "add_handle": True,
            "rows": 1,
            "cols": 2,
        }
    )
    assert "handle_wall" in handle_missing
    assert "handle_sections" in handle_missing
    assert "no_door" in handle_missing


def test_glass_without_a_door_needs_the_word_of_the_client():
    room = {"place": "room", "system": "framed", "shape": "Прямая", "height": 2.5, "width_a": 3, "partition_type": "fixed", "glass_type": "1",
            "frame_color": "1", "matting": "none", "add_handle": False, "rows": 1, "cols": 2}
    office = {**room, "place": "office", "system": "frameless"}
    for wish in (room, office):
        assert get_missing_params(wish) == ["no_door"] == get_missing_params({**wish, "no_door": False}), wish
        assert get_missing_params({**wish, "no_door": True}) == []
        assert "no_door" not in get_missing_params({**wish, "partition_type": "sliding_2"})
    # A walk-in screen and a glass on a bath have no door more often than not.
    assert get_missing_params({**office, "place": "bathroom"}) == []


def test_format_summary():
    summary = format_summary({"shape": "Прямая", "height": 2.6, "width_a": 3})

    assert "Параметры" in summary
    assert "Прямая" in summary


def test_format_summary_ignores_bad_payload():
    assert format_summary('{"shape": "Прямая"}').endswith("Прямая")
    assert format_summary("not json") == "<b>Параметры перегородки:</b>"
