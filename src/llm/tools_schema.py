"""Tool definitions included in the Gemini system prompt.

These definitions tell Gemini what actions it can take and what parameters
each action requires. The descriptions guide the model to fill JSON correctly.
"""


def get_tools_schema() -> str:
    return """
Доступные действия (заполняй в поле "actions" JSON-ответа):

1. render_partition — посчитать цену и нарисовать картинку. Если заказ уже есть, обновляет его.
   Вызывай только после явного согласия клиента и только когда все обязательные поля собраны.
   Базовые поля: place, shape, partition_type, height, width_a, glass_type, frame_color, matting.
   place: "room" | "office" | "bathroom". system: "framed" (в профиле) | "frameless" (цельное стекло без рамы).
   partition_type: "fixed" | "sliding_2" | "sliding_3" | "sliding_4" | "swing".
   По необходимости: on_bath (true — стоит на борту ванны), corner_entry (true — две двери сходятся в углу),
   matting_style ("fade" | "band" | "lines"), door_width и pane_width (ширина двери и каждой створки, метры),
   door_wall ("front" | "side" | "left" | "right") и door_section (номер створки слева направо, если смотреть снаружи).
   Если клиент сказал, где дверь, door_wall и door_section обязательны, для system="frameless" тоже.
   services — {"код услуги из каталога": количество}, только те, о которых клиент попросил.
   Для place="bathroom" и для system="frameless" НЕ передавай rows, cols и поля ручки (handle_*): они есть только у перегородок в профиле.
   Для system="framed" нужны ещё add_handle и секции.

   shape — СТРОГО одна из четырёх строк, без сокращений и без хвостов в скобках:
     "Прямая" | "Г-образная" | "П-образная" | "Пятиугольная" (только душ: width_a, width_b, shape_side).
   НЕ передавай "П", "Р", "P", "U", "L" или "П-образная (ниша)" — только полные канонические значения.

   СЕКЦИИ (только в профиле) — зависят от формы (это разные параметры, НЕ дублируй их):
   - Прямая: rows + cols (одна стена).
   - Г-образная: rows_front + cols_front + rows_side + cols_side + width_b + shape_side ("left"|"right"). НЕ передавай rows/cols.
   - П-образная: rows_front+cols_front + rows_left+cols_left + rows_right+cols_right + width_b + width_c. НЕ передавай rows/cols.

   Для Прямой формы: дверь по центру в 3 секциях означает door_section=2 и door_wall="front". Ручка тоже на "front".
   Если нужна ручка: handle_sections обязателен, а для Г/П формы ещё handle_wall ("front"|"side"|"left"|"right").
   handle_side: "inside" (внутри помещения), "outside" (снаружи) или "both" (с обеих сторон).
   handle_position — положение ручки ВНУТРИ выбранной секции по горизонтали:
     "Лево"  — у левого края секции
     "Центр" — посередине секции
     "Право" — у правого края секции (по умолчанию)
   Используй то значение, которое попросит клиент. Если он явно не указал — оставь "Право".

2. schedule_measurement — СОЗДАТЬ новую запись на замер. Только если у клиента ещё НЕТ активного замера (т.е. в state.collected_params._measurement_id отсутствует).
   Поля: date YYYY-MM-DD, time HH:MM, client_name, phone, address.
   Без address не вызывай. Рабочее время 09:00-19:00, воскресенье выходной, шаг 15 минут.

3. update_measurement — ОБНОВИТЬ существующий замер (когда _measurement_id уже есть в state). Используй именно это, а не schedule_measurement, иначе будет конфликт «время занято» с собственной записью клиента.
   Поля (все опц., указывай только меняющиеся): measurement_id (если в state нет _measurement_id), date, time, client_name, phone, address.

4. update_client_profile — сохранить явно названные name, phone, address.

5. cancel_order — ТОЛЬКО при ПРЯМОМ отказе клиента от заказа целиком.

   Триггеры (можно вызывать): «передумал», «не хочу заказывать», «всё, не надо
   перегородку», «отмените заказ», «удалите всё», «начнём с нуля», «сбросим всё»,
   «новый заказ» (когда ясно что старый не нужен).

   НЕ триггер (НИ В КОЕМ СЛУЧАЕ не вызывай cancel_order):
   - Отказ от ПРЕДЛОЖЕННОЙ ОПЦИИ: «не нужны фото примеры», «не показывайте работы»,
     «не надо замер сейчас», «не сейчас», «позже», «потом», «не сегодня».
   - Отказ от рекомендации: «не нравится этот тип стекла», «другой профиль»,
     «не бронзовое».
   - Молчаливое «нет» в ответ на конкретный вопрос (бот спросил «показать примеры?»
     → клиент «нет, спасибо» — это отказ ОТ ПРИМЕРОВ, не от заказа).

   Если клиент сказал просто «нет» / «не надо» / «не хочу» БЕЗ контекста — не
   отменяй заказ молча. Уточни в reply_text: «Вы передумали заказывать перегородку
   или отказываетесь от <последнее предложение>?». cancel_order вызывай только
   когда клиент подтвердит, что отказывается от заказа целиком.

6. another_partition — true, если клиент хочет посчитать ЕЩЁ ОДНУ перегородку, а прежний заказ остаётся в силе.
   Изменение прежней перегородки сюда не относится. Размеры и всё остальное для новой узнай заново.

7. ask_master — вопрос клиента не о перегородке, цене или замере: коротко и по-русски, без ответа от себя.

8. language — код языка, на котором говорит клиент: ru, ky, kk, en или другой.

9. state_patch — обязателен в каждом ответе.
   mode: idle | collecting | confirming | rendering | scheduling.
   collected_params: весь объект параметров, старые + новые.
   Для Г-образной shape_side всегда "left" или "right".
   Если есть _rendered_order_id, сохраняй его. При изменении параметров вызови render_partition с новыми значениями.
   Для замера храни только явно подтвержденные measurement_date/time/name/phone/address.
	""".strip()
