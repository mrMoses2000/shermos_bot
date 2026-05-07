# Redis #1: ae.c, RESP, RDB/AOF

## Что мы изучаем и зачем

Redis — главная «магия» нашего проекта: очередь, локи, кэш — всё на нём. Чтобы понимать гарантии, которые он нам даёт, надо знать, **как он работает изнутри**. Это первая из двух глав по Redis.

В этой главе:

1. Архитектура процесса Redis (один поток!) и его event loop `ae.c`.
2. Протокол RESP — что именно бежит по TCP между нашим Python-кодом и Redis.
3. Persistence: RDB и AOF — как переживается перезапуск.

В следующей ([Redis #2](redis-internals-2.md)) — типы данных в C и реализация конкретных команд (LPUSH, BLMOVE, LREM), которые мы используем в очереди.

## Часть А. Архитектура процесса Redis

### А.1. Один процесс, один поток

Redis-сервер — **однопоточное** приложение. Все команды от всех клиентов обрабатываются последовательно в одном основном потоке. Это даёт нам критическое свойство:

> **Любая отдельная команда атомарна относительно любой другой команды.**

Если мы делаем `LPUSH list payload`, и в этот же момент кто-то делает `LREM list 1 payload` — они **не выполнятся одновременно**. Один из них дождётся другого.

Это объясняет, почему многие наши паттерны очереди выглядят «слишком просто» по сравнению с обычной concurrent-программой: мы не должны защищать что-либо — Redis это уже делает за нас.

🔬 **Глубже:** многопоточность в Redis есть, но узкоспециализированная — в Redis 6+ I/O reading/writing на сокеты делается в пуле потоков (опция `io-threads`). Сами команды по-прежнему выполняются в одном основном потоке. Также в фоне работают потоки для AOF rewrite, RDB save, lazy free.

### А.2. Event loop: `ae.c`

Сердце Redis — собственный event loop, реализованный в [src/ae.c](https://github.com/redis/redis/blob/unstable/src/ae.c). Это аналог `asyncio` в Python или `libuv` в Node.js, но написанный специально под Redis.

Структура `aeEventLoop`:

```c
/* src/ae.h */
typedef struct aeEventLoop {
    int maxfd;
    int setsize;
    aeFileEvent *events;     /* registered events (по FD) */
    aeFiredEvent *fired;     /* fired events */
    aeTimeEvent *timeEventHead;
    int stop;
    void *apidata;           /* implementation-specific (epoll/kqueue/select) */
    aeBeforeSleepProc *beforesleep;
    aeBeforeSleepProc *aftersleep;
    int flags;
} aeEventLoop;
```

Главный цикл:

```c
/* src/ae.c (упрощённо) */
void aeMain(aeEventLoop *eventLoop) {
    eventLoop->stop = 0;
    while (!eventLoop->stop) {
        aeProcessEvents(eventLoop, AE_ALL_EVENTS|AE_CALL_BEFORE_SLEEP|AE_CALL_AFTER_SLEEP);
    }
}

int aeProcessEvents(aeEventLoop *eventLoop, int flags) {
    /* 1. Beforesleep callback (там сейчас flush AOF, и ещё много чего) */
    if (eventLoop->beforesleep != NULL && flags & AE_CALL_BEFORE_SLEEP)
        eventLoop->beforesleep(eventLoop);

    /* 2. Ждём готовых FD через epoll/kqueue/select */
    numevents = aeApiPoll(eventLoop, tvp);
    
    /* 3. Обрабатываем готовые FD: для каждого зовём read- или write-handler */
    for (j = 0; j < numevents; j++) {
        aeFileEvent *fe = &eventLoop->events[fd];
        if (mask & AE_READABLE)
            fe->rfileProc(eventLoop, fd, fe->clientData, mask);
        if (mask & AE_WRITABLE)
            fe->wfileProc(eventLoop, fd, fe->clientData, mask);
    }

    /* 4. Time events (expire, replication ping, etc.) */
    processTimeEvents(eventLoop);

    /* 5. Aftersleep callback */
    if (eventLoop->aftersleep != NULL && flags & AE_CALL_AFTER_SLEEP)
        eventLoop->aftersleep(eventLoop);
}
```

`aeApiPoll` — это абстракция над несколькими backend'ами:

| Backend | Файл | Где используется |
|---------|------|-------------------|
| epoll | [src/ae_epoll.c](https://github.com/redis/redis/blob/unstable/src/ae_epoll.c) | Linux (наш случай) |
| kqueue | [src/ae_kqueue.c](https://github.com/redis/redis/blob/unstable/src/ae_kqueue.c) | macOS, BSD |
| evport | [src/ae_evport.c](https://github.com/redis/redis/blob/unstable/src/ae_evport.c) | Solaris |
| select | [src/ae_select.c](https://github.com/redis/redis/blob/unstable/src/ae_select.c) | везде, fallback |

На Linux `aeApiPoll` зовёт `epoll_wait`. Тот самый, который мы разбирали в [главе по syscalls](../02-os-and-network/syscalls-and-asm.md).

### А.3. Что именно epoll-loop делает на каждой итерации

Когда наш Python-код шлёт `LPUSH queue:incoming "<payload>"`:

1. На сокете клиента в Redis приходят байты (TCP_RX).
2. Ядро будит Redis через `ep_poll_callback`.
3. `epoll_wait` в Redis возвращает FD клиента как readable.
4. Redis зовёт rfileProc этого FD — `readQueryFromClient` (`src/networking.c`).
5. `readQueryFromClient` зовёт `read(fd, buf, ...)`, парсит RESP-протокол.
6. После полной команды зовёт `processCommand` ([src/server.c](https://github.com/redis/redis/blob/unstable/src/server.c)), который ищет команду в command table и зовёт её implementation: `lpushCommand` ([src/t_list.c](https://github.com/redis/redis/blob/unstable/src/t_list.c)).
7. `lpushCommand` модифицирует структуру `quicklist`, инкрементит счётчики, ставит ответ клиенту.
8. На write-side ставит флаг «у клиента есть что отправить», и в beforesleep отправляет ответ через `write(fd, ...)`.

Весь этот цикл — десятки микросекунд для простой команды.

## Часть Б. RESP-протокол

!!! note "Определение"
    **RESP** (REdis Serialization Protocol) — текстово-бинарный протокол сериализации команд и ответов Redis. Версия 2 — стандартная, версия 3 — добавляет типы (map, set, double).

### Б.1. Формат

Каждое сообщение начинается с одного из символов:

| Символ | Тип | Пример |
|--------|-----|--------|
| `+` | Simple String | `+OK\r\n` |
| `-` | Error | `-ERR no such key\r\n` |
| `:` | Integer | `:1234\r\n` |
| `$` | Bulk String (бинарь с длиной) | `$5\r\nhello\r\n` |
| `*` | Array | `*3\r\n$3\r\nSET\r\n$1\r\na\r\n$1\r\n1\r\n` |

`\r\n` (CRLF) — разделитель.

### Б.2. Команда и ответ

Клиент шлёт всегда `Array of Bulk Strings` — это унифицированный формат всех команд.

Пример: команда `LPUSH queue:incoming abc`:

```
*3\r\n
$5\r\nLPUSH\r\n
$14\r\nqueue:incoming\r\n
$3\r\nabc\r\n
```

Ответ — длина списка после операции:

```
:1\r\n
```

Bulk String может содержать **бинарь любой длины и с любыми байтами**, в том числе с \r\n внутри — потому что длина фиксированная в начале. Это позволяет нам класть в Redis JSON-payload'ы целиком без escape'инга.

### Б.3. Конвейеризация (pipelining)

Клиент может отправить несколько команд подряд, не дожидаясь ответа на предыдущую. Сервер ответит тоже скопом. Это убирает round-trip latency и часто даёт 10-кратное ускорение на больших batch'ах.

Наш `redis.asyncio` (Python-клиент) умеет pipelining через `pipeline()`, но в коде мы его пока почти не используем — caller'ы делают команды последовательно. Возможная оптимизация на будущее.

### Б.4. Что увидеть руками

```bash
# Посмотреть RESP-обмен на проводе (вернее, на loopback)
sudo tcpdump -i lo -n -A -c 20 'port 6379'
```

Вы увидите примерно такой шлак: `*3$5LPUSH$14queue:incoming$N<payload>`.

Или проще — `redis-cli MONITOR`:

```
1234567890.123456 [0 127.0.0.1:54321] "LPUSH" "queue:incoming" "<payload>"
1234567890.234567 [0 127.0.0.1:54322] "BLMOVE" "queue:incoming" "queue:processing:client" "RIGHT" "LEFT" "5"
```

`MONITOR` показывает все команды в реальном времени. Очень полезно для отладки.

## Часть В. Persistence: RDB и AOF

### В.1. RDB

!!! note "Определение"
    **RDB** (Redis DataBase file) — снимок (snapshot) всей памяти Redis на диск, в бинарный файл `dump.rdb`. Записывается периодически (по `save N M` или вручную через `BGSAVE`).

Механизм — гениально простой и опирается на `fork(2)`:

1. Главный процесс зовёт `fork()`. По CoW (copy-on-write) дочерний процесс получает копию памяти **мгновенно** — ядро просто помечает страницы read-only и общими.
2. Дочерний процесс спокойно идёт по структурам памяти и пишет всё в `dump.rdb`. Главный продолжает обслуживать клиентов.
3. Когда главный модифицирует страницу — ядро по trap'у CoW делает её копию для главного. Дочерний продолжает видеть исходное.
4. Дочерний завершает запись, закрывается. Главный получает SIGCHLD, переименовывает временный файл в `dump.rdb` (атомарно, через `rename(2)`).

**Что мы получаем:** point-in-time snapshot.

**Что мы теряем при крэше:** всё, что произошло между последним snapshot'ом и моментом крэша (могут быть минуты).

### В.2. AOF

!!! note "Определение"
    **AOF** (Append-Only File) — лог всех команд, изменяющих состояние, append'ом в файл `appendonly.aof`. При старте — replay лога даёт нам последнее состояние.

Механизм:

1. После выполнения каждой write-команды Redis форматирует её обратно в RESP и `write(2)`'ит в AOF-файл.
2. По политике `appendfsync` решает, когда `fsync(2)` файл:
   - `always` — после каждой команды (медленно, durable)
   - `everysec` — раз в секунду (баланс, по умолчанию)
   - `no` — только при закрытии файла (быстро, теряем секунды)
3. AOF растёт. Когда становится «слишком большим» (по `auto-aof-rewrite-percentage`), запускается AOF rewrite: fork → дочерний пишет компактный AOF, представляющий текущее состояние.

### В.3. Что у нас на проде

Стандартная настройка `redis:7-alpine`:

```
save 3600 1
save 300 100
save 60 10000
appendonly no
```

То есть **только RDB**, никакого AOF. Снимок раз в час, или раз в 5 минут после 100 изменений, или раз в минуту после 10000.

🔬 **Что это значит для нас:** при крэше Redis-контейнера мы теряем содержимое очередей, накопившееся между последним snapshot'ом. Для бизнес-критичных вещей (input message) у нас Postgres `inbound_events`. Для transient (сами очереди — не страшно).

В будущем стоит включить AOF (`everysec`) — это даст нам почти-полную durability.

## Часть Г. Несколько практических вещей

### Г.1. INFO

`redis-cli INFO` — главный диагностический инструмент. Секции:

```
# Server         — версия, uptime
# Clients        — сколько клиентов сейчас
# Memory         — used_memory, used_memory_peak
# Persistence    — last_save_time, rdb_changes_since_last_save
# Stats          — total_commands_processed
# Replication    — role, connected_slaves
# CPU            — used_cpu_sys, used_cpu_user
# Keyspace       — db0:keys=...,expires=...
```

### Г.2. SLOWLOG

```
redis-cli CONFIG SET slowlog-log-slower-than 10000  # > 10ms — log
redis-cli SLOWLOG GET 10
```

Покажет, какие команды занимают слишком долго. Для нас актуально, если очередь сильно заросла и BLMOVE/LREM начнёт тормозить.

### Г.3. CLIENT LIST

```
redis-cli CLIENT LIST
```

Покажет всех подключённых клиентов с информацией о том, сколько команд они выполнили, какая последняя команда, какой age у сокета.

## В нашем проекте

| Что | Где |
|-----|-----|
| Подключение | `src/db/redis_client.py:connect`, `redis.from_url(redis_url, decode_responses=True)` |
| LPUSH | `src/db/redis_client.py:enqueue_job` |
| BRPOP / BLMOVE | `src/db/redis_client.py:dequeue_job_safe` |
| LREM (ack) | `src/db/redis_client.py:ack_job` |

В Node.js bridge — `ioredis`, та же RESP под капотом.

## Контрольные вопросы

1. Если Redis-сервер упал, и у нас только RDB (как сейчас), — что будет с задачами в `queue:incoming`?
2. Почему между потоками внутри клиента не нужны мьютексы при одновременных командах в Redis?
3. Что такое CoW при `fork`, и почему он критичен для RDB-bgsave?
4. Чем pipelining отличается от транзакции?
5. Что увидим в `redis-cli MONITOR`, если в этот момент 10 клиентов лупят BLMOVE?

## Дальше

[Redis #2: list/quicklist, LPUSH/BLMOVE/LREM в исходниках](redis-internals-2.md) — самые важные команды для нас изнутри.
