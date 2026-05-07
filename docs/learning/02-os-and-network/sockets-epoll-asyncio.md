# Сокеты, epoll, asyncio

## Что мы изучаем и зачем

Эта глава соединяет три слоя: **примитивы ядра** (FD, wait queue), **системный API** (`epoll_create1`/`epoll_ctl`/`epoll_wait`) и **прикладной фреймворк** (Python `asyncio`). После неё вы сможете построчно объяснить, что физически происходит, когда корутина в нашем `shermos-api` пишет `await request.json()` или когда в `shermos-worker` `await pool.fetchrow(...)` уходит в Postgres.

Для системного программиста, привыкшего к C/`poll`/`pthread`, эта глава — мостик к пониманию, что асинхронный Python — **не магия**, а аккуратно завёрнутая state machine поверх того же `epoll`, который вы и так знаете.

## Определения

!!! note "Базовые понятия"
    **Сокет** — endpoint двусторонней связи. В ядре — пара структур `struct socket` ([include/linux/net.h](https://github.com/torvalds/linux/blob/master/include/linux/net.h)) и `struct sock` ([include/net/sock.h](https://github.com/torvalds/linux/blob/master/include/net/sock.h)). User-space видит сокет как обычный FD из `socket(2)` или `accept(2)`.
    
    **`epoll`** — Linux-специфичный механизм мультиплексирования I/O. Создаётся `epoll_create1`, наполняется `epoll_ctl(EPOLL_CTL_ADD)`, опрашивается `epoll_wait`. Альтернатива POSIX-овскому `poll(2)`/`select(2)`, рассчитанная на **тысячи FD** без линейного сканирования.
    
    **Edge-triggered (ET) vs level-triggered (LT)** — два режима epoll. **LT** (default): epoll возвращает FD как готовый каждый раз, пока в нём есть данные. **ET** (`EPOLLET` флаг): возвращает только когда состояние сменилось с «нет данных» на «есть данные»; user-space обязан читать до `EAGAIN`. Asyncio использует LT.
    
    **Корутина** — функция с `async def`. Под капотом — генератор, чьё состояние (текущее значение `RIP`-аналога, локальные переменные) сохраняется во frame между `await`. Технически она реализована через [PEP 492](https://peps.python.org/pep-0492/) поверх протокола generator'ов (PEP 380, PEP 525).
    
    **Event loop** — паттерн: один поток в цикле «дождись готовых FD → выполни callback'и → повторить». Реализации: [asyncio](https://github.com/python/cpython/tree/main/Lib/asyncio) (Python), [libuv](https://github.com/libuv/libuv) (Node.js, uvloop), [ae.c](https://github.com/redis/redis/blob/unstable/src/ae.c) (Redis).

## Часть А. Жизненный цикл сокета

### А.1. socket(2) → bind(2) → listen(2) → accept(2)

Серверный TCP-сокет рождается так:

```c
int sfd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0);
struct sockaddr_in addr = { .sin_family = AF_INET, .sin_port = htons(9443),
                            .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
bind(sfd, (struct sockaddr*)&addr, sizeof(addr));
listen(sfd, 128);
for (;;) {
    int cfd = accept4(sfd, NULL, NULL, SOCK_NONBLOCK);
    /* регистрируем cfd в epoll */
}
```

Что делает каждый шаг внутри ядра:

1. **`socket(2)`** ([net/socket.c:__sys_socket](https://github.com/torvalds/linux/blob/master/net/socket.c)) выделяет `struct socket` через `sock_alloc`, ассоциирует с протокольной семьёй (`AF_INET` → `inet_create` → выделяет `struct sock` через `sk_alloc`), создаёт `struct file` со специальной таблицей `socket_file_ops` и возвращает FD. `SOCK_NONBLOCK` ставит флаг `O_NONBLOCK` на этом FD сразу.

2. **`bind(2)`** ([inet_bind](https://github.com/torvalds/linux/blob/master/net/ipv4/af_inet.c)) проверяет, свободен ли порт (через хеш-таблицу `tcp_hashinfo.bhash`), резервирует его за нашим сокетом, заполняет `inet_sock->inet_sport`, `inet_saddr`.

3. **`listen(2)`** ([inet_listen](https://github.com/torvalds/linux/blob/master/net/ipv4/af_inet.c)) переводит сокет в состояние `TCP_LISTEN`, выделяет `request_sock_queue` для входящих SYN'ов и `accept_queue` для уже handshake-нутых соединений (FIN глубина `backlog`).

4. **`accept(2)`** ([inet_accept](https://github.com/torvalds/linux/blob/master/net/ipv4/af_inet.c)) забирает один готовый `struct sock` из `accept_queue` (или блокируется/возвращает `EAGAIN`), оборачивает в новый FD.

В нашем `shermos-api` эту последовательность делает [uvicorn](https://github.com/encode/uvicorn/blob/master/uvicorn/server.py): он вызывает `loop.create_server(...)` — асинхронную обёртку, которая внутри делает то же самое плюс сразу регистрирует listening FD в epoll.

### А.2. Что такое FD на самом деле

FD — это маленькое целое, индекс в таблице `files_struct` ([include/linux/fdtable.h](https://github.com/torvalds/linux/blob/master/include/linux/fdtable.h)) текущего процесса. По индексу — `struct file *`, в нём — `struct file_operations *f_op` (виртуальная таблица — `read`, `write`, `poll`, `mmap` и т. д.). У сокета `f_op` — это `socket_file_ops`, у обычного файла — `ext4_file_operations` или другое. Это и есть «всё есть файл»: `read(fd, ...)` через VFS-диспетчер уйдёт либо в `tcp_recvmsg`, либо в `ext4_file_read_iter`, в зависимости от `f_op`.

Каждый процесс имеет ограничение на максимум FD (`ulimit -n`, обычно 1024 по умолчанию, на проде 65536). Превышение — `EMFILE` на `socket`/`open`. Для нас актуально: десяток HTTP-соединений + десяток DB-соединений + десятки эпизодических pipe'ов от gemini-subprocess.

## Часть Б. Эволюция: select → poll → epoll

### Б.1. select

```c
fd_set readfds;
FD_ZERO(&readfds);
FD_SET(fd1, &readfds); FD_SET(fd2, &readfds); ...
struct timeval tv = { .tv_sec = 1 };
int n = select(maxfd + 1, &readfds, NULL, NULL, &tv);
```

Проблемы:
- `fd_set` — bitmap размером `FD_SETSIZE = 1024`. Больше 1024 FD просто не поместятся.
- На каждом вызове ядро **сканирует все FD от 0 до maxfd+1**. O(N).
- На каждом вызове передаём bitmap → ядро его копирует → возвращает модифицированный.

### Б.2. poll

```c
struct pollfd fds[1000];
fds[0].fd = sfd; fds[0].events = POLLIN;
poll(fds, 1000, 1000 /* ms */);
```

Лучше:
- Нет лимита на количество FD.
- Структуры `pollfd` явные, легче читать.

Проблемы остались:
- O(N) сканирование на каждом вызове.
- Каждый раз передаём весь массив.

### Б.3. epoll

Идея: **состояние «какие FD интересуют» хранится в ядре**, а не передаётся каждый раз.

```c
int epfd = epoll_create1(0);

struct epoll_event ev = { .events = EPOLLIN, .data.fd = sfd };
epoll_ctl(epfd, EPOLL_CTL_ADD, sfd, &ev);
/* ... добавляем другие FD один раз ... */

struct epoll_event events[64];
for (;;) {
    int n = epoll_wait(epfd, events, 64, 1000 /* ms */);
    for (int i = 0; i < n; i++) {
        /* events[i].data.fd готов */
    }
}
```

Сложности:
- `epoll_ctl` — O(log N) на дерево (см. ниже).
- `epoll_wait` — **O(K)**, где K = число готовых FD, **независимо** от общего числа зарегистрированных. Это и даёт «один поток на 100k соединений».

Ссылка: [man 7 epoll](https://man7.org/linux/man-pages/man7/epoll.7.html).

## Часть В. Внутренности epoll — fs/eventpoll.c

[fs/eventpoll.c](https://github.com/torvalds/linux/blob/master/fs/eventpoll.c) — ~2500 строк, центральная структура — `struct eventpoll`:

```c
struct eventpoll {
    struct mutex mtx;            /* защита от concurrent modify */
    wait_queue_head_t wq;        /* wait queue для epoll_wait */
    wait_queue_head_t poll_wait; /* poll'еров, опрашивающих сам epfd */
    struct list_head rdllist;    /* ready list — готовые FD */
    rwlock_t lock;
    struct rb_root_cached rbr;   /* RB-tree всех зарегистрированных FD */
    struct epitem *ovflist;      /* overflow list во время копирования */
    /* ... */
};

struct epitem {
    union {
        struct rb_node rbn;
        struct rcu_head rcu;
    };
    struct list_head rdllink;       /* link в rdllist */
    struct epitem *next;
    struct epoll_filefd ffd;        /* (struct file*, int fd) */
    struct list_head pwqlist;       /* poll wait queue's, к которым подписаны */
    struct eventpoll *ep;
    struct list_head fllink;
    struct wakeup_source __rcu *ws;
    struct epoll_event event;
};
```

### В.1. Регистрация (`EPOLL_CTL_ADD`)

`ep_insert` ([fs/eventpoll.c](https://github.com/torvalds/linux/blob/master/fs/eventpoll.c)):

```c
static int ep_insert(...) {
    struct epitem *epi = kmem_cache_zalloc(epi_cache, GFP_KERNEL);
    /* заполняем epi */
    
    /* регистрируем callback в wait_queue файла */
    init_poll_funcptr(&epq.pt, ep_ptable_queue_proc);
    revents = ep_item_poll(epi, &epq.pt, 1);
    
    /* добавляем в RB-tree */
    ep_rbtree_insert(ep, epi);
    
    /* если уже готов — сразу в rdllist */
    if (revents && !ep_is_linked(epi)) {
        list_add_tail(&epi->rdllink, &ep->rdllist);
        if (waitqueue_active(&ep->wq))
            wake_up(&ep->wq);
    }
}

static void ep_ptable_queue_proc(struct file *file, wait_queue_head_t *whead, poll_table *pt) {
    struct eppoll_entry *pwq = kmem_cache_alloc(pwq_cache, GFP_KERNEL);
    init_waitqueue_func_entry(&pwq->wait, ep_poll_callback);  /* (!) */
    pwq->whead = whead;
    add_wait_queue(whead, &pwq->wait);
    /* теперь, когда socket будет ready — ядро позовёт ep_poll_callback */
}
```

Ключевая магия: **в wait_queue сокета** добавляется callback `ep_poll_callback`. Когда `tcp_v4_rcv` положит данные в socket buffer и позовёт `sock_def_readable` → `wake_up_interruptible_sync_poll(&wq)` → пройдётся по списку и позовёт каждый callback, в том числе наш.

### В.2. Когда сокет становится готов

`ep_poll_callback` ([fs/eventpoll.c](https://github.com/torvalds/linux/blob/master/fs/eventpoll.c)) выполняется **в softirq контексте**, прямо из `tcp_v4_rcv`. Никакого context switch. Это очень дёшево:

```c
static int ep_poll_callback(wait_queue_entry_t *wait, unsigned int mode, ...) {
    struct epitem *epi = ep_item_from_wait(wait);
    struct eventpoll *ep = epi->ep;
    
    if ((unsigned long long)epi->event.events & EPOLLEXCLUSIVE)
        ewake = 1;
    
    /* Добавляем в ready list (атомарно) */
    if (!ep_is_linked(epi)) {
        list_add_tail_lockless(&epi->rdllink, &ep->rdllist);
    }
    
    /* Будим того, кто висит в epoll_wait */
    if (waitqueue_active(&ep->wq))
        wake_up_sync(&ep->wq);
}
```

### В.3. epoll_wait

Когда мы зовём `epoll_wait`, в ядре исполняется `do_epoll_wait` → `ep_poll`:

```c
static int ep_poll(struct eventpoll *ep, struct epoll_event __user *events,
                   int maxevents, struct timespec64 *timeout) {
    /* быстрый путь: rdllist уже содержит готовых */
    eavail = ep_events_available(ep);
    if (eavail) goto send_events;
    
    /* медленный путь: спим */
    init_wait(&wait);
    add_wait_queue_exclusive(&ep->wq, &wait);
    set_current_state(TASK_INTERRUPTIBLE);
    schedule();  /* ушли в сон, scheduler отдал CPU другому */
    
    /* ... проснулись (через wake_up_sync из ep_poll_callback) */
    remove_wait_queue(&ep->wq, &wait);
    
send_events:
    return ep_send_events(ep, events, maxevents);
}
```

`ep_send_events` копирует готовые `epitem` в user-buffer, возвращает их количество. **В LT-режиме**, если данные ещё не вычитаны полностью, `epitem` остаётся в `rdllist` (точнее, помещается обратно после копирования). **В ET-режиме** удаляется и попадёт снова только при новом `wake_up`.

## Часть Г. Asyncio: epoll + state machine

### Г.1. Selectors

Python stdlib имеет переносимую обёртку — [Lib/selectors.py](https://github.com/python/cpython/blob/main/Lib/selectors.py). На Linux используется `EpollSelector`:

```python
class EpollSelector(_BaseSelectorImpl):
    def __init__(self):
        super().__init__()
        self._selector = select.epoll()
    
    def register(self, fileobj, events, data=None):
        key = super().register(fileobj, events, data)
        epoll_events = 0
        if events & EVENT_READ:  epoll_events |= select.EPOLLIN
        if events & EVENT_WRITE: epoll_events |= select.EPOLLOUT
        self._selector.register(key.fd, epoll_events)
        return key
    
    def select(self, timeout=None):
        ...
        ready = self._selector.poll(timeout, max_ev)
        return ready
```

`select.epoll()` — это C-биндинг к `epoll_create1`. `register` — `epoll_ctl(EPOLL_CTL_ADD)`. `poll` — `epoll_wait`. Один-в-один.

### Г.2. Корутины как state machines

Когда вы пишете:

```python
async def handler(request):
    payload = await request.json()
    result = await pool.fetchrow("SELECT 1")
    return {"ok": True, "data": result}
```

Python во время компиляции (точнее, при первой загрузке модуля) превращает `async def` в **генератор**. `await foo` под капотом — это `yield from foo.__await__()`. Состояние корутины (значение локальных переменных, текущая «строка») хранится в `frame` объекте; при `yield` frame замораживается, при resume — размораживается.

Технически это видно из bytecode. Сделайте:

```python
import dis
async def f(x): return await g(x)
dis.dis(f)
```

Увидите `GET_AWAITABLE`, `YIELD_FROM`, `RESUME`. Это не stack-машина с physical-stack-switching, как goroutines в Go или fibers в C — это **обычный CPython interpreter**, который умеет приостанавливать generator frames.

Цена: один `await` — это одна инструкция bytecode. Один сетевой вызов — десятки `await`-ов через стек корутин (handler → fastapi.Request.json → asyncio.StreamReader.read → loop._run_once). Каждый цикл event loop'а исполняет тысячи instructions. Поэтому asyncio Python в десять раз медленнее голого C, но прирост по сравнению с blocking + threading огромный — мы экономим на context switch и на синхронизации.

### Г.3. Один цикл event loop'а

[`BaseEventLoop._run_once`](https://github.com/python/cpython/blob/main/Lib/asyncio/base_events.py):

```python
def _run_once(self):
    # 1. Кто-то заскедулил будущее? Cancel'нутые — выкинуть.
    sched_count = len(self._scheduled)
    if (sched_count > _MIN_SCHEDULED_TIMER_HANDLES and ...):
        new_scheduled = []
        for handle in self._scheduled:
            if not handle._cancelled: new_scheduled.append(handle)
        heapq.heapify(new_scheduled)
        self._scheduled = new_scheduled
    
    # 2. Посчитать timeout до ближайшего scheduled callback'а
    timeout = None
    if self._ready or self._stopping:
        timeout = 0
    elif self._scheduled:
        when = self._scheduled[0]._when
        timeout = max(0, when - self.time())
    
    # 3. Подождать готовых FD (это и есть epoll_wait)
    event_list = self._selector.select(timeout)
    self._process_events(event_list)
    
    # 4. Обработать timer-callback'и, чьё время пришло
    end_time = self.time() + self._clock_resolution
    while self._scheduled:
        handle = self._scheduled[0]
        if handle._when >= end_time: break
        handle = heapq.heappop(self._scheduled)
        self._ready.append(handle)
    
    # 5. Выполнить все ready callbacks
    ntodo = len(self._ready)
    for i in range(ntodo):
        handle = self._ready.popleft()
        if handle._cancelled: continue
        handle._run()  # ← сюда уходит исполнение пользовательского кода
```

Что это нам говорит:

1. **Один цикл = одна пачка работы.** Каждый ready callback исполняется до тех пор, пока не сделает `await`. Тогда он сам кладёт себя в FD-callback (через `loop.add_reader`/`add_writer`) и выходит.
2. **Если callback не делает await и блокирует CPU** (например, `time.sleep(5)`, или тяжёлый numpy-расчёт, или `bcrypt.hashpw`) — весь loop стоит. Это **главное правило** asyncio: всё, что блокирует, надо выгонять либо в thread (через `loop.run_in_executor`), либо в process.
3. **Selector.select == epoll_wait.** Если `_ready` пуст и `_scheduled` тоже — мы спим в `epoll_wait` до прихода события или таймера.

### Г.4. uvloop — то же на стероидах

[uvloop](https://github.com/MagicStack/uvloop) — замена asyncio default loop на C/Cython, поверх [libuv](https://github.com/libuv/libuv). Библиотека та же, что в Node.js. Прирост на типовых HTTP-нагрузках — 2–4x. Используем ли мы — посмотрите в `requirements.txt`. uvicorn ставит uvloop как extra-зависимость и подхватывает автоматически.

### Г.5. Task vs Future

- **`Future`** — placeholder результата, который кто-то когда-то поставит. У него три состояния: pending, done (cancelled or with result/exception). `await future` — это «дай результат, когда поставят».
- **`Task`** — `Future`, к которому привязана корутина. Loop планирует исполнять её steps, и автоматически ставит результат, когда корутина вернёт значение.
- **`asyncio.gather`** — собрать несколько корутин в одну Task, ждать всех. **`asyncio.wait_for`** — таймаут.

В нашем `run_worker.py` `run_worker()` именно `asyncio.gather(_client_loop(), _manager_loop(), run_outbox_dispatcher(), recover_stuck_jobs_periodic_loop(), _measurement_auto_confirm_loop(), _measurement_reminder_loop(), gemini_health_check_loop())` — 7 параллельных задач в одном loop, в одном процессе.

## Часть Д. Что мы видим в нашем проекте

| Где | Что используется |
|-----|------------------|
| [src/api/app.py:84](../../src/api/app.py) | uvicorn + FastAPI, один epoll, ~10–20 FD одновременно (HTTP keep-alive + DB) |
| [src/queue/worker.py:run_worker](../../src/queue/worker.py) | 7 корутин в одном asyncio loop, делят один epoll |
| [src/db/redis_client.py](../../src/db/redis_client.py) | `redis.asyncio` — корутины поверх non-blocking TCP-socket |
| [src/db/postgres.py](../../src/db/postgres.py) | `asyncpg.Pool` — пул из 2–10 non-blocking сокетов к Postgres |
| [src/llm/executor.py](../../src/llm/executor.py) | `asyncio.create_subprocess_exec` — pipe FD'ы регистрируются в том же epoll |

При типичной нагрузке у `shermos-worker` в `lsof -p $(pgrep run_worker.py | head -1)` вы увидите ~30–50 открытых FD: epoll instance + journal log socket + 2-10 Postgres-соединений + 1-3 Redis-соединения + по одному pipe в каждый запущенный gemini.

## Что попробовать

!!! example "Видеть epoll в работе"
    ```bash
    # 1. Сколько FD у воркера сейчас
    ls /proc/$(pgrep -f run_worker.py | head -1)/fd | wc -l
    
    # 2. Какие именно — какие сокеты, к чему подключены
    sudo ls -l /proc/$(pgrep -f run_worker.py | head -1)/fd | head -30
    # socket:[NNNN] — это TCP-сокет
    # anon_inode:[eventpoll] — наш epoll instance
    # pipe:[NNNN] — pipe от subprocess
    
    # 3. Какие сокеты к чему привязаны
    sudo ss -tnp | grep $(pgrep -f run_worker.py | head -1)
    
    # 4. Один полный цикл epoll_wait → recvfrom → sendto
    sudo strace -p $(pgrep -f run_worker.py | head -1) \
        -e trace=epoll_wait,recvfrom,sendto -tt 2>&1 | head -30
    
    # 5. Сколько events возвращает epoll_wait в среднем
    sudo strace -p $(pgrep -f run_worker.py | head -1) \
        -e trace=epoll_wait -c 2>&1
    # Запустите на минуту, Ctrl-C, увидите среднее.
    ```

🧪 **Микробенчмарк (бонус):** написать на C два сервера, один с `select`, другой с `epoll`, и сравнить их под нагрузкой `wrk -c10000 -t8 -d10s http://127.0.0.1:NNNN/`. Разница на порядки — наглядно объясняет, почему мир уехал на epoll.

## Контрольные вопросы

1. Что произойдёт, если корутина в asyncio loop сделает блокирующий `time.sleep(5)`?
2. Почему `select(2)` плохо масштабируется на 10k+ соединений, а `epoll` — нет, при O(log N) на регистрацию?
3. Чем `wake_up_sync` в `ep_poll_callback` отличается от `wake_up`, и почему это важно для latency?
4. Как одна функция `accept(fd)` в LISTEN-сокете порождает новый FD? Что у этих FD общего?
5. Если `epoll_wait` возвращает 5 событий, и мы обработали 4, а на 5-м кинули exception — что произойдёт с FD пятого события на следующем цикле?

## Ссылки

- [man 7 epoll](https://man7.org/linux/man-pages/man7/epoll.7.html), [man 2 epoll_wait](https://man7.org/linux/man-pages/man2/epoll_wait.2.html)
- [fs/eventpoll.c](https://github.com/torvalds/linux/blob/master/fs/eventpoll.c) — ядерная реализация
- [Lib/asyncio/base_events.py](https://github.com/python/cpython/blob/main/Lib/asyncio/base_events.py) — `_run_once`
- [Lib/selectors.py](https://github.com/python/cpython/blob/main/Lib/selectors.py) — обёртка над epoll
- [PEP 492](https://peps.python.org/pep-0492/) — async/await
- [uvloop](https://github.com/MagicStack/uvloop), [libuv](https://github.com/libuv/libuv)

## Дальше

[Linux namespaces, cgroups, OverlayFS — анатомия Docker](namespaces-and-docker.md).
