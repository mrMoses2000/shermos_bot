# Worker pipeline шаг за шагом

## Что мы изучаем

`process_client_job` в [src/queue/worker.py:414](../../../src/queue/worker.py) — самая важная функция нашего проекта. Через неё проходит **каждое** сообщение клиента: от момента, когда воркер забрал его из Redis-очереди, до момента, когда ответ записан в outbox и отправлен в WhatsApp.

В этой главе — построчный разбор: что происходит на каждом шаге, какие функции зовутся, какие race-условия защищены, что бывает на ошибках. Обязательное чтение перед тем, как трогать worker.

Параллельно посмотрим, какие ещё task'и крутятся в воркере (их семь), и почему они в одном процессе.

## Определения

!!! note "Определения"
    **Job** — Pydantic-модель ([src/models.py:11](../../../src/models.py)) с полями `update_id`, `chat_id`, `text`, `msg_type`, `channel`, `external_chat_id` и т. д. Это сериализуется в JSON и кладётся в Redis-очередь как один list-элемент.

    **User lock** — distributed-mutex по `chat_id` в Redis. SET NX EX, TTL = `CLIENT_LOCK_TTL_SECONDS`. Гарантирует: одновременно обрабатывается **не больше одного** сообщения от одного и того же клиента.

    **Update status** — состояние конкретного `update_id` в Postgres-таблице `processed_updates`: `received` → `processing` → `completed` / `failed`. Защищает от двойной обработки даже после рестарта воркера.

## Часть А. Точка входа: `_client_loop`

[src/queue/worker.py:965-981](../../../src/queue/worker.py):

```python
async def _client_loop(pg_pool, redis_client, sender):
    while True:
        try:
            moved = await redis_client.move_due_jobs(CLIENT_DELAYED_QUEUE, CLIENT_QUEUE, limit=100)
            if moved:
                logger.info("client_delayed_jobs_requeued", extra={"count": moved})
            job = await redis_client.dequeue_job_safe(CLIENT_QUEUE, CLIENT_PROCESSING_QUEUE, timeout=5)
            if job is not None:
                try:
                    await process_client_job(job, pg_pool, redis_client, sender)
                finally:
                    await redis_client.ack_job(CLIENT_PROCESSING_QUEUE, job)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("client_loop_error", extra={"error": str(exc)})
            await asyncio.sleep(5)
```

Бесконечный цикл. На каждой итерации:

1. **`move_due_jobs`** — перекладывает delayed-jobs (те, что были запланированы на «потом» из-за user_lock conflict, см. [src/db/redis_client.py](../../../src/db/redis_client.py)) в основную очередь, если их время пришло. Это ZSET → LIST атомарно.
2. **`dequeue_job_safe`** — `BLMOVE queue:incoming queue:processing:client RIGHT LEFT 5`. Атомарно забирает с правого конца incoming + кладёт на левый processing. Блокируется до 5 секунд, если incoming пуст. См. [redis-internals-2](../06-redis-queue/redis-internals-2.md).
3. **`process_client_job`** — собственно обработка (200+ строк ниже).
4. **`ack_job`** — `LREM processing:client 1 <job_payload>` в `finally`. Удаляет элемент из processing-листа независимо от того, успешно ли отработал job или упал.

Если `process_client_job` бросил exception — пишем `client_loop_error` в логи, спим 5 секунд (чтобы не зацикливаться на panic-loop), и идём дальше.

## Часть Б. Анатомия `process_client_job`

[src/queue/worker.py:414-527](../../../src/queue/worker.py). Разбираем по этапам.

### Б.1. Acquire user-lock (414-426)

```python
locked = await redis_client.acquire_user_lock(job.chat_id, ttl=CLIENT_LOCK_TTL_SECONDS)
if not locked:
    await _schedule_locked_client_job(redis_client, job)
    return
```

`acquire_user_lock` под капотом — `SET user_lock:<chat_id> 1 NX EX 60`. Если lock не получен (другой воркер или другая корутина обрабатывает того же клиента) — мы перекладываем job в delayed-очередь с таймером ~3 секунды и выходим. На следующей итерации `_client_loop` `move_due_jobs` его вытащит обратно.

Зачем: гарантировать **сериализацию** сообщений от одного клиента. Если клиент шлёт два сообщения подряд, мы должны обработать их по порядку, а не параллельно (иначе FSM-state corrupted, response race и т. д.).

### Б.2. Метрика in-flight + try-finally (428-527)

```python
worker_jobs_in_flight.labels(queue="client").inc()
try:
    ...
finally:
    worker_jobs_in_flight.labels(queue="client").dec()
    await redis_client.release_user_lock(job.chat_id)
```

Prometheus-метрика. В `finally` — обязательный release lock, даже если внутри упало.

### Б.3. Update-status check + mark processing (430-436)

```python
existing_status = await postgres.get_update_status(pg_pool, job.update_id)
if existing_status in ("completed", "failed"):
    logger.info("skipping_already_processed", ...)
    return
await postgres.mark_update_status(pg_pool, job.update_id, "processing")
if settings.send_typing_indicator:
    await sender.send_chat_action("", job.chat_id)
```

Это **второй** уровень дедупликации (первый — Redis user_lock + recover_stuck_jobs). Если этот же `update_id` уже обработан — не делаем повторно. Это защита от ситуации: воркер упал между `process` и `ack`, recover_stuck_jobs вернул job в incoming, мы взяли его снова, но его уже обработали (например, другой воркер успел).

`mark_update_status` обновляет `processed_updates.status='processing'`.

`send_chat_action` шлёт «бот печатает» в WhatsApp — best-effort UX.

### Б.4. Special msg_types (438-449)

```python
if job.msg_type == "callback_query" and await _handle_client_callback(job, pg_pool, sender):
    await postgres.mark_update_status(pg_pool, job.update_id, "completed")
    return

if job.msg_type == "command" and await _handle_client_command(job, pg_pool, sender):
    await postgres.mark_update_status(pg_pool, job.update_id, "completed")
    return

if job.msg_type == "voice":
    ok = await _resolve_voice_text(job, pg_pool, sender)
    if not ok:
        return
```

- **callback_query** — нажатие на interactive-button в WhatsApp (наши quick-reply кнопки в interactive-сообщениях). `_handle_client_callback` проверяет известные коды и обрабатывает (например, кнопки подтверждения замера от клиента). Если обработали — выходим.
- **command** — `/start`, `/help`, `/clear`, `/status`. `_handle_client_command` отдаёт фиксированный ответ.
- **voice** — голосовое сообщение. `_resolve_voice_text` скачивает аудио по media_path, шлёт в AssemblyAI (см. [src/utils/transcribe.py](../../../src/utils/transcribe.py)), подменяет `job.text` распознанным текстом. Возвращает `False` если транскрибация упала (тогда уже ответили клиенту заглушкой и можно выйти).

После этих ветвей — основной путь: обычный текст (включая транскрибированный).

### Б.5. Загрузка контекста (451-463)

```python
first_name, username = _telegram_user(job)
client = await postgres.get_client_by_chat_id(pg_pool, job.chat_id)
if not client:
    client = await postgres.create_client(pg_pool, job.chat_id, first_name, username)
state = await postgres.get_conversation_state(pg_pool, job.chat_id)
history = await postgres.get_chat_messages(pg_pool, job.chat_id, settings.max_context_messages)
memory = await _get_memory_best_effort(pg_pool, job.chat_id)
available_slots = await _load_available_slots(pg_pool)
pending_info = await _load_pending_reschedule(pg_pool, job.chat_id)
```

Шесть запросов в Postgres подряд (по сути — последовательно, но через async pool). Грузим:

- **client** — профиль (имя, телефон, адрес). Если первый раз — создаём.
- **state** — `conversation_state.mode/step/collected_params`. FSM, в каком режиме находится диалог: `idle`, `collecting` (собираем параметры перегородки), `rendering`, `confirming`, `scheduling`.
- **history** — последние N сообщений (user + assistant) для контекста LLM. `max_context_messages` обычно ~20.
- **memory** — long-term суммаризация прошлых диалогов (см. ниже про `_refresh_memory`). Может быть пустой.
- **available_slots** — свободные слоты замера на ближайшие дни. LLM получает их в промпте, чтобы корректно предлагать клиенту.
- **pending_info** — если мастер предложил клиенту перенос замера (action `propose_reschedule`), здесь дата/время предложения.

### Б.6. Build prompt (465-473)

```python
prompt = build_prompt(
    job.text,
    client,
    state,
    history,
    available_slots=available_slots,
    conversation_memory=memory,
    pending_reschedule_info=pending_info,
)
```

[src/llm/prompt_builder.py](../../../src/llm/prompt_builder.py) собирает огромную строку: system-prompt (роль, правила, формат ответа), профиль клиента, history в стиле «User: ... / Assistant: ...», текущий state с `collected_params`, список свободных слотов, memory-блок. Это всё уходит в Gemini.

### Б.7. Вызов LLM (474)

```python
raw_llm = await call_llm(prompt)
```

Семафор `MAX_LLM_CONCURRENCY=2` (см. [главу gemini-subprocess](gemini-subprocess.md)). Блокируется, если уже два LLM-вызова в работе. Внутри — fork+exec gemini CLI, прокачка промпта, чтение ответа. Timeout 90 секунд.

### Б.8. Parse actions (475)

```python
parsed = parse_actions(raw_llm)
```

[src/llm/actions_parser.py](../../../src/llm/actions_parser.py). Принимает raw текст от Gemini, ищет JSON (часто в ```json ... ``` fence'ах), парсит в Pydantic-модель `ActionsJson`:

```python
class ActionsJson(BaseModel):
    reply_text: str
    actions: Optional[dict] = None  # {"render_partition": {...}, "schedule_measurement": {...}, ...}
```

При невалидном JSON — пытается несколько fallback-стратегий, в худшем случае бросает ValueError → попадает в except в `process_client_job`.

### Б.9. Apply actions (476)

```python
action_result = await apply_actions(parsed, job.chat_id, client, state, pg_pool, redis_client, settings)
```

Самая сложная часть — отдельная глава: [apply-actions](apply-actions.md). Здесь — render, schedule_measurement, update_measurement, state_patch и ещё несколько. Возвращает `result` с `render_paths`, `price`, `measurement`, `order` для последующей отправки картинки.

### Б.10. Save reply + render result (478-485)

```python
await send_and_record(
    pg_pool, sender, "", job.chat_id, parsed.reply_text,
)
await _send_render_result(job, pg_pool, sender, action_result)
```

`send_and_record` — это **не отправка**, а INSERT в `outbound_events` со статусом `pending`. Реальная отправка — отдельный outbox-dispatcher (см. [outbox](outbox.md)).

`_send_render_result` — если в action_result есть `render_paths`, формирует второе outbound-event с image attachment (3D-картинка перегородки) + ценой.

### Б.11. Save chat history + memory refresh + completed (486-489)

```python
await postgres.insert_chat_message(pg_pool, job.chat_id, "user", job.text)
await postgres.insert_chat_message(pg_pool, job.chat_id, "assistant", parsed.reply_text)
await _refresh_memory_best_effort(pg_pool, job.chat_id)
await postgres.mark_update_status(pg_pool, job.update_id, "completed")
```

INSERT'ы в `chat_messages` (для истории следующих промптов). `_refresh_memory_best_effort` — пытается обновить long-term memory (отдельный compress-LLM-вызов, периодически — не на каждое сообщение, а по триггеру). Обёрнут в try/except, не валит основной flow.

`mark_update_status('completed')` — фиксируем успех в `processed_updates`.

### Б.12. Error handling (490-524)

Три отдельных except'а:

```python
except ValueError as exc:
    # бизнес-валидация (например, "Чтобы записать на замер, мне нужно уточнить адрес")
    await send_and_record(..., str(exc))
    await postgres.insert_chat_message(...)
    await postgres.mark_update_status(job.update_id, "completed")  # это НЕ failure
except TimeoutError as exc:
    # LLM не ответил за 90с
    timeout_reply = "Запрос занял слишком много времени. ..."
    await send_and_record(..., timeout_reply)
    await postgres.mark_update_status(job.update_id, "failed", str(exc))
except Exception as exc:
    # любая другая ошибка
    logger.exception("client_job_failed", ...)
    try:
        await send_and_record(..., "Произошла ошибка. Попробуйте еще раз ...")
    finally:
        await postgres.mark_update_status(job.update_id, "failed", str(exc))
```

ValueError мы трактуем как «нормальный путь, но не получилось выполнить» — отдаём текст ошибки клиенту, помечаем как `completed`. Timeout/Exception — отдаём заглушку, помечаем как `failed` (на всякий — recover-loop потом не будет это переподнимать, потому что в check'е выше `existing_status in ("completed", "failed")` мы пропускаем).

### Б.13. Finally — release lock и метрика (525-527)

Всегда. Даже если внутри `try` была неотловленная exception (которой быть не должно, но всё же). Это критично — забытый lock на `chat_id` означает, что клиент 60 секунд (TTL) не может ничего написать.

## Часть В. Параллельные задачи воркера

В [src/queue/worker.py:1016-1049](../../../src/queue/worker.py) функция `run_worker` запускает 7 параллельных task'ов через `asyncio.gather`:

```python
tasks = [
    asyncio.create_task(_client_loop(pg_pool, redis_client, whatsapp_sender)),
    asyncio.create_task(_manager_loop(pg_pool, redis_client, manager_whatsapp_sender)),
    asyncio.create_task(run_outbox_dispatcher(pg_pool)),
    asyncio.create_task(run_gemini_health_check()),
    asyncio.create_task(_measurement_auto_confirm_loop(pg_pool, whatsapp_sender)),
    asyncio.create_task(_measurement_reminder_loop(pg_pool)),
    asyncio.create_task(recover_stuck_jobs_periodic_loop(redis_client)),
]
await asyncio.gather(*tasks)
```

| Task | Что делает | Период |
|------|-----------|--------|
| `_client_loop` | Главный цикл клиентских сообщений: `BLMOVE` → `process_client_job` → `ack_job` | по событию (BLMOVE timeout 5s) |
| `_manager_loop` | Аналогично, но очередь менеджеров, обработчик `process_manager_job` | по событию |
| `run_outbox_dispatcher` | SELECT pending outbound → отправка в bridge → mark sent | каждые 15 секунд |
| `run_gemini_health_check` | Раз в N минут пингует gemini CLI (есть ли OAuth, отвечает ли) | периодически |
| `_measurement_auto_confirm_loop` | Авто-подтверждает замеры, которые мастер не отверг за 15 минут | каждую минуту |
| `_measurement_reminder_loop` | Кладёт в outbox напоминание клиенту и менеджеру за 1 час до замера | каждую минуту |
| `recover_stuck_jobs_periodic_loop` | Перекладывает «зависшие» в processing-listе jobs обратно в incoming, если им > 600 секунд | каждые 5 минут |

Все семь — корутины в **одном** asyncio-loop'е, в **одном** OS-процессе. Это идиоматично для asyncio: вместо threading.Lock и shared state — мы делим event loop, и каждая task сама решает, когда сделать `await` (точка переключения).

Что бывает, если одна из task'ов кинула исключение, не отловленное внутри? `asyncio.gather` по умолчанию **отменяет остальные task'ы**, обёрнут в `finally` — закрываются клиенты, и весь воркер падает. systemd рестартит. Поэтому каждая task имеет свой top-level `try/except` (`except asyncio.CancelledError: raise; except Exception: log`).

## В нашем проекте

| Что | Где |
|-----|-----|
| Точка входа | [src/queue/worker.py:run_worker:1016](../../../src/queue/worker.py) |
| Главный pipeline | [src/queue/worker.py:process_client_job:414](../../../src/queue/worker.py) |
| Client loop | [src/queue/worker.py:_client_loop:965](../../../src/queue/worker.py) |
| Manager loop | [src/queue/worker.py:_manager_loop:984](../../../src/queue/worker.py) |
| Outbox dispatcher | [src/queue/outbox_dispatcher.py:run_outbox_dispatcher:63](../../../src/queue/outbox_dispatcher.py) |
| Recovery loop | [src/queue/worker.py:recover_stuck_jobs_periodic_loop:726](../../../src/queue/worker.py) |
| Auto-confirm | [src/queue/worker.py:_measurement_auto_confirm_loop:761](../../../src/queue/worker.py) |
| Reminder | [src/queue/worker.py:_measurement_reminder_loop:776](../../../src/queue/worker.py) |
| Wrapper run-script | `run_worker.py` (запускает `asyncio.run(run_worker())`) |

Воркер запускается systemd-юнитом `shermos-worker.service`. На рестарте — `recover_stuck_jobs` сразу же двигает зависшие jobs обратно в incoming (см. [src/queue/worker.py:1026-1031](../../../src/queue/worker.py)).

## Что попробовать

!!! example "Что попробовать"
    ```bash
    # Видеть, что воркер сейчас обрабатывает
    journalctl -u shermos-worker -f -o short-iso | grep -E 'process_client_job|llm_call_finished|action'

    # py-spy дамп — показывает все 7 корутин и где они стоят
    sudo py-spy dump --pid $(pgrep -f run_worker.py | head -1)

    # Размер очередей
    redis-cli LLEN queue:incoming
    redis-cli LLEN queue:processing:client

    # Статус последних update'ов
    docker exec -it shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT telegram_update_id, channel, status, error_message, last_processed_at
         FROM processed_updates
        ORDER BY last_processed_at DESC NULLS LAST LIMIT 10;"

    # Кто залочен прямо сейчас
    redis-cli --scan --pattern 'user_lock:*'

    # Метрики Prometheus
    curl -s http://127.0.0.1:9444/metrics 2>/dev/null | grep -E 'worker_jobs|llm_call'
    ```

## Контрольные вопросы

1. Если все 7 task'ов в `asyncio.gather`, и одна из них кинула неотловленное исключение, что произойдёт с остальными?
2. Почему `MAX_LLM_CONCURRENCY=2`, а не 10? Чем ограничены LLM-вызовы?
3. Что разрешает воркеру обрабатывать сообщение от клиента А и от клиента Б одновременно, но не два сообщения от клиента А?
4. Зачем нам **два** уровня дедупликации — Redis-lock и Postgres-`processed_updates`? Разве Redis-lock не достаточно?
5. Что произойдёт, если worker упадёт между `apply_actions` и `mark_update_status('completed')`? Какое восстановление?
6. Почему `_client_loop` ловит `Exception` и спит 5 секунд — что плохого было бы, если бы исключение пробрасывалось наверх?

## Дальше

[apply_actions — разветвление по типам действий](apply-actions.md).
