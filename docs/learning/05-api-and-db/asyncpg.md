# asyncpg и Postgres frontend protocol

## Что мы изучаем

Для всей нашей persistence-логики (24 миграции, 70+ функций CRUD) мы используем [asyncpg](https://github.com/MagicStack/asyncpg) — Python-библиотеку, которая разговаривает с Postgres напрямую по бинарному протоколу, в обход libpq. Вы не найдёте у нас ни SQLAlchemy, ни Tortoise, ни Django ORM — только raw SQL через asyncpg-pool.

Эта глава — про то, как именно один `await pool.execute("INSERT ...")` превращается в TCP-байты на сокете, как Postgres отвечает, и почему мы предпочитаем этот «низкоуровневый» путь типичному ORM. Заодно разберём connection pool'ы, prepared statements, JSONB-кодеки и транзакции.

## Определения

!!! note "Определения"
    **Postgres frontend/backend protocol** — текстово-бинарный протокол поверх TCP ([спецификация](https://www.postgresql.org/docs/current/protocol.html)). Каждое сообщение — однобайтовый тег (например, `Q`, `P`, `B`, `E`) + 4-байтовая длина (включая саму длину) + payload.

    **libpq** — официальный C-клиент Postgres. psycopg2 и большинство других драйверов — обёртки над libpq. asyncpg его не использует.

    **Simple Query** — режим протокола, в котором клиент шлёт `Q` с одним SQL-текстом, сервер парсит-планирует-исполняет за один round-trip. Нет параметров, нет prepared statements.

    **Extended Query** — режим, в котором запрос исполняется за несколько round-trip'ов: `Parse` → `Bind` → `Execute` → `Sync`. Поддерживает параметризацию (`$1`, `$2`) и prepared statements.

    **Prepared statement** — заранее распарсенный и спланированный запрос на стороне сервера. После `Parse` сервер хранит план; следующие `Bind`+`Execute` пропускают парсинг.

    **Connection pool** — клиентский набор уже-открытых соединений. Acquire/release вместо `connect()`/`close()` на каждый запрос.

## Часть А. Postgres wire protocol — что физически летит по TCP

### А.1. Структура сообщения

Каждое сообщение — фиксированная рамка:

```
+------+------------+----------------+
| tag  | length(4B) | payload        |
| 1B   | (incl tag) |                |
+------+------------+----------------+
```

Length всегда включает 4 байта длины (но не tag). Минимальное сообщение — `Tag + 0x00000004` (пустой payload). Это чтобы парсеру было легко: прочитал tag → прочитал 4 байта → знает длину.

Стартовое сообщение `StartupMessage` — особое (без tag): только длина и параметры (`user`, `database`, `application_name`, кодировка).

### А.2. Список тегов

| Тег | Направление | Что это |
|-----|-------------|---------|
| `Q` | C → S | Simple Query: SQL-текст для немедленного исполнения |
| `P` | C → S | Parse: создать prepared statement |
| `B` | C → S | Bind: подставить параметры в prepared statement |
| `D` | C → S | Describe: запросить описание portal/statement |
| `E` | C → S | Execute: выполнить bound portal |
| `S` | C → S | Sync: завершить блок, ждать `ReadyForQuery` |
| `X` | C → S | Terminate: отключаемся |
| `R` | S → C | Authentication: тип запроса аутентификации (cleartext, MD5, SCRAM) |
| `K` | S → C | BackendKeyData: PID + secret (для отмены query) |
| `S` | S → C | ParameterStatus: `server_version`, `client_encoding`, `TimeZone` и т. п. |
| `T` | S → C | RowDescription: имена и типы колонок |
| `D` | S → C | DataRow: значения одной строки |
| `C` | S → C | CommandComplete: `INSERT 0 1`, `UPDATE 5`, `SELECT 42` |
| `Z` | S → C | ReadyForQuery: можно слать следующее (`I` = idle, `T` = in tx, `E` = failed tx) |
| `E` | S → C | ErrorResponse: код ошибки, сообщение, контекст |
| `N` | S → C | NoticeResponse: warning или notice |

Заметьте: `D` и `S` имеют разное значение в зависимости от направления. Парсер различает их по контексту (то есть — по тому, кто говорит).

### А.3. Authentication flow

Когда asyncpg делает `connect()`:

```
C → S : StartupMessage(user=shermos, database=shermos_bot, ...)
S → C : R(AuthenticationSASL: SCRAM-SHA-256)         -- современный по умолчанию
C → S : p(SASLInitialResponse: "n,,n=*,r=client_nonce")
S → C : R(AuthenticationSASLContinue: server_first)
C → S : p(SASLResponse: client_final)
S → C : R(AuthenticationSASLFinal: server_signature)
S → C : R(AuthenticationOk)
S → C : S(server_version=16.2)
S → C : S(server_encoding=UTF8)
S → C : S(TimeZone=Europe/Moscow)
S → C : ... (десяток ParameterStatus)
S → C : K(BackendKeyData: pid=12345, key=0xabcdef)
S → C : Z(ReadyForQuery: I)
```

После этого соединение готово принимать запросы. У нас Postgres крутится в Docker-контейнере на той же EC2, авторизация — обычно `scram-sha-256`. На этой стадии asyncpg запоминает PID + key, чтобы при необходимости послать `CancelRequest` (тоже отдельное TCP-соединение) для отмены висящего запроса.

### А.4. Simple Query

```
C → S : Q("SELECT 1")\0
S → C : T(RowDescription: 1 col, name="?column?", type=int4)
S → C : D(DataRow: 1 col, value=b"1")
S → C : C(CommandComplete: "SELECT 1")
S → C : Z(ReadyForQuery: I)
```

Один round-trip. Минус: SQL-текст и параметры — одна строка, нет защиты от injection без ручного экранирования. asyncpg использует Simple Query только для DDL (CREATE TABLE) и для нескольких служебных команд.

### А.5. Extended Query — наш основной путь

Параметризованный запрос (`INSERT INTO ... VALUES ($1, $2)`):

```
C → S : P(name="", query="INSERT INTO ...", types=[int4, text])
C → S : B(portal="", stmt="", params=[42, "hello"])
C → S : E(portal="", max_rows=0)
C → S : S(Sync)
S → C : 1 (ParseComplete)
S → C : 2 (BindComplete)
S → C : C(CommandComplete: "INSERT 0 1")
S → C : Z(ReadyForQuery: I)
```

Параметры передаются отдельно от SQL-текста. Postgres не интерполирует — он подставляет уже-типизированные значения в plan. Защита от injection — по построению: `'; DROP TABLE users; --` в значении `$1` останется строкой, не кодом.

Если запрос с возвратом данных (`SELECT` или `INSERT ... RETURNING`), вместо `CommandComplete` приходит `RowDescription` + N `DataRow`'ов + `CommandComplete`.

## Часть Б. Почему asyncpg, а не psycopg2

### Б.1. asyncpg — самостоятельная имплементация протокола

Большинство Python-драйверов Postgres — обёртки над libpq. Открывают соединение через libpq, шлют данные через libpq, читают через libpq. Это означает: нет async I/O, потому что libpq блокирующий. Можно прикрутить async через background thread + queue, но это уже не настоящий async (psycopg2 + aiopg делают именно так — медленно).

[asyncpg](https://github.com/MagicStack/asyncpg) — другой подход: реализация всего протокола на Cython. Сокет открывается напрямую через `asyncio` transport. Парсер сообщений — Cython, он смотрит на байты в `bytearray`-буфере без копирования. Каждое сообщение — несколько `memoryview`-срезов поверх того же буфера.

Результат: 2–3× быстрее psycopg2 на одиночных запросах, 10× быстрее на bulk-INSERT с COPY-протоколом. Для нашего workload (десятки тысяч мелких запросов в день) разница незаметна, но архитектурно — мы получаем настоящий async без хаков.

### Б.2. Connection и Pool

`asyncpg.Connection` — обёртка над одним TCP-сокетом + state machine протокола. Один Connection = один сокет = одна корутина в момент времени. Если две корутины попытаются параллельно использовать один Connection — будет race в state machine.

Решение — пул. `asyncpg.Pool` ([создаётся в src/db/postgres.py:67-74](../../../src/db/postgres.py)):

```python
async def create_pool(settings) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        dsn=settings.postgres_dsn,
        min_size=2,
        max_size=10,
        timeout=30,
        init=_init_connection,
    )
```

Внутри пула — `asyncio.Queue` свободных соединений и счётчик. Когда корутина делает `async with pool.acquire() as conn:`:

1. Если в queue есть свободное — забираем сразу, O(1).
2. Если нет, но `len(connections) < max_size` — открываем новое (handshake).
3. Если уже max_size — `await queue.get()` блокирует до release или таймаута.

После `async with` пул автоматически делает `release()`: connection ставится обратно в queue, `RESET ALL` (если настроено) сбрасывает session-state.

`max_size=10` — наш потолок одновременных запросов из API-процесса. Воркер открывает свой пул (тоже 2–10), bridge не имеет своего — он ходит через API.

## Часть В. Жизнь нашего INSERT — пошагово

Возьмём `insert_inbound_event` из [src/db/postgres.py:163-207](../../../src/db/postgres.py):

```python
async def insert_inbound_event(pool, update_id, chat_id, ..., raw_update, ...):
    return await pool.fetchval(
        """
        INSERT INTO inbound_events (
            telegram_update_id, chat_id, ..., raw_update
        )
        VALUES ($1, $2, ..., $11::jsonb)
        RETURNING id
        """,
        update_id, chat_id, ..., _json(raw_update),
    )
```

Что происходит шаг за шагом:

1. **Acquire connection.** `pool.fetchval` — это shortcut, эквивалентный `async with pool.acquire() as conn: return await conn.fetchval(...)`. Acquire берёт свободное соединение из queue (или открывает новое, если max ещё не достигнут).

2. **Lookup prepared statement.** asyncpg хранит LRU-кэш prepared statements per-connection. Если этот SQL уже был — у statement есть имя, типы параметров и план. Если нет — посылает `Parse` (создаёт unnamed statement).

3. **Сериализация параметров.** Каждый параметр кодируется в бинарный формат по OID типа: `int8` → 8 байт big-endian, `text` → UTF-8 байты с длиной, `jsonb` → префикс версии (`\x01`) + UTF-8 JSON. Для `raw_update` (dict) перед кодеком вызывается `json.dumps` — это и есть наш JSONB-кодек (см. ниже).

4. **Отправка.** asyncpg формирует `Bind` + `Execute` + `Sync`, делает `transport.write(buffer)`. Это попадает в socket-buffer ядра, которое отправляет через TCP. Корутина уходит в `await` на receive.

5. **Receive.** Когда Postgres отвечает, ядро будит epoll, asyncpg-протокол читает байты, парсит сообщения. Получает `BindComplete` → `RowDescription(id: int8)` → `DataRow(123)` → `CommandComplete("INSERT 0 1")` → `ReadyForQuery(I)`.

6. **Возврат значения.** `fetchval` возвращает первое поле первой строки. Для INSERT...RETURNING — это id новой записи.

7. **Release.** `async with` завершается, connection возвращается в queue.

Время на «горячем» соединении (запрос уже спарсен): 0.5–2 ms на localhost через docker bridge. Доминирует round-trip TCP + fsync WAL на стороне Postgres.

## Часть Г. JSONB-кодеки

По умолчанию asyncpg отдаёт `jsonb`-колонки как `str` (raw JSON-текст) и принимает только `str`. Это значит — на каждый INSERT/SELECT нужно делать `json.dumps`/`json.loads` вручную. Очень шумно.

Мы регистрируем кодек в [src/db/postgres.py:57-64](../../../src/db/postgres.py):

```python
async def _init_connection(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec(
        "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
    )
    await conn.set_type_codec(
        "json", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
    )
```

`set_type_codec` смотрит в `pg_type` системную таблицу, находит OID типа (для jsonb обычно 3802), запоминает: «когда видишь это OID в RowDescription — расшифруй через `json.loads`; когда параметр идёт в этот тип — сначала `json.dumps`».

`init=_init_connection` в `create_pool` означает: каждое новое соединение в пуле получит этот кодек при handshake. Для уже-открытых соединений в пуле кодек регистрируется один раз — он перси́стится на всё время жизни соединения.

Бонус: код становится pythonic'ным. Мы пишем `await conn.execute("INSERT ... VALUES ($1::jsonb)", {"a": 1})` без обёртки.

## Часть Д. Транзакции

```python
async with pool.acquire() as conn:
    async with conn.transaction():
        await conn.execute("INSERT INTO outbound_events ...")
        await conn.execute("INSERT INTO chat_messages ...")
```

`conn.transaction()` шлёт `BEGIN`, сохраняет savepoint stack. На выходе `__aexit__`:
- если без exception — `COMMIT`;
- если exception — `ROLLBACK`, exception перекидывается дальше.

Уровень изоляции по умолчанию — `READ COMMITTED` (наследуется от Postgres). Можно поднять до `REPEATABLE READ` или `SERIALIZABLE` параметром.

В нашем outbox-паттерне ([глава outbox](../07-worker/outbox.md)) транзакция — ключевая гарантия: запись в `chat_messages` и `outbound_events` атомарна. Либо обе записи появились (с одним BEGIN/COMMIT), либо ни одной (если упали посредине — ROLLBACK откатит первую).

## Часть Е. Prepared statements и LRU

asyncpg автоматически использует prepared statements: первый раз шлёт `Parse(name="hash...")`, дальше — только `Bind`+`Execute`. Кэш — per-connection, по умолчанию ~100 statement'ов. Когда лимит достигнут — старые вытесняются (LRU).

Что это даёт нам: на типичном запросе уровня `INSERT INTO inbound_events ...` экономим один round-trip и работу планировщика. На простых INSERT'ах разница 10–20%, на сложных JOIN — может быть 2×.

Минус: если SQL текст слегка отличается (другая константа, другой ORDER BY) — это другой statement, новая запись в кэше. Поэтому мы используем параметры (`$1`), а не f-strings — и для безопасности, и для cache hit.

## Часть Ж. ON CONFLICT и идемпотентность

Многие наши INSERT'ы — с `ON CONFLICT DO NOTHING`:

```python
await pool.execute(
    """INSERT INTO processed_updates (telegram_update_id, status)
       VALUES ($1, 'received') ON CONFLICT DO NOTHING RETURNING ...""",
    update_id,
)
```

Это родная Postgres-фича (UPSERT). ON CONFLICT смотрит на UNIQUE-индекс — если конфликт, INSERT не происходит, возвращается 0 строк. Это даёт нам идемпотентность на уровне БД: bridge может прислать одно и то же сообщение дважды (network retry), мы его обработаем один раз.

В [src/db/postgres.py](../../../src/db/postgres.py) такой паттерн встречается в `mark_update_received`, `mark_external_update_received`, `_migrations`-таблице, и в outbound-events (UNIQUE по `idempotency_key`).

## В нашем проекте

| Задача | Где |
|--------|-----|
| Создание пула | [src/db/postgres.py:67-74](../../../src/db/postgres.py) |
| Регистрация JSONB-кодека | [src/db/postgres.py:57-64](../../../src/db/postgres.py) |
| Миграции (idempotent runner) | [src/db/postgres.py:81-104](../../../src/db/postgres.py) |
| Inbound INSERT | [src/db/postgres.py:163-207](../../../src/db/postgres.py) |
| Outbound INSERT | [src/db/postgres.py:223-257](../../../src/db/postgres.py) |
| Pool создаётся в API | [src/api/app.py:31](../../../src/api/app.py) |
| Pool создаётся в worker | [src/queue/worker.py:1018](../../../src/queue/worker.py) |

`postgres.py` — 1227 строк raw asyncpg, 70+ функций. ORM нет специально: всё видно глазами, диагностируется через `pg_stat_activity`, ничего не магически разворачивается под капотом.

## Что попробовать

!!! example "Что попробовать"
    ```bash
    # Активные соединения — должны быть max 10 на каждый процесс (api + worker)
    docker exec -it shermos_bot_postgres_1 \
      psql -U shermos -d shermos_bot -c \
      "SELECT pid, application_name, state, query
         FROM pg_stat_activity
        WHERE datname='shermos_bot'
        ORDER BY backend_start;"

    # Сетевой обмен между worker и postgres (бинарный протокол!)
    sudo tcpdump -i docker0 -n -c 30 port 5432 -X 2>&1 | head -60

    # Топ запросов по времени (если включён pg_stat_statements)
    docker exec -it shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "SELECT calls, mean_exec_time, query
         FROM pg_stat_statements
        ORDER BY mean_exec_time DESC LIMIT 10;"

    # EXPLAIN на нашем INSERT
    docker exec -it shermos_bot_postgres_1 psql -U shermos -d shermos_bot -c \
      "EXPLAIN ANALYZE SELECT * FROM inbound_events WHERE chat_id = 12345 ORDER BY created_at DESC LIMIT 1;"

    # py-spy дамп — увидеть, в каком asyncpg-await висит код
    sudo py-spy dump --pid $(pgrep -f run_api.py | head -1)
    ```

## Контрольные вопросы

1. Чем `pool.execute` отличается от `pool.fetch` / `fetchrow` / `fetchval`? Что вернёт каждая на `INSERT ... RETURNING id`?
2. Что произойдёт, если 11-я корутина попросит соединение из пула с `max_size=10`, и timeout=30 секунд?
3. Зачем нам JSONB-кодек, а не обёртывать каждый раз `json.dumps()` руками? Что было бы без `init=_init_connection`?
4. Может ли asyncpg сделать SQL-injection через `$1`? А через f-string?
5. Что такое `ReadyForQuery` и почему сервер шлёт его после каждого запроса?

## Дальше

[Postgres внутри: WAL, MVCC, shared buffers](postgres-internals.md).
