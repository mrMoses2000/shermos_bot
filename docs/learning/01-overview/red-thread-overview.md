# Красная нить — путь WhatsApp-сообщения (обзор)

## О чём эта глава

Здесь мы один раз, **в общих чертах**, проходим путь одного сообщения от пальца клиента до его глаз — на ответ. В каждом из 8 шагов даны ссылки на «глубокие» главы, где этот шаг разбирается со всеми деталями (вплоть до структур ядра).

Сценарий — реалистичный:

> Клиент Айдар (новый, не в БД) пишет нам в WhatsApp: «Здравствуйте, нужна перегородка 2×2,5 м, тонировка серая. Сколько будет стоить?»

Мы не пишем здесь ничего «как мог бы быть» — каждое утверждение опирается на конкретный код в `src/`. После этой главы ваша картина мира должна быть в общих чертах сложена; дальше учебник просто открывает каждый шаг в отдельной зум-главе.

## Карта 8 шагов

```mermaid
sequenceDiagram
    autonumber
    participant Phone as Айдар (WhatsApp)
    participant Meta as WhatsApp / Meta
    participant Bridge as shermos-wa-client<br/>(Node.js / Baileys)
    participant API as shermos-api<br/>(FastAPI)
    participant Redis
    participant PG as Postgres
    participant Worker as shermos-worker
    participant Gemini as Gemini CLI
    participant Outbox as outbox_dispatcher

    Phone->>Meta: текст «нужна перегородка...»<br/>(WhatsApp Web protocol, шифрованно)
    Meta->>Bridge: WSS frame (зашифрован Signal)
    Bridge->>Bridge: расшифровка, парсинг
    Bridge->>API: POST /internal/whatsapp/inbound<br/>(loopback HTTP, HMAC)
    API->>PG: INSERT inbound_events
    API->>Redis: LPUSH queue:incoming Job
    API-->>Bridge: 200 OK {queued:true}

    Worker->>Redis: BLMOVE queue:incoming →<br/>queue:processing:client
    Worker->>Redis: SET user:{chat_id} NX EX 360
    Worker->>PG: SELECT history, state, slots
    Worker->>Gemini: subprocess(stdin=prompt)
    Gemini-->>Worker: stdout = JSON{actions, reply_text}
    Worker->>Worker: parse_actions, apply_actions
    Worker->>PG: INSERT order, render_paths
    Worker->>PG: INSERT outbound_events (status='new')
    Worker->>Redis: LREM processing:client (ack)

    Outbox->>PG: SELECT outbound_events WHERE status='new'
    Outbox->>Bridge: POST /send {to, text, image}
    Bridge->>Meta: WSS frame (зашифрован)
    Meta->>Phone: доставка
```

## Шаг 1. Палец → WhatsApp-сервер

Айдар нажимает «Отправить» в WhatsApp на своём телефоне. WhatsApp-клиент:

1. Берёт зашифрованный пакет с Signal-сессионными ключами Айдара и нашего «бот-номера».
2. Шифрует payload (Curve25519 + AES-GCM по Signal Double Ratchet).
3. Заворачивает в WhatsApp-frame (бинарный формат, проприетарный).
4. Шлёт через активное TLS-соединение с `mmg.whatsapp.net:443` (long-lived WSS).

С нашей стороны это «чёрный ящик» — мы не имеем дела с серверами Meta. Углубляться в Signal Double Ratchet мы не будем (это отдельный курс), но в [главе про Baileys](../04-bridge/baileys.md) мы посмотрим, как WhatsApp-сессия выглядит на нашем конце.

## Шаг 2. WhatsApp-сервер → наш bridge

Процесс `shermos-wa-client` — это Node.js, в котором работает [Baileys](https://github.com/WhiskeySockets/Baileys). При старте Baileys устанавливает long-lived WSS-соединение с `web.whatsapp.com` (на самом деле сейчас это `g.whatsapp.net` или `mmg.whatsapp.net`; URL зависит от версии). Это соединение **всё время открыто**, по нему идёт «push» от WhatsApp, как только что-то происходит у любого нашего клиента.

В этот момент уже на уровне ядра Linux на нашей EC2 происходит интересное:

1. **NIC** (виртуальная сетевая карта `ens5`, virtio-net в EC2) получает Ethernet-фрейм с входящим TCP-сегментом.
2. Драйвер `virtio_net` в ядре через **NAPI** забирает его, кладёт в `sk_buff` и шлёт в `netif_receive_skb`.
3. IP-стек проверяет destination = наш IP, передаёт в TCP-стек.
4. `tcp_v4_rcv` находит сокет, который слушает этот четырёхугольник (`(meta_ip, 443, our_ip, ephemeral_port)`), кладёт payload в receive queue сокета.
5. Сокет помечает «есть что читать», и так как FD сокета зарегистрирован в `epoll` Node.js (libuv), epoll ставит этот FD в готовый набор.
6. `epoll_wait` в Node.js просыпается, libuv читает из сокета через `read(2)`, передаёт байты в WebSocket-парсер Baileys.

Этот путь подробно — в [главе про путь пакета](../02-os-and-network/packet-journey.md). Здесь важно понимать: **мы как процесс ничего не делаем сами — нас будит ядро по факту прихода данных**, и пробуждение это идёт через `epoll`. Это базовая схема для всего, что у нас есть на серверной стороне.

## Шаг 3. Bridge → API

Baileys сообщает Node.js-приложению: «вот тебе новое сообщение `{ jid: '996555...@s.whatsapp.net', text: '...' }`». Наш Node.js-код в `whatsapp-bridge/src/index.ts` ловит это событие, нормализует payload и делает **HTTP POST** на:

```
http://127.0.0.1:9443/internal/whatsapp/inbound
```

С заголовком `X-Bridge-Secret: <hex>` — это HMAC по shared-секрету, которым удостоверяемся, что POST реально от bridge'а.

Поскольку target — `127.0.0.1`, ядро Linux не отправляет пакет в сетевую карту: оно знает, что это loopback, и ходит «коротким путём» через `lo`-интерфейс. Подробно — в [секции про loopback fast path](../02-os-and-network/packet-journey.md#loopback-fast-path). Никакой сетевой карты, никакого MTU-фрагментирования, очень дёшево (~5–10 микросекунд на запрос/ответ).

## Шаг 4. API принимает и кладёт в очередь

В нашем коде это — `src/api/routes_whatsapp.py:25`:

```python
@router.post("/internal/whatsapp/inbound")
async def whatsapp_inbound(request: Request) -> dict:
    if not is_bridge_secret_valid(request.headers.get("x-bridge-secret")):
        raise HTTPException(status_code=401, detail="unauthorized")

    payload = await request.json()
    redis_client = await _get_redis_client(request)
    result = await enqueue_whatsapp_inbound(
        request.app.state.pg_pool,
        redis_client,
        payload,
    )
    return {"ok": True, **result}
```

`enqueue_whatsapp_inbound` (`src/bot/whatsapp_ingress.py:114`) делает три ключевые вещи:

1. **Дедупликация.** `mark_external_update_received` в Postgres-таблице `processed_updates` — `INSERT … ON CONFLICT DO NOTHING`. Если такой `external_id` уже видели — возвращает `is_new=False`, и мы возвращаем `{"queued": false, "duplicate": true}`. Bridge может смело ретраить.
2. **Архивация.** `insert_inbound_event` пишет полный payload в `inbound_events` — это `JSONB`-колонка, мы храним «как пришло» для аудита.
3. **Маршрутизация.** На основании списка `manager_whatsapp_numbers` и того, на какой бот-номер пришло сообщение (`bridge_role`), решаем, в `queue:incoming` или в `queue:manager` его класть. Затем — `await redis_client.enqueue_job(queue_name, job)`, что внутри — `LPUSH key payload_json` (`src/db/redis_client.py:41`).

После `LPUSH` API мгновенно возвращает `200 OK`. Bridge свободен. Сообщение **в очереди**, и кто-то, может быть, его никогда и не возьмёт — но это уже не проблема bridge'а. Это очень важная архитектурная деталь: **мы не блокируем входящий путь LLM-вычислениями.**

## Шаг 5. Воркер забирает

В отдельном systemd-сервисе `shermos-worker` крутится цикл — `_client_loop` в `src/queue/worker.py:965`:

```python
async def _client_loop(...):
    while not stop_event.is_set():
        job = await redis_client.dequeue_job_safe(
            CLIENT_QUEUE,             # "queue:incoming"
            CLIENT_PROCESSING_QUEUE,  # "queue:processing:client"
            timeout=5,
        )
        if job is None:
            continue
        try:
            await process_client_job(job, ...)
        finally:
            await redis_client.ack_job(CLIENT_PROCESSING_QUEUE, job)
```

Главная функция тут — `dequeue_job_safe` (`src/db/redis_client.py:54`), которая под капотом делает:

```
BLMOVE queue:incoming queue:processing:client RIGHT LEFT 5
```

Это атомарная команда Redis. **Она либо забирает один элемент с правого конца `queue:incoming`, либо ждёт до 5 секунд**. Если за это время пришёл новый — забирает его и параллельно (атомарно!) кладёт в `queue:processing:client`.

Зачем нужен `processing`-список? Если воркер в этот момент упадёт (kill -9, OOM, перезагрузка) — задача не пропадёт: она лежит в `queue:processing:client`. При следующем старте воркер запускает `recover_stuck_jobs` (`src/queue/worker.py:726`), который перетаскивает старые элементы из `processing` обратно в `incoming` и обрабатывает заново.

Подробно про `BLMOVE`, что под ним в `t_list.c` Redis, и почему он атомарен — в [Redis #2](../06-redis-queue/redis-internals-2.md). Подробно про нашу очередь и recovery — в [«Наша очередь»](../06-redis-queue/our-queue.md).

## Шаг 6. Воркер думает: контекст, промпт, Gemini

Внутри `process_client_job` (`src/queue/worker.py:414`) — это самая сложная функция в проекте. Скелет:

```python
async def process_client_job(job: Job, pg_pool, redis_client, sender):
    chat_id = job.chat_id

    # 6.1 Лок
    locked = await redis_client.acquire_user_lock(chat_id, ttl=CLIENT_LOCK_TTL_SECONDS)
    if not locked:
        await _schedule_locked_client_job(redis_client, job)  # отложить
        return

    try:
        # 6.2 Загрузить контекст
        client = await postgres.get_client_by_chat_id(pg_pool, chat_id)
        state = await postgres.get_conversation_state(pg_pool, chat_id)
        history = await postgres.get_chat_messages(pg_pool, chat_id, max=20)
        slots = await _load_available_slots(pg_pool, days=3)

        # 6.3 Спецслучаи (callback, command, voice)
        if job.msg_type == "voice":
            text = await _resolve_voice_text(job)
        ...

        # 6.4 Собрать промпт
        prompt = build_prompt(text, client, state, history, slots, ...)

        # 6.5 Вызвать LLM
        async with llm_semaphore:
            raw_llm = await call_llm(prompt)

        # 6.6 Распарсить
        parsed = parse_actions(raw_llm)

        # 6.7 Применить действия
        action_result = await apply_actions(parsed, chat_id, ..., pg_pool, redis_client)

        # 6.8 Записать ответ в outbox
        await send_and_record(pg_pool, sender, "", chat_id, parsed.reply_text)

        # 6.9 Записать в историю
        await postgres.insert_chat_message(pg_pool, chat_id, "user", text)
        await postgres.insert_chat_message(pg_pool, chat_id, "assistant", parsed.reply_text)
    finally:
        await redis_client.release_user_lock(chat_id)
```

Зум на `call_llm` — **это subprocess**, не HTTP. Воркер делает `fork(2)+exec(2)` на бинарь `gemini`, передаёт промпт через stdin (через `pipe(2)`), читает stdout. Это медленно — 5–60 секунд. Чтобы воркер не застрял на одном запросе, мы:

- держим `MAX_LLM_CONCURRENCY=2` (`src/config.py`) — `asyncio.Semaphore`, ограничивающий параллельность;
- ставим жёсткий timeout `LLM_TIMEOUT_SECONDS=90`, после которого процесс убивается `SIGKILL`.

Что Gemini возвращает — это JSON вида:

```json
{
  "reply_text": "Айдар, привет! Подскажите, пожалуйста: ...",
  "actions": [
    {"type": "render_partition", "params": {"width_mm": 2000, "height_mm": 2500, "tint": "grey"}},
    {"type": "state_patch", "patch": {"mode": "rendering"}}
  ]
}
```

Подробно про subprocess, fork/exec и pipe — в [главе про Gemini как subprocess](../07-worker/gemini-subprocess.md).

## Шаг 7. apply_actions: разветвление

`apply_actions` в `src/llm/actions_applier.py:79` — это switch по типу действия:

| Action type | Что делает |
|-------------|------------|
| `render_partition` | Валидирует параметры → `render_engine.create_partition` (внутри — pyrender + trimesh, генерация триангулированной сетки и HDR-рендер на CPU) → сохраняет PNG в `data/gallery/` → считает цену через `pricing_engine.calculate` → создаёт запись в `orders`. |
| `schedule_measurement` | Парсит дату/время → проверяет, что слот свободен → `INSERT INTO measurements` со статусом `pending_confirmation` → ставит таймер auto-confirm через 15 минут (отдельная задача в воркере). |
| `update_measurement` | Меняет уже созданный замер. |
| `propose_reschedule` | (для менеджера) предлагает клиенту новое время, отправив сообщение в его очередь. |
| `state_patch` | UPSERT в `conversation_states` — мы запоминаем, что бот сейчас в режиме `rendering`/`scheduling`/`idle`, чтобы LLM на следующем шаге это видел. |

Каждое действие пишет в Postgres. Каждое исходящее сообщение клиенту — не отправляется напрямую, а **кладётся в `outbound_events`** со статусом `new`. Это outbox pattern.

Подробно — в [главе apply_actions](../07-worker/apply-actions.md).

## Шаг 8. Outbox → bridge → клиент

Параллельно с `_client_loop` в воркере крутится `run_outbox_dispatcher` (`src/queue/outbox_dispatcher.py:17`):

```python
async def run_outbox_dispatcher(pg_pool, interval=15):
    while not stop_event.is_set():
        await dispatch_once(pg_pool)
        await asyncio.sleep(interval)
```

`dispatch_once`:

1. `SELECT * FROM outbound_events WHERE status='new' ORDER BY created_at LIMIT 20`.
2. Для каждого события: вызывает `sender.send_message(chat_id, text, reply_markup)`.
3. `WhatsAppSender.send_message` → POST `http://127.0.0.1:3001/send` с JSON `{to, text, interactive_buttons}`.
4. Bridge принимает, через Baileys кодирует в WhatsApp-frame, шифрует Signal-ключами Айдара, шлёт через WSS в Meta.
5. Meta доставляет до телефона Айдара.
6. На нашей стороне: `mark_outbound_sent(event_id, external_message_id)` → статус `sent`.

Если bridge ответил `503` (например, WhatsApp-соединение временно отвалилось), отправка остаётся со статусом `new`, и следующий цикл (через 15 секунд) попробует снова. Идемпотентность гарантируется тем, что `external_message_id` уникальный, и Baileys сам не отправит дубль.

Подробно — в [главе про outbox](../07-worker/outbox.md).

## Полный список задействованных компонентов

Для одного сообщения, прошедшего полный путь, в работе участвовали:

- **2 ядра Linux** (наше + Meta) — приём и отправка пакетов, маршрутизация, TCP, шифрование (через CPU AES-NI).
- **3 syscall-классов**: `epoll_wait` (вся I/O-часть), `read/write/sendmsg/recvmsg` (потоки), `clone+execve` (Gemini-subprocess).
- **3 ивент-лупа**: libuv в Node.js, asyncio в Python (FastAPI и worker — два независимых лупа), `ae.c` в Redis.
- **2 базы данных**: Postgres (≥ 6 запросов на одно сообщение), Redis (≥ 5 команд).
- **1 LLM-подпроцесс** — Gemini CLI.
- **3 HTTP-соединения** на loopback: bridge → API, worker → bridge, outbox → bridge.
- **2 WSS-соединения** наружу: bridge ↔ Meta (long-lived).
- **1 HTTPS-соединение** наружу: Gemini → Google (новое на каждый вызов или keep-alive — зависит от реализации CLI).

Среднее время полного round-trip: **5–60 секунд** (доминирует LLM). Из них наш код «делает работу» порядка 50–200 мс; всё остальное — ожидание Gemini.

## Зачем это всё

Каждый из 8 шагов имеет свой смысл и не может быть «убран» без проблем:

| Шаг | Что развалится, если убрать |
|-----|------------------------------|
| Bridge | Мы не можем общаться с WhatsApp без Baileys-клиента. WhatsApp Web protocol — недокументирован, реализовать самим — отдельный проект. |
| API → Redis | Если bridge будет ждать LLM-генерации синхронно, он заблокируется по таймауту WhatsApp. |
| Postgres `inbound_events` | Без аудита мы не сможем понять, когда что пришло, в случае спора. |
| User-lock | Параллельная обработка двух сообщений одного клиента → race на `conversation_state`. |
| Gemini subprocess | Это просто «как Gemini у нас работает» — у CLI нет HTTP API, который мы могли бы дёрнуть напрямую (есть генеративный SDK, но мы используем CLI ради OAuth и удобства). |
| Outbox | Без него повторная отправка после сбоя приведёт к двойному запуску LLM. |
| Bridge → WhatsApp | Аналогично шагу 1. |

## Что дальше

Эта глава — связующая. Следующие 7 частей — каждая зум в один кусок:

- [Путь пакета через ядро](../02-os-and-network/packet-journey.md) — детально шаги 2 (приём) и 8 (отправка) на уровне ядра.
- [Syscalls и ABI](../02-os-and-network/syscalls-and-asm.md) — как user-space общается с ядром, с ассемблером.
- [Сокеты, epoll, asyncio](../02-os-and-network/sockets-epoll-asyncio.md) — как работает «спать пока не придёт».
- [Namespaces и Docker](../02-os-and-network/namespaces-and-docker.md) — что такое контейнер.
- [Часть 3](../03-services/systemd.md) — как 5 сервисов поднимаются.
- [Часть 4](../04-bridge/baileys.md) — что делает Baileys.
- [Часть 5](../05-api-and-db/fastapi.md) — FastAPI + asyncpg + Postgres.
- [Часть 6](../06-redis-queue/redis-internals-1.md) — Redis изнутри.
- [Часть 7](../07-worker/pipeline.md) — воркер шаг за шагом.
- [Часть 8](../08-ops/security.md) — эксплуатация.

## Контрольные вопросы

1. На каком этапе пути сообщения может произойти **первая** потеря данных, и какой механизм её предотвращает?
2. Если воркер упал между `INSERT outbound_events` и завершением функции — клиент получит ответ или нет?
3. Что произойдёт, если Айдар напишет 5 сообщений за 1 секунду подряд?
4. Сколько раз `process_client_job` может быть вызвана для одного и того же `update_id`? Что бывает на повторных вызовах?
5. Если Gemini ответил мусором, который не парсится, — что увидит клиент?
