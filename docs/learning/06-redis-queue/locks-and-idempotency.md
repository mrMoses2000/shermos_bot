# User-locks и идемпотентность

## Что мы изучаем и зачем

Если один и тот же клиент шлёт нам пять сообщений за секунду, мы хотим обработать их **последовательно**, не параллельно. Иначе FSM `conversation_state` ломается, два LLM-ответа стартуют на одном и том же контексте, в БД записываются конфликтующие версии. В этой главе — как это решено через **Redis user-lock**, какие подводные камни в самом классе lock'ов, и как параллельно с локами устроена **идемпотентность** на трёх уровнях, которые вместе гарантируют «одно входящее сообщение → одна обработка → один ответ».

После чтения вы должны уметь сказать, что произойдёт, если воркер упадёт в каждом конкретном месте, и какой именно слой защиты сработает.

## Определения

!!! note "Ключевые понятия"
    **`SET key value NX EX seconds`** — атомарная команда Redis: установить ключ только если его нет (`NX`), с TTL `seconds`. Возвращает `OK` или `nil`. Атомарность гарантируется однопоточностью Redis-сервера ([см. Redis #1](redis-internals-1.md#часть-а-архитектура-процесса-redis)).
    
    **Идемпотентность** — свойство операции: повторное выполнение даёт **тот же эффект**, что и первое. Не путать с детерминизмом (тот же выход для того же входа). Идемпотентен `INSERT ... ON CONFLICT DO NOTHING` — повторно не падает и ничего не делает; не идемпотентен обычный `INSERT` без UNIQUE.
    
    **Distributed lock** — лок, разделяемый между процессами (или просто корутинами разных asyncio loop'ов) через внешнее хранилище. У нас — single-instance Redis lock через `SET NX EX`.
    
    **CAS** (Compare-And-Set) — операция «прочитай значение, и если оно равно ожидаемому — поставь новое; всё это атомарно». В Redis реализуется через Lua-скрипт.

## Часть А. Зачем нужен user-lock

### А.1. Сценарий race без лока

Представьте: клиент Айдар шлёт два сообщения за 100 мс — «нужна перегородка 2×2,5» и сразу следом «и тонировка серая». Bridge передаёт оба в API за 110 мс, оба попадают в `queue:incoming`.

В нашей системе один процесс `shermos-worker` с одним asyncio loop, поэтому `BLMOVE` забирает по одному. Но между «забрал первый» и «закончил его обработку» проходит 5–60 секунд (LLM!). Если бы мы не блокировали:

- Корутина-1 забрала job-1, начала `process_client_job` → `await call_llm(...)` (60 секунд).
- В этот момент **другой инстанс воркера** (или мы запустили `asyncio.gather` второй task) забрал job-2 через `BLMOVE`.
- Корутина-2 параллельно загружает `conversation_state` — тот же, что и корутина-1.
- Корутина-2 запускает свою LLM с тем же контекстом (без знания об «и тонировка серая», потому что job-2 ещё не записан в `chat_messages`).
- Результат: два разных ответа на один и тот же фактический контекст, два разных рендера, два UPSERT в `conversation_state` — последний выигрывает, и FSM в неконсистентном состоянии.

В нашей текущей конфигурации с одним воркером и `MAX_LLM_CONCURRENCY=2` (см. [src/config.py](../../../src/config.py)) это реально воспроизводится: `_client_loop` крутится в одной корутине, но семафор LLM позволяет двум вызовам `call_llm` идти одновременно. Если бы два сообщения от одного клиента «успели» — мы бы попали в проблему.

### А.2. Решение

В [`src/queue/worker.py:414`](../../../src/queue/worker.py) в начале `process_client_job`:

```python
locked = await redis_client.acquire_user_lock(
    job.chat_id,
    ttl=CLIENT_LOCK_TTL_SECONDS,
)
if not locked:
    await _schedule_locked_client_job(redis_client, job)
    return
try:
    ...  # обработка
finally:
    await redis_client.release_user_lock(job.chat_id)
```

Если лок не получен — задача перекладывается в `queue:delayed:incoming` с экспоненциальной задержкой и будет повторно подхвачена позже, когда первая обработка освободит лок.

## Часть Б. Реализация в нашем коде

### Б.1. acquire / release

[src/db/redis_client.py:157-162](../../../src/db/redis_client.py):

```python
async def acquire_user_lock(self, chat_id: int, ttl: int = 180) -> bool:
    result = await self._require_client().set(
        self._k(f"lock:user:{chat_id}"),
        "1",
        nx=True, ex=ttl,
    )
    return bool(result)

async def release_user_lock(self, chat_id: int) -> None:
    await self._require_client().delete(self._k(f"lock:user:{chat_id}"))
```

Что важно подметить:

1. Ключ — **`lock:user:<chat_id>`** (с префиксом окружения, если задан). Никаких префиксов вроде `user:`, как в каких-то старых главах могло быть упомянуто — реально именно `lock:user:`.
2. Значение — литеральная строка `"1"`. **Не uuid процесса.** Это важно для CAS-проблемы (см. ниже).
3. Release — **обычный `DEL`** без проверки владельца. Тоже к CAS.

### Б.2. TTL = `CLIENT_LOCK_TTL_SECONDS`

[src/queue/worker.py:37](../../../src/queue/worker.py):

```python
CLIENT_LOCK_TTL_SECONDS = max(360, settings.llm_timeout_seconds + 240)
```

При дефолтном `llm_timeout_seconds=90` это `max(360, 330) = 360` секунд = 6 минут. Логика: «лок должен выжить полный LLM-вызов с большим запасом, чтобы не истечь раньше нашего release». Запас на: запросы в Postgres до и после LLM, рендер pyrender (несколько секунд), отправка в outbox.

### Б.3. Delayed-retry с exponential backoff

Если `acquire_user_lock` вернул `False`, [`_schedule_locked_client_job`](../../../src/queue/worker.py):

```python
async def _schedule_locked_client_job(redis_client, job):
    if job.attempt >= 24:
        logger.error("client_job_lock_max_retries_exceeded", ...)
        return
    next_job = job.model_copy(update={"attempt": job.attempt + 1})
    delay = _lock_retry_delay(job.attempt)  # 1, 2, 4, 8, 15, 15, 15, ...
    await redis_client.schedule_job(CLIENT_DELAYED_QUEUE, next_job, delay)
```

`schedule_job` использует Redis sorted set `queue:delayed:incoming`, score — Unix-timestamp, когда попытаться снова. На каждой итерации `_client_loop` зовёт `move_due_jobs` (см. [src/db/redis_client.py:132](../../../src/db/redis_client.py)), который через `ZRANGEBYSCORE ... -inf <now>` атомарно перебрасывает «созревшие» обратно в `queue:incoming`.

Ограничение в 24 попытки: при backoff `1, 2, 4, 8, 15, 15, ..., 15` это покрывает примерно 5–6 минут — хватает на один длинный LLM-цикл.

## Часть В. Race condition в release_user_lock

### В.1. Сценарий

```
t=0:    воркер-A: SET lock:user:42 "1" NX EX 360 → OK (получил лок)
t=361:  лок истёк сам по TTL.
t=362:  воркер-B: SET lock:user:42 "1" NX EX 360 → OK (получил «свежий» лок)
t=400:  воркер-A проснулся (LLM наконец вернул) и сделал DEL lock:user:42
        → удалил ЧУЖОЙ лок воркера-B!
t=401:  воркер-C: SET lock:user:42 "1" NX EX 360 → OK
        Теперь B и C параллельно обрабатывают одного клиента.
```

Это **классическая проблема** для всех «наивных» distributed-lock'ов. Описана в [Redis Distributed Locks](https://redis.io/docs/manual/patterns/distributed-locks/).

### В.2. Канонический фикс — CAS через Lua

```lua
-- KEYS[1] = lock key
-- ARGV[1] = expected value (наш uuid)
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
```

Lua-скрипт исполняется атомарно в Redis (см. [scripting в Redis #1](redis-internals-1.md)). Если значение совпало с нашим uuid — удаляем; если не совпало (значит, лок уже у кого-то другого) — не трогаем.

В нашем коде этого **нет**. Простое `redis_client.delete(...)` стоит ~50 мкс, а Lua-`EVAL` ~150–300 мкс. На 100 acquire/release в секунду это разница 30 мс per second — копеечная.

### В.3. Насколько это критично у нас

Считаем сценарий:

- TTL = 360 секунд.
- Обработка одного сообщения у нас редко превышает 90 секунд (LLM timeout).
- Чтобы лок истёк в момент работы, должно произойти: воркер проснулся посреди LLM-вызова и завис ещё на 270 секунд (в ожидании Postgres? рендере pyrender? GC?). Это близко к OOM-сценарию.

Поэтому риск **очень мал**, но не нулевой. Стоит ли чинить? — Да, при следующем рефакторинге `redis_client.acquire_user_lock` стоит:

1. Передавать `value=str(uuid4())`, возвращать его клиенту.
2. `release_user_lock(chat_id, token)` — Lua-скрипт CAS.

Это 20 строк работы, и убирает целый класс редких багов. Пока — задокументировано здесь как известное ограничение.

## Часть Г. Идемпотентность на трёх уровнях

User-lock защищает от **параллельной** обработки. Но есть отдельный класс проблем — **повторная** обработка уже законченной задачи. Источники:

- bridge ретраит ingress-запрос (например, не получил `200 OK` в срок).
- recover_stuck_jobs возвращает в очередь job, чья обработка на самом деле успешно закончилась.
- наш собственный bug в exception handling.

Защита — три независимых слоя, каждый ловит свой случай.

### Уровень 1. processed_updates UNIQUE на ingress

`/internal/whatsapp/inbound` зовёт `mark_external_update_received`:

```sql
INSERT INTO processed_updates (channel, external_id, update_id)
VALUES ($1, $2, $3)
ON CONFLICT (channel, external_id) DO NOTHING
RETURNING update_id;
```

Если результат пуст — этот `external_id` уже видели ранее, повторно не enqueue'им. См. [src/bot/whatsapp_ingress.py:148-155](../../../src/bot/whatsapp_ingress.py). Бридж ретраит сколько хочет — ничего не будет.

### Уровень 2. update_status в process_client_job

[src/queue/worker.py:430-436](../../../src/queue/worker.py):

```python
existing_status = await postgres.get_update_status(pg_pool, job.update_id)
if existing_status in ("completed", "failed"):
    logger.info("skipping_already_processed", ...)
    return
await postgres.mark_update_status(pg_pool, job.update_id, "processing")
```

Сценарий, который этот слой ловит: `recover_stuck_jobs` нашёл запись в `processing`-listе старше 600 секунд и переложил обратно в `incoming`. Но мы успели её обработать — просто не дотянулись до `LREM`. На следующем кругу мы её получаем снова, видим `completed` — пропускаем.

### Уровень 3. outbound_events.idempotency_key UNIQUE

Когда `apply_actions` создаёт исходящие события (например, уведомление менеджеру об автоподтверждённом замере), у нас есть `idempotency_key` вида `auto_confirm:{measurement_id}:{phone}`. См. [src/queue/worker.py:722](../../../src/queue/worker.py).

```sql
INSERT INTO outbound_events (..., idempotency_key, ...)
VALUES (..., $X, ...)
ON CONFLICT (idempotency_key) DO NOTHING;
```

Если одна и та же `process_client_job` дёрнулась два раза (между уровнями 1 и 2 — теоретическая дыра), повторный INSERT в outbox молча пропускается, и менеджер не получит дубль-уведомления.

### Сводка

```mermaid
flowchart TB
    BR[Bridge POST /internal/whatsapp/inbound] -->|retry же external_id| L1[Уровень 1<br/>processed_updates UNIQUE]
    L1 -->|пропускаем дубль| L1OK[OK, queued=false]
    L1 -->|новое| ENQ[LPUSH queue:incoming]
    ENQ --> WORK[Worker BLMOVE → process_client_job]
    WORK -->|recover_stuck_jobs<br/>вернул задачу| L2[Уровень 2<br/>update_status enum]
    L2 -->|completed/failed| SKIP[skipping_already_processed]
    L2 -->|received| MARK[mark processing]
    MARK -->|apply_actions создаёт outbound| L3[Уровень 3<br/>idempotency_key UNIQUE]
    L3 -->|повторный INSERT| DUP[ON CONFLICT DO NOTHING]
    L3 -->|новое| OUT[outbound_events row]
```

## Часть Д. RedLock — нужен ли нам

[Антирез описал RedLock](https://redis.io/docs/manual/patterns/distributed-locks/) — алгоритм acquire-лока через **N независимых Redis-инстансов** с majority quorum. Идея: один Redis может упасть, но если у нас N=5 и кворум 3 — мы переживаем падение двух.

[Martin Kleppmann раскритиковал](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html) RedLock: при clock skew или GC-pause паузах процесс может получить лок, потом «застрять», лок истечёт, второй процесс заберёт лок, первый проснётся и продолжит работать с уже неактуальным локом. RedLock эту проблему не решает по сути.

[Antirez ответил](http://antirez.com/news/101) и привёл уточнения. Спор продолжается до сих пор.

Для нас RedLock **не нужен**. У нас:

- Один Redis-инстанс. Никаких N независимых.
- Падение Redis = падение всей системы; лок-консистентность поверх упавшего Redis нерелевантна.
- Workload — не финансовые транзакции. Если из-за крайне редкой race-конкуренции один пользователь раз в год получит дубль-ответ — это операционно приемлемо.

Поэтому простой `SET NX EX` + (в будущем) Lua-CAS на release — нам достаточно.

## Что попробовать

!!! example "Видеть локи и ловить race"
    ```bash
    # 1) Сколько локов сейчас активно
    redis-cli --scan --pattern 'lock:user:*' | wc -l
    
    # 2) TTL конкретного лока
    redis-cli TTL lock:user:996555111222
    # -2 = нет ключа; -1 = есть, но без TTL (плохо!); число = осталось секунд
    
    # 3) Создать «застрявший» лок руками — все следующие сообщения этого
    # клиента уйдут в delayed
    redis-cli SET lock:user:996555111222 1 EX 120
    
    # 4) Посмотреть delayed-очередь
    redis-cli ZRANGE queue:delayed:incoming 0 -1 WITHSCORES | head -20
    
    # 5) MONITOR в одной сессии, шлём тестовое сообщение в WhatsApp
    redis-cli MONITOR | grep -E 'lock:user|queue:'
    
    # 6) Считаем, сколько раз сегодня в логах "skipping_already_processed"
    journalctl -u shermos-worker --since "today" | \
      grep skipping_already_processed | wc -l
    
    # 7) Считаем дубли в outbox по idempotency_key
    docker exec -i shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT idempotency_key, count(*) FROM outbound_events 
       WHERE idempotency_key IS NOT NULL 
       GROUP BY idempotency_key HAVING count(*) > 1;"
    # Должно быть пусто.
    ```

## Контрольные вопросы

1. Что произойдёт, если `release_user_lock` не вызвался из-за SIGKILL воркера, а лок ещё активен?
2. Почему TTL = `max(360, llm_timeout + 240)`, а не просто 60 секунд?
3. Может ли быть ситуация, когда лок A истёк, но `_schedule_locked_client_job` всё ещё считает себя залоченным? Что произойдёт после выхода из `process_client_job`?
4. Если бы мы хотели горизонтально масштабироваться до N воркеров — какие изменения в коде понадобились бы помимо очевидного `systemctl start shermos-worker@2`?
5. Чем `INSERT ... ON CONFLICT DO NOTHING` отличается по семантике от `BEGIN; SELECT; INSERT; COMMIT;` — в плане идемпотентности и race?

## Ссылки

- [Redis Distributed Locks (Antirez)](https://redis.io/docs/manual/patterns/distributed-locks/)
- [Martin Kleppmann — How to do distributed locking](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html)
- [Antirez ответ Kleppmann'у](http://antirez.com/news/101)
- [src/db/redis_client.py:157](../../../src/db/redis_client.py)
- [src/queue/worker.py:414](../../../src/queue/worker.py) — `process_client_job`

## Дальше

[Worker pipeline шаг за шагом](../07-worker/pipeline.md).
