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


def test_every_missing_thing_has_its_own_question():
    """A question without words used to come out as the one about glazing bars, again and again."""
    from src.engine.plain_words import _ASK

    asked = set()
    for place in ("room", "office", "bathroom"):
        for system in ("framed", "frameless"):
            for shape in ("Прямая", "Г-образная", "П-образная", "Пятиугольная"):
                for kind in ("fixed", "swing", "sliding_2"):
                    asked |= set(get_missing_params({"place": place, "system": system, "shape": shape, "partition_type": kind, "add_handle": True}))
    bars = {key for key in asked if key.startswith(("rows", "cols"))}
    assert "ceiling_gap_mm" in asked and "no_door" in asked
    assert asked - bars <= set(_ASK)


def test_no_door_needs_the_words_of_the_client():
    from src.llm.actions_applier import _settle_no_door

    ours = "Как будете проходить внутрь: сделать раздвижную дверь, распашную или нужно глухое стекло, совсем без двери?"
    done = "Готово! Перегородка без двери, 10,8 м². Предварительно 1 053 $. Записать вас на замер?"
    straight = {"place": "room", "shape": "Прямая", "partition_type": "fixed", "no_door": True}
    corner = {"shape": "Г-образная", "partition_type": "fixed", "no_door": True}
    first, wish = {"place": "room", "shape": "Г-образная"}, {"partition_type": "fixed", "no_door": True}

    def settled(said, asked=done, known=straight, patch=corner, another=False, shapes=("Прямая",)):
        known, patch, action = dict(known), dict(patch), {}
        kept = _settle_no_door(known, patch, action, said, asked, another, set(shapes))
        if kept and patch:
            assert patch["no_door"] and patch["partition_type"] == "fixed", "without a type it would become a sliding one"
        return kept

    # The straight one had no door. That says nothing about a corner, whatever else stays as it was.
    for said in ("давайте угловую", "нет, давайте угловую", "не прямую, а угловую", "наверное, лучше угловую", "нет, лучше Г-образную", "нет, буквой Г",
                 "она должна повернуть за угол, 2 метра", "всё верно, только угловую сделайте", "все верно только угловую сделайте",
                 "угловую, у входа в офис", "угловую, ручка не нужна", "а замер входит в цену? и сделайте угловую",
                 "угловую, боковая стенка глухая", "угловую, слева глухая стена дома", "[Картинка клиента. Видно: без двери] вот так",
                 "давайте угловую, остальное как было", "угловую, стекло прежнее", "угловую, верните серое стекло", "такую же, но угловую",
                 "добавьте боковую стенку справа 2 метра, остальное как было", "добавьте угол 2 метра, стекло как было",
                 "угловую 3 на 2, и про дверь не забудьте", "угловую, чтобы дверь не скрипела", "дверь не деревянную, а стеклянную"):
        assert not settled(said) and not settled(said, "Прямая без двери, 3 на 2,7, посчитать?"), said
        assert not settled(said, another=True), said
    for said in ("угловую, тоже без двери", "угловую, глухую", "угловую, дверь там не нужна", "стационарную угловую", "угловую, просто стекло",
                 "бурчтук, эшиги жок болсун", "эшигинин кереги жок", "есігі керек емес", "уберите дверь", "дверь не хочу", "дверь не ставьте",
                 "просто стекло нужно", "просто стеклянную стену", "сплошное стекло", "проход есть рядом", "no door please"):
        assert settled(said) and settled(said, "Какая высота?", first, wish), said

    # A shape that had no door before with his consent: an earlier variant, or one more of the same.
    sliding = {"place": "room", "shape": "Г-образная", "partition_type": "sliding_2"}
    assert settled("верните первый вариант", known=sliding, patch=straight)
    assert settled("верните первый вариант", known={**sliding, "shape": "Прямая"}, patch=straight)
    assert settled("нужна ещё одна точно такая же", known={}, patch=straight, another=True)

    # An answer to our own question. The model may forget to write it down.
    for said in ("нет", "нет, не нужна", "не надо", "жок", "Нет, спасибо!"):
        assert settled(said, ours, first, {"partition_type": "fixed"}) and settled(said, ours) and not settled(said), said
    assert settled("no", "Do you need a door?", first, wish)
    assert settled("у нас с другой стороны открыто", ours, first, wish)
    assert settled("просто стекло, прозрачное", ours, first, wish) and not settled("просто стекло, прозрачное", "Какое стекло?", first, wish)
    assert settled("да, посчитайте", "Тогда глухое стекло, без двери. Посчитать?", first, wish)
    assert settled("без двери", ours, first, {"no_door": True}), "the model forgot how it opens"
    for said in ("не знаю", "не понял вопроса", "пока не решили", "не важно", "нет, с дверью", "спасибо", "на твоё усмотрение", "решите сами", "да",
                 "давайте", "ок", "без разницы", "как хотите", "выбирайте сами", "а что дешевле?", "на ваш вкус", "сколько стоит?"):
        assert not settled(said, ours, first, wish), said
        assert not settled(said, ours, first, {"partition_type": "fixed"}), said

    # The model decided by itself, or the client chose a door.
    for said in ("на твоё усмотрение", "справа", "3 на 2", "посчитайте"):
        assert not settled(said, "Какая высота?", first, wish), said
    assert not settled("раздвижную", ours, straight, {"partition_type": "sliding_2", "no_door": True})
    # Said once, kept for every other change, also before the model has written how it opens.
    assert settled("сделайте серое", known=straight, patch={"glass_type": "2"})
    early = {"no_door": True}
    _settle_no_door(early, {"width_a": 3}, {}, "3 на 2,7", "Какие размеры?", False, set())
    assert early == {"no_door": True}
