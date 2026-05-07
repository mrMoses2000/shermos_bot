# Syscalls и ABI (с ассемблером)

## Что мы изучаем и зачем

В прошлой главе мы остановились на месте «и тогда `epoll_wait` возвращается из syscall». В этой — разбираем **сам механизм системного вызова**: как user-space физически передаёт управление ядру, какой ABI (Application Binary Interface), какие регистры, как ядро находит нужный обработчик и как возвращает управление. С короткими ассемблерными вставками.

Привязка к проекту: каждый `await` в нашем Python-коде, который трогает I/O — это в конечном счёте один или несколько syscalls. Сходу сложно увидеть, например, что под `await pg_pool.fetch(...)` лежат `sendto`, `epoll_wait`, `recvfrom` (плюс пара других). Когда вы запустите `strace -c -p $(pgrep shermos-worker)`, увидите 90% времени в этих трёх функциях. Эта глава — фундамент для понимания, что значит каждая такая строчка трассы.

## Определения

!!! note "Определения"
    **System call (syscall)** — единственный санкционированный механизм, через который user-space-программа может попросить ядро что-то сделать (открыть файл, прочитать сеть, выделить память). С точки зрения CPU — это специальная инструкция, переключающая процессор из user mode в kernel mode.
    
    **ABI** (Application Binary Interface) — соглашение о том, как именно вызывать функции (или syscalls): какие регистры используются для аргументов, для возврата, какие сохраняются вызывающим, какие — вызываемым. Для x86-64 Linux есть две ABI: System V для функций (`call`/`ret`) и отдельная — для syscalls.
    
    **Privilege ring** — уровень привилегий, в котором CPU выполняет код. На x86: ring 0 (kernel), ring 1–2 (не используются), ring 3 (user). Многие инструкции (например, доступ к hardware portам, к управляющим регистрам CR0..CR4) разрешены только в ring 0.
    
    **vDSO** (virtual dynamically linked shared object) — маленькая библиотека в каждом процессе, которая позволяет вызывать **некоторые** syscalls без переключения в kernel mode (например, `gettimeofday`). Если syscall не требует привилегий, ядро отображает его реализацию прямо в user-space.

## Часть А. ABI x86-64 syscall

### А.1. Регистры и инструкция

На x86-64 Linux ABI системного вызова такой:

| Регистр | Содержит |
|--------|----------|
| `%rax` | номер syscall (например, `0` — read, `1` — write, `232` — epoll_wait, `262` — newfstatat) |
| `%rdi` | первый аргумент |
| `%rsi` | второй |
| `%rdx` | третий |
| `%r10` | четвёртый (внимание: не `%rcx` как в обычной System V ABI!) |
| `%r8`  | пятый |
| `%r9`  | шестой |

Сама инструкция — `syscall`. Она:

1. Сохраняет `RFLAGS` в `%r11`.
2. Сохраняет следующий `RIP` (адрес возврата) в `%rcx`.
3. Маскирует биты `RFLAGS` по `IA32_FMASK`.
4. Загружает `RIP` из `IA32_LSTAR` (адрес обработчика — `entry_SYSCALL_64` в ядре).
5. Загружает `CS:SS` из `IA32_STAR` (переключение в kernel-сегмент).
6. **Не** переключает стек автоматически — это делает обработчик.

Возврат — инструкция `sysretq`. Она восстанавливает `RIP` из `%rcx`, `RFLAGS` из `%r11`, переключает обратно в user CS:SS.

Возврат значения syscall — в `%rax`. Если syscall завершился ошибкой, `%rax` содержит `-errno` (например, `-EAGAIN = -11`). User-space-обёртки (glibc, musl, Python `os` модуль) проверяют это и кидают исключение или ставят `errno`.

### А.2. Где этот код живёт

Точка входа в ядро для syscall на x86-64 — функция `entry_SYSCALL_64` в [arch/x86/entry/entry_64.S](https://github.com/torvalds/linux/blob/master/arch/x86/entry/entry_64.S).

Сокращённо:

```asm
; arch/x86/entry/entry_64.S (упрощённо)
SYM_CODE_START(entry_SYSCALL_64)
    swapgs                          ; меняем %gs на kernel-gs
    movq  %rsp, PER_CPU_VAR(cpu_tss_rw + TSS_sp2)
    movq  PER_CPU_VAR(cpu_current_top_of_stack), %rsp
    pushq $__USER_DS                ; saved_ss
    pushq PER_CPU_VAR(cpu_tss_rw + TSS_sp2)  ; saved_rsp
    pushq %r11                      ; saved_rflags
    pushq $__USER_CS                ; saved_cs
    pushq %rcx                      ; saved_rip (was returned by syscall)
    pushq %rax                      ; orig_rax
    PUSH_AND_CLEAR_REGS rax=$-ENOSYS
    ...
    movq  %rsp, %rdi
    call  do_syscall_64             ; ← собственно обработчик на C
    ...
    USERGS_SYSRET64
SYM_CODE_END(entry_SYSCALL_64)
```

В C-части ([arch/x86/entry/common.c](https://github.com/torvalds/linux/blob/master/arch/x86/entry/common.c)):

```c
__visible noinstr void do_syscall_64(struct pt_regs *regs, int nr)
{
    add_random_kstack_offset();
    nr = syscall_enter_from_user_mode(regs, nr);
    instrumentation_begin();
    if (likely(nr < NR_syscalls)) {
        nr = array_index_nospec(nr, NR_syscalls);
        regs->ax = sys_call_table[nr](regs);
    }
    instrumentation_end();
    syscall_exit_to_user_mode(regs);
}
```

`sys_call_table` — массив указателей на функции; индекс — номер syscall. Полный список номеров — [arch/x86/entry/syscalls/syscall_64.tbl](https://github.com/torvalds/linux/blob/master/arch/x86/entry/syscalls/syscall_64.tbl).

### А.3. Минимальный пример: «Hello, World» только syscalls

Рассмотрим программу, которая делает `write(1, "hi\n", 3)` без glibc — чисто ассемблер:

```asm
; hello.s, x86-64 Linux
section .data
msg:    db "hi", 10
msglen: equ $ - msg

section .text
global _start
_start:
    mov     rax, 1          ; syscall #1 = sys_write
    mov     rdi, 1          ; arg1: fd = 1 (stdout)
    mov     rsi, msg        ; arg2: buf
    mov     rdx, msglen     ; arg3: count
    syscall                 ; ← ушли в ядро
    
    mov     rax, 60         ; syscall #60 = sys_exit
    xor     rdi, rdi        ; arg1: exit code = 0
    syscall                 ; ← ушли в ядро
```

Соберём:

```bash
nasm -f elf64 hello.s -o hello.o
ld hello.o -o hello
./hello   # печатает "hi"
```

Никакой libc. 11 инструкций до выхода. Это тот самый «двух-сисколовый Hello». В Python такое же по сути делает `os.write(1, b"hi\n")` — только через cffi-обёртку и интерпретатор.

🧪 **На что это похоже изнутри:** оба `syscall` — это transition в ring 0 на ~50–100 наносекунд (на современных Intel Skylake-и-выше). До этого, в эпоху до `syscall`, использовалась `int 0x80` (программное прерывание) — она тяжелее (~300 нс), потому что прерывание полностью сохраняет состояние и идёт через IDT. `syscall` была введена специально для этого случая.

### А.4. Как Python вызывает write

Когда вы пишете `print("hi")`:

1. CPython внутри `Py_BytesMain` доходит до bytecode `CALL_FUNCTION` для `print`.
2. `print` зовёт `sys.stdout.write` → метод TextIOWrapper → BufferedWriter → FileIO.
3. `FileIO.write` в CPython реализован в C ([Modules/_io/fileio.c:fileio_write](https://github.com/python/cpython/blob/main/Modules/_io/fileio.c)):
   ```c
   n = _Py_write(self->fd, ptr, len);
   ```
4. `_Py_write` — обёртка вокруг write(2):
   ```c
   do {
       n = write(fd, buf, count);
   } while (n < 0 && errno == EINTR);
   ```
5. `write` — из glibc ([sysdeps/unix/sysv/linux/write.c](https://sourceware.org/git/?p=glibc.git;a=blob;f=sysdeps/unix/sysv/linux/write.c)):
   ```c
   ssize_t __libc_write (int fd, const void *buf, size_t nbytes)
   {
     return SYSCALL_CANCEL (write, fd, buf, nbytes);
   }
   ```
6. Макрос `SYSCALL_CANCEL` разворачивается во встроенный ассемблер примерно как:
   ```asm
   mov rax, 1
   mov rdi, fd
   mov rsi, buf
   mov rdx, nbytes
   syscall
   ```

То есть Python `print` — это в худшем случае ~100 простых инструкций машинного кода + один syscall. На горячем пути (типа awaiting socket в asyncio) каждый `await` — это похожее «прохождение туннеля» до syscall.

## Часть Б. Как работает asyncio со стороны syscalls

В asyncio один поток (loop) обслуживает много корутин. Под капотом — один FD epoll, в который зарегистрированы все «ждущие» сокеты.

Простейшая иллюстрация: что делает FastAPI/uvicorn, когда нет нагрузки:

```
strace -p $(pgrep shermos-api) 2>&1 | head -10
```

Видим примерно:

```
epoll_wait(3, [...], 64, 60000) = ...   ; ждём максимум минуту
```

Когда приходит запрос:

```
epoll_wait(3, [{EPOLLIN, fd=8}], 64, 60000) = 1
recvfrom(8, "POST /internal/whatsapp/inbound HTTP/1.1\r\n...", ...) = 512
... (обработка)
sendto(8, "HTTP/1.1 200 OK\r\nContent-Length:...", ...) = 142
epoll_wait(3, ...)   ; снова ждём
```

Каждая такая строчка `strace`:

| Syscall | Номер | Что делает |
|---------|-------|------------|
| `epoll_wait` | 232 | Спит, пока какой-то FD не станет ready. |
| `recvfrom` | 45 | Читает байты из socket buffer ядра в user. |
| `sendto` | 44 | Пишет байты в socket buffer ядра. |
| `read` | 0 | (для не-сокетов) |
| `write` | 1 | (для не-сокетов) |
| `clock_gettime` | 228 | Получить время (часто через vDSO!). |
| `futex` | 202 | Synchronization primitive (много в multithread Python). |

🔬 **Что такое vDSO:** некоторые syscalls (`gettimeofday`, `clock_gettime`, `getcpu`) выполняются **без перехода в ring 0** — ядро отображает в каждый процесс маленькую libdl, в которой их реализация в user-space (читает из shared-mem страницы, куда ядро само пишет). Это критично для производительности: `clock_gettime` ~10 раз в секунду из event loop через настоящий syscall был бы медленным.

```bash
ldd $(which python3) | grep linux-vdso
# linux-vdso.so.1 (0x00007ffd...)
```

## Часть В. strace — ваш главный диагностический инструмент

### В.1. Как читать вывод

```
recvfrom(8, "POST /internal/whatsapp/inbound HTTP/1.1\r\n", 65536, 0, NULL, NULL) = 152
       ↑   ↑                                                 ↑     ↑                ↑
       fd  buffer (что прочиталось)                          maxlen flags            возврат
```

Возврат:
- положительный — сколько байт прочитано;
- 0 — EOF (вторая сторона закрыла);
- -1 EAGAIN — данных пока нет (для non-blocking).

### В.2. Полезные опции

```bash
# 1. Один процесс, конкретные syscalls, с временами
strace -p PID -e trace=epoll_wait,recvfrom,sendto -tt -T

# 2. Сводная статистика — какие syscalls сколько занимают времени
strace -p PID -c
# (Ctrl-C через 10 сек, и увидите таблицу)

# 3. С follow forks — для подпроцессов
strace -f -p PID

# 4. Захватить вывод полного payload (по умолчанию обрезает)
strace -p PID -s 4096 ...
```

### В.3. Что видно у нас

На проде запустить:

```bash
sudo strace -p $(pgrep -f run_worker.py | head -1) -c -e trace=network 2>&1
```

(подождать минуту, Ctrl-C, увидеть статистику).

Типично у `shermos-worker`:

```
% time     seconds  usecs/call     calls    errors syscall
------ ----------- ----------- --------- --------- ----------------
 67.3    0.123456         123      1003           epoll_wait
 22.1    0.040567          40      1015        12 recvfrom
  8.4    0.015432          15      1012           sendto
  ...
```

`epoll_wait` всегда лидер — это ожидание. Полезное правило: **если в `usecs/call` у `epoll_wait` стоит 100ms+, значит нагрузки нет, мы просто ждём**. Если у других syscalls — стоит насторожиться (медленный диск, медленная сеть).

## Часть Г. Как ядро на самом деле возвращает значения

Поднимем ещё один слой. Когда мы делаем:

```c
ssize_t n = read(fd, buf, len);
```

Что означает «вернуть `-EAGAIN`»?

В ядре функция `do_syscall_64` записывает результат в `regs->ax`. Если функция-обработчик (например, `sys_read`) вернула `-EAGAIN`, в `regs->ax` оказывается отрицательное число, например, `-11`.

После `sysretq` это число попадает в user-space `%rax`. glibc в обёртке `read()` делает:

```c
long ret = ... /* asm */;
if (ret < 0 && ret >= -4095) {
    errno = -ret;
    return -1;
}
return ret;
```

Условие `>= -4095` — потому что валидные `errno` в Linux все < 4096 (точнее ≤ 133).

Это объясняет, почему вы НЕ можете в ядре вернуть из syscall, например, `-100000`: это будет интерпретировано как ошибка errno=100000, чего нет в системе.

## Часть Д. Что бывает, когда syscall блокируется

Когда вы делаете `read(socket_fd, ...)` на сокете без данных, ядро **усыпляет** процесс. Технически:

1. `tcp_recvmsg` обнаруживает, что в `sk_receive_queue` пусто.
2. Если `O_NONBLOCK` не выставлен — добавляет нашу task'у в wait_queue сокета и зовёт `schedule()` (планировщик).
3. `schedule()` переводит наш task в state `TASK_INTERRUPTIBLE` и переключается на другой runnable task. Наша task больше не на CPU.
4. Когда придут данные — `sock_def_readable` вызывает `wake_up_interruptible`, scheduler ставит нашу task снова `TASK_RUNNING`, на ближайшем context switch она получит CPU и продолжит исполнение `tcp_recvmsg` с того места.
5. Если пришёл сигнал (например, SIGTERM), wakeup случится с флагом `signal_pending`, и `read` вернётся с `-EINTR`.

В asyncio мы **никогда** не делаем блокирующий `read`. Все наши сокеты — `O_NONBLOCK`, `read` сразу возвращает `EAGAIN`, и asyncio регистрирует FD в epoll, ждёт через `epoll_wait`. Разницы по принципу нет — мы только унесли ожидание из конкретного сокета в общий цикл.

## В нашем проекте

Точки, где это работает прямо сейчас:

- Любой `await` в FastAPI handler'е (`src/api/routes_*.py`) → asyncio loop → `epoll_wait` → wake → `recvfrom`/`sendto`.
- `asyncpg` в `src/db/postgres.py` использует low-level Postgres protocol поверх raw socket. То есть каждый `await pool.fetchrow(...)` — это `sendto` (запрос) → `epoll_wait` (ждём ответа) → `recvfrom` (читаем).
- `subprocess.exec` в `call_llm` (`src/llm/executor.py`) — это `clone3()` syscall (новая версия `fork`) + `execve()`. Между процессами — два `pipe()` (по одному syscall на каждую трубу).
- `redis.asyncio` в `src/db/redis_client.py` — то же самое: read/write на TCP-socket к Redis на 127.0.0.1.

## Что попробовать

!!! example "Видеть syscalls"
    ```bash
    # Сводка за 10 секунд по shermos-worker
    sudo strace -p $(pgrep -f run_worker.py | head -1) -c \
        -e trace=epoll_wait,recvfrom,sendto,futex,clone,execve 2>&1 &
    sleep 10
    sudo kill -INT %1
    
    # Увидеть один полный пакетный обмен с Postgres
    sudo strace -p $(pgrep -f run_worker.py | head -1) -e trace=network -s 200 -tt
    
    # vDSO в действии — clock_gettime НЕ будет в strace,
    # потому что выполняется в user-space
    ```

🧪 **Бонус для энтузиастов:** написать на C мини-программу, которая зовёт `epoll_create1`+`epoll_ctl`+`epoll_wait` руками (без libevent), и сравнить latency с raw socket-read. На современном CPU `epoll_wait` без событий — ~200 ns, syscall сам — ~100 ns. То есть «накладные» очень малы, и asyncio не «медленный» по сути — медленный из-за Python.

## Контрольные вопросы

1. Какие регистры x86-64 хранят аргументы syscall? Чем эта ABI отличается от обычной C function call ABI?
2. Что делает инструкция `syscall` (на уровне аппаратуры)? Как ядро узнаёт, какой обработчик звать?
3. Что такое vDSO? Какие syscalls туда вынесены и почему?
4. Почему `read` на блокирующем сокете не возвращается, пока нет данных, а на non-blocking возвращает `EAGAIN`?
5. На что вы потратили бы один syscall, если бы могли только один?

## Ссылки

- [arch/x86/entry/entry_64.S](https://github.com/torvalds/linux/blob/master/arch/x86/entry/entry_64.S) — точка входа syscall'а на x86-64.
- [arch/x86/entry/common.c](https://github.com/torvalds/linux/blob/master/arch/x86/entry/common.c) — `do_syscall_64`.
- [arch/x86/entry/syscalls/syscall_64.tbl](https://github.com/torvalds/linux/blob/master/arch/x86/entry/syscalls/syscall_64.tbl) — таблица номеров.
- [include/uapi/asm-generic/unistd.h](https://github.com/torvalds/linux/blob/master/include/uapi/asm-generic/unistd.h) — generic numbers (для других архитектур).
- glibc: [sysdeps/unix/sysv/linux/x86_64/syscall.S](https://sourceware.org/git/?p=glibc.git;a=blob;f=sysdeps/unix/sysv/linux/x86_64/syscall.S) — обёртка `syscall()` функции.
- man-страницы: [man 2 syscall](https://man7.org/linux/man-pages/man2/syscall.2.html), [man 2 syscalls](https://man7.org/linux/man-pages/man2/syscalls.2.html), [man 7 vdso](https://man7.org/linux/man-pages/man7/vdso.7.html).

## Дальше

[Сокеты, epoll, asyncio](sockets-epoll-asyncio.md) — как из этих кирпичей собирается одна из ключевых абстракций нашего проекта.
