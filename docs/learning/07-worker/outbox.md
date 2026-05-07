# Outbox dispatcher и идемпотентная отправка

## Что мы изучаем

В нашем проекте есть простое и важное правило: **воркер не отправляет сообщения в WhatsApp напрямую**. Всё, что должно уйти клиенту или менеджеру, — пишется в Postgres-таблицу `outbound_events` со статусом `new`. Отдельный фоновый процесс — outbox dispatcher — раз в 15 секунд сканирует эту таблицу, шлёт что нашёл, и помечает `sent`.

Это паттерн **Outbox** (Pat Helland, [«Life Beyond Distributed Transactions»](https://queue.acm.org/detail.cfm?id=3025012)). Сегодня — золотой стандарт для систем, где надо гарантировать «бизнес-факт записан → внешний эффект произошёл» в условиях ненадёжных сетей. Мы разберём, зачем он, как реализован у нас, и какие ему альтернативы.

## Определения

!!! note "Ключевые понятия"
    **Outbox pattern** — паттерн «в одной транзакции БД зафиксировать бизнес-данные **и** запись о намерении сделать внешний эффект, а потом отдельный воркер досылает». Гарантирует at-least-once delivery и атомарность пары (DB write, external send).
    
    **At-least-once delivery** — каждое сообщение доходит **минимум один раз**. Дубли возможны (потеряли ack, повторили), но потеря сообщения — нет. Альтернативы: at-most-once (быстрее, но теряем) и exactly-once (теоретически невозможно в распределённой системе без кооперации с получателем).
    
    **Idempotency key** — уникальный токен внутри payload-а, по которому **получатель** может узнать «я это уже видел» и не делать побочный эффект повторно. Должен переживать дубли on-the-wire.
    
    **Polling vs LISTEN/NOTIFY** — два способа узнать «есть новые записи в `outbound_events`». Polling — `SELECT WHERE status='new'` каждые N секунд (проще). LISTEN/NOTIFY — Postgres pub/sub: воркер делает `pg_notify('outbox', '...')` сразу после INSERT, dispatcher слушает, ядро шлёт SIGUSR1.

## Часть А. Зачем outbox

### А.1. Сценарий без outbox

Допустим, мы сделали бы так:

```python
async def reply(chat_id, text):
    await pg.execute("INSERT INTO chat_messages ...")     # 1
    await sender.send_message(chat_id, text)              # 2
```

Несколько проблем:

**Сценарий A — упали между 1 и 2.** Запись в БД есть, отправка не произошла. Клиент не получил ответ. Мы не знаем об этом, пока он не напишет ещё раз. На retry сообщения через очередь — `process_client_job` повторно генерирует LLM-ответ (другой контекст, другая Gemini-латентность, может не сходиться) и снова шлёт. Inconsistency.

**Сценарий B — упали между 2 и закрытием транзакции.** Сообщение в WhatsApp ушло, БД-запись не зафиксирована. Клиент видит ответ, но в `chat_messages` его нет. На следующем шаге LLM не увидит этот контекст — ответит как будто разговор только начался.

**Сценарий C — `send_message` сетево фэйлится.** Worker должен решать: ретраить? Если да — может уйти дубль. Если нет — клиент без ответа.

### А.2. Сценарий с outbox

```python
async def reply(chat_id, text):
    async with conn.transaction():
        await conn.execute("INSERT INTO chat_messages ...")
        await conn.execute("INSERT INTO outbound_events (..., status='new')")
    # обе записи в одной транзакции — обе зафиксированы или ни одна.
```

Теперь:

- Если упали посреди транзакции → roll back, **обе** записи потеряны. На retry `process_client_job` сделает всё заново. Согласованность сохранена.
- Если транзакция зафиксирована → `outbound_events` гарантированно содержит запись со статусом `new`. Dispatcher рано или поздно её отправит.
- Если dispatcher упал между `send_message` и `mark_sent` → следующий цикл увидит `status='new'`, отправит снова. Получится дубль на стороне клиента.

Дубль обрабатывает **получатель**: WhatsApp Bridge (Baileys) дедуплицирует по `external_message_id` или `idempotency_key`, не отправляя один и тот же frame дважды клиенту. Получаем at-least-once с pratically-exactly-once-on-the-receiver.

## Часть Б. Структура outbound_events

Из миграций (упрощённо):

```sql
CREATE TABLE outbound_events (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    channel TEXT NOT NULL,                  -- 'whatsapp' | 'telegram' (legacy)
    chat_id BIGINT NOT NULL,
    external_chat_id TEXT,                  -- JID или phone@s.whatsapp.net
    bot_type TEXT DEFAULT 'client',         -- 'client' | 'manager'
    reply_text TEXT,
    reply_markup JSONB,                     -- interactive buttons / list
    image_path TEXT,
    idempotency_key TEXT UNIQUE,            -- защита от дублей
    status TEXT NOT NULL DEFAULT 'new',     -- 'new' | 'sent' | 'failed' | 'dead'
    external_message_id TEXT,               -- что bridge вернул
    sent_at TIMESTAMPTZ,
    last_error TEXT,
    retry_count INT DEFAULT 0
);

CREATE INDEX idx_outbound_status_created
    ON outbound_events (status, created_at)
    WHERE status IN ('new', 'failed');
```

Ключевое:

1. **`idempotency_key UNIQUE`** — INSERT с тем же ключом упадёт `ON CONFLICT`, мы используем `ON CONFLICT DO NOTHING`. Защита от двойного INSERT'а от воркера (например, если `apply_actions` зашёл дважды).
2. **Partial index** на `(status, created_at)` для быстрого `SELECT WHERE status='new' ORDER BY created_at LIMIT 20`.
3. Статус `dead` — для permanent failures, которые ретраить нет смысла (например, Telegram-events после decommission).

## Часть В. dispatch_once шаг за шагом

[src/queue/outbox_dispatcher.py:17](../../../src/queue/outbox_dispatcher.py):

```python
async def dispatch_once(pg_pool) -> int:
    events = await postgres.get_pending_outbound(pg_pool, limit=20)
    sent = 0
    for event in events:
        channel = event.get("channel") or "whatsapp"
        if channel == "whatsapp" and event.get("external_message_id"):
            # Уже отправлено в реальности — просто помечаем sent
            await postgres.mark_outbound_sent(
                pg_pool, int(event["id"]),
                external_message_id=str(event["external_message_id"]),
            )
            continue
        if channel != "whatsapp":
            # Telegram — не отправляем (decommissioned)
            await postgres.mark_outbound_dead(pg_pool, int(event["id"]), "telegram_decommissioned")
            continue
        active_sender = (manager_whatsapp_sender if event.get("bot_type") == "manager" 
                        else whatsapp_sender)
        chat_id = event.get("external_chat_id") or event["chat_id"]
        try:
            msg_id = await active_sender.send_message(
                "",
                chat_id,
                event.get("reply_text") or " ",
                reply_markup=event.get("reply_markup"),
                idempotency_key=event.get("idempotency_key"),
            )
            await postgres.mark_outbound_sent(
                pg_pool, int(event["id"]),
                external_message_id=str(msg_id) if msg_id is not None else None,
            )
            sent += 1
        except PermanentSendError as exc:
            await postgres.mark_outbound_dead(pg_pool, int(event["id"]), str(exc))
        except Exception as exc:
            await postgres.mark_outbound_failed(pg_pool, int(event["id"]), str(exc))
    return sent
```

### В.1. Получение

`get_pending_outbound(pg_pool, limit=20)` — это `SELECT * FROM outbound_events WHERE status='new' ORDER BY created_at LIMIT 20`. Без `FOR UPDATE SKIP LOCKED`, потому что у нас один dispatcher-поток. Если бы было N — обязательно нужен SKIP LOCKED, чтобы не делить одну запись на двоих.

### В.2. Three branches

**Branch 1: уже sent в реальности.** Если `external_message_id` уже заполнен (предыдущая попытка успела дойти до bridge, но не успела `mark_sent`), мы знаем, что Baileys уже это отправил — просто меняем статус. Не делаем повторный send.

**Branch 2: telegram channel.** Помечаем `dead`. Telegram-канал у нас decommissioned (Phase 10), но в БД остались старые записи.

**Branch 3: настоящий send в whatsapp.** Выбираем sender (client или manager), зовём `send_message`. Возвращает `external_message_id` от Baileys.

### В.3. Обработка ошибок

- **`PermanentSendError`** ([src/bot/errors.py](../../../src/bot/errors.py)) — это ошибка вида «номер не существует», «сообщение слишком длинное», «клиент заблокировал бот». Ретраить бессмысленно. Мечем `dead`, метрика инкрементится.
- **Любой другой `Exception`** — временная ошибка (network, bridge не отвечает, 503). Ставим `failed` (с last_error). На следующем цикле через `retry_count`-логику снова пойдёт в `new` (или останется в `failed`).

### В.4. Run loop

```python
async def run_outbox_dispatcher(pg_pool, interval: int = 15) -> None:
    while True:
        try:
            await dispatch_once(pg_pool)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("outbox_dispatcher_error", extra={"error": str(exc)})
        await asyncio.sleep(interval)
```

Бесконечный цикл с `await asyncio.sleep(15)` между итерациями. Запущен в `run_worker()` через `asyncio.gather(_client_loop(), _manager_loop(), run_outbox_dispatcher(), ...)` — то есть это **одна из 7 параллельных корутин в одном asyncio loop**.

Если dispatcher выкинул exception — ловим, логируем, идём дальше. Не убиваем воркер.

## Часть Г. Идемпотентность send_message

`WhatsAppSender.send_message(token, chat_id, text, reply_markup, idempotency_key)` ([src/bot/whatsapp_sender.py](../../../src/bot/whatsapp_sender.py)) шлёт POST на `http://127.0.0.1:3001/send`. Body содержит `idempotency_key`. Bridge (Node.js + Baileys) использует этот ключ:

1. Если уже видел такой ключ — возвращает закэшированный `messageId` без реальной отправки.
2. Если новый — отправляет через Baileys.sendMessage(), кэширует `(idempotency_key → messageId)`, возвращает.

Кэш в bridge живёт в Redis под `bridge:idem:<key>` с TTL ~24 часа. После этого срока повторный send тех же ключей будет считаться новым, но это OK — клиент к тому времени уже точно увидел.

Вместе со statусom `'new'` → `'sent'` в outbound_events это даёт нам **at-least-once с дедупликацией на bridge**: даже если dispatcher отправит запрос в bridge дважды (потеряли ответ), клиент увидит сообщение один раз.

## Часть Д. Polling vs LISTEN/NOTIFY

У нас polling каждые 15 секунд. Латентность от INSERT outbound до отправки — 0–15 секунд (в среднем 7.5).

Альтернатива — Postgres LISTEN/NOTIFY:

```sql
-- В функции, после INSERT:
NOTIFY outbox_new, '<event_id>';

-- В dispatcher:
LISTEN outbox_new;
```

Под капотом NOTIFY передаётся через shared mem postgres, при COMMIT поднимается в `pg_notify`-pipe. Backend делает `write` на FD клиента, ядро будит dispatcher через epoll. Латентность — единицы миллисекунд.

Почему мы не используем у нас:

1. **Сложность.** asyncpg LISTEN требует отдельного соединения (нельзя смешивать с CRUD). Это +1 connection в пуле.
2. **Не нужно.** 15 секунд — приемлемая латентность для нашей бизнес-задачи (бот для замеров, не trading bot). LLM-ответ всё равно генерируется 5–60 секунд, +15 секунд outbox-латентности — не критично.
3. **При сбоях.** LISTEN-соединение может оборваться (TCP RST, restart Postgres). Polling восстанавливается сам. LISTEN — нужен reconnect-loop.

Когда стоит переключиться: если будем гнать > 1000 outbound в минуту, или если SLA на отклик < 5 секунд.

## Часть Е. Что даёт outbox-pattern архитектурно

| Гарантия | Без outbox | С outbox |
|----------|------------|----------|
| Атомарность (DB+send) | Нет | Да (через DB tx) |
| Durability отправки | Нет | Да (status='new' переживает crash) |
| Idempotency на retry | Зависит от логики send | Да (idempotency_key UNIQUE) |
| Retry-логика | В каждом месте отдельно | Централизованно в dispatcher |
| Latency | sync, ~100мс | async, ~7.5с в среднем |
| Сложность | низкая | средняя |

Trade-off — latency. Получаем целый класс гарантий ценой 7.5 секунд средней задержки.

## В нашем проекте

| Что | Где |
|-----|-----|
| `dispatch_once`, run loop | [src/queue/outbox_dispatcher.py:17, 63](../../../src/queue/outbox_dispatcher.py) |
| Запуск в воркере | [src/queue/worker.py](../../../src/queue/worker.py) — внутри `run_worker()` через `asyncio.gather` |
| INSERT outbound (зовётся из apply_actions) | [src/db/postgres.py:insert_outbound_event](../../../src/db/postgres.py) |
| `get_pending_outbound`, `mark_outbound_sent`, `mark_outbound_failed`, `mark_outbound_dead` | [src/db/postgres.py](../../../src/db/postgres.py) |
| WhatsAppSender HTTP-клиент | [src/bot/whatsapp_sender.py](../../../src/bot/whatsapp_sender.py) |
| Bridge dedup | `whatsapp-bridge/src/lib/idempotency.ts` (или аналог) |
| Метрика | [src/utils/metrics.py](../../../src/utils/metrics.py) — `outbound_events_total{channel, status}` |

## Что попробовать

!!! example "Видеть outbox в работе"
    ```bash
    # 1) Сколько pending-сообщений сейчас
    docker exec -i shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT status, count(*) FROM outbound_events 
       WHERE created_at > now() - interval '1 hour' 
       GROUP BY status;"
    
    # 2) Зависшие в 'new' дольше 5 минут (bug indicator)
    docker exec -i shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT id, chat_id, channel, created_at, last_error 
       FROM outbound_events 
       WHERE status='new' AND created_at < now() - interval '5 minutes'
       ORDER BY created_at LIMIT 20;"
    
    # 3) Распределение latency (от created_at до sent_at)
    docker exec -i shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT 
         percentile_cont(0.5) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM (sent_at - created_at))) AS p50,
         percentile_cont(0.95) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM (sent_at - created_at))) AS p95
       FROM outbound_events
       WHERE sent_at > now() - interval '1 hour';"
    
    # 4) Почему 'failed'
    docker exec -i shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT last_error, count(*) FROM outbound_events 
       WHERE status IN ('failed', 'dead') AND created_at > now() - interval '24h'
       GROUP BY last_error ORDER BY count(*) DESC;"
    
    # 5) Логи диспетчера
    journalctl -u shermos-worker -f -o cat | jq 'select(.message | contains("outbox"))'
    
    # 6) Метрика отправленных
    curl -s http://127.0.0.1:9443/metrics | grep outbound_events_total
    ```

## Контрольные вопросы

1. Может ли клиент получить два одинаковых ответа подряд? Что защищает на каждом из этапов?
2. Что произойдёт, если bridge ответил `200 OK`, но WhatsApp на самом деле не доставил сообщение клиенту?
3. Почему 15 секунд между циклами, а не 1 или 60? Какие соображения?
4. Что бывает, если outbox дольше Postgres-транзакции в `process_client_job` (например, transaction висит из-за блокирующего LLM-вызова)?
5. Если бы мы переходили на LISTEN/NOTIFY — какие изменения в коде понадобились бы и какие новые failure-modes появились бы?

## Ссылки

- [Pat Helland — Life Beyond Distributed Transactions](https://queue.acm.org/detail.cfm?id=3025012) — оригинальная статья
- [Microservices.io — Outbox Pattern](https://microservices.io/patterns/data/transactional-outbox.html)
- [Postgres LISTEN/NOTIFY](https://www.postgresql.org/docs/current/sql-notify.html)
- [src/queue/outbox_dispatcher.py](../../../src/queue/outbox_dispatcher.py)
- [src/db/postgres.py](../../../src/db/postgres.py) — функции `*_outbound`

## Дальше

[Часть 8: HMAC bridge-secret и безопасность](../08-ops/security.md).
