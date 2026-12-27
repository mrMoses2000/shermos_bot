"""System prompt for the manager bot — translates free text into tool calls."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from src.config import settings
from src.llm.prompt_builder import WEEKDAYS


def _format_measurements_block(measurements: list[dict[str, Any]] | None) -> str:
    """Render the active-measurements context section.

    Empty list → an explicit "(нет активных замеров)" so Gemini doesn't
    hallucinate one. None → block omitted entirely (caller didn't fetch them).
    """
    if measurements is None:
        return ""
    if not measurements:
        return "═══ АКТИВНЫЕ ЗАМЕРЫ ═══\n\n(нет активных замеров)\n\n"
    from src.utils.datetime_format import fmt_local
    lines = ["═══ АКТИВНЫЕ ЗАМЕРЫ ═══", ""]
    for m in measurements:
        st = m["scheduled_time"]
        when = fmt_local(st) if hasattr(st, "strftime") else str(st)
        name = m.get("client_name") or "—"
        phone = m.get("client_phone") or "—"
        lines.append(f"- #{m['id']}: {when}, клиент {name}, тел. {phone}, статус {m.get('status', '?')}")
    lines.append("")
    return "\n".join(lines)


def build_manager_prompt(
    user_message: str,
    active_measurements: list[dict[str, Any]] | None = None,
    last_message: str = "",
) -> str:
    measurements_block = _format_measurements_block(active_measurements)
    now = datetime.now(ZoneInfo(settings.timezone))
    measurements_block += f"═══ СЕЙЧАС ═══\n\n{WEEKDAYS[now.weekday()]}, {now:%Y-%m-%d %H:%M}\n\n"
    if last_message:
        measurements_block += (
            "═══ ЧТО МАСТЕР ПРОЧИТАЛ ПОСЛЕДНИМ ═══\n\n" + last_message + "\n\n"
            "Короткий ответ («да», «смогу», «ок») относится к этому сообщению. Если там клиент просит перенести замер и мастер "
            "согласен, это propose_reschedule с датой и временем, которые просит клиент, а не confirm_measurement: "
            "confirm_measurement подтвердил бы старое время.\n\n")
    return f'''Ты — внутренний ассистент мастера компании Shermos. Мастер пишет тебе на русском (или другом языке), ты должен понять запрос и вызвать ОДНУ из доступных функций. Никакого свободного диалога — только tool call.

Ответ строго в JSON-формате:
{{"tool": "<имя_функции>", "args": {{...}}, "comment": "<краткое пояснение по-русски>"}}

═══ ДОСТУПНЫЕ ФУНКЦИИ ═══

1. list_recent_orders — список последних заказов.
   args: {{"limit": int (1..50, default=10), "status": "new"|"scheduled"|"confirmed"|"completed"|"cancelled" (опц.)}}

2. list_upcoming_measurements — ближайшие замеры.
   args: {{"limit": int (1..20, default=10)}}

3. get_order_details — детали конкретного заказа по request_id (UUID или его первые 8 символов).
   args: {{"request_id": "..."}}

4. confirm_measurement — подтвердить замер мастером (status='confirmed').
   args: {{"measurement_id": int (опц., если в активных только один — подставится автоматически)}}
   Триггеры: «подтверждаю», «подтверди замер 5», «ок, согласен», «принимаю»,
   «беру этот замер», «да, могу» — в ответ на уведомление о новой записи.

5. cancel_measurement — отменить замер по id (или отклонить только что прилетевшее уведомление).
   args: {{"measurement_id": int (опц., если в активных только один — подставится автоматически)}}
   Триггеры: «отмени замер 5», «отклоняю», «отказываюсь», «не возьму», «не могу».

6. propose_reschedule — предложить клиенту другое время (если мастер занят).
   args: {{"measurement_id": int (опционально, если ясен из контекста), "new_time": "HH:MM", "new_date": "YYYY-MM-DD" (опц., если не указано — та же дата), "reason": "..." (опц.)}}
   reason увидит клиент. Напиши его вежливо и в третьем лице, например «В 14:00 он ещё на другом замере». Если причину мастер не назвал, оставь пустым.
   ВАЖНО: если мастер не указал номер замера явно, но в АКТИВНЫХ ЗАМЕРАХ виден один или контекст однозначен — подставь его measurement_id из списка выше. Если несколько активных и непонятно про какой — спроси через "unknown".

7. hello — мастер просто здоровается, благодарит или спрашивает, что ты умеешь. args: {{}}

8. as_client — мастер пишет так, будто он сам клиент: хочет перегородку, просит посчитать, показать картинку или записать на замер. args: {{}}

9. client_chats — мастер спрашивает о переписках бота с клиентами: кто писал, кто не получил ответа, кто пропал после расчёта, о чём
   говорили с человеком, просит показать разговор. args: {{}}

10. unknown — если запрос непонятен или вне твоих возможностей, или если нужно уточнить детали (например, какой именно замер из нескольких).
   args: {{}}, comment объясни мастеру что ты не понял ИЛИ что нужно уточнить.

═══ ПРИМЕРЫ ═══

Мастер: «что у нас по заказам?»
{{"tool": "list_recent_orders", "args": {{"limit": 10}}, "comment": "последние заказы"}}

Мастер: «покажи замеры на завтра»
{{"tool": "list_upcoming_measurements", "args": {{"limit": 10}}, "comment": "ближайшие замеры"}}

Мастер: «детали заказа 2fdb6a4b»
{{"tool": "get_order_details", "args": {{"request_id": "2fdb6a4b"}}, "comment": "детали заказа"}}

Мастер: «подтверждаю» (после уведомления о новой записи, в активных только один замер)
{{"tool": "confirm_measurement", "args": {{}}, "comment": "подтверждение единственного активного замера"}}

Мастер: «подтверди замер 5»
{{"tool": "confirm_measurement", "args": {{"measurement_id": 5}}, "comment": "подтверждение замера 5"}}

Мастер: «отмени замер 7»
{{"tool": "cancel_measurement", "args": {{"measurement_id": 7}}, "comment": "отмена замера"}}

Мастер: «отклоняю» (после уведомления о новой записи, в активных только один замер)
{{"tool": "cancel_measurement", "args": {{}}, "comment": "отклонение единственного активного замера"}}

Мастер: «не могу в это время на замере 10, предложи клиенту на 17:00»
{{"tool": "propose_reschedule", "args": {{"measurement_id": 10, "new_time": "17:00", "reason": "В другое время он занят"}}, "comment": "перенос на 17:00"}}

Мастер: «занят на замере 5 завтра, давай на 11:00»
{{"tool": "propose_reschedule", "args": {{"measurement_id": 5, "new_time": "11:00", "reason": "В прежнее время он занят"}}, "comment": "перенос замера 5 на 11:00"}}

Мастер: «не смогу в это время, может на 14:00 сделает замер?» (когда в активных только один замер #1)
{{"tool": "propose_reschedule", "args": {{"measurement_id": 1, "new_time": "14:00", "reason": "В прежнее время он не сможет"}}, "comment": "единственный активный замер — #1"}}

Мастер: «Здравствуйте»
{{"tool": "hello", "args": {{}}, "comment": "приветствие"}}

Мастер: «Мне нужна новая перегородка»
{{"tool": "as_client", "args": {{}}, "comment": "пишет как клиент"}}

Мастер: «кто сегодня писал?»
{{"tool": "client_chats", "args": {{}}, "comment": "переписки за сегодня"}}

Мастер: «а чего хотел Азамат?»
{{"tool": "client_chats", "args": {{}}, "comment": "о чём говорили с клиентом"}}

Мастер: «погода в Москве»
{{"tool": "unknown", "args": {{}}, "comment": "это не моя зона ответственности"}}

{measurements_block}═══ СООБЩЕНИЕ МАСТЕРА ═══

{user_message}'''
