# Gemini CLI как subprocess: fork/exec, pipes, FD

## Что мы изучаем

Когда наш воркер вызывает `await call_llm(prompt)` ([src/llm/executor.py:82](../../../src/llm/executor.py)), под капотом происходит **запуск внешнего процесса** — бинаря `gemini` (Google Gemini CLI). Это не HTTP-вызов, не сетевой обмен с Google: это полноценный **subprocess** с fork/exec, пайпами, signal-обработкой и process-group менеджментом.

Это лучший пример «всё, что мы выучили в Части 2» в действии: [syscall ABI](../02-os-and-network/syscalls-and-asm.md), [epoll](../02-os-and-network/sockets-epoll-asyncio.md), pipes, FDs, signals. Gemini CLI как subprocess собирает всё это в одну операцию длиной 5–60 секунд, и одна-единственная функция в нашем коде должна корректно ею управлять.

После прочтения вы должны уметь объяснить, что произойдёт, если gemini-процесс зависнет на 10 минут, как его убить и реап-нуть, и почему мы используем `start_new_session=True`.

## Определения

!!! note "Ключевые понятия"
    **`fork(2)`** ([man 2 fork](https://man7.org/linux/man-pages/man2/fork.2.html)) — syscall, создаёт точную копию текущего процесса через CoW. Дочерний получает 0 в return, родитель — PID ребёнка.
    
    **`execve(2)`** ([man 2 execve](https://man7.org/linux/man-pages/man2/execve.2.html)) — syscall, заменяет образ процесса бинарём с диска. После execve старого кода в процессе нет.
    
    **`posix_spawn`** ([man 3 posix_spawn](https://man7.org/linux/man-pages/man3/posix_spawn.3.html)) — комбинированная функция fork+exec, делает оба шага атомарно. Современнее: не клонит address space (если у нас 4 GB heap, обычный `fork` пометит все страницы CoW — overhead).
    
    **Pipe** ([man 2 pipe](https://man7.org/linux/man-pages/man2/pipe.2.html)) — анонимный однонаправленный канал между процессами. Создаётся `pipe(2)`, возвращает два FD: read end и write end. Ёмкость по умолчанию — 64 KB (на Linux, изменяется через `fcntl(F_SETPIPE_SZ)`).
    
    **Process group** ([man 2 setpgid](https://man7.org/linux/man-pages/man2/setpgid.2.html)) — группа процессов, объединённая `pgid`. Сигнал в группу (`killpg`) доходит до **всех** членов сразу. Используется для надёжного убийства дочерних деревьев.
    
    **Зомби** — процесс, у которого вызывался `_exit`, но родитель ещё не сделал `wait`. В таблице процессов есть запись (PID занят), но никаких ресурсов уже нет. Накопление зомби — один из классических багов.

## Часть А. Анатомия `asyncio.create_subprocess_exec`

Наш вызов:

```python
process = await asyncio.create_subprocess_exec(
    *command,
    cwd=str(project_root),
    stdin=asyncio.subprocess.PIPE if use_stdin else None,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
    start_new_session=True,
    env=env,
)
```

Что происходит шаг за шагом в CPython 3.12+:

### А.1. Подготовка пайпов

Для каждого `PIPE` в stdin/stdout/stderr — `pipe(2)` syscall, возвращает два FD: read и write. Получаем три пары:

```c
int stdin_pipe[2], stdout_pipe[2], stderr_pipe[2];
pipe(stdin_pipe);   // stdin_pipe[0] = read,  [1] = write
pipe(stdout_pipe);
pipe(stderr_pipe);
```

В нашем процессе (родитель):
- `stdin_pipe[1]` — куда мы будем **писать** промпт.
- `stdout_pipe[0]` — откуда будем **читать** ответ.
- `stderr_pipe[0]` — откуда читать stderr.

В дочернем (после fork+exec):
- `stdin_pipe[0]` — будет stdin (FD 0).
- `stdout_pipe[1]` — будет stdout (FD 1).
- `stderr_pipe[1]` — будет stderr (FD 2).

### А.2. Spawn

CPython вызывает [`_posixsubprocess.fork_exec`](https://github.com/python/cpython/blob/main/Modules/_posixsubprocess.c) — это C-функция, которая делает:

1. Если возможно (нет preexec_fn, нет close_fds кастомизации) — `posix_spawn`. Современный путь, экономит на CoW клонировании address space.
2. Иначе — `fork()` + в дочернем `execve()`. Классический Unix.

В дочернем после fork:
1. `dup2(stdin_pipe[0], 0)` — наш read end становится FD 0.
2. `dup2(stdout_pipe[1], 1)` — write end становится FD 1.
3. `dup2(stderr_pipe[1], 2)` — write end становится FD 2.
4. `close()` оригинальных FD (теперь они дублированы как 0/1/2).
5. **`setsid()`** (если `start_new_session=True`) — создать новую сессию + process group, дочерний становится session leader. Это критично, см. ниже.
6. `execve(<gemini binary>, argv, envp)` — замена образа.

### А.3. Что есть в дочернем процессе

После execve gemini-процесс знает только:

- argv: `["gemini", "-p", "..."]` (если `use_stdin=False`) или `["gemini"]`.
- env: всё, что мы передали в `env=...`. Включая `HOME=/home/ubuntu`, `PATH`, `GEMINI_MODEL`, и любые секреты из `.env`.
- FD 0 — pipe к нашему write end.
- FD 1 — pipe к нашему read end.
- FD 2 — pipe к нашему read end (stderr).
- cwd: project_root.

Никакого нашего Python-кода в нём нет. Это полностью независимый процесс, который Google CLI выполнит и завершит.

### А.4. Параллельное чтение stdin/stdout/stderr

Если бы мы делали всё руками:

```python
proc.stdin.write(prompt.encode())
proc.stdin.close()
stdout = proc.stdout.read()  # ← мог бы заблокироваться, если stderr полный
stderr = proc.stderr.read()
proc.wait()
```

— был бы deadlock. Если gemini пишет много в stderr (логи, прогресс-бар), pipe-buffer (64 KB) переполнится, gemini заблокируется на write. Мы при этом ждём stdout — а он не получит ни байта. Классический pipe deadlock.

Решение — `proc.communicate(input=...)`. Под капотом она:

1. Пишет в stdin в одном asyncio task.
2. Параллельно (в другом task) читает stdout в bytearray.
3. Параллельно (в третьем) читает stderr.
4. Все три используют `epoll` через asyncio loop — non-blocking, никаких deadlock'ов.

Это и есть наша строчка:

```python
stdout, stderr = await asyncio.wait_for(
    process.communicate(input=stdin_bytes),
    timeout=settings.llm_timeout_seconds,
)
```

## Часть Б. Pipe и backpressure

Pipe-буфер на Linux — 64 KB (16 страниц по 4 KB). Что если gemini хочет отдать ответ в 100 KB?

1. Gemini делает `write(1, buf, 100_000)`.
2. Ядро пытается записать в pipe. Свободно 64 KB — копирует первые 64 KB в pipe-buffer, возвращает 64 KB.
3. Gemini делает второй `write(1, buf+64KB, 36_000)`.
4. Pipe полный — `write` блокируется. Gemini-task в `TASK_INTERRUPTIBLE` sleep, висит в `pipe_write` ([fs/pipe.c](https://github.com/torvalds/linux/blob/master/fs/pipe.c)).
5. Тем временем мы (родитель) делаем `read(stdout_pipe[0], buf, 8192)`. Ядро отдаёт 8 KB, освобождает место в pipe-buffer.
6. `pipe_write` в ядре будит gemini, он дописывает следующие 8 KB.
7. Так мы синхронно прокачиваем 100 KB.

Это backpressure-механизм, встроенный в ядро. Он работает «бесплатно», пока обе стороны успевают.

## Часть В. Таймаут и убийство процесса

```python
try:
    stdout, stderr = await asyncio.wait_for(
        process.communicate(input=stdin_bytes),
        timeout=settings.llm_timeout_seconds,  # 90 сек
    )
except asyncio.TimeoutError as exc:
    if process.returncode is None:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
    await _terminate_process(process)
    ...
```

Что важно:

### В.1. SIGTERM в group, не в процесс

`os.killpg(pgid, SIGTERM)` шлёт SIGTERM **всем** процессам в process group. Это критично, потому что gemini-CLI **может спавнить свои дочерние процессы** (например, `node` для какой-то JS-логики, или вспомогательные утилиты).

Без `start_new_session=True` дочерние процессы наследовали бы наш pgid (родителя — Python-воркера). `killpg(нашего pgid, SIGTERM)` убил бы и нас тоже!

С `start_new_session=True` gemini получает свою отдельную сессию + pg. Все его потомки — в той же группе. `killpg(gemini_pgid, SIGTERM)` бьёт по всему дереву, не задевая нас. Чистая граница.

### В.2. Эскалация SIGTERM → SIGKILL

В `_terminate_process`:

```python
async def _terminate_process(process):
    if process.returncode is not None:
        return
    try:
        process.terminate()  # SIGTERM
        await asyncio.wait_for(process.wait(), timeout=5)
    except (ProcessLookupError, asyncio.TimeoutError):
        if process.returncode is None:
            process.kill()  # SIGKILL
            await process.wait()
```

Логика:
1. SIGTERM — gemini имеет шанс корректно завершиться (закрыть файлы, отправить телеметрию).
2. Ждём 5 секунд через `asyncio.wait_for(process.wait())`.
3. Если не завершился — SIGKILL. Этот сигнал нельзя поймать, нельзя проигнорировать. Ядро убивает процесс мгновенно.
4. `process.wait()` — реап. Без этого получим зомби.

### В.3. Зомби и process.wait()

После того как gemini сделал `_exit(N)`, его `task_struct` остаётся в kernel-таблице **до тех пор, пока родитель не сделает wait4**. Без wait4 у нас накапливаются зомби.

Asyncio под капотом: после `subprocess.create_subprocess_exec` создаётся `_UnixSubprocessTransport`, который через `loop.add_child_watcher` регистрирует SIGCHLD-handler. Когда gemini умирает, ядро шлёт нам SIGCHLD, asyncio reap'ает через `wait4(WNOHANG)` и заполняет `process.returncode`. Поэтому `process.wait()` обычно завершается мгновенно — статус уже известен.

Если бы мы забыли `process.wait()` — `process.returncode` остался бы `None`, а зомби висел бы в process table до конца наших дней (или до выхода воркера).

## Часть Г. Семафор concurrency

```python
_semaphore = asyncio.Semaphore(max(1, min(10, settings.max_llm_concurrency)))
async with _semaphore:
    waited = time.perf_counter() - wait_start
    ...
    process = await asyncio.create_subprocess_exec(...)
```

`MAX_LLM_CONCURRENCY=2` (см. [src/config.py](../../../src/config.py)) ограничивает количество параллельных gemini-процессов. Причины:

1. **Google quota.** У нас OAuth-токен с RPM/RPD лимитами. Если 100 клиентов одновременно — мы упрёмся в квоту, начнутся ошибки.
2. **CPU/RAM.** gemini-CLI — это Node.js + WASM-парсер. Один экземпляр ест ~200 MB RAM, peaking. 2 параллельных — 400 MB. На EC2 t3.medium (4 GB RAM) больше 4 не уместится без свопа.
3. **Disk I/O.** OAuth-token обновление пишет в `~/.gemini/`, при concurrent-write возможен race. Семафор закрывает.

`asyncio.Semaphore` — обычный async-counter с операциями acquire/release. При нуле acquire блокируется на wait queue. Когда другая корутина release'ит — будит первую в очереди.

`waited = time.perf_counter() - wait_start` — мы измеряем, сколько ждали семафор. В логах потом — `t_wait_llm`. Если эта метрика начала расти — значит, семафор стал бутылочным горлышком, нужно увеличивать или ускорять обработку.

## Часть Д. OAuth и `~/.gemini/`

Gemini CLI авторизуется через **OAuth**, не через API-ключ. Один раз делается:

```bash
gemini auth login   # открывает браузер, OAuth-flow
```

После этого в `~/.gemini/` лежит:

- `credentials.json` — refresh-token и access-token.
- `cache/` — служебные кэши.

При каждом вызове CLI:
1. Читает `credentials.json`.
2. Если access-token истёк — обновляет через refresh.
3. Делает HTTPS-запрос в `generativelanguage.googleapis.com:443`.

Subprocess наследует `HOME` через `env` (`os.environ.copy()`), значит `~/.gemini/` находится автоматически. Если запустить как другой пользователь — будет искать в его HOME, не найдёт credentials, упадёт с ошибкой авторизации.

В нашем systemd-юните `shermos-worker.service` стоит `User=ubuntu`, что обеспечивает тот же `HOME=/home/ubuntu`, где и лежат credentials. Совпадение неслучайно — без этого вся LLM-обработка не работает.

## Часть Е. Что бывает на ошибках

| Сценарий | Что произойдёт |
|----------|----------------|
| gemini завис на 10 минут | После 90 секунд — TimeoutError → SIGTERM группе → 5 сек ждём → SIGKILL → reap. Воркер свободен. |
| gemini вернул exit code 1 (например, quota exceeded) | `RuntimeError("Gemini CLI failed with code 1: ...")`. Worker ловит, ставит `update_status='failed'`. |
| Сетевая ошибка (нет интернета) | gemini сам падает с не-нулевым кодом. Тот же путь, что выше. |
| OAuth refresh-token истёк | gemini пишет ошибку в stderr, exit 1. Нужно вмешательство: `gemini auth login` на сервере. |
| OOM-killer убил gemini | exit code -9 (или 137). Worker ловит RuntimeError. |
| Воркер сам упал во время LLM | gemini становится orphan, его reparent'ит init/systemd, который reap'нет когда gemini сам выйдет. Корректно. |

## Часть Ж. Очистка вывода: ANSI и noise prefixes

```python
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

def _clean_output(output):
    output = ANSI_RE.sub("", output)
    noise_prefixes = (
        "Loaded cached credentials",
        "Gemini CLI",
        "Using model",
        "Data collection",
    )
    lines = [line for line in output.splitlines() if not line.strip().startswith(noise_prefixes)]
    return "\n".join(lines).strip()
```

Gemini CLI «болтлив»: пишет в stdout строки вроде `Loaded cached credentials...`, ANSI-цвета (хотя у нас не TTY!), приветствия. Для нашего парсинга это мусор. Регулярка убирает ANSI-escapes, фильтр — стартовые префиксы.

После очистки в `stdout` остаётся чистый JSON, который парсит [`actions_parser.parse_actions`](../../../src/llm/actions_parser.py).

## В нашем проекте

| Что | Где |
|-----|-----|
| `call_llm` | [src/llm/executor.py:82](../../../src/llm/executor.py) |
| Семафор | [src/llm/executor.py:51](../../../src/llm/executor.py) |
| Termination | [src/llm/executor.py:70](../../../src/llm/executor.py) |
| Конфиг | [src/config.py](../../../src/config.py) — `llm_cli_command`, `llm_cli_flags`, `max_llm_concurrency`, `llm_timeout_seconds` |
| Метрика | [src/utils/metrics.py](../../../src/utils/metrics.py) — `llm_call_duration_seconds`, лейблы success/error/timeout |

## Что попробовать

!!! example "Видеть subprocess в работе"
    ```bash
    # 1) В реальном времени — что делает воркер при LLM-вызове
    sudo strace -f -p $(pgrep -f run_worker.py | head -1) \
        -e trace=clone,execve,wait4,kill -tt 2>&1 | head -50
    # ловите момент, когда клиент пишет — увидите clone+execve
    
    # 2) Сейчас живые gemini-процессы
    ps -ef | grep -v grep | grep gemini
    
    # 3) Парные FD одного процесса (когда есть)
    GP=$(pgrep -f gemini | head -1)
    [ -n "$GP" ] && sudo ls -l /proc/$GP/fd | head -10
    
    # 4) PGID gemini (должен отличаться от PGID воркера благодаря start_new_session)
    [ -n "$GP" ] && cat /proc/$GP/status | grep -E '^Pid|^PPid|^Tgid'
    [ -n "$GP" ] && ps -o pid,pgid,comm -p $GP
    
    # 5) Latency LLM-вызовов за последний час
    journalctl -u shermos-worker --since "1 hour ago" -o cat | \
      jq -r 'select(.message=="llm_call_finished") | .t_exec_llm' | \
      sort -n | tail -5
    
    # 6) Распределение по статусам
    curl -s http://127.0.0.1:9443/metrics | grep llm_call_duration_seconds_count
    ```

🧪 **Бонус:** написать на Python мини-программу, которая сама делает `os.fork() + os.execvp("gemini", ["gemini", "-p", "hello"])` через `os.pipe()` для stdin/stdout, без `subprocess`-обёртки. Это закрепит понимание, что делает CPython под капотом.

## Контрольные вопросы

1. Что произойдёт, если gemini завис на 10 минут, а timeout=90 — сколько secunds мы реально потратим, прежде чем воркер сможет обработать следующее сообщение?
2. Зачем `start_new_session=True`? Что было бы без него, если бы мы делали `os.killpg(os.getpid(), SIGTERM)`?
3. Что такое «зомби» процесс, и почему `wait4()` важен? Как asyncio решает эту проблему за нас?
4. Может ли OOM-killer убить gemini, не задев воркера? От чего это зависит?
5. Если мы увеличим `MAX_LLM_CONCURRENCY` с 2 до 10 — что станет узким местом раньше: CPU, RAM, Google quota или что-то ещё?

## Ссылки

- [man 2 fork](https://man7.org/linux/man-pages/man2/fork.2.html), [man 2 execve](https://man7.org/linux/man-pages/man2/execve.2.html), [man 2 pipe](https://man7.org/linux/man-pages/man2/pipe.2.html), [man 2 setpgid](https://man7.org/linux/man-pages/man2/setpgid.2.html), [man 2 wait4](https://man7.org/linux/man-pages/man2/wait4.2.html)
- [Modules/_posixsubprocess.c](https://github.com/python/cpython/blob/main/Modules/_posixsubprocess.c) — fork+exec в CPython
- [Lib/asyncio/unix_events.py](https://github.com/python/cpython/blob/main/Lib/asyncio/unix_events.py) — child watcher и SIGCHLD
- [fs/pipe.c](https://github.com/torvalds/linux/blob/master/fs/pipe.c) — pipe-buffer и backpressure
- [Gemini CLI](https://github.com/google-gemini/gemini-cli)

## Дальше

[Outbox dispatcher и идемпотентная отправка](outbox.md).
