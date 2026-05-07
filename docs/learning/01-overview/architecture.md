# Архитектура с высоты птичьего полёта

## Что мы изучаем и зачем

В этой главе мы рисуем карту всей системы — не глубоко, но **полно**: какие процессы существуют, в каких контейнерах они живут, какие протоколы их связывают, и какие данные через них текут. Это «оглавление» к остальным частям учебника. Любая последующая глава даёт zoom-in в один из блоков на этой карте.

## Состав системы

Shermos-bot — это бот для продаж стеклянных перегородок. Клиент пишет в WhatsApp, описывает свою хотелку (размеры, тип стекла, тонировка), бот ведёт диалог через LLM (Gemini), при необходимости строит 3D-рендер изделия, считает цену и ставит запись на замер. Менеджер получает уведомления в свой WhatsApp с кнопками подтвердить/отклонить.

Вся система разбита на следующие **независимые процессы**, каждый из которых работает как отдельный systemd-сервис на одной EC2-машине (Ubuntu 24.04, AWS eu-central-1 / Frankfurt):

| Сервис (systemd) | Что это | Язык | Куда слушает |
|-------------------|---------|-------|--------------|
| `shermos-api` | FastAPI приложение | Python (uvicorn) | TCP `127.0.0.1:9443` |
| `shermos-worker` | Воркер очереди + outbox | Python (asyncio) | — (только клиент Redis/PG) |
| `shermos-wa-client` | WhatsApp-бридж клиента | Node.js (Baileys) | TCP `127.0.0.1:3001` |
| `shermos-wa-manager` | WhatsApp-бридж менеджера | Node.js (Baileys) | TCP `127.0.0.1:3002` |
| `shermos-webhook` | (исторический Telegram-вебхук, выведен) | Python | — |

Плюс две **stateful-зависимости**, которые крутятся в Docker через `docker-compose.prod.yml`:

| Контейнер | Что это | Порт |
|-----------|---------|------|
| `shermos_bot_postgres_1` | PostgreSQL 16 | TCP `127.0.0.1:5432` |
| `shermos_bot_redis_1` | Redis 7 | TCP `127.0.0.1:6379` |

И один **внешний сервис**:

- **Gemini CLI** — LLM от Google, вызывается воркером как **subprocess** (через `fork`/`exec`), общается с Google по HTTPS через OAuth-токен, лежащий в `~/.gemini/`.

## Карта потоков

```mermaid
flowchart LR
    subgraph CLIENT["Клиент"]
        WA1[WhatsApp на телефоне]
    end

    subgraph WAINFRA["WhatsApp серверы (Meta)"]
        WAS[mmg.whatsapp.net :443]
    end

    subgraph EC2["EC2 — Ubuntu 24.04"]
        direction TB

        subgraph BRIDGE["Node.js процессы (systemd)"]
            BC[shermos-wa-client<br/>Baileys :3001]
            BM[shermos-wa-manager<br/>Baileys :3002]
        end

        subgraph PY["Python процессы (systemd)"]
            API[shermos-api<br/>FastAPI :9443]
            WRK[shermos-worker<br/>asyncio loop]
        end

        subgraph DOCKER["Docker — bridge net 172.17.0.0/16"]
            PG[(Postgres 16<br/>:5432)]
            RD[(Redis 7<br/>:6379)]
        end

        GEM["Gemini CLI<br/>(subprocess)"]
    end

    subgraph GOOGLE["Google"]
        GAPI[generativelanguage<br/>googleapis.com :443]
    end

    WA1 <-->|"WhatsApp Web<br/>protocol (Noise/WS)"| WAS
    WAS <-->|"WSS :443"| BC
    WAS <-->|"WSS :443"| BM

    BC -->|"POST /internal/whatsapp/inbound<br/>(loopback HTTP)"| API
    BM -->|"POST /internal/whatsapp/inbound"| API
    API -->|"LPUSH queue:incoming /<br/>queue:manager"| RD
    API -->|"INSERT inbound_events"| PG

    WRK -->|"BLMOVE queue:incoming<br/>→ queue:processing:client"| RD
    WRK -->|"SELECT/INSERT/UPDATE"| PG
    WRK -->|"fork+exec, stdin/stdout pipes"| GEM
    GEM -->|"HTTPS"| GAPI

    WRK -->|"INSERT outbound_events"| PG
    WRK -->|"POST /send"| BC
    WRK -->|"POST /send"| BM
    BC -->|"Encrypted Signal-protocol<br/>WebSocket frame"| WAS
    BM -->|"WebSocket frame"| WAS

    style WA1 fill:#cfe,stroke:#5a5
    style WAS fill:#fec,stroke:#a85
    style GAPI fill:#fec,stroke:#a85
    style RD fill:#fcc,stroke:#a55
    style PG fill:#cce,stroke:#55a
    style GEM fill:#eef,stroke:#55a
```

Стрелки — направления установления соединения и направления данных по логике запроса. Все TCP-соединения внутри EC2 — на `127.0.0.1` (loopback) или через Docker-bridge `172.17.0.1`.

## Жизнь сообщения — короткая версия

Подробно мы её разбираем в [главе про красную нить](red-thread-overview.md) и потом ещё детальнее в каждом релевантном слое. Здесь — общая канва на 8 шагов, чтобы было понятно, что куда привязано:

1. **Клиент пишет в WhatsApp.** Сообщение через WhatsApp-сервер Meta доставляется по WSS (WebSocket Secure) до процесса `shermos-wa-client`.
2. **Bridge принимает.** Baileys внутри Node.js расшифровывает (Signal protocol) полученный фрейм, превращает его в JSON и шлёт **HTTP POST** на `http://127.0.0.1:9443/internal/whatsapp/inbound`. Подписывает HMAC по shared-secret.
3. **API принимает.** FastAPI-хендлер `whatsapp_inbound` (`src/api/routes_whatsapp.py:25`) проверяет HMAC, сохраняет «как есть» в Postgres-таблицу `inbound_events` (для аудита) и зовёт `enqueue_whatsapp_inbound` (`src/bot/whatsapp_ingress.py:114`).
4. **Очередь.** `enqueue_whatsapp_inbound` решает, в какую очередь — клиент или менеджер — кладётся задача (по списку телефонов менеджеров), и делает `LPUSH queue:incoming` (`src/db/redis_client.py:41`).
5. **Воркер забирает.** Сервис `shermos-worker` крутит цикл `_client_loop` (`src/queue/worker.py:965`), который вечно делает `BLMOVE queue:incoming → queue:processing:client` (`src/db/redis_client.py:54`). Это атомарное «забрал и пометил, что в работе».
6. **Воркер думает.** В `process_client_job` (`src/queue/worker.py:414`) загружается контекст (история диалога из Postgres, состояние FSM, доступные слоты для замера), всё это собирается в промпт через `build_prompt` (`src/llm/prompt_builder.py:230`), и вызывается **Gemini CLI** через `call_llm` (`src/llm/executor.py`). Это `subprocess.exec` с пайпами stdin/stdout.
7. **Действия применяются.** Gemini вернул JSON. Парсим (`parse_actions`) → `apply_actions` (`src/llm/actions_applier.py:79`) ветвится: построить рендер? записать на замер? обновить состояние? Каждая ветка пишет в Postgres и/или кладёт исходящие сообщения в `outbound_events`.
8. **Outbox диспетчер шлёт ответ.** Параллельно крутится `run_outbox_dispatcher` (`src/queue/outbox_dispatcher.py:17`), который раз в 15 секунд делает `SELECT * FROM outbound_events WHERE status='new'` и шлёт каждое через `POST /send` обратно в bridge. Bridge превращает HTTP в WhatsApp-сообщение, подписывает Signal-ключами, пушит в WSS — и через Meta-сервер доходит до телефона клиента.

Эти 8 шагов — хребет всего проекта. Всё остальное — детали реализации каждого из них.

## Принципы, на которых построена система

### 1. Stateless процессы, stateful только Postgres и Redis

Все процессы (`shermos-*`) можно перезапускать без потери данных. Любое перманентное состояние — в Postgres. Любое промежуточное состояние очереди и кэша — в Redis. Это позволяет нам делать `systemctl restart shermos-worker` в любой момент: задача, которую он не доел, останется в `queue:processing:client` и будет восстановлена циклом recovery.

### 2. Очередь, а не прямая обработка

API не отвечает Gemini-генерацией прямо на запрос от bridge. Он только **кладёт в очередь** и сразу отдаёт `200 OK`. Воркер забирает асинхронно. Это критично: WhatsApp-bridge должен получить ответ за считанные миллисекунды, иначе он начнёт ретраить, а LLM-ответ может занимать 10–60 секунд.

### 3. Outbox pattern

Воркер не шлёт ответ в WhatsApp напрямую. Он пишет ответ в таблицу `outbound_events` со статусом `new`. Отдельный outbox-диспетчер берёт оттуда и шлёт. Это даёт нам:

- идемпотентность (ретрай отправки безопасен — мы не повторим работу LLM);
- атомарность (ответ и запись в БД делаются в одной транзакции, либо обе видны, либо ни одной).

### 4. User-locks на уровне Redis

Если один и тот же клиент шлёт два сообщения подряд за 100 мс, а воркер занят, мы не хотим параллельно процессить оба — будет race на конверсационном состоянии. Поэтому в начале `process_client_job` берётся **лок на chat_id** через Redis `SET key NX EX ttl`. Если занято — задача с экспоненциальной задержкой откладывается через `queue:delayed:incoming` и будет переоткрыта позже.

### 5. Loopback вместо TLS

Между bridge и API мы говорим по чистому HTTP без TLS, потому что соединение никогда не покидает loopback-интерфейс машины. Аутентификация — HMAC-подписью (`X-Bridge-Secret`), чтобы на машине ни один другой процесс без знания секрета не мог дёрнуть `/internal/...`. Этот компромисс — производительность ↔ безопасность — мы подробно разбираем в [главе про bridge ↔ API](../04-bridge/bridge-to-api.md) и [главе про безопасность](../08-ops/security.md).

### 6. WhatsApp как чужой протокол

WhatsApp Web — это не публичный API. Baileys — реверс-инжинированный клиент. Это значит, что:

- любые изменения протокола Meta могут нас сломать (бывает раз в 1–2 месяца);
- надо очень аккуратно с rate-limit-ами и поведением «как настоящий человек»;
- состояние сессии (Signal-ключи) хранится в Redis под префиксом `baileys:auth:` — потерять его означает потребовать у клиента заново отсканировать QR.

## Что лежит в Postgres, а что в Redis

Это разделение очень важное, и его легко перепутать. Запомните на старте:

**Postgres — источник истины. Всё, что нельзя терять.**

- `inbound_events` — каждое входящее (для аудита, не для логики)
- `outbound_events` — исходящий «спул» (см. outbox pattern)
- `chat_messages` — история диалога (контекст для LLM)
- `clients` — клиенты
- `orders` — расчёты
- `measurements` — записи на замер
- `prices`, `materials` — справочники

**Redis — горячее, эфемерное, можно перезалить.**

- `queue:incoming`, `queue:processing:client`, `queue:delayed:incoming` — очереди клиентов
- `queue:manager`, `queue:processing:manager` — очереди менеджера
- `user:{chat_id}` — лок на одного пользователя (TTL)
- `baileys:auth:*` — состояние WhatsApp-сессии (исключение из правила «эфемерно» — потеря требует переподключения)
- `pricing:*` — кэш цен
- `render:*` — кэш рендеров

При сбое Redis всё, что в очередях, теряется — но Postgres `inbound_events` остаётся, и мы можем (теоретически) переподнять. На практике мы не переподнимаем — если клиент за минуту не получил ответ, он напишет заново.

## Что в каком коде искать

Краткая навигация по `src/`, чтобы вы понимали, куда лезть, когда мы будем углубляться:

```
src/
├── api/              # FastAPI — REST для bridge и mini-app
│   ├── app.py                  # фабрика приложения, lifespan, CORS
│   ├── routes_whatsapp.py      # /internal/whatsapp/inbound — точка входа
│   ├── routes_orders.py        # CRUD заявок для CMS
│   ├── routes_measurements.py  # запись на замер
│   └── routes_auth.py          # OTP + JWT для менеджеров CMS
│
├── bot/              # Адаптеры мессенджеров
│   ├── whatsapp_sender.py      # HTTP-клиент к Node.js bridge
│   ├── whatsapp_ingress.py     # парсинг inbound от bridge → Job → Redis
│   ├── sender_common.py        # общая логика "записал в outbox + отправил"
│   ├── transcribe.py           # AssemblyAI для голосовых
│   └── keyboards.py            # построение interactive-кнопок WhatsApp
│
├── queue/            # Очередь и фоновые задачи
│   ├── worker.py               # главный pipeline (~1000 строк)
│   └── outbox_dispatcher.py    # отправка из outbound_events
│
├── db/               # Хранилища
│   ├── postgres.py             # пул, миграции, все CRUD
│   └── redis_client.py         # очереди, локи, кэш
│
├── llm/              # Всё про LLM
│   ├── executor.py             # subprocess.exec(gemini), таймаут, семафор
│   ├── prompt_builder.py       # сборка промпта
│   ├── actions_parser.py       # JSON ответа → Pydantic
│   ├── actions_applier.py      # исполнение действий
│   └── conversation_memory.py  # суммаризация старого контекста
│
├── engine/           # Бизнес-логика
│   ├── measurement_service.py  # запись на замер, слоты
│   ├── pricing_engine.py       # расчёт цены
│   ├── render_engine.py        # запуск 3D-рендера
│   └── fsm.py                  # конечный автомат состояний диалога
│
├── render/           # 3D-рендер pyrender + trimesh
│   └── create_partition.py     # ~46k строк (с генерацией геометрии)
│
├── config.py         # pydantic Settings (читает .env)
└── models.py         # Pydantic-модели (Job, Action* и т. д.)
```

Сторонние процессы:

```
whatsapp-bridge/      # Node.js, Baileys
├── src/
│   ├── index.ts                # Express server
│   ├── routes/
│   │   ├── send.ts             # POST /send
│   │   ├── pair.ts             # QR / phone-code pairing
│   │   └── status.ts
│   └── baileys/                # подключение и обработка событий
└── package.json

mini-app/             # React + Vite (CMS для менеджеров)
├── src/
└── package.json
```

## Что НЕ входит в систему

Чтобы вы не искали — этого нет:

- **Telegram.** Был, отключили. Кода в `src/bot/` под Telegram сейчас нет. В `requirements.txt` нет `aiogram` / `python-telegram-bot`. Любой `telegram_*`-флаг в коде — наследие, помечается как «decommissioned» и пропускается.
- **Celery / RQ.** Очередь самописная на Redis-листах. См. [нашу очередь](../06-redis-queue/our-queue.md).
- **SQLAlchemy.** ORM нет. Используется чистый `asyncpg` с написанными вручную SQL и JSONB-кодеками.
- **Kubernetes.** Один EC2, systemd, Docker для stateful-сервисов. Сложности на наш масштаб не нужно.
- **CI/CD-пайплайн.** Деплой — `git pull && systemctl restart`. См. [дев-цикл](../08-ops/dev-cycle.md).

## Контрольные вопросы

Прежде чем двигаться дальше, проверьте, что вы можете ответить:

1. Если `shermos-worker` упадёт прямо посреди обработки задачи, что будет с этой задачей?
2. Почему bridge шлёт API HTTP-запрос, а не кладёт сразу в Redis сам?
3. Какие данные пропадут, если Redis перестанет существовать? А если Postgres?
4. Зачем нужен outbox-диспетчер, если воркер мог бы отправлять ответ сам?
5. Сколько TCP-соединений установит воркер, чтобы обработать одно сообщение? (С точностью до порядка.)

Ответы — в дальнейших главах. Если на 4 из 5 вопросов вы уже знаете ответ из общего опыта — можно листать [красную нить](red-thread-overview.md). Если нет — всё впереди.
