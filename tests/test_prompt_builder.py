from src.llm.prompt_builder import _missing_params_section, _slots_section, build_prompt


def test_missing_params_section_lists_required_fields():
    section = _missing_params_section({"collected_params": {"shape": "П-образная", "height": 2.5}})

    assert "Ширина B" in section
    assert "Ширина C" in section


def test_missing_params_section_requires_l_shape_side():
    section = _missing_params_section({"collected_params": {"shape": "Г-образная", "height": 2.5, "width_a": 2}})

    assert "С какой стороны боковая стена" in section


def test_missing_params_section_requires_handle_section_and_wall():
    section = _missing_params_section(
        {
            "collected_params": {
                "place": "room", "shape": "Г-образная",
                "shape_side": "right",
                "height": 2.5,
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
        }
    )

    assert "Номера секций с ручкой" in section
    assert "На какой стороне ручка" in section


def test_build_prompt_handles_double_encoded_collected_params():
    prompt = build_prompt(
        "ширина 2 метра",
        None,
        {"mode": "collecting", "step": "ask_dimensions", "collected_params": '{"shape": "Г-образная"}'},
        [],
    )

    assert "Форма: Г-образная" in prompt
    assert "С какой стороны боковая стена" in prompt


def test_missing_params_section_when_complete():
    section = _missing_params_section(
        {
            "collected_params": {
                "place": "room", "shape": "Прямая",
                "height": 2.5,
                "width_a": 3,
                "partition_type": "sliding_2",
                "glass_type": "1",
                "frame_color": "1",
                "matting": "none",
                "add_handle": False,
                "rows": 1,
                "cols": 2,
            }
        }
    )

    assert "ВСЕ ОБЯЗАТЕЛЬНЫЕ ПАРАМЕТРЫ" in section


def test_build_prompt_includes_context_and_contract():
    prompt = build_prompt(
        "хочу перегородку",
        {"name": "Иван", "phone": "+1", "address": "Адрес"},
        {"mode": "collecting", "step": "ask_dimensions", "collected_params": {"shape": "Прямая"}},
        [{"role": "user", "text": "привет"}, {"role": "assistant", "text": "Здравствуйте"}],
    )

    assert "Иван" in prompt
    assert "ask_dimensions" in prompt
    assert "render_partition" in prompt
    assert "хочу перегородку" in prompt


def test_build_prompt_separates_geometry_from_measurement_params():
    """After Phase 11 fix: changing address/time/phone must NOT trigger render_partition.

    Hardens against the bug where the LLM, seeing _rendered_order_id and a changed
    measurement_address, mistakenly triggered render_partition again ("давайте сверим
    параметры") instead of simply updating the address."""
    prompt = build_prompt(
        "у меня поменялся адрес",
        None,
        {
            "mode": "scheduling",
            "step": "confirming_parameters",
            "collected_params": {
                "_rendered_order_id": "abc",
                "measurement_address": None,
                "measurement_date": "2026-05-06",
            },
        },
        [],
    )
    # Geometry parameters list must be explicit
    assert "place, system, on_bath" in prompt and "handle_position, swing_handle, partition_type" in prompt
    # Measurement params explicitly excluded from re-render
    assert "ЗАПРЕЩЕНО считать заново" in prompt
    assert "measurement_address" in prompt
    # Scheduling mode = no render at all
    assert "scheduling" in prompt
    assert "render_partition НЕ вызывай" in prompt


def test_build_prompt_instructs_to_mirror_client_language():
    """Phase 11: LLM must reply in the same language as the client's last message."""
    prompt = build_prompt(
        "Salam, men 2.5 m kenglikdagi devor istayman",
        None,
        {"mode": "idle", "step": "ask_shape", "collected_params": {}},
        [],
    )
    # The system prompt must contain the language-mirroring instruction
    # so Gemini answers in Kyrgyz / English / etc. when the client uses them.
    assert "Отвечай на языке клиента" in prompt
    assert "Всё, что читает мастер, пиши только по-русски" in prompt
    assert "кыргызский" in prompt
    assert "английский" in prompt


def test_build_prompt_keeps_the_whole_dialogue_and_puts_the_latest_messages_last():
    messages = [{"role": "user", "text": f"старое {idx}"} for idx in range(40)]
    messages.append({"role": "assistant", "text": "x" * 900})

    prompt = build_prompt("продолжи", None, None, messages)

    assert "Клиент: старое 0\n" in prompt
    earlier, latest = prompt.index("РАНЬШЕ В ЭТОЙ ПЕРЕПИСКЕ"), prompt.index("ПОСЛЕДНИЕ СООБЩЕНИЯ (они главнее)")
    assert earlier < prompt.index("старое 28\n") < latest < prompt.index("старое 29\n") < prompt.index("x" * 700)
    assert "x" * 701 not in prompt and "…" in prompt


def test_build_prompt_includes_conversation_memory():
    prompt = build_prompt(
        "продолжи",
        None,
        {"mode": "collecting", "step": "materials", "collected_params": {"shape": "Г-образная"}},
        [{"role": "user", "text": "последнее"}],
        conversation_memory={"summary_text": "Клиент ранее просил начать новый расчет.", "facts_json": {}},
        past="1. 22 декабря: Раздвижная",
    )

    assert prompt.index("1. 22 декабря: Раздвижная") < prompt.index("Клиент ранее просил начать новый расчет")
    assert prompt.index("Клиент ранее просил начать новый расчет") < prompt.index("Клиент: последнее")


def test_build_prompt_warns_not_to_rerender_existing_order():
    prompt = build_prompt(
        "какое время есть?",
        None,
        {
            "mode": "scheduling",
            "step": "ask_time",
            "collected_params": {"_rendered_order_id": "order-1", "shape": "Прямая"},
        },
        [],
    )

    assert "order_request_id: order-1" in prompt
    assert "Если клиент ничего не менял, render_partition не вызывай" in prompt


def test_missing_params_section_does_not_block_on_handle_side():
    """handle_side is optional in the missing-params list.
    With everything else set, no required field remains."""
    section = _missing_params_section(
        {
            "collected_params": {
                "place": "room", "shape": "Прямая",
                "height": 2.5,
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
        }
    )
    # No required fields are missing — section reflects "all set" state
    assert "handle_side" not in section


def test_slots_section_with_data():
    section = _slots_section({"2026-04-15": ["10:00", "10:30"], "2026-04-16": []})

    assert "Свободное время" in section
    assert "2026-04-15: 10:00, 10:30" in section
    assert "2026-04-16: всё занято" in section


def test_free_time_is_short_and_exact():
    day = [f"{hour:02d}:{minute:02d}" for hour in range(9, 19) for minute in (0, 15, 30, 45)] + ["19:00"]
    busy = [slot for slot in day if not "11:30" <= slot <= "12:30"]
    section = _slots_section({"2026-12-26": day, "2026-12-27": [], "2026-12-28": busy, "2026-12-29": ["09:00"]})

    assert "2026-12-26: 09:00–19:00 (суббота)" in section
    assert "2026-12-27: выходной (воскресенье)" in section
    assert "2026-12-28: 09:00–11:15, 12:45–19:00 (понедельник)" in section
    assert "2026-12-29: 09:00 (вторник)" in section


def test_slots_section_empty():
    section = _slots_section(None)

    assert "Данные о слотах не загружены" in section


def test_build_prompt_includes_slots():
    prompt = build_prompt(
        "хочу замер",
        None,
        None,
        [],
        available_slots={"2026-04-15": ["12:00"]},
    )

    assert "ДОСТУПНЫЕ СЛОТЫ ДЛЯ ЗАМЕРА" in prompt
    assert "2026-04-15: 12:00" in prompt
