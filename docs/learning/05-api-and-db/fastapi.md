# FastAPI / Uvicorn / asyncio

## Что мы изучаем

В нашем проекте есть три HTTP-сервиса на Python: основной API мини-приложения и CMS, ингресс-эндпоинт `/internal/whatsapp/inbound` для bridge'а, и набор админских ручек (`/health`, `/metrics`, `/orders`, `/measurements`). Все они живут в одном FastAPI-приложении из [src/api/app.py](../../../src/api/app.py), запускаются под uvicorn в systemd-юните `shermos-api`.

Эта глава — про то, что физически происходит между моментом, когда наш ASGI-сервер сделал `accept(2)` на сокете, и моментом, когда Python-функция-handler возвращает `dict`. Мы спустимся вниз: от FastAPI через Starlette в uvicorn, оттуда — в C-парсер `httptools`, потом в `epoll`, и вернёмся обратно с ответом. Это не туториал «как написать REST API» — это разбор стека, чтобы вы знали, что значит каждое слово в `journalctl -u shermos-api -f`.

## Определения

!!! note "Определения"
    **WSGI** (Web Server Gateway Interface, [PEP 3333](https://peps.python.org/pep-3333/)) — старый синхронный стандарт между Python-приложением и web-сервером. Вызов вида `app(environ, start_response)`, тело — `iter[bytes]`. Принципиально blocking.

    **ASGI** (Asynchronous Server Gateway Interface, [спецификация](https://asgi.readthedocs.io/)) — async-замена WSGI. Приложение — это `async callable(scope, receive, send)`. Поддерживает HTTP, WebSocket, lifespan-события (startup/shutdown).

    **uvicorn** — ASGI-сервер на Python+uvloop+httptools. Главный цикл — accept-loop поверх epoll, HTTP/1.1 парсится в C, дальше передача в ASGI-приложение через `await app(scope, receive, send)`.

    **uvloop** — замена дефолтного `asyncio` event loop. Под капотом — [libuv](https://github.com/libuv/libuv) (тот же, что в Node.js). Прирост 2–4× за счёт C-имплементации event loop, futures и протоколов.

    **httptools** — Python-биндинг к [llhttp](https://github.com/nodejs/llhttp), HTTP-парсеру Node.js. Парсер реализован как state machine на C, без аллокаций строк до вызова callback'а.

    **Starlette** — slim async-фреймворк (router, request/response, middleware). FastAPI — это Starlette + Pydantic + автоматический OpenAPI.

    **Pydantic v2** — валидатор данных по type-hint'ам. Ядро ([pydantic-core](https://github.com/pydantic/pydantic-core)) переписано на Rust, в 5–50 раз быстрее v1.

    **Lifespan** — ASGI-событие startup/shutdown. У нас — `@asynccontextmanager`-функция [src/api/app.py:28-43](../../../src/api/app.py), создающая пул Postgres до приёма первого запроса и закрывающая его при stop.

## Часть А. ASGI vs WSGI: почему пришлось переизобрести шлюз

WSGI был придуман в 2003 году под модель «web-сервер форкает worker, каждый worker блокируется на одном запросе». Под этой моделью прекрасно работают gunicorn+Flask+psycopg2: 8 воркеров на 8 ядер, каждый держит до десятков соединений через thread pool. Когда нужно WebSocket или Server-Sent Events — WSGI не подходит, потому что в нём нет понятия «долгое соединение с двусторонним обменом», только классический request/response.

ASGI решает три проблемы WSGI разом.

**Первая — асинхронность.** Приложение пишется как `async def app(scope, receive, send)`. Внутри handler'а можно делать `await db.execute(...)` и не блокировать loop. Один процесс с одним event loop держит тысячи одновременных соединений (мы упирёмся в соединения к Postgres задолго до того, как event loop захлебнётся).

**Вторая — единый интерфейс для разных протоколов.** В `scope` лежит поле `type`: `"http"`, `"websocket"`, `"lifespan"`. Один и тот же ASGI-сервер обслуживает и REST, и WS-соединения, и события startup/shutdown.

**Третья — двусторонняя передача данных.** Вместо WSGI-callable, который возвращает iterable, есть `receive` и `send` — асинхронные функции для приёма chunk'ов запроса и отправки chunk'ов ответа. Это значит: streaming-загрузка файла, streaming-ответ, частичный JSON по мере готовности.

Под ASGI у нас работают: uvicorn (сервер), Starlette (фреймворк), FastAPI (надстройка), наши handler'ы.

## Часть Б. Стек снизу вверх

```mermaid
flowchart TB
    NET["TCP socket<br/>:9443"] -->|epoll_wait| UV["uvicorn<br/>(uvloop)"]
    UV -->|httptools<br/>(llhttp на C)| HP["HTTP parser"]
    HP -->|build scope| ASGI["ASGI scope<br/>type=http"]
    ASGI -->|await app| MW["middleware stack<br/>(CORS, ...)"]
    MW -->|router.route| ST["Starlette router<br/>regex match path"]
    ST -->|dependency injection| FAH["FastAPI handler<br/>async def whatsapp_inbound(request)"]
    FAH -->|await request.json| BODY["Pydantic v2 validate<br/>(rust-core)"]
    FAH -->|return dict| SER["JSON serialize"]
    SER -->|send| MW
    MW -->|response start + body| UV
    UV -->|sendto/write| NET
```

### Б.1. Сокет и accept-loop

Когда `systemd` запустил `shermos-api`, uvicorn в [src/api/run_api.py](../../../src/api/run_api.py) сделал примерно это:

1. `socket(AF_INET, SOCK_STREAM)` — создал TCP-сокет.
2. `setsockopt(SO_REUSEADDR)`.
3. `bind(127.0.0.1, 9443)`.
4. `listen(backlog=2048)` — ядро готово принимать `SYN`, queue 2048.
5. Зарегистрировал FD сокета в `epoll` (через uvloop → libuv).
6. Зашёл в главный цикл: `epoll_wait` блокируется до события.

Когда приходит новое соединение, ядро завершает 3-way handshake внутри себя (SYN → SYN/ACK → ACK), кладёт уже-готовое соединение в accept queue. `epoll_wait` просыпается, uvloop делает `accept4(..., SOCK_NONBLOCK)`, регистрирует новый FD в epoll и создаёт `HttpProtocol` ([uvicorn/protocols/http/httptools_impl.py](https://github.com/encode/uvicorn/blob/master/uvicorn/protocols/http/httptools_impl.py)).

### Б.2. httptools — парсер на C

Каждый раз, когда `epoll_wait` сообщает «на сокете есть данные», uvloop делает `recv(fd, buf, 4096)` и передаёт buf в `HttpRequestParser.feed_data(buf)`. Это и есть [httptools](https://github.com/MagicStack/httptools) — Python-биндинг к [llhttp](https://github.com/nodejs/llhttp).

llhttp — это state machine, сгенерированная из формального описания HTTP/1.1. Внутри — switch по состоянию (`s_method`, `s_url`, `s_header_field`, `s_header_value`, `s_body_identity`, `s_message_done`). На каждом байте делается `state = next(state, byte)`. Когда state завершает поле — дёргается C-callback, который выставляет указатель и длину. Никаких аллокаций до самого конца — пока поле не дочитано, мы держим только два числа: offset и length.

Когда llhttp завершает заголовки, httptools зовёт Python-callback `on_headers_complete`. uvicorn собирает из этого ASGI `scope`:

```python
scope = {
    "type": "http",
    "method": "POST",
    "path": "/internal/whatsapp/inbound",
    "raw_path": b"/internal/whatsapp/inbound",
    "query_string": b"",
    "headers": [(b"x-bridge-secret", b"..."), (b"content-type", b"application/json"), ...],
    "client": ("127.0.0.1", 54321),
    "server": ("127.0.0.1", 9443),
    "scheme": "http",
    "http_version": "1.1",
}
```

И вызывает `await app(scope, receive, send)`. Отсюда — мы в Python.

### Б.3. uvloop вместо asyncio default loop

Дефолтный `asyncio` event loop написан на чистом Python. Каждое `await` — это создание Future-объекта, шедулинг через `loop._ready` (deque), и так десятки тысяч раз в секунду. Для CPU-bound кода Python-overhead заметен.

[uvloop](https://github.com/MagicStack/uvloop) переписывает loop на Cython, поверх libuv. libuv — это C-библиотека из Node.js: cross-platform abstraction над epoll (Linux), kqueue (BSD/macOS), IOCP (Windows). Future, Task, transport — всё на C. Пайп между Python-корутиной и libuv-handler'ом — короткий. По нашим логам `t_exec_llm` и `t_wait_llm` видно: latency между «pipe stdout закрыт» и «корутина проснулась» — десятки микросекунд.

uvicorn автоматически использует uvloop, если он установлен (у нас в `requirements.txt` есть).

## Часть В. От ASGI scope до handler'а

### В.1. ASGI middleware-стек

В [src/api/app.py:48-60](../../../src/api/app.py) мы добавляем `CORSMiddleware`. Под капотом FastAPI оборачивает приложение в стек:

```
CORSMiddleware
  └─ ServerErrorMiddleware (catch unhandled)
      └─ ExceptionMiddleware (HTTPException → response)
          └─ Router
              └─ Route handler
```

Каждый middleware — это `async def __call__(self, scope, receive, send)`. Перед handler'ом — pre-логика (например, CORS добавляет `Access-Control-*` заголовки в ответ). Передача дальше — через `await self.app(scope, receive, send)`. После handler'а — post-логика.

CORS в нашем случае нужен для мини-приложения: оно открывается с домена Telegram, делает `fetch('https://shermos-api/api/orders')`, и браузер сначала шлёт preflight `OPTIONS`. Без CORS-заголовков браузер не пустит ответ.

### В.2. Routing — как находится handler

Starlette хранит список `Route` объектов. У каждого — скомпилированный regex для path и список allowed methods. Когда приходит запрос, Starlette перебирает routes по порядку:

```python
for route in self.routes:
    match, child_scope = route.matches(scope)
    if match == Match.FULL:
        scope.update(child_scope)
        await route.handle(scope, receive, send)
        return
```

Path-параметры (`/orders/{order_id}`) превращаются в named regex groups: `r"^/orders/(?P<order_id>[^/]+)$"`. На матче извлекается dict `{"order_id": "abc-123"}` и кладётся в `scope["path_params"]`.

В [src/api/app.py:61-70](../../../src/api/app.py) мы регистрируем 10 роутеров через `app.include_router`. Каждый роутер сам — это набор Route'ов с общим префиксом и tags.

### В.3. Pydantic-валидация и dependency injection

FastAPI смотрит сигнатуру handler'а через `inspect`:

```python
@router.post("/orders")
async def create_order(payload: CreateOrderIn, db = Depends(get_db)):
    ...
```

Видит:
- `payload: CreateOrderIn` — параметр с Pydantic-моделью → получаем body, парсим JSON, валидируем через `CreateOrderIn.model_validate(body)`. На ошибке — HTTP 422 с детализацией.
- `db = Depends(get_db)` — dependency. FastAPI вызывает `get_db()` (если sync) или `await get_db()` (если async), результат подставляет.

Pydantic v2 валидирует через [pydantic-core](https://github.com/pydantic/pydantic-core) — Rust-биндинг. Validation быстрая: типичный JSON разбирается за десятки микросекунд.

### В.4. Lifespan — наш `lifespan` контекст-менеджер

ASGI-протокол определяет lifespan-сообщения: `lifespan.startup` шлётся до первого запроса, `lifespan.shutdown` — при остановке. uvicorn делает это автоматически.

FastAPI принимает `lifespan` как `@asynccontextmanager` ([src/api/app.py:28-43](../../../src/api/app.py)):

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    if not hasattr(app.state, "pg_pool"):
        app.state.pg_pool = await postgres.create_pool(settings)
        app.state.owns_pool = True
        await postgres.run_migrations(app.state.pg_pool)
        await postgres.seed_default_prices(app.state.pg_pool)
        await postgres.seed_default_materials(app.state.pg_pool)
    else:
        app.state.owns_pool = False
    yield
    redis_client = getattr(app.state, "redis_client", None)
    if redis_client is not None:
        await redis_client.close()
    if getattr(app.state, "owns_pool", False):
        await postgres.close_pool(app.state.pg_pool)
```

Что мы делаем при старте:

1. Создаём пул asyncpg (min=2, max=10).
2. Прогоняем миграции (24 SQL-файла из `migrations/`).
3. Сидим прайсы и материалы.

Что — при stop: закрываем redis client, закрываем pool. Семантика «owns_pool» нужна, потому что в тестах мы иногда инжектим существующий пул из fixture — тогда мы его не закрываем.

`app.state` — это просто namespace (`SimpleNamespace`), который uvicorn держит на протяжении жизни приложения. В handler'е достаётся через `request.app.state.pg_pool`. Иначе пришлось бы передавать пул через global или Depends.

## Часть Г. Жизнь одного запроса: `/internal/whatsapp/inbound`

Возьмём конкретный handler из [src/api/routes_whatsapp.py:26-47](../../../src/api/routes_whatsapp.py). Bridge (Node.js, baileys) шлёт `POST /internal/whatsapp/inbound` с заголовком `x-bridge-secret` и JSON в теле.

Что физически происходит:

1. Bridge делает `connect()` к 127.0.0.1:9443. Ядро завершает handshake, кладёт сокет в accept queue API.
2. uvicorn (uvloop) просыпается на `epoll_wait`, делает `accept4()`, получает FD нового соединения.
3. Bridge шлёт HTTP/1.1 запрос. uvloop делает `recv()`, передаёт в httptools.
4. httptools парсит method/url/headers, дёргает callback. uvicorn собирает `scope = {type: 'http', method: 'POST', path: '/internal/whatsapp/inbound', headers: [...]}`.
5. uvicorn зовёт `await app(scope, receive, send)`. Это попадает в `CORSMiddleware`, потом в `ServerErrorMiddleware`, потом в `Router`.
6. Router матчит `/internal/whatsapp/inbound` → `POST whatsapp_inbound`. Создаёт `Request` объект.
7. FastAPI зовёт нашу функцию `async def whatsapp_inbound(request: Request)`.
8. В handler'е: `is_bridge_secret_valid(request.headers.get("x-bridge-secret"))` — простое сравнение с константой времени-фиксированного-сравнения (см. главу про безопасность).
9. `await request.json()` — это `await receive()` пока не наберётся весь body, потом `json.loads()`. На этот момент мы можем уйти в `await` (если body большой и не пришёл целиком) — loop в это время крутит другие запросы.
10. `await enqueue_whatsapp_inbound(...)` — INSERT в Postgres + LPUSH в Redis. Несколько `await`'ов.
11. Возвращаем `dict`. FastAPI сериализует в JSON через `json.dumps`, формирует response: status 200, headers, body.
12. Response через middleware-стек идёт обратно в uvicorn → `send_buf = b"HTTP/1.1 200 OK\r\nContent-Length: ...\r\n\r\n{...}"`. uvicorn делает `sendto(fd, send_buf)`.
13. Если client сделал `Connection: close` — закрываем сокет. Иначе — keep-alive, ждём следующего запроса по тому же FD.

Шаги 1–4 и 12–13 — в C-коде (httptools, uvloop, kernel). Шаги 5–11 — в Python. Время выполнения handler'а: 2–10 ms на нормальной нагрузке (доминирует INSERT в Postgres).

## В нашем проекте

Главный файл — [src/api/app.py](../../../src/api/app.py) (84 строки):

| Что | Где |
|-----|-----|
| Создание FastAPI app | [src/api/app.py:46-81](../../../src/api/app.py) |
| Lifespan startup/shutdown | [src/api/app.py:28-43](../../../src/api/app.py) |
| CORS middleware | [src/api/app.py:48-60](../../../src/api/app.py) |
| WhatsApp ingress route | [src/api/routes_whatsapp.py](../../../src/api/routes_whatsapp.py) |
| `/health` | [src/api/app.py:72-74](../../../src/api/app.py) |
| `/metrics` (Prometheus) | [src/api/app.py:76-79](../../../src/api/app.py) |
| Auth (Telegram initData / CMS-token) | [src/api/auth.py](../../../src/api/auth.py), [src/api/routes_auth.py](../../../src/api/routes_auth.py) |
| Mini-app endpoints | `routes_orders.py`, `routes_clients.py`, `routes_measurements.py`, `routes_pricing.py`, `routes_gallery.py` |
| CMS endpoints | `routes_settings.py`, `routes_analytics.py` |

Запускается uvicorn'ом из `run_api.py`, в systemd-юните `shermos-api.service` слушает 127.0.0.1:9443. Внешний HTTPS — через nginx, который проксирует с публичного 443.

## Что попробовать

!!! example "Что попробовать"
    ```bash
    # Видеть запросы в реальном времени
    journalctl -u shermos-api -f -o short-iso

    # Health-проба
    curl -s http://127.0.0.1:9443/health | jq

    # OpenAPI-схема (FastAPI генерирует автоматически)
    curl -s http://127.0.0.1:9443/openapi.json | jq '.paths | keys'

    # Swagger UI в браузере (если открыт docs)
    # https://shermos-api.example/docs

    # Какие syscall'ы делает uvicorn прямо сейчас
    sudo strace -p $(pgrep -f run_api.py | head -1) -e trace=epoll_wait,accept4,recvfrom,sendto -c

    # Распределение endpoints по логам за час
    journalctl -u shermos-api --since "1h ago" | grep -oP '"path":"[^"]+"' | sort | uniq -c | sort -rn

    # Активные соединения к API
    ss -tnp | grep 9443
    ```

## Контрольные вопросы

1. Чем ASGI принципиально отличается от WSGI? Можно ли запустить ASGI-приложение под gunicorn без adapter'а?
2. Зачем нам uvloop, если есть стандартный asyncio event loop?
3. Где в коде создаётся `pg_pool`, и почему именно в lifespan, а не в `create_app()` или в момент первого запроса?
4. Что произойдёт, если один из handler'ов окажется обычным `def` (не `async def`) и сделает там `time.sleep(5)`?
5. Почему httptools пишут на C, а не на чистом Python?

## Дальше

[asyncpg и Postgres frontend protocol](asyncpg.md).
