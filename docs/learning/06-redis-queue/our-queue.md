# Наша очередь: enqueue → BLMOVE → ack → recovery

## Что мы изучаем

Конкретная реализация очереди в shermos-bot. Знание [Redis-internals 1](redis-internals-1.md) и [Redis-internals 2](redis-internals-2.md) предполагается — здесь мы их применяем.

## Структура очередей

Шесть Redis-ключей, на которых построено всё:

```
queue:incoming              ← клиентские сообщения (LPUSH сюда)
queue:processing:client     ← в работе (BLMOVE из incoming сюда)
queue:delayed:incoming      ← отложенные (для retry с delay)

queue:manager               ← сообщения менеджера
queue:processing:manager    ← в работе менеджерская
```

Все они — Redis lists, использующиеся как FIFO.

## Полный жизненный цикл задачи

```mermaid
stateDiagram-v2
    [*] --> incoming : LPUSH
    incoming --> processing : BLMOVE (worker забрал)
    processing --> [*] : LREM (ack, успех)
    processing --> incoming : recover_stuck_jobs<br/>(если worker упал)
    incoming --> delayed : _schedule_locked_client_job<br/>(user-lock занят)
    delayed --> incoming : delayed_dispatcher<br/>(после задержки)
```

### Шаг 1. Enqueue

`src/db/redis_client.py:enqueue_job`:

```python
async def enqueue_job(self, queue_name: str, job: Job) -> None:
    payload = job.model_dump_json()
    await self._require_client().lpush(self._k(queue_name), payload)
```

`Job` — Pydantic-модель из `src/models.py`. Сериализуется в JSON.

### Шаг 2. Dequeue safe — BLMOVE

`src/db/redis_client.py:dequeue_job_safe`:

```python
async def dequeue_job_safe(self, queue_name, processing_name, timeout=5):
    payload = await self.client.execute_command(
        "BLMOVE",
        self._k(queue_name),
        self._k(processing_name),
        "RIGHT", "LEFT",
        timeout,
    )
    if not payload:
        return None
    return Job.model_validate(json.loads(payload))
```

«RIGHT LEFT» = pop с правого конца source, push в левый dest. У нас `LPUSH` (с левого), поэтому `RIGHT pop` — это FIFO (самый старый).

Цикл воркера в `src/queue/worker.py:_client_loop` (~965):

```python
async def _client_loop(...):
    while not stop_event.is_set():
        job = await redis_client.dequeue_job_safe(
            CLIENT_QUEUE, CLIENT_PROCESSING_QUEUE, timeout=5,
        )
        if job is None:
            continue
        try:
            await process_client_job(job, ...)
        finally:
            await redis_client.ack_job(CLIENT_PROCESSING_QUEUE, job)
```

### Шаг 3. Ack

`src/db/redis_client.py:ack_job`:

```python
async def ack_job(self, processing_name: str, job: Job) -> None:
    await self._require_client().lrem(self._k(processing_name), 1, job.model_dump_json())
```

`LREM count=1` — удалить ровно один элемент равный нашему JSON. Если воркер по любой причине второй раз вызовет ack того же job (что не должно происходить, но всё же) — `LREM` вернёт 0, ничего не сломав.

### Шаг 4. Recovery

`src/queue/worker.py:recover_stuck_jobs_periodic_loop` (`:726`):

Раз в 5 минут воркер пробегает `processing` и переносит задачи старше 600 секунд обратно в `incoming`:

```python
client_recovered = await redis_client.recover_stuck_jobs(
    CLIENT_PROCESSING_QUEUE,
    CLIENT_QUEUE,
    max_age_seconds=600,
)
```

Внутри `recover_stuck_jobs` (`src/db/redis_client.py:82`):

```python
async def recover_stuck_jobs(self, processing_name, queue_name, *, max_age_seconds=0):
    cutoff = datetime.now(UTC).timestamp() - max_age_seconds if max_age_seconds else 0
    moved = 0
    while True:
        # RPOPLPUSH = взять с правого конца processing, положить на левый incoming
        # (т.е. перетащить «самый старый» застрявший назад в очередь)
        payload = await client.execute_command("RPOPLPUSH", processing_name, queue_name)
        if not payload:
            break
        # decoded job → проверяем received_at
        job = Job.model_validate(json.loads(payload))
        if max_age_seconds and job.received_at.timestamp() > cutoff:
            # эта задача свежая — кладём обратно в processing и стопаем
            await client.lpush(processing_name, payload)
            break
        moved += 1
    return moved
```

⚠️ Нюанс: при первом старте воркера `recover_stuck_jobs` зовётся с `max_age_seconds=0` — переносит **всё**. В фоне — с `=600`.

### Шаг 5. Delayed (user-lock retry)

Если другой воркер сейчас обрабатывает того же chat_id, мы не можем процессить параллельно. `process_client_job` зовёт `_schedule_locked_client_job`:

```python
async def _schedule_locked_client_job(redis_client: RedisClient, job: Job) -> None:
    if job.attempt >= 24:
        logger.error("client_job_lock_max_retries_exceeded", ...)
        return
    next_job = job.model_copy(update={"attempt": job.attempt + 1})
    delay = _lock_retry_delay(job.attempt)  # 1, 2, 4, 8, 15, 15, 15, ...
    await redis_client.schedule_job(CLIENT_DELAYED_QUEUE, next_job, delay)
```

И отдельный диспетчер раз в N секунд переносит из `queue:delayed:incoming` в `queue:incoming` те задачи, у которых `not_before <= now`.

## Почему это безопасно

| Сценарий | Что произойдёт |
|----------|----------------|
| Worker SIGKILL посреди работы | Job останется в processing. Через ≤5 мин recovery вернёт в incoming. |
| Redis restart с RDB-снимком | Очереди потеряются (на нашей текущей конфигурации). Postgres `inbound_events` сохранит входящие — теоретически можем replay. |
| Дубликат входящего с тем же external_id | `mark_external_update_received` → `INSERT ON CONFLICT DO NOTHING` → возвращает is_new=False, не enqueue'ится повторно. |
| Двое воркеров одновременно делают BLMOVE | Атомарность Redis: только один получит. Второй продолжит ждать. |
| Воркер кидает exception в process_client_job | `finally: ack_job` всё равно ack'нется. Но обработка не закончилась — клиент не получит ответа. Мы это ловим в `update_status` (см. ниже). |

## Защита от двойной обработки

Помимо очередей, у нас есть `update_status` — Postgres-таблица состояния каждого input update_id:

| status | Значит |
|--------|--------|
| `received` | положили в inbound_events, ещё не процессили |
| `processing` | воркер в работе |
| `completed` | успешно ответили |
| `failed` | была ошибка |

В начале `process_client_job` мы `SELECT FOR UPDATE` на этом update_id. Если status уже `processing` или `completed` — пропускаем (дубликат).

## Что попробовать

```bash
# Текущее состояние очередей
redis-cli LLEN queue:incoming
redis-cli LLEN queue:processing:client
redis-cli LLEN queue:delayed:incoming

# Содержимое processing (если что-то застряло)
redis-cli LRANGE queue:processing:client 0 -1

# Имитировать "застрявшую" задачу — не сделать ack
# (только в тестовой среде!)
redis-cli LPUSH queue:processing:client '{"chat_id":1,"text":"stuck"}'
# Подождать 10 минут, посмотреть в логах "recovered_stuck_jobs"
```

## Контрольные вопросы

1. Что произойдёт, если воркер умрёт после `BLMOVE`, но до `LREM`?
2. Что произойдёт, если воркер умрёт после `LREM`, но до записи в outbox?
3. Почему recovery с `max_age=600`, а не `max_age=10`?
4. Если 5 воркеров слушают `queue:incoming` и приходит 1 задача — кто её получит?
5. Что будет, если `queue:delayed:incoming` начнёт расти бесконтрольно?

## Дальше

[User-locks и идемпотентность](locks-and-idempotency.md).
