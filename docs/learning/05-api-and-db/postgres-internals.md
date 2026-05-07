# Postgres внутри: процессы, WAL, MVCC, shared buffers

## Что мы изучаем

Не курс по Postgres-администрированию — а минимум, который нужен, чтобы понимать **что физически происходит** на стороне БД, когда мы делаем `INSERT INTO inbound_events ...`. Три ключевых механизма: процессная модель, shared buffers + WAL (durability), MVCC (concurrency).

Отдельно — обзор нашей конфигурации: 24 миграции, размеры таблиц, что мы реально нагружаем.

## Определения

!!! note "Определения"
    **postmaster** — главный процесс Postgres, родитель всех остальных. Слушает порт, форкает backend на каждое подключение, перезапускает упавших детей. См. [postmaster.c](https://github.com/postgres/postgres/blob/master/src/backend/postmaster/postmaster.c).

    **Backend process** — отдельный OS-процесс, обслуживающий **одно** клиентское соединение. Никаких потоков на запрос — `fork()` на каждый `connect()`. Ровно поэтому пулы существуют.

    **Heap** — основная файловая структура таблицы Postgres: набор страниц (pages, по 8 KB), в которых лежат версии строк (tuple'ы). Файл — `base/<dboid>/<filenode>` в `PGDATA`. См. [heapam.c](https://github.com/postgres/postgres/blob/master/src/backend/access/heap/heapam.c).

    **Shared buffers** — кэш страниц БД в RAM, общий между всеми backend'ами. По умолчанию 128 MB. Поверх него — OS page cache (ядро тоже кэширует те же файлы при `read(2)`).

    **WAL** (Write-Ahead Log) — append-only лог изменений. Перед записью изменённой страницы на диск изменение всегда записывается в WAL и `fsync`-ится. См. [xlog.c](https://github.com/postgres/postgres/blob/master/src/backend/access/transam/xlog.c).

    **MVCC** (Multi-Version Concurrency Control) — каждая версия строки имеет `xmin` (xid создавшей tx) и `xmax` (xid удалившей или 0). Чтение видит «свою» версию по snapshot, не блокируется записью.

    **VACUUM** — фоновая операция, помечающая мёртвые версии строк (xmax < oldest_xmin) переиспользуемыми. autovacuum делает это автоматически.

## Часть А. Процессная модель: один backend на одно соединение

```mermaid
flowchart TB
    PM["postmaster<br/>(PID 1 этого Postgres)<br/>listen :5432"]
    PM -->|fork| BG["bgwriter<br/>пишет dirty pages"]
    PM -->|fork| WW["walwriter<br/>flush WAL"]
    PM -->|fork| AV["autovacuum launcher"]
    AV -->|fork| AVW["autovacuum worker"]
    PM -->|fork| CP["checkpointer"]
    PM -->|fork| ST["stats collector"]
    PM -->|fork on accept| B1["backend #1<br/>(api connection)"]
    PM -->|fork on accept| B2["backend #2<br/>(worker connection)"]
    PM -->|fork on accept| B3["backend #N<br/>..."]
    B1 -->|read/write| SB["shared buffers<br/>(RAM)"]
    B2 -->|read/write| SB
    B3 -->|read/write| SB
    SB -->|on miss| DISK["heap files<br/>+ WAL on disk"]
    BG -->|flush dirty| SB
```

Когда наш asyncpg-Pool делает `connect()` — postmaster делает `fork()`, дочерний процесс выполняет authentication handshake (см. [главу asyncpg](asyncpg.md)) и становится **отдельным процессом**, обслуживающим **только этот** TCP-сокет. Никаких потоков, никакого мультиплексирования: один backend = одно соединение.

Backend держит свой контекст в `palloc`-аренах (Postgres'овский memory pool). Когда транзакция завершается — арена сбрасывается, память возвращается. Backend не умирает после COMMIT; он сидит в `idle` и ждёт следующий запрос.

**Почему это важно для нас:** наши API + worker открывают по 2–10 соединений (asyncpg pool). Это значит — Postgres держит до 20 backend-процессов одновременно. Каждый backend — это десятки MB резидентной памяти (work_mem + temp_buffers + accumulated palloc). Если откроем без пула 1000 соединений — Postgres съест гигабайты RAM и упрётся в `max_connections`.

Кроме backend'ов есть фоновые процессы:

| Процесс | Что делает |
|---------|-----------|
| **bgwriter** | Сбрасывает dirty pages из shared buffers на диск во время простоя. Снижает нагрузку на checkpoint. |
| **walwriter** | Раз в `wal_writer_delay` (200ms) фsync'ает накопленный WAL. |
| **checkpointer** | Раз в `checkpoint_timeout` (5min) или при заполнении WAL делает checkpoint: записывает все dirty pages на диск, делает запись `XLOG_CHECKPOINT` в WAL. |
| **autovacuum launcher** | Решает, какие таблицы вакуумить, форкает workers. |
| **autovacuum worker** | Сканирует таблицу, помечает dead tuples, обновляет visibility map и FSM. |
| **stats collector** / **logical replication launcher** / etc. | Служебные. |

## Часть Б. Жизнь INSERT и WAL

Возьмём `INSERT INTO inbound_events VALUES ($1, ..., $11::jsonb)`.

### Б.1. Парсинг и план

Backend получает по сокету `Parse` + `Bind` + `Execute`. Парсер строит AST, планировщик решает: «один tuple, без JOIN'ов, не надо оптимизировать». Получается тривиальный план: `Insert on inbound_events`.

### Б.2. Запись в страницу

Backend ищет страницу для нового tuple'а через FSM (Free Space Map — отдельный файл `<filenode>_fsm`). FSM знает: «в странице 42 есть 800 свободных байт». Backend читает страницу 42:

1. Сначала смотрит в shared buffers (хеш-таблица page descriptor → buffer pool slot).
2. Hit — берёт указатель.
3. Miss — резервирует свободный buffer (через clock-sweep eviction), делает `pread(fd, page, 8192, offset)` от соответствующего heap-файла. Ядро может ответить из своего page cache (двойное кэширование) или сделать настоящий `read` с диска.

Tuple сериализуется в формат heap-tuple: header (xmin, xmax, cmin, cmax, t_ctid, t_infomask, нулl-bitmap) + data (значения колонок). Кладётся в страницу: line pointer (4 байта) дописывается с начала, tuple — растёт с конца. Page становится **dirty** (помечается флагом `BM_DIRTY`).

### Б.3. WAL — собственно durability

**До** того как Postgres ответит «OK» клиенту, он должен убедиться, что изменение **переживёт** crash. Решение — WAL.

В тот же момент, когда backend меняет страницу, он формирует WAL-запись:

```
XLOG_HEAP_INSERT  {xid, lsn, page_no, tuple_offset, tuple_data}
```

Эту запись пишет в `wal_buffers` (отдельный кольцевой буфер в shared memory). Сама страница на диск ещё не идёт — она dirty в shared buffers, её сбросит bgwriter позже.

Когда транзакция доходит до `COMMIT`:

1. Backend пишет ещё одну WAL-запись: `XLOG_COMMIT {xid}`.
2. Делает `fsync()` на WAL-сегмент (или fdatasync, в зависимости от `wal_sync_method`).
3. **Только теперь** отвечает клиенту `CommandComplete` → `ReadyForQuery`.

Гарантия: если в этот момент `kill -9` или power-loss — после restart Postgres читает WAL, видит `XLOG_HEAP_INSERT` и `XLOG_COMMIT`, redo'ит изменение в страницу (если страница не была сброшена), таблица оказывается в правильном состоянии. Это и есть **durability** в ACID.

### Б.4. Что fsync'ится, что нет

| Что | Когда fsync'ится |
|-----|-------------------|
| WAL-запись | На каждый COMMIT (`synchronous_commit=on`) |
| Heap-страницы | bgwriter / checkpointer (fuzzy, не на каждый COMMIT) |
| FSM, visibility map | вместе с heap, при checkpoint |
| `pg_xact` (commit log, фиксированной длины битмапа) | при checkpoint |

Heap-страницы могут лежать dirty в shared buffers часами, и на диск не попасть. Это **нормально** — потому что весь redo есть в WAL. checkpoint раз в 5 минут принудительно сбрасывает всё на диск, и тогда WAL ротируется.

Ключевое: производительность INSERT'а определяется **fsync'ом WAL**, не записью таблицы. На SSD один fsync — 0.1–1 ms. На HDD — 5–10 ms. Поэтому `synchronous_commit=off` на проде даёт прирост (но теряем последние ~200ms транзакций при crash'е).

## Часть В. MVCC и snapshot isolation

### В.1. xid и tuple visibility

Каждая транзакция получает уникальный `xid` (transaction id, 32-битный → wraparound каждые 2 млрд транзакций, отдельная история). При `INSERT` новый tuple получает `xmin = current_xid`, `xmax = 0`. При `UPDATE` старая версия получает `xmax = current_xid`, новая — `xmin = current_xid`. При `DELETE` — старая версия `xmax = current_xid`, новой нет.

Когда другая транзакция читает таблицу, она строит **snapshot**:

```c
struct Snapshot {
    TransactionId xmin;     // самый старый ещё-активный xid на момент снимка
    TransactionId xmax;     // самый молодой завершившийся xid + 1
    TransactionId *xip;     // массив активных xid между xmin и xmax
    uint32 xcnt;            // их количество
}
```

Tuple **видим** транзакцией если:
- `xmin` этого tuple'а закоммичен и `xmin < snapshot.xmin`, ИЛИ `xmin` закоммичен и `xmin not in xip[]`;
- `xmax` либо 0, либо не закоммичен, либо `xmax > snapshot.xmax`, либо `xmax in xip[]`.

То есть: «эта строка появилась до моего снимка и ещё не была удалена до моего снимка».

Для проверки коммита Postgres смотрит в `pg_xact` (бывший `pg_clog`) — это битмап «закоммичена ли транзакция X». Чтобы каждый раз не лезть в `pg_xact`, в самом tuple-header есть флаги `HEAP_XMIN_COMMITTED`, `HEAP_XMAX_COMMITTED`, которые ставятся первой транзакцией, которая «увидела» tuple после commit'а.

### В.2. Что это даёт

**Читатели не блокируют писателей, писатели не блокируют читателей.** SELECT никогда не ждёт UPDATE — он видит старую версию. UPDATE не ждёт SELECT — он создаёт новую версию рядом со старой.

**Цена** — таблица растёт при UPDATE: одна строка превращается в N версий. Их надо потом убирать (см. VACUUM).

### В.3. UPDATE = DELETE + INSERT

Когда мы делаем `UPDATE outbound_events SET status='sent' WHERE id=42`:

1. Backend находит tuple с id=42, ставит ему `xmax = current_xid`.
2. Создаёт новую версию: `xmin = current_xid`, `xmax = 0`, обновлённое значение `status='sent'`.
3. У старой версии в `t_ctid` ставится указатель на новую (для UPDATE-цепочек: HOT updates, foreign keys).

Это значит — у нас в `outbound_events` **физически растут две версии** при каждой смене статуса `pending → sent`. autovacuum их потом подчистит.

## Часть Г. Shared buffers и OS page cache

Двухуровневое кэширование:

```
backend → shared buffers (Postgres-managed)
              ↓ on miss
        OS page cache (kernel-managed)
              ↓ on miss
        physical disk
```

`shared_buffers` (по умолчанию 128 MB, на проде ставят 25% от RAM) — собственно Postgres'овский кэш. Хеш-таблица `BufferTag → buffer_id`. Eviction — clock-sweep: каждый buffer имеет `usage_count`, который инкрементируется при touch и декрементируется фоном; когда нужно освободить — выкидывается buffer с `usage_count=0`.

OS page cache — стандартный ядерный кэш `read(2)`-ов. Тот же файл `base/<dboid>/<filenode>` Postgres читает через обычный `read`/`pread` (не `O_DIRECT`!), и ядро ставит страницу в свой page cache. Это создаёт **двойное кэширование** — одна и та же 8KB страница может лежать и в shared buffers, и в OS cache. На больших нагрузках лучше дать побольше shared_buffers и меньше — OS-кэшу (или наоборот, в зависимости от workload).

Для нас — `shared_buffers=128MB` хватает с большим запасом: вся БД у нас сейчас < 100 MB.

## Часть Д. Indexes и `t_ctid`

Базовый индекс — B-tree. Структура: страницы 8KB, внутри — отсортированный массив `(key, ctid)`-пар. ctid — физический адрес tuple'а в heap (`(page_no, line_pointer_no)`).

Когда мы делаем `SELECT * FROM inbound_events WHERE telegram_update_id=$1`:

1. B-tree lookup в индексе `inbound_events_telegram_update_id_key`. log(N) страниц.
2. Получаем ctid → фетчим ту heap-страницу.
3. Проверяем visibility tuple'а (xmin/xmax/snapshot).
4. Возвращаем колонки.

Если индекс **уникальный** (как у нас на `telegram_update_id`), max one row → быстро. Если просто индекс — может быть несколько ctid → несколько heap-fetch'ей.

**Index-only scan** — оптимизация: если все нужные колонки в самом индексе и страница в visibility map помечена как «all visible», heap-fetch не нужен.

При INSERT мы не только пишем в heap, но и **обновляем все индексы**. Поэтому таблица с 5 индексами медленнее на write, чем с одним.

## Часть Е. VACUUM и bloat

После многих UPDATE'ов в таблице копятся «мёртвые» tuple'ы (xmax < oldest_xmin → никто их больше не увидит). Они занимают место. VACUUM проходит heap, помечает dead tuple line pointers как `LP_DEAD` (переиспользуемые), обновляет FSM (где есть свободное место для новых INSERT'ов), обновляет visibility map.

Полный VACUUM (`VACUUM FULL`) — пересоздаёт таблицу с нуля, освобождает дисковое место, **берёт ACCESS EXCLUSIVE lock**. На проде не делаем без необходимости.

autovacuum триггерится по двум метрикам:
- `n_dead_tup > autovacuum_vacuum_threshold + autovacuum_vacuum_scale_factor * n_live_tup` (по умолчанию 50 + 20%);
- `xmin` старейшей строки приближается к wraparound (anti-wraparound vacuum, freeze).

Для нас критично только `outbound_events` — там UPDATE статуса. Размер сейчас ~10–20 MB, autovacuum справляется.

## Часть Ж. Locks

Уровни блокировок:
- **row-level** — `SELECT ... FOR UPDATE` блокирует строку до конца tx. Не нужно для чтений (MVCC).
- **table-level** — DDL-операции (`ALTER TABLE`, `DROP TABLE`) берут `ACCESS EXCLUSIVE`, блокируют всех. `CREATE INDEX CONCURRENTLY` — без блокировки чтений.
- **advisory** — приложенческий lock, не привязан к row/table. `pg_advisory_lock(key)` — ставит lock по integer-ключу. Используется как distributed mutex.

Все locks хранятся в shared memory. Видны через `pg_locks`.

Мы пока **не используем** `FOR UPDATE SKIP LOCKED` в outbox (см. [главу outbox](../07-worker/outbox.md)) — у нас один dispatcher-loop, конкуренции нет. Если бы было несколько dispatcher'ов — `FOR UPDATE SKIP LOCKED` дал бы безопасное параллельное забирание.

## В нашем проекте

24 миграции в [migrations/](../../../migrations/), последняя — `024_measurement_pending_reschedule.sql`. Применяются через [src/db/postgres.py:81-104](../../../src/db/postgres.py): отдельная таблица `_migrations` хранит имена применённых файлов, новые накатываются по алфавиту.

Размеры (примерно, в продовой инсталляции):

| Таблица | Назначение | Особенности |
|---------|-----------|-------------|
| `inbound_events` | Все входящие сообщения от клиентов и менеджеров | JSONB `raw_update`, append-only, самая большая по объёму |
| `chat_messages` | История диалога (user/assistant роли) | append-only |
| `outbound_events` | Outbox-таблица | UPDATE статуса pending→sent (источник bloat) |
| `orders` | Расчёты Shermos | редкие UPDATE статуса |
| `measurements` | Замеры | UPDATE при смене статуса (pending → confirmed/cancelled) |
| `clients` | Профили клиентов | UPDATE при обновлении контактов |
| `conversation_state` | FSM-режим диалога (idle/collecting/scheduling/...) | UPSERT на каждое сообщение |
| `processed_updates` | Дедупликация update_id | append-only INSERT (ON CONFLICT DO NOTHING) |
| `prices`, `materials` | Каталог стекла, фурнитуры, цен | редкие UPDATE из CMS |
| `gallery` | Галерея отрендеренных фото | append-only |
| `conversation_memory` | Сжатый контекст для LLM | UPDATE per-chat |
| `_migrations` | Системная: какие миграции применены | append-only |

## Что попробовать

!!! example "Что попробовать"
    ```bash
    # Размеры таблиц
    docker exec -it shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT relname,
              pg_size_pretty(pg_total_relation_size(C.oid)) AS total_size,
              pg_size_pretty(pg_relation_size(C.oid)) AS heap_size
         FROM pg_class C
         LEFT JOIN pg_namespace N ON N.oid = C.relnamespace
        WHERE N.nspname = 'public' AND C.relkind = 'r'
        ORDER BY pg_total_relation_size(C.oid) DESC LIMIT 15;"

    # Текущий WAL position и checkpoint info
    docker exec -it shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT pg_current_wal_lsn() AS lsn, pg_walfile_name(pg_current_wal_lsn()) AS wal_file;"

    # Активные транзакции и locks
    docker exec -it shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT pid, xact_start, state, wait_event, query
         FROM pg_stat_activity
        WHERE backend_type = 'client backend' AND state != 'idle';"

    # Dead tuples (источник bloat)
    docker exec -it shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT relname, n_live_tup, n_dead_tup, last_autovacuum
         FROM pg_stat_user_tables
        ORDER BY n_dead_tup DESC LIMIT 10;"

    # EXPLAIN с buffers
    docker exec -it shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM inbound_events WHERE chat_id = 12345 ORDER BY created_at DESC LIMIT 5;"

    # Какие процессы крутятся внутри контейнера
    docker exec -it shermos_bot_postgres_1 ps -ef | head -20

    # Locks прямо сейчас
    docker exec -it shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT pid, mode, locktype, relation::regclass, granted FROM pg_locks WHERE NOT granted;"
    ```

## Контрольные вопросы

1. Что произойдёт, если `kill -9 postgres` (postmaster) во время COMMIT? Что прочитает Postgres из WAL после restart'а?
2. Почему WAL даёт нам durability, а fsync на heap-странице — нет? Какую гарантию мы потеряли бы, если бы fsync'или только heap?
3. Что такое «dead tuple», когда он появляется и кто его убирает?
4. Если 100 клиентов одновременно делают `SELECT * FROM clients WHERE id=42` — будут ли они блокировать друг друга? А если 99 SELECT и один UPDATE этой же строки?
5. Чем `UPDATE ... SET status='sent'` отличается от `INSERT INTO ... VALUES (...)` на уровне физической записи в heap?
6. Зачем в Postgres два уровня кэша (shared buffers и OS page cache), и в чём минус двойного кэширования?

## Дальше

[Очередь Redis: устройство и наша имплементация](../06-redis-queue/redis-internals-1.md).
